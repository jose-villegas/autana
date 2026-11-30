"""Build a card shape with vertex light, page UVs and MASK1 textures."""

import numpy as np

from r3d import log
from r3d.cards.bake import bake_card, corner_colours
from r3d.cards.choose import card_batches, material_samples, probe_weights, split_cards
from r3d.cards import decide
from r3d.objects.instances import place
from r3d.reference_set import PROBE_SEED
from r3d.views import probes
from r3d.cards import (CARD_COVERED_MIN, CARD_MIP_LEVELS, CARD_RADIUS, CARD_SLAB_DOUBLINGS,
                       PROBE_WEIGHT_FLOOR)
from r3d.cards.pages import pack_pages
from r3d.cards.volume import crossed_cards, crossed_planes, ring_views, score_views, silhouette_iou
from r3d.texture.texture_asset import mask_texture, pack_ltex
from r3d.texture.uv_transfer import UV_SHIFT
from r3d.light import AlphaTest, albedo_from_uv
from r3d.ray_query import RayQuery

QUAD_TRIANGLES = np.array([[0, 1, 2], [2, 1, 3]])
QUAD_CORNERS = np.array([[0, 0], [1, 0], [0, 1], [1, 1]])
UV_SCALE = 1 << UV_SHIFT
SIDE_PERCENTILES = dict(min=0, median=50, p90=90, max=100)


def share(weight, chosen):
    """`chosen`'s share of the total `weight`, 0 when there is none."""
    total = weight.sum()
    return float(weight[chosen].sum() / total) if total else 0.0


def make_shape(src, group, settings, seed, keep_alpha, *, views, query):
    ids = group.triangles
    sub, rng, (points, normals, area, opaque) = material_samples(src, ids, keep_alpha, seed)
    sampled = points[opaque], normals[opaque], area[opaque]
    first = group.copies[0]
    weights = probe_weights(sampled[0], views.training, query, views.face_lens,
                            near_floor=PROBE_WEIGHT_FLOOR * views.record['spacing'])
    local = place(sampled[0] - first.position, first.linear.T, 0.0)
    for copy in group.copies[1:]:
        weights += probe_weights(place(local, copy.linear, copy.position), views.training, query, views.face_lens,
                                 near_floor=PROBE_WEIGHT_FLOOR * views.record['spacing'])
    card_query = RayQuery(sub.p, sub.tri_v, hit_filter=AlphaTest(sub, keep_alpha))
    extra_planes = crossed_planes(sampled[0], sampled[2])
    ring = ring_views(sampled[0], sampled[2], group.copies, views.training, views.record.get('camera_floor'))

    def measure_silhouettes(shape):
        local = place(shape['positions'] - first.position, first.linear.T, 0.0)
        placed = shape | {'positions': local}
        return tuple(silhouette_iou(src, group, placed, query, faces, keep_alpha, views.face_lens)
                     for faces in (views.training, ring))

    # Reuse the candidate draw across doubling steps so they compare the same planes.
    state = rng.bit_generator.state
    best = None
    for rung in range(CARD_SLAB_DOUBLINGS + 1):
        scale = 2 ** rung
        epsilon = settings.epsilon * scale
        rng.bit_generator.state = state
        batches = card_batches(sampled, rng, weights=weights, epsilon=epsilon,
                               radius=CARD_RADIUS * scale, area_cost=settings.area_cost, extra_planes=extra_planes)
        shape, report = bake_shape(src, group.material, sampled, weights, batches, card_query, epsilon,
                                   measure_silhouettes=measure_silhouettes)
        if decide.fit_passes(report['covered'], report['silhouette'], report['ring_iou']):
            best = shape, report
            break
        if best is None or report['covered'] > best[1]['covered']:
            best = shape, report
    shape, report = best
    kind = 'fit' if decide.fit_passes(report['covered'], report['silhouette'], report['ring_iou']) else None
    if not decide.volume_passes(report['silhouette'], report['ring_iou']):
        cards = crossed_cards(sampled[0], sampled[2], sub.p[sub.tri_v].reshape(-1, 3))
        if cards:
            crossed_shape, crossed_report = bake_shape(src, group.material, sampled, weights,
                                                       (batch for batch in (cards,)), card_query, None,
                                                       measure_silhouettes=measure_silhouettes)
            log(f"cards: crossed coverage={crossed_report['covered']:.3f}, "
                f"training={crossed_report['silhouette']} ring={crossed_report['ring_iou']}, "
                f"cards={crossed_report['cards']}")
            if decide.fit_passes(crossed_report['covered'], crossed_report['silhouette'], crossed_report['ring_iou']):
                shape, report, kind = crossed_shape, crossed_report, 'crossed'
    if shape is not None:
        shape['per_object'] = group.per_object
        shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
        report['held_out'] = score_views(src, group, shape, query, views.held_out, keep_alpha, views.face_lens)
        report['max_horizontal_normal'] = float(np.linalg.norm(shape['normals'][:, (0, 2)], axis=1).max())
    held_out = report.get('held_out') or {}
    label = src.object_names[int(first.object_name)] if group.per_object else src.names[group.material]
    log(f"cards: {src.names[group.material]} ({label}, {len(group.copies)} copies): "
        f"kind={kind or 'rejected'}, training={report['silhouette']} ring={report['ring_iou']} "
        f"held-out={held_out.get('iou')}, cards={report['cards']}, "
        f"max horizontal normal={report.get('max_horizontal_normal')}")
    report.update(kind=kind, group=label,
                  source_objects=tuple(int(copy.object_name) for copy in group.copies) if group.per_object else ())
    report['probes'] = views.record
    return shape, report


def bake_shape(src, material, sampled, weights, batches, query, epsilon, *, measure_silhouettes):
    """Bake batch by batch until coverage and silhouette pass, or selection is exhausted."""
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    points, _, area = sampled
    weighted_area = area * weights
    represented = np.zeros(len(points), bool)
    target = CARD_COVERED_MIN
    selected = next(batches)
    long_sides = []
    positions, colours, masks, planes = [], [], [], []
    texel_size = None
    splits = 0
    scored_count = 0
    shape, silhouette, ring_iou = None, None, None
    while True:
        long_sides.extend(max(card['hi'] - card['lo']) for card in selected)
        cards, new_splits = split_cards(selected, texel_size=texel_size)
        splits += new_splits
        if cards:
            texel_size = cards[0]['texel_size']
        for card in cards:
            baked = bake_card(card, query)
            if baked is None:
                continue
            card, mask, albedo, coverage = baked
            relative = points - card['c']
            projected = np.column_stack([relative @ card['a'], relative @ card['b']])
            inside = (projected >= card['lo']).all(axis=1) & (projected <= card['hi']).all(axis=1)
            if not card.get('silhouette'):
                depth = relative @ card['n']
                inside &= (depth >= card['depth'][0]) & (depth <= card['depth'][1])
            mask_size = np.array(mask.shape[::-1])
            texels = ((projected[inside] - card['lo']) / (card['hi'] - card['lo']) * mask_size).astype(int)
            texels = np.minimum(texels, mask_size - 1)
            represented[inside] |= mask[texels[:, 1], texels[:, 0]]
            xy = card['lo'] + QUAD_CORNERS * (card['hi'] - card['lo'])
            positions.append(card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b'])
            rgb = corner_colours(mask, albedo, coverage)
            colours.append(rgb * (np.asarray(kd) if src.textures[material] is not None else
                                  albedo_from_uv(None, kd, rgb, None)))
            masks.append(mask)
            planes.append(card)
        covered = share(weighted_area, represented)
        if decide.coverage_passes(covered) and len(masks) != scored_count:
            shape = masked_shape(name, material, positions, colours, masks, planes)
            silhouette, ring_iou = measure_silhouettes(shape)
            scored_count = len(masks)
        if decide.fit_passes(covered, silhouette, ring_iou):
            break
        target += max(0., CARD_COVERED_MIN - covered)
        try:
            selected = batches.send(target)
        except StopIteration:
            break
    if len(masks) != scored_count:
        shape = masked_shape(name, material, positions, colours, masks, planes)
        silhouette, ring_iou = measure_silhouettes(shape)
    distribution = (dict(zip(SIDE_PERCENTILES, np.percentile(long_sides, list(SIDE_PERCENTILES.values())).tolist()))
                    if long_sides else {})
    log("cards: long side before splitting (model units): " +
        ", ".join(f"{key}={value:.3f}" for key, value in distribution.items()))
    textures = [] if shape is None else shape['pages']
    count = len(positions)
    split_count = len(long_sides) + splits
    report = dict(candidates=len(long_sides), split_cards=split_count, cards=count,
                  triangles=count * len(QUAD_TRIANGLES), splits=splits, long_sides=distribution,
                  covered=covered, silhouette=silhouette, ring_iou=ring_iou,
                  covered_area=share(area, represented), epsilon=epsilon,
                  seen_area=float(weighted_area.sum()), opaque_area=float(area.sum()),
                  pages=len(textures), texture_bytes=sum(len(pack_ltex(texture)) for texture in textures),
                  texel_size=texel_size)
    log(f"cards: epsilon={epsilon}, covered={report['covered']:.3f}, "
        f"{len(long_sides)} selected, {split_count} after splitting, {count} baked, "
        f"{report['triangles']} triangles, {splits} splits, "
        f"{len(textures)} MASK1 pages, {report['texture_bytes']} texture bytes")
    return shape, report


def masked_shape(name, material, positions, colours, masks, planes):
    """Pack a snapshot of the baked quads for scoring and mesh emission."""
    pages, rects = pack_pages(masks)
    textures = [mask_texture(page, CARD_MIP_LEVELS) for page in pages]
    # Keep the max corner inside the last texel: the next UV unit samples the empty page border.
    uvs = np.concatenate([QUAD_CORNERS * [width * UV_SCALE - 1, height * UV_SCALE - 1] +
                          [x * UV_SCALE, y * UV_SCALE] for page, x, y, width, height in rects])
    p = np.concatenate(positions)
    t = np.concatenate([QUAD_TRIANGLES + k * len(QUAD_CORNERS) for k in range(len(positions))])
    labels = np.full(len(t), material)
    normal = np.repeat([card['n'] for card in planes], len(QUAD_CORNERS), axis=0)
    return dict(positions=p, tris=t, materials=labels, normals=normal, albedo=np.concatenate(colours),
                vertex_uvs=uvs, pages=textures, page_of_card=[r[0] for r in rects],
                name=name, rule=dict(match=dict(material=name)),
                labels=labels)


def carded(src, settings, scene, rules):
    """Accepted (group, shape, report) rows and reports, sharing the full-source alpha query."""
    if settings.cards is None:
        return [], {}
    query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))

    material_probes = {}

    def make(group):
        if group.material not in material_probes:
            material_probes[group.material], _ = material_views(src, group.material, settings, scene, query=query)
        return make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                          views=material_probes[group.material], query=query)

    return decide.carded(src, settings, rules, make)


def material_views(src, material, settings, scene, *, query=None):
    """Target one material through the unmasked alpha-tested source, using the shared probe selection."""
    camera = getattr(getattr(scene, 'camera', None), 'component', None)
    region = None if camera is None else camera.region
    near = None if camera is None else camera.near_z
    options = settings.fit.probes
    spacing = None if options is None else options.spacing
    query = (RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
             if query is None else query)
    views = probes.select(src.p, src.tri_v, region, near, spacing, PROBE_SEED, query=query,
                          targets=src.tri_m == material)
    if region is not None:
        views.record['camera_floor'] = region[0][1]
    return views, query

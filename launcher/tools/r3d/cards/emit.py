"""Build a card shape with vertex light, page UVs and MASK1 textures."""

import numpy as np

from r3d import log
from r3d.cards.bake import bake_card, corner_colours
from r3d.cards.choose import card_batches, material_samples, probe_weights, split_cards
from r3d.cards import decide
from r3d.cards.pages import PAGE_SIDE
from r3d.mesh_source import with_triangles
from r3d.obj import Texture
from r3d.objects.instances import place
from r3d.poses import camera_rays
from r3d.reference_set import PROBE_SEED
from r3d.views import probes
from r3d.cards import (CARD_COVERED_MIN, CARD_MIP_LEVELS, CARD_RADIUS, CARD_SLAB_DOUBLINGS,
                       PROBE_WEIGHT_FLOOR)
from r3d.cards.pages import pack_pages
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
    # Reuse the candidate draw across doubling steps so they compare the same planes.
    state = rng.bit_generator.state
    best = None
    for rung in range(CARD_SLAB_DOUBLINGS + 1):
        scale = 2 ** rung
        epsilon = settings.epsilon * scale
        rng.bit_generator.state = state
        batches = card_batches(sampled, rng, weights=weights, epsilon=epsilon,
                               radius=CARD_RADIUS * scale, area_cost=settings.area_cost)
        shape, report = bake_shape(src, group.material, sampled, weights, batches, card_query, epsilon)
        if best is None or report['covered'] > best[1]['covered']:
            best = shape, report
        if decide.coverage_passes(report['covered']):
            break
    shape, report = best
    if shape is not None:
        shape['per_object'] = group.per_object
        shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
        report['held_out'] = score_views(src, group, shape, query, views.held_out, keep_alpha, views.face_lens)
    report['probes'] = views.record
    return shape, report


def bake_shape(src, material, sampled, weights, batches, query, epsilon):
    """Bake batch by batch until the masks pass the coverage gate or selection is exhausted."""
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
            depth = relative @ card['n']
            projected = np.column_stack([relative @ card['a'], relative @ card['b']])
            inside = ((depth >= card['depth'][0]) &
                      (depth <= card['depth'][1]) &
                      (projected >= card['lo']).all(axis=1) & (projected <= card['hi']).all(axis=1))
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
        if decide.coverage_passes(covered):
            break
        target += CARD_COVERED_MIN - covered
        try:
            selected = batches.send(target)
        except StopIteration:
            break
    distribution = (dict(zip(SIDE_PERCENTILES, np.percentile(long_sides, list(SIDE_PERCENTILES.values())).tolist()))
                    if long_sides else {})
    log("cards: long side before splitting (model units): " +
        ", ".join(f"{key}={value:.3f}" for key, value in distribution.items()))
    pages, rects = pack_pages(masks)
    textures = [mask_texture(page, CARD_MIP_LEVELS) for page in pages]
    # Keep the max corner inside the last texel: the next UV unit samples the empty page border.
    uvs = np.concatenate([QUAD_CORNERS * [width * UV_SCALE - 1, height * UV_SCALE - 1] +
                          [x * UV_SCALE, y * UV_SCALE] for page, x, y, width, height in rects]) if rects else []
    count = len(positions)
    split_count = len(long_sides) + splits
    report = dict(candidates=len(long_sides), split_cards=split_count, cards=count,
                  triangles=count * len(QUAD_TRIANGLES), splits=splits, long_sides=distribution,
                  covered=covered, covered_area=share(area, represented), epsilon=epsilon,
                  seen_area=float(weighted_area.sum()), opaque_area=float(area.sum()),
                  pages=len(pages), texture_bytes=sum(len(pack_ltex(texture)) for texture in textures),
                  texel_size=texel_size)
    log(f"cards: epsilon={epsilon:g}, covered={report['covered']:.3f}, "
        f"{len(long_sides)} selected, {split_count} after splitting, {count} baked, "
        f"{report['triangles']} triangles, {splits} splits, "
        f"{len(pages)} MASK1 pages, {report['texture_bytes']} texture bytes")
    if not count:
        return None, report
    p = np.concatenate(positions)
    t = np.concatenate([QUAD_TRIANGLES + k * len(QUAD_CORNERS) for k in range(count)])
    labels = np.full(len(t), material)
    normal = np.repeat([card['n'] for card in planes], len(QUAD_CORNERS), axis=0)
    shape = dict(positions=p, tris=t, materials=labels, normals=normal, albedo=np.concatenate(colours),
                 vertex_uvs=np.asarray(uvs), pages=textures, page_of_card=[r[0] for r in rects],
                 name=name, rule=dict(match=dict(material=name)),
                 labels=labels)
    return shape, report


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
    return views, query


def score_views(src, group, shape, query, faces, keep_alpha, face_lens):
    """Held-out silhouette IoU, precision and recall, with source geometry outside the group still occluding the cards."""
    if not faces:
        return None
    textures = list(src.textures)
    for page in shape['pages']:
        rgba = np.ones((PAGE_SIDE, PAGE_SIDE, 4))
        rgba[..., 3] = page.levels[0]
        textures.append(Texture.from_levels([rgba]))
    positions = np.concatenate([place(shape['positions'], copy.linear, copy.position) for copy in group.copies])
    faces_per_copy = shape['tris']
    stride = len(shape['positions'])
    tris = np.concatenate([(faces_per_copy[:, ::-1] if copy.mirrored else faces_per_copy) + k * stride
                           for k, copy in enumerate(group.copies)])
    other = np.ones(len(src.tri_v), bool)
    other[group.triangle_ids(src)] = False
    uvs = shape['vertex_uvs'] / (UV_SCALE * PAGE_SIDE)
    uvs = np.column_stack([uvs[:, 0], 1 - uvs[:, 1]])
    candidate = with_triangles(src, p=np.concatenate([src.p, positions]),
                                uv=np.concatenate([src.uv, np.tile(uvs, (len(group.copies), 1))]), textures=textures,
                                tri_v=np.concatenate([src.tri_v[other], tris + len(src.p)]),
                                tri_t=np.concatenate([src.tri_t[other], tris + len(src.uv)]),
                                tri_m=np.concatenate([src.tri_m[other],
                                                      np.tile(np.repeat(shape['page_of_card'], len(QUAD_TRIANGLES)),
                                                              len(group.copies)) +
                                                      len(src.textures)]))
    predicted = RayQuery(candidate.p, candidate.tri_v, hit_filter=AlphaTest(candidate, keep_alpha))
    intersection = union = expected_count = predicted_count = 0
    for pose in faces:
        origins, directions = camera_rays(probes.SELECT_SIZE, probes.SELECT_SIZE, face_lens, pose[:3], pose[3:], 1)
        hit, _, tri = query.first_hits(origins, directions)
        expected = hit & ~other[np.where(hit, tri, 0)]
        hit, _, tri = predicted.first_hits(origins, directions)
        actual = hit & (candidate.tri_m[np.where(hit, tri, 0)] >= len(src.textures))
        intersection += int(np.count_nonzero(expected & actual))
        union += int(np.count_nonzero(expected | actual))
        expected_count += int(np.count_nonzero(expected))
        predicted_count += int(np.count_nonzero(actual))
    return dict(faces=len(faces), intersection=intersection, union=union,
                expected=expected_count, predicted=predicted_count,
                iou=intersection / union if union else None,
                precision=intersection / predicted_count if predicted_count else None,
                recall=intersection / expected_count if expected_count else None)

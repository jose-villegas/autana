"""Build a card shape with vertex light, page UVs and MASK1 textures."""

import numpy as np

from r3d import log
from r3d.cards.bake import bake_card, corner_colours
from r3d.cards.choose import card_batches, material_samples, probe_weights, split_cards
from r3d.cards import decide
from r3d.import_settings import active_mesh_rules
from r3d.mesh_source import alpha_kept_source, with_triangles
from r3d.objects.instances import place
from r3d.process_budget import NULL_RECORDER
from r3d.reference_set import PROBE_SEED
from r3d.views import probes
from r3d.cards import (CARD_COVERED_MIN, CARD_MATCH_OBJECTS, CARD_MIP_LEVELS, CARD_RADIUS, CARD_SLAB_DOUBLINGS,
                       PROBE_WEIGHT_FLOOR)
from r3d.cards.pages import PAGE_SIDE, pack_pages
from r3d.cards.volume import crossed_cards, crossed_planes, ring_views, score_views, silhouette_iou
from r3d.texture.texture_asset import cut_texture, mask_texture, pack_ltex
from r3d.texture.uv_transfer import UV_SHIFT
from r3d.light import AlphaTest, albedo_from_uv
from r3d.ray_query import RayQuery

QUAD_TRIANGLES = np.array([[0, 1, 2], [2, 1, 3]])
QUAD_CORNERS = np.array([[0, 0], [1, 0], [0, 1], [1, 1]])
UV_SCALE = 1 << UV_SHIFT
SIDE_PERCENTILES = dict(min=0, median=50, p90=90, max=100)


def card_rules(src, settings, *, carve, recorder=NULL_RECORDER):
    """Resolve card grouping rules on the source triangles that survive the alpha cut."""
    with recorder.step("alpha mask", len(src.tri_v)) as step:
        kept_src, keep = alpha_kept_source(src, settings.alpha_keep)
        step["triangles_out"] = len(kept_src.tri_v)
    return kept_src, keep, active_mesh_rules(kept_src, settings, carve=carve)


def share(weight, chosen):
    """`chosen`'s share of the total `weight`, 0 when there is none."""
    total = weight.sum()
    return float(weight[chosen].sum() / total) if total else 0.0


def make_shape(src, group, settings, seed, keep_alpha, *, views, query):
    ids = group.triangles
    sub, rng, (points, normals, area, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    sampled = points[opaque], normals[opaque], area[opaque]
    triangle_owners = src.tri_o[ids]
    owners = triangle_owners[hits[opaque]]
    first = group.copies[0]
    repeated = len(group.copies) > 1
    near_floor = PROBE_WEIGHT_FLOOR * views.record['spacing']
    local_points = place(sampled[0] - first.position, first.linear.T, 0.0)
    weights = probe_weights(sampled[0], views.training, query, views.face_lens, near_floor=near_floor)
    by_copy = {int(first.object_name): weights} if repeated else {}
    for copy in group.copies[1:]:
        world = place(local_points, copy.linear, copy.position)
        by_copy[int(copy.object_name)] = probe_weights(world, views.training, query, views.face_lens,
                                                       near_floor=near_floor)
    group_objects = list(by_copy) if repeated else np.unique(triangle_owners).tolist()
    material_objects = np.unique(src.tri_o[src.tri_m == group.material])
    name = src.names[group.material]
    state = rng.bit_generator.state

    def fit(objects, epsilon, scale):
        kept = np.isin(owners, objects) if not repeated else np.ones(len(owners), bool)
        active_ids = ids[np.isin(triangle_owners, objects)] if not repeated else ids
        active_samples = sampled if kept.all() else tuple(values[kept] for values in sampled)
        active_group = group.keeping(objects) if repeated else group
        active_copies = active_group.copies
        copy_weights = {obj: by_copy[obj] for obj in objects} if repeated else {}
        active_weights = weights if kept.all() else weights[kept]
        if repeated:
            active_weights = sum(copy_weights.values())
        active_source = sub if len(active_ids) == len(ids) else with_triangles(
            src, src.tri_v[active_ids], src.tri_t[active_ids], src.tri_m[active_ids])
        card_query = RayQuery(active_source.p, active_source.tri_v, hit_filter=AlphaTest(active_source, keep_alpha))
        match = dict(material=name)
        if len(objects) < len(material_objects):
            match[CARD_MATCH_OBJECTS] = sorted(src.object_names[obj] for obj in objects)
        ring_points = active_samples[0]
        if active_copies[0] is not first:
            ring_first = active_copies[0]
            ring_points = place(local_points, ring_first.linear, ring_first.position)
        ring = ring_views(ring_points, active_samples[2], active_copies, views.training, views.record.get('camera_floor'))

        def measure_silhouettes(shape):
            local = place(shape['positions'] - first.position, first.linear.T, 0.0)
            placed = shape | {'positions': local, 'rule': dict(match=match)}
            return tuple(silhouette_iou(src, active_group, placed, query, faces, keep_alpha, views.face_lens)
                         for faces in (views.training, ring))

        def measure_spill(points, pixel_area):
            if repeated:
                local = place(points - first.position, first.linear.T, 0.0)
                points = np.concatenate([place(local, copy.linear, copy.position) for copy in active_copies])
                pixel_area = np.tile(pixel_area, len(active_copies))
            targets = decide.replaced_triangles(src, [match])
            visible, missing = probe_weights(points, views.training, query, views.face_lens,
                                             near_floor=near_floor, targets=targets)
            total = visible @ pixel_area
            return float((missing @ pixel_area) / total) if total else 0.0

        if epsilon is None:
            cards = crossed_cards(active_samples[0], active_samples[2], active_source.p[active_source.tri_v].reshape(-1, 3))
            if not cards:
                return None, None
            batches = (batch for batch in (cards,))
        else:
            rng.bit_generator.state = state
            extra_planes = crossed_planes(active_samples[0], active_samples[2])
            batches = card_batches(active_samples, rng, weights=active_weights, epsilon=epsilon,
                                   radius=CARD_RADIUS * scale, area_cost=settings.area_cost, extra_planes=extra_planes)
        shape, report = bake_shape(src, group.material, active_ids, active_samples, active_weights, batches,
                                   card_query, epsilon, owners=owners[kept], copy_weights=copy_weights,
                                   measure_silhouettes=measure_silhouettes, measure_spill=measure_spill)
        if shape is not None:
            shape['rule'] = dict(match=match)
        return shape, report

    def fit_covered(epsilon, scale):
        objects = group_objects
        while True:
            shape, report = fit(objects, epsilon, scale)
            if report is None:
                return None, None
            covered = decide.covered_objects(report['object_coverage'])
            report['objects_kept'] = covered
            if not covered or len(covered) == len(objects):
                return (shape if covered else None), report
            objects = covered

    best_rank = ()
    for rung in range(CARD_SLAB_DOUBLINGS + 1):
        scale = 2 ** rung
        shape, report = fit_covered(settings.epsilon * scale, scale)
        if shape is not None and decide.fit_passes(report):
            best = shape, report
            break
        rank = (len(report['objects_kept']), report['covered'])
        if rank > best_rank:
            best, best_rank = (shape, report), rank
    shape, report = best
    kind = 'fit' if shape is not None and decide.fit_passes(report) else None
    if not decide.volume_passes(report['silhouette'], report['ring_iou']):
        crossed_shape, crossed_report = fit_covered(None, None)
        if crossed_shape is not None and decide.fit_passes(crossed_report):
            shape, report, kind = crossed_shape, crossed_report, 'crossed'
    if shape is not None:
        shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
        shape['normals'] = place(shape['normals'], first.linear.T, 0.0)
        report['max_horizontal_normal'] = float(np.linalg.norm(shape['normals'][:, (0, 2)], axis=1).max())
    if kind is not None:
        active_group = group.keeping(report['objects_kept']) if repeated else group
        report['held_out'] = score_views(src, active_group, shape, query, views.held_out, keep_alpha, views.face_lens)
    label = src.object_names[int(first.object_name)] if len(group_objects) < len(material_objects) or repeated else name
    log(f"cards: {name} ({label}): kind={kind or 'rejected'}, training={report['silhouette']} "
        f"ring={report['ring_iou']}, held-out={(report.get('held_out') or {}).get('iou')}, cards={report['cards']}")
    report.update(kind=kind, group=label, object_count=len(group_objects), probes=views.record)
    return shape, report


def bake_shape(src, material, ids, sampled, weights, batches, query, epsilon, *, owners, measure_silhouettes,
               measure_spill, copy_weights=None):
    """Bake batches and measure per-object coverage, silhouette and spill."""
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    points, _, area = sampled
    weighted_area = area * weights
    objects = list(copy_weights) if copy_weights else np.unique(src.tri_o[ids]).tolist()
    if copy_weights:
        object_samples = np.stack([area * copy_weights[obj] for obj in objects])
        object_area = object_samples.sum(axis=1)
    else:
        object_area = np.bincount(owners, weights=weighted_area, minlength=len(src.object_names))[objects]
    total_area = object_area.sum()
    represented = np.zeros(len(points), bool)
    target = CARD_COVERED_MIN
    selected = next(batches)
    long_sides = []
    positions, colours, masks, planes = [], [], [], []
    texel_points, texel_areas = [], []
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
            card, mask, albedo, coverage, _ = baked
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
            quad, rgb = card_corners(card, mask, albedo, coverage, kd, src.textures[material])
            positions.append(quad)
            colours.append(rgb)
            masks.append(mask)
            planes.append(card)
            y, x = np.nonzero(mask)
            extent = card['hi'] - card['lo']
            xy = card['lo'] + (np.column_stack([x, y]) + 0.5) * extent / mask_size
            texel_points.append(card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b'])
            texel_areas.append(np.full(len(x), extent.prod() / mask.size))
        if copy_weights:
            represented_area = object_samples[:, represented].sum(axis=1)
        else:
            represented_area = np.bincount(owners[represented], weights=weighted_area[represented],
                                           minlength=len(src.object_names))[objects]
        shortfall = np.maximum(0, CARD_COVERED_MIN * object_area - represented_area).sum()
        if total_area and shortfall == 0 and len(masks) != scored_count:
            shape = masked_shape(name, material, positions, colours, masks, planes)
            silhouette, ring_iou = measure_silhouettes(shape)
            scored_count = len(masks)
            if decide.volume_passes(silhouette, ring_iou):
                break
        target += shortfall / total_area if total_area else CARD_COVERED_MIN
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
    spill = measure_spill(np.concatenate(texel_points), np.concatenate(texel_areas)) if count else 0.0
    coverage = np.divide(represented_area, object_area, out=np.zeros(len(objects)), where=object_area > 0)
    object_coverage = dict(zip(objects, coverage))
    covered = share(weighted_area, represented)
    split_count = len(long_sides) + splits
    report = dict(candidates=len(long_sides), split_cards=split_count, cards=count,
                  triangles=count * len(QUAD_TRIANGLES), splits=splits, long_sides=distribution,
                  covered=covered, silhouette=silhouette, ring_iou=ring_iou, spill=spill,
                  covered_area=share(area, represented), epsilon=epsilon, object_coverage=object_coverage,
                  seen_area=float(total_area), opaque_area=float(area.sum()),
                  pages=len(textures), texture_bytes=sum(len(pack_ltex(texture)) for texture in textures),
                  texel_size=texel_size)
    log(f"cards: epsilon={epsilon}, covered={report['covered']:.3f}, spill={spill:.3f}, "
        f"{len(long_sides)} selected, {split_count} after splitting, {count} baked, "
        f"{report['triangles']} triangles, {splits} splits, "
        f"{len(textures)} MASK1 pages, {report['texture_bytes']} texture bytes")
    return shape, report


def card_corners(card, mask, albedo, coverage, kd, texture):
    """Card positions and linear albedo in quad vertex order."""
    rgb = corner_colours(mask, albedo, coverage)
    return quad_positions(card), rgb * (np.asarray(kd) if texture is not None else albedo_from_uv(None, kd, rgb, None))


def quad_positions(card):
    xy = card['lo'] + QUAD_CORNERS * (card['hi'] - card['lo'])
    return card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b']


def cut_shape(name, material, masks, colours, planes, first, *, side=None):
    """Pack lit texels into the same atlas layout used by geometry cards."""
    return cut_batches(name, material, [(masks, colours, planes)], first, side=side)


def cut_batches(name, material, batches, first, *, side=None):
    """Emit packed pages for each batch while keeping the quads in view order."""
    positions, planes, textures, rects = [], [], [], []
    for masks, colours, cards in batches:
        pages, packed = pack_pages(masks, side=side)
        offset = len(textures)
        for page_index, page in enumerate(pages):
            rgb = np.zeros((*page.shape, 3))
            for colour, (index, x, y, width, height) in zip(colours, packed, strict=True):
                if index == page_index:
                    rgb[y:y + height, x:x + width] = colour
            textures.append(cut_texture(page, rgb, CARD_MIP_LEVELS))
        rects.extend((offset + page, x, y, width, height) for page, x, y, width, height in packed)
        positions.extend(quad_positions(card) for card in cards)
        planes.extend(cards)
    shape = page_shape(name, material, positions, planes, textures, rects)
    shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0)
    shape['normals'] = place(shape['normals'], first.linear.T, 0)
    return shape


def masked_shape(name, material, positions, colours, masks, planes, *, side=PAGE_SIDE):
    """Pack a snapshot of the baked quads for scoring and mesh emission."""
    pages, rects = pack_pages(masks, side=side)
    textures = [mask_texture(page, CARD_MIP_LEVELS, keep_any=side is None) for page in pages]
    return dict(page_shape(name, material, positions, planes, textures, rects), albedo=np.concatenate(colours))


def page_shape(name, material, positions, planes, textures, rects):
    # Keep the max corner inside the last texel: the next UV unit samples the empty page border.
    uvs = np.concatenate([QUAD_CORNERS * [width * UV_SCALE - 1, height * UV_SCALE - 1] +
                          [x * UV_SCALE, y * UV_SCALE] for page, x, y, width, height in rects])
    p = np.concatenate(positions)
    t = np.concatenate([QUAD_TRIANGLES + k * len(QUAD_CORNERS) for k in range(len(positions))])
    labels = np.full(len(t), material)
    normal = np.repeat([card['n'] for card in planes], len(QUAD_CORNERS), axis=0)
    return dict(positions=p, tris=t, materials=labels, normals=normal,
                vertex_uvs=uvs, pages=textures, page_of_card=[r[0] for r in rects],
                name=name, rule=dict(match=dict(material=name)),
                labels=labels)


def page_uvs(corners, rect):
    """Map normalized vertices to an atlas rectangle in fixed-point texel units."""
    _, x, y, width, height = rect
    # Keep the max corner inside the last texel.
    return corners * [width * UV_SCALE - 1, height * UV_SCALE - 1] + [x * UV_SCALE, y * UV_SCALE]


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

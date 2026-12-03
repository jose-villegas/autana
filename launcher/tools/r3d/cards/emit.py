"""Build a card shape with vertex light, page UVs and MASK1 textures."""

import numpy as np

from r3d import log
from r3d.cards.bake import bake_card, corner_colours
from r3d.cards.choose import card_batches, material_samples, probe_weights, split_cards
from r3d.cards import decide
from r3d.cards.pages import PAGE_SIDE
from r3d.mesh_source import with_triangles
from r3d.obj import Texture
from r3d.poses import camera_rays
from r3d.reference_set import PROBE_SEED
from r3d.views import probes
from r3d.cards import (CARD_COVERED_MIN, CARD_MATCH_OBJECTS, CARD_MIP_LEVELS, CARD_RADIUS, CARD_SLAB_DOUBLINGS,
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


def make_shape(src, material, settings, seed, keep_alpha, *, views, query):
    ids = np.flatnonzero(src.tri_m == material)
    sub, rng, (points, normals, area, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    sampled = points[opaque], normals[opaque], area[opaque]
    triangle_owners = src.tri_o[ids]
    owners = triangle_owners[hits[opaque]]
    weights = probe_weights(sampled[0], views.training, query, views.face_lens,
                            near_floor=PROBE_WEIGHT_FLOOR * views.record['spacing'])
    material_query = RayQuery(sub.p, sub.tri_v, hit_filter=AlphaTest(sub, keep_alpha))
    # Reuse the candidate draw across doubling steps so they compare the same planes.
    state = rng.bit_generator.state
    best_rank = ()
    for rung in range(CARD_SLAB_DOUBLINGS + 1):
        scale = 2 ** rung
        epsilon = settings.epsilon * scale
        active_ids, active_samples, active_weights = ids, sampled, weights
        active_owners, card_query = owners, material_query
        while True:
            rng.bit_generator.state = state
            batches = card_batches(active_samples, rng, weights=active_weights, epsilon=epsilon,
                                   radius=CARD_RADIUS * scale, area_cost=settings.area_cost)
            shape, report = bake_shape(src, material, active_ids, active_samples, active_weights, batches,
                                       card_query, epsilon, owners=active_owners, views=views, source_query=query)
            objects = decide.covered_objects(report['object_coverage'])
            if not objects or len(objects) == len(report['object_coverage']):
                break
            active_ids = ids[np.isin(triangle_owners, objects)]
            keep = np.isin(owners, objects)
            active_samples = tuple(values[keep] for values in sampled)
            active_weights, active_owners = weights[keep], owners[keep]
            remaining = with_triangles(src, src.tri_v[active_ids], src.tri_t[active_ids], src.tri_m[active_ids])
            card_query = RayQuery(remaining.p, remaining.tri_v, hit_filter=AlphaTest(remaining, keep_alpha))
        report['objects_kept'] = objects
        if not objects:
            shape = None
        if shape is not None and decide.slab_passes(report):
            best = shape, report
            break
        rank = (len(objects) if shape is not None else 0, report['covered'])
        if rank > best_rank:
            best, best_rank = (shape, report), rank
    shape, report = best
    if shape is not None:
        if len(report['objects_kept']) < len(np.unique(triangle_owners)):
            shape['rule']['match'][CARD_MATCH_OBJECTS] = sorted(src.object_names[obj] for obj in report['objects_kept'])
        report['held_out'] = score_views(src, shape, query, views.held_out, keep_alpha, views.face_lens)
    report['probes'] = views.record
    return shape, report


def bake_shape(src, material, ids, sampled, weights, batches, query, epsilon, *, owners, views, source_query):
    """Bake batches until the masks cover each visible object or selection is exhausted."""
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    points, _, area = sampled
    weighted_area = area * weights
    object_area = np.bincount(owners, weights=weighted_area, minlength=len(src.object_names))
    total_area = object_area.sum()
    represented = np.zeros(len(points), bool)
    target = CARD_COVERED_MIN
    selected = next(batches)
    long_sides = []
    positions, colours, masks, planes = [], [], [], []
    texel_points, texel_areas = [], []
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
            y, x = np.nonzero(mask)
            extent = card['hi'] - card['lo']
            xy = card['lo'] + (np.column_stack([x, y]) + 0.5) * extent / mask_size
            texel_points.append(card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b'])
            texel_areas.append(np.full(len(x), extent.prod() / mask.size))
        represented_area = np.bincount(owners[represented], weights=weighted_area[represented], minlength=len(object_area))
        shortfall = np.maximum(0, CARD_COVERED_MIN * object_area - represented_area).sum()
        if total_area and shortfall == 0:
            break
        target += shortfall / total_area if total_area else CARD_COVERED_MIN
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
    if count:
        targets = np.zeros(len(src.tri_v), bool)
        targets[ids] = True
        visible, missing = probe_weights(np.concatenate(texel_points), views.training, source_query,
                                         views.face_lens, near_floor=PROBE_WEIGHT_FLOOR * views.record['spacing'],
                                         targets=targets)
        pixel_area = np.concatenate(texel_areas)
        total = visible @ pixel_area
        spill = float((missing @ pixel_area) / total) if total else 0.0
    else:
        spill = 0.0
    object_coverage = {int(obj): float(represented_area[obj] / object_area[obj]) if object_area[obj] else 0.0
                       for obj in np.unique(src.tri_o[ids])}
    covered = share(weighted_area, represented)
    split_count = len(long_sides) + splits
    report = dict(candidates=len(long_sides), split_cards=split_count, cards=count,
                  triangles=count * len(QUAD_TRIANGLES), splits=splits, long_sides=distribution,
                  covered=covered, covered_area=share(area, represented), epsilon=epsilon, spill=spill,
                  object_coverage=object_coverage,
                  pages=len(pages), texture_bytes=sum(len(pack_ltex(texture)) for texture in textures),
                  texel_size=texel_size)
    log(f"cards: epsilon={epsilon:g}, covered={report['covered']:.3f}, spill={spill:.3f}, "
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
                 owner=str(src.tri_o[ids[0]]), labels=labels)
    return shape, report


def carded(src, settings, scene):
    """Accepted (material, shape, report) rows and reports, sharing the full-source alpha query."""
    if settings.cards is None:
        return [], {}
    query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))

    def make(material):
        views, _ = material_views(src, material, settings, scene, query=query)
        return make_shape(src, material, settings.cards, settings.seed, settings.alpha_keep,
                          views=views, query=query)

    return decide.carded(src, settings, make)


def material_views(src, material, settings, scene, *, query=None):
    """Target one material through the unmasked alpha-tested source, using the shared probe selection."""
    camera = None if scene is None or scene.camera is None else scene.camera.components['camera']
    region = None if camera is None else camera.region
    near = None if camera is None else camera.near_z
    options = settings.fit.probes
    spacing = None if options is None else options.spacing
    query = (RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
             if query is None else query)
    views = probes.select(src.p, src.tri_v, region, near, spacing, PROBE_SEED, query=query,
                          targets=src.tri_m == material)
    return views, query


def score_views(src, shape, query, faces, keep_alpha, face_lens):
    """Held-out silhouette IoU, precision and recall, with the remaining source still occluding the cards."""
    if not faces:
        return None
    textures = list(src.textures)
    for page in shape['pages']:
        rgba = np.ones((PAGE_SIDE, PAGE_SIDE, 4))
        rgba[..., 3] = page.levels[0]
        textures.append(Texture.from_levels([rgba]))
    tris = np.concatenate([QUAD_TRIANGLES + k * len(QUAD_CORNERS) for k in range(len(shape['page_of_card']))])
    other = ~decide.replaced_triangles(src, [shape['rule']['match']])
    uvs = shape['vertex_uvs'] / (UV_SCALE * PAGE_SIDE)
    uvs = np.column_stack([uvs[:, 0], 1 - uvs[:, 1]])
    candidate = with_triangles(src, p=np.concatenate([src.p, shape['positions']]),
                                uv=np.concatenate([src.uv, uvs]), textures=textures,
                                tri_v=np.concatenate([src.tri_v[other], tris + len(src.p)]),
                                tri_t=np.concatenate([src.tri_t[other], tris + len(src.uv)]),
                                tri_m=np.concatenate([src.tri_m[other],
                                                      np.repeat(shape['page_of_card'], len(QUAD_TRIANGLES)) +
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

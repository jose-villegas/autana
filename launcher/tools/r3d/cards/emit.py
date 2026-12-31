"""Build a card shape with vertex light, page UVs and MASK1 textures."""

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from r3d import log
from r3d.cards.bake import MIN_TEXELS, QUAD_TRIANGLES, bake_card, corner_colours, silhouette_rule
from r3d.cards.choose import card_batches, material_samples, probe_weights, residual_batches, split_cards
from r3d.cards import clumps, decide
from r3d.cards.switch_inputs import bake_inputs
from r3d.geometry import compact, face_normals
from r3d.import_settings import active_mesh_rules, seal_camera
from r3d.mesh_source import alpha_kept_source, with_triangles
from r3d.objects.instances import place
from r3d.stage_progress import progressed
from r3d.worker_pool import NULL_RECORDER
from r3d.poses import focal_px
from r3d.reference_set import PROBE_SEED, probe_views
from r3d.views import probes
from r3d.cards import (CARD_COVERED_MIN, CARD_MATCH_EXCLUDE_UNITS, CARD_MATCH_OBJECTS, CARD_MATCH_UNIT,
                       CARD_MIP_LEVELS, CARD_RADIUS, CARD_SLAB_DOUBLINGS, IMPOSTOR_MAX_DEVIATION_PX, PROBE_WEIGHT_FLOOR,
                       SAMPLES_PER_TRIANGLE, UNIT_SLAB_RETRIES)
from r3d.cards.pages import PAGE_MASK_SIDE, PAGE_SIDE, pack_pages
from r3d.cards.volume import card_prediction, crossed_cards, crossed_planes, ring_views, score_views, silhouette_iou
from r3d.texture.texture_asset import mask_texture, pack_ltex
from r3d.texture.uv_transfer import UV_SHIFT
from r3d.light import AlphaTest, albedo_from_uv
from r3d.ray_query import RayQuery

QUAD_CORNERS = np.array([[0, 0], [1, 0], [0, 1], [1, 1]])
UV_SCALE = 1 << UV_SHIFT
SIDE_PERCENTILES = dict(min=0, median=50, p90=90, max=100)
# A two-face source still needs enough samples to measure its cut-out silhouette.
UNIT_SAMPLE_MIN = 1024
# A bar must retain a supersample even if its width is below one whole texel.
UNIT_TEXEL_PER_BAR_WIDTH = 2
# Most of a clump part's visible weight that may see background. From 0.6 to 0.9 no measured clump changes verdict:
# lower cuts into ragged edges, higher keeps more parts that float.
PART_MISSING_MAX = 0.75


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


def panel_pixel(centre, copies, views, lens):
    """One panel pixel in source units at the nearest training eye to any copy of what has its middle at `centre`."""
    if not len(views.training):
        return np.inf
    first = copies[0]
    local = place(centre[None] - first.position, first.linear.T, 0.)
    centres = np.concatenate([place(local, copy.linear, copy.position) for copy in copies])
    eyes = np.asarray(views.training)[:, :3]
    distance = np.linalg.norm(eyes[:, None] - centres, axis=-1).min()
    panel, _, _ = bake_inputs()
    return distance / focal_px(*panel, lens)


def nearest_pixel(corners, copies, record):
    """One panel pixel in source units where a camera of the region comes nearest to any copy of the shape with these
    `corners`: at its bounding sphere, no nearer than its judging eyes are spaced and never outside the region. The
    judging eyes themselves stand farther off the larger the region is."""
    low, high = corners.min(axis=0), corners.max(axis=0)
    first = copies[0]
    local = place(((low + high) / 2)[None] - first.position, first.linear.T, 0.)
    distance = max(float(np.linalg.norm(high - low)) / 2, record['spacing'])
    if 'region' in record:
        centres = np.concatenate([place(local, copy.linear, copy.position) for copy in copies])
        outside = np.linalg.norm(centres - np.clip(centres, *record['region']), axis=1)
        distance = max(distance, float(outside.min()))
    panel, _, _ = bake_inputs()
    return distance / focal_px(*panel, probes.FACE_LENS)


def unit_epsilon(unit, pixel):
    """Half-depth per panel pixel, bounded by the unit's own half-depth and ray precision."""
    reach = unit.extents[2] if unit.lattice else min(unit.extents[2], IMPOSTOR_MAX_DEVIATION_PX * pixel)
    outer = np.float32(np.abs(unit.centre).max() + np.linalg.norm(unit.extents))
    return reach + float(np.spacing(outer))


def unit_texel(unit, pixel):
    """Bound cutout expansion by half a probe sample spacing, subject to the page size."""
    page_floor = 2 * np.linalg.norm(unit.extents) / PAGE_MASK_SIDE
    if unit.lattice:
        return page_floor
    if not unit.is_row:
        samples, _ = silhouette_rule(True)
        # A hit at the first subsample fills the remaining 2*samples - 1 half-steps of the texel.
        return max(page_floor, pixel / (2 * samples - 1))
    bar_limit = np.inf if not unit.bar_width else UNIT_TEXEL_PER_BAR_WIDTH * unit.bar_width
    return min(bar_limit, max(page_floor, pixel))


def fit_match(src, group, objects):
    """The persistent match and the exact source mask used to score it."""
    if group.unit is not None:
        targets = np.zeros(len(src.tri_v), bool)
        copies = [group.units[obj] for obj in objects]
        match = {}
    else:
        match = dict(material=src.names[group.material])
        targets = src.tri_m == group.material
        material_objects = np.unique(src.tri_o[targets])
        if len(objects) < len(material_objects):
            match[CARD_MATCH_OBJECTS] = sorted(src.object_names[obj] for obj in objects)
            targets &= np.isin(src.tri_o, objects)
        copies = [copy for copy in group.excluded if copy.owner in objects]
    if copies:
        include = group.unit is not None
        key = CARD_MATCH_UNIT if include else CARD_MATCH_EXCLUDE_UNITS
        match[key] = [[src.object_names[copy.owner], copy.ordinal] for copy in copies]
        for copy in copies:
            targets[copy.unit.triangles] = include
    return match, targets


@dataclass(frozen=True)
class CardSampling:
    """Mask resolution and per-triangle colour for a thin unit."""
    texel_size: float
    tints: np.ndarray
    max_side: float | None = None


class CappedCards:
    """A unit's cards, baked as they are chosen until their quads draw more than `cap` triangles. Quads are only
    ever added, so a fit past the cap cannot come back under it."""

    def __init__(self, query, sampling, cap):
        self.query, self.cap = query, cap
        self.sizes = dict(max_side=sampling.max_side, texel_size=sampling.texel_size, min_side=sampling.texel_size)
        self.options = dict(keep=silhouette_rule(True)[1], tints=sampling.tints)
        self.triangles = 0
        self.rows = {}

    @property
    def full(self):
        return self.triangles > self.cap

    def add(self, card):
        """Bake one chosen card and say whether the cards so far are past the cap."""
        pieces, splits = split_cards([card], **self.sizes)
        baked = []
        for piece in pieces:
            baked.append(bake_card(piece, self.query, **self.options))
            if baked[-1] is not None:
                self.triangles += len(QUAD_TRIANGLES)
            if self.full:
                break
        self.rows[id(card)] = card, baked, splits
        return self.full

    def batch(self, selected):
        """The baked pieces of a chosen batch, in the order `split_cards` gives them, and its split count."""
        for card in selected:
            if id(card) not in self.rows:
                self.add(card)
        rows = [self.rows.pop(id(card)) for card in reversed(selected)]
        return [piece for _, baked, _ in rows for piece in baked], sum(splits for _, _, splits in rows)


def sample_weights(group, sampled, query, views):
    first = group.copies[0]
    first_id = int(first.object_name)
    repeated = len(group.copies) > 1
    near_floor = PROBE_WEIGHT_FLOOR * views.record['spacing']
    local_points = place(sampled[0] - first.position, first.linear.T, 0.0)
    weights = probe_weights(sampled[0], views.training, query, views.face_lens, near_floor=near_floor)
    by_copy = {first_id: weights} if repeated else {}
    for copy in group.copies[1:]:
        world = place(local_points, copy.linear, copy.position)
        by_copy[int(copy.object_name)] = probe_weights(world, views.training, query, views.face_lens,
                                                       near_floor=near_floor)
    return weights, by_copy, local_points


def local_shape(shape, report, first):
    if shape is not None:
        shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
        shape['normals'] = place(shape['normals'], first.linear.T, 0.0)
        if 'lit_at' in shape:
            shape['lit_at'] = [(at, np.stack([np.stack([place(view[:, 0] - first.position, first.linear.T, 0.0),
                                                        place(view[:, 1], first.linear.T, 0.0)], axis=1)
                                              for view in spots])) for at, spots in shape['lit_at']]
        report['max_horizontal_normal'] = float(np.linalg.norm(shape['normals'][:, (0, 2)], axis=1).max())


def report_shape(shape, report, name, label, kind, group_objects, views):
    log(f"cards: {name} ({label}): kind={kind or 'rejected'}, training={report['silhouette']} "
        f"ring={report['ring_iou']}, held-out={(report.get('held_out') or {}).get('iou')}, cards={report['cards']}, "
        f"covered={report['covered']:.3f}, spill={report['spill']:.3f}")
    report.update(kind=kind, group=label, object_count=len(group_objects), probes=views.record)
    return shape, report


def make_unit_shape(src, group, settings, seed, keep_alpha, views, query, budget=None):
    """Fit at the nearest eye's slab depth. A miss retries other depths and returns the passing fit with the fewest
    triangles."""
    from r3d.cards.strip import material_tints

    unit, ids = group.unit, group.triangles
    density = max(SAMPLES_PER_TRIANGLE, -(-UNIT_SAMPLE_MIN // len(ids)))
    sub, rng, (points, normals, area, opaque, _) = material_samples(src, ids, keep_alpha, seed, per_triangle=density)
    sampled = points[opaque], normals[opaque], area[opaque]
    weights, by_copy, _ = sample_weights(group, sampled, query, views)
    if by_copy:
        weights = sum(by_copy.values())
    first = group.copies[0]
    first_id = int(first.object_name)
    objects = list(by_copy) or [first_id]
    match, targets = fit_match(src, group, objects)
    ring = ring_views(sampled[0], sampled[2], group.copies, views.training, views.record.get('camera_floor'))
    state = rng.bit_generator.state
    scores = {}

    def measure_silhouettes(shape):
        local = place(shape['positions'] - first.position, first.linear.T, 0.0)
        placed = shape | {'positions': local, 'rule': dict(match=match)}
        args = src, group, placed, query
        prediction = card_prediction(src, group, placed, targets, keep_alpha)
        options = dict(keep_alpha=keep_alpha, face_lens=views.face_lens, targets=targets, prediction=prediction)
        training = score_views(*args, views.training, **options)
        ring_iou = silhouette_iou(*args, ring, **options)
        scores.update(covered=training['recall'] or 0., spill=1 - (training['precision'] or 0.),
                      seen_area=training['expected'])
        if decide.slab_passes(scores) and decide.volume_passes(training['iou'], ring_iou):
            scores['held_out'] = score_views(*args, views.held_out, **options)
        return training['iou'], ring_iou

    pixel = panel_pixel(unit.centre, group.copies, views, views.face_lens)
    radius = max(CARD_RADIUS, 2 * np.linalg.norm(unit.extents))
    bounds = src.p[src.tri_v[ids]].reshape(-1, 3)
    card_query = RayQuery(*compact(sub.p, sub.tri_v), hit_filter=AlphaTest(sub, keep_alpha))
    sampling = CardSampling(unit_texel(unit, pixel), material_tints(src)[src.tri_m[ids]], np.inf if unit.lattice else None)
    cap = decide.unit_triangle_cap(unit, budget, len(src.tri_v))
    label = f"{src.object_names[group.owner(first)]}[{group.units[first_id].ordinal}]"

    def fit(epsilon):
        rng.bit_generator.state = state
        scores.clear()
        capped = CappedCards(card_query, sampling, cap)
        batches = card_batches(sampled, rng, weights=weights, epsilon=epsilon, radius=radius,
                               area_cost=settings.area_cost, extra_planes=crossed_planes(sampled[0], sampled[2]),
                               unit=unit, bounds=bounds, full=capped.add)
        shape, report = bake_shape(src, group.material, ids, sampled, weights, batches, card_query, epsilon,
                                   owners=np.full(len(weights), first_id), measure_silhouettes=measure_silhouettes,
                                   sampling=sampling, capped=capped)
        report['objects_kept'] = objects
        if shape is not None:
            shape['rule'] = dict(match=match)
            report.update(scores)
        local_shape(shape, report, first)
        return report_shape(shape, report, src.names[group.material], label, 'unit', objects, views)

    def passes(row):
        shape, report = row
        return shape is not None and decide.fit_passes(report) and len(shape['tris']) <= cap

    tried = [unit_epsilon(unit, pixel)]
    made = fit(tried[0])
    if passes(made) or not unit.is_row:
        return made
    passing = []
    for scales in UNIT_SLAB_RETRIES:
        for scale in scales:
            # The unit's own depth bounds every slab, so two scales can ask for the same one.
            epsilon = unit_epsilon(unit, pixel * scale)
            if epsilon not in tried:
                tried.append(epsilon)
                passing.extend(filter(passes, [fit(epsilon)]))
        if passing:
            break
    if not passing:
        return made
    shape, report = min(passing, key=lambda row: len(row[0]['tris']))
    log(f"cards: {label} fits at slab half-depths {[row[1]['epsilon'] for row in passing]}, not at {tried[0]:g}")
    return shape, report


def make_shape(src, group, settings, seed, keep_alpha, *, views, query, budget=None, retry=None):
    if group.unit is not None and group.unit.outline is not None:
        from r3d.cards.strip import make_strip

        return make_strip(src, group, keep_alpha, views, query, budget)
    if group.unit is not None:
        return make_unit_shape(src, group, settings, seed, keep_alpha, views, query, budget)
    ids = group.triangles
    limit, surface = retry if retry is not None else (None, material_samples(src, ids, keep_alpha, seed))
    sub, rng, (points, normals, area, opaque, hits) = surface
    sampled = points[opaque], normals[opaque], area[opaque]
    triangle_owners = src.tri_o[ids]
    first = group.copies[0]
    owners = triangle_owners[hits[opaque]]
    weights, by_copy, local_points = sample_weights(group, sampled, query, views)
    repeated = bool(by_copy)
    near_floor = PROBE_WEIGHT_FLOOR * views.record['spacing']
    group_objects = list(by_copy) if repeated else np.unique(triangle_owners).tolist()
    name = src.names[group.material]
    if group.clump and not len(views.training):
        report = dict(clump=True, objects_kept=[], silhouette=None, ring_iou=None, covered=0., covered_area=0., spill=0.,
                      seen_area=0., opaque_area=float(area.sum()), epsilon=None, triangles=0, cards=0, pages=0,
                      texture_bytes=0)
        return report_shape(None, report, name, src.object_names[group.owner(first)], 'unseen', group_objects, views)
    state = rng.bit_generator.state

    def fit(objects, epsilon, scale, layered=None):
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
        match, targets = fit_match(src, active_group, objects)
        ring_points = active_samples[0]
        if active_copies[0] is not first:
            ring_first = active_copies[0]
            ring_points = place(local_points, ring_first.linear, ring_first.position)
        ring = ring_views(ring_points, active_samples[2], active_copies, views.training, views.record.get('camera_floor'))

        def measure_silhouettes(shape):
            local = place(shape['positions'] - first.position, first.linear.T, 0.0)
            placed = shape | {'positions': local, 'rule': dict(match=match)}
            args = src, active_group, placed, query
            # The ring stands without looking: from behind a wall, a residual cluster is a stray pixel in a gap.
            least = 1 if retry is None else probes.MIN_PIXELS
            return (silhouette_iou(*args, views.training, keep_alpha, views.face_lens, targets=targets),
                    silhouette_iou(*args, ring, keep_alpha, views.face_lens, targets=targets, least=least))

        def seen_at(points):
            return probe_weights(points, views.training, query, views.face_lens, near_floor=near_floor, targets=targets)

        def at_copies(points):
            if not repeated:
                return points
            local = place(points - first.position, first.linear.T, 0.0)
            return np.concatenate([place(local, copy.linear, copy.position) for copy in active_copies])

        def support(points):
            """The weights at each point summed over the copies."""
            return [weight.reshape(-1, len(points)).sum(axis=0) for weight in seen_at(at_copies(points))]

        def measure_spill(points, pixel_area):
            if repeated:
                pixel_area = np.tile(pixel_area, len(active_copies))
            visible, missing = seen_at(at_copies(points))
            total = visible @ pixel_area
            return float((missing @ pixel_area) / total) if total else 0.0

        card_query = RayQuery(active_source.p, active_source.tri_v, hit_filter=AlphaTest(active_source, keep_alpha))
        if layered is not None:
            layered.aim(active_source, keep_alpha)
        if retry is not None:
            batches = residual_batches(sampled, rng, active_weights, owners, epsilon=epsilon, limit=limit,
                                       extra_planes=crossed_planes(sampled[0], sampled[2]))
        elif epsilon is None:
            planes = crossed_cards if layered is None else layered.planes
            cards = planes(active_samples[0], active_samples[2], active_source.p[active_source.tri_v].reshape(-1, 3))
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
                                   measure_silhouettes=measure_silhouettes, measure_spill=measure_spill,
                                   support=support if layered or retry is not None else None, capped=layered,
                                   side=PAGE_SIDE if layered is None else clumps.PAGE_SIDE)
        if shape is not None:
            shape['rule'] = dict(match=match)
        return shape, report

    if retry is not None:
        # A residual component gets one slab, without pruning owners or trying another representation.
        shape, report = fit(group_objects, settings.epsilon, 1)
        local_shape(shape, report, first)
        # A copy no training face sees has no say, and takes the cards of the others.
        report['object_coverage'] = {obj: value for obj, value in report['object_coverage'].items()
                                     if not repeated or by_copy[obj].any()}
        report.update(objects_kept=group_objects, kind='fit', group=src.object_names[group.owner(first)],
                      object_count=len(group_objects), probes=views.record)
        return shape, report

    def fit_covered(epsilon, scale, layered=None):
        objects = group_objects
        while True:
            shape, report = fit(objects, epsilon, scale, layered)
            if report is None:
                return None, None
            covered = decide.covered_objects(report['object_coverage'])
            report['objects_kept'] = covered
            if not covered or len(covered) == len(objects):
                return (shape if covered else None), report
            objects = covered

    def slab_or_crossed():
        best_rank = ()
        rungs = ((settings.epsilon * 2 ** rung, 2 ** rung) for rung in range(CARD_SLAB_DOUBLINGS + 1))
        for epsilon, scale in rungs:
            shape, report = fit_covered(epsilon, scale)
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
        return shape, report, kind

    if group.clump:
        rgb = AlphaTest(sub, keep_alpha).rgba(hits, points)[:, :3]
        layer = clumps.triangle_layers(sub, hits, points, area, rgb)
        # The finest sets are no longer than a mask whose texels are a panel pixel where a camera comes nearest.
        texel = nearest_pixel(src.p[src.tri_v[ids]].reshape(-1, 3), group.copies, views.record)

        def fit_sets(part):
            shape, report = fit_covered(None, None, clumps.LayeredCards(layer, part, texel))
            if report is not None:
                report['clump'] = True
            return shape, report

        def passes(shape, report):
            return shape is not None and decide.fit_passes(report)

        shape, report = clumps.coarsest_alike(clumps.coarser_sets(sub, clumps.MASK_TEXELS * texel), fit_sets, passes)
        if shape is not None and repeated:
            report['objects_kept'] = clumps.with_unseen(report['objects_kept'], by_copy)
            match, _ = fit_match(src, group.keeping(report['objects_kept']), report['objects_kept'])
            shape['rule'] = dict(match=match)
        kind = 'clump' if passes(shape, report) else None
    else:
        shape, report, kind = slab_or_crossed()
    local_shape(shape, report, first)
    if kind is not None:
        active_group = group.keeping(report['objects_kept']) if repeated else group
        _, targets = fit_match(src, active_group, report['objects_kept'])
        report['held_out'] = score_views(src, active_group, shape, query, views.held_out, keep_alpha, views.face_lens,
                                         targets=targets)
    material_objects = np.unique(src.tri_o[src.tri_m == group.material])
    label = src.object_names[group.owner(first)] if len(group_objects) < len(material_objects) or repeated else name
    return report_shape(shape, report, name, label, kind, group_objects, views)


def texel_centres(card, mask):
    y, x = np.nonzero(mask)
    extent = card['hi'] - card['lo']
    xy = card['lo'] + (np.column_stack([x, y]) + 0.5) * extent / mask.shape[::-1]
    return card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b']


def filter_mask(card, mask, support):
    """Drop opaque texels where more visible training weight sees background than leaves."""
    visible, missing = support(texel_centres(card, mask))
    mask[mask] = 2 * missing <= visible


def filter_parts(card, mask, support):
    """Drop a connected part of a clump's quad when more than PART_MISSING_MAX of its weight sees background: a leaf
    flattened into the open goes and the crown's ragged edge stays."""
    part = ndimage.label(mask, np.ones((3, 3)))[0][mask]
    visible, missing = (np.bincount(part, weight) for weight in support(texel_centres(card, mask)))
    mask[mask] = (missing <= PART_MISSING_MAX * visible)[part]


def bake_shape(src, material, ids, sampled, weights, batches, query, epsilon, *, owners, measure_silhouettes,
               measure_spill=None, copy_weights=None, sampling=None, support=None, capped=None, side=PAGE_SIDE):
    """Bake batches and measure per-object coverage, silhouette and spill. Past the cap of `capped` there is no
    shape, and the report covers the batches before."""
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    texel_size = sampling.texel_size if sampling else None
    options = dict(keep=silhouette_rule(True)[1], tints=sampling.tints) if sampling else {}
    points, _, area = sampled
    weighted_area = area * weights
    objects = list(copy_weights) if copy_weights else np.unique(owners if sampling else src.tri_o[ids]).tolist()
    if copy_weights:
        object_samples = np.stack([area * copy_weights[obj] for obj in objects])
        object_area = object_samples.sum(axis=1)
    else:
        object_area = np.bincount(owners, weights=weighted_area, minlength=max(objects, default=0) + 1)[objects]
    total_area = object_area.sum()
    represented = np.zeros(len(points), bool)
    represented_area = np.zeros(len(objects))
    target = CARD_COVERED_MIN
    selected = next(batches)
    long_sides = []
    positions, colours, masks, planes = [], [], [], []
    texel_points, texel_areas = [], []
    splits = 0
    scored_count = 0
    shape, silhouette, ring_iou = None, None, None
    while True:
        long_sides.extend(max(card['hi'] - card['lo']) for card in selected)
        if capped is not None:
            rows, new_splits = capped.batch(selected)
        else:
            cards, new_splits = split_cards(selected, max_side=sampling.max_side if sampling else None,
                                            texel_size=texel_size, min_side=texel_size if sampling else None)
            if cards:
                texel_size = cards[0]['texel_size']
            rows = (bake_card(card, query, **options) for card in cards)
        splits += new_splits
        stopped = capped is not None and capped.full
        if stopped:
            shape, silhouette, ring_iou = None, None, None
            break
        for baked in rows:
            if baked is None:
                continue
            card, mask, albedo, coverage = baked
            if support is not None:
                (filter_parts if capped else filter_mask)(card, mask, support)
                if not mask.any():
                    continue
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
            quad, rgb = card_corners(card, mask, albedo, coverage, kd, src.textures[material], sampling=sampling)
            positions.append(quad)
            colours.append(rgb)
            masks.append(mask)
            planes.append(card)
            if sampling:
                continue
            extent = card['hi'] - card['lo']
            texel_points.append(texel_centres(card, mask))
            texel_areas.append(np.full(len(texel_points[-1]), extent.prod() / mask.size))
        if copy_weights:
            represented_area = object_samples[:, represented].sum(axis=1)
        else:
            represented_area = np.bincount(owners[represented], weights=weighted_area[represented],
                                           minlength=max(objects, default=0) + 1)[objects]
        shortfall = np.maximum(0, CARD_COVERED_MIN * object_area - represented_area).sum()
        if total_area and shortfall == 0 and len(masks) != scored_count:
            shape = masked_shape(name, material, positions, colours, masks, planes, side=side,
                                 directional=sampling is not None)
            silhouette, ring_iou = measure_silhouettes(shape)
            scored_count = len(masks)
            if decide.volume_passes(silhouette, ring_iou):
                break
        target += shortfall / total_area if total_area else CARD_COVERED_MIN
        try:
            selected = batches.send(represented if support is not None else target)
        except StopIteration:
            break
    if not stopped and len(masks) != scored_count:
        shape = masked_shape(name, material, positions, colours, masks, planes, side=side,
                             directional=sampling is not None)
        silhouette, ring_iou = measure_silhouettes(shape)
    distribution = (dict(zip(SIDE_PERCENTILES, np.percentile(long_sides, list(SIDE_PERCENTILES.values())).tolist()))
                    if long_sides else {})
    log("cards: long side before splitting (model units): " +
        ", ".join(f"{key}={value:.3f}" for key, value in distribution.items()))
    textures = [] if shape is None else shape['pages']
    count = capped.triangles // len(QUAD_TRIANGLES) if stopped else len(positions)
    spill = measure_spill(np.concatenate(texel_points), np.concatenate(texel_areas)) if texel_points else 0.0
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
    log(f"cards: epsilon={epsilon}, "
        f"{len(long_sides)} selected, {split_count} after splitting, {count} baked, "
        f"{report['triangles']} triangles, {splits} splits, "
        f"{len(textures)} MASK1 pages, {report['texture_bytes']} texture bytes"
        f"{f', stopped past the cap of {capped.cap} triangles' if stopped else ''}")
    return shape, report


def card_corners(card, mask, albedo, coverage, kd, texture, *, sampling=None):
    """Card positions and linear albedo in quad vertex order."""
    xy = card['lo'] + QUAD_CORNERS * (card['hi'] - card['lo'])
    positions = card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b']
    rgb = corner_colours(mask, albedo, coverage)
    if sampling:
        return positions, rgb
    return positions, rgb * (np.asarray(kd) if texture is not None else albedo_from_uv(None, kd, rgb, None))


def layer_pages(masks, layers, side):
    """pack_pages for each colour layer apart: a page draws in one hue, its tint."""
    pages, rects = [], [None] * len(masks)
    for layer in dict.fromkeys(layers):
        mine = [i for i, own in enumerate(layers) if own == layer]
        packed, placed = pack_pages([masks[i] for i in mine], side=side)
        for i, (page, *rect) in zip(mine, placed, strict=True):
            rects[i] = (len(pages) + page, *rect)
        pages.extend(packed)
    return pages, rects


def masked_shape(name, material, positions, colours, masks, planes, *, side=PAGE_SIDE, directional=False, continuous=False,
                 whole=False):
    """Pack a snapshot of the baked quads for scoring and mesh emission. `whole` keeps thin parts of the masks unbroken."""
    if continuous:
        pages, rects = pack_pages([np.hstack(masks)], side=side)
        page, x, y, _, height = rects[0]
        widths = [mask.shape[1] for mask in masks]
        rects = [(page, x + start, y, width, height)
                 for start, width in zip(np.cumsum([0, *widths]), widths)]
    else:
        pages, rects = layer_pages(masks, [card.get("layer", 0) for card in planes], side)
    textures = [mask_texture(page, CARD_MIP_LEVELS, directional=directional, whole=whole) for page in pages]
    # Keep the max corner inside the last texel: the next UV unit samples the empty page border.
    uvs = np.concatenate([QUAD_CORNERS * [width * UV_SCALE - 1, height * UV_SCALE - 1] +
                          [x * UV_SCALE, y * UV_SCALE] for page, x, y, width, height in rects])
    if continuous:
        quads = uvs.reshape(len(masks), len(QUAD_CORNERS), -1)
        quads[:-1, 1::2] = quads[1:, ::2]
    p = np.concatenate(positions)
    t = np.concatenate([QUAD_TRIANGLES + k * len(QUAD_CORNERS) for k in range(len(positions))])
    labels = np.full(len(t), material)
    normal = np.repeat([card['n'] for card in planes], len(QUAD_CORNERS), axis=0)
    lit_at = dict(lit_at=[card['lit_at'] for card in planes]) if all('lit_at' in card for card in planes) else {}
    return dict(lit_at, positions=p, tris=t, materials=labels, normals=normal, albedo=np.concatenate(colours),
                masks=tuple(masks), vertex_uvs=uvs, pages=textures, page_of_card=[r[0] for r in rects],
                name=name, rule=dict(match=dict(material=name)),
                labels=labels)


def masked_floor(src, group, rule, keep_alpha):
    """Keep the original two faces and their cutouts when a masked quad wins as geometry."""
    ids = group.triangles
    if group.unit is None or group.unit.is_row or len(ids) != len(QUAD_TRIANGLES):
        return None
    material = group.material
    texture = src.textures[material]
    if texture is None or keep_alpha is None or np.any(src.tri_m[ids] != material):
        return None
    faces = src.tri_v[ids]
    outer = ~np.isin(faces[0], faces[1])
    if outer.sum() != 1 or len(np.unique(faces)) != len(QUAD_CORNERS):
        return None
    first = np.roll(faces[0], -outer.argmax())
    last, = faces[1][~np.isin(faces[1], first)]
    vertices = np.append(first, last)
    points = src.p[vertices]
    lengths = np.linalg.norm(points[1:3] - points[0], axis=1)
    if not lengths.min():
        return None
    width, height = np.maximum(MIN_TEXELS, np.rint(lengths * PAGE_MASK_SIDE / lengths.max()).astype(int))
    y, x = np.indices((height, width))
    x, y = (x + .5) / width, (y + .5) / height
    lower = x + y <= 1
    uv = np.empty((height, width, src.uv.shape[1]))
    for row, inside, a, b in zip(ids, (lower, ~lower), (x, 1 - x), (y, 1 - y)):
        corners = src.tri_v[row]
        indices = vertices if row == ids[0] else vertices[::-1]
        order = (indices[:3, None] == corners).argmax(axis=1)
        bary = np.column_stack([1 - a[inside] - b[inside], a[inside], b[inside]])
        uv[inside] = bary @ src.uv[src.tri_t[row, order]]
    rgba = texture.sample(uv.reshape(-1, 2), np.zeros(width * height)).reshape(height, width, -1)
    mask = rgba[:, :, 3] >= keep_alpha
    if not mask.any():
        return None
    name = src.names[material]
    tint = src.materials.get(name, {}).get('Kd', (1., 1., 1.))
    colours = corner_colours(mask, rgba[:, :, :3], rgba[:, :, 3]) * tint
    copy = group.copies[0]
    local = place(points - copy.position, copy.linear.T, 0.)
    normal = face_normals(local, QUAD_TRIANGLES)[0][0]
    shape = masked_shape(name, material, [local], [colours], [mask], [dict(n=normal)], directional=True)
    shape['rule'] = rule
    return group, shape, dict(drawn=len(ids) * len(group.copies), triangles=len(ids) * len(group.prototypes()))


def source_query(src, settings):
    return RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))


def carded(src, settings, scene, rules, *, budget=None, units=None, thinning=None, returned=None, taken=None,
           recorder=NULL_RECORDER, lost=None, get_query=None, position_scale=None):
    """Accepted (group, shape, report) rows and reports, sharing the full-source alpha query."""
    if settings.cards is None:
        return [], {}
    with recorder.step("cards", len(src.tri_v), summed=True) as step:
        query = get_query() if get_query else source_query(src, settings)
        step["triangles_out"] = 0

    material_probes = {}

    def make(group):
        # Each made group is progress for a bake stage's guard: a fitted scene makes groups for hours.
        if group.clump:
            views = group_views(src, group, scene, query)
        else:
            if group.material not in material_probes:
                material_probes[group.material], _ = material_views(src, group.material, settings, scene, query=query)
            views = material_probes[group.material]
        made = make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep, views=views, query=query,
                          budget=budget)
        progressed()
        return made

    options = {} if budget is None and units is None else dict(budget=budget, units=units)
    if recorder is not NULL_RECORDER:
        options["recorder"] = recorder
    if thinning is not None:
        options['thinning'] = thinning
    if returned is not None:
        options['returned'] = returned
    if taken is not None:
        options['taken'] = taken
    if position_scale is not None:
        options['position_scale'] = position_scale
    return decide.carded(src, settings, rules, make, lost=lost, **options)


def group_views(src, group, scene, query):
    """The group's own judging views, from eyes round its copies (probes.object_views)."""
    region, near = seal_camera(scene) or (None, None)
    rows = [np.flatnonzero((src.tri_m == group.material) & (src.tri_o == int(copy.object_name))) for copy in group.copies]
    points = [src.p[src.tri_v[mine]].reshape(-1, 3) for mine in rows]
    if near is None:
        near = float(np.linalg.norm(np.ptp(points[0], axis=0))) / probes.PROBE_SPACING_NEAR_PLANES
    views = probes.object_views(query, face_normals(src.p, src.tri_v)[0], points, rows, region, near, PROBE_SEED)
    if region is not None:
        views.record['camera_floor'] = region[0][1]
    return views


def material_views(src, material, settings, scene, *, query=None):
    """Target one material through the unmasked alpha-tested source, using the shared probe selection."""
    region, _ = seal_camera(scene) or (None, None)
    if query is None:
        query = source_query(src, settings)
    views = probe_views(settings, scene, source=src, query=query, targets=src.tri_m == material)
    if region is not None:
        views.record['camera_floor'] = region[0][1]
    return views, query

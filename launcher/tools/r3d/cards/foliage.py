"""Compare a partial material's remaining leaf clusters with the thinned rest mesh."""

from copy import deepcopy
from dataclasses import dataclass, replace

import numpy as np
from scipy import ndimage
from scipy.sparse.csgraph import connected_components

from r3d import log
from r3d.cards import CARD_LIMIT, CARD_RADIUS, decide, emit, fidelity
from r3d.cards.choose import material_samples
from r3d.fit.held_parts import EXACT
from r3d.geometry import compact, face_normals
from r3d.import_settings import seal_camera
from r3d.leaks import BEHIND, OPENING, view_batches
from r3d.lit_mesh import POSITION_SCALE
from r3d.mesh_source import with_triangles
from r3d.objects.stand_ins import StandIn
from r3d.ray_query import RayQuery
from r3d.reference_set import PROBE_SEED, probe_face
from r3d.shade import shade_cards, shade_placed
from r3d.stage_progress import progressed
from r3d.views import probes
from render.colour_maths import BLUR_SIGMA


def partial(src, plan, thin=None):
    """Only world-space material fits can leave several owners competing for the same planes."""
    for group, shape, report in plan.accepted:
        if (group.unit is not None or group.share is None or len(group.copies) != 1
                or report.get('kind') != 'fit' or 'rate' not in report or report['candidates'] >= CARD_LIMIT
                or (thin is not None and src.names[group.material] == thin.material)):
            continue
        owners = np.unique(src.tri_o[group.triangles])
        if len(owners) > len(report['objects_kept']) and not any(i in plan.selected for i in owners):
            yield group, shape, report


def components(src, plan, parent):
    """Join remaining object bounds within one plane's reach. Never split an owner's thinning decision."""
    group, _, report = parent
    rest = plan.rest
    _, mat, owner, hold = rest.shown
    thinned = set(owner[(mat == group.material) & (hold == EXACT)])
    if rest.aggregates is not None:
        thinned = {i for i in thinned if (i, group.material) in rest.aggregates}
    reserved = plan.ownership.claimed | plan.returned
    blocked = set(src.tri_o[reserved & (src.tri_m == group.material)])
    blocked.update(owner[(mat == group.material) & (hold != EXACT)])
    blocked.update(report['objects_kept'])
    blocked.update(rest.selected)
    blocked.update(rest.copy_objects)
    blocked.update(copy.owner for copy in group.excluded)
    ids = group.triangles
    owners = src.tri_o[ids]
    remaining = np.array(sorted(thinned.intersection(owners) - blocked), dtype=int)
    if not len(remaining) or len(remaining) > CARD_LIMIT:
        return
    points = [src.p[src.tri_v[ids[owners == i]]].reshape(-1, 3) for i in remaining]
    lo = np.array([p.min(axis=0) for p in points])
    hi = np.array([p.max(axis=0) for p in points])
    gap = np.maximum(0., lo[:, None] - hi)
    count, labels = connected_components(np.linalg.norm(gap + gap.transpose(1, 0, 2), axis=2) <= CARD_RADIUS)
    for index in range(count):
        members = remaining[labels == index]
        first = replace(group.copies[0], object_name=str(members[0]))
        yield replace(group, copies=(first,), triangles=ids[np.isin(owners, members)])


def training(pricing, parent, groups):
    """Count first hits per component, so several subpixel leaves can qualify a face together."""
    camera = seal_camera(pricing.scene)
    if not groups or camera is None:
        return []
    src, query = pricing.src, pricing.query
    record = parent[2]['probes']
    _, near = camera
    spacing = record['spacing']
    faces, _ = probes.region_poses(query, face_normals(src.p, src.tri_v)[0], *record['region'], spacing,
                                   near, PROBE_SEED)
    lookup = np.full(len(src.tri_v), -1)
    bounds = []
    for i, group in enumerate(groups):
        lookup[group.triangles] = i
        points = src.p[src.tri_v[group.triangles]].reshape(-1, 3)
        bounds.append((points.min(axis=0), points.max(axis=0)))
    size = probes.SELECT_SIZE
    views = [(size, size, probes.FACE_LENS, pose) for pose in faces]
    counts = np.zeros((len(faces), len(groups)), dtype=int)
    start = 0
    for batch, pixels, eyes, rays in view_batches(views, bounds):
        lengths = [size ** 2 if p is None else len(p) for p in pixels]
        if len(rays):
            hit, _, tri = query.first_hits(eyes, rays)
            ids = lookup[tri[hit]]
            face = np.repeat(np.arange(start, start + len(batch)), lengths)[hit]
            use = ids >= 0
            np.add.at(counts, (face[use], ids[use]), 1)
        start += len(batch)
    out = []
    for i in np.argsort(-counts.sum(axis=0), kind='stable'):
        selected = np.flatnonzero(counts[:, i] >= probes.MIN_PIXELS)
        if not len(selected):
            continue
        order = np.argsort(-counts[selected, i], kind='stable')[:probes.HELD_OUT_FACES]
        poses = [faces[j] for j in np.sort(selected[order])]
        selection = dict(spacing=spacing, region=record['region'], camera_floor=record.get('camera_floor'),
                         train=dict(kept=len(poses)))
        out.append((groups[i], probes.ProbeViews(poses, [], selection)))
    return out


def fits(pricing, parent, proposals):
    """Reuse the original surface and RNG state. A failed component also consumes its attempted planes."""
    if not proposals:
        return
    src, settings = pricing.src, pricing.settings
    original, _, report = parent
    left = CARD_LIMIT - report['candidates']
    ids = original.triangles
    sub, rng, samples = material_samples(src, ids, settings.alpha_keep, settings.seed)
    for group, views in proposals:
        rows = group.triangles
        local = np.searchsorted(ids, rows)
        keep = np.isin(samples[-1], local)
        if not samples[3][keep].any():
            continue
        subset = tuple(a[keep] for a in samples[:-1]) + (np.searchsorted(local, samples[-1][keep]),)
        part = with_triangles(sub, src.tri_v[rows], src.tri_t[rows], src.tri_m[rows])
        shape, result = emit.make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                                        views=views, query=pricing.query, retry=(left, (part, deepcopy(rng), subset)))
        left -= result['candidates']
        yield group, shape, result
        if left <= 0:
            break


@dataclass(frozen=True)
class Error:
    wrong: int = 0
    blurred: float = 0.
    deep: int = 0

    def __add__(self, other):
        return Error(self.wrong + other.wrong, self.blurred + other.blurred, max(self.deep, other.deep))

    def beats(self, other):
        return self.wrong < other.wrong and self.blurred < other.blurred and self.deep <= other.deep


def error(source, depth, drawn, actual):
    """Count holes and excess occlusion separately before combining their deep, contiguous pixels."""
    kernel = np.ones((OPENING, OPENING), bool)
    behind = ndimage.binary_opening(source & ~drawn & (actual > BEHIND * depth), kernel)
    ahead = ndimage.binary_opening(drawn & ~source & (depth > BEHIND * actual), kernel)
    blurred = ndimage.gaussian_filter(drawn.astype(float) - source, BLUR_SIGMA)
    return Error(int((source ^ drawn).sum()), float(np.abs(blurred).sum()), int(behind.sum() + ahead.sum()))


def close_views(pricing, group, record):
    """Validate from free space one object diagonal out, independently of training face selection."""
    src = pricing.src
    lo, hi = record['region']
    _, near = seal_camera(pricing.scene)
    normals = face_normals(src.p, src.tri_v)[0]
    rows = group.triangles
    owners = src.tri_o[rows]
    objects = np.unique(owners)
    if len(objects) > probes.HELD_OUT_FACES:
        return
    directions = probes.sphere_directions(min(12, probes.HELD_OUT_FACES // len(objects)))
    for owner in objects:
        points = src.p[src.tri_v[rows[owners == owner]]].reshape(-1, 3)
        centre = (points.min(axis=0) + points.max(axis=0)) / 2
        radius = np.linalg.norm(np.ptp(points, axis=0))
        eyes, state = probes.classify(pricing.query, normals, centre + radius * directions, radius, near)
        for eye in eyes[(state == 'kept') & ((eyes >= lo) & (eyes <= hi)).all(axis=1)]:
            yield np.concatenate([eye, centre - eye])


class ThinnedQuery:
    """First drawn hit for both the silhouette and the colour comparison."""

    def __init__(self, p, t, double):
        self.query = RayQuery(p, t)
        self.normals = None if double else face_normals(p, t)[0]

    def first_hit(self, eyes, rays):
        active = np.ones(len(rays), bool)
        positions = np.empty_like(eyes, dtype=float)
        triangles = np.empty(len(rays), int)
        for hits, ids, points in self.query.hit_rounds(eyes, rays, active):
            if self.normals is not None:
                front = (self.normals[hits] * rays[ids]).sum(axis=1) < 0
                hits, ids, points = hits[front], ids[front], points[front]
            positions[ids], triangles[ids] = points, hits
            active[ids] = False
        return positions[~active], np.flatnonzero(~active), triangles[~active]


def compare(pricing, group, card, geometry, faces):
    """Trace both alternatives in front of the same first non-group source hit."""
    side = probe_face(pricing.settings)
    views = [(side, side, probes.FACE_LENS, face) for face in faces]
    targets = np.zeros(len(pricing.src.tri_v), bool)
    targets[group.triangles] = True
    scores = [Error(), Error()]
    visible = 0
    for batch, _, eyes, rays in view_batches(views, ray_limit=side ** 2 * len(probes.FACES)):
        hit, distance, tri = pricing.query.first_hits(eyes, rays)
        source = hit & targets[np.where(hit, tri, 0)]
        visible += int(source.sum())
        depth = np.where(hit, distance, np.inf)
        background = np.where(source, np.inf, depth)
        active = source.copy()
        for hits, ids, points in pricing.query.hit_rounds(eyes, rays, active):
            other = ~targets[hits]
            rows = ids[other]
            background[rows] = np.linalg.norm(points[other] - eyes[rows], axis=1)
            active[rows] = False
        for i, arm in enumerate((geometry, card)):
            points, ids, _ = arm.first_hit(eyes, rays)
            z = np.full(len(rays), np.inf)
            z[ids] = np.linalg.norm(points - eyes[ids], axis=1)
            fields = source, depth, z < background, np.minimum(z, background)
            for frame in zip(*(a.reshape(len(batch), side, side) for a in fields)):
                scores[i] += error(*frame)
    return scores if visible else None


def evaluate(pricing, group, shape, report, p, t):
    """A silhouette win still pays the original lit price per drawn triangle."""
    src, settings = pricing.src, pricing.settings
    scale = settings.position_scale or POSITION_SCALE
    rounded = dict(shape, positions=np.rint(shape['positions'] * scale) / scale)
    p = np.rint(p * scale) / scale
    close = list(close_views(pricing, group, report['probes']))
    if not close:
        return None
    double = src.names[group.material] in settings.double_sided
    card = fidelity.card_arm(src, [(group, rounded, None)])[1]
    scores = compare(pricing, group, card, ThinnedQuery(p, t, double), close)
    if scores is None or not scores[1].beats(scores[0]):
        return None
    report.update(geometry_error=vars(scores[0]), card_error=vars(scores[1]))
    labels = np.full(len(t), group.material)
    mesh, _ = shade_placed(src, pricing.job, pricing.scene, p, None, t, labels, pricing.query, pricing.bounce,
                           lit=bool(pricing.job.bake))
    geometry = StandIn('thinned', *mesh, None)
    shade_cards(src, pricing.job, pricing.scene, group, rounded, pricing.query, pricing.bounce)
    references, shade = pricing.reference

    def variants(score):
        cards = fidelity.card_arm(src, [(group, rounded, None)])
        return score(cards), score((geometry, ThinnedQuery(geometry.positions, geometry.tris, double)))

    return fidelity.compare_group(src, group, rounded, group.triangles, references, pricing.query,
                                  geometry, None, shade, variants=variants)


def recover(pricing, plan, parents, claim):
    """Commit only winners, after normal pricing and thinning have settled all other claims."""
    src, rest = pricing.src, plan.rest
    for parent in parents:
        groups = list(components(src, plan, parent))
        for group, shape, report in fits(pricing, parent, training(pricing, parent, groups)):
            progressed()
            if (shape is None or not decide.fit_passes(report)
                    or not all(map(decide.coverage_passes, report['object_coverage'].values()))):
                continue
            tris, materials, owners, _ = rest.shown
            rows = (materials == group.material) & np.isin(owners, report['objects_kept'])
            count, drawn = int(rows.sum()), len(shape['tris'])
            if drawn >= count:
                continue
            score = evaluate(pricing, group, shape, report, *compact(rest.points, tris[rows]))
            rate = parent[2]['rate']
            if score is None or not decide.card_wins(drawn, (count, *score), rate):
                continue
            objects, counts = np.unique(owners[rows], return_counts=True)
            report.update(see_through=group.share, forced=False, accepted=True, copies=1, drawn=drawn,
                          match=shape['rule']['match'], geometry_drawn=count, rate=rate,
                          thinned_by_owner=dict(zip(objects.tolist(), counts.tolist())),
                          card_de=score[0], geometry_de=score[1])
            accepted = group, shape, report
            claim(plan, [accepted])
            rest.shown = tuple(a[~rows] for a in rest.shown)
            rest.visible_rows = np.setdiff1d(rest.visible_rows, group.triangles)
            replaced = np.setdiff1d(report['objects_kept'], owners[~rows])
            rest.drawn_elsewhere = np.union1d(rest.drawn_elsewhere, replaced)
            plan.accepted.append(accepted)
            name = src.names[group.material]
            previous = plan.reports[name]
            plan.reports[name] = decide.material_report([*previous.get('groups', [previous]), report])
            log(f"cards: {name} thinned {count} -> {drawn} triangles, {report['texture_bytes']} mask bytes")

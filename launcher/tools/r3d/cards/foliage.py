"""Test leaf cover, and give each remaining leaf cluster cards of its own when they are nearer the source than its
thinned leaves."""

from copy import deepcopy
from dataclasses import dataclass, replace

import numpy as np
from scipy import ndimage
from scipy.sparse.csgraph import connected_components

from r3d import log
from r3d.cards import CARD_LIMIT, CARD_RADIUS, CARD_SEE_THROUGH_MIN, decide, emit
from r3d.cards.bake import KEEP_COVERAGE
from r3d.cards.choose import material_samples
from r3d.cards.volume import replace_with_cards
from r3d.fit.held_parts import EXACT
from r3d.geometry import compact, face_normals, grouped_indices
from r3d.import_settings import seal_camera
from r3d.leaks import BEHIND, OPENING, view_batches
from r3d.light import AlphaTest
from r3d.lit_mesh import POSITION_SCALE
from r3d.mesh_source import with_triangles
from r3d.ray_query import RayQuery
from r3d.reference_set import PROBE_SEED, probe_face
from r3d.stage_progress import progressed
from r3d.thin import AGGREGATE_PIECES_MIN, pieces
from r3d.views import probes
from render.colour_maths import BLUR_SIGMA

# One leaf diagonal misses stems inside a crown. Two reach them without counting a hedge in front of a fence.
COVER_REACH = 2
# Boxes near_groups() pairs with the others at a time.
NEAR_BOXES = 64


def covered_branches(src, cut, get_views, get_query):
    """Unseen connected members of solid aggregates screened by cutouts in the probe views."""
    masked = cut[src.tri_m]
    hidden = np.zeros(len(masked), bool)
    if not masked.any():
        return hidden
    bounds, parts = [], []
    target = np.zeros_like(masked)
    for rows in grouped_indices(src.tri_o * len(cut) + src.tri_m).values():
        if masked[rows[0]] or len(rows) < AGGREGATE_PIECES_MIN:
            continue
        p, t = compact(src.p, src.tri_v[rows])
        labels = pieces(p, t, src.tri_m[rows])
        if len(np.unique(labels)) >= AGGREGATE_PIECES_MIN:
            target[rows] = True
            parts.append((rows, labels))
            bounds.append((p.min(axis=0), p.max(axis=0)))
    if not parts:
        return hidden

    # Only pixels reaching a candidate without cutouts can tell us what the cutouts hide.
    faces, side = get_views()
    views = [(side, side, faces.face_lens, pose) for pose in (*faces.training, *faces.held_out)]
    solid = np.flatnonzero(~masked)
    bare = RayQuery(src.p, src.tri_v[solid])
    query = get_query()
    reach = np.zeros(len(masked))
    reach[masked] = COVER_REACH * np.linalg.norm(np.ptp(src.p[src.tri_v[masked]], axis=1), axis=1)
    projected = np.zeros(len(masked), int)
    covered = np.zeros(len(masked), int)
    visible = np.zeros_like(masked)
    for _, _, eyes, rays in view_batches(views, bounds, ray_limit=side ** 2 * len(probes.FACES)):
        hit, depth, tri = bare.first_hits(eyes, rays)
        ids = np.flatnonzero(hit)
        ids = ids[target[solid[tri[ids]]]]
        if not len(ids):
            continue
        rows = solid[tri[ids]]
        hit, distance, front = query.first_hits(eyes[ids], rays[ids])
        front = np.where(hit, front, 0)
        blocked = hit & masked[front]
        near = blocked & (depth[ids] - distance <= reach[front])
        np.add.at(projected, rows, 1)
        np.add.at(covered, rows[near], 1)
        visible[rows[~blocked]] = True
    for rows, labels in parts:
        pixels = projected[rows].sum()
        if pixels and covered[rows].sum() >= CARD_SEE_THROUGH_MIN * pixels:
            hidden[rows] = ~np.isin(labels, labels[visible[rows]])
    return hidden


def partial(src, plan, thin=None):
    """The world-space material fits that left some of their owners without a card."""
    for group, shape, report in plan.accepted:
        if (group.unit is not None or group.share is None or len(group.copies) != 1
                or report.get('kind') != 'fit'
                or (thin is not None and src.names[group.material] == thin.material)):
            continue
        owners = np.unique(src.tri_o[group.triangles])
        if len(owners) > len(report['objects_kept']) and not any(i in plan.selected for i in owners):
            yield group, shape, report


def members(src, group):
    """The source triangles of every copy; `group.triangles` are only the first one's."""
    if len(group.copies) == 1:
        return group.triangles
    return np.flatnonzero(emit.fit_match(src, group, [int(copy.object_name) for copy in group.copies])[1])


def near_groups(lo, hi, reach):
    """(count, group per box) of the boxes lo..hi linked by gaps of `reach` or less, numbered by their first box."""
    import shapely
    from scipy.sparse import coo_array

    tree = shapely.STRtree(shapely.box(lo[:, 0], lo[:, 2], hi[:, 0], hi[:, 2]))
    far = reach * (1 + 1e-6)
    wide = shapely.box(lo[:, 0] - far, lo[:, 2] - far, hi[:, 0] + far, hi[:, 2] + far)
    labels = np.arange(len(lo))
    # Pairs join their groups a part at a time: where everything stands close there are as many as boxes squared.
    for first in range(0, len(lo), NEAR_BOXES):
        a, b = tree.query(wide[first:first + NEAR_BOXES])
        a = a + first
        near = np.linalg.norm(np.maximum(0., lo[a] - hi[b]) + np.maximum(0., lo[b] - hi[a]), axis=1) <= reach
        links = labels[a[near]], labels[b[near]]
        graph = coo_array((np.ones(len(links[0]), bool), links), shape=(len(lo), len(lo)))
        labels = connected_components(graph, directed=False)[1][labels]
    return int(labels.max()) + 1, labels


def components(src, plan, parent):
    """Copies of one shape as one group, wherever they stand: they share a card set and its page. The other objects
    join where one plane reaches from bounds to bounds. Never split an owner's thinning decision."""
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
    if not len(remaining):
        return
    rows = ids[np.isin(owners, remaining)]
    single = []
    for shape in decide.card_instances(src, rows, src.tri_o[rows], [str(i) for i in range(len(src.object_names))]):
        first = int(shape.instances[0].object_name)
        if len(shape.instances) > 1:
            yield replace(group, copies=shape.instances, triangles=ids[owners == first])
        else:
            single.append(first)
    if not single:
        return
    remaining = np.array(sorted(single))
    points = [src.p[src.tri_v[ids[owners == i]]].reshape(-1, 3) for i in remaining]
    lo = np.array([p.min(axis=0) for p in points])
    hi = np.array([p.max(axis=0) for p in points])
    count, labels = near_groups(lo, hi, CARD_RADIUS)
    for index in range(count):
        members = remaining[labels == index]
        first = replace(group.copies[0], object_name=str(members[0]))
        yield replace(group, copies=(first,), triangles=ids[np.isin(owners, members)])


def training(inputs, parent, groups):
    """Count first hits per component, so several subpixel leaves can qualify a face together. Copies share the
    faces of their group evenly: each is seen from its own best ones."""
    camera = seal_camera(inputs.scene)
    if not groups or camera is None:
        return []
    src, query = inputs.src, inputs.query
    record = parent[2]['probes']
    _, near = camera
    spacing = record['spacing']
    faces, _ = probes.region_poses(query, face_normals(src.p, src.tri_v)[0], *record['region'], spacing,
                                   near, PROBE_SEED)
    lookup = np.full(len(src.tri_v), -1)
    bounds, group_of = [], []
    for i, group in enumerate(groups):
        rows = members(src, group)
        for mine in grouped_indices(src.tri_o[rows]).values() if len(group.copies) > 1 else (slice(None),):
            lookup[rows[mine]] = len(bounds)
            points = src.p[src.tri_v[rows[mine]]].reshape(-1, 3)
            bounds.append((points.min(axis=0), points.max(axis=0)))
            group_of.append(i)
    counts = probes.object_pixels(query, lookup, bounds, faces)
    group_of = np.array(group_of)
    out = []
    for i in np.argsort(-np.bincount(group_of, weights=counts.sum(axis=0)), kind='stable'):
        mine = counts[:, group_of == i]
        selected = set()
        for seen in mine.T:
            order = np.argsort(-seen, kind='stable')[:max(1, probes.HELD_OUT_FACES // mine.shape[1])]
            selected.update(order[seen[order] >= probes.MIN_PIXELS].tolist())
        if not selected:
            continue
        poses = [faces[j] for j in sorted(selected)]
        selection = dict(spacing=spacing, region=record['region'], camera_floor=record.get('camera_floor'),
                         train=dict(kept=len(poses)))
        out.append((groups[i], probes.ProbeViews(poses, [], selection)))
    return out


def fits(inputs, parent, proposals):
    """Reuse the original surface and RNG state. Each component has CARD_LIMIT planes, whatever the others spent."""
    if not proposals:
        return
    src, settings = inputs.src, inputs.settings
    ids = parent[0].triangles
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
                                        views=views, query=inputs.query, retry=(CARD_LIMIT, (part, deepcopy(rng), subset)))
        yield group, shape, result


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


def close_views(inputs, group, record):
    """Validate from free space one object diagonal out, independently of training face selection."""
    src = inputs.src
    lo, hi = record['region']
    _, near = seal_camera(inputs.scene)
    normals = face_normals(src.p, src.tri_v)[0]
    rows = members(src, group)
    owners = src.tri_o[rows]
    objects = np.unique(owners)
    if len(objects) > probes.HELD_OUT_FACES:
        return
    directions = probes.sphere_directions(min(12, probes.HELD_OUT_FACES // len(objects)))
    for owner in objects:
        points = src.p[src.tri_v[rows[owners == owner]]].reshape(-1, 3)
        centre = (points.min(axis=0) + points.max(axis=0)) / 2
        radius = np.linalg.norm(np.ptp(points, axis=0))
        eyes, state = probes.classify(inputs.query, normals, centre + radius * directions, radius, near)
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


def compare(inputs, group, card, geometry, faces):
    """The errors of `geometry` and `card`, both traced in front of the same first non-group source hit. None where no
    face shows the group."""
    side = probe_face(inputs.settings)
    views = [(side, side, probes.FACE_LENS, face) for face in faces]
    targets = np.zeros(len(inputs.src.tri_v), bool)
    targets[members(inputs.src, group)] = True
    scores = [Error(), Error()]
    visible = False
    for batch, _, eyes, rays in view_batches(views, ray_limit=side ** 2 * len(probes.FACES)):
        hit, distance, tri = inputs.query.first_hits(eyes, rays)
        source = hit & targets[np.where(hit, tri, 0)]
        visible |= bool(source.any())
        depth = np.where(hit, distance, np.inf)
        background = np.where(source, np.inf, depth)
        active = source.copy()
        for hits, ids, points in inputs.query.hit_rounds(eyes, rays, active):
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


def drawn_query(inputs, group, p, t):
    """The group's triangles `t` of `p` as the rest mesh stores and draws them."""
    settings = inputs.settings
    scale = settings.position_scale or POSITION_SCALE
    return ThinnedQuery(np.rint(p * scale) / scale, t, inputs.src.names[group.material] in inputs.src.double_sided)


def beats_leaves(inputs, group, shape, report, p, t):
    """Whether the card's outline and depth are closer to the source's than those of the leaves it would replace."""
    src, settings = inputs.src, inputs.settings
    scale = settings.position_scale or POSITION_SCALE
    close = list(close_views(inputs, group, report['probes']))
    if not close:
        return False
    rounded = dict(shape, positions=np.rint(shape['positions'] * scale) / scale)
    card = replace_with_cards(src, rounded, group.copies, np.zeros(len(src.tri_v), bool), nearest=True)
    query = RayQuery(card.p, card.tri_v, hit_filter=AlphaTest(card, KEEP_COVERAGE))
    found = compare(inputs, group, query, drawn_query(inputs, group, p, t), close)
    if found is None:
        return False
    leaves, cards = found
    if not cards.beats(leaves):
        return False
    report.update(geometry_error=vars(leaves), card_error=vars(cards))
    return True


def recover(inputs, plan, parents, claim):
    """Commit only winners, after the card choice and thinning have settled all other claims. Returns whether any
    plant changed."""

    def cards_win(group, shape, report):
        if (shape is None or not decide.fit_passes(report)
                or not all(map(decide.coverage_passes, report['object_coverage'].values()))):
            return False
        tris, materials, owners, _ = rest.shown
        rows = (materials == group.material) & np.isin(owners, report['objects_kept'])
        return (len(shape['tris']) * len(group.copies) < rows.sum()
                and beats_leaves(inputs, group, shape, report, *compact(rest.points, tris[rows])))

    src, rest = inputs.src, plan.rest
    changed = False
    for parent in parents:
        groups = list(components(src, plan, parent))
        for group, shape, report in fits(inputs, parent, training(inputs, parent, groups)):
            progressed()
            if not cards_win(group, shape, report):
                continue
            changed = True
            _, materials, owners, _ = rest.shown
            rows = (materials == group.material) & np.isin(owners, report['objects_kept'])
            count, drawn = int(rows.sum()), len(shape['tris']) * len(group.copies)
            objects, counts = np.unique(owners[rows], return_counts=True)
            report.update(see_through=group.share, forced=False, accepted=True, copies=len(group.copies), drawn=drawn,
                          match=shape['rule']['match'], geometry_drawn=count,
                          thinned_by_owner=dict(zip(objects.tolist(), counts.tolist())))
            accepted = group, shape, report
            claim(plan, [accepted])
            rest.shown = tuple(a[~rows] for a in rest.shown)
            rest.visible_rows = np.setdiff1d(rest.visible_rows, members(src, group))
            replaced = np.setdiff1d(report['objects_kept'], owners[~rows])
            rest.drawn_elsewhere = np.union1d(rest.drawn_elsewhere, replaced)
            plan.accepted.append(accepted)
            name = src.names[group.material]
            previous = plan.reports[name]
            plan.reports[name] = decide.material_report([*previous.get('groups', [previous]), report])
            log(f"cards: {name} thinned {count} -> {drawn} triangles, {report['texture_bytes']} mask bytes")
    return changed

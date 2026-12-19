"""Collapse lit geometry under shared shape error, preserving contacts and placed copies."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
import math
import pathlib
import sys
from time import perf_counter

import numpy as np

from . import log
from .geometry import corner_edges, grouped_indices, trial_key, triangle_areas, weld_keeping, weld_map
from .import_settings import match_meshes
from .lit_mesh import POSITION_SCALE
from .meshopt import (ERROR_ABSOLUTE, PERMISSIVE, PRUNE, REGULARIZE, REGULARIZE_LIGHT, UNLIMITED_ERROR,
                      merge_vertex_locks, prune_components, simplify_with_update)
from .objects import allocate, contact, detail, skirts
from .objects.skirts import SkirtEdges
from .repair import repair, seal_tolerance, weld_borders
from .tessellate import split_marked_edges

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "device"))
import gfx_color  # noqa: E402  (path must be set up first)

# A step and a half of RGB565 is what keeps the meshlets sharing their
# vertices on the meshes measured: one step leaves the larger of them with
# more vertices than triangles.
SEAM_COLOUR_TOLERANCE = 1.5 * np.array(gfx_color.STEP)
REST_OPTIONS = ERROR_ABSOLUTE | PRUNE


def densify(p, tris, labels, max_edge, rounds=16):
    """Conforming splits until no edge is longer than max_edge; each piece
    keeps its triangle's label."""
    labels = np.asarray(labels)
    for _ in range(rounds):
        edges = np.sort(corner_edges(tris), axis=1)
        # Numeric keys preserve the lexicographic order of non-negative vertex pairs.
        keys = np.unique(edges[:, 0].astype(np.int64) * len(p) + edges[:, 1])
        edges = np.column_stack([keys // len(p), keys % len(p)])
        long = edges[np.linalg.norm(p[edges[:, 0]] - p[edges[:, 1]], axis=1) > max_edge]
        if len(long) == 0:
            break
        p, tris, _, parent = split_marked_edges(p, tris, set(map(tuple, long)))
        labels = labels[parent]
    return p, tris, labels


def colour_weight(pos, tris, budget, deviation):
    """Price one panel colour step against surface deviation, using the side of
    the surface area per budgeted triangle as meshoptimizer's attribute scale."""
    side = np.sqrt(triangle_areas(pos, tris).sum() / max(budget, 1))
    return deviation / (side * max(gfx_color.STEP)) if side > 0 else 0.0


def _label_after(tris_in, labels_in, kept, tris_out):
    """Each output triangle's label: the label most of its vertices carried
    in the input, read through the vertices the simplifier kept."""
    vertex_label = np.full(int(tris_in.max()) + 1, -1)
    for k in range(3):
        vertex_label[tris_in[:, k]] = labels_in
    corner = vertex_label[kept][tris_out]
    same01 = corner[:, 0] == corner[:, 1]
    return np.where(same01 | (corner[:, 0] == corner[:, 2]), corner[:, 0], corner[:, 1])


def merge_close_colours(q, rgb, tolerance):
    """rgb with each vertex that shares a position (a row of `q`) with an
    earlier vertex, in colour order, whose colour is within `tolerance` on
    every channel given that vertex's colour. What stays differs from every
    other colour at its position by more than the tolerance, so merging
    again changes nothing. The tolerance is per RGB: a two-sided vertex's
    front and back colours are each held to it."""
    tolerance = np.tile(tolerance, rgb.shape[1] // len(tolerance))
    _, ids, count = np.unique(q, axis=0, return_inverse=True, return_counts=True)
    order = np.argsort(ids.reshape(-1), kind="stable")
    bounds = np.concatenate([[0], np.cumsum(count)])
    out = rgb.copy()
    for group in np.flatnonzero(count > 1):
        members = order[bounds[group]:bounds[group + 1]]
        kept = []
        for i in members[np.lexsort(rgb[members].T[::-1])]:
            near = next((c for c in kept if np.all(np.abs(rgb[i] - c) <= tolerance)), None)
            if near is None:
                kept.append(rgb[i])
            else:
                out[i] = near
    return out


@dataclass
class Allocation:
    """Source ownership, mesh budgets and post-placement shading."""
    tri_o: object = None
    object_names: tuple = ()
    material_names: tuple = ()
    meshes: tuple = ()
    selection: object = None
    ceiling: object = None
    shade: object = None
    shade_shared: object = None
    report: object = None
    shapes: object = None
    # With seal_seams, the camera region and near plane as leaks.LeakProbes takes them.
    camera: object = None
    # Triangles drawn and stored outside the allocation (cards): (drawn, stored).
    fixed: tuple = (0, 0)
    # Adjustment to both fixed totals once the trial has its final boundary.
    boundary_cost: object = None
    cards: tuple = ()
    output_owners: object = None
    comparison: bool = False
    floors: dict | None = None
    # Seam splits a fit adds per rest triangle (allocate.SPLIT_RATE for a fitted start), reserved in both totals.
    split_rate: float = 0.0
    double_sided: tuple = ()
    held: object = None
    stand_ins: dict | None = None
    defer_skirts: bool = False
    skirts: SkirtEdges | None = field(init=False, default=None)


def object_groups(pos, tris, tri_o, *, welded=None):
    """Objects sharing a welded vertex form one pass, so no pass splits a shared edge."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    if welded is None:
        _, welded = weld_map(pos)
    owners, inverse = np.unique(tri_o, return_inverse=True)
    corners = np.column_stack([welded[tris.ravel()], np.repeat(inverse, 3)])
    corners = np.unique(corners, axis=0)
    shared = corners[1:, 0] == corners[:-1, 0]
    a, b = corners[:-1, 1][shared], corners[1:, 1][shared]
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(owners), len(owners)))
    _, groups = connected_components(graph, directed=False)
    return groups[inverse]


def simplify(pos, rgb, tris, labels, triangles, *, colour_deviation, seal_seams=False,
             position_scale=POSITION_SCALE, allocation, locked_ticks=None, defer=False):
    """Collapse the rest together, and carve repeated shapes through their own stand-ins.
    With defer, return the first allocation and an iterator yielding the finished mesh on demand.
    """
    tri_o = np.zeros(len(tris), dtype=np.int64) if allocation.tri_o is None else np.asarray(allocation.tri_o)
    held = np.zeros(len(tris), dtype=bool) if allocation.held is None else np.asarray(allocation.held, dtype=bool)
    options = REGULARIZE | PERMISSIVE
    caller_locks = None
    if locked_ticks is not None:
        from r3d.cards.openings.rims import rim_locks

        caller_locks = rim_locks(np.rint(pos * position_scale), locked_ticks)
    if seal_seams:
        held_vertices = np.zeros(len(pos), dtype=bool)
        held_vertices[tris[held]] = True
        if caller_locks is not None:
            held_vertices |= caller_locks
        pos, rgb, tris, ownership = repair(pos, rgb, tris, np.column_stack([labels, tri_o, held]),
                                           seal_tolerance(position_scale), held=held_vertices)
        labels, tri_o, held = ownership.T
        held = held.astype(bool)
        options = REGULARIZE_LIGHT | PERMISSIVE
    labels = np.asarray(labels)
    # Held triangles (thinned pieces) pass the collapse whole: their corners are locked, so the rest pays the budget.
    locks = np.zeros(len(pos), dtype=bool)
    locks[tris[held]] = True
    if seal_seams and locked_ticks is not None:
        caller_locks = rim_locks(np.rint(pos * position_scale), locked_ticks)
    probes = None
    if seal_seams and allocation.camera is not None:
        from .leaks import LeakProbes

        probes = LeakProbes(pos, tris, *allocation.camera)
    passes = _simplify_meshes(pos, rgb, tris, labels, tri_o, triangles, allocation, colour_deviation,
                              options, position_scale, locks, held, probes, caller_locks)
    budget = next(passes)
    return (budget, passes) if defer else next(passes)


def _pass_options(options, error):
    if error is not None and error < UNLIMITED_ERROR:
        return options & ~(REGULARIZE | REGULARIZE_LIGHT)
    return options


@dataclass(frozen=True)
class _Collapse:
    points: np.ndarray
    colours: np.ndarray
    triangles: np.ndarray
    labels: np.ndarray
    weight: float
    options: int
    target: int | None
    owners: np.ndarray | None
    cards: tuple = ()
    rim: np.ndarray | None = None

    @cached_property
    def surface(self):
        return detail.SourceSurface(self.points, self.triangles)

    @cached_property
    def face_labels(self):
        if self.owners is None or np.all(self.owners == self.owners[0]):
            return self.labels, None
        values, codes = np.unique(np.column_stack([self.owners, self.labels]), axis=0, return_inverse=True)
        return codes.reshape(-1), values

    @cached_property
    def minimums(self):
        from .objects.stand_ins import box_minimum

        minimums = {}
        for owner, rows in grouped_indices(self.owners).items():
            used, local = np.unique(self.triangles[rows], return_inverse=True)
            faces = local.reshape(-1, 3)
            source = self.points[used], self.colours[used], faces, self.labels[rows]
            minimums[owner] = used, source, box_minimum(self.points[used], faces), None
        return minimums

    def keep_objects(self, result, owners, held, on_floor):
        from .objects.stand_ins import BOX_TRIANGLES, shape_at_floor

        counts = np.bincount(owners, minlength=int(self.owners.max()) + 1)
        small = np.flatnonzero(counts < BOX_TRIANGLES)
        if not len(small):
            return result
        restored = []
        keep = np.ones(len(owners), dtype=bool)
        for owner in small:
            used, source, minimum, floor_shape = self.minimums[owner]
            if counts[owner] < minimum:
                if on_floor is not None:
                    on_floor(source[3][0])
                keep[owners == owner] = False
                if held is not None and np.any(held[used]):
                    restored.append(source)
                    continue
                if floor_shape is None:
                    floor_shape = shape_at_floor(*source, self.options)
                    self.minimums[owner] = used, source, minimum, floor_shape
                if self.cards:
                    from .cards.openings.ornaments import changed_crossings

                    faces = floor_shape.positions[floor_shape.tris]
                    if any(len(changed_crossings(card, source[0][source[2]], faces)[0]) for card in self.cards):
                        restored.append(source)
                        continue
                restored.append((floor_shape.positions, floor_shape.rgb, floor_shape.tris, floor_shape.materials))
        if not restored:
            return result
        p, t, (c, m) = result
        p, c, t, m = _join_passes([(p, c, t[keep], m[keep]), *restored])
        return p, t, (c, m)

    def run(self, error, held, on_floor=None, *, beat=None):
        points, triangles = self.points, self.triangles
        whole = points, triangles, (self.colours, self.labels)
        if self.target is None and error == 0:
            return whole
        target = 0 if self.target is None else self.target
        options = _pass_options(self.options, error)
        rounded = points.astype(np.float32)
        face_labels, lookup = self.face_labels
        fixed = held
        if self.rim is not None:
            # The unrestricted pass cannot slide along an edge. Only that pass pins its interior.
            held = self.rim | held

        def collapse(asked):
            active = triangles
            pins = held
            frozen = None
            while len(active):
                locks = merge_vertex_locks(points, pins, self.surface.flap_locks)
                p, c, t, kept = simplify_with_update(points, self.colours, active, target, self.weight, options,
                                                     vertex_lock=locks, target_error=asked)
                # PRUNE may discard entire components containing locked vertices.
                if options & PRUNE and pins is not None and np.any(pins & ~np.isin(np.arange(len(points)), kept)):
                    p, c, t, kept = simplify_with_update(points, self.colours, active, target, self.weight,
                                                         options & ~PRUNE, vertex_lock=locks, target_error=asked)
                unchanged = np.all(p == rounded[kept], axis=1)
                p[unchanged] = points[kept[unchanged]]
                if not self.cards:
                    break
                from .cards.openings.ornaments import crossing_patch

                # Each retry removes faces and pins their boundary in the remaining input.
                reject = crossing_patch(self.cards, points, active, p[t], kept[t])
                if not reject.any():
                    break
                if frozen is None:
                    frozen = np.zeros(len(triangles), bool)
                frozen[~frozen] = reject
                active = triangles[~frozen]
                pins = np.zeros(len(points), bool) if held is None else held.copy()
                pins[triangles[frozen]] = True
                pins &= np.isin(np.arange(len(points)), active)
            else:
                # Every remaining triangle belongs to a rejected fan.
                return whole

            if target >= len(triangles) and len(t) == len(triangles):
                return whole
            labels = _label_after(triangles, face_labels, kept, t)
            if frozen is not None:
                added = np.setdiff1d(triangles[frozen], kept)
                p = np.vstack((p, points[added]))
                c = np.vstack((c, self.colours[added]))
                local = np.empty(len(points), int)
                local[np.r_[kept, added]] = np.arange(len(p))
                t = np.vstack((t, local[triangles[frozen]]))
                labels = np.r_[labels, face_labels[frozen]]
            if self.owners is None:
                return p, t, (c, labels)
            if lookup is None:
                owners = np.zeros(len(t), dtype=int)
            else:
                owners, labels = lookup[labels].T
            return self.keep_objects((p, t, (c, labels)), owners, held, on_floor)

        if error >= UNLIMITED_ERROR or on_floor is not None:
            result = collapse(error)
        else:
            result = self.surface.measured(error, collapse, whole, beat=beat)[0]
        if not self.cards:
            return result
        from .cards.openings.ornaments import collapse_edges

        p, t, (c, labels) = result
        blocked = {tuple(point) for point in points[fixed]} if fixed is not None else set()
        pins = np.array([tuple(point) in blocked for point in p], dtype=bool)
        t, labels = collapse_edges(self.cards, self.surface, p, t, labels, error, pins)
        return p, t, (c, labels)


def _prepare_pass(pos, rgb, tris, labels, deviation, options, target, owners=None):
    used, local = np.unique(tris, return_inverse=True)
    local = local.reshape(-1, 3)
    points = pos[used]
    # Standalone counts need a weight before the solver has a triangle target.
    weight = colour_weight(points, local, len(local) if target is None else target, deviation)
    if owners is not None:
        _, owners = np.unique(owners, return_inverse=True)
    return used, _Collapse(points, rgb[used], local, labels, weight, options, target, owners)


def _run_pass(pos, rgb, tris, labels, budget, deviation, options, locks=None, *,
              target_error=UNLIMITED_ERROR, on_floor=None, prepared=None, pins=()):
    used, collapse = (_prepare_pass(pos, rgb, tris, labels, deviation, options, budget)
                      if prepared is None else prepared)
    held = None if locks is None else locks[used]
    if len(pins):
        if held is None:
            held = np.zeros(len(used), dtype=bool)
        held[np.searchsorted(used, pins)] = True
    p, t, (c, m) = collapse.run(target_error, held, on_floor)
    log(f"  simplified {len(tris)} -> {len(t)} triangles (budget {budget}, colour weight {collapse.weight:.3g})")
    return p, c, t, m


def _mesh_passes(tri_o, selected, edges, border=None):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    rest = ~np.isin(tri_o, list(selected))
    if border is not None:
        rest |= border
    parts = [rest] if np.any(rest) else []
    parts.extend((tri_o == obj) & ~rest for obj in selected)
    pass_ids = {obj: [i for i, sel in enumerate(parts) if np.any(sel & (tri_o == obj))]
                for obj in np.unique(tri_o)}
    links = []
    touching = {obj for edge in edges for obj in (edge.a, edge.b)}
    policies = {obj: rule.get('seam', 'lock' if obj in touching else 'free') for obj, rule in selected.items()}
    for edge in edges:
        if any(policies.get(obj) == 'weld' for obj in (edge.a, edge.b)):
            links.extend((a, b) for a in pass_ids[edge.a] for b in pass_ids[edge.b])
    a, b = np.array(links, dtype=int).reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(parts), len(parts)))
    _, groups = connected_components(graph, directed=False)
    merged = []
    for group in np.unique(groups):
        members = [parts[i] for i in np.flatnonzero(groups == group)]
        merged.append(np.logical_or.reduce(members))
    return merged, policies


def _placements(shape, pos, tris, parts, single):
    from scipy.spatial import cKDTree
    from .objects.instances import place

    for instance in shape.instances:
        obj = int(instance.object_name)
        sel = parts[single[obj]]
        used = np.unique(tris[sel])
        placed = place(shape.positions, instance.linear, instance.position)
        _, nearest = cKDTree(pos[used]).query(placed)
        # A copy joined by surface holds no locked vertex (rule_shapes), so its nearest rows add nothing here.
        yield instance, used[nearest]


def _carve_shape(shape, pos, rgb, tris, labels, selected, policies, parts, single, placements, locks,
                 options, budget, error, sample, cache):
    from .objects.instances import place_triangles
    from .objects.surface_match import JoinedInstance

    positions, triangles = shape.positions, shape.triangles
    union = np.logical_or.reduce([locks[indices] for _, indices in placements])
    first_indices = placements[0][1]
    inputs = (
        positions, rgb[first_indices], triangles, shape.materials, budget, options,
        union if np.any(union) else None, error, sample)
    if cache is None:
        result = stand_in_within(*inputs)
    else:
        key = trial_key(*inputs)
        if key not in cache:
            cache[key] = stand_in_within(*inputs)
        result = cache[key]
    stand_in, candidates, budget, moved = result
    p, c, t, kept = stand_in.positions, stand_in.rgb, stand_in.tris, stand_in.kept
    row = dict(objects=[int(i.object_name) for i in shape.instances], copies=len(shape.instances),
                       joined=sum(isinstance(i, JoinedInstance) for i in shape.instances),
                       budget=budget, policy=('lock' if np.any(union) else policies[int(shape.instances[0].object_name)]),
                       locked_vertices=int(union.sum()), output_triangles=len(t),
                       stand_in=stand_in.kind, stand_ins=candidates,
                       locked_border_excess=max(0, len(t) - budget) if np.any(union) else 0,
                       surface_error=moved)
    mat = stand_in.materials
    copies = []
    for instance, indices in placements:
        placed, faces = place_triangles(p, t, instance)
        # World-space locked positions must survive local-frame float conversion.
        if kept is not None:
            placed[union[kept]] = pos[indices[kept[union[kept]]]]
        own = mat
        if isinstance(instance, JoinedInstance):
            sel = parts[single[int(instance.object_name)]]
            own = own_materials(placed, faces, mat, pos, tris[sel], labels[sel])
        copies.append((instance, (placed, c.copy(), faces, own.copy())))
    carved = dict(positions=p, tris=t, materials=mat, rule=selected[int(shape.instances[0].object_name)],
                  copies=copies)
    return carved, row


def _carved_shapes(pos, tris, labels, tri_o, selected, locks, single, parts, border):
    """Recover the prototypes that can leave the rest without splitting a welded seam."""
    if len(tri_o) == 0:
        return

    from .objects.instances import source_objects
    from .objects.carve import rule_groups

    mask = np.isin(tri_o, list(single))
    if border is not None:
        mask &= ~border
    names = tuple(str(i) for i in range(int(tri_o.max()) + 1))
    objects = {int(obj.name): obj for obj in source_objects(pos, tris[mask], labels[mask], tri_o[mask], names)}
    held = {obj for obj, index in single.items() if np.any(locks[tris[parts[index]]])}
    for members in rule_groups(selected).values():
        candidates = [objects[obj] for obj in members if obj in single]
        if candidates:
            for shape in rule_shapes(candidates, selected[int(candidates[0].name)], held):
                positions, triangles = weld_keeping(shape.positions, shape.triangles)
                yield replace(shape, positions=positions, triangles=triangles)


@dataclass
class _Pass:
    rows: np.ndarray
    locks: np.ndarray
    run: object
    target: int
    preserve_count: bool = False

    def __post_init__(self):
        self.result, self.row, self.meshes = self.run(())
        original = self.row['output_triangles']
        self.limit = max(original, self.target)
        self.exact = self.preserve_count and original == self.target
        self.pins = np.empty(0, dtype=int)
        self.rounds = 0

    def relock(self, pins):
        while len(pins):
            together = np.concatenate([self.pins, pins])
            candidate = self.run(together)
            if candidate is not None:
                result, row, meshes = candidate
                count = row['output_triangles']
                if count <= self.limit and (not self.exact or count == self.limit):
                    self.result, self.row, self.meshes = result, row, meshes
                    self.pins = together
                    self.rounds += 1
                    return True
            pins = pins[:len(pins) // 2]
        return False


def _seal_passes(probes, passes):
    from .leaks import ROUNDS, changed_bounds, pins

    if not passes:
        return
    row_pass = np.empty(len(probes.tris), dtype=int)
    free = []
    for i, run in enumerate(passes):
        row_pass[run.rows] = i
        used = np.unique(probes.tris[run.rows])
        free.append(used[~run.locks[used]])
    active = set(range(len(passes)))
    sky, changed = [], []
    for round_index in range(ROUNDS + 1):
        p, _, t, _ = _join_passes([mesh for run in passes for mesh in run.meshes])
        holes = probes.holes(p, t, previous=sky, changed=changed)
        counts = np.zeros(len(passes), dtype=int)
        for seen in holes:
            counts[np.unique(row_pass[seen])] += 1
        if not holes or round_index == ROUNDS:
            break

        vertex_pass = np.full(len(probes.positions), -1, dtype=int)
        for i in sorted(active):
            vertex_pass[np.setdiff1d(free[i], passes[i].pins)] = i
        pinned = pins(probes.positions, probes.tris, holes, p, t, vertex_pass >= 0, (row_pass, vertex_pass))
        by_pass = grouped_indices(vertex_pass[pinned])
        previous = {}
        for i, indices in by_pass.items():
            meshes = passes[i].meshes
            if passes[i].relock(pinned[indices]):
                previous[i] = meshes
            else:
                active.remove(i)
        if not previous:
            break
        changed = []
        for i, meshes in previous.items():
            for before, after in zip(meshes, passes[i].meshes, strict=True):
                bounds = changed_bounds(before, after)
                if bounds is not None:
                    changed.append(bounds)

    for run, holes_left in zip(passes, counts):
        run.row.update(leak_rounds=run.rounds, leak_locks=len(run.pins), leak_holes=int(holes_left))


def _shared_passes(pos, rgb, tris, labels, selected, policies, parts, locks, options,
                   bundle, prototypes, single, budget, double_sided, cache):
    from .objects.budget import prototype_groups, stored_count


    def make_pass(shape, piece, placements):
        floor = allocate.cap(piece, budget.floor_share)
        error = min(budget.error, floor)
        sample = allocate.sample_error(piece, error) if budget.error >= floor and error > 0 else None
        target = budget.counts[piece.name]
        rows = np.flatnonzero(np.logical_or.reduce([parts[single[int(i.object_name)]] for i in shape.instances]))

        def run(pins):
            held = locks
            if len(pins):
                held = locks.copy()
                held[pins] = True
            started = perf_counter()
            carved, row = _carve_shape(
                shape, pos, rgb, tris, labels, selected, policies, parts, single, placements, held, options,
                target, error, sample, cache)
            elapsed = perf_counter() - started
            log(f"simplify timing: materials={np.unique(labels[rows]).tolist()} {elapsed:.3f}s")
            meshes = [lit for _, lit in carved['copies']]
            if len(pins):
                if row['surface_error'] > error:
                    return None
                drawn_points = {tuple(point) for p, _, t, _ in meshes for point in p[np.unique(t)]}
                if any(tuple(pos[pin]) not in drawn_points for pin in pins):
                    return None
            drawn = len(shape.instances) * row['output_triangles']
            if bundle:
                groups = prototype_groups(carved, double_sided)
                stored, meshes_count = stored_count(groups), len(groups)
            else:
                stored, meshes_count = drawn, len(shape.instances)
            row.update(error=error, floor=floor, drawn_triangles=drawn, stored_triangles=stored,
                       stored_meshes=meshes_count)
            return carved, row, meshes

        return _Pass(rows, locks, run, target, preserve_count=True)

    return [make_pass(*entry) for entry in prototypes]


MIN_BUDGET_GROWTH = 1.25
ALLOCATION_TRIALS = 3


def stand_in_within(positions, rgb, tris, materials, budget, options, lock, error, sample=None):
    """Grow a stand-in's budget until it fits the measured error."""
    from .objects.stand_ins import BOX_TRIANGLES, StandIn, best_stand_in, box_minimum, shape_at_floor

    current = budget
    options = _pass_options(options, error)
    surface = detail.SourceSurface(positions, tris)
    floor = allocate.Piece("", positions, tris, 1) if sample is not None and lock is None else None
    if floor is not None and budget < len(tris):
        keep = prune_components(positions, tris, error)
        if budget <= np.count_nonzero(keep) < len(tris):
            def fits(stand):
                return (len(stand.tris) == budget and floor.matches_shape(stand.positions, stand.tris)
                        and surface.error(stand.positions, stand.tris) <= error)

            pruned, rows = best_stand_in(positions, rgb, tris[keep], materials[keep], budget,
                                        options, None, accept=fits)
            if pruned is not None:
                return pruned, rows, budget, surface.error(pruned.positions, pruned.tris)

    def run(asked):
        nonlocal current
        if asked != error:
            current = len(tris) if asked == 0 else min(
                len(tris), math.ceil(max(current * MIN_BUDGET_GROWTH, max(budget, 1) * (error / asked) ** 2)))
        stand, candidates = best_stand_in(positions, rgb, tris, materials, current, options, lock, surface=surface)
        return stand.positions, stand.tris, (stand, candidates)

    source = StandIn('source', positions, rgb, tris, materials, np.arange(len(positions)))
    whole = positions, tris, (source, [dict(kind=source.kind, triangles=len(tris), error=0.0, chosen=True)])
    if error is None:
        candidate = run(None)
        moved = detail.surface_error(positions, tris, *candidate[:2])
    else:
        candidate, moved = surface.measured(error, run, whole)
    stand, candidates = candidate[2]
    # A stand-in under its budget keeps its moved vertices; only one over it or off the shape takes the measured level.
    if floor is not None and (len(stand.tris) > budget or not floor.matches_shape(stand.positions, stand.tris)):
        _, faces, count = floor._candidate(sample)
        if len(faces) == count == budget and floor.matches_shape(positions, faces):
            measured = detail.surface_error(positions, tris, positions, faces)
            if measured <= error:
                kept = np.arange(len(positions))
                labels = _label_after(tris, materials, kept, faces)
                stand = StandIn("measured", positions, rgb, faces, labels, kept)
                candidates = [dict(row, chosen=False) for row in candidates]
                candidates.append(dict(kind=stand.kind, triangles=len(faces), error=None, chosen=True))
                current, moved = budget, measured
    if len(stand.tris) < min(len(tris), BOX_TRIANGLES):
        minimum = box_minimum(positions, tris)
        if len(stand.tris) < minimum:
            stand = shape_at_floor(positions, rgb, tris, materials, options, lock)
            moved = detail.surface_error(positions, tris, stand.positions, stand.tris)
            candidates = [dict(row, chosen=False) for row in candidates]
            candidates.append(dict(kind=stand.kind, triangles=len(stand.tris), error=None, chosen=True))
    return stand, candidates, len(tris) if stand.kind == 'source' else current, moved


def rule_shapes(candidates, rule, held):
    """A rule's objects as shapes: exact matches, joined by surface when the rule's `shape` is "surface". A copy
    joined by surface does not share the shape's vertices, so it cannot keep a locked border: a shape with a copy
    in `held` (object ids with a locked border) stays exact."""
    from .objects.instances import match_instances
    from .objects.stand_ins import box_minimum
    from .objects.surface_match import merge

    shapes = match_instances(candidates)
    if rule.get('shape', 'exact') == 'exact':
        return shapes
    locked = [any(int(i.object_name) in held for i in shape.instances) for shape in shapes]
    free = [shape for shape, held in zip(shapes, locked) if not held]
    floors = grouped_indices([box_minimum(shape.positions, shape.triangles) for shape in free])
    return [shape for group in floors.values() for shape in merge([free[i] for i in group])] + [
        shape for shape, held in zip(shapes, locked) if held]



def own_materials(placed, faces, materials, pos, own_tris, own_labels):
    """A copy joined by surface keeps its own materials: each shape material becomes the copy material that lies
    nearest to most of that material's stamped triangles."""
    from .geometry import majority, nearest_triangles, triangle_search

    nearest = nearest_triangles(placed[faces].mean(axis=1), triangle_search(pos[own_tris]))[0]
    found = np.asarray(own_labels)[nearest]
    return majority(materials, found, int(materials.max()) + 1)[materials].astype(np.asarray(materials).dtype)


def _lock_contacts(locks, edges, policies):
    for edge in edges:
        if any(policies.get(obj) == 'lock' or (edge.unshared and policies.get(obj) == 'weld')
               for obj in (edge.a, edge.b)):
            locks[edge.vertices_a] = True
            locks[edge.vertices_b] = True
        # A free mesh frees only its own side, so the rest it touches keeps its border.
        for obj, other, vertices in ((edge.a, edge.b, edge.vertices_b), (edge.b, edge.a, edge.vertices_a)):
            if policies.get(obj) == 'free' and other not in policies:
                locks[vertices] = True


def _rest_pass(pos, rgb, tris, face_labels, tri_o, rows_by_group, capped, locks, held, budget, deviation, options,
               names, *, owner_material, owner_groups, pieces, prepared, cache):
    """Emit the pooled rest, moving groups that need their own error-controlled pass out of it."""
    caps = {group: allocate.piece_error(piece, budget.error, budget.floor_share) if budget.error else 0.0
            for group, piece in pieces.items()}
    capped = dict(capped)
    emitted = []

    def emit(groups, error, accepts=None):
        rows = np.sort(np.concatenate([rows_by_group[group] for group in groups]))
        target = int(held[rows].sum()) + sum(budget.counts.get(str(group), 0) for group in groups)
        source = tris[rows]
        material = face_labels[rows]
        if len(groups) == 1:
            group, = groups
            collapse = prepared[group]
            piece = pieces[group]
            target_error = allocate.sample_error(piece, error) if error > 0 else error
        else:
            target_error = error
            collapse = _prepare_pass(pos, rgb, source, material, deviation, options, target, tri_o[rows])

        def run(pins):
            floor_labels = set()
            started = perf_counter()
            key = None
            if cache is not None and accepts is None and not collapse[1].cards and not len(pins):
                # The same local labels can move in the scene table when another object disappears.
                values, codes = np.unique(material, return_inverse=True)
                key = trial_key(replace(collapse[1], labels=codes), locks[collapse[0]], target_error)
            if key is not None and key in cache:
                p, c, t, local = cache[key]
                m = values[local]
            else:
                p, c, t, m = _run_pass(pos, rgb, source, material, target, deviation, options, locks,
                                       target_error=target_error, on_floor=floor_labels.add if accepts is not None else None,
                                       prepared=collapse, pins=pins)
                if key is not None:
                    cache[key] = p, c, t, np.searchsorted(values, m)
            elapsed = perf_counter() - started
            ids = np.unique(owner_material[material, 1])
            log(f"simplify timing: materials={ids.tolist()} {elapsed:.3f}s")
            owners, materials = owner_material[m].T
            if accepts is not None:
                floor_groups = set(owner_groups[owner_material[list(floor_labels), 0]])
                if not accepts(p, t, owner_groups[owners], floor_groups, target) and len(pins):
                    return None
            mesh = p, c, t, materials
            ids, counts = np.unique(owners, return_counts=True)
            row = dict(objects=[name for group in groups for name in names[group]], copies=1, budget=target, error=error,
                       output_triangles=len(t), locked_vertices=int(locks[collapse[0]].sum()),
                       object_triangles=dict(zip(ids.tolist(), counts.tolist())))
            return (mesh, owners), row, [mesh]

        return _Pass(rows, locks, run, target, preserve_count=len(groups) == 1)

    while True:
        pooled = [group for group in rows_by_group if group not in capped]
        if not pooled:
            break
        if len(pooled) == 1:
            emitted.append(emit(pooled, caps[pooled[0]]))
            break
        rejected = None

        def accepts(p, t, groups, floor_groups, target, pooled=pooled):
            nonlocal rejected
            over = set()
            for group in pooled:
                source, faces = tris[rows_by_group[group]], t[groups == group]
                count = budget.counts[str(group)] + pieces[group].fixed
                # A floor restored after the pooled collapse can spend triangles the pool already used.
                if group in floor_groups and (len(t) > target or len(faces) != count):
                    over.add(group)
                elif not np.array_equal(pos[source], p[faces]) and prepared[group][1].surface.error(p, faces) > caps[group]:
                    over.add(group)
            if rejected is None:
                rejected = over
            return not over

        result = emit(pooled, budget.error, accepts=accepts)
        if not rejected:
            emitted.append(result)
            break
        capped.update((group, caps[group]) for group in pooled if group in rejected)

    for group, error in capped.items():
        emitted.append(emit([group], error))
    return emitted


def _shared_seams(welded, tris, owners):
    """Mark vertex copies at welded positions on the boundary between owners."""
    corners = welded[tris.ravel()]
    owners = np.repeat(owners, tris.shape[1])
    first = np.full(len(welded), owners.max(initial=0), dtype=int)
    last = np.full(len(welded), -1, dtype=int)
    np.minimum.at(first, corners, owners)
    np.maximum.at(last, corners, owners)
    return first[welded] < last[welded]


def rest_piece(group, pos, rgb, tris, labels, owners, locks, deviation=0., options=REST_OPTIONS | PERMISSIVE,
               fixed=0, cards=(), rim=None):
    """Prepare a rest group's floor with the same collapse and retained objects for measurement and emission."""
    used, collapse = _prepare_pass(pos, rgb, tris, labels, deviation, options, None, owners)
    if cards:
        collapse = replace(collapse, cards=cards, rim=None if rim is None else rim[used])
    measure = partial(collapse.run, held=locks[used])
    return allocate.Piece(str(group), collapse.points, collapse.triangles, 1, measure, fixed), used, collapse


def _simplify_meshes(pos, rgb, tris, labels, tri_o, triangles, allocation, deviation, options, position_scale,
                     held_locks, held, probes, rim):
    selected = (match_meshes(tri_o, labels, allocation.object_names, allocation.material_names, allocation.meshes)
                if allocation.selection is None else {obj: rule for obj, rule in allocation.selection.items()
                                                       if np.any(tri_o == obj)})
    edges = contact.contact_graph(pos, tris, tri_o, position_scale, reuse=allocation.floors)
    border = None
    if allocation.cards and rim is not None and selected:
        from .cards.openings.rims import rim_parts

        border = rim_parts(pos, tris, tri_o, rim[tris].any(axis=1))
        remaining = set(tri_o[~border])
        selected = {obj: rule for obj, rule in selected.items() if obj in remaining}
    parts, policies = _mesh_passes(tri_o, selected, edges, border)
    other_locks = held_locks.copy()
    _lock_contacts(other_locks, edges, policies)
    locks = other_locks if rim is None else other_locks | rim
    single = {}
    for index, sel in enumerate(parts):
        objects = np.unique(tri_o[sel])
        if len(objects) == 1 and objects[0] in selected and (border is None or not border[sel].any()):
            single[int(objects[0])] = index
    split_owners = set(tri_o[border]) if border is not None else set()
    prototypes = []
    for shape in _carved_shapes(pos, tris, labels, tri_o, selected, locks, single, parts, border):
        placements = list(_placements(shape, pos, tris, parts, single))
        mask = None if rim is None else np.logical_or.reduce([rim[indices] for _, indices in placements])
        name = shape.instances[0].object_name
        if int(name) in split_owners:
            name = f"copy:{name}"
        piece = allocate.Piece(name, shape.positions, shape.triangles,
                               len(shape.instances), vertex_lock=mask if np.any(mask) else None)
        prototypes.append((shape, piece, placements))
    waiting = [sel for index, sel in enumerate(parts) if index not in single.values()]
    rest = np.logical_or.reduce(waiting) if waiting else np.zeros(len(tris), dtype=bool)

    object_names = allocation.object_names or tuple(map(str, range(int(tri_o.max(initial=0)) + 1)))
    rest_indices = np.flatnonzero(rest)
    tick = seal_tolerance(position_scale)
    pairs, partners = contact.classify_contacts(pos, tris[rest], tri_o[rest], edges, tick, reuse=allocation.floors)
    if pairs:
        _, before = weld_map(pos.astype(np.float32), tolerance=None)
        other_locks |= _shared_seams(before, tris, ~rest)
        locks |= other_locks
        pos, rejected_locks, snapped, stuck = weld_borders(pos, tris, pairs, locks)
        locks |= rejected_locks
        other_locks |= rejected_locks
    else:
        snapped = stuck = 0
    _, welded = weld_map(pos.astype(np.float32), tolerance=None)
    groups = object_groups(pos, tris[rest], tri_o[rest], welded=welded)
    rest_rows, rest_names = {}, {}
    owner_groups = np.empty(len(object_names), dtype=int)
    seam_owners = tri_o.copy()
    for local in grouped_indices(groups).values():
        rows = rest_indices[local]
        members = np.unique(tri_o[rows])
        group = int(members[0])
        rest_rows[group] = rows
        rest_names[group] = [object_names[obj] for obj in members]
        owner_groups[members] = group
        seam_owners[rows] = group
    seams = _shared_seams(welded, tris, seam_owners)
    rest_locks = locks | seams
    if allocation.cards and rim is not None:
        from .cards.openings.rims import rim_locks

        corners = np.rint(np.vstack([card.corners for card in allocation.cards]) * position_scale)
        rest_locks = other_locks | seams | rim_locks(np.rint(pos * position_scale), corners)
    rest_options = options | REST_OPTIONS
    owner_material, face_labels = np.unique(np.column_stack([tri_o, labels]), axis=0, return_inverse=True)
    face_labels = face_labels.reshape(-1)
    prepared, rest_pieces = {}, {}
    by_group = defaultdict(list)
    for card in allocation.cards:
        for group in np.unique(owner_groups[np.intersect1d(card.objects, tri_o[rest])]):
            by_group[group].append(card)
    for group, rows in rest_rows.items():
        cards = tuple(by_group[group])
        piece, used, collapse = rest_piece(group, pos, rgb, tris[rows], face_labels[rows], tri_o[rows],
                                          rest_locks, deviation, rest_options, int(held[rows].sum()), cards, rim)
        prepared[group] = used, collapse
        rest_pieces[group] = piece
    stand_ins = allocation.stand_ins or {}
    stand_in_pieces = {obj: allocate.Piece(str(obj), mesh[0], mesh[2], 1, constant=True)
                       for obj, mesh in stand_ins.items()}
    if allocation.floors is not None:
        # Match complete local inputs, including colours and seam locks. Global label numbers can shift
        # when a lower-numbered object disappears. Only equality of those labels matters to the collapse.
        def reusable(piece, inputs):
            key = trial_key(inputs)
            return replace(piece, measurements=allocation.floors.setdefault(key, allocate.Measurements()))

        prototypes = [(shape, reusable(piece, piece), placements) for shape, piece, placements in prototypes]
        for group, piece in rest_pieces.items():
            used, collapse = prepared[group]
            if not collapse.cards:
                codes = np.unique(collapse.labels, return_inverse=True)[1]
                inputs = replace(collapse, labels=codes), rest_locks[used], piece.fixed
                rest_pieces[group] = reusable(piece, inputs)
    pieces = [*(piece for _, piece, _ in prototypes), *rest_pieces.values(), *stand_in_pieces.values()]
    held_count = int(np.count_nonzero(held & rest))
    fixed = tuple(count + held_count for count in allocation.fixed)
    costs = None
    rest_excess = boundary_excess = 0
    split_pieces = frozenset(piece.name for piece in (*rest_pieces.values(), *stand_in_pieces.values()))
    for trial in range(ALLOCATION_TRIALS):
        splits = allocate.Splits(allocation.split_rate, split_pieces, held_count + rest_excess)
        budget = allocate.allocate(pieces, triangles, allocation.ceiling,
                                   tuple(count + rest_excess + boundary_excess for count in fixed), costs, splits,
                                   allocation.comparison, allocation.boundary_cost is not None)
        if trial == 0:
            yield budget
        capped = {group: allocate.cap(piece, budget.floor_share) for group, piece in rest_pieces.items()
                  if budget.error and allocate.cap(piece, budget.floor_share) <= budget.error}
        for group, (_, collapse) in prepared.items():
            # A floor comparison emits each measured piece at its own cap.
            if collapse.cards or allocation.comparison:
                capped[group] = allocate.piece_error(rest_pieces[group], budget.error, budget.floor_share)
        carved_passes = _shared_passes(pos, rgb, tris, labels, selected, policies, parts, locks,
                                       options, allocation.shapes is not None, prototypes, single, budget,
                                       allocation.double_sided, allocation.floors)
        rest_passes = _rest_pass(
            pos, rgb, tris, face_labels, tri_o, rest_rows, capped, rest_locks, held, budget, deviation, rest_options,
            rest_names, owner_material=owner_material, owner_groups=owner_groups, pieces=rest_pieces,
            prepared=prepared, cache=allocation.floors)
        if probes is not None:
            _seal_passes(probes, carved_passes + rest_passes)
        shapes, shared = [p.result for p in carved_passes], [p.row for p in carved_passes]
        emitted, rest_report = [p.result[0] for p in rest_passes], [p.row for p in rest_passes]
        rest_mesh = _join_passes(emitted) if emitted else None
        borders = None
        if partners and rest_mesh is not None:
            # Supporting objects can land in different passes with different caps.
            owners = np.concatenate([p.result[1] for p in rest_passes])
            borders = skirts.skirt_edges(rest_mesh[0], rest_mesh[2], owners, partners)
        skirted = len(borders.adjacent) if borders is not None else 0
        skirt_triangles = skirted * skirts.TRIANGLES_PER_QUAD
        for obj, piece in stand_in_pieces.items():
            count = len(stand_ins[obj][2])
            rest_report.append(dict(objects=[object_names[obj]], copies=1, budget=budget.counts[piece.name],
                                    error=allocate.piece_error(piece, budget.error, budget.floor_share),
                                    output_triangles=count, locked_vertices=0, object_triangles={obj: count}))
        rest_count = sum(row['output_triangles'] for row in rest_report) + skirt_triangles
        rest_budget = sum(row['budget'] for row in rest_report)
        adjustment = 0
        if allocation.boundary_cost and rest_mesh is not None:
            adjustment = allocation.boundary_cost(rest_mesh[0], rest_mesh[2])
        drawn = allocation.fixed[0] + adjustment + rest_count + sum(row['drawn_triangles'] for row in shared)
        stored = allocation.fixed[1] + adjustment + rest_count + sum(row['stored_triangles'] for row in shared)
        reserve = allocate.split_reserve(rest_count, allocation.split_rate)
        log(f"  shared error trial {trial + 1}: {budget.error:.6g}, drawn {drawn}/{triangles}, "
            f"stored {stored}/{allocation.ceiling}, split reserve {reserve}")
        if allocation.comparison or allocate.within(drawn + reserve, stored + reserve, triangles, allocation.ceiling):
            break
        # Stitches belong to the card and never generate rest seam splits.
        boundary_excess = adjustment
        rest_excess = max(rest_excess, rest_count - rest_budget)
        costs = {piece.name: (max(0, row['output_triangles'] - budget.counts[piece.name]), row['stored_meshes'])
                 for (_, piece, _), row in zip(prototypes, shared)}
    if not allocation.comparison:
        allocate.check(drawn + reserve, stored + reserve, triangles, allocation.ceiling)

    shade = allocation.shade_shared or allocation.shade
    for shape in shapes:
        if shade is not None and not (allocation.comparison and allocation.shade_shared):
            # Shared copies shade in prototype material order, which their triangle list shares.
            shape['copies'] = [(instance, shade(*lit, groups=shape['materials'])[0]) for instance, lit in shape['copies']]
    emitted = []
    rest_owners = np.concatenate([p.result[1] for p in rest_passes]) if rest_passes else np.empty(0, int)
    if rest_mesh is not None:
        p, c, t, m = rest_mesh
        if len(rest_passes) > 1:
            first, welded = weld_map(np.column_stack([p, c]), tolerance=None)
            p, c, t = p[first], c[first], welded[t]
        if len(t) and shade is not None and np.any(np.isin(tri_o[rest], list(selected))):
            source_count = len(t)
            (p, c, t, m), source_rows = shade(p, c, t, m)
            rest_owners = rest_owners[source_rows]
            removed = source_count - len(t)
            if borders is not None:
                rows = np.full(source_count, -1, dtype=int)
                rows[source_rows] = np.arange(len(t))
                adjacent = rows[borders.adjacent]
                keep = adjacent >= 0
                borders = SkirtEdges(adjacent[keep], borders.corners[keep], borders.normals[keep],
                                     borders.depth[keep]) if keep.any() else None
                skirted = int(keep.sum())
                kept_triangles = skirted * skirts.TRIANGLES_PER_QUAD
                removed += skirt_triangles - kept_triangles
                skirt_triangles = kept_triangles
            drawn -= removed
            stored -= removed
            reserve = allocate.split_reserve(rest_count - removed, allocation.split_rate)
        emitted.append((p, c, t, m))
    owners = [rest_owners, *(np.full(len(mesh[2]), obj) for obj, mesh in stand_ins.items())]
    if allocation.shapes is None:
        owners[:0] = [np.full(len(lit[2]), int(instance.object_name))
                      for shape in shapes for instance, lit in shape["copies"]]
    allocation.output_owners = np.concatenate(owners)
    emitted.extend(stand_ins.values())
    if allocation.shapes is None:
        placed = [lit for shape in shapes for _, lit in shape['copies']]
        if borders is not None and placed:
            borders = replace(borders, adjacent=borders.adjacent + sum(len(mesh[2]) for mesh in placed))
        emitted[:0] = placed
    else:
        allocation.shapes.extend(shapes)
    log(f"  allocation_trials={trial + 1}")
    object_triangles = Counter()
    for entry in rest_report:
        object_triangles.update(entry['object_triangles'])
    for entry in shared:
        object_triangles.update({obj: entry['output_triangles'] for obj in entry['objects']})
        entry['objects'] = [object_names[obj] for obj in entry['objects']]
    if allocation.report is not None:
        allocation.report.update(
            error=budget.error, floor_share=budget.floor_share, allocation_trials=trial + 1, rest_budget=rest_budget, ceiling=allocation.ceiling, split_reserve=reserve,
            passes=shared + rest_report, meshes=shared, scene_total=drawn, stored_total=stored, output_triangles=drawn,
            object_triangles=dict(object_triangles),
            rest_contacts=dict(snapped_pairs=snapped, rejected_components=stuck,
                               skirted_edges=skirted, skirt_triangles=skirt_triangles),
            contacts=[dict(a=object_names[e.a], b=object_names[e.b], unshared=e.unshared,
                           vertices_a=e.vertices_a.tolist(), vertices_b=e.vertices_b.tolist()) for e in edges])
    if not emitted:
        yield pos[:0], rgb[:0], tris[:0], labels[:0]
        return
    positions, colours, triangles, materials = _join_passes(emitted)
    if not selected and options & REGULARIZE_LIGHT:
        rounded = np.clip(np.rint(colours), 0, 255)
        colours = merge_close_colours(np.round(positions * position_scale).astype(np.int64), rounded,
                                      SEAM_COLOUR_TOLERANCE)
    if allocation.defer_skirts:
        allocation.skirts = borders
    else:
        positions, colours, triangles, materials = skirts.append_skirts(positions, colours, triangles, materials, borders)
    if len(triangles) > len(allocation.output_owners):
        allocation.output_owners = np.pad(allocation.output_owners, (0, len(triangles) - len(allocation.output_owners)),
                                          constant_values=-1)
    yield positions, colours, triangles, materials


def _join_passes(passes):
    """Combine pass-local meshes for scene shading and output."""
    if len(passes) == 1:
        return passes[0]
    out_p, out_c, out_t, out_m = [], [], [], []
    base = 0
    for p, c, t, m in passes:
        out_p.append(p)
        out_c.append(c)
        out_t.append(t + base)
        out_m.append(m)
        base += len(p)
    return np.concatenate(out_p), np.concatenate(out_c), np.concatenate(out_t), np.concatenate(out_m)

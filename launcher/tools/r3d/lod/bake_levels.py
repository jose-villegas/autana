"""A lit mesh's levels of detail as lit_mesh.py bakes them: every level's
clusters with their colours, and the group records the device's pick reads
(render/r3d_lit_mesh.h, docs/render/frame/Levels-of-Detail.md).

Each sidedness gets its own hierarchy (levels.py), welded and position-only,
with the positions both share locked so the two never part. clusterlod's
finest clusters are level 0 and keep the bake's own triangles and colours. A
coarser cluster's vertices are a subset of the finer ones; its group's inner
vertices are pushed outward until no finer vertex lies outside it, at most by
the group's error, so a coarser level covers what the finer one covered, short
of rounding to ticks and of a point next to the locked border. Its
border stays where the finer level put it, and neighbours never crack. A
coarse cluster fits its vertex colours to samples across its faces. Each
sample reads the nearest level-0 point facing its way, as does the middle
of each flat triangle.

Group bounds and errors are rounded outward and up, then grown so each holds
every group simplified into it with LOD_ENCLOSE_MARGIN to spare and carries
at least its error. A group that would not fit the format's int16 bounds or
uint16 error is dropped with every group above it: its finer clusters stay
drawn at every distance. Groups join finest first, and the first whose
clusters would take the mesh past the format's vertex, triangle or cluster
count is dropped with every coarser one.
"""

from collections import defaultdict
from time import perf_counter
from typing import NamedTuple

import numpy as np
from scipy.spatial import cKDTree

from r3d.geometry import closest_point_on_triangles, edge_uses, face_normals, vertex_normals
from r3d import face_fit, lit_mesh, log
from r3d.lit_mesh import oriented
from r3d.lod.levels import build_levels
from r3d.mesh_asset import LOD_ENCLOSE_MARGIN, LOD_NONE

INT16_MAX = 32767
ERROR_MAX = LOD_NONE - 1  # an error fits uint16
# Level-0 triangles tried for each sample, nearest middle first.
SAMPLE_CANDIDATES = 16
# Fine vertices measured against the coarse triangles at once.
PUSH_CHUNK = 256
# The push's rounds, and the ticks of push left that end them early.
PUSH_ROUNDS = 4
PUSH_DONE = 0.25
# A movable weight below this cannot lift its point: the sample sits on the border.
PUSH_WEIGHT_MIN = 1e-3


class Baked(NamedTuple):
    """The mesh's vertex rows with the coarser levels' appended, its clusters
    as lit_mesh.py lays them out, and the group rows (centre x y z, radius,
    error; ticks)."""
    q: np.ndarray
    col: object
    entries: list
    groups: np.ndarray


def border_vertices(ids):
    """The welded ids on an edge that bounds the triangles `ids` (T x 3): used
    by one triangle, or by more than two."""
    edges, _slot, uses = edge_uses(ids)
    return np.unique(edges[uses != 2])


def push_outward(fine_ids, fine_pos, coarse_ids, cap, locked=None):
    """Integer corner positions (Nc x 3 x 3) of the coarse triangles
    `coarse_ids` (welded ids) simplified from the fine ones (ids and drawn
    positions, Nf x 3 and Nf x 3 x 3). Every vertex starts where the fine
    level draws it; those off the fine patch's border move along their
    area-weighted normal until no fine vertex lies outside the coarse triangle
    nearest it, or until each has moved `cap`. A fine vertex outside by d over
    a triangle whose movable corners weigh w in it asks each of them for d / w;
    PUSH_ROUNDS rounds follow the triangles as they turn."""
    ids, pos = fine_ids.reshape(-1), fine_pos.reshape(-1, 3).astype(np.float64)
    vertices, first = np.unique(ids, return_index=True)
    fine = pos[first]
    corner = np.searchsorted(vertices, coarse_ids)
    assert np.all(vertices[corner] == coarse_ids), "a coarse vertex is not a fine one"
    movable = ~np.isin(vertices, border_vertices(fine_ids))
    if locked is not None:
        movable &= ~locked[vertices]
    at, moved = fine.copy(), np.zeros(len(vertices))
    for _ in range(PUSH_ROUNDS):
        need = np.minimum(outside_need(fine, at, corner, movable), cap - moved)
        if need.max(initial=0.0) <= PUSH_DONE:
            break
        a, b, c = at[corner[:, 0]], at[corner[:, 1]], at[corner[:, 2]]
        direction = np.zeros_like(at)
        for k in range(3):
            np.add.at(direction, corner[:, k], np.cross(b - a, c - a))
        direction /= np.maximum(np.linalg.norm(direction, axis=1, keepdims=True), 1e-12)
        at += need[:, None] * direction
        moved += need
    return np.rint(at).astype(np.int64)[corner]


def outside_need(fine, at, corner, movable):
    """How far each coarse vertex must move for the fine vertices `fine` to
    lie on or inside the coarse triangles `corner` drawn at `at`: per fine
    vertex outside its nearest triangle by d, d over the weight that
    triangle's movable corners have at its nearest point, the most asked."""
    a, b, c = at[corner[:, 0]], at[corner[:, 1]], at[corner[:, 2]]
    normal = np.cross(b - a, c - a)
    unit = normal / np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
    need = np.zeros(len(at))
    tris = len(corner)
    for start in range(0, len(fine), PUSH_CHUNK):
        q = fine[start:start + PUSH_CHUNK]
        rows = np.repeat(q, tris, axis=0)
        ta, tb, tc = (np.tile(v, (len(q), 1)) for v in (a, b, c))
        bary, distance = closest_point_on_triangles(rows, ta, tb, tc)
        nearest = np.argmin(distance.reshape(len(q), tris), axis=1)
        picked = np.arange(len(q)) * tris + nearest
        closest = bary[picked, :1] * ta[picked] + bary[picked, 1:2] * tb[picked] + bary[picked, 2:] * tc[picked]
        outside = np.maximum(((rows[picked] - closest) * unit[nearest]).sum(axis=1), 0.0)
        weight = (bary[picked] * movable[corner[nearest]]).sum(axis=1)
        share = np.where(weight > PUSH_WEIGHT_MIN, outside / np.maximum(weight, PUSH_WEIGHT_MIN), 0.0)
        for k in range(3):
            np.maximum.at(need, corner[nearest, k], np.where(movable[corner[nearest, k]], share, 0.0))
    return need


class Level0:
    """Colours read off the level-0 triangles: the nearest point to a
    sample, among triangles facing the same way when any of the nearest do."""

    def __init__(self, q, col, tris, face):
        self.col, self.tris, self.face = col, tris, face
        self.a, self.b, self.c = (q[tris[:, k]].astype(np.float64) for k in range(3))
        normal = np.cross(self.b - self.a, self.c - self.a)
        self.normal = normal / np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
        self.tree = cKDTree((self.a + self.b + self.c) / 3.0)

    def nearest(self, points, normals):
        """(triangle, barycentrics) of the nearest level-0 point to each sample."""
        k = min(SAMPLE_CANDIDATES, len(self.tris))
        _, candidates = self.tree.query(points, k=k)
        candidates = candidates.reshape(len(points), k)
        flat = candidates.reshape(-1)
        rows = np.repeat(points, k, axis=0)
        bary, distance = closest_point_on_triangles(rows, self.a[flat], self.b[flat], self.c[flat])
        distance = distance.reshape(len(points), k)
        facing = ((self.normal[flat] * np.repeat(normals, k, axis=0)).sum(axis=1) >= 0).reshape(len(points), k)
        best = np.argmin(np.where(facing | ~facing.any(axis=1, keepdims=True), distance, np.inf), axis=1)
        picked = np.arange(len(points)) * k + best
        return flat[picked], bary[picked]

    def vertex_colours(self, points, normals):
        triangle, bary = self.nearest(points, normals)
        corners = self.col[self.tris[triangle]].astype(np.float64)
        return np.clip(np.rint((bary[:, :, None] * corners).sum(axis=1)), 0, 255).astype(np.int64)

    def face_colours(self, points, normals):
        return self.face[self.nearest(points, normals)[0]]


def quantised_groups(sphere, error, sources):
    """(rows, kept): each group's (centre, radius, error) in ticks, rounded
    outward and up and grown to hold every group in `sources[g]` (all of a
    lower id) with LOD_ENCLOSE_MARGIN to spare, and whether it fits the
    format; a group over a dropped one is dropped."""
    rows = np.zeros((len(sphere), 5), dtype=np.int64)
    kept = np.ones(len(sphere), dtype=bool)
    for g in range(len(sphere)):
        centre = np.rint(sphere[g, :3]).astype(np.int64)
        shift = np.linalg.norm(sphere[g, :3] - centre)
        # The push moves a vertex by at most the error, outward of the sphere clusterlod measured.
        radius = int(np.ceil(sphere[g, 3] + shift + error[g]))
        err = int(np.ceil(error[g]))
        for s in sources[g]:
            kept[g] &= kept[s]
            gap = int(np.ceil(np.sqrt(float(((centre - rows[s, :3]) ** 2).sum()))))
            radius = max(radius, gap + int(rows[s, 3]) + LOD_ENCLOSE_MARGIN)
            err = max(err, int(rows[s, 4]))
        kept[g] &= bool(np.all(np.abs(centre) <= INT16_MAX)) and radius <= INT16_MAX and err <= ERROR_MAX
        rows[g] = (*centre, radius, err)
    return rows, kept


def within_format(rows, kept, cost, used):
    """kept, less the groups from the first, finest first (by error, then id,
    so a group comes after its sources), whose `cost` (vertices, triangles,
    clusters) would take the mesh's `used` past the format's counts."""
    order = np.lexsort((np.arange(len(rows)), rows[:, 4]))
    total = used + np.cumsum(cost[order] * kept[order, None], axis=0)
    fits = np.all(total <= (lit_mesh.MAX_VERTICES, lit_mesh.MAX_TRIANGLES, lit_mesh.MAX_CLUSTERS), axis=1)
    kept = kept.copy()
    kept[order[np.argmin(fits):] if not fits.all() else []] = False
    return kept


def guarded_groups(kept, coarse, sources, fine, rectangles):
    """Reject new plane crossings after the coarse push, then drop every dependent group."""
    from r3d.cards.openings.ornaments import Rectangle, collapse_edges, crosses
    from r3d.objects.detail import SourceSurface
    from r3d.cards.openings.walls import WallPlane

    if not coarse:
        return
    faces = np.concatenate([entry["corners"] for entry in coarse])
    groups = np.repeat([entry["own"] for entry in coarse], [len(entry["corners"]) for entry in coarse])
    cards = []
    for corners in rectangles:
        u, v = corners[[1, -1]] - corners[0]
        u, v = u / np.linalg.norm(u), v / np.linalg.norm(v)
        normal = np.cross(v, u)
        plane = WallPlane(normal, corners[0] @ normal, u, v, None, 1.)
        uv = plane.uv(corners)
        card = Rectangle(plane, [], uv.min(axis=0), uv.max(axis=0), None, 0)
        cards.append(card)
        changed = np.flatnonzero(crosses(card, faces))
        if len(changed):
            original = {frozenset(map(tuple, face)) for face in fine[crosses(card, fine)]}
            for row in changed:
                if frozenset(map(tuple, faces[row])) not in original:
                    kept[groups[row]] = False
    for group, children in enumerate(sources):
        if any(not kept[child] for child in children):
            kept[group] = False

    # A cluster is independent of its neighbours only on a complete planar fan.
    # Require zero additional error so every object cap and group bound still holds.
    for entry in coarse:
        if not kept[entry["own"]]:
            continue
        corners = entry["corners"]
        lo, hi = corners.min(axis=(0, 1)), corners.max(axis=(0, 1))
        nearby = [card for card in cards if (card.corners.max(axis=0) >= lo).all()
                  and (card.corners.min(axis=0) <= hi).all()]
        if nearby:
            p, inverse = np.unique(corners.reshape(-1, 3), axis=0, return_inverse=True)
            t = inverse.reshape(-1, 3)
            surface = SourceSurface(p.astype(float), t)
            reduced, _ = collapse_edges(nearby, surface, surface.positions, t, np.zeros(len(t), int),
                                        0., np.zeros(len(p), bool), planar=True)
            entry["corners"] = p[reduced]


def bake_levels(q, col, tris, double, face, meshlet_triangles, cluster, locked_ticks=None, rectangles=()):
    """The levels of a welded bake (q ticks, col and face colours or None,
    tris rows into q, double per triangle), clusters of at most
    meshlet_triangles; triangles whose corners share a position draw nothing
    and are left out. `cluster`, per row and ascending, is the plain bake's
    cluster each triangle sits in: those clusters, in that order and their
    rows in order, are the finest level."""
    welded, wid = np.unique(q, axis=0, return_inverse=True)
    wid = wid.reshape(-1)
    wt = wid[tris]
    double = np.asarray(double)
    keep = (wt[:, 0] != wt[:, 1]) & (wt[:, 1] != wt[:, 2]) & (wt[:, 0] != wt[:, 2])
    used = np.zeros((2, len(welded)), dtype=bool)
    for side in (0, 1):
        used[side, wt[keep & (double == side)].reshape(-1)] = True
    shared = used[0] & used[1]
    locked = None
    if locked_ticks is not None:
        from r3d.cards.openings.rims import rim_locks

        locked = rim_locks(welded, locked_ticks)
        shared |= locked
    level0 = Level0(q, col, tris[keep], None if face is None else np.asarray(face)[keep])
    entries, coarse, spheres, errors, sources = [], [], [], [], []
    for side in (0, 1):
        member = np.flatnonzero(keep & (double == side))
        if len(member):
            levels = build_levels(welded, wt[member], meshlet_triangles, shared,
                                  np.unique(cluster[member], return_counts=True)[1])
            side_entries, side_coarse, side_groups = side_levels(levels, welded, wt, tris, face, member, side,
                                                                 len(spheres), locked)
            entries += side_entries
            coarse += side_coarse
            spheres += side_groups[0]
            errors += side_groups[1]
            sources += side_groups[2]
    # The plain bake's clusters in its order, both sidednesses together.
    entries = [{k: v for k, v in e.items() if k != "rows"} for e in sorted(entries, key=lambda e: int(e["rows"][0]))]
    rows, kept = quantised_groups(np.array(spheres).reshape(-1, 4), np.array(errors), sources)
    if rectangles:
        guarded_groups(kept, coarse, sources, q[tris], rectangles)
    cost = np.zeros((len(rows), 3), dtype=np.int64)
    for e in coarse:
        cost[e["own"]] += (len(np.unique(e["corners"].reshape(-1, 3), axis=0)), len(e["corners"]), 1)
    used = np.sum([(len(np.unique(e["tris"])), len(e["tris"]), 1) for e in entries], axis=0)
    kept = within_format(rows, kept, cost, used)
    return finish(q, col, level0, entries, coarse, rows, kept)


def side_levels(levels, welded, wt, tris, face, member, side, group_base, locked=None):
    """One sidedness's level-0 entries, its coarse clusters (welded corner ids
    and drawn corner positions), and its groups that have simplified
    clusters: their spheres, errors and source groups, numbered from
    group_base."""
    first, count = levels.cluster_first, levels.cluster_triangles
    corner_ids = [levels.indices[first[c]:first[c] + 3 * count[c]].reshape(-1, 3) for c in range(len(first))]
    by_shape = defaultdict(list)
    for t in member:
        by_shape[oriented(wt[t])].append(t)
    for shapes in by_shape.values():
        shapes.reverse()
    produced = np.zeros(int(levels.cluster_group.max()) + 1, dtype=bool)
    produced[levels.cluster_refined[levels.cluster_refined >= 0]] = True
    number = np.full(len(produced), -1, dtype=np.int64)
    number[produced] = group_base + np.arange(int(produced.sum()))

    def group_id(g):
        return LOD_NONE if g < 0 or number[g] < 0 else int(number[g])

    drawn = [None] * len(first)
    entries, coarse = [], []
    for c in np.flatnonzero(levels.cluster_refined < 0):
        # The given cluster's rows in their own order, whatever order clusterlod hands them back in.
        rows = np.sort([by_shape[oriented(t)].pop() for t in corner_ids[c]])
        drawn[c] = welded[corner_ids[c]]
        entries.append({"double": side, "rows": rows, "tris": tris[rows],
                        "face": None if face is None else np.asarray(face)[rows],
                        "own": LOD_NONE, "parent": group_id(levels.cluster_group[c])})
    spheres, errors, sources = [], [], []
    for g in np.flatnonzero(produced):
        inputs = np.flatnonzero(levels.cluster_group == g)
        outputs = np.flatnonzero(levels.cluster_refined == g)
        error = float(levels.own_error[outputs[0]])
        fine_ids = np.concatenate([corner_ids[c] for c in inputs])
        coarse_ids = np.concatenate([corner_ids[c] for c in outputs])
        moved = push_outward(fine_ids, np.concatenate([drawn[c] for c in inputs]), coarse_ids, error, locked)
        at = 0
        for c in outputs:
            drawn[c] = moved[at:at + len(corner_ids[c])]
            at += len(corner_ids[c])
            coarse.append({"double": side, "corners": drawn[c], "own": group_id(g),
                           "parent": group_id(levels.cluster_group[c])})
        spheres.append(levels.own_sphere[outputs[0]])
        errors.append(error)
        sources.append(sorted({group_id(levels.cluster_refined[c]) for c in inputs} - {LOD_NONE}))
    return entries, coarse, (spheres, errors, sources)


def finish(q, col, level0, entries, coarse, rows, kept):
    """The coarse clusters sampled and appended as vertex rows, the dropped
    groups' clusters left out and their numbers closed up."""
    number = np.full(len(rows), LOD_NONE, dtype=np.int64)
    number[kept] = np.arange(int(kept.sum()))

    def renumbered(e):
        return dict(e, own=LOD_NONE if e["own"] == LOD_NONE else int(number[e["own"]]),
                    parent=LOD_NONE if e["parent"] == LOD_NONE else int(number[e["parent"]]))

    coarse = [e for e in coarse if kept[e["own"]]]
    flat, coloured = level0.face is not None, col is not None
    face = None
    if coarse and flat:
        corners = np.concatenate([e["corners"] for e in coarse]).astype(np.float64)
        normals, _ = face_normals(corners.reshape(-1, 3), np.arange(corners.size // 3).reshape(-1, 3))
        face = level0.face_colours(corners.mean(axis=1), normals)
    rows_q, rows_col, base, at_face = [q], [col], len(q), 0
    out = [renumbered(e) for e in entries]
    fits, query_points, query_normals = [], [], []
    for e in coarse:
        unique, inverse = np.unique(e["corners"].reshape(-1, 3), axis=0, return_inverse=True)
        local = inverse.reshape(-1, 3)
        rows_q.append(unique)
        if coloured:
            p = unique.astype(np.float64)
            samples, weights, area, points, normals, _ = face_fit.face_points(p, vertex_normals(p, local), local)
            fits.append((len(p), local, samples, weights, area))
            query_points.append(points)
            query_normals.append(normals)
        out.append(renumbered({"double": e["double"], "tris": base + local,
                               "face": face[at_face:at_face + len(local)] if flat else None, "own": e["own"],
                               "parent": e["parent"]}))
        base += len(unique)
        at_face += len(local)
    if fits:
        colours = level0.vertex_colours(np.concatenate(query_points), np.concatenate(query_normals))
        splits = np.cumsum([len(points) for points in query_points[:-1]], dtype=int)
        rows_col.extend(face_fit.vertex_colours(*fit, samples)
                        for fit, samples in zip(fits, np.split(colours, splits), strict=True))
    return Baked(np.concatenate(rows_q), np.concatenate(rows_col) if coloured else None, out, rows[kept])


def bake_lit_mesh(positions, rgb, tris, double, position_scale=None, leaf_triangles=None,
                  meshlet_triangles=None, face_rgb=None, lod=True, vertex_uvs=None, vertex_pages=None,
                  back_rgb=None, back_face_rgb=None, triangles_per_cluster=None, locked_ticks=None, rectangles=()):
    """Assemble a plain mesh or its CPU-built hierarchy from the same welded triangles; back colours ride every
    level beside the front ones (lit_mesh.both_sides())."""
    position_scale = lit_mesh.POSITION_SCALE if position_scale is None else position_scale
    leaf_triangles = lit_mesh.LEAF_TRIANGLES if leaf_triangles is None else leaf_triangles
    meshlet_triangles = lit_mesh.MESHLET_TRIANGLES if meshlet_triangles is None else meshlet_triangles
    plain = lit_mesh.bake_lit_mesh(positions, rgb, tris, double, position_scale, leaf_triangles,
                                  meshlet_triangles, face_rgb, vertex_uvs, vertex_pages, back_rgb, back_face_rgb,
                                  triangles_per_cluster)
    if not lod or vertex_uvs is not None:
        return plain
    q, col, tris, double, face = lit_mesh.finest_triangles(plain)
    counts = np.array([c[3] for c in plain.clusters])
    assert len(tris) == counts.sum(), "re-welding the plain bake dropped a triangle"
    # The levels take the meshlets in the order they were cut, not the tree's, so the tree changes only the cull.
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    by_cut = np.argsort(plain.entry_order)
    rows = np.concatenate([np.arange(starts[c], starts[c] + counts[c]) for c in by_cut])
    tris, double = tris[rows], double[rows]
    face = None if face is None else face[rows]
    started = perf_counter()
    levels = bake_levels(q, col, tris, double, face, meshlet_triangles, np.repeat(np.arange(len(counts)), counts[by_cut]),
                         locked_ticks, rectangles)
    log(f"levels timing: triangles={len(tris)} {perf_counter() - started:.3f}s")
    if not len(levels.groups):
        return plain
    sided = (plain.back_rgb if face is None else plain.back_face_colors) is not None
    return lit_mesh.split_back(lit_mesh.assemble(levels.q, levels.col, levels.entries, position_scale,
                                                 leaf_triangles, levels.groups), sided)

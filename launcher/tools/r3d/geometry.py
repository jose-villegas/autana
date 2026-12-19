"""Plain triangle-mesh arithmetic shared by the other modules."""

import math
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree


# Positions closer than this (model units) are one point.
WELD_TOLERANCE = 1e-3
# A box's twelve outward triangles over its corners in x, y, z bit order (corner k is at the bits of k, x highest).
BOX_FACES = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1],
                      [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])


def trial_key(*inputs):
    """Fingerprint local inputs independently of the scene's vertex numbering."""
    from hashlib import blake2b
    import pickle

    return blake2b(pickle.dumps(inputs, protocol=pickle.HIGHEST_PROTOCOL)).digest()


def part_labels(p, tri_v, tri_o):
    """Per triangle, its connected part: triangles of one object that share a welded position. Parts are numbered
    by object, then by first triangle. Also per part, whether it shares a welded position with another object."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    _, welded = weld_keeping(p, tri_v)
    nodes, node = np.unique(np.column_stack([np.repeat(tri_o, 3), welded.ravel()]), axis=0, return_inverse=True)
    node = node.reshape(-1, 3)
    graph = coo_matrix((np.ones(2 * len(node)), (np.r_[node[:, 0], node[:, 0]], np.r_[node[:, 1], node[:, 2]])),
                       shape=(len(nodes), len(nodes)))
    _, component = connected_components(graph, directed=False)
    raw = component[node[:, 0]]
    _, first = np.unique(raw, return_index=True)
    order = np.lexsort((first, tri_o[first]))
    rank = np.empty(len(order), dtype=np.int64)
    rank[order] = np.arange(len(order))
    labels = rank[np.unique(raw, return_inverse=True)[1]]
    owners = np.unique(nodes[:, 1], return_counts=True)
    shared_positions = owners[0][owners[1] > 1]
    shared = np.zeros(len(order), dtype=bool)
    shared[np.unique(labels[np.isin(welded, shared_positions).any(axis=1)])] = True
    return labels, shared


def grouped_indices(keys):
    """Indices for each integer key, preserving input order within each group."""
    keys = np.asarray(keys)
    order = np.argsort(keys, kind="stable")
    found, starts = np.unique(keys[order], return_index=True)
    return dict(zip(found.tolist(), np.split(order, starts[1:])))


def bounds_diagonal(positions):
    """Length of the axis-aligned bounds diagonal, including degenerate objects."""
    return float(np.linalg.norm(np.ptp(positions, axis=0)))


def triangle_areas(p, tris):
    return 0.5 * np.linalg.norm(np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]]), axis=1)


def hit_barycentrics(p, tri_v, hits, locations):
    """Barycentric weights of ray hits at `locations` on their triangles `hits`, from unsigned area ratios."""
    faces = tri_v[hits]
    a, b, c = p[faces[:, 0]], p[faces[:, 1]], p[faces[:, 2]]
    total = np.abs(np.cross(b - a, c - a)).sum(axis=1)
    wa = np.abs(np.cross(b - locations, c - locations)).sum(axis=1) / total
    wb = np.abs(np.cross(c - locations, a - locations)).sum(axis=1) / total
    return np.stack([wa, wb, 1.0 - wa - wb], axis=1)


def barycentric(corners, points):
    """Barycentric weights (N x 3) of `points` in the planes of the triangles `corners` (N x 3 x 3), negative past an edge."""
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    e1, e2, d = b - a, c - a, points - a
    d11, d12, d22 = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    d31, d32 = (d * e1).sum(1), (d * e2).sum(1)
    det = np.where(np.abs(d11 * d22 - d12 * d12) > 0, d11 * d22 - d12 * d12, 1.0)
    v, w = (d22 * d31 - d12 * d32) / det, (d11 * d32 - d12 * d31) / det
    return np.column_stack([1 - v - w, v, w])


def principal_frame(points, weights=None):
    """The optionally weighted centre and principal axes by rising extent, with points in those axes."""
    if weights is not None:
        weights = np.asarray(weights)
        if weights.size and weights[0] != 0 and np.all(weights == weights[0]):
            weights = None
    centre = points.mean(axis=0) if weights is None else np.average(points, weights=weights, axis=0)
    offset = points - centre
    weighted = offset if weights is None else offset * weights[:, None]
    _, axes = np.linalg.eigh(offset.T @ weighted)
    local = offset @ axes
    order = np.argsort(np.ptp(local, axis=0))
    return centre, axes[:, order], local[:, order]


def face_normals(p, tris):
    """Each triangle's unit normal and its area."""
    normal = np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]])
    length = np.linalg.norm(normal, axis=1)
    return normal / np.maximum(length, 1e-30)[:, None], 0.5 * length


def compact(p, tris):
    used, inverse = np.unique(tris, return_inverse=True)
    return p[used], inverse.reshape(-1, 3)


def distinct_corners(tris):
    """Which triangles retain three distinct vertex indices after welding."""
    return (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])


def weld(p, tris, tolerance=WELD_TOLERANCE):
    key = np.round(p / tolerance).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    tris = inverse.reshape(-1)[tris]
    good = distinct_corners(tris)
    return p[first], tris[good]


def weld_keeping(p, tris, tolerance=WELD_TOLERANCE):
    """Merges coincident vertices across materials; every triangle stays."""
    first, inverse = weld_map(p, tolerance)
    return p[first], inverse[tris]


def weld_map(p, tolerance=WELD_TOLERANCE):
    """(first, inverse): vertex representatives and welded indices, using exact rows when tolerance is None."""
    key = p if tolerance is None else np.round(p / tolerance).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return first, inverse.reshape(-1)


def object_groups(pos, tris, tri_o, *, welded=None):
    """Group input owners connected by welded vertices."""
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


def flap_groups(positions, triangles):
    """Welded face group of each lone back-to-back flap, or -1 for other faces."""
    # A flap hangs off the mesh by at least one free edge, and meshoptimizer folds it at any error.
    # An embedded double-sided triangle simplifies with its sheet. Double-sided patches simplify as two sheets.
    triangles = np.asarray(triangles).reshape(-1, 3)
    result = np.full(len(triangles), -1, dtype=np.intp)
    _, welded = weld_map(np.asarray(positions, dtype=np.float32), tolerance=None)
    corners = welded[triangles]
    distinct = distinct_corners(corners)
    corners = corners[distinct]
    a, b, c = corners.T
    reversed_winding = (a > b) ^ (a > c) ^ (b > c)
    keys = np.sort(corners, axis=1)
    order = np.lexsort(keys.T[::-1])
    keys = keys[order]
    same_face = (keys[1:] == keys[:-1]).all(axis=1)
    winding = reversed_winding[order]
    opposite = same_face & (winding[1:] != winding[:-1])
    if not opposite.any():
        return result
    first = np.r_[True, ~same_face]
    groups = first.cumsum() - 1
    faces = keys[first]
    paired = np.unique(groups[1:][opposite])
    _, slots, uses = edge_uses(faces[paired])
    shared = (uses[slots] > 1).reshape(faces.shape[1], -1).any(axis=0)
    lone = paired[~shared]
    if len(lone):
        _, slots, uses = edge_uses(faces)
        free = (uses[slots] == 1).reshape(faces.shape[1], -1).any(axis=0)
        keep = np.zeros(len(faces), dtype=bool)
        keep[lone] = free[lone]
        result[np.flatnonzero(distinct)[order]] = np.where(keep[groups], groups, -1)
    return result


def flap_vertices(positions, triangles, *, groups=None):
    """Mask the input corners of lone flaps, optionally using precomputed face groups."""
    triangles = np.asarray(triangles).reshape(-1, 3)
    groups = flap_groups(positions, triangles) if groups is None else groups
    mask = np.zeros(len(positions), dtype=bool)
    mask[triangles[groups >= 0]] = True
    return mask


def corner_edges(tris):
    """Each triangle's edges as directed pairs: every first edge, then every second, then every third."""
    return np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])


def edge_uses(tris):
    """(edges, slot, uses): the distinct undirected edges of `tris`, the slot among them of each of
    corner_edges(tris), and how many triangle edges lie on each."""
    edges = np.sort(corner_edges(tris), axis=1)
    low, high = edges.T
    corner_bits = np.iinfo(np.uint32).bits
    corner_max = np.iinfo(np.uint32).max
    assert low.min(initial=0) >= 0 and high.max(initial=0) <= corner_max
    keys = (low.astype(np.uint64) << corner_bits) | high.astype(np.uint64)
    keys, slot, uses = np.unique(keys, return_inverse=True, return_counts=True)
    edges = np.column_stack((keys >> corner_bits, keys & corner_max)).astype(edges.dtype)
    return edges, slot, uses


def open_edges(tris):
    """Directed nondegenerate edges used once, and their parent triangle rows."""
    edges, slots, uses = edge_uses(tris)
    opened = (uses[slots] == 1) & (edges[slots, 0] != edges[slots, 1])
    corners, rows = np.divmod(np.flatnonzero(opened), len(tris))
    return tris[rows[:, None], np.column_stack((corners, (corners + 1) % tris.shape[1]))], rows


def closed_shells(p, tris, tolerance=WELD_TOLERANCE):
    """Each triangle's closed shell, -1 for none: a piece, once positions within `tolerance` are welded and
    triangles joined across each edge exactly two of them use, each of whose edges two of its own triangles
    use. A closed shell shows only its outside, whatever materials make it up; an edge three or more use,
    where a shell touches another piece, joins nothing, and the shell stays closed."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    _first, welded = weld_map(p, tolerance)
    _edges, slot, uses = edge_uses(welded[tris])
    owner = np.tile(np.arange(len(tris)), 3)
    # A triangle joins the node of each edge it shares with one other; the pieces are the graph's components.
    shared = uses[slot] == 2
    graph = coo_matrix((np.ones(int(shared.sum())), (owner[shared], len(tris) + slot[shared])),
                       shape=(len(tris) + len(uses),) * 2)
    _count, piece = connected_components(graph, directed=False)
    piece = piece[:len(tris)]
    _, within, own_uses = np.unique(piece[owner] * len(uses) + slot, return_inverse=True, return_counts=True)
    open_pieces = piece[owner[own_uses[within.reshape(-1)] != 2]]
    return np.where(np.isin(piece, open_pieces), -1, piece)


def vertex_normals(p, tris, index=None, count=None):
    """Area-weighted unit normals of `tris` at each point of `p`, or at each of `count` vertices `index` (one per
    point) maps the points onto, as weld_map()'s inverse does."""
    index = np.arange(len(p)) if index is None else index
    cross = np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]])
    normals = np.zeros((len(p) if count is None else count, 3))
    for k in range(3):
        np.add.at(normals, index[tris[:, k]], cross)
    return normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-30)


def corner_normals(p, tris, crease_deg=40.0):
    """One normal per triangle corner, smoothed only across neighbours within
    the crease angle, so a column's edge stays sharp."""
    face_n = np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]])
    face_area = np.linalg.norm(face_n, axis=1, keepdims=True)
    face_unit = face_n / np.maximum(face_area, 1e-12)
    cos_crease = math.cos(math.radians(crease_deg))
    corner_face = np.repeat(np.arange(len(tris)), 3)
    corner_vertex = tris.reshape(-1)
    order = np.argsort(corner_vertex, kind="stable")
    bounds = np.searchsorted(corner_vertex[order], np.arange(len(p) + 1))
    normals = np.zeros((len(corner_vertex), 3))
    for v in range(len(p)):
        corners = order[bounds[v] : bounds[v + 1]]
        faces = corner_face[corners]
        units = face_unit[faces]
        weighted = face_n[faces]
        similar = units @ units.T >= cos_crease
        n = similar.astype(np.float64) @ weighted
        normals[corners] = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    return normals.reshape(-1, 3, 3)


def closest_point_on_triangles(q, a, b, c):
    """Ericson's closest-point test, vectorised; returns barycentrics."""
    ab, ac, ap = b - a, c - a, q - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = q - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = q - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    denom = np.where(np.abs(va + vb + vc) < 1e-30, 1e-30, va + vb + vc)
    v = vb / denom
    w = vc / denom
    bary = np.stack([1 - v - w, v, w], axis=1)

    def edge(t, i, j):
        t = np.clip(t, 0, 1)
        r = np.zeros((len(t), 3))
        r[:, i] = 1 - t
        r[:, j] = t
        return r

    with np.errstate(divide="ignore", invalid="ignore"):
        cases = [
            ((d1 <= 0) & (d2 <= 0), edge(np.zeros_like(d1), 0, 1)),
            ((d3 >= 0) & (d4 <= d3), edge(np.ones_like(d1), 0, 1)),
            ((d6 >= 0) & (d5 <= d6), edge(np.ones_like(d1), 0, 2)),
            ((vc <= 0) & (d1 >= 0) & (d3 <= 0), edge(d1 / (d1 - d3), 0, 1)),
            ((vb <= 0) & (d2 >= 0) & (d6 <= 0), edge(d2 / (d2 - d6), 0, 2)),
            ((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), edge((d4 - d3) / ((d4 - d3) + (d5 - d6)), 1, 2)),
        ]
    done = np.zeros(len(q), dtype=bool)
    for cond, value in cases:
        cond = cond & ~done
        bary[cond] = value[cond]
        done |= cond
    point = bary[:, 0:1] * a + bary[:, 1:2] * b + bary[:, 2:3] * c
    return bary, np.linalg.norm(point - q, axis=1)


# Centroids an upper bound is taken from; queries searched in one go, as every candidate pair is held at once.
SEEDS = 4
QUERY_CHUNK = 4096


@dataclass(frozen=True)
class TriangleSearch:
    """Triangles `corners` (n, 3, 3), their centroid tree, and groups of one size (so a huge triangle does not widen
    every ball) as (centroid tree, triangles, distance from each centroid to its farthest corner)."""
    corners: np.ndarray
    tree: cKDTree
    groups: tuple


def triangle_search(corners):
    """The nearest-triangle lookup for triangles `corners`."""
    corners = np.asarray(corners, dtype=np.float64)
    centre = corners.mean(axis=1)
    radius = np.linalg.norm(corners - centre[:, None], axis=2).max(axis=1)
    size = np.floor(np.log2(np.maximum(radius, 1e-30))).astype(int)
    groups = (np.flatnonzero(size == i) for i in np.unique(size))
    return TriangleSearch(corners, cKDTree(centre), tuple((cKDTree(centre[chosen]), chosen, radius[chosen])
                                                          for chosen in groups))


def triangles_within(search, point, reach):
    """Indices of the triangles of `search` with a point within `reach` of `point`, in ascending order (exact): a
    group's candidates are the centroids within its largest radius plus the reach, kept by their own radius."""
    found = [chosen[near[distance <= radius[near] + reach]]
             for tree, chosen, radius in search.groups
             for near in [np.asarray(tree.query_ball_point(point, radius.max() + reach), dtype=int)] if len(near)
             for distance in [np.linalg.norm(tree.data[near] - point, axis=1)]]
    candidates = np.sort(np.concatenate(found)) if found else np.zeros(0, dtype=int)
    if not len(candidates):
        return candidates
    tri = search.corners[candidates]
    _, distance = closest_point_on_triangles(np.broadcast_to(point, (len(tri), 3)), *tri.transpose(1, 0, 2))
    return candidates[distance <= reach]


def nearest_triangles(points, search):
    """For each point, the nearest triangle of `search` (exact), the barycentrics of the nearest point on it and the
    distance to it. A triangle within d has its centroid within d plus its radius: all the candidates once any gives d."""
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    parts = [nearest_chunk(points[i:i + QUERY_CHUNK], search) for i in range(0, max(len(points), 1), QUERY_CHUNK)]
    return tuple(np.concatenate(part) for part in zip(*parts))


def directed_distance(distances, percentile=None, *, groups=None):
    """Maximum or percentile of the distances, optionally per group of sample counts."""

    def summarize(values):
        if percentile is None or not len(values):
            return float(values.max(initial=0.0))
        return float(np.percentile(values, percentile))

    if groups is None:
        return summarize(distances)
    return [summarize(values) for values in np.split(distances, np.cumsum(groups)[:-1])]


def nearest_chunk(points, search):
    corners = search.corners
    tri, bary, best = np.zeros(len(points), dtype=int), np.zeros((len(points), 3)), np.full(len(points), np.inf)

    def consider(query, found):
        """Keep each query's nearer of its best triangle so far and the triangles `found` for it."""
        here, distance = closest_point_on_triangles(points[query], *(corners[found, k] for k in range(3)))
        first = np.lexsort((distance, query))
        first = first[np.r_[True, query[first[1:]] != query[first[:-1]]][:len(first)]]
        update = first[distance[first] < best[query[first]]]
        tri[query[update]], bary[query[update]], best[query[update]] = found[update], here[update], distance[update]

    k = min(SEEDS, len(corners))
    seeds = search.tree.query(points, k=k)[1].reshape(len(points), k)
    for column in seeds.T:
        consider(np.arange(len(points)), column)
    for tree, owner, radius in search.groups:
        balls = tree.query_ball_point(points, best + radius.max(), return_sorted=False)
        query = np.repeat(np.arange(len(points)), [len(ball) for ball in balls])
        found = np.concatenate([[], *balls]).astype(int)
        keep = np.linalg.norm(points[query] - tree.data[found], axis=1) - radius[found] <= best[query]
        consider(query[keep], owner[found[keep]])
    return tri, bary, best


def majority(parts, values, count):
    """Per part 0..count-1, the value most of its entries hold (0 for a part with none)."""
    pairs, hits = np.unique(np.column_stack([parts, values]), axis=0, return_counts=True)
    best = np.zeros(count, dtype=np.int64)
    most = np.zeros(count, dtype=np.int64)
    for (part, value), number in zip(pairs, hits):
        if number > most[part]:
            best[part], most[part] = value, number
    return best


def triangles_near(search, points, reach, pair_batch):
    """Yield batches of point and triangle indices covering the centroid balls of radius plus reach.
    Reach can be a scalar or a padding per triangle."""
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    reach = np.broadcast_to(reach, (len(search.corners),))
    for tree, rows, radii in search.groups:
        ball = np.nextafter((radii + reach[rows]).max(), np.inf)
        low = np.nextafter(tree.mins - ball, -np.inf)
        high = np.nextafter(tree.maxes + ball, np.inf)
        nearby = np.ones(len(points), dtype=bool)
        for axis, coords in enumerate(points.T):
            nearby &= (coords >= low[axis]) & (coords <= high[axis])
        owners = np.flatnonzero(nearby)
        step = max(1, pair_batch // len(rows))
        for begin in range(0, len(owners), step):
            batch = owners[begin:begin + step]
            balls = tree.query_ball_point(points[batch], ball, return_sorted=False)
            sizes = np.fromiter(map(len, balls), dtype=int, count=len(batch))
            if sizes.any():
                yield np.repeat(batch, sizes), rows[np.concatenate(balls).astype(int)]

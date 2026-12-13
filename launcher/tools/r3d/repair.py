"""Joins the pieces of a mesh that touch, before it is simplified.

A model built from many pieces that butt against each other reaches the
simplifier as separate open borders, and each border is approximated on its
own. Here a border vertex that lies within `tolerance` of another piece's
border vertex is welded to it, and a border vertex that lies on the inside of
another piece's border edge splits that edge, so the shared edge is one edge
with one set of vertices on both sides. Only positions change: vertices are
never merged, so a colour or normal seam stays a seam."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from .geometry import open_edges, weld_map
from .lit_mesh import POSITION_SCALE


POSITION_BINS_PER_TICK = 16

def seal_tolerance(position_scale=POSITION_SCALE):
    return 1.0 / position_scale


def weld_borders(points, triangles, pairs, held, *, collapse_edges=False):
    """Snap whole position components, keeping vertex attributes and locking rejected moves."""
    first, same = weld_map(points.astype(np.float32), tolerance=None)
    pairs = same[np.asarray(pairs, dtype=int).reshape(-1, 2)]
    apart = pairs[pairs[:, 0] != pairs[:, 1]]
    if not len(apart):
        return points, np.zeros_like(held), 0, 0
    nodes, local = np.unique(apart, return_inverse=True)
    a, b = local.reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(nodes),) * 2)
    count, groups = connected_components(graph, directed=False)
    held_positions = np.full(len(first), len(points), dtype=int)
    np.minimum.at(held_positions, same[held], np.flatnonzero(held))
    pinned = held_positions[nodes] < len(points)
    leaders = np.full(count, len(points), dtype=int)
    np.minimum.at(leaders, groups[pinned], held_positions[nodes[pinned]])
    free = leaders == len(points)
    np.minimum.at(leaders, groups[free[groups]], first[nodes[free[groups]]])
    stuck = np.bincount(groups[pinned], minlength=count) > 1
    position_groups = np.full(len(first), -1, dtype=int)
    position_groups[nodes] = groups
    vertex_groups = position_groups[same]
    incident = triangles[np.any(vertex_groups[triangles] >= 0, axis=1)]
    before = points[incident]
    normals = np.cross(before[:, 1] - before[:, 0], before[:, 2] - before[:, 0])
    valid = np.any(normals != 0, axis=1)
    snapped = points.copy()
    while True:
        moving = (vertex_groups >= 0) & ~stuck[vertex_groups]
        snapped[moving] = points[leaders[vertex_groups[moving]]]
        after = snapped[incident].astype(np.float32).astype(np.float64)
        new_normals = np.cross(after[:, 1] - after[:, 0], after[:, 2] - after[:, 0])
        folded = np.sum(normals * new_normals, axis=1) <= 0
        if collapse_edges:
            # Seam repair can merge the ends of a short edge before simplification.
            collapsed = np.any(np.all(after == np.roll(after, 1, axis=1), axis=2), axis=1)
            folded &= ~collapsed
        folded &= valid & moving[incident].any(axis=1)
        if not folded.any():
            break
        rejected = incident[folded]
        stuck[vertex_groups[rejected[moving[rejected]]]] = True
        snapped[:] = points
    locked = (vertex_groups >= 0) & stuck[vertex_groups]
    return snapped, locked, int(np.count_nonzero(~stuck[position_groups[apart[:, 0]]])), int(stuck.sum())


def _t_junctions(stand, edges, tolerance):
    """{(a, b): [(t, vertex), ...]} for each border edge (position ids, a < b)
    that has border vertices strictly inside it, t along it from a."""
    border = np.unique(edges)
    tree = cKDTree(stand[border])
    found = {}
    for a, b in edges:
        d = stand[b] - stand[a]
        length = float(np.linalg.norm(d))
        for k in tree.query_ball_point((stand[a] + stand[b]) / 2.0, length / 2.0 + tolerance):
            v = int(border[k])
            t = float((stand[v] - stand[a]) @ d) / (length * length)
            near = float(np.linalg.norm(stand[a] + t * d - stand[v]))
            if v not in (a, b) and near <= tolerance and tolerance < t * length < length - tolerance:
                found.setdefault((int(a), int(b)), []).append((t, v))
    return found


def _split(piece, k, chain, pid, rgb, new_rgb):
    """Fans a triangle from the corner opposite its edge k over the points on
    that edge (`chain`, ordered from the edge's first corner); each new
    vertex takes the colour the edge has at its position."""
    a, b, c = piece[k], piece[(k + 1) % 3], piece[(k + 2) % 3]

    def colour(i):
        return rgb[i] if i < len(rgb) else new_rgb[i - len(rgb)]

    pieces, previous = [], a
    for t, v in chain:
        index = len(pid)
        pid.append(v)
        new_rgb.append(colour(a) * (1.0 - t) + colour(b) * t)
        pieces.append((previous, index, c))
        previous = index
    pieces.append((previous, b, c))
    return pieces


def repair(pos, rgb, tris, labels, tolerance, *, held=None):
    """Returns pos, rgb, tris, labels with touching border vertices welded
    (within `tolerance`, a distance in the units of `pos`) and the border
    edges that carry another piece's vertex split there. A triangle split
    keeps its label."""
    pos = np.asarray(pos, dtype=np.float64)
    rgb = np.asarray(rgb, dtype=np.float64)
    tris = np.asarray(tris)
    # A grid finer than tolerance groups copies of a point before finding nearby open borders.
    grid = tolerance / POSITION_BINS_PER_TICK
    first, ids = weld_map(pos, tolerance=grid)
    border = np.unique(open_edges(ids[tris])[0])
    pairs = cKDTree(pos[first[border]]).query_pairs(tolerance, output_type="ndarray")
    representatives = first[ids]
    duplicates = np.flatnonzero(representatives != np.arange(len(pos)))
    copies = np.column_stack((duplicates, representatives[duplicates]))
    held = np.zeros(len(pos), dtype=bool) if held is None else held
    pos, _, _, _ = weld_borders(pos, tris, np.concatenate((first[border[pairs]], copies)), held,
                                collapse_edges=True)
    first, ids = weld_map(pos, tolerance=None)
    edges, _ = open_edges(ids[tris])
    stand = pos[first]
    junctions = _t_junctions(stand, np.sort(edges, axis=1), tolerance)
    if not junctions:
        return pos, rgb, tris, np.asarray(labels)

    pid, new_rgb = list(ids), []
    out_tris, out_labels = [], []
    for i, tri in enumerate(tris):
        pending = [tuple(tri)]
        while pending:
            piece = pending.pop()
            for k in range(3):
                a, b = pid[piece[k]], pid[piece[(k + 1) % 3]]
                chain = junctions.get((min(a, b), max(a, b)))
                if chain:
                    along = sorted(chain if a < b else [(1.0 - t, v) for t, v in chain])
                    pending.extend(_split(piece, k, along, pid, rgb, new_rgb))
                    break
            else:
                out_tris.append(piece)
                out_labels.append(labels[i])
    added = np.array(pid[len(ids):], dtype=np.int64)
    return (np.concatenate([pos, stand[added]]), np.concatenate([rgb, np.array(new_rgb).reshape(-1, rgb.shape[1])]),
            np.array(out_tris, dtype=tris.dtype), np.array(out_labels, dtype=np.asarray(labels).dtype))

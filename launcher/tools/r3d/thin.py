"""Thinning: keep a seeded share of a material's pieces and enlarge each kept piece so the kept ones cover what all
of them did (Cook et al. 2007)."""

import numpy as np
from scipy.spatial import cKDTree

from .geometry import triangle_areas, weld_keeping

# Separate pieces of one cut-out material an object must hold to be an aggregate (foliage) thinned automatically.
AGGREGATE_PIECES_MIN = 32


def pieces(p, tri_v, tri_m):
    """One id per triangle: its connected piece, triangles of one material joined through shared welded corners."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    _, welded = weld_keeping(p, tri_v)
    corner = np.column_stack([welded.ravel(), np.repeat(tri_m, 3)])
    _, node = np.unique(corner, axis=0, return_inverse=True)
    count = len(tri_v)
    rows = np.repeat(np.arange(count), 3)
    graph = coo_matrix((np.ones(len(rows)), (rows, count + node.ravel())), shape=(count + node.max() + 1,) * 2)
    return connected_components(graph, directed=False)[1][:count]


def _piece_centres(corners, area, local, count):
    weight = np.zeros(count)
    np.add.at(weight, local, area)
    centres = np.zeros((count, 3))
    np.add.at(centres, local, area[:, None] * corners.mean(axis=1))
    return centres / np.maximum(weight, 1e-30)[:, None]


def dense_aggregates(tri_m, tri_o, piece, cut, ratio, *, positions, triangles):
    """Mark triangles in cut-out object/material groups dense enough to thin at this ratio."""
    dense = np.zeros(len(tri_m), dtype=bool)
    assert ratio > 0, "thinning requires a positive budget ratio"
    if ratio < 1:
        growth = 1 / np.sqrt(ratio)
        for material in np.flatnonzero(cut):
            for obj in np.unique(tri_o[tri_m == material]):
                own = (tri_m == material) & (tri_o == obj)
                ids, local = np.unique(piece[own], return_inverse=True)
                if len(ids) < AGGREGATE_PIECES_MIN:
                    continue
                tris = triangles[own]
                corners = positions[tris]
                centres = _piece_centres(corners, triangle_areas(positions, tris), local, len(ids))
                radii = np.zeros(len(ids))
                np.maximum.at(radii, local, np.linalg.norm(corners - centres[local, None], axis=2).max(axis=1))
                nearby = cKDTree(centres).query_ball_point(centres, radii * growth, return_length=True)
                if np.median(nearby) * ratio >= 1:
                    dense[own] = True
    return dense


def thin_keep(tri_m, tri_o, piece, rule, cut, ratio, names, *, positions, triangles, skip=(), aggregates=None):
    """Per triangle, the share of its pieces thinning keeps (1 where nothing is thinned): `rule`'s material at its
    keep, and `ratio` for dense aggregates of a `cut` material."""
    dense = dense_aggregates(tri_m, tri_o, piece, cut, ratio, positions=positions, triangles=triangles)
    keep = np.where(dense, ratio, 1.)
    if rule is not None:
        keep[np.isin(tri_m, [i for i, name in enumerate(names) if name == rule.material])] = rule.keep
    keep[np.isin(tri_o, list(skip))] = 1
    if aggregates is not None:
        owned = dense & (keep < 1)
        aggregates.update(zip(tri_o[owned], tri_m[owned]))
    return keep


def thin(p, tri_v, piece, keep, rng):
    """(kept per triangle, positions, triangles): each piece with keep below 1 survives with that chance, and a
    survivor is scaled by the square root of 1 / keep about its area centre so its area grows by 1 / keep."""
    kept = np.ones(len(tri_v), dtype=bool)
    thinned = keep < 1
    ids, first = np.unique(piece[thinned], return_index=True)
    share = keep[thinned][first]
    survives = rng.random(len(ids)) < share
    kept[thinned] = survives[np.searchsorted(ids, piece[thinned])]
    grown = thinned & kept
    if not np.any(grown):
        return kept, p, tri_v
    rows = np.flatnonzero(grown)
    corners = p[tri_v[rows]]
    area = triangle_areas(p, tri_v[rows])
    local = np.searchsorted(ids, piece[rows])
    centre = _piece_centres(corners, area, local, len(ids))
    scale = 1 / np.sqrt(keep[rows])
    placed = centre[local][:, None] + (corners - centre[local][:, None]) * scale[:, None, None]
    out = tri_v.copy()
    out[rows] = len(p) + np.arange(3 * len(rows)).reshape(-1, 3)
    return kept, np.concatenate([p, placed.reshape(-1, 3)]), out

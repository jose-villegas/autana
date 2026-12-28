"""How far a fit may move the surface: by what is seen of it, so a triangle metres long is held as firmly as a small one.
The fit moves its points within `points`, and `check` measures the mesh it stores."""

import numpy as np
from scipy.spatial import cKDTree

from r3d.closest_point import ClosestPointQuery
from r3d.fit.seal import T_JUNCTION_DISTANCE
from r3d.geometry import closest_point_on_triangles

# How far the fitted surface may lie from the start's, in pixels of the frame the scene is drawn at (the size its fit
# is scored at, selection.drawn_focal), at the nearest any of the fit's views comes to it.
MOVE_PIXELS = 2.0
# Where `check` measures a triangle: its corners, the middles of its edges and its centre.
SAMPLES = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [.5, .5, 0], [0, .5, .5], [.5, 0, .5], [1 / 3, 1 / 3, 1 / 3]])


def points(positions, corners, eyes, focal):
    """How far each position may move: MOVE_PIXELS at the nearest an eye comes to any triangle it is a corner of. A
    point between corners moves no farther than they do, so the whole surface keeps the limit."""
    a, b, c = positions[corners].transpose(1, 0, 2)
    nearest = np.full(len(corners), np.inf)
    for eye in np.asarray(eyes, dtype=float):
        nearest = np.fmin(nearest, closest_point_on_triangles(np.broadcast_to(eye, a.shape), a, b, c)[1])
    reach = np.full(len(positions), np.inf)
    np.minimum.at(reach, corners.reshape(-1), np.repeat(MOVE_PIXELS * nearest / focal, 3))
    return reach


def with_seams(reach, positions, holds):
    """`reach`, with a held point's limit put on the corners it follows: they may move what its snap left of it."""
    reach = reach.copy()
    snapped = (positions[holds.corners] * holds.barycentric[..., None]).sum(axis=1)
    left = np.maximum(reach[holds.points] - np.linalg.norm(snapped - positions[holds.points], axis=1), 0)
    np.minimum.at(reach, holds.corners.reshape(-1), np.repeat(left, 3))
    return reach


def check(start, fitted, eyes, focal):
    """The log line of how far the stored `fitted` surface lies from `start`'s in drawn pixels; an error past
    MOVE_PIXELS. Rounding to the stored grid and a split T-junction's step come on top."""
    corners = fitted.points[fitted.vertex_point[fitted.tris]]
    samples = np.einsum("sk,tkx->tsx", SAMPLES, corners).reshape(-1, 3)
    query = ClosestPointQuery(start.points, start.vertex_point[start.tris])
    pixel = cKDTree(np.asarray(eyes, dtype=float)).query(samples)[0] / focal
    rounding = T_JUNCTION_DISTANCE + np.sqrt(3) / 2 / fitted.scale
    # The moved surface may be nearer to the eye than the start was, by the move itself.
    distance = np.maximum(query.distances(samples) - rounding, 0) / (1 + MOVE_PIXELS / focal)
    off = np.divide(distance, pixel, out=np.zeros_like(distance), where=distance > 0)
    worst = int(off.argmax())
    line = (f"fitted surface off the start's: 99% within {np.percentile(off, 99):.2f} px, "
            f"at most {off[worst]:.2f} px of {MOVE_PIXELS:g}")
    if off[worst] > MOVE_PIXELS:
        past = np.count_nonzero((off.reshape(-1, len(SAMPLES)) > MOVE_PIXELS).any(axis=1))
        raise ValueError(f"{line}: {past} triangles past it, the worst at {np.round(samples[worst], 1).tolist()}")
    return line

"""Inward ray test for enclosed wall openings."""

import numpy as np

from r3d.cards.openings.holes import DEPTH

# Required share of inward rays hitting within DEPTH.
CLOSED = 0.95
# Maximum inward rays per opening and seed for their locations.
RAYS = 400
SEED = 1
# Start inward rays this far in front of the wall, in metres.
START_OFFSET = 0.02


def closed_openings(holes, query):
    rng = np.random.default_rng(SEED)
    origins, directions, sizes = [], [], []
    for hole in holes:
        plane = hole.plane
        y, x = np.nonzero(hole.mask)
        pick = rng.choice(len(x), min(RAYS, len(x)), replace=False)
        u = hole.box[0] + (x[pick] + rng.random(len(pick))) * hole.res
        v = hole.box[1] + (y[pick] + rng.random(len(pick))) * hole.res
        start = plane.d0 + START_OFFSET * plane.unit
        points = u[:, None] * plane.u + v[:, None] * plane.v + start * plane.n
        origins.append(points)
        directions.append(np.broadcast_to(-plane.n, points.shape))
        sizes.append(len(points))
    if not origins:
        return []
    hit, distance, _ = query.first_hits(np.concatenate(origins), np.concatenate(directions))
    depths = np.split(np.where(hit, distance, np.inf), np.cumsum(sizes[:-1]))
    return [i for i, distance in enumerate(depths)
            if (distance < (DEPTH + START_OFFSET) * holes[i].plane.unit).mean() >= CLOSED]

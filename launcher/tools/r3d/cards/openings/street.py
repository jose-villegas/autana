"""Find outdoor camera-region probes for opening coverage and texel sizing."""

import numpy as np

from r3d.cards.openings.holes import DEPTH, Hole
from r3d.ray_query import RayQuery
from r3d.views import probes

# Independent probe jitters and spacing relative to the reference probe spacing.
PROBE_PASSES = 3
PROBE_SPACING_SHARE = 0.5
# Sky rays include straight up and these four tilted azimuths.
SKY_TILT = np.radians(30)
SKY_AZIMUTHS = np.radians([0, 90, 180, 270])


def street_eyes(query: RayQuery, normals: np.ndarray, holes: list[Hole], region, near_z, *, local_eyes=None) -> np.ndarray:
    """Jittered camera-region probes outside opening prisms that can see the sky."""
    lo, hi = region
    spacing = probes.spacing_for(lo, hi, None, near_z) * PROBE_SPACING_SHARE
    kept = []
    for seed in range(PROBE_PASSES):
        points, cell = probes.probe_points(lo, hi, spacing, seed)
        if local_eyes is not None:
            points = local_eyes(points)
        moved, state = probes.classify(query, normals, points, cell, near_z)
        kept.append(moved[state == 'kept'])
    eyes = np.concatenate(kept)
    for hole in holes:
        plane = hole.plane
        depth = plane.depth(eyes)
        within = np.flatnonzero((depth > 0) & (depth < DEPTH * plane.unit))
        points = eyes[within]
        outside = np.ones(len(eyes), dtype=bool)
        outside[within] = ~hole.contains(plane.uv(points))
        eyes = eyes[outside]
    up = np.column_stack([np.sin(SKY_TILT) * np.cos(SKY_AZIMUTHS),
                          np.full(len(SKY_AZIMUTHS), np.cos(SKY_TILT)),
                          np.sin(SKY_TILT) * np.sin(SKY_AZIMUTHS)])
    directions = np.vstack([[0., 1., 0.], up])
    blocked = query.blocked(np.repeat(eyes, len(directions), axis=0), np.tile(directions, (len(eyes), 1)))
    return eyes[~blocked.reshape(len(eyes), len(directions)).all(axis=1)]

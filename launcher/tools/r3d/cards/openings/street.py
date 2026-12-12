"""Find outdoor camera-region probes for opening coverage and texel sizing."""

import numpy as np

from r3d.cards.openings.holes import DEPTH, Hole
from r3d.ray_query import RayQuery, chunks
from r3d.views import probes

# Independent probe jitters and spacing relative to the reference probe spacing.
PROBE_PASSES = 3
PROBE_SPACING_SHARE = 0.5
# Sky rays include straight up and these four tilted azimuths.
SKY_TILT = np.radians(30)
SKY_AZIMUTHS = np.radians([0, 90, 180, 270])
# Avoid a hit on the glazing or rim at the opening end of the sightline.
RAY_INSET = 0.005
# Interior test points along each axis of the rim box.
SIGHT_GRID = 5
SIGHT_EYES_PER_BATCH = 128


def street_eyes(query: RayQuery, normals: np.ndarray, holes: list[Hole], camera, *, local_eyes=None) -> np.ndarray:
    """Jittered camera-region probes outside opening prisms that can see the sky."""
    lo, hi = camera.region
    spacing = probes.spacing_for(lo, hi, None, camera.near_z) * PROBE_SPACING_SHARE
    kept = []
    for seed in range(PROBE_PASSES):
        points, cell = probes.probe_points(lo, hi, spacing, seed)
        if local_eyes is not None:
            points = local_eyes(points)
        moved, state = probes.classify(query, normals, points, cell, camera.near_z)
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



def nearest_opening_eye(pocket, eyes, query):
    """The nearest eye in front of the wall with a clear ray into the rim."""
    from r3d.cards.openings.capture import rim_mask, texel_grid

    plane = pocket.hole.plane
    front = eyes[plane.depth(eyes) < 0]
    if not len(front):
        return None
    lo, hi = pocket.box.reshape(2, 2)
    uv = lo + texel_grid(SIGHT_GRID, SIGHT_GRID) * (hi - lo)
    targets = uv[rim_mask(pocket.rim.polygons, SIGHT_GRID, SIGHT_GRID).ravel()]
    if not len(targets):
        return None
    offset = (plane.d0 - pocket.card_depth) * plane.n
    targets = targets @ np.array([plane.u, plane.v]) + offset
    order = np.argsort(np.linalg.norm(front - pocket.centre, axis=1), kind="stable")
    for first, count in chunks(len(order), SIGHT_EYES_PER_BATCH):
        eyes = front[order[first:first + count]]
        directions = targets[None] - eyes[:, None]
        reach = np.linalg.norm(directions, axis=-1)
        directions /= reach[..., None]
        blocked = query.blocked(np.repeat(eyes, len(targets), axis=0), directions.reshape(-1, 3),
                                np.maximum(0, reach.ravel() - RAY_INSET * plane.unit))
        visible = np.flatnonzero(~blocked.reshape(reach.shape).all(axis=1))
        if len(visible):
            return eyes[visible[0]]
    return None

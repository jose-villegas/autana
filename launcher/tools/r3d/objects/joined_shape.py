"""One closed surface round pieces that touch: a lamp's base, shaft and head simplify as one outline, not one by one."""

import numpy as np

from ..geometry import surface_samples


def joined_surface(corners, cell, least):
    """(positions, triangles) of the outline round triangles `corners`, on a grid of `cell`. Gaps under two cells and
    hollows nothing reaches from outside close; a separate piece no longer than `least` stays out."""
    from scipy import ndimage
    from skimage.measure import marching_cubes

    samples = surface_samples(corners, cell / 2)
    margin = 3
    low = samples.min(axis=0) - margin * cell
    size = np.ceil((samples.max(axis=0) - low) / cell).astype(int) + margin + 1
    surface = np.zeros(size, dtype=bool)
    surface[tuple(np.rint((samples - low) / cell).astype(int).T)] = True
    regions, _ = ndimage.label(~ndimage.binary_dilation(surface, np.ones((3, 3, 3))))
    solid = ndimage.binary_erosion(regions != regions[0, 0, 0], np.ones((3, 3, 3)))
    pieces, _ = ndimage.label(solid, np.ones((3, 3, 3)))
    for piece, box in enumerate(ndimage.find_objects(pieces), 1):
        if max(side.stop - side.start - 1 for side in box) * cell <= least:
            solid[box] &= pieces[box] != piece
    if not solid.any():
        return np.empty((0, 3)), np.empty((0, 3), dtype=np.int64)
    points, tris, _, _ = marching_cubes(solid.astype(np.float32), 0.5)
    # marching_cubes winds towards the solid.
    return points * cell + low, tris[:, ::-1].astype(np.int64)

"""Re-measure a simplified prototype's surface error."""

import numpy as np

from r3d.geometry import bounds_diagonal, nearest_triangles, triangle_search
from r3d.meshopt import simplify_to_error

MAX_ERROR_SHRINK = 0.5


def level(positions, triangles, error):
    """The fewest triangles meshoptimizer keeps within a measured surface error."""
    def run(asked):
        kept = simplify_to_error(positions, triangles, asked)
        return positions, triangles if len(kept) == len(triangles) else kept, None

    return measured(positions, triangles, error, run, (positions, triangles, None))[0][1]


def measured(positions, triangles, error, run, whole):
    """Try a smaller meshoptimizer error until both surfaces fit, or keep the source whole.

    A candidate and the fallback each carry (positions, triangles, payload).
    """
    asked = error
    resolution = bounds_diagonal(positions[np.unique(triangles)]) * float(np.finfo(np.float32).eps)
    while True:
        candidate = run(asked)
        points, faces, _ = candidate
        if points is positions and faces is triangles:
            return candidate, 0.0
        moved = surface_error(positions, triangles, points, faces)
        if moved <= error:
            return candidate, moved
        if asked == 0.0:
            return whole, 0.0
        asked *= min(error / moved, MAX_ERROR_SHRINK)
        asked = asked if asked >= resolution else 0.0


def surface_error(source_positions, source_triangles, positions, triangles):
    """The largest distance from either surface's vertices to the other surface, in model units."""
    if not len(triangles):
        return bounds_diagonal(source_positions[np.unique(source_triangles)]) if len(source_triangles) else 0.0
    there = nearest_triangles(source_positions[np.unique(source_triangles)], triangle_search(positions[triangles]))[2]
    back = nearest_triangles(positions[np.unique(triangles)], triangle_search(source_positions[source_triangles]))[2]
    return float(max(there.max(initial=0.0), back.max(initial=0.0)))

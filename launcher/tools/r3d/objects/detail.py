"""Re-measure a simplified prototype's surface error."""

from functools import cached_property

import numpy as np

from r3d.geometry import bounds_diagonal
from r3d.meshopt import simplify_to_error, vertex_locks
from r3d.objects.surface_distance import SurfaceDistance

MAX_ERROR_SHRINK = 0.5


def level(positions, triangles, error, *, source=None):
    """The fewest triangles meshoptimizer keeps within a measured surface error."""
    source = SourceSurface(positions, triangles) if source is None else source
    locks = source.flap_locks

    def run(asked):
        kept = simplify_to_error(positions, triangles, asked, vertex_lock=locks)
        return positions, triangles if len(kept) == len(triangles) else kept, None

    return source.measured(error, run, (positions, triangles, None))[0][1]


def measured(positions, triangles, error, run, whole):
    """Try a smaller meshoptimizer error until both surfaces fit, or keep the source whole.

    A candidate and the fallback each carry (positions, triangles, payload).
    """
    return SourceSurface(positions, triangles).measured(error, run, whole)


def surface_error(source_positions, source_triangles, positions, triangles):
    """The largest distance from either surface's vertices to the other surface, in model units."""
    return SourceSurface(source_positions, source_triangles).error(positions, triangles)


class SourceSurface:
    """Source flap locks, samples and nearest-triangle search reusable across a piece's candidates."""

    def __init__(self, positions, triangles):
        self.positions = positions
        self.triangles = triangles

    @cached_property
    def flap_locks(self):
        return vertex_locks(self.positions, self.triangles)

    @cached_property
    def samples(self):
        return self.positions[np.unique(self.triangles)]

    @cached_property
    def diagonal(self):
        return bounds_diagonal(self.samples) if len(self.triangles) else 0.0

    @cached_property
    def corners(self):
        return self.positions[self.triangles]

    @cached_property
    def search(self):
        return SurfaceDistance(self.corners)

    def __getstate__(self):
        # Another process builds its own search.
        return {name: value for name, value in vars(self).items() if name != "search"}

    @cached_property
    def _whole_error(self):
        return self.search.farthest(self.samples)

    def error(self, positions, triangles):
        if not len(triangles):
            return self.diagonal
        corners = positions[triangles]
        if len(triangles) == len(self.triangles) and np.array_equal(corners, self.corners):
            return self._whole_error
        # Nothing is near an empty source.
        back = self.search.farthest(positions[np.unique(triangles)]) if len(self.triangles) else np.inf
        return max(SurfaceDistance(corners).farthest(self.samples), back)

    def measured(self, error, run, whole):
        asked = error
        resolution = self.diagonal * float(np.finfo(np.float32).eps)
        while True:
            candidate = run(asked)
            points, faces, _ = candidate
            if points is self.positions and faces is self.triangles:
                return candidate, 0.0
            moved = self.error(points, faces)
            if moved <= error:
                return candidate, moved
            if asked == 0.0:
                return whole, 0.0
            asked *= min(error / moved, MAX_ERROR_SHRINK)
            asked = asked if asked >= resolution else 0.0

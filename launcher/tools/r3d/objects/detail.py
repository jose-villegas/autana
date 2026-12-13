"""Re-measure a simplified prototype's surface error."""

from functools import cached_property

import numpy as np

from r3d.geometry import bounds_diagonal, nearest_triangles, triangle_search
from r3d.meshopt import merge_vertex_locks, simplify_to_error, vertex_locks

MAX_ERROR_SHRINK = 0.5


def level(positions, triangles, error, *, source=None, vertex_lock=None):
    """The fewest triangles meshoptimizer keeps within a measured surface error."""
    source = SourceSurface(positions, triangles) if source is None else source
    locks = merge_vertex_locks(positions, vertex_lock, source.flap_locks)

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
    return SourceSurface(source_positions, source_triangles).error(positions, triangles, reuse=False)


class SourceSurface:
    """Source flap locks, samples and nearest-triangle results reusable across a piece's candidates."""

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
    def search(self):
        return triangle_search(self.positions[self.triangles])

    @cached_property
    def _distances(self):
        # Keep the cache bounded by source vertices. Moved points may be unique to each candidate.
        keys = np.rec.fromarrays(np.asarray(self.samples, dtype=np.float64).T)
        keys.sort()
        return keys, np.full(len(keys), np.nan)

    def _back(self, samples):
        keys, distances = self._distances
        if not len(keys):
            return nearest_triangles(samples, self.search)[2]
        samples = np.asarray(samples, dtype=np.float64)
        points = np.rec.fromarrays(samples.T)
        index = np.minimum(np.searchsorted(keys, points), len(keys) - 1)
        retained = keys[index] == points
        back = np.where(retained, distances[index], np.nan)
        missing = np.isnan(back)
        if missing.any():
            back[missing] = nearest_triangles(samples[missing], self.search)[2]
            save = missing & retained
            distances[index[save]] = back[save]
        return back

    @cached_property
    def _whole_error(self):
        return float(self._back(self.samples).max(initial=0.0))

    def error(self, positions, triangles, *, reuse=True):
        if not len(triangles):
            return self.diagonal
        corners = positions[triangles]
        if reuse and len(triangles) == len(self.triangles) and np.array_equal(corners, self.search.corners):
            return self._whole_error
        there = nearest_triangles(self.samples, triangle_search(corners))[2]
        samples = positions[np.unique(triangles)]
        back = self._back(samples) if reuse else nearest_triangles(samples, self.search)[2]
        return float(max(there.max(initial=0.0), back.max(initial=0.0)))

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

"""Re-measure a simplified prototype's surface error."""

import ctypes
from functools import cache, cached_property
from pathlib import Path

import numpy as np

from native.shared_library import build_shared, find_compiler
from r3d.geometry import bounds_diagonal, nearest_triangles, triangle_search
from r3d.meshopt import CACHE, merge_vertex_locks, simplify_to_error, vertex_locks

MAX_ERROR_SHRINK = 0.5
SURFACE_LIMIT = Path(__file__).with_name("surface_limit.cpp")


@cache
def surface_limit():
    library = build_shared(SURFACE_LIMIT.stem, CACHE, [SURFACE_LIMIT],
                           find_compiler("CXX", ("c++", "g++", "clang++"), "C++"), flags=("-ffp-contract=off",))
    function = library.surface_limit
    function.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_double)
    function.restype = ctypes.c_double
    return function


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

    def __init__(self, positions, triangles, *, index_only=False):
        self.positions = positions
        self.triangles = triangles
        self.index_only = index_only
        self._last_error = None

    def index_limit(self, triangles, limit):
        """Only removed vertices can have nonzero distance in either direction."""
        if not len(triangles):
            return max(limit, self.diagonal)
        removed = np.zeros(len(self.positions), dtype=bool)
        removed[self.triangles] = True
        removed[triangles] = False
        points = np.ascontiguousarray(self.positions[removed], dtype=np.float64).reshape(-1, 3)
        if not len(points):
            return limit
        corners = np.ascontiguousarray(self.positions[triangles], dtype=np.float64).reshape(-1, 3, 3)
        return surface_limit()(points.ctypes.data, len(points), corners.ctypes.data, len(corners), limit)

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
        # Adjacent grid errors often collapse to exactly the same mesh.
        if reuse and self._last_error is not None:
            previous, faces, distance = self._last_error
            if np.array_equal(faces, triangles) and np.array_equal(previous, positions):
                return distance
        there = nearest_triangles(self.samples, triangle_search(corners))[2]
        samples = positions[np.unique(triangles)]
        back = self._back(samples) if reuse else nearest_triangles(samples, self.search)[2]
        distance = float(max(there.max(initial=0.0), back.max(initial=0.0)))
        if reuse:
            self._last_error = positions.copy(), triangles.copy(), distance
        return distance

    def measured(self, error, run, whole):
        asked = error
        resolution = self.diagonal * float(np.finfo(np.float32).eps)
        while True:
            candidate = run(asked)
            points, faces, _ = candidate
            if points is self.positions and faces is self.triangles:
                return candidate, 0.0
            moved = self.index_limit(faces, error) if self.index_only else self.error(points, faces)
            if moved <= error:
                return candidate, moved
            if asked == 0.0:
                return whole, 0.0
            asked *= min(error / moved, MAX_ERROR_SHRINK)
            asked = asked if asked >= resolution else 0.0

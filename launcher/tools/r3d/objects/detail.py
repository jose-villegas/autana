"""Re-measure a simplified prototype's surface error."""

import ctypes
from functools import cache, cached_property
from pathlib import Path
from weakref import finalize

import numpy as np

from native.shared_library import build_shared, find_compiler
from r3d.geometry import bounds_diagonal
from r3d.meshopt import CACHE, merge_vertex_locks, simplify_to_error, vertex_locks

MAX_ERROR_SHRINK = 0.5
SURFACE_LIMIT = Path(__file__).with_name("surface_limit.cpp")


@cache
def surface_limit():
    library = build_shared(SURFACE_LIMIT.stem, CACHE, [SURFACE_LIMIT],
                           find_compiler("CXX", ("c++", "g++", "clang++"), "C++"), flags=("-ffp-contract=off",))
    library.surface_build.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
    library.surface_build.restype = ctypes.c_void_p
    library.surface_free.argtypes = (ctypes.c_void_p,)
    library.surface_free.restype = None
    library.surface_limit.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_double)
    library.surface_limit.restype = ctypes.c_double
    return library


def triangle_search(corners):
    """The native tree borrows its corners for the lifetime of the handle."""
    if not len(corners):
        raise ValueError("distance needs a nonempty triangle surface")
    library = surface_limit()
    corners = np.ascontiguousarray(corners, dtype=np.float64)
    handle = ctypes.c_void_p(library.surface_build(corners.ctypes.data, len(corners)))
    handle.corners = corners
    finalize(handle, library.surface_free, handle.value)
    return handle


def _distance(points, search, limit=0.):
    points = np.ascontiguousarray(points, dtype=np.float64)
    return surface_limit().surface_limit(points.ctypes.data, len(points), search, limit)


def level(positions, triangles, error, *, source=None, vertex_lock=None, beat=None):
    """The fewest triangles meshoptimizer keeps within a measured surface error."""
    source = SourceSurface(positions, triangles) if source is None else source
    locks = merge_vertex_locks(positions, vertex_lock, source.flap_locks)

    def run(asked):
        kept = simplify_to_error(positions, triangles, asked, vertex_lock=locks)
        return positions, triangles if len(kept) == len(triangles) else kept, None

    return source.measured(error, run, (positions, triangles, None), beat=beat)[0][1]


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
        if not removed.any():
            return limit
        return _distance(self.positions[removed], triangle_search(self.positions[triangles]), limit)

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

    def __getstate__(self):
        # Workers build their own tree. A native pointer cannot cross a process boundary.
        return {key: value for key, value in vars(self).items() if key != "search"}

    def error(self, positions, triangles, *, reuse=True):
        if not len(triangles):
            return self.diagonal
        # Adjacent grid errors often collapse to exactly the same mesh.
        if reuse and self._last_error is not None:
            previous, faces, distance = self._last_error
            if np.array_equal(faces, triangles) and np.array_equal(previous, positions):
                return distance
        corners = positions[triangles]
        if np.array_equal(corners, self.search.corners):
            distance = _distance(self.samples, self.search)
        else:
            there = _distance(self.samples, triangle_search(corners))
            distance = _distance(positions[np.unique(triangles)], self.search, there)
        if reuse:
            self._last_error = positions.copy(), triangles.copy(), distance
        return distance

    def measured(self, error, run, whole, *, beat=None):
        asked = error
        resolution = self.diagonal * float(np.finfo(np.float32).eps)
        while True:
            candidate = run(asked)
            points, faces, _ = candidate
            if points is self.positions and faces is self.triangles:
                return candidate, 0.0
            # A smaller ask may restore objects or change pruning. Only at zero are the
            # candidate and whole fallback the last two possibilities for a price.
            if asked == 0 and beat is not None and min(len(faces), len(whole[1])) >= beat:
                return whole, 0.0
            moved = self.index_limit(faces, error) if self.index_only else self.error(points, faces)
            if moved <= error:
                return candidate, moved
            if asked == 0.0:
                return whole, 0.0
            asked *= min(error / moved, MAX_ERROR_SHRINK)
            asked = asked if asked >= resolution else 0.0

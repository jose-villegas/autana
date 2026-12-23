"""The largest distance from points to a triangle surface, searched by surface_distance.c."""

import ctypes
import functools
import pathlib

import numpy as np

from native.shared_library import build_shared, find_compiler
from r3d import log

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE / "surface_distance.c"
CACHE = HERE.parent / ".cache"


@functools.cache
def load_library():
    """Load the compiled search, building the shared cache if necessary."""
    lib = build_shared("surface_distance", CACHE, (SOURCE,), find_compiler("CC", ("cc", "gcc", "clang"), "C"),
                       flags=("-ffp-contract=off",), libraries=("-lm",), log=log)
    lib.surface_build.restype = ctypes.c_void_p
    lib.surface_build.argtypes = ctypes.c_void_p, ctypes.c_size_t
    lib.surface_farthest.restype = ctypes.c_double
    lib.surface_farthest.argtypes = ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t
    lib.surface_free.restype = None
    lib.surface_free.argtypes = (ctypes.c_void_p,)
    return lib


class SurfaceDistance:
    """A search over triangle `corners`, at least one. It holds native memory, so it cannot be pickled."""

    def __init__(self, corners):
        corners = np.ascontiguousarray(corners, dtype=np.float64)
        if corners.shape[1:] != (3, 3) or not len(corners):
            raise ValueError("corners must hold three 3D points for at least one triangle")
        self._lib = load_library()
        self._surface = self._lib.surface_build(corners.ctypes.data, len(corners))
        if not self._surface:
            raise MemoryError("no memory for the surface search")

    def __del__(self):
        if getattr(self, "_surface", None):
            self._lib.surface_free(self._surface)

    def __reduce__(self):
        raise TypeError("a surface search holds native memory")

    def farthest(self, points):
        """The largest distance from any of `points` to the surface, zero without points."""
        points = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 3)
        return self._lib.surface_farthest(self._surface, points.ctypes.data, len(points))
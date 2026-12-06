"""meshoptimizer's simplifier, called through ctypes. The library is the
pinned submodule third_party/upstream/meshoptimizer, compiled once into
.cache/ with the host C++ compiler (CXX, else c++ or g++)."""

import ctypes
import pathlib

import numpy as np

from native.shared_library import build_shared, find_compiler

from . import log
from .geometry import flap_vertices

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE.parents[2] / "third_party" / "upstream" / "meshoptimizer" / "src"
CACHE = HERE / ".cache"

UNLIMITED_ERROR = 1e9

# meshoptimizer.h's meshopt_SimplifyErrorAbsolute (the error is in model units)
# and meshopt_SimplifyPrune (a piece smaller than the error goes entirely).
ERROR_ABSOLUTE = 1 << 2
PRUNE = 1 << 3
REGULARIZE = 1 << 4
PERMISSIVE = 1 << 5
REGULARIZE_LIGHT = 1 << 6
# meshoptimizer.h's meshopt_SimplifyVertex_Lock.
SIMPLIFY_VERTEX_LOCK = 1

_lib = None


def load_library():
    """Load the pinned meshoptimizer library, building the shared cache if necessary."""
    global _lib
    if _lib is not None:
        return _lib
    if not (SOURCE / "meshoptimizer.h").exists():
        raise SystemExit(f"{SOURCE} is missing: run `git submodule update --init third_party/upstream/meshoptimizer`")
    _lib = build_shared("meshopt", CACHE, sorted(SOURCE.glob("*.cpp")),
                        find_compiler("CXX", ("c++", "g++", "clang++"), "C++"),
                        windows_flags=("-DMESHOPTIMIZER_API=__declspec(dllexport)",), log=log)
    return _lib


def vertex_locks(positions, triangles, vertex_lock=None):
    """Combine the caller's meshoptimizer flags with flap locks, and report whether there are flaps."""
    locks = None if vertex_lock is None else np.ascontiguousarray(vertex_lock, dtype=np.uint8)
    if locks is not None and locks.shape != (len(positions),):
        raise ValueError("vertex_lock must have one entry per vertex")
    # meshoptimizer folds back-to-back pairs at any error, so the measured fallback keeps the whole piece.
    flaps = flap_vertices(positions, triangles)
    has_flaps = bool(flaps.any())
    if has_flaps:
        flap_locks = flaps.astype(np.uint8) * SIMPLIFY_VERTEX_LOCK
        locks = flap_locks if locks is None else locks | flap_locks
    return locks, has_flaps


def simplify_with_update(pos, rgb, tris, target_triangles, colour_weight, options=REGULARIZE | PERMISSIVE, vertex_lock=None,
                         *, target_error=UNLIMITED_ERROR):
    """Simplifies to about target_triangles, keeping colour (0..255 per
    channel, any number of channels, `colour_weight` per level) as an attribute and moving the
    surviving vertices and colours to where they best preserve the appearance.
    Returns (pos, rgb, tris, kept): kept[i] is the input vertex output
    vertex i came from."""
    target_triangles = min(target_triangles, len(tris))
    lib = load_library()
    fn = lib.meshopt_simplifyWithUpdate
    fn.restype = ctypes.c_size_t
    p = np.ascontiguousarray(pos, dtype=np.float32).copy()
    a = np.ascontiguousarray(np.asarray(rgb, dtype=np.float64) / 255.0, dtype=np.float32).copy()
    i = np.ascontiguousarray(np.asarray(tris).reshape(-1), dtype=np.uint32).copy()
    channels = a.shape[1]
    w = np.full(channels, colour_weight * 255.0, dtype=np.float32)  # meshoptimizer sees colour as 0..1
    locks, has_flaps = vertex_locks(pos, np.asarray(tris).reshape(-1, 3), vertex_lock)
    # Component pruning can discard locked vertices.
    if has_flaps:
        options &= ~PRUNE
    c = ctypes.c_void_p
    n = fn(i.ctypes.data_as(c), ctypes.c_size_t(len(i)), p.ctypes.data_as(c), ctypes.c_size_t(len(p)),
           ctypes.c_size_t(12), a.ctypes.data_as(c), ctypes.c_size_t(4 * channels), w.ctypes.data_as(c),
           ctypes.c_size_t(channels),
           None if locks is None else locks.ctypes.data_as(c), ctypes.c_size_t(3 * target_triangles), ctypes.c_float(target_error), ctypes.c_uint(options), None)
    out = i[:n].reshape(-1, 3).astype(np.int64)
    kept, local = np.unique(out, return_inverse=True)
    return (p[kept].astype(np.float64), np.clip(a[kept] * 255.0, 0.0, 255.0), local.reshape(-1, 3), kept)


def simplify_to_error(positions, triangles, error, options=ERROR_ABSOLUTE, vertex_lock=None):
    """The triangles that remain once no vertex can go without moving the surface more than `error` model units:
    just enough triangles for that error, with no triangle target."""
    lib = load_library()
    p = np.ascontiguousarray(positions, dtype=np.float32)
    i = np.ascontiguousarray(np.asarray(triangles).reshape(-1), dtype=np.uint32)
    out = np.empty_like(i)
    c = ctypes.c_void_p
    locks, has_flaps = vertex_locks(positions, i.reshape(-1, 3), vertex_lock)
    if has_flaps:
        options &= ~PRUNE
    mesh = (out.ctypes.data_as(c), i.ctypes.data_as(c), ctypes.c_size_t(len(i)), p.ctypes.data_as(c),
            ctypes.c_size_t(len(p)), ctypes.c_size_t(12))
    target = (ctypes.c_size_t(0), ctypes.c_float(error), ctypes.c_uint(options), None)
    if locks is None:
        fn = lib.meshopt_simplify
        fn.restype = ctypes.c_size_t
        n = fn(*mesh, *target)
    else:
        fn = lib.meshopt_simplifyWithAttributes
        fn.restype = ctypes.c_size_t
        n = fn(*mesh, None, ctypes.c_size_t(0), None, ctypes.c_size_t(0), locks.ctypes.data_as(c), *target)
    return out[:n].reshape(-1, 3).astype(np.int64)


def prune_components(positions, triangles, error):
    """Mask faces of welded components that survive meshoptimizer's absolute pruning error."""
    scale = np.ptp(positions, axis=0).max(initial=0.0)
    if not scale:
        return np.ones(len(triangles), dtype=bool)
    fn = load_library().meshopt_simplifyPrune
    fn.restype = ctypes.c_size_t
    points = np.ascontiguousarray(positions - positions[0], dtype=np.float32)
    indices = np.ascontiguousarray(triangles, dtype=np.uint32)
    out = np.empty_like(indices)
    ptr = ctypes.c_void_p
    size = fn(ptr(out.ctypes.data), ptr(indices.ctypes.data), ctypes.c_size_t(indices.size),
              ptr(points.ctypes.data), ctypes.c_size_t(len(points)), ctypes.c_size_t(points.strides[0]),
              ctypes.c_float(error / scale))
    return np.isin(triangles[:, 0], out.reshape(-1)[:size]) | flap_vertices(positions, triangles)[triangles].all(axis=1)


def simplify_sloppy(positions, triangles, target_triangles):
    """Cluster vertices spatially to simplify unlocked geometry, returning source vertex indices."""
    if not len(triangles):
        return triangles[:0].astype(np.int64)
    locks, _ = vertex_locks(positions, triangles)
    if target_triangles <= 0 and locks is None:
        return triangles[:0].astype(np.int64)
    fn = load_library().meshopt_simplifySloppy
    fn.restype = ctypes.c_size_t
    p = np.ascontiguousarray(positions, dtype=np.float32)
    indices = np.ascontiguousarray(triangles, dtype=np.uint32)
    out = np.empty_like(indices)
    count = min(max(target_triangles, 0), len(triangles)) * indices.shape[1]
    c = ctypes.c_void_p
    n = fn(c(out.ctypes.data), c(indices.ctypes.data), ctypes.c_size_t(indices.size), c(p.ctypes.data),
           ctypes.c_size_t(len(p)), ctypes.c_size_t(p.strides[0]),
           None if locks is None else locks.ctypes.data_as(c), ctypes.c_size_t(count),
           ctypes.c_float(UNLIMITED_ERROR), None)
    return out.reshape(-1)[:n].reshape(-1, indices.shape[1]).astype(np.int64)


class _Meshlet(ctypes.Structure):
    _fields_ = [("vertex_offset", ctypes.c_uint), ("triangle_offset", ctypes.c_uint), ("vertex_count", ctypes.c_uint),
                ("triangle_count", ctypes.c_uint)]


def build_meshlets(pos, tris, max_triangles):
    """Cuts the triangles into compact meshlets of at most max_triangles
    triangles and as many vertices, none under a third of that but the last
    few, and orders each meshlet's triangles for locality. Returns a list
    with one (n, 3) array of indices into pos per meshlet."""
    lib = load_library()
    flex = lib.meshopt_buildMeshletsFlex
    flex.restype = ctypes.c_size_t
    bound = lib.meshopt_buildMeshletsBound
    bound.restype = ctypes.c_size_t
    p = np.ascontiguousarray(pos, dtype=np.float32).copy()
    i = np.ascontiguousarray(np.asarray(tris).reshape(-1), dtype=np.uint32).copy()
    min_triangles = max_triangles // 3
    meshlets = (_Meshlet * bound(ctypes.c_size_t(len(i)), ctypes.c_size_t(max_triangles),
                                 ctypes.c_size_t(min_triangles)))()
    vertices = np.zeros(len(i), dtype=np.uint32)
    triangles = np.zeros(len(i), dtype=np.uint8)
    c = ctypes.c_void_p
    n = flex(meshlets, vertices.ctypes.data_as(c), triangles.ctypes.data_as(c), i.ctypes.data_as(c),
             ctypes.c_size_t(len(i)), p.ctypes.data_as(c), ctypes.c_size_t(len(p)), ctypes.c_size_t(12),
             ctypes.c_size_t(max_triangles), ctypes.c_size_t(min_triangles), ctypes.c_size_t(max_triangles),
             ctypes.c_float(0.0), ctypes.c_float(2.0))
    optimize = lib.meshopt_optimizeMeshletLevel
    out = []
    for m in meshlets[:n]:
        v = vertices[m.vertex_offset :]
        t = triangles[m.triangle_offset :]
        optimize(v.ctypes.data_as(c), ctypes.c_size_t(m.vertex_count), t.ctypes.data_as(c),
                 ctypes.c_size_t(m.triangle_count), ctypes.c_int(1))
        out.append(v[t[: 3 * m.triangle_count]].reshape(-1, 3).astype(np.int64))
    return out

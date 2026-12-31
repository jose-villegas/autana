"""Which cut-out faces are drawn from both sides: an open sheet, such as a leaf, has no inside to hide.

Each object's faces of one cut-out material are judged together. They are two-sided when most of their area is in open
pieces: a closed piece shows only its outside, and a sheet modelled back to back closes on itself. A view that never
sees a leaf's back draws the same picture either way, so no camera is asked."""

import numpy as np

from r3d.geometry import closed_shells, triangle_areas
from r3d.obj import alpha_tested

# The name a material's two-sided part takes when its objects disagree.
SUFFIX = ".double"


def leaf_rows(src):
    """The mask of the cut-out triangles drawn from both sides."""
    double = np.zeros(len(src.tri_v), dtype=bool)
    # A triangle without a material is numbered -1, which reads the last entry.
    rows = np.flatnonzero(np.append(alpha_tested(src.textures), False)[src.tri_m])
    if not len(rows):
        return double
    group = np.unique(np.column_stack([src.tri_m[rows], src.tri_o[rows]]), axis=0, return_inverse=True)[1].reshape(-1)
    area = triangle_areas(src.p, src.tri_v[rows])
    closed = closed_shells(src.p, src.tri_v[rows]) >= 0
    double[rows] = (np.bincount(group, area * closed) < np.bincount(group, area) / 2)[group]
    return double


def with_leaf_sides(src, listed):
    """`src` with `double_sided`, the names of its materials drawn from both sides: those of leaf_rows() and the
    import's `listed`. A material whose objects disagree splits in two. `two_sided` says whether there is any, so that
    colours hold a back beside the front (lit_mesh.both_sides())."""
    double = leaf_rows(src)
    names, textures, materials, tri_m = list(src.names), list(src.textures), dict(src.materials), src.tri_m.copy()
    doubled = set(listed) & set(names)
    for material, name in enumerate(src.names):
        rows = src.tri_m == material
        if name in doubled or not double[rows].any():
            continue
        if not double[rows].all():
            tri_m[rows & double] = len(names)
            name += SUFFIX
            names.append(name)
            textures.append(textures[material])
            materials[name] = materials.get(src.names[material], {})
        doubled.add(name)
    src.names, src.textures, src.materials, src.tri_m = names, textures, materials, tri_m
    src.double_sided, src.two_sided = frozenset(doubled), bool(doubled)
    return src
"""Count the stored prototypes in geometry and mesh bundles."""

import numpy as np

from r3d import mesh_asset, mesh_bundle
from r3d.lit_mesh import finest_count, read_bundle_mesh


def start_budget(variant):
    """The simplify budget after setting aside triangles for splits during the fit."""
    return variant.triangles - getattr(variant, "split_reserve", 0)


def start_ceiling(renderer):
    """The stored ceiling a start simplifies to: a fitted start holds back the split reserve from it as well."""
    variant = renderer.variant
    ceiling = getattr(variant, "ceiling", None)
    if ceiling is not None and getattr(renderer, "fit", None) is not None:
        ceiling -= getattr(variant, "split_reserve", 0)
    return ceiling


def prototype_groups(shape, double_sided):
    """Copies sharing one stored prototype, by handedness and per-face sidedness."""
    groups = {}
    for instance, lit in shape['copies']:
        key = instance.mirrored, np.isin(lit[3], double_sided).tobytes()
        groups.setdefault(key, []).append((instance, lit))
    return groups


def stored_count(groups):
    """Triangles emitted by a carved shape's stored prototype groups."""
    return sum(len(copies[0][1][2]) for copies in groups.values())


def bundle_count(entries, names):
    """Finest triangles of each named stored mesh and its parts, once per mesh."""
    meshes = {key for key, kind, _ in entries if kind == mesh_asset.TYPE}
    included = {part for name in names for part in mesh_bundle.part_names(name, meshes)}
    return sum(finest_count(read_bundle_mesh(entries, name)) for name in sorted(included))

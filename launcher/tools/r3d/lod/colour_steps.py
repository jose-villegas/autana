"""The weld step (bake.py's "weld" stage): small colour steps of a fitted rest drawn as one colour before its levels.

A fit moves the colours on both sides of a seam apart. Each colour at a point is a corner of its own, and a cluster
holds a fixed number of corners, so many small steps make many small clusters."""
import numpy as np

from r3d import mesh_bundle
from r3d.import_settings import SettingsError
from r3d.lit_mesh import both_sides, finest_triangles, join_rest_meshes, mesh_blob, read_bundle_mesh, split_back

# The widest step drawn as one colour, of 0..255 in every channel. The colour between the two is at most 8 from
# either, which is one step of the panel's five bits of red and blue.
COLOUR_STEP = 16


def welded(points, rgb, tris, textured, step=COLOUR_STEP):
    """`rgb` (a row per corner of `points`, front channels and maybe back ones) with the colours that meet at one point
    drawn as one where every channel spans at most `step`. A corner of a triangle in the mask `textured` keeps its own.

    Colours join by the span of the whole group, never step by step, and take its middle: no channel moves by more than
    half of `step`, rounded up."""
    plain = np.ones(len(rgb), dtype=bool)
    plain[np.asarray(tris)[textured]] = False
    rows = np.flatnonzero(plain)
    result = np.array(rgb)
    if not len(rows):
        return result

    _, at = np.unique(np.asarray(points)[rows], axis=0, return_inverse=True)
    at = at.ravel()
    order = np.lexsort((*np.asarray(rgb)[rows].T[::-1], at))
    for own in np.split(rows[order], np.flatnonzero(np.diff(at[order])) + 1):
        for group in _groups(result[own], step) if len(own) > 1 else ():
            joined = own[group]
            result[joined] = (result[joined].min(axis=0) + result[joined].max(axis=0)) // 2
    return result


def _groups(colours, step):
    """The rows of `colours` in groups that span at most `step`, the two whose union spans least joined first."""
    groups = [[row] for row in range(len(colours))]
    while len(groups) > 1:
        spans = [np.ptp(colours[a + b], axis=0).max() if j > i else np.inf
                 for i, a in enumerate(groups) for j, b in enumerate(groups)]
        least = int(np.argmin(spans))
        if spans[least] > step:
            break
        i, j = divmod(least, len(groups))
        groups[i] += groups.pop(j)
    return groups


def welded_fit(data, textures, settings):
    """The fit bundle `data` with its rest's colours welded(); every other entry keeps its bytes. Triangles that draw
    one of `textures`' materials (texture_settings) over the source `settings` import keep their light."""
    entries, copies = mesh_bundle.decode(data)
    parts = {name: read_bundle_mesh(entries, name) for name in mesh_bundle.rest_parts(entries, copies)}
    if any(mesh.rgb is None for mesh in parts.values()):
        raise SettingsError("a weld (<scene>.weld.toml) needs a colour per vertex, and this fit is flat")
    whole = join_rest_meshes(list(parts.values()))
    points, rgb, tris, *_ = finest_triangles(whole)
    drawn = welded(points, rgb, tris, _textured(points / whole.position_scale, tris, textures, settings))

    rows = {tuple(key): colour for key, colour in zip(np.concatenate([points, rgb], axis=1).tolist(), drawn)}
    replaced = {}
    for name, mesh in parts.items():
        has_back = mesh.back_rgb is not None
        mesh.rgb = both_sides(mesh.rgb, mesh.back_rgb)
        keys = np.concatenate([mesh.pos, mesh.rgb], axis=1).tolist()
        # A corner no drawn triangle uses keeps its colour.
        mesh.rgb = np.array([rows.get(tuple(key), own) for key, own in zip(keys, mesh.rgb)])
        replaced[name] = mesh_blob(split_back(mesh, has_back))
    return mesh_bundle.encode([(name, kind, replaced.get(name, blob)) for name, kind, blob in entries], copies)


def _textured(points, tris, textures, settings):
    """The mask of the triangles of `tris` that draw a texture."""
    from r3d.mesh_source import load_source
    from r3d.texture.source_charts import corner_uvs, source_layout, textured_materials

    if not getattr(textures, "materials", None):
        return np.zeros(len(tris), dtype=bool)
    source = load_source(settings, np.float32)
    material = corner_uvs(points, tris, source_layout(source, textures.size), textures.fill).material
    return np.isin(material, textured_materials(source, textures.materials))
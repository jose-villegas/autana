"""The colour rows a mesh bundle stores, as one array of unknowns a solve can read and write back.

A row is a smooth mesh's vertex or a flat one's triangle, on its front or its back. The rest's rows are in its LMSH;
a copied shape's are in its LCOL, once per colour set, shared by every copy that draws the set."""
from functools import reduce
from typing import NamedTuple

import numpy as np

from r3d import lcol_asset, mesh_bundle
from r3d.curves.curve_asset import read_curves
from r3d.curves.curve_format import NAME_SUFFIX, TYPE as CURVE_TYPE
from r3d.fit.copies import drawn_copies, joined, placed_curves
from r3d.lit_mesh import RGB_CHANNELS, back_rows, filled_back, mesh_blob, read_bundle_mesh
from r3d.mesh_asset import LOD_NONE, back_runs


class Shape(NamedTuple):
    """One stored mesh: each triangle's three colour rows seen from the front and from behind, counted in one set."""
    name: str
    mesh: object
    front: np.ndarray
    back: np.ndarray
    double: np.ndarray
    cluster: np.ndarray    # each triangle's
    cuts: tuple            # covering_cuts()
    encoding: int | None   # the LCOL's, None for the rest


class Placement(NamedTuple):
    """One drawing of a shape: its transform (None for the rest) and its set's first row."""
    shape: int
    matrix: np.ndarray | None
    position: np.ndarray | None
    first_row: int


class StoredColours(NamedTuple):
    entries: list
    copies: list
    shapes: list
    placements: list
    sets: dict             # {(shape, colour set): slice of `rgb`}
    rgb: np.ndarray        # (rows, 3) display values, 0..255
    curves: object         # the bundle's curves as one mesh of tubes, None without any: drawn, not solved


def covering_cuts(mesh):
    """((drawn, first) cluster masks): cut k draws the whole surface from the clusters made by k rounds of coarsening,
    or by fewer where they went no further, so there is one cut per level. `first` marks those no earlier cut draws."""
    if mesh.lod is None:
        every = np.ones(len(mesh.clusters), dtype=bool)
        return ((every, every),)
    own, parent = (np.where(ids == LOD_NONE, -1, ids) for ids in np.asarray(mesh.lod, dtype=np.int64).T)
    children = [own[(parent == group) & (own >= 0)] for group in range(len(mesh.groups))]
    # The last entry, which -1 reads, is the finest clusters' round.
    made_by = np.zeros(len(mesh.groups) + 1, dtype=np.int64)
    # LLOD enclosure guarantees that every parent has a strictly larger radius than its children.
    for group in np.argsort(np.asarray(mesh.groups)[:, 3], kind="stable"):
        made_by[group] = 1 + made_by[children[group]].max(initial=0)
    made = made_by[own]
    gone = np.where(parent < 0, made_by.max() + 1, made_by[parent])
    return tuple(((made <= cut) & (cut < gone), made == cut) for cut in range(made.max() + 1))


def stored_colours(bundle):
    """The StoredColours of a bundle's bytes. Masked copies (cards) keep theirs: the references leave out the source
    triangles they replace, so nothing shows what their colours should be."""
    entries, copies = mesh_bundle.decode(bundle)
    data = {name: blob for name, _kind, blob in entries}
    shapes, placements, sets, rgb = [], [], {}, []
    rows = 0

    def keep(key, colours):
        nonlocal rows
        if key not in sets:
            sets[key] = slice(rows, rows + len(colours))
            rgb.append(np.asarray(colours, dtype=np.float64))
            rows += len(colours)
        return sets[key].start

    for name in mesh_bundle.rest_parts(entries, copies):
        mesh = read_bundle_mesh(entries, name)
        flat = mesh.rgb is None
        front, back = (mesh.face_colors, mesh.back_face_colors) if flat else (mesh.rgb, mesh.back_rgb)
        shapes.append(_shape(name, mesh, flat, back is not None, None))
        colours = front if back is None else np.concatenate([front, back_rows(mesh.clusters, back, not flat)])
        placements.append(Placement(len(shapes) - 1, None, None, keep((len(shapes) - 1, 0), colours)))
    index = {}
    for row in drawn_copies(entries, copies):
        name = row["mesh"]
        encoding, _count, back_count, stored = lcol_asset.decode(data[lcol_asset.name_for_mesh(name)])
        if name not in index:
            index[name] = len(shapes)
            shapes.append(_shape(name, read_bundle_mesh(entries, name), encoding == lcol_asset.RGB565, back_count > 0,
                                 encoding))
        first = keep((index[name], row["colour_set"]), lcol_asset.unpack_rows(encoding, stored[row["colour_set"]]))
        placements.append(Placement(index[name], np.asarray(row["matrix"], dtype=np.float64),
                                    np.asarray(row["position"], dtype=np.float64), first))
    tubes = [placed_curves(read_curves(blob, read_bundle_mesh(entries, name.removesuffix(NAME_SUFFIX)).position_scale), False)
             for name, kind, blob in entries if kind == CURVE_TYPE]
    return StoredColours(entries, copies, shapes, placements, sets, np.concatenate(rgb),
                         reduce(joined, tubes) if tubes else None)


def _shape(name, mesh, flat, has_back, encoding):
    """`mesh`'s rows; a double-sided triangle without back colours shows its front ones from behind."""
    tris = np.asarray(mesh.tris)
    front = np.repeat(np.arange(len(tris))[:, None], 3, axis=1) if flat else tris.copy()
    back = front.copy()
    double, cluster = np.zeros(len(tris), dtype=bool), np.zeros(len(tris), dtype=np.int64)
    count = len(tris) if flat else len(mesh.pos)
    for number, ((vbase, _, tbase, tcount, *_, is_double), (first, _, back_first)) in enumerate(
            zip(mesh.clusters, back_runs(mesh.clusters, not flat))):
        own = slice(tbase, tbase + tcount)
        double[own], cluster[own] = is_double, number
        if is_double and has_back:
            back[own] += count + back_first - first
    return Shape(name, mesh, front, back, double, cluster, covering_cuts(mesh), encoding)


def with_colours(stored, rgb):
    """The bundle's bytes with `rgb` in place of stored.rgb; every other entry keeps its bytes."""
    rgb = np.clip(np.rint(rgb), 0, lcol_asset.STORED_CHANNEL_MAX).astype(np.int64)
    replaced = {}
    for index, shape in enumerate(stored.shapes):
        if shape.encoding is None:
            replaced[shape.name] = mesh_blob(_recoloured(shape.mesh, rgb[stored.sets[index, 0]]))
            continue
        key = lcol_asset.name_for_mesh(shape.name)
        entry = next(blob for name, _kind, blob in stored.entries if name == key)
        encoding, count, back_count, sets = lcol_asset.decode(entry)
        for (owner, colour_set), rows in stored.sets.items():
            if owner == index:
                sets[colour_set] = lcol_asset.pack_rows(encoding, rgb[rows])
        replaced[key] = lcol_asset.encode(encoding, count, back_count, sets)
    return mesh_bundle.encode([(name, kind, replaced.get(name, blob)) for name, kind, blob in stored.entries],
                              stored.copies)


def _recoloured(mesh, rows):
    flat = mesh.rgb is None
    count = len(mesh.tris) if flat else len(mesh.pos)
    front, rest = rows[:count], rows[count:].reshape(-1, RGB_CHANNELS)
    back = filled_back(mesh.clusters, front, rest, not flat) if len(rest) else None
    if flat:
        mesh.face_colors, mesh.back_face_colors = front, back
    else:
        mesh.rgb, mesh.back_rgb = front, back
    return mesh

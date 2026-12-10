"""Recolour placed copies and draw frozen curves beside the fitted rest.

Unmasked copies keep their geometry and transforms. Placements of the same mesh and LCOL set share colours.
"""

import pathlib
from typing import NamedTuple, TYPE_CHECKING

import numpy as np

from r3d import lcol_asset, mesh_bundle, mesh_asset
from r3d.cards import CARD_MATCH_OBJECTS
from r3d.lcol_asset import STORED_CHANNEL_MAX
from r3d.texture import texture_asset, uv_transfer
from r3d.fit.gbuffer import IN_FRONT, distance, reference_buffers
from r3d.lit_mesh import RGB_CHANNELS, back_rows, both_sides, filled_back, finest, object_cuts, read_bundle_mesh

if TYPE_CHECKING:
    from r3d.appearance_simplify import FitMesh

NO_BACK_ROW = -1

# The coverage gate compares rest and copy depths in held-out poses. Training copy colours leaves copy geometry fixed.
HIDDEN_MEAN_GROWTH = 0.0007
HIDDEN_WORST_GROWTH = 0.010


def drawn_copies(entries, rows):
    """The copy rows the fit draws. A masked shape (cards) is left out: the fit's references hide the source triangles it
    replaces (reference_render.lit_source), so the fit sees the surfaces it is later drawn over."""
    masked = masked_copies(entries, rows)
    return [row for row in rows if row not in masked]


def masked_copies(entries, rows):
    """Copy rows whose shape draws cut pages."""
    data = {name: (kind, blob) for name, kind, blob in entries}

    def masked(mesh):
        row = data.get(uv_transfer.name_for_mesh(mesh))
        if row is None or row[0] != uv_transfer.TYPE:
            return False
        luvs = uv_transfer.decode(row[1])
        return any(texture_asset.decode(data[uv_transfer.texture_name(mesh, int(page))][1]).format
                   in (texture_asset.MASK1, texture_asset.INDEX4_CUT) for page in range(luvs.material_count))
    return [row for row in rows if masked(row["mesh"])]


def hidden_cards(entries, rows):
    """The bundle's card matches excluded from camera references. A copy drawn only as its impostor hides its own source
    object, as its shape's match names no card material."""
    cards, impostors = [], []
    for row in masked_copies(entries, rows):
        levels = row.get("fars", ())
        if levels and levels[0]["error"] == 0 and levels[0]["mesh"] == row["mesh"]:
            impostors.append(row["source"])
        elif row["match"] is not None:
            cards.append(row["match"])
    if impostors:
        cards.append({CARD_MATCH_OBJECTS: impostors})
    return tuple(cards)


class CopyColourSource(NamedTuple):
    """Stored sets and their row maps into this prototype's finest colours."""
    name: str
    encoding: int
    sets: list[bytes]
    spans: dict[int, slice]
    front: np.ndarray
    backs: np.ndarray
    back: np.ndarray


class CopyCut(NamedTuple):
    """One draw of the copies and curves, with parameter rows for the copies."""
    mesh: "FitMesh"
    front: np.ndarray | None = None
    back: np.ndarray | None = None


class PlacedCopies(NamedTuple):
    """Finest draw, training cuts and the shared copy colour parameters."""
    fine: CopyCut | None
    cuts: tuple[CopyCut, ...]
    rgb: np.ndarray | None = None
    has_back: np.ndarray | None = None
    sources: tuple[CopyColourSource, ...] = ()


def placed_copies(bundle, flat):
    """The finest clusters of every drawn copy under its transform with the curves, or None."""
    fine = placed_copy_cuts(bundle, flat).fine
    return None if fine is None else fine.mesh


def placed_copy_cuts(bundle, flat):
    """Prepare fixed geometry and trainable copy colours from a bundle."""
    entries, rows = mesh_bundle.decode(pathlib.Path(bundle).read_bytes())
    from r3d.curves import curve_asset, curve_format

    curves = None
    for name, kind, blob in entries:
        if kind == curve_asset.TYPE:
            mesh_blob = next(data for mesh_name, mesh_kind, data in entries
                             if mesh_name == name.removesuffix(curve_format.NAME_SUFFIX))
            scale = mesh_asset.BLOB_HEADER.unpack_from(mesh_blob)[mesh_asset.POSITION_SCALE_INDEX]
            tube = placed_curves(curve_asset.read_curves(blob, scale), flat)
            curves = tube if curves is None else joined(curves, tube)
    rows = drawn_copies(entries, rows)
    if not rows:
        fine = None if curves is None else CopyCut(curves)
        return PlacedCopies(fine, () if fine is None else (fine,))
    data = {name: blob for name, _kind, blob in entries}
    shapes, rgb, has_back, sources = [], [], [], []
    colour_count = 0
    for name in dict.fromkeys(row["mesh"] for row in rows):
        mesh = read_bundle_mesh(entries, name)
        encoding, count, back_count, sets = lcol_asset.decode(data[lcol_asset.name_for_mesh(name)])
        if (encoding == lcol_asset.RGB565) != flat:
            raise ValueError(f"copy mesh {name} is {'flat' if encoding == lcol_asset.RGB565 else 'smooth'} "
                             f"and its rest is not")
        placements = [row for row in rows if row["mesh"] == name]
        fine_rows, front_source, back_indices, back_source = _colour_sources(mesh, flat, count, back_count)
        back_map = np.full(count, NO_BACK_ROW, dtype=np.int64)
        back_map[back_indices] = back_source
        colours_by_set, spans = {}, {}
        for index in dict.fromkeys(row["colour_set"] for row in placements):
            stored = lcol_asset.unpack_rows(encoding, sets[index])
            front = stored[:count]
            colours = front if not back_count else both_sides(
                front, filled_back(mesh.clusters, front, stored[count:], not flat))
            colours_by_set[index] = colours / STORED_CHANNEL_MAX
            spans[index] = slice(colour_count, colour_count + len(fine_rows))
            colour_count += len(fine_rows)
            rgb.append(colours_by_set[index][fine_rows])
            has_back.append(back_map[fine_rows] != NO_BACK_ROW)
        shapes.append((mesh, placements, colours_by_set, spans, front_source, back_map))
        sources.append(CopyColourSource(name, encoding, sets, spans, front_source, back_indices, back_source))
    finest_masks = [finest(mesh) for mesh, *_ in shapes]
    fine = _place_clusters(shapes, finest_masks, flat, curves)
    cuts = [object_cuts(mesh) for mesh, *_ in shapes]
    placed = []
    for index in range(max(map(len, cuts))):
        masks = [levels[index % len(levels)] for levels in cuts]
        if all(np.array_equal(a, b) for a, b in zip(masks, finest_masks)):
            placed.append(fine)
        else:
            placed.append(_place_clusters(shapes, masks, flat, curves))
    tied = np.concatenate(same_sides(*rgb))
    return PlacedCopies(fine, tuple(placed), tied, np.concatenate(has_back), tuple(sources))


def _cluster_rows(mesh, mask):
    """Stored vertex and face rows in a cluster cut, with sidedness per face."""
    shown = [c for c, keep in zip(mesh.clusters, mask) if keep]
    vertices = np.concatenate([np.arange(vbase, vbase + vcount) for vbase, vcount, *_ in shown])
    faces = np.concatenate([np.arange(tbase, tbase + tcount) for _, _, tbase, tcount, *_ in shown])
    sided = np.concatenate([np.full(tcount, int(is_double), dtype=np.int64)
                            for _, _, _, tcount, _, _, is_double in shown])
    return vertices, faces, sided


def _place_clusters(shapes, masks, flat, curves):
    """Place one cut in rest units and index its colour rows into the shared parameters."""
    from r3d.appearance_simplify import FitMesh

    points, rgb, tris, double, vertex_point = [], [], [], [], []
    front_ids, back_ids = [], []
    point_count = vertex_count = 0
    for (mesh, rows, colours, spans, front_map, back_map), mask in zip(shapes, masks):
        vertices, faces, sided = _cluster_rows(mesh, mask)
        stored = faces if flat else vertices
        renumber = np.full(len(mesh.pos), -1, dtype=np.int64)
        renumber[vertices] = np.arange(len(vertices))
        local, welded = np.unique(mesh.pos[vertices], axis=0, return_inverse=True)
        local, welded = local / float(mesh.position_scale), welded.reshape(-1)
        for row in rows:
            index = row["colour_set"]
            offset = spans[index].start
            back = back_map[stored]
            front_ids.append(front_map[stored] + offset)
            back_ids.append(np.where(back == NO_BACK_ROW, NO_BACK_ROW, back + offset))
            points.append(local @ np.asarray(row["matrix"], dtype=np.float64).T + np.asarray(row["position"]))
            rgb.append(colours[index][stored])
            tris.append(renumber[mesh.tris[faces]] + vertex_count)
            double.append(sided)
            vertex_point.append(welded + point_count)
            point_count += len(local)
            vertex_count += len(welded)
    mesh = FitMesh(np.concatenate(points), np.concatenate(same_sides(*rgb)), np.concatenate(tris),
                   np.concatenate(double), 1, np.concatenate(vertex_point), flat)
    return CopyCut(joined(mesh, curves), np.concatenate(front_ids), np.concatenate(back_ids))


def _colour_sources(mesh, flat, count, back_count):
    """Map stored rows to finest colour parameters, with a separate nearest search for backs."""
    from scipy.spatial import cKDTree

    vertices, faces, _ = _cluster_rows(mesh, finest(mesh))
    fine = faces if flat else vertices
    rows = np.arange(count)
    coarse = np.setdiff1d(rows, fine)
    front = np.empty(count, dtype=np.int64)
    front[fine] = np.arange(len(fine))
    positions = mesh.pos[mesh.tris].sum(axis=1) if flat else mesh.pos
    if len(coarse):
        front[coarse] = cKDTree(positions[fine]).query(positions[coarse])[1]
    backs = back_rows(mesh.clusters, rows, not flat) if back_count else rows[:0]
    coarse_back = np.isin(backs, coarse)
    fine_back = backs[~coarse_back]
    back = front[backs]
    if coarse_back.any() and len(fine_back):
        nearest = cKDTree(positions[fine_back]).query(positions[backs[coarse_back]])[1]
        back[coarse_back] = front[fine_back[nearest]]
    elif coarse_back.any():
        back[coarse_back] = NO_BACK_ROW
    return fine, front, backs, back


def write_colours(copies, trained):
    """Return updated LCOL sets with coarse rows taking their nearest finest colour on each side."""
    replacements = []
    for name, encoding, original, spans, front_source, backs, back_source in copies.sources:
        sets = original.copy()
        for i, span in spans.items():
            rgb = trained[span]
            front = rgb[front_source, :RGB_CHANNELS]
            sets[i] = lcol_asset.pack_rows(encoding, front)
            if len(backs):
                back = np.where(back_source[:, None] == NO_BACK_ROW, front[backs], rgb[back_source, RGB_CHANNELS:])
                sets[i] += lcol_asset.pack_rows(encoding, back)
        replacements.append((lcol_asset.name_for_mesh(name), lcol_asset.TYPE,
                             lcol_asset.encode(encoding, len(front_source), len(backs), sets)))
    return replacements


def same_sides(*colours):
    """`colours` arrays, each widened to back colours beside its front (lit_mesh.both_sides()) when any has them:
    the front again, which a mesh without back colours shows from behind."""
    if all(np.shape(rgb)[-1] == RGB_CHANNELS for rgb in colours):
        return list(colours)
    return [both_sides(rgb, rgb) if np.shape(rgb)[-1] == RGB_CHANNELS else rgb for rgb in colours]


def matched(rest, copies):
    """(rest, copies) with colours of one width (same_sides()), so the fit trains and draws them as one mesh."""
    if copies is None:
        return rest, copies
    rest_rgb, copy_rgb = same_sides(rest.rgb, copies.rgb)
    return rest._replace(rgb=rest_rgb), copies._replace(rgb=copy_rgb)

def joined(rest, copies):
    """The rest and frozen geometry as one mesh to raster, the rest's triangles first."""
    if copies is None:
        return rest
    rest, copies = matched(rest, copies)
    return rest._replace(points=np.concatenate([rest.points, copies.points]),
                         rgb=np.concatenate([rest.rgb, copies.rgb]),
                         tris=np.concatenate([rest.tris, copies.tris + len(rest.vertex_point)]),
                         double=np.concatenate([np.asarray(rest.double), copies.double]),
                         vertex_point=np.concatenate([rest.vertex_point, copies.vertex_point + len(rest.points)]))


def drawn_mesh(bundle):
    """The bundle's finest rest mesh and all its drawn copies in object space."""
    from r3d.appearance_simplify import start_mesh

    rest = start_mesh(bundle)
    return joined(rest, placed_copies(bundle, rest.flat))


def hidden_copy_pixels(source, carved, meshes, poses_path, device="cuda"):
    """For each mesh of `meshes`, per pose of `poses_path`: the fraction of the frame where the source shows
    a frozen part (`carved`, one flag per source triangle) and the mesh stands in front of it."""
    import torch

    from r3d.appearance_simplify import Renderer, projection
    from r3d.poses import read_poses

    width, height, lens, near, poses = read_poses(poses_path)
    as_points = lambda p: torch.as_tensor(p, dtype=torch.float32, device=device)
    matrices = [as_points(projection(pose[:3], pose[3:], width, height, lens, near)) for pose in poses]
    buffers = reference_buffers(source, carved, matrices, [(width, height)] * len(poses), device)
    renders = [(Renderer(m.tris, m.double, m.vertex_point, (width, height), device, flat=m.flat), as_points(m.points))
               for m in meshes]
    hidden = np.zeros((len(meshes), len(poses)))
    with torch.no_grad():
        for i, (matrix, reference, copy) in enumerate(zip(matrices, *buffers)):
            for k, (render, points) in enumerate(renders):
                fitted, _shown = distance(render, points, matrix)
                hidden[k, i] = float((copy & (fitted < reference * (1 - IN_FRONT))).float().mean())
    return hidden


def check_hidden_copies(start, fitted):
    """Raise when the fitted rest hides more frozen pixels than its start beyond the gate's tolerances; `start`
    and `fitted` are hidden_copy_pixels rows. Returns the log line."""
    mean, worst = fitted.mean() - start.mean(), fitted.max() - start.max()
    line = (f"hidden copy pixels: start {start.mean():.2%} mean, {start.max():.2%} worst pose; "
            f"fitted {fitted.mean():.2%}, {fitted.max():.2%}")
    if mean > HIDDEN_MEAN_GROWTH or worst > HIDDEN_WORST_GROWTH:
        raise ValueError(f"the fitted rest hides the copies: {line} (growth allowed {HIDDEN_MEAN_GROWTH:.2%} mean, "
                         f"{HIDDEN_WORST_GROWTH:.2%} worst pose)")
    return line


def placed_curves(curves, flat):
    """Frozen six-sided tubes in model units, with displayed colour at each knot."""
    from r3d.appearance_simplify import FitMesh
    from r3d.light import encode_srgb8, tangent_frame
    from r3d.curves.curve_fit import TUBE_SIDES

    if not curves:
        return None
    points, colors, triangles = [], [], []
    for curve in curves:
        base = len(points)
        for index, (knot, radius, color) in enumerate(zip(curve.knots, curve.radius, curve.color)):
            tangent = curve.knots[min(index + 1, len(curve.knots) - 1)] - curve.knots[max(0, index - 1)]
            tangent /= np.linalg.norm(tangent)
            u, v = tangent_frame(tangent[None])
            u, v = u[0], v[0]
            for side in range(TUBE_SIDES):
                angle = side * 2 * np.pi / TUBE_SIDES
                points.append(knot + radius * (np.cos(angle) * u + np.sin(angle) * v))
                colors.append(encode_srgb8(color) / STORED_CHANNEL_MAX)
        for knot in range(len(curve.knots) - 1):
            for side in range(TUBE_SIDES):
                a = base + knot * TUBE_SIDES + side
                b = base + knot * TUBE_SIDES + (side + 1) % TUBE_SIDES
                triangles.extend(((a, b, a + TUBE_SIDES), (b, b + TUBE_SIDES, a + TUBE_SIDES)))
        last = base + (len(curve.knots) - 1) * TUBE_SIDES
        for side in range(1, TUBE_SIDES - 1):
            triangles.extend(((base, base + side + 1, base + side), (last, last + side, last + side + 1)))
    points, colors, triangles = np.asarray(points), np.asarray(colors), np.asarray(triangles)
    if flat:
        colors = colors[triangles].mean(axis=1)
    return FitMesh(points, colors, triangles, np.ones(len(triangles), dtype=int), 1, np.arange(len(points)), flat)

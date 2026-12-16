"""Recolour placed copies and draw fixed cut pages and curves beside the fitted rest.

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

# Keep rejected products separate from accepted output.
FAILED = "failed"
NO_BACK_ROW = -1

# The coverage gate compares rest and copy depths in held-out poses. Training copy colours leaves copy geometry fixed.
HIDDEN_MEAN_GROWTH = 0.0007
HIDDEN_WORST_GROWTH = 0.010


class RejectedFit(ValueError):
    """A post-fit gate failed after writing the rejected candidate."""


def drawn_copies(entries, rows, *, include_openings=False):
    """Unmasked copies for colour training and copy levels. Visibility also traces opaque openings."""
    masked = masked_copies(entries, rows)
    return [row for row in rows if row not in masked and (include_openings or mesh_bundle.OPENINGS not in row)]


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


def fixed_occluders(entries, rows):
    """Textured stand-ins whose full-source triangles still appear in the references."""
    openings = [row for row in rows if any("source_triangles" in record
                                               for record in mesh_bundle.opening_records(row))]
    candidates = [row for row in rows if row.get("source_triangles") and row["match"] is None]
    if not candidates:
        return openings
    hidden_objects = {name for match in hidden_cards(entries, rows) for name in match.get(CARD_MATCH_OBJECTS, ())}
    # Explicit triangle IDs come from the import remainder after alpha drops and card matches (mesh_import).
    return openings + [row for row in masked_copies(entries, candidates) if row["source"] not in hidden_objects]


class CutPage(NamedTuple):
    """A level-zero LTEX page and its placed triangles' UV corners, in texels."""
    faces: np.ndarray
    uv: np.ndarray
    indices: np.ndarray
    palette: np.ndarray
    cut: bool


class CutAtlas(NamedTuple):
    """Packed lookup for the raster and ray samplers, with face row zero reserved for opaque geometry."""
    face_rows: np.ndarray
    uv: np.ndarray
    side: np.ndarray
    offset: np.ndarray
    solid: np.ndarray
    rgb: np.ndarray


def cut_atlas(count, pages):
    """Pack the cut texels once per page, with a solid white fallback for ordinary faces."""
    face_rows = np.zeros(count, dtype=np.int64)
    uv, side, offset = [np.zeros((1, 3, 2))], [np.ones(1, dtype=np.int64)], [np.zeros(1, dtype=np.int64)]
    solid, rgb = [np.ones(1, dtype=bool)], [np.ones((1, RGB_CHANNELS), dtype=np.float32)]
    face_base = texel_base = 1
    page_offsets = {}
    for page in pages:
        length, size = len(page.faces), len(page.indices)
        face_rows[page.faces] = np.arange(face_base, face_base + length)
        uv.append(page.uv)
        side.append(np.full(length, size))
        key = id(page.indices)
        if key not in page_offsets:
            page_offsets[key] = texel_base
            indices = page.indices.ravel()
            solid.append(indices != texture_asset.CUT if page.cut else np.ones(len(indices), dtype=bool))
            rgb.append(page.palette[indices])
            texel_base += indices.size
        offset.append(np.full(length, page_offsets[key]))
        face_base += length
    return CutAtlas(face_rows, *(np.concatenate(rows) for rows in (uv, side, offset, solid, rgb)))


class CutPageFilter:
    """RayQuery alpha testing with the same level-zero chart and wrapped texels as the fit."""

    def __init__(self, atlas, kept):
        self.atlas = atlas
        self.rows = atlas.face_rows[kept].astype(np.uint32)

    def device(self, query):
        dr, mi = query.dr, query.mi
        atlas = self.atlas
        face_rows = mi.UInt32(self.rows)
        offsets, sides = mi.UInt32(atlas.offset.astype(np.uint32)), mi.UInt32(atlas.side.astype(np.uint32))
        uvs = tuple(mi.Point2f(atlas.uv[:, corner, :].astype(np.float32).T) for corner in range(3))
        solid_texels = mi.Bool(atlas.solid)

        def solid(prim, where, active):
            row = dr.gather(mi.UInt32, face_rows, prim, active)
            cut = active & (row != 0)
            weights = query.barycentrics(prim, where, cut)
            uv = sum(dr.gather(mi.Point2f, uv, row, cut) * weight for uv, weight in zip(uvs, weights))
            side = dr.gather(mi.UInt32, sides, row, active)
            x, y = (mi.UInt32(mi.Int32(dr.floor(axis))) & (side - 1) for axis in (uv.x, uv.y))
            texel = dr.gather(mi.UInt32, offsets, row, active) + y * side + x
            return ~cut | dr.gather(mi.Bool, solid_texels, texel, cut)

        return solid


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
    occluders: "FitMesh | None" = None
    openings: tuple[dict, ...] = ()
    cards: "FitMesh | None" = None


def placed_copies(bundle, flat, *, curve_ranges=None, offset=0):
    """The finest clusters of every drawn copy under its transform with the curves, or None."""
    tubes = [] if curve_ranges is not None else None
    placed = placed_copy_cuts(bundle, flat, tubes=tubes)
    fine = None if placed.fine is None else placed.fine.mesh
    if tubes:
        # Tubes follow the copy clusters and precede fixed occluders.
        start = offset + len(fine.tris) - sum(size for _, size in tubes)
        for key, size in tubes:
            curve_ranges.append((key, slice(start, start + size)))
            start += size
    return joined(fine, placed.occluders)


def placed_copy_cuts(bundle, flat, *, tubes=None):
    """Prepare fixed geometry and trainable copy colours from a bundle."""
    entries, rows = mesh_bundle.decode(pathlib.Path(bundle).read_bytes())
    from r3d.curves import curve_asset, curve_format

    curves = None
    for name, kind, blob in entries:
        if kind == curve_asset.TYPE:
            mesh_blob = next(data for mesh_name, mesh_kind, data in entries
                             if mesh_name == name.removesuffix(curve_format.NAME_SUFFIX))
            scale = mesh_asset.BLOB_HEADER.unpack_from(mesh_blob)[mesh_asset.POSITION_SCALE_INDEX]
            decoded = curve_asset.read_curves(blob, scale)
            sizes = [] if tubes is not None else None
            tube = placed_curves(decoded, flat, sizes=sizes)
            if tubes is not None:
                tubes.extend((c.tube_key(scale), n) for c, n in zip(decoded, sizes, strict=True))
            curves = tube if curves is None else joined(curves, tube)
    fixed = fixed_occluders(entries, rows)
    cards = _placed_occluders(entries, [row for row in fixed if mesh_bundle.opening_records(row)], flat)
    other = _placed_occluders(entries, [row for row in fixed if not mesh_bundle.opening_records(row)], flat)
    occluders = joined(cards, other)
    openings = tuple(row for row in rows if mesh_bundle.opening_records(row))
    # The lip occludes the drawn rest, but only the aperture belongs to the copy gate.
    corners = [record.get("corners") for row in openings for record in mesh_bundle.opening_records(row)
               if "source_triangles" in record]
    if cards is not None and corners and all(corners):
        from r3d.cards.openings.emit import RIM_TRIANGLES, RIM_UVS

        points = np.concatenate(corners)
        starts = np.arange(len(corners)) * len(RIM_UVS)
        faces = np.concatenate([RIM_TRIANGLES + start for start in starts])
        cards = cards._replace(points=points,
                               tris=faces, vertex_point=np.arange(len(points)), double=np.ones(len(faces), bool),
                               cut_pages=())
    if getattr(rows, "rims", ()):
        openings += ({mesh_bundle.OPENINGS: rows.rims},)
    rows = drawn_copies(entries, rows)
    if not rows:
        fine = None if curves is None else CopyCut(curves)
        return PlacedCopies(fine, () if fine is None else (fine,), occluders=occluders, openings=openings, cards=cards)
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
            colours_by_set[index] = _stored_colours(mesh, flat, encoding, count, back_count, sets[index])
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
    return PlacedCopies(fine, tuple(placed), tied, np.concatenate(has_back), tuple(sources), occluders, openings, cards)


def _stored_colours(mesh, flat, encoding, count, back_count, blob):
    stored = lcol_asset.unpack_rows(encoding, blob)
    front = stored[:count]
    return (front if not back_count else both_sides(
        front, filled_back(mesh.clusters, front, stored[count:], not flat))) / STORED_CHANNEL_MAX


def _placed_occluders(entries, rows, flat):
    """Place fixed textured geometry with its per-face charts and pages."""
    if not rows:
        return None
    data = {name: blob for name, _, blob in entries}
    shapes, masks, pages = [], [], []
    offset = 0
    for name in dict.fromkeys(row["mesh"] for row in rows):
        mesh = read_bundle_mesh(entries, name)
        encoding, count, back_count, sets = lcol_asset.decode(data[lcol_asset.name_for_mesh(name)])
        if encoding != lcol_asset.RGB888:
            raise ValueError(f"cut mesh {name} needs vertex colours")
        placements = [row for row in rows if row["mesh"] == name]
        colours = {}
        for index in dict.fromkeys(row["colour_set"] for row in placements):
            rgb = _stored_colours(mesh, False, encoding, count, back_count, sets[index])
            if mesh_bundle.OPENINGS in placements[0]:
                luma = texture_asset.display_luma(rgb.reshape(-1, RGB_CHANNELS))
                rgb = np.broadcast_to(luma[:, None], (len(luma), RGB_CHANNELS)).reshape(rgb.shape)
            colours[index] = rgb[mesh.tris].mean(axis=1) if flat else rgb
        mask = finest(mesh)
        shapes.append((mesh, placements, colours, None, None, None))
        masks.append(mask)
        luvs = uv_transfer.decode(data[uv_transfer.name_for_mesh(name)])
        chart_faces, chart_uv = {}, {}
        face_base = 0
        for cluster_id in np.flatnonzero(mask):
            _, _, first, count, *_ = mesh.clusters[cluster_id]
            codes = luvs.codes[first:first + count]
            for code in np.unique(codes[codes != uv_transfer.PLAIN]):
                local = np.flatnonzero(codes == code)
                chart = int(code) - 1
                page = int(luvs.materials[cluster_id, chart])
                shift = luvs.shifts[cluster_id] if chart else 0
                chart_faces.setdefault(page, []).append(face_base + local)
                chart_uv.setdefault(page, []).append(luvs.uvs[mesh.tris[first + local] + shift])
            face_base += count
        for page, faces in chart_faces.items():
            texture = texture_asset.decode(data[uv_transfer.texture_name(name, page)])
            cut = texture.format in (texture_asset.MASK1, texture_asset.INDEX4_CUT)
            indices = np.asarray(texture.levels[0], dtype=np.uint8)
            palette = np.asarray(texture.palette, dtype=np.float32) / texture_asset.ONE
            uv = np.concatenate(chart_uv[page]) / (1 << uv_transfer.UV_SHIFT)
            pages.extend(CutPage(np.concatenate(faces) + offset + i * face_base, uv, indices, palette, cut)
                         for i in range(len(placements)))
        offset += len(placements) * face_base
    return _place_clusters(shapes, masks, flat, None).mesh._replace(cut_pages=tuple(pages))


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
            if spans is not None:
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
    return CopyCut(joined(mesh, curves), np.concatenate(front_ids) if front_ids else None,
                   np.concatenate(back_ids) if back_ids else None)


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
    if rest is None:
        return copies
    rest, copies = matched(rest, copies)
    return rest._replace(points=np.concatenate([rest.points, copies.points]),
                         rgb=np.concatenate([rest.rgb, copies.rgb]),
                         tris=np.concatenate([rest.tris, copies.tris + len(rest.vertex_point)]),
                         double=np.concatenate([np.asarray(rest.double), copies.double]),
                         vertex_point=np.concatenate([rest.vertex_point, copies.vertex_point + len(rest.points)]),
                         cut_pages=rest.cut_pages + tuple(page._replace(faces=page.faces + len(rest.tris))
                                                        for page in copies.cut_pages))


def drawn_mesh(bundle, *, curve_ranges=None):
    """The bundle's finest rest mesh and all its drawn copies in object space."""
    from r3d.appearance_simplify import start_mesh

    rest = start_mesh(bundle)
    return joined(rest, placed_copies(bundle, rest.flat, curve_ranges=curve_ranges, offset=len(rest.tris)))


def hidden_copy_pixels(source, carved, meshes, poses_path, device="cuda", occluders=None, *, evidence=None):
    """Per mesh and pose, the fraction where rest hides a carved source face after testing the cut pages."""
    import torch

    from r3d.appearance_simplify import Renderer, projection
    from r3d.poses import read_poses

    width, height, lens, near, poses = read_poses(poses_path)
    as_points = lambda p: torch.as_tensor(p, dtype=torch.float32, device=device)
    matrices = [as_points(projection(pose[:3], pose[3:], width, height, lens, near)) for pose in poses]
    buffers = reference_buffers(source, carved, matrices, [(width, height)] * len(poses), device)
    renders = [(Renderer(m.tris, m.double, m.vertex_point, (width, height), device, flat=m.flat,
                         cut_pages=m.cut_pages), as_points(m.points), len(rest.tris))
               for rest in meshes for m in (joined(rest, occluders),)]
    hidden = np.zeros((len(meshes), len(poses)))
    with torch.no_grad():
        for i, (matrix, reference, copy) in enumerate(zip(matrices, *buffers)):
            for k, (render, points, rest_count) in enumerate(renders):
                fitted, shown = distance(render, points, matrix)
                mask = copy & (shown < rest_count) & (fitted < reference * (1 - IN_FRONT))
                hidden[k, i] = float(mask.float().mean())
                if evidence is not None and k == len(meshes) - 1 and hidden[k, i] > evidence.get("share", 0):
                    evidence.update(share=hidden[k, i], pose_index=i, pose=poses[i].tolist(), matrix=matrix,
                                    mask=mask, shown=shown, margin=reference - fitted)
    return hidden


def nearest_source(source_p, tri_v, drawn_p, drawn_tris):
    """Per drawn triangle, the source triangle nearest it by centre: the part the fitted mesh spent it on."""
    from scipy.spatial import cKDTree

    return cKDTree(source_p[tri_v].mean(axis=1)).query(drawn_p[drawn_tris].mean(axis=1))[1]


def write_hidden_report(folder, source, carved, rest, openings, evidence):
    """Attribute the worst pose to source hits and the nearest uncarved triangles by centre."""
    import json
    from PIL import Image

    mask = evidence["mask"]
    Image.fromarray(mask.flip(0).cpu().numpy()).save(folder / "hidden.png")
    faces = []
    reference_buffers(source, carved, [evidence["matrix"]], [tuple(reversed(mask.shape))], mask.device, faces=faces)
    hits = faces[0][mask].cpu().numpy()
    margins = evidence["margin"][mask].cpu().numpy()
    labels = list(source.object_names)
    copies = source.tri_o.copy()
    for draw, row in enumerate(openings):
        for index, record in enumerate(mesh_bundle.opening_records(row)):
            for key in ("source_triangles", "front_triangles"):
                copies[record.get(key, [])] = len(labels)
            labels.append(f"opening {draw}/{index}")

    triangles, inverse = np.unique(evidence["shown"][mask].cpu().numpy(), return_inverse=True)
    owners = np.full(len(triangles), -1, dtype=int)
    if (~carved).any():
        nearest = nearest_source(source.p, source.tri_v[~carved], rest.points, rest.vertex_point[rest.tris[triangles]])
        owners = source.tri_o[~carved][nearest]
    pairs = np.column_stack((copies[hits], owners[inverse]))
    rows = []
    for copy, owner in np.unique(pairs, axis=0):
        selected = (pairs == (copy, owner)).all(axis=1)
        depths = margins[selected]
        rows.append(dict(copy=labels[copy], object=source.object_names[owner] if owner >= 0 else None,
                         triangles=triangles[np.unique(inverse[selected])].tolist(), pixels=len(depths),
                         median=float(np.median(depths)), max=float(depths.max())))
    report = dict(pose_index=evidence["pose_index"], pose=evidence["pose"], rows=rows,
                  attribution="nearest uncarved source triangle by centre")
    (folder / "hidden.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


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


def placed_curves(curves, flat, *, sizes=None):
    """Frozen six-sided tubes in model units, with displayed colour at each knot."""
    from r3d.appearance_simplify import FitMesh
    from r3d.light import encode_srgb8, tangent_frame
    from r3d.curves.curve_fit import TUBE_SIDES

    if not curves:
        return None
    points, colors, triangles = [], [], []
    for curve in curves:
        first = len(triangles)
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
        if sizes is not None:
            sizes.append(len(triangles) - first)
    points, colors, triangles = np.asarray(points), np.asarray(colors), np.asarray(triangles)
    if flat:
        colors = colors[triangles].mean(axis=1)
    return FitMesh(points, colors, triangles, np.ones(len(triangles), dtype=int), 1, np.arange(len(points)), flat)

"""Frozen copies beside the fitted rest, and the held-out copy-coverage gate.

A copy mesh is local and colourless; each copy row places it under its own transform with its own colour
set (mesh_import.write_shape). The fit draws every placed copy but masked ones (drawn_copies), frozen: copies
are never moved or recoloured.
"""

import pathlib

import numpy as np

from r3d import lcol_asset, mesh_bundle
from r3d.texture import texture_asset, uv_transfer
from r3d.fit.gbuffer import IN_FRONT, distance, reference_buffers
from r3d.lit_mesh import RGB_CHANNELS, both_sides, filled_back, finest, object_cuts, read_bundle_mesh, rgb888

# The copy-coverage gate: over the held-out poses, the fitted rest may hide more of the frame's copy pixels
# than its start by at most HIDDEN_MEAN_GROWTH on the mean and HIDDEN_WORST_GROWTH on the worst pose. Set
# just above what the fit with frozen copies hides (at most +0.06 points mean, +0.86 worst pose), so a fit
# that hides copies as the rest-only fit did (+0.10, +1.40) fails; a fit that hides fewer lowers them.
HIDDEN_MEAN_GROWTH = 0.0007
HIDDEN_WORST_GROWTH = 0.010


def drawn_copies(entries, rows):
    """The copy rows the fit draws. A masked shape (cards) is left out: the fit's references hide the material it
    replaces (reference_render.lit_source), so the fit sees the surfaces it is later drawn over."""
    masked = masked_copies(entries, rows)
    return [row for row in rows if row not in masked]


def masked_copies(entries, rows):
    """Copy rows whose shape draws MASK1 pages; their material match records the hidden source material."""
    data = {name: (kind, blob) for name, kind, blob in entries}

    def masked(mesh):
        row = data.get(uv_transfer.name_for_mesh(mesh))
        if row is None or row[0] != uv_transfer.TYPE:
            return False
        luvs = uv_transfer.decode(row[1])
        return any(texture_asset.decode(data[uv_transfer.texture_name(mesh, int(page))][1]).format == texture_asset.MASK1
                   for page in range(luvs.material_count))
    return [row for row in rows if masked(row["mesh"])]


def hidden_materials(entries, rows):
    """Source material names hidden by decoded bundle card shapes, without selecting or baking cards."""
    return {row["match"]["material"] for row in masked_copies(entries, rows)}


def placed_copies(bundle, flat):
    """The finest clusters of every drawn copy under its transform, or None."""
    return placed_copy_cuts(bundle, flat, steps=0)[0]


def placed_copy_cuts(bundle, flat, steps):
    """The finest placed copies and the placed cuts for training."""
    entries, rows = mesh_bundle.decode(pathlib.Path(bundle).read_bytes())
    rows = drawn_copies(entries, rows)
    if not rows:
        return None, ()
    data = {name: blob for name, _kind, blob in entries}
    shapes = []
    for name in dict.fromkeys(row["mesh"] for row in rows):
        mesh = read_bundle_mesh(entries, name)
        encoding, count, back_count, sets = lcol_asset.decode(data[lcol_asset.name_for_mesh(name)])
        if (encoding == lcol_asset.RGB565) != flat:
            raise ValueError(f"copy mesh {name} is {'flat' if encoding == lcol_asset.RGB565 else 'smooth'} "
                             f"and its rest is not")
        shapes.append((mesh, [row for row in rows if row["mesh"] == name], count, back_count, sets))
    finest_masks = [finest(mesh) for mesh, *_ in shapes]
    fine = _place_clusters(shapes, finest_masks, flat)
    if not steps:
        return fine, ()
    cuts = [object_cuts(mesh) for mesh, *_ in shapes]
    placed = []
    for index in range(min(steps, max(map(len, cuts)))):
        masks = [levels[index % len(levels)] for levels in cuts]
        placed.append(fine if all(np.array_equal(a, b) for a, b in zip(masks, finest_masks))
                      else _place_clusters(shapes, masks, flat))
    return fine, tuple(placed)


def _place_clusters(shapes, masks, flat):
    """Place selected clusters in rest units, welding positions and retaining each cluster's colour rows."""
    from r3d.appearance_simplify import FitMesh

    points, rgb, tris, double, vertex_point = [], [], [], [], []
    point_count = vertex_count = 0
    for (mesh, rows, count, back_count, sets), mask in zip(shapes, masks):
        shown = [c for c, keep in zip(mesh.clusters, mask) if keep]
        vertices = np.concatenate([np.arange(vbase, vbase + vcount) for vbase, vcount, *_ in shown])
        faces = np.concatenate([np.arange(tbase, tbase + tcount) for _, _, tbase, tcount, *_ in shown])
        sided = np.concatenate([np.full(tcount, int(is_double), dtype=np.int64)
                                for _, _, _, tcount, _, _, is_double in shown])
        renumber = np.full(len(mesh.pos), -1, dtype=np.int64)
        renumber[vertices] = np.arange(len(vertices))
        local, welded = np.unique(mesh.pos[vertices], axis=0, return_inverse=True)
        local, welded = local / float(mesh.position_scale), welded.reshape(-1)
        for row in rows:
            stored = rgb888(np.frombuffer(sets[row["colour_set"]], "<u2")) if flat \
                else np.frombuffer(sets[row["colour_set"]], "u1").reshape(-1, 3)
            front = stored[:count]
            colours = front[faces] if flat else front[vertices]
            if back_count:
                back = filled_back(mesh.clusters, front, stored[count:count + back_count], not flat)
                colours = both_sides(colours, back[faces] if flat else back[vertices])
            points.append(local @ np.asarray(row["matrix"], dtype=np.float64).T + np.asarray(row["position"]))
            rgb.append(colours / 255.0)
            tris.append(renumber[mesh.tris[faces]] + vertex_count)
            double.append(sided)
            vertex_point.append(welded + point_count)
            point_count += len(local)
            vertex_count += len(welded)
    return FitMesh(np.concatenate(points), np.concatenate(same_sides(*rgb)), np.concatenate(tris),
                   np.concatenate(double), 1, np.concatenate(vertex_point), flat)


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
    """The rest and the copies as one mesh to raster, the rest's triangles first."""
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
    a carved triangle (`carved`, one flag per source triangle) and the mesh stands in front of it."""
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
    """Raise when the fitted rest hides more copy pixels than its start beyond the gate's tolerances; `start`
    and `fitted` are hidden_copy_pixels rows. Returns the log line."""
    mean, worst = fitted.mean() - start.mean(), fitted.max() - start.max()
    line = (f"hidden copy pixels: start {start.mean():.2%} mean, {start.max():.2%} worst pose; "
            f"fitted {fitted.mean():.2%}, {fitted.max():.2%}")
    if mean > HIDDEN_MEAN_GROWTH or worst > HIDDEN_WORST_GROWTH:
        raise ValueError(f"the fitted rest hides the copies: {line} (growth allowed {HIDDEN_MEAN_GROWTH:.2%} mean, "
                         f"{HIDDEN_WORST_GROWTH:.2%} worst pose)")
    return line

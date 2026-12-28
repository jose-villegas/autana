"""The geometry floor a card group goes back to when its cards would not draw fewer triangles."""

import numpy as np
from scipy.ndimage import label

from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.cards.units import lattice_members
from r3d.geometry import compact, grouped_indices, object_groups, weld_keeping
from r3d.light import encode_srgb8
from r3d.mesh_source import with_triangles
from r3d.objects import stand_ins
from r3d.objects.allocate import FLOOR_REFINE_STEPS, MAX_FLOOR_SHARE, Piece, cap, sample_error
from r3d.objects.detail import MAX_ERROR_SHRINK, level
from r3d.objects.view_raster import polygon_mask
from r3d.shade import albedo_at, vertex_spacing
from r3d.simplify import join_passes


def member_floor(p, rgb, t, material, lattice, share):
    """Reduce a connected member independently so larger neighbours cannot absorb its minimum."""
    materials = np.full(len(t), material)
    piece = Piece(str(material), p, t, 1)
    if len(t) <= len(stand_ins.RECTANGLE_TRIS) or piece.minimum == len(t):
        return p, rgb, t, materials
    error = sample_error(piece, cap(piece, share))
    faces = level(p - p[0], t, error)
    if lattice:
        # Distinct openings must stay separated by a bar at the mask's resolution.
        plane = (p - lattice.centre) @ lattice.axes[:, :2]
        pixels = (plane / lattice.extents[:2] + 1) * ((PAGE_MASK_SIDE - 1) / 2)
        mask = polygon_mask(pixels[t], PAGE_MASK_SIDE)
        gaps, count = label(~mask)
        across, along = 2 * lattice.extents[:2]
        transpose = not lattice_members(mask, across, along)
        if transpose:
            across, along = along, across
        for _ in range(FLOOR_REFINE_STEPS):
            drawn = polygon_mask(pixels[faces], PAGE_MASK_SIDE)
            members = lattice_members(drawn.T if transpose else drawn, across, along)
            trial, _ = label(~drawn)
            common = (gaps > 0) & (trial > 0)
            pairs = np.unique(gaps[common] * (trial.max() + 1) + trial[common])
            if (members and members[0] == lattice.bars and len(pairs) == count and len(np.unique(gaps[common])) == count
                    and len(np.unique(trial[common])) == count and len(faces) >= piece.minimum):
                break
            error *= MAX_ERROR_SHRINK
            faces = level(p - p[0], t, error)
        else:
            return p, rgb, t, materials
    elif len(faces) < piece.minimum:
        floor = stand_ins.shape_at_floor(p, rgb, t, materials, 0)
        return floor.positions, floor.rgb, floor.tris, floor.materials
    return p, rgb, faces, materials[:len(faces)]


def returned_floor(src, group, rows, share=MAX_FLOOR_SHARE):
    """(mesh, owner per triangle) of the geometry drawn for `rows`, including every member of every copy."""
    lattices = {}
    if group.unit is not None and group.unit.lattice:
        lattices = {copy.owner: copy.unit for copy in group.units.values()}
    parts, drawn_owners = [], []
    for material, selected in grouped_indices(src.tri_m[rows]).items():
        ids = rows[selected]
        sub = with_triangles(src, src.tri_v[ids], src.tri_t[ids], src.tri_m[ids])
        p, t = weld_keeping(*compact(src.p, sub.tri_v))
        rgb = encode_srgb8(albedo_at(sub, p, vertex_spacing(p, t), material))
        owners = src.tri_o[ids]
        welded = np.arange(len(p))
        for owner, member in grouped_indices(owners).items():
            labels = object_groups(p, t[member], member, welded=welded)
            for connected in grouped_indices(labels).values():
                vertices, faces = np.unique(t[member[connected]], return_inverse=True)
                parts.append(member_floor(p[vertices], rgb[vertices], faces.reshape(-1, 3), material,
                                          lattices.get(owner), share))
                drawn_owners.append(np.full(len(parts[-1][2]), owner))
    return stand_ins.StandIn('geometry', *join_passes(parts), None), np.concatenate(drawn_owners)

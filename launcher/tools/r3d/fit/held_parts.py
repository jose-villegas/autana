"""Source ownership of held rest faces across meshlet reordering, fitting and the levels cut."""

import zlib

import numpy as np

from r3d import lcol_asset, mesh_bundle
from r3d.geometry import grouped_indices, object_groups, triangle_areas
from r3d.lit_mesh import RGB_CHANNELS, turned

# The masked copies outside the fit had zero area and RGB spread across 82 prototypes.
# Across all 256 greys panel_colour/rgb888 moves RGB by (7, 3, 7) at most. Training within that
# error can cross one panel step. The largest adjacent decoded steps are (9, 5, 9).
TRAIN_SPREAD = np.array([7, 3, 7])
COLOUR_SPREAD = np.array([9, 5, 9])
AREA_SPREAD = 0.
# A face's hold: free, kept exact by the simplifier, and kept by the fit as well. Thinned leaves stop at EXACT.
FREE, EXACT, PINNED = range(3)
RECORD_DTYPE = "<i4"
PART_FIELDS = 2  # object, material
CORNERS = 3
RECORD_WIDTH = PART_FIELDS + CORNERS * 3


def keys(points, tris, scale):
    """Oriented tick coordinates, independent of vertex indices and cyclic corner order."""
    ticks = np.rint(points * scale).astype(RECORD_DTYPE)
    unique, inverse = np.unique(ticks, axis=0, return_inverse=True)
    corners = turned(inverse.reshape(-1)[tris])
    return unique[corners].reshape(len(tris), RECORD_WIDTH - PART_FIELDS)


def records(points, tris, owners, materials, held, scale):
    """Held faces as source part and tick corners. A face with two corners on one tick has no face in the pack and
    is not recorded."""
    corners = keys(points, tris, scale)
    ticks = corners.reshape(len(tris), CORNERS, 3)
    held = held & np.any(ticks != np.roll(ticks, 1, axis=1), axis=2).all(axis=1)
    return np.column_stack([owners[held], materials[held], corners[held]]).astype(RECORD_DTYPE)


def entry(name, rows):
    return lcol_asset.sibling_name(name, mesh_bundle.HOLD_SUFFIX), mesh_bundle.HOLD_TYPE, zlib.compress(rows.tobytes())


def match(points, tris, scale, rows, owners=None, materials=None):
    """Map the prepared faces by exact geometry, with source labels while the allocation still has them."""
    target = keys(points, tris, scale)
    if owners is not None:
        target = np.column_stack([owners, materials, target])
    else:
        rows = rows[:, PART_FIELDS:]
    _, codes = np.unique(np.vstack([rows, target]), axis=0, return_inverse=True)
    wanted, actual = np.split(codes.ravel(), [len(rows)])
    if owners is not None:
        return np.isin(actual, wanted)
    found = np.flatnonzero(np.isin(actual, wanted))
    if len(found) > len(wanted):
        raise ValueError("duplicate held source face in packed geometry")
    order = np.argsort(wanted, kind="stable")
    found = found[np.argsort(actual[found], kind="stable")]
    if not np.array_equal(actual[found], wanted[order]):
        raise ValueError("held source face missing from packed geometry")
    result = np.empty_like(found)
    result[order] = found
    return result


def labels(entries, q, tris):
    for _, kind, data in entries:
        if kind == mesh_bundle.HOLD_TYPE:
            rows = np.frombuffer(zlib.decompress(data), dtype=RECORD_DTYPE).reshape(-1, RECORD_WIDTH)
            held = np.full((len(tris), PART_FIELDS), -1)
            held[match(q, tris, 1, rows)] = rows[:, :PART_FIELDS]
            return held
    return None


def check_bundle(entries, copies):
    """Match a written start's held faces as the fit will read them, so a start the fit cannot load fails as it is
    written, not after its references are traced."""
    from r3d.lit_mesh import finest_triangles, read_rest_mesh

    if any(kind == mesh_bundle.HOLD_TYPE for _, kind, _ in entries):
        q, _, tris, _, _ = finest_triangles(read_rest_mesh(entries, copies))
        labels(entries, q, tris)


def pixel_parts(mesh, source):
    """Common integer part ids for the start and the camera reference."""
    source_parts = np.column_stack([source.tri_o, source.tri_m])
    _, codes = np.unique(np.vstack([mesh.held, source_parts]), axis=0, return_inverse=True)
    faces, reference = np.split(codes.ravel(), [len(mesh.tris)])
    faces[mesh.held[:, 0] < 0] = -1
    return faces, reference.astype(np.int32)


def check(start, stored):
    """Compare every connected held member against its lit start after encoding."""
    faces = np.flatnonzero(start.held[:, 0] >= 0)
    components = object_groups(start.points, start.tris[faces], faces, welded=start.vertex_point)
    _, codes = np.unique(np.column_stack([start.held[faces], components]), axis=0, return_inverse=True)
    records_in = records(start.points, start.vertex_point[start.tris], *start.held.T,
                         start.held[:, 0] >= 0, start.scale)
    fitted = match(stored.points, stored.vertex_point[stored.tris], stored.scale, records_in)

    def measures(mesh, rows):
        tris = mesh.tris[rows]
        area = triangle_areas(np.rint(mesh.points * mesh.scale), mesh.vertex_point[tris]) / mesh.scale ** 2
        rgb = mesh.rgb[rows] if mesh.flat else mesh.rgb[tris].mean(axis=1)
        rgb = rgb * lcol_asset.STORED_CHANNEL_MAX
        if rgb.shape[1] > RGB_CHANNELS:
            rgb[~mesh.double[rows].astype(bool), RGB_CHANNELS:] = 0
        return area, rgb

    area, rgb = measures(start, faces)
    after, colour = measures(stored, fitted)
    for indices in grouped_indices(codes.ravel()).values():
        before_area, after_area = area[indices].sum(), after[indices].sum()
        if not before_area:
            continue
        before = np.average(rgb[indices], weights=area[indices], axis=0)
        final = np.average(colour[indices], weights=after[indices], axis=0)
        channels = len(before)
        drift = abs(final[:channels] - before).reshape(-1, RGB_CHANNELS)
        if abs(after_area - before_area) > AREA_SPREAD or np.any(np.round(drift) > COLOUR_SPREAD):
            owner = start.held[faces[indices[0]]]
            raise ValueError(f"held part {owner} area {before_area:g} -> {after_area:g}, RGB {before} -> {final}")

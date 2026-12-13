"""Mirror entries from the source frame into the engine frame at the asset-pack boundary.

The frame split and conversion are defined in docs/render/offline/Mesh-Import.md,
under "The offline tools".
"""

import struct

from audio import sound_asset
from gfx import image_asset
from asset import table_asset
from anim import tracks_asset, skeleton_asset
from r3d import mesh_asset, scene_asset, skin_asset, lcol_asset, lod_asset, morph_asset, sh_probe_asset as sh
from r3d.texture import texture_asset
from r3d import mesh_asset, scene_asset, skin_asset, lcol_asset, lod_asset, morph_asset
from r3d.curves import curve_format

FRAMELESS = frozenset((image_asset.TYPE, image_asset.SPRITE_TYPE, table_asset.TYPE, sound_asset.TYPE, lcol_asset.TYPE,
                       texture_asset.TYPE, texture_asset.UVS_TYPE))

AXIS_SIGNS = (1, 1, -1)
ROTATION_SIGNS = (-1, -1, 1, 1)
AFFINE_SIGNS = (*AXIS_SIGNS, 1)
Z_AXIS = 2
AXIS_COUNT = len(AXIS_SIGNS)
POSITION = struct.Struct(f"<{AXIS_COUNT}h")
INT16_MIN = -(1 << 15)


def _mirror_position(position):
    if position[Z_AXIS] == INT16_MIN:
        raise ValueError("mirrored position does not fit int16")
    return tuple(value * sign for value, sign in zip(position, AXIS_SIGNS))


def _mirror_box(box):
    low, high = box[:AXIS_COUNT], box[AXIS_COUNT:]
    low, high = _mirror_position(low), _mirror_position(high)
    return (*low[:Z_AXIS], high[Z_AXIS], *high[:Z_AXIS], low[Z_AXIS])


def _mirror_probes(entry):
    """Flip an SHPR grid along the mirrored axes: records and inside bits move, and the L1 rows of those axes change
    sign. The standard library only, as the firmware build packs with it."""
    version, flags, origin, spacing, scale, dims, mask_at = sh.layout(entry)
    signs = (1, *(AXIS_SIGNS[axis] for axis in sh.L1_AXES))
    row_signs = tuple(signs[coefficient] for coefficient in range(sh.COEFFICIENTS) for _ in range(sh.CHANNELS))
    records = bytearray()
    inside = bytearray(len(entry) - mask_at)
    for target, at in enumerate((x, y, z) for z in range(dims[2]) for y in range(dims[1]) for x in range(dims[0])):
        x, y, z = (value if sign > 0 else count - 1 - value for value, count, sign in zip(at, dims, AXIS_SIGNS))
        source = (z * dims[1] + y) * dims[0] + x
        values = sh.RECORD.unpack_from(entry, sh.HEADER.size + source * sh.RECORD.size)
        if any(value == INT16_MIN and sign < 0 for value, sign in zip(values, row_signs)):
            raise ValueError("mirrored SH coefficient does not fit int16")
        records += sh.RECORD.pack(*(value * sign for value, sign in zip(values, row_signs)))
        if inside and entry[mask_at + source // sh.MASK_BITS_PER_BYTE] >> (source % sh.MASK_BITS_PER_BYTE) & 1:
            inside[target // sh.MASK_BITS_PER_BYTE] |= 1 << (target % sh.MASK_BITS_PER_BYTE)
    origin = tuple(value if sign > 0 else -(value + (count - 1) * step)
                   for value, step, count, sign in zip(origin, spacing, dims, AXIS_SIGNS))
    return sh.HEADER.pack(version, flags, *origin, *spacing, scale, *dims) + bytes(records) + bytes(inside)


def mirror_matrix(matrix, column_signs=AXIS_SIGNS):
    """Conjugate a flat or row-shaped affine matrix across the source and engine axes."""
    if hasattr(matrix, "shape") and matrix.ndim == 2:
        return matrix * tuple((sign,) for sign in AXIS_SIGNS) * column_signs
    width = len(column_signs)
    return tuple(value * AXIS_SIGNS[row] * column_signs[column]
                 for row in range(AXIS_COUNT)
                 for column, value in enumerate(matrix[row * width:(row + 1) * width]))


def _mirror_turn(rotation, largest):
    """A smallest-three turn row mirrored: the quaternion's signs, then all of
    them flipped when that leaves the largest component negative."""
    signs = ROTATION_SIGNS if ROTATION_SIGNS[largest] > 0 else tuple(-sign for sign in ROTATION_SIGNS)
    kept = [sign for index, sign in enumerate(signs) if index != largest]
    return tuple(value * sign for value, sign in zip(rotation, kept))


def _mirror_aim_constraint(entity, mode, count, first, up_object, weight, *values):
    aim = mirror_point(values[:AXIS_COUNT])
    up = mirror_point(values[AXIS_COUNT:2 * AXIS_COUNT])
    world_up = mirror_point(values[2 * AXIS_COUNT:3 * AXIS_COUNT])
    rotation = tuple(value * sign for value, sign in zip(values[3 * AXIS_COUNT:], ROTATION_SIGNS))
    return (entity, mode, count, first, up_object, weight, *aim, *up, *world_up, *rotation)


def _mirror_scene_rows(entry, out, header):
    """Copy placements and motion vectors in the engine frame."""
    parts = scene_asset.PARTS
    count = dict(zip(parts, header[1:1 + len(parts)]))
    offset = dict(zip(parts, header[1 + len(parts):]))
    for part, mirror in (("chunks", lambda centre_x, centre_y, centre_z, reach:
                          (*mirror_point((centre_x, centre_y, centre_z)), reach)),
                         ("places", lambda x, y, z, colour_set: (*_mirror_position((x, y, z)), colour_set)),
                         ("turns", lambda x, y, z, largest: (*_mirror_turn((x, y, z), largest), largest)),
                         ("position_constraints", lambda e, mode, count, first, pad, weight, x, y, z:
                          (e, mode, count, first, pad, weight, *mirror_point((x, y, z)))),
                         ("aim_constraints", _mirror_aim_constraint),
                         ("hinges", lambda e, pad, x, y, z, *angles:
                          (e, pad, *(value * sign for value, sign in zip((x, y, z), ROTATION_SIGNS)), *angles))):
        row = scene_asset.ROWS[parts.index(part)]
        for index in range(count[part]):
            at = offset[part] + index * row.size
            row.pack_into(out, at, *mirror(*row.unpack_from(entry, at)))


def mirror_point(point):
    """Mirror a point between the source and engine axes."""
    return tuple(value * sign for value, sign in zip(point, AXIS_SIGNS))


def to_engine(kind, entry):
    """A source entry mirrored once into the engine frame, preserving its layout; an image, sprite, table or sound entry has no frame and comes back as it is."""
    if kind in FRAMELESS:
        return entry
    out = bytearray(entry)
    if kind == mesh_asset.TYPE:
        (vertices, triangles, clusters, nodes, scale, pos_at, col_at, tri_at, cl_at, node_at, face_at,
         back_at) = mesh_asset.BLOB_HEADER.unpack_from(entry)
        for index in range(vertices):
            at = pos_at + index * POSITION.size
            POSITION.pack_into(out, at, *_mirror_position(POSITION.unpack_from(entry, at)))
        for index in range(clusters):
            at = cl_at + index * mesh_asset.CLUSTER.size
            vb, vc, tb, tc, *box, double, back_first = mesh_asset.CLUSTER.unpack_from(entry, at)
            mesh_asset.CLUSTER.pack_into(out, at, vb, vc, tb, tc, *_mirror_box(box), double, back_first)
        for index in range(nodes):
            at = node_at + index * mesh_asset.NODE.size
            *box, first, count, leaf = mesh_asset.NODE.unpack_from(entry, at)
            mesh_asset.NODE.pack_into(out, at, *_mirror_box(box), first, count, leaf)
    elif kind == curve_format.TYPE:
        curves, knots, *_ = curve_format.HEADER.unpack_from(entry)
        for index in range(curves):
            at = curve_format.HEADER.size + index * curve_format.CURVE.size
            row = list(curve_format.CURVE.unpack_from(entry, at))
            row[curve_format.CURVE_BOX] = _mirror_box(row[curve_format.CURVE_BOX])
            curve_format.CURVE.pack_into(out, at, *row)
        knots_at = curve_format.HEADER.size + curves * curve_format.CURVE.size
        for index in range(knots):
            at = knots_at + index * curve_format.KNOT.size
            row = list(curve_format.KNOT.unpack_from(entry, at))
            row[curve_format.KNOT_POSITION] = _mirror_position(row[curve_format.KNOT_POSITION])
            curve_format.KNOT.pack_into(out, at, *row)
    elif kind == sh.TYPE:
        return _mirror_probes(entry)
    elif kind == lod_asset.TYPE:
        pairs, groups = lod_asset.decode(entry)
        groups_at = lod_asset.HEADER.size + len(pairs) * mesh_asset.CLUSTER_LOD.size
        for index in range(len(groups)):
            at = groups_at + index * mesh_asset.LOD_GROUP.size
            *centre, radius, error, saves = mesh_asset.LOD_GROUP.unpack_from(entry, at)
            mesh_asset.LOD_GROUP.pack_into(out, at, *_mirror_position(centre), radius, error, saves)
    elif kind == morph_asset.TYPE:
        shifts, deltas, landing = morph_asset.decode(entry)
        mirrored = [value * AXIS_SIGNS[index % AXIS_COUNT] for index, value in enumerate(deltas)]
        return morph_asset.encode(shifts, mirrored, landing)
    elif kind == scene_asset.TYPE:
        header = scene_asset.HEADER.unpack_from(entry)
        entities = header[1]
        transforms_at = header[1 + len(scene_asset.PARTS) + scene_asset.PARTS.index("transforms")]
        for index in range(entities):
            at = transforms_at + index * scene_asset.TRANSFORM.size
            values = scene_asset.TRANSFORM.unpack_from(entry, at)
            matrix_width = AXIS_COUNT * AXIS_COUNT
            matrix = mirror_matrix(values[:matrix_width], AXIS_SIGNS)
            position = [value * sign for value, sign in zip(values[matrix_width:], AXIS_SIGNS)]
            scene_asset.TRANSFORM.pack_into(out, at, *matrix, *position)
        _mirror_scene_rows(entry, out, header)
    elif kind == skeleton_asset.TYPE:
        joints = skeleton_asset.decode(entry)
        *_, rest_at = skeleton_asset.HEADER.unpack_from(entry)
        signs = (*AXIS_SIGNS, *ROTATION_SIGNS, *((1,) * AXIS_COUNT))
        for index, (_, _, rest) in enumerate(joints):
            skeleton_asset.REST.pack_into(out, rest_at + index * skeleton_asset.REST.size,
                                         *(value * sign for value, sign in zip(rest, signs)))
    elif kind == skin_asset.TYPE:
        matrices, vertices, influences, _ = skin_asset.decode(entry)
        matrix_at, vertices_at = skin_asset.HEADER.unpack_from(entry)[4:6]
        for index, matrix in enumerate(matrices):
            skin_asset.MATRIX.pack_into(out, matrix_at + index * skin_asset.MATRIX.size,
                                       *mirror_matrix(matrix, AFFINE_SIGNS))
        record_size = influences * 2 + skin_asset.NORMAL.size
        for index, (_, _, normal) in enumerate(vertices):
            skin_asset.NORMAL.pack_into(out, vertices_at + index * record_size + influences * 2,
                                        *(value * sign for value, sign in zip(normal, AXIS_SIGNS)))

    elif kind == tracks_asset.TYPE:
        tracks, duration_ms = tracks_asset.decode(entry)
        for track in tracks:
            position = track["component"] == tracks_asset.TRANSFORM and track["field"] == "position"
            signs = ROTATION_SIGNS if track["quaternion"] else AXIS_SIGNS if position else None
            if signs is not None:
                if len(track["values"][0]) != len(signs):
                    raise ValueError("coordinate track has an invalid width")
                track["values"] = [tuple(value * sign for value, sign in zip(row, signs)) for row in track["values"]]
        ground = tracks_asset.HEADER.unpack_from(entry)[-1]  # a speed, the same in either frame
        return tracks_asset.encode(tracks, duration_ms, tracks[0]["root"] if tracks else tracks_asset.ROOT_SCENE, ground)
    else:
        raise ValueError("entry has no source-to-engine conversion")
    return bytes(out)

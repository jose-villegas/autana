"""Cache-internal carved mesh products and their versioned copy manifest."""

import json
import math
import struct
from pathlib import Path

from asset.asset_pack import NAME_BYTES, PackError, build_pack, parse_pack
from build.name_hash import name_hash
from r3d import lcol_asset, lod_asset, mesh_asset, morph_asset
from r3d.cards import CARD_MATCH_UNIT
from r3d.lcol_asset import NAME_SUFFIX
from r3d.curves import curve_format
from r3d.texture import luvs_layout, texture_asset

SUFFIX = ".bundle"
MANIFEST = "copies"
MANIFEST_TYPE = b"MCOP"
HOLD_TYPE = b"MHLD"
HOLD_SUFFIX = "~h"
VERSION = 2
OPENINGS = "openings"
OPENING_RIM = "opening_rim"
SOURCE_ID_FIELDS = ("source_triangles", "stand_in_objects")
OPENING_FIELDS = (*SOURCE_ID_FIELDS, OPENING_RIM)
HEADER = struct.Struct("<HHIII")
U16_MAX = (1 << 16) - 1
NAME = struct.Struct(f"<{NAME_BYTES}s")
TRANSFORM_AXES = 3
TRANSFORM = struct.Struct(f"<{TRANSFORM_AXES * (TRANSFORM_AXES + 1)}f")
RENDERER = struct.Struct(f"<H{NAME_BYTES}s")
FAR = struct.Struct(f"<{NAME_BYTES}sf")
METADATA = struct.Struct("<4I")
METADATA_FIELDS = ("owner", "first", "source", "match")
HASH_HEX_DIGITS = 8
PART_SUFFIX = "~p"
FAR_SUFFIX = "~far"


def start_file(job, work):
    """Path to the asset-named start bundle in a work directory."""
    return Path(work) / (job.asset_name + SUFFIX)


def shape_id(mesh, rule, first, *, mirrored=False, sibling=""):
    """A bounded shape id, stable under output ordering and copy count."""
    identity = [mesh, rule, first]
    # Units of one object can lead both handedness groups of the same match.
    if mirrored and CARD_MATCH_UNIT in rule.get("match", {}):
        identity.append(mirrored)
    key = name_hash(json.dumps(identity, sort_keys=True))
    suffix = f".{key:0{HASH_HEX_DIGITS}x}"
    longest = max(len(NAME_SUFFIX), len(luvs_layout.NAME_SUFFIX),
                  len(f"{luvs_layout.TEXTURE_SUFFIX}{luvs_layout.MATERIALS_MAX - 1}"))
    room = NAME_BYTES - 1 - len(suffix) - len(sibling) - longest
    result = mesh.split(".", 1)[0][:max(room, 0)] + suffix
    return result


def copy_name(owner, mesh, index):
    name = f"{owner}.{mesh.rsplit('.', 1)[-1]}.{index}"
    return name if len(name.encode("ascii")) < NAME_BYTES else f"{mesh}.{index}"


def prototype_rows(job, src, shape, copies, *, asset_name=None, copy_names=None):
    """The prototype id, local reflection and placements shared by selection and writing."""
    import numpy as np

    first = copies[0][0]
    first_name = src.object_names[int(first.object_name)]
    owner = job.object.name if job.object else asset_name or job.asset_name
    impostor = shape.get('impostor')
    suffix = FAR_SUFFIX if impostor is not None else ""
    mesh = shape_id(shape.get('name', job.asset_name), shape['rule'], first_name, mirrored=first.mirrored,
                    sibling=suffix)
    reflect = np.diag([-1 if first.mirrored else 1, 1, 1])
    cards_only = shape.get('cards_only', False)
    rows = []
    for index, (instance, _) in enumerate(copies):
        row = dict(name=copy_name(owner, mesh, index), mesh=mesh + suffix if cards_only else mesh,
                   matrix=(instance.linear @ reflect).tolist(), position=instance.position.tolist(),
                   colour_set=index, owner=owner, match=shape['rule']['match'], first=first_name,
                   source=src.object_names[int(instance.object_name)])
        if impostor is not None and not cards_only:
            row.update(far=mesh + suffix, far_error=impostor.error)
        if OPENINGS in shape:
            row[OPENINGS] = shape[OPENINGS]
        if copy_names is not None:
            check_copy(row, copy_names)
        rows.append(row)
    return mesh, reflect, rows


def check_copy(row, names):
    """Check one placement against all previous copies in the bundle."""
    name = row["name"]
    if name in names:
        raise PackError(f"duplicate mesh bundle copy name {name!r} from {row['source']!r}")
    if not all(math.isfinite(v) for axis in (*row["matrix"], row["position"]) for v in axis):
        raise PackError(f"non-finite transform for mesh bundle copy {name!r} from {row['source']!r}")
    names.add(name)


def part_name(name, index):
    """The first part keeps the rest id. Other ids leave room for asset siblings."""
    if index == 0:
        return name
    suffix = f"{PART_SUFFIX}{index}"
    room = NAME_BYTES - 1 - len(suffix) - len(NAME_SUFFIX)
    if len(name) > room:
        key = f".{name_hash(name):0{HASH_HEX_DIGITS}x}"
        name = name[:room - len(key)] + key
    return lcol_asset.sibling_name(name, suffix)

def field(value, what):
    raw = value.encode("ascii")
    if not raw or b"\0" in raw or len(raw) >= NAME_BYTES:
        raise PackError(f"{what} {value!r} must fit a NUL-padded {NAME_BYTES}-byte field")
    return raw


def text_at(raw, what):
    value, nul, rest = raw.partition(b"\0")
    if not value or not nul or any(rest):
        raise PackError(f"{what} is not NUL terminated and padded")
    return value.decode("ascii")


def valid_points(points, dimensions, minimum=TRANSFORM_AXES):
    """An opening rim loop or its supporting source vertices."""
    return (isinstance(points, list) and len(points) >= minimum and
            all(isinstance(point, list) and len(point) == dimensions and
                all(type(value) in (int, float) and math.isfinite(value) for value in point) for point in points))


def opening_records(row):
    """The openings carried by one draw."""
    return row.get(OPENINGS, ())


def validate_source_metadata(row):
    """Validate an opening rim and references to its replaced source geometry."""
    if OPENING_RIM in row:
        rim = row[OPENING_RIM]
        if (not isinstance(rim, dict) or set(rim) != {"points", "polygons"} or
                not valid_points(rim["points"], TRANSFORM_AXES) or
                not isinstance(rim["polygons"], list) or not rim["polygons"] or
                any(not valid_points(loop, TRANSFORM_AXES - 1) for loop in rim["polygons"])):
            raise PackError("mesh bundle opening rim is invalid")
    if "corners" in row:
        corners = row["corners"]
        if not valid_points(corners, TRANSFORM_AXES) or len(corners) != 4:
            raise PackError("mesh bundle opening corners are invalid")
    for key in SOURCE_ID_FIELDS:
        ids = row.get(key, [])
        if not isinstance(ids, list) or any(type(index) is not int or index < 0 for index in ids):
            raise PackError("mesh bundle source ids must be nonnegative integers")


def validate_openings(records):
    """Check the geometry and cost of each accepted quad."""
    if not isinstance(records, list) or not records:
        raise PackError("mesh bundle opening records are invalid")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise PackError("mesh bundle opening record is invalid")
        if set(record) != {*OPENING_FIELDS, "choice", "corners"}:
            raise PackError("mesh bundle opening fields are invalid")
        choice = record["choice"]
        if (not isinstance(choice, dict) or choice.get("card") is not True
                or any(type(choice.get(key)) is not int for key in ("triangles", "stitches", "net", "uncut", "cut"))
                or choice["stitches"] < 0 or choice["triangles"] != 2 + choice["stitches"]
                or not 0 < choice["net"] == choice["uncut"] - choice["cut"] - choice["triangles"]):
            raise PackError("mesh bundle opening choice is invalid")
        try:
            validate_source_metadata(record)
        except PackError as error:
            raise PackError(f"opening {index}: {error}") from error


def encode_manifest(copies):
    if len(copies) > U16_MAX:
        raise PackError("too many copies in a mesh bundle")
    strings, offsets, records = bytearray(), {}, []
    for row in copies:
        metadata = []
        for key in METADATA_FIELDS:
            value = row[key]
            if key == "match":
                if OPENINGS in row:
                    value = {OPENINGS: row[OPENINGS], "match": value}
                value = json.dumps(value, sort_keys=True)
            if "\0" in value:
                raise PackError("mesh bundle metadata contains NUL")
            if value not in offsets:
                offsets[value] = len(strings)
                strings.extend(value.encode("utf-8") + b"\0")
            metadata.append(offsets[value])
        far = row.get("far", "")
        records.append(NAME.pack(field(row["name"], "copy")) +
                       TRANSFORM.pack(*[v for axis in row["matrix"] for v in axis], *row["position"]) +
                       RENDERER.pack(row["colour_set"], field(row["mesh"], "mesh")) +
                       FAR.pack(field(far, "far mesh") if far else b"", row.get("far_error", 0.0)) +
                       METADATA.pack(*metadata))
    data = b"".join(records)
    result = HEADER.pack(VERSION, 0, len(copies), HEADER.size + len(data), len(strings)) + data + strings
    decode_manifest(result)
    return result


def decode_manifest(data):
    if len(data) < HEADER.size:
        raise PackError("mesh bundle manifest header is truncated")
    version, reserved, count, at, size = HEADER.unpack_from(data)
    if version != VERSION:
        raise PackError("unknown mesh bundle manifest version")
    stride = NAME.size + TRANSFORM.size + RENDERER.size + FAR.size + METADATA.size
    if reserved or count > U16_MAX or at != HEADER.size + count * stride or at + size != len(data):
        raise PackError("mesh bundle manifest sections are invalid")
    strings = data[at:]
    copies, names = [], set()
    for index in range(count):
        offset = HEADER.size + index * stride
        (raw,) = NAME.unpack_from(data, offset)
        name = text_at(raw, "copy")
        offset += NAME.size
        transform = TRANSFORM.unpack_from(data, offset)
        offset += TRANSFORM.size
        colour_set, mesh = RENDERER.unpack_from(data, offset)
        offset += RENDERER.size
        far, far_error = FAR.unpack_from(data, offset)
        offset += FAR.size
        far = text_at(far, "far mesh") if any(far) else ""
        if not math.isfinite(far_error) or far_error < 0 or (not far and far_error):
            raise PackError("mesh bundle far error is invalid")
        row = dict(name=name, mesh=text_at(mesh, "mesh"), colour_set=colour_set,
                   far=far, far_error=far_error,
                   matrix=[list(transform[i:i + TRANSFORM_AXES])
                           for i in range(0, TRANSFORM_AXES ** 2, TRANSFORM_AXES)],
                   position=list(transform[TRANSFORM_AXES ** 2:]))
        for key, start in zip(METADATA_FIELDS, METADATA.unpack_from(data, offset)):
            end = strings.find(b"\0", start)
            if start >= len(strings) or end < 0 or (start and strings[start - 1]):
                raise PackError("mesh bundle metadata string is invalid")
            text = strings[start:end].decode("utf-8")
            row[key] = json.loads(text) if key == "match" else text
        if isinstance(row["match"], dict) and set(row["match"]) == {OPENINGS, "match"}:
            row.update(row["match"])
            validate_openings(row[OPENINGS])
        check_copy(row, names)
        copies.append(row)
    return copies


def encode(entries, copies):
    return build_pack(sorted([*entries, (MANIFEST, MANIFEST_TYPE, encode_manifest(copies))]))


def decode(data, *, rest_only=False):
    """Decode the bundle. A levels rebuild taking copies from its start only validates the fit's rest."""
    entries = parse_pack(data)
    if MANIFEST not in entries:
        raise PackError("mesh bundle has no manifest")
    kind, manifest = entries.pop(MANIFEST)
    if kind != MANIFEST_TYPE:
        raise PackError("mesh bundle manifest has the wrong type")
    copies = decode_manifest(manifest)
    if rest_only:
        rows = [(name, kind, blob) for name, (kind, blob) in entries.items()]
        rest = rest_asset_names(rows, rest_parts(rows, copies))
        entries = {name: entries[name] for name in rest}
        copies = []
    for name, (kind, blob) in entries.items():
        if kind == mesh_asset.TYPE:
            levels = entries.get(lod_asset.name_for_mesh(name))
            if levels is not None and levels[0] != lod_asset.TYPE:
                raise PackError("LLOD sibling has the wrong type")
        if kind == lod_asset.TYPE:
            mesh = entries.get(name.removesuffix(lod_asset.NAME_SUFFIX))
            if mesh is None or mesh[0] != mesh_asset.TYPE or not name.endswith(lod_asset.NAME_SUFFIX):
                raise PackError("LLOD sibling has no LMSH")
            lod_asset.validate_mesh(blob, mesh[1])
        if kind == texture_asset.UVS_TYPE:
            stem = name.removesuffix(luvs_layout.NAME_SUFFIX)
            mesh = entries.get(stem)
            if mesh is None or mesh[0] != mesh_asset.TYPE or stem == name:
                raise PackError("LUVS sibling has no LMSH")
            try:
                _, materials, *_ = luvs_layout.header(blob)
                for page in range(materials):
                    texture = entries.get(luvs_layout.texture_name(stem, page))
                    if texture is None or texture[0] != texture_asset.TYPE:
                        raise PackError("LUVS material has no LTEX sibling")
                    texture_asset.check(texture[1])
            except (ValueError, struct.error) as error:
                raise PackError(str(error)) from error
        if kind == morph_asset.TYPE:
            mesh = entries.get(name.removesuffix(morph_asset.NAME_SUFFIX))
            if (mesh is None or mesh[0] != mesh_asset.TYPE or not name.endswith(morph_asset.NAME_SUFFIX)
                    or lod_asset.name_for_mesh(name.removesuffix(morph_asset.NAME_SUFFIX)) not in entries):
                raise PackError("LMOR sibling has no LMSH with levels")
            morph_asset.validate_mesh(blob, mesh[1])
    for row in copies:
        for mesh_id in filter(None, (row["mesh"], row["far"])):
            mesh = entries.get(mesh_id)
            colours = entries.get(lcol_asset.name_for_mesh(mesh_id))
            if mesh is None or mesh[0] != mesh_asset.TYPE or colours is None or colours[0] != lcol_asset.TYPE:
                raise PackError("mesh bundle copy needs an LMSH and LCOL")
            lcol_asset.validate_mesh(colours[1], mesh[1], row["colour_set"])
        far = row["far"]
        if far and (entries.get(luvs_layout.name_for_mesh(far), (None,))[0] != texture_asset.UVS_TYPE
                    or lod_asset.name_for_mesh(far) in entries):
            raise PackError("mesh bundle far mesh needs LUVS and has no levels")
    return [(name, kind, blob) for name, (kind, blob) in sorted(entries.items())], copies


def part_names(name, meshes):
    """Consecutive part ids starting from a known rest or standalone mesh."""
    parts = [name]
    for index in range(1, len(meshes)):
        part = part_name(name, index)
        if part not in meshes:
            break
        parts.append(part)
    return parts

def rest_parts(entries, copies, *, allow_empty=False):
    """The rest ids in cluster range order, excluding copy prototypes."""
    shapes = {mesh for row in copies for mesh in (row["mesh"], row.get("far")) if mesh}
    rests = sorted(key for key, kind, _ in entries if kind == mesh_asset.TYPE and key not in shapes)
    if not rests and not allow_empty:
        raise PackError("a mesh bundle needs a rest mesh")
    if len(rests) <= 1:
        return rests
    candidates = set(rests)
    for name in rests:
        parts = part_names(name, candidates)
        if len(parts) == len(rests):
            return parts
    raise PackError("mesh bundle rest parts do not form one sequence")


def masked_copies(entries, rows):
    """Copy rows whose shape draws MASK1 pages."""
    from r3d.texture import uv_transfer

    data = {name: (kind, blob) for name, kind, blob in entries}

    def masked(mesh):
        row = data.get(uv_transfer.name_for_mesh(mesh))
        if row is None or row[0] != uv_transfer.TYPE:
            return False
        luvs = uv_transfer.decode(row[1])
        return any(texture_asset.decode(data[uv_transfer.texture_name(mesh, int(page))][1]).format == texture_asset.MASK1
                   for page in range(luvs.material_count))
    return [row for row in rows if masked(row["mesh"])]


def rest_asset_names(entries, parts):
    """Map each rest entry to its part id and sibling suffix."""
    parts = set(parts)
    names = {}
    suffixes = {lcol_asset.TYPE: lcol_asset.NAME_SUFFIX, lod_asset.TYPE: lod_asset.NAME_SUFFIX,
                morph_asset.TYPE: morph_asset.NAME_SUFFIX, curve_format.TYPE: curve_format.NAME_SUFFIX,
                mesh_asset.TYPE: "", HOLD_TYPE: HOLD_SUFFIX}
    if any(kind in (texture_asset.UVS_TYPE, texture_asset.TYPE) for _, kind, _ in entries):
        from r3d.texture import uv_transfer
        suffixes[texture_asset.UVS_TYPE] = uv_transfer.NAME_SUFFIX
    for key, kind, _ in entries:
        suffix = suffixes.get(kind)
        if kind == texture_asset.TYPE:
            stem, marker, page = key.rpartition(uv_transfer.TEXTURE_SUFFIX)
            if marker and page.isdecimal() and stem in parts:
                names[key] = stem, marker + page
        elif suffix is not None and key.removesuffix(suffix) in parts and key.endswith(suffix):
            names[key] = key.removesuffix(suffix), suffix
    return names


def rename_rest(entries, copies, name):
    """Retarget a replacement bundle's rest parts and siblings to a pack entry id."""
    parts = rest_parts(entries, copies)
    if parts[0] == name:
        return entries
    renamed = {old: part_name(name, index) for index, old in enumerate(parts)}
    names = {key: lcol_asset.sibling_name(renamed[part], suffix)
             for key, (part, suffix) in rest_asset_names(entries, parts).items()}
    return [(names.get(key, key), kind, blob) for key, kind, blob in entries]

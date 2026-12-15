"""Cache-internal carved mesh products and their versioned copy manifest."""

import json
import math
import struct
from pathlib import Path

from asset.asset_pack import NAME_BYTES, PackError, build_pack, parse_pack
from build.name_hash import name_hash
from r3d import lcol_asset, lod_asset, mesh_asset, morph_asset
from r3d.lcol_asset import NAME_SUFFIX
from r3d.batch.copy_batches import FAR_KIND_NAMES, FAR_VIEWS, FARS_MAX, f32
from r3d.curves import curve_format
from r3d.texture import luvs_layout, texture_asset

SUFFIX = ".bundle"
MANIFEST = "copies"
MANIFEST_TYPE = b"MCOP"
# A fit-only opening batch has no draw to carry its lock metadata.
RIMS = "opening_rims"
RIMS_TYPE = b"RIMS"
VERSION = 3
# Bundles with source attribution add one JSON metadata string per copy.
EXTENDED_VERSION = 4
HEADER = struct.Struct("<HHIII")
U8_MAX = (1 << 8) - 1
U16_MAX = (1 << 16) - 1
NAME = struct.Struct(f"<{NAME_BYTES}s")
TRANSFORM_AXES = 3
TRANSFORM = struct.Struct(f"<{TRANSFORM_AXES * (TRANSFORM_AXES + 1)}f")
RENDERER = struct.Struct(f"<H{NAME_BYTES}s")
FAR = struct.Struct(f"<{NAME_BYTES}sfBBB")
FAR_BYTES = FAR.size * FARS_MAX
METADATA = struct.Struct("<4I")
METADATA_FIELDS = ("owner", "first", "source", "match")
SOURCE_ID_FIELDS = ("source_triangles", "stand_in_objects")
OPENING_RIM = "opening_rim"
OPENINGS = "openings"
OPENING_FIELDS = (*SOURCE_ID_FIELDS, OPENING_RIM)
EXTENDED_FIELDS = (*OPENING_FIELDS, OPENINGS)
EXTENDED_METADATA = struct.Struct("<5I")
HASH_HEX_DIGITS = 8
PART_SUFFIX = "~p"
FAR_SUFFIX = "~far"


FAR_SUFFIX_ROOM = f"{FAR_SUFFIX}{max(FAR_KIND_NAMES)}"


def far_suffix(kind):
    return f"{FAR_SUFFIX}{kind}"


def start_file(job, work):
    """Path to the asset-named start bundle in a work directory."""
    return Path(work) / (job.asset_name + SUFFIX)


def shape_id(mesh, rule, first, *, sibling=""):
    """A bounded shape id, stable under output ordering and copy count."""
    key = name_hash(json.dumps([mesh, rule, first], sort_keys=True))
    suffix = f".{key:0{HASH_HEX_DIGITS}x}"
    longest = max(len(NAME_SUFFIX), len(luvs_layout.NAME_SUFFIX),
                  len(f"{luvs_layout.TEXTURE_SUFFIX}{luvs_layout.MATERIALS_MAX - 1}"))
    room = NAME_BYTES - 1 - len(suffix) - len(sibling) - longest
    result = mesh.split(".", 1)[0][:max(room, 0)] + suffix
    return result


def copy_name(owner, mesh, index):
    name = f"{owner}.{mesh.rsplit('.', 1)[-1]}.{index}"
    return name if len(name.encode("ascii")) < NAME_BYTES else f"{mesh}.{index}"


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


def copy_far_meshes(copies):
    return {level["mesh"] for row in copies for level in row.get("fars", ())}


def encode_fars(levels):
    if len(levels) > FARS_MAX:
        raise PackError("mesh bundle far chain is too long")
    previous, seen = -1.0, set()
    records = bytearray()
    for level in levels:
        mesh, kind, views, symmetric = (level[key] for key in ("mesh", "kind", "views", "symmetric"))
        try:
            error = f32(level["error"])
        except OverflowError as exc:
            raise PackError("mesh bundle far error must fit f32") from exc
        if not math.isfinite(error) or error < 0 or error <= previous or (not error and level["error"]):
            raise PackError("mesh bundle far errors must be finite and increasing")
        if (mesh in seen or kind not in FAR_KIND_NAMES or not 0 <= views <= U8_MAX or bool(views) != (kind == FAR_VIEWS)
                or symmetric not in (0, 1) or (symmetric and kind != FAR_VIEWS)):
            raise PackError("mesh bundle far mesh, kind, views or symmetry is invalid")
        records.extend(FAR.pack(field(mesh, "far mesh"), error, kind, views, symmetric))
        previous = error
        seen.add(mesh)
    return bytes(records).ljust(FAR_BYTES, b"\0")


def decode_fars(data):
    levels = []
    for mesh, error, kind, views, symmetric in FAR.iter_unpack(data):
        if not any(mesh):
            break
        levels.append(dict(mesh=text_at(mesh, "far mesh"), error=error, kind=kind, views=views, symmetric=symmetric))
    if encode_fars(levels) != data:
        raise PackError("mesh bundle far chain padding is invalid")
    return levels


def encode_manifest(copies):
    if len(copies) > U16_MAX:
        raise PackError("too many copies in a mesh bundle")
    extended = any(any(key in row for key in EXTENDED_FIELDS) for row in copies)
    layout = EXTENDED_METADATA if extended else METADATA
    strings, offsets, records = bytearray(), {}, []
    for row in copies:
        metadata = []
        values = [row[key] for key in METADATA_FIELDS[:-1]] + [json.dumps(row["match"], sort_keys=True)]
        if extended:
            values.append(json.dumps({key: row[key] for key in EXTENDED_FIELDS if key in row}, sort_keys=True))
        for value in values:
            if "\0" in value:
                raise PackError("mesh bundle metadata contains NUL")
            if value not in offsets:
                offsets[value] = len(strings)
                strings.extend(value.encode("utf-8") + b"\0")
            metadata.append(offsets[value])
        records.append(NAME.pack(field(row["name"], "copy")) +
                       TRANSFORM.pack(*[v for axis in row["matrix"] for v in axis], *row["position"]) +
                       RENDERER.pack(row["colour_set"], field(row["mesh"], "mesh")) +
                       encode_fars(row.get("fars", ())) +
                       layout.pack(*metadata))
    data = b"".join(records)
    version = EXTENDED_VERSION if extended else VERSION
    result = HEADER.pack(version, 0, len(copies), HEADER.size + len(data), len(strings)) + data + strings
    decode_manifest(result)
    return result


def valid_points(points, dimensions, minimum=TRANSFORM_AXES):
    """An opening rim loop or its supporting source vertices."""
    return (isinstance(points, list) and len(points) >= minimum and
            all(isinstance(point, list) and len(point) == dimensions and
                all(type(value) in (int, float) and math.isfinite(value) for value in point) for point in points))


def opening_records(row):
    """The openings carried by one draw, including single-opening bundles."""
    return row.get(OPENINGS, (row,) if OPENING_RIM in row else ())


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
        if not valid_points(corners, TRANSFORM_AXES, minimum=0):
            raise PackError("mesh bundle opening corners are invalid")
    for key in (*SOURCE_ID_FIELDS, "front_triangles"):
        ids = row.get(key, [])
        if not isinstance(ids, list) or any(type(index) is not int or index < 0 for index in ids):
            raise PackError("mesh bundle source ids must be nonnegative integers")


def validate_openings(records, *, fit_only=False):
    """Check both forms of opening metadata, including legacy cards without a choice."""
    if not isinstance(records, list) or not records:
        raise PackError("mesh bundle opening records are invalid")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise PackError("mesh bundle opening record is invalid")
        keys = set(record) - {"choice", "corners"}
        card = "source_triangles" in keys
        expected = set(OPENING_FIELDS) if card else {OPENING_RIM}
        if card:
            keys.discard("front_triangles")
        if keys != expected or (fit_only and card):
            raise PackError("mesh bundle opening fields are invalid")
        if "choice" in record:
            choice = record["choice"]
            if not isinstance(choice, dict) or choice.get("card") is not card:
                raise PackError("mesh bundle opening choice is invalid")
        try:
            validate_source_metadata(record)
        except PackError as error:
            raise PackError(f"opening {index}: {error}") from error


def decode_manifest(data):
    if len(data) < HEADER.size:
        raise PackError("mesh bundle manifest header is truncated")
    version, reserved, count, at, size = HEADER.unpack_from(data)
    if version not in (VERSION, EXTENDED_VERSION):
        raise PackError("unknown mesh bundle manifest version")
    layout = EXTENDED_METADATA if version == EXTENDED_VERSION else METADATA
    stride = NAME.size + TRANSFORM.size + RENDERER.size + FAR_BYTES + layout.size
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
        fars = decode_fars(data[offset:offset + FAR_BYTES])
        offset += FAR_BYTES
        if name in names or not all(map(math.isfinite, transform)):
            raise PackError("mesh bundle copy row is invalid")
        names.add(name)
        row = dict(name=name, mesh=text_at(mesh, "mesh"), colour_set=colour_set, fars=fars,
                   matrix=[list(transform[i:i + TRANSFORM_AXES])
                           for i in range(0, TRANSFORM_AXES ** 2, TRANSFORM_AXES)],
                   position=list(transform[TRANSFORM_AXES ** 2:]))
        values = []
        for start in layout.unpack_from(data, offset):
            end = strings.find(b"\0", start)
            if start >= len(strings) or end < 0 or (start and strings[start - 1]):
                raise PackError("mesh bundle metadata string is invalid")
            values.append(strings[start:end].decode("utf-8"))
        if version == EXTENDED_VERSION:
            extra = json.loads(values.pop())
            if not isinstance(extra, dict) or set(extra) - set(EXTENDED_FIELDS):
                raise PackError("mesh bundle extended metadata is invalid")
            validate_source_metadata(extra)
            if OPENINGS in extra:
                records = extra[OPENINGS]
                if set(extra) != {OPENINGS}:
                    raise PackError("mesh bundle opening records are invalid")
                validate_openings(records)
            row.update(extra)
        values[-1] = json.loads(values[-1])
        row.update(zip(METADATA_FIELDS, values, strict=True))
        copies.append(row)
    return copies


def encode(entries, copies, *, rims=None):
    products = [*entries, (MANIFEST, MANIFEST_TYPE, encode_manifest(copies))]
    if rims is None:
        rims = getattr(copies, "rims", ())
    if rims:
        products.append((RIMS, RIMS_TYPE, json.dumps(rims, sort_keys=True).encode()))
    return build_pack(sorted(products))


def decode(data, *, rest_only=False):
    """Decode the bundle. A levels rebuild taking copies from its start only validates the fit's rest."""
    entries = parse_pack(data)
    if MANIFEST not in entries:
        raise PackError("mesh bundle has no manifest")
    kind, manifest = entries.pop(MANIFEST)
    if kind != MANIFEST_TYPE:
        raise PackError("mesh bundle manifest has the wrong type")
    copies = decode_manifest(manifest)
    if RIMS in entries and entries[RIMS][0] == RIMS_TYPE:
        class Copies(list):
            """Keep non-drawing opening metadata beside the draw rows across bundle rewrites."""

        copies = Copies(copies)
        copies.rims = json.loads(entries.pop(RIMS)[1])
        validate_openings(copies.rims, fit_only=True)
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
        far_meshes = copy_far_meshes([row])
        for mesh_id in far_meshes | {row["mesh"]}:
            mesh = entries.get(mesh_id)
            colours = entries.get(lcol_asset.name_for_mesh(mesh_id))
            if mesh is None or mesh[0] != mesh_asset.TYPE or colours is None or colours[0] != lcol_asset.TYPE:
                raise PackError("mesh bundle copy needs an LMSH and LCOL")
            lcol_asset.validate_mesh(colours[1], mesh[1], row["colour_set"] if mesh_id == row["mesh"] else 0)
            if mesh_id in far_meshes:
                if (lcol_asset.HEADER.unpack_from(colours[1])[2] != 1
                        or entries.get(luvs_layout.name_for_mesh(mesh_id), (None,))[0] != texture_asset.UVS_TYPE
                        or lod_asset.name_for_mesh(mesh_id) in entries):
                    raise PackError("mesh bundle far mesh needs one colour set, LUVS and no geometry levels")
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
    shapes = {row["mesh"] for row in copies} | copy_far_meshes(copies)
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


def rest_asset_names(entries, parts):
    """Map each rest entry to its part id and sibling suffix."""
    parts = set(parts)
    names = {}
    suffixes = {lcol_asset.TYPE: lcol_asset.NAME_SUFFIX, lod_asset.TYPE: lod_asset.NAME_SUFFIX,
                morph_asset.TYPE: morph_asset.NAME_SUFFIX, curve_format.TYPE: curve_format.NAME_SUFFIX,
                mesh_asset.TYPE: ""}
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

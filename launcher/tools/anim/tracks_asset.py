"""The animation tracks pack entry (TRCK): one glTF animation, baked from the
NAME.anim.toml beside its source, and read back. The one writer of the entry,
and its reader on the host; main/anim/anim_tracks.c is the firmware's.

A NAME.anim.toml names its source, a .glb, .fbx or .keys.toml in its
own folder, and the animation in it; the pack id is NAME. The keys are in
docs/render/animation/Animation-Tracks.md, the entry's layout in docs/assets/formats/TRCK.md.

Each curve is stored in its target field's units (a camera's yfov
becomes `half_fov_short_tan`), and a channel that never changes
collapses to one key. Standard library only.
"""

from bisect import bisect_right
from ctypes import c_uint32
import math
import pathlib
import re
import statistics
import struct
from build.c_enum import ASSET_TAG_WIDTH, read_define, tag_text, tag_value
from build.math_constants import integer_defines
from build.name_hash import name_hash, NONE
import sys
import tomllib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from gltf import gltf_read  # noqa: E402
from r3d import gltf_skin  # noqa: E402
from anim.clip_name import SUFFIX, clip_id  # noqa: E402
from anim import scene_fields  # noqa: E402
from anim.scene_fields import (CAMERA, TRANSFORM, VALUE_FLOAT, VALUE_VEC2, VALUE_VEC3, VALUE_QUAT, VALUE_COLOUR, VALUE_NAME,
                               WIDTHS)  # noqa: E402

OWNER = pathlib.Path(__file__).resolve().parents[2] / "main/anim/anim_tracks_format.h"
TYPE = tag_text(read_define(OWNER, "ANIM_TRACKS_ASSET")).encode("ascii")
VERSION = read_define(OWNER, "ANIM_TRACKS_VERSION")
HEADER = struct.Struct("<HHIIIBxH")
ROW = struct.Struct("<HHIIIIIHBB")
BINDING_OWNER = pathlib.Path(__file__).resolve().parents[2] / "main/anim/anim_binding.h"
PLAYHEAD_OWNER = scene_fields.MAIN / "anim/playback/anim_playhead.h"
TARGET_SELF = read_define(BINDING_OWNER, "ANIM_TARGET_SELF")
HEADER_SIZE, ROW_SIZE, AT_VERSION, AT_ROOT, AT_PAD, HEADER_PAD_SIZE, AT_GROUND, GROUND_PER_M = [
    read_define(OWNER, "ANIM_TRACKS_" + name)
    for name in ("HEADER_SIZE", "ROW_SIZE", "AT_VERSION", "AT_ROOT", "AT_PAD", "HEADER_PAD_SIZE", "AT_GROUND",
                 "GROUND_PER_M")]
ROW_PATH, ROW_FIELD, ROW_COMPONENT, ROW_PATH_HASH, ROW_FIELD_HASH, ROW_TIMES, ROW_VALUES, ROW_KEYS, ROW_TYPE, ROW_INTERP = [
    read_define(OWNER, "ANIM_TRACKS_ROW_" + name)
    for name in ("PATH", "FIELD", "COMPONENT", "PATH_HASH", "FIELD_HASH", "TIMES", "VALUES", "KEYS", "TYPE", "INTERP")]
ALIGNMENT, CUBIC_RUNS = [read_define(OWNER, "ANIM_TRACKS_" + name) for name in ("ALIGNMENT", "CUBIC_RUNS")]
STRING_MAX = read_define(OWNER, "ANIM_BINDING_STRING_MAX")
STRINGS_MAX, COUNT_MAX, GROUND_MAX = 65535, 65535, 65535
DURATION_EXTRA = "autana_duration_ms"
MS_PER_S = read_define(scene_fields.MAIN.parent / "packages/math/include/math/scalar/units.h", "MATH_MS_PER_S")
F32 = struct.Struct("<f")
CLIP_FIELD, SPEED_FIELD, BLEND_FIELD = "clip", "speed", "blend_ms"
assert {field for component, field in scene_fields.discover(scene_fields.ANIMATOR_HEADER.parent)
        if component == scene_fields.ANIMATOR} == {
    CLIP_FIELD, SPEED_FIELD, BLEND_FIELD}
TIME_LIMITS = integer_defines((OWNER.read_text(encoding="utf-8"), PLAYHEAD_OWNER.read_text(encoding="utf-8"),
                               f"#define UINT32_MAX {c_uint32(-1).value}"))
DURATION_MAX = TIME_LIMITS["ANIM_TRACKS_DURATION_MAX"]
PLAYHEAD_SPEED_MAX = TIME_LIMITS["ANIM_PLAYHEAD_SPEED_MAX"]
# Poses a second the ground speed is measured at: fine enough that a stance's
# slide reads as a straight line between samples.
GROUND_SAMPLES_PER_S = 120
ROOT_SCENE, ROOT_SKELETON = [read_define(OWNER, "ANIM_ROOT_" + name) for name in ("SCENE", "SKELETON")]
YFOV_FIELD = "half_fov_short_tan"
FIELDS = {path: field for field, path in scene_fields.TRANSFORM_FIELDS.items()}
SCENE_FIELD_POINTER = re.compile(r"/nodes/([0-9]+)/extensions/" + scene_fields.SCENE_FIELDS_EXTENSION
                                 + rf"/([^/]{{{ASSET_TAG_WIDTH}}})/([^/]+)")
assert AT_PAD + HEADER_PAD_SIZE == AT_GROUND and HEADER.size == HEADER_SIZE == AT_GROUND + struct.calcsize("<H")
assert ROW.size == ROW_SIZE == ROW_INTERP + struct.calcsize("<B")
# glTF's interpolation names, in anim_interp_t's order.
INTERPOLATIONS = ("STEP", "LINEAR", "CUBICSPLINE")
SOURCE_SUFFIXES = (*gltf_read.ASSET_SUFFIXES, gltf_read.KEYS_SUFFIX)
SOURCE = re.compile(r"[^/\\:]+(?:%s)" % "|".join(re.escape(s) for s in SOURCE_SUFFIXES), re.I)  # a file name: no folder, drive or path separator of either system


def bake_inputs():
    """The entry tag adds to the literal format defines keyed by the bake."""
    return TYPE.decode("ascii")


class TracksError(ValueError):
    """An animation that cannot be baked, or bytes that are not the entry."""


def object_name(document, collection, index):
    items = document.get(collection, [])
    if index >= len(items):
        raise TracksError("a pointer names /%s/%d, which the file does not have" % (collection, index))
    return items[index].get("name") or "%s%d" % (collection, index)


def channel_binding(document, channel, joint_paths=None):
    pointer = channel["pointer"]
    if pointer:
        scene_field = SCENE_FIELD_POINTER.fullmatch(pointer)
        if scene_field and scene_field[2].isascii():
            node, tag, field = scene_field.groups()
            component = tag_value(tag)
            binding = scene_fields.fields().get((component, field))
            if binding is None:
                raise TracksError("channel %s: unknown scene component or field" % pointer)
            value_type, _ = binding
            return object_name(document, "nodes", int(node)), component, field, value_type, None
        match = re.fullmatch(r"/cameras/(\d+)/perspective/yfov", pointer)
        if not match:
            raise TracksError("channel %s: unsupported animation pointer" % pointer)
        camera = int(match.group(1))
        holders = [i for i, node in enumerate(document.get("nodes", [])) if node.get("camera") == camera]
        if camera >= len(document.get("cameras", [])) or len(holders) != 1:
            raise TracksError("channel %s: needs one node holding the camera" % pointer)
        binding = scene_fields.fields().get((CAMERA, YFOV_FIELD))
        if binding is None or binding[0] != VALUE_FLOAT:
            raise TracksError(f"channel {pointer}: requires scalar camera field {YFOV_FIELD}")
        return object_name(document, "nodes", holders[0]), CAMERA, YFOV_FIELD, binding[0], camera
    node, path = channel["node"], channel["path"]
    if path not in FIELDS or node is None:
        raise TracksError("channel node %s/%s: unsupported target" % (node, path))
    field = FIELDS[path]
    value_type, _ = scene_fields.fields()[TRANSFORM, field]
    return (joint_paths[node] if joint_paths else object_name(document, "nodes", node)), TRANSFORM, field, value_type, None


def channel_name(document, channel):
    path, component, field, _, _ = channel_binding(document, channel)
    return binding_name(path, component, field)


def binding_name(path, component, field):
    return "%s:%s.%s" % (path, tag_text(component), field)


def check_curve(name, channel):
    times, values = channel["times"], channel["values"]
    keys = len(times)
    per_key = 3 if channel["interpolation"] == "CUBICSPLINE" else 1
    if channel["interpolation"] not in INTERPOLATIONS:
        raise TracksError("%s: interpolation %s is not STEP, LINEAR or CUBICSPLINE" % (name, channel["interpolation"]))
    if keys < 1 or keys > 0xFFFF or len(values) != per_key * keys:
        raise TracksError("%s: %d times but %d values" % (name, keys, len(values)))
    if any(b <= a for a, b in zip(times, times[1:])):
        raise TracksError("%s: key times are not strictly increasing" % name)
    if not 1 <= len(values[0]) <= max(WIDTHS):
        raise TracksError("%s: a value of %d components; tracks hold 1 to %d" % (name, len(values[0]), max(WIDTHS)))
    if any(len(v) != len(values[0]) for v in values):
        raise TracksError("%s: inconsistent value widths" % name)
    if not all(math.isfinite(x) for x in times + [x for row in values for x in row]):
        raise TracksError("%s: a key holds a value that is not finite" % name)


def check(name, channel):
    check_curve(name, channel)
    if channel["path"] == "rotation" and len(channel["values"][0]) != WIDTHS[VALUE_QUAT]:
        raise TracksError("%s: a rotation is a quaternion" % name)


def check_name_values(name, values, interpolation):
    """Check the encoded rows of a NAME curve."""
    if interpolation != "STEP":
        raise TracksError(f"{name}: name values require step interpolation")
    for row in values:
        scene_fields.decode_name(row)


def collapse_constant(channel):
    """One key for a channel that never changes (cubic: with no slope)."""
    values = channel["values"]
    if channel["interpolation"] == "CUBICSPLINE":
        held = all(v == values[1] for v in values[1::3]) and all(
            not any(t) for i, t in enumerate(values) if i % 3 != 1)
        keep = [values[0], values[1], values[2]]
    else:
        held = all(v == values[0] for v in values)
        keep = [values[0]]
    if not held:
        return channel
    return dict(channel, times=channel["times"][:1], values=keep)


def ground_mm_s(document, channels, joints):
    """The ground speed a skeleton clip shows at playback 1, in the field's units:
    the median speed at which the planted foot (the lowest joint with no joint
    child) slides horizontally against the root joints (their mean), sampled
    GROUND_SAMPLES_PER_S times a second; 0 for a clip of one instant. Model
    units are metres and +y is up."""
    nodes = document["nodes"]
    parents = gltf_skin.node_parents(nodes)
    rest = [gltf_skin.node_trs(node) for node in nodes]
    skin = set(joints)
    feet = [j for j in joints if not skin.intersection(nodes[j].get("children", []))]
    roots = [j for j in joints if parents[j] not in skin]
    driven = [c for c in channels if c["node"] is not None and c["path"] in FIELDS]

    def place(seconds):
        pose = list(rest)
        for c in driven:
            value = gltf_read.sample_keys(c["times"], c["values"], seconds, c["interpolation"], c["path"] == "rotation")
            pose[c["node"]] = dict(pose[c["node"]], **{c["path"]: value})
        world = gltf_skin.world_matrices(parents, pose)
        at = {j: gltf_skin.transform_point(world[j], (0.0, 0.0, 0.0)) for j in feet + roots}
        root = [sum(at[j][axis] for j in roots) / len(roots) for axis in range(3)]
        return {j: (at[j][0] - root[0], at[j][1], at[j][2] - root[2]) for j in feet}

    duration = gltf_read.animation_duration(channels)
    if duration <= 0:
        return 0
    steps = max(1, round(duration * GROUND_SAMPLES_PER_S))
    poses = [place(duration * k / steps) for k in range(steps + 1)]
    speeds = []
    for was, now in zip(poses, poses[1:]):
        foot = min(feet, key=lambda j: was[j][1])
        speeds.append(math.hypot(now[foot][0] - was[foot][0], now[foot][2] - was[foot][2]) * steps / duration)
    return round(statistics.median(speeds) * GROUND_PER_M)


def clip_tracks(document, binary, animation):
    """Bindings, duration, root and ground speed (ground_mm_s()) of a glTF
    clip, each binding in its target field's units; a clip that drives no
    skeleton shows no ground speed."""
    try:
        channels = gltf_read.read_animation(document, binary, animation)
        if not channels:
            raise TracksError("no channels")
        driven = {c["node"] for c in channels}
        joint_paths = None
        for skin in document.get("skins", []):
            if driven <= set(skin["joints"]):
                joint_paths = gltf_read.skin_joint_paths(document, skin)
                joints = skin["joints"]
                break
        tracks = []
        fields = scene_fields.fields()
        duration_ms = seconds_to_ms(gltf_read.animation_duration(channels))
        extras = animation.get("extras")
        if isinstance(extras, dict) and DURATION_EXTRA in extras:
            end = extras[DURATION_EXTRA]
            if type(end) is not int or not duration_ms <= end <= DURATION_MAX:
                raise TracksError("invalid authored duration")
            duration_ms = end
        for channel in channels:
            path, component, field, value_type, camera = channel_binding(document, channel, joint_paths)
            name = binding_name(path, component, field)
            for label in (path, field):
                raw = label.encode("utf-8")
                if not raw or len(raw) > STRING_MAX or b"\0" in raw:
                    raise TracksError("channel %s: invalid name %r" % (name, label))
            check(name, channel)
            if len(channel["values"][0]) != WIDTHS[value_type]:
                raise TracksError("%s: values do not match binding type" % name)
            if camera is not None:
                aspect = document["cameras"][camera]["perspective"].get("aspectRatio", 1.0)
                channel = dict(channel, values=gltf_read.camera_half_fov_short_tan_curve(
                    channel["values"], channel["interpolation"], aspect))
            _, step_only = fields[component, field]
            if step_only and channel["interpolation"] != "STEP":
                raise TracksError(f"{name}: field requires step interpolation")
            if value_type == VALUE_NAME:
                check_name_values(name, channel["values"], channel["interpolation"])
            if not step_only:
                channel = collapse_constant(channel)
            tracks.append({"path": path, "component": component, "field": field, "type": value_type,
                           "name": name, "times": list(channel["times"]), "values": list(channel["values"]),
                           "interpolation": channel["interpolation"], "quaternion": value_type == VALUE_QUAT})
        check_block_timing({(t["path"], t["field"]): (t["name"], t["times"], t["values"])
                            for t in tracks if t["component"] == scene_fields.ANIMATOR}, duration_ms)
        if joint_paths:
            return tracks, duration_ms, ROOT_SKELETON, ground_mm_s(
                document, channels, joints)
        return tracks, duration_ms, ROOT_SCENE, 0
    except (ValueError, OverflowError) as error:
        raise TracksError("clip %r: %s" % (animation.get("name", ""), error)) from error


def seconds_to_ms(seconds):
    """Round glTF float seconds with the same float32 product and ties as C roundf."""
    seconds, = F32.unpack(F32.pack(seconds))
    milliseconds, = F32.unpack(F32.pack(seconds * MS_PER_S))
    return math.floor(milliseconds + 0.5) if milliseconds >= 0 else math.ceil(milliseconds - 0.5)


def check_block_timing(curves, end):
    """Validate animator curves on the integer millisecond clock."""
    rounded = {}
    for (path, field), (name, times, values) in curves.items():
        key_ms = []
        for i, time in enumerate(times):
            ms = seconds_to_ms(time)
            if time < 0 or ms > end:
                raise TracksError(f"{name} key {i}: key is outside the duration")
            if field != BLEND_FIELD and key_ms and ms == key_ms[-1]:
                raise TracksError(f"{name} key {i}: two keys share a millisecond")
            if field == CLIP_FIELD and ms == end:
                raise TracksError(f"{name} key {i}: block must start before the duration")
            key_ms.append(ms)
        rounded[path, field] = name, key_ms, values
    for (path, field), (name, starts, _) in rounded.items():
        if field != CLIP_FIELD:
            continue
        blend_name, blend_times, blends = rounded.get((path, BLEND_FIELD), (name, (), ()))
        for i, start in enumerate(starts):
            key = bisect_right(blend_times, start) - 1
            blend = int(F32.unpack(F32.pack(blends[key][0]))[0]) if key >= 0 else 0
            if i == 0 and blend != 0:
                raise TracksError(f"{blend_name} key {key}: the first block cannot have a blend")
            if start + blend > end:
                raise TracksError(f"{blend_name} key {key}: blend ends past the duration")


def find_animation(document, name, where):
    found = [a for a in document.get("animations", []) if a.get("name") == name]
    if not found:
        raise TracksError("no animation named %r in %s" % (name, where))
    return found[0]


def encode(tracks, duration_ms, root=ROOT_SCENE, ground=0):
    """TRCK bytes for bindings from clip_tracks(), with its ground speed in
    the field's units."""
    strings, offsets, bindings = bytearray(), {}, set()
    hashes = {"path": {}, "field": {}}
    binding_hashes = []
    for track in tracks:
        binding = (track["path"], track["component"], track["field"])
        if binding in bindings:
            raise TracksError("two bindings are named %r" % track["name"])
        bindings.add(binding)
        track_hashes = {}
        for part in hashes:
            name = track[part]
            hashed = name_hash(name)
            track_hashes[part] = hashed
            if hashed == NONE:
                raise TracksError("binding %r: %s %r hashes to NONE" % (track["name"], part, name))
            previous = hashes[part].setdefault(hashed, name)
            if previous != name:
                raise TracksError("%s hash collision: %r and %r" % (part, previous, name))
            raw = name.encode("utf-8")
            if not raw or len(raw) > STRING_MAX or b"\0" in raw:
                raise TracksError("binding %r: name %r exceeds %d bytes or contains NUL" % (track["name"], name, STRING_MAX))
            if name not in offsets:
                offsets[name] = len(strings)
                strings += raw + b"\0"
        binding_hashes.append(track_hashes)
    if len(strings) > STRINGS_MAX:
        raise TracksError("string table exceeds %d bytes" % STRINGS_MAX)
    if len(tracks) > COUNT_MAX or not 0 <= duration_ms <= DURATION_MAX:
        raise TracksError("%d bindings over %d ms do not fit the entry" % (len(tracks), duration_ms))
    if root not in (ROOT_SCENE, ROOT_SKELETON):
        raise TracksError("unknown root")
    if not 0 <= ground <= GROUND_MAX:
        raise TracksError("ground speed %d does not fit the entry" % ground)
    strings_off = HEADER.size + ROW.size * len(tracks)
    padding = bytes(-(strings_off + len(strings)) % ALIGNMENT)
    offset = strings_off + len(strings) + len(padding)
    rows, data = [], bytearray()
    for track, track_hashes in zip(tracks, binding_hashes):
        check_curve(track["name"], track)
        if (track["component"], track["field"]) not in scene_fields.fields():
            raise TracksError("%s: unknown component or field" % track["name"])
        if track["type"] not in range(len(WIDTHS)):
            raise TracksError("%s: unknown value type" % track["name"])
        if any(len(v) != WIDTHS[track["type"]] for v in track["values"]):
            raise TracksError("%s: values do not match binding type" % track["name"])
        if track["type"] == VALUE_NAME:
            check_name_values(track["name"], track["values"], track["interpolation"])
        times = struct.pack("<%df" % len(track["times"]), *track["times"])
        flat = [x for row in track["values"] for x in row]
        values = struct.pack("<%df" % len(flat), *flat)
        rows.append(ROW.pack(offsets[track["path"]], offsets[track["field"]], track["component"],
                             track_hashes["path"], track_hashes["field"], offset, offset + len(times), len(track["times"]), track["type"],
                             INTERPOLATIONS.index(track["interpolation"])))
        data += times + values
        offset += len(times) + len(values)
    entry = HEADER.pack(VERSION, len(tracks), duration_ms, strings_off, len(strings), root, ground) + b"".join(rows) + strings + padding + data
    decode(entry)
    return bytes(entry)


def floats_at(entry, offset, count, table_end):
    if offset % ALIGNMENT or offset < table_end or offset + struct.calcsize("<f") * count > len(entry):
        raise TracksError("an array at %d of %d floats leaves the entry or is misaligned" % (offset, count))
    return list(struct.unpack_from("<%df" % count, entry, offset))


def decode(entry):
    """Validated bindings and duration of a TRCK entry."""
    if len(entry) < struct.calcsize("<H"):
        raise TracksError("shorter than a version")
    version = struct.unpack_from("<H", entry, AT_VERSION)[0]
    if version != VERSION:
        raise TracksError("version %d, this reads %d" % (version, VERSION))
    if len(entry) < HEADER.size:
        raise TracksError("shorter than a header")
    _, count, duration_ms, strings_off, strings_size, root, _ = HEADER.unpack_from(entry)
    table_end = HEADER.size + ROW.size * count
    strings_end = strings_off + strings_size
    if table_end > len(entry) or strings_off < table_end or strings_off % ALIGNMENT or strings_end > len(entry):
        raise TracksError("table leaves the entry or is misaligned")
    if root not in (ROOT_SCENE, ROOT_SKELETON) or any(entry[AT_PAD:AT_GROUND]):
        raise TracksError("unknown root or nonzero header padding")
    def string_at(offset):
        if offset >= strings_size:
            raise TracksError("string offset outside the table")
        end = entry.find(b"\0", strings_off + offset, strings_end)
        if end < 0:
            raise TracksError("unterminated string")
        return entry[strings_off + offset:end].decode("utf-8")
    tracks = []
    for index in range(count):
        row_off = HEADER.size + ROW.size * index
        path_off, field_off, component, path_hash, field_hash, times_at, values_at, keys, value_type, interp = ROW.unpack_from(entry, row_off)
        path, field = string_at(path_off), string_at(field_off)
        if path_hash == NONE or field_hash == NONE or path_hash != name_hash(path) or field_hash != name_hash(field):
            raise TracksError("binding %d: stored hashes do not match names or are NONE" % index)
        if keys == 0 or value_type >= len(WIDTHS) or interp >= len(INTERPOLATIONS) \
                or component == 0:
            raise TracksError("binding %d: unknown field value" % index)
        width = WIDTHS[value_type]
        per_key = CUBIC_RUNS if INTERPOLATIONS[interp] == "CUBICSPLINE" else 1
        times = floats_at(entry, times_at, keys, strings_end)
        values = floats_at(entry, values_at, per_key * keys * width, strings_end)
        if not all(math.isfinite(x) for x in times + values) or any(b <= a for a, b in zip(times, times[1:])):
            raise TracksError("binding %d: non-finite keys or times not increasing" % index)
        rows = [tuple(values[i:i + width]) for i in range(0, len(values), width)]
        if value_type == VALUE_NAME:
            check_name_values(binding_name(path, component, field), rows, INTERPOLATIONS[interp])
        tracks.append({"path": path, "field": field, "component": component, "type": value_type, "root": root,
                       "name": binding_name(path, component, field),
                       "times": times, "values": rows,
                       "interpolation": INTERPOLATIONS[interp], "quaternion": value_type == VALUE_QUAT})
    return tracks, duration_ms


def sample(track, seconds):
    """A decoded track at `seconds` by the Python sampler in gltf/gltf_read.py."""
    return gltf_read.sample_keys(track["times"], track["values"], seconds, track["interpolation"],
                                 track["quaternion"])


def load_source(path):
    """(the source's path, the animation's name) a .anim.toml names."""
    path = pathlib.Path(path)
    try:
        with open(path, "rb") as source:
            values = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise TracksError("%s: %s" % (path, error)) from error
    if set(values) != {"source", "animation"} or not all(isinstance(v, str) and v for v in values.values()):
        raise TracksError("%s: holds exactly source = \"x.glb\" (or .fbx, .keys.toml) and animation = \"<name>\"" % path)
    # Beside it, so whatever finds the .anim.toml finds its source too.
    if not SOURCE.fullmatch(values["source"]):
        raise TracksError("%s: source %r is not a .glb, .fbx or .keys.toml in the same folder" % (path, values["source"]))
    return path.parent / values["source"], values["animation"]


def bake(path, node=None):
    """The entry's bytes for a .anim.toml."""
    source, animation = load_source(path)
    try:
        document, binary = gltf_read.load_asset(source)
    except (OSError, ValueError) as error:
        raise TracksError("%s: source %s: %s" % (path, source, error)) from error
    tracks, duration_ms, root, ground = clip_tracks(document, binary, find_animation(document, animation, source))
    if node is not None:
        tracks = [dict(track, path=TARGET_SELF) for track in tracks if track["path"] == node]
        if not tracks or root != ROOT_SCENE:
            raise TracksError(f"{path}: camera node {node!r} has no property tracks")
    try:
        return encode(tracks, duration_ms, root, ground)
    except (ValueError, OverflowError) as error:
        raise TracksError("clip %r: %s" % (animation, error)) from error

"""Write and validate scene entries against the mapped SCNE reader."""

import math
import pathlib
import struct
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from asset.asset_pack import NAME_BYTES
from anim import scene_fields, tracks_asset
from build.c_header import read_define, read_version
from build.name_hash import NONE as HASH_NONE, name_hash
from r3d.import_settings import (ANIM_WRAPS, BINDING_MODES, CONSTRAINT_SOURCES_MAX, DIRECTOR_WRAP_NAMES,
                                 LIGHT_MODES, LOCAL_LIGHTS, WORLD_UP_OBJECT_TYPES, WORLD_UP_TYPES, SettingsError, color_fits,
                                 constraint_weight_fits, load_scene, rotation_matrix)
from r3d import skin_pack
from r3d.float32 import f32
from r3d.mesh_asset import checked_struct
from r3d.batch import copy_batches
from r3d.batch.copy_batches import FAR_VIEWS, FAR_CARDS, FAR_AXIAL, FARS_MAX
from r3d.scene_rows import (BACKDROP, CLIP, COLOUR_SET_OWN, NAME, RENDERER, TRANSFORM, TRANSFORM_AXES, U16_MAX,
                            SceneError, decode_transform, field, text_at)

OWNER = pathlib.Path(__file__).resolve().parents[2] / "main/scene/scene_format.h"
INTERNAL = OWNER.with_name("scene_internal.h")
ANIM_OWNER = OWNER.parents[1] / "anim/anim_track.h"
TYPE = b"SCNE"
TEXTURED = read_define(OWNER.with_name("scene_asset.h"), "SCENE_RENDERER_TEXTURED")
VERSION = read_version(OWNER, "SCENE_ASSET_VERSION")
DIRECTIONAL = read_define(OWNER, "SCENE_LIGHT_KIND_DIRECTIONAL")
LIGHT_KINDS = {"directional": DIRECTIONAL}
LIGHT_MODE_BYTES = {name: read_define(OWNER, "SCENE_LIGHT_MODE_" + name.upper()) for name in LIGHT_MODES}
DEFAULT_COLOR = read_define(INTERNAL, "SCENE_LIGHT_COLOR_DEFAULT")
AMBIENT_NONE = read_define(INTERNAL, "SCENE_AMBIENT_INTENSITY_NONE")
TONEMAP_NONE = read_define(INTERNAL, "SCENE_TONEMAP_WHITE_NONE")
DEFAULT_CLIP_NONE = read_define(OWNER, "SCENE_ASSET_DEFAULT_CLIP_NONE")
PARENT_ROOT = read_define(OWNER, "SCENE_ASSET_PARENT_ROOT")
FAR_NONE = read_define(OWNER, "SCENE_ASSET_FAR_NONE")
SCALE_TOLERANCE = read_define(OWNER.parents[2] / "packages/math/include/math/linear/transformf.h",
                              "TRANSFORMF_MATRIX_TOLERANCE")
WRAPS = {name: read_define(ANIM_OWNER, "ANIM_WRAP_" + name.upper()) for name in ANIM_WRAPS}
PARTS = ("names", "transforms", "renderers", "cameras", "lights", "skinned_renderers", "animators", "clips", "settings",
         "parents", "batches", "chunks", "places", "turns", "fars", "directors", "director_bindings",
         "position_constraints", "aim_constraints", "sources", "hinges")
ALIGN = 4
COUNTS_AT = read_define(OWNER, "SCENE_ASSET_AT_COUNTS")
OFFSETS_AT = read_define(OWNER, "SCENE_ASSET_AT_OFFSETS")
VERSION_FIELD = struct.Struct("<H")
COUNTS_END = COUNTS_AT + len(PARTS) * VERSION_FIELD.size
HEADER = struct.Struct(f"<{1 + len(PARTS)}H{OFFSETS_AT - COUNTS_END}x{len(PARTS)}I")
CAMERA = struct.Struct("<HHffI")
LIGHT = struct.Struct("<HBB4f")
SKINNED_RENDERER = struct.Struct(f"<HH{NAME_BYTES}s{NAME_BYTES}s{NAME_BYTES}s")
ANIMATOR = struct.Struct("<HHIHBB")
SETTINGS = struct.Struct("<5f")
PARENT = struct.Struct("<H")
BINDS = {name: read_define(OWNER, "SCENE_ASSET_BIND_" + name.upper())
         for name in BINDING_MODES}
WORLD_UP = {name: read_define(OWNER, "SCENE_ASSET_WORLD_UP_" + name.upper()) for name in WORLD_UP_TYPES}
WORLD_UP_OBJECT_NONE = read_define(OWNER, "SCENE_ASSET_WORLD_UP_OBJECT_NONE")
AIM_ROTATION_TOLERANCE = read_define(OWNER, "SCENE_ASSET_AIM_ROTATION_TOLERANCE")
HINGE_AXIS_TOLERANCE = read_define(OWNER, "SCENE_ASSET_HINGE_AXIS_TOLERANCE")


VECTOR = f"{TRANSFORM_AXES}f"
DIRECTOR_PLAY = read_define(OWNER, "SCENE_ASSET_DIRECTOR_PLAY")
DIRECTOR_WRAPS = {name: WRAPS[wrap] for name, wrap in DIRECTOR_WRAP_NAMES.items()}
DIRECTOR = checked_struct(
    OWNER, "SCENE_ASSET_DIRECTOR",
    (("ENTITY", "H"), ("BINDING_FIRST", "H"), ("BINDING_COUNT", "B"), ("WRAP", "B"), ("FLAGS", "B"),
     ("PAD", "B"), ("CLIP", f"{NAME_BYTES}s")), size_suffix="SIZE")
DIRECTOR_BINDING = checked_struct(OWNER, "SCENE_ASSET_DIRECTOR_BINDING",
                                  (("TRACK", "I"), ("ENTITY", "H"), ("PAD", "H")), size_suffix="SIZE")
POSITION_CONSTRAINT = checked_struct(
    OWNER, "SCENE_ASSET_POSITION_CONSTRAINT",
    (("ENTITY", "H"), ("BINDING_MODE", "B"), ("SOURCE_COUNT", "B"), ("SOURCE_FIRST", "H"), ("PAD", "H"),
     ("WEIGHT", "f"), ("TRANSLATION_OFFSET", VECTOR)), size_suffix="SIZE")
AIM_CONSTRAINT = checked_struct(
    OWNER, "SCENE_ASSET_AIM_CONSTRAINT",
    (("ENTITY", "H"), ("WORLD_UP_TYPE", "B"), ("SOURCE_COUNT", "B"), ("SOURCE_FIRST", "H"),
     ("WORLD_UP_OBJECT", "H"), ("WEIGHT", "f"), ("AIM_VECTOR", VECTOR), ("UP_VECTOR", VECTOR),
     ("WORLD_UP_VECTOR", VECTOR), ("ROTATION_OFFSET", f"{copy_batches.QUATERNION}f")), size_suffix="SIZE")
CONSTRAINT_SOURCE = checked_struct(OWNER, "SCENE_ASSET_CONSTRAINT_SOURCE", (("TARGET", "I"), ("WEIGHT", "f")),
                                  size_suffix="SIZE")
HINGE = checked_struct(OWNER, "SCENE_ASSET_HINGE",
                       (("ENTITY", "H"), ("PAD", "H"), ("AXIS", VECTOR), ("MIN", "f"), ("MAX", "f"), ("ANGLE", "f")),
                       size_suffix="SIZE")

ROWS = (NAME, TRANSFORM, RENDERER, CAMERA, LIGHT, SKINNED_RENDERER, ANIMATOR, CLIP, SETTINGS, PARENT,
        copy_batches.BATCH, copy_batches.CHUNK, copy_batches.PLACE, copy_batches.TURN, copy_batches.FAR,
        DIRECTOR, DIRECTOR_BINDING, POSITION_CONSTRAINT, AIM_CONSTRAINT, CONSTRAINT_SOURCE, HINGE)
# A batch's renderer row opens its mesh at this colour set; each copy names its own.
BATCH_COLOUR_SET = 0


def check_header(owner_size):
    if COUNTS_AT != VERSION_FIELD.size or OFFSETS_AT != COUNTS_END + (-COUNTS_END % ALIGN):
        raise SceneError(f"scene header counts or offsets differ from {OWNER}")
    if HEADER.size != owner_size:
        raise SceneError(f"scene header size {HEADER.size} differs from {owner_size} in {OWNER}")


check_header(read_define(OWNER, "SCENE_ASSET_HEADER_SIZE"))


def mesh_ids(scene):
    return [item.asset_name for item in scene.renderers]


def encode(scene, cache=None, offline=False):
    """Encode authored rows; resolve skin and skeleton ids through the pack's rig owner."""
    objects = scene.objects
    index = {obj.name: i for i, obj in enumerate(objects)}
    rows = {part: [] for part in PARTS}
    rows["names"] = name_rows(objects)
    rows["parents"] = [(parent_index(obj, index),) for obj in objects]
    drawn = {item.object.name for item in scene.renderers}
    placements = fold_parent_scales(objects, [parent for (parent,) in rows["parents"]], drawn)
    rows["transforms"] = [(*[x for row in matrix for x in row], *position) for matrix, position in placements]
    static_renderers = (item for item in scene.renderers if "skinned_renderer" not in item.object.components)
    renderer_index = {id(item): i for i, item in enumerate(static_renderers)}
    for item in scene.renderers:
        obj, mesh = item.object, item.asset_name
        entity = index[obj.name]
        if "skinned_renderer" in obj.components:
            skin, skeleton = skin_pack.rig_ids(mesh, item.settings, cache, offline)
            rows["skinned_renderers"].append((entity, 0, field(mesh, "mesh id"),
                field(skin, "skin id"), field(skeleton, "skeleton id")))
            continue
        flags = BACKDROP if getattr(item.renderer, "backdrop", False) else 0
        if getattr(item.renderer, "textured", False):
            flags |= TEXTURED
        if getattr(item.renderer, "copies", None):
            chunks, places, turns = copy_batches.pack(item.renderer.copies)
            levels = getattr(item.renderer, "fars", ())
            far_index = len(rows["fars"]) if levels else FAR_NONE
            for i, level in enumerate(levels):
                following = far_index + i + 1 if i + 1 < len(levels) else FAR_NONE
                rows["fars"].append((renderer_index[id(level["renderer"])], following, level["error"],
                                     level["kind"], level["views"], level["symmetric"], 0))
            rows["batches"].append((len(rows["renderers"]), len(places), len(rows["places"]), len(rows["chunks"]),
                                    far_index, 0))
            rows["renderers"].append((entity, BATCH_COLOUR_SET, flags, field(mesh, "mesh id")))
            rows["chunks"].extend(chunks)
            rows["places"].extend(places)
            rows["turns"].extend(turns)
        else:
            colour_set = getattr(item.renderer, "colour_set", None)
            rows["renderers"].append((entity, COLOUR_SET_OWN if colour_set is None else colour_set, flags,
                                      field(mesh, "mesh id")))
    for obj in objects:
        entity = index[obj.name]
        animator = obj.components.get("animator")
        director = obj.components.get("director")
        if director is not None:
            rows["directors"].append((entity, len(rows["director_bindings"]), len(director.bind),
                                     DIRECTOR_WRAPS[director.wrap], DIRECTOR_PLAY if director.play else 0,
                                     0, field(director.clip, "director clip")))
            rows["director_bindings"].extend((name_hash(role), index[target], 0)
                                             for role, target in director.bind.items())
        position = obj.components.get("position_constraint")
        if position is not None:
            count, first = append_constraint_sources(rows["sources"], position, index, f"{obj.name}.position_constraint")
            rows["position_constraints"].append((entity, BINDS[position.binding_mode], count, first, 0,
                                                 position.weight, *position.translation_offset))
        aim = obj.components.get("aim_constraint")
        if aim is not None:
            where = f"{obj.name}.aim_constraint"
            count, first = append_constraint_sources(rows["sources"], aim, index, where)
            up_object = WORLD_UP_OBJECT_NONE
            if aim.world_up_object is not None:
                if aim.world_up_object not in index:
                    raise SceneError(f"{where}.world_up_object: unknown object {aim.world_up_object!r}")
                up_object = index[aim.world_up_object]
            rotation = copy_batches.quaternion(rotation_matrix(aim.rotation_offset))
            rows["aim_constraints"].append((entity, WORLD_UP[aim.world_up_type], count, first, up_object,
                                            aim.weight, *aim.aim_vector, *aim.up_vector, *aim.world_up_vector, *rotation))
        hinge = obj.components.get("hinge")
        if hinge is not None:
            rows["hinges"].append((entity, 0, *hinge.axis, hinge.min, hinge.max, hinge.angle))
        # A point or spot light is baked only: its light is in the vertex colours and probes, not the light rows.
        components = obj.components
        light = components.get("light")
        if light is not None and light["type"] not in LOCAL_LIGHTS:
            if light["type"] not in LIGHT_KINDS:
                raise SceneError(f"unknown light kind {light['type']!r}")
            rows["lights"].append((entity, LIGHT_KINDS[light["type"]],
                                    LIGHT_MODE_BYTES[light["mode"]], *light["color"], light["intensity"]))
        lens = components.get("camera")
        if lens is not None:
            rows["cameras"].append((entity, 0, lens.half_fov_short_tan, lens.near_z, lens.background))
        if animator:
            clips = animator.clips
            default = DEFAULT_CLIP_NONE if animator.default_clip is None else clips.index(animator.default_clip)
            rows["animators"].append((entity, len(clips), len(rows["clips"]), default, WRAPS[animator.wrap], 0))
            rows["clips"].extend((field(clip, "clip id"),) for clip in clips)
    ambient = next((light for light in getattr(scene, "lights", []) if light["type"] == "ambient"), None)
    rows["settings"] = [(*(ambient["color"] if ambient else DEFAULT_COLOR),
                         ambient["intensity"] if ambient else AMBIENT_NONE,
                         TONEMAP_NONE if getattr(scene, "tonemap_white", None) is None else scene.tonemap_white)]
    counts = [len(rows[part]) for part in PARTS]
    if any(count > U16_MAX for count in counts) or len(objects) >= PARENT_ROOT:
        raise SceneError(f"a scene holds at most {U16_MAX} rows per part and {PARENT_ROOT - 1} entities")
    parts = []
    for part, row in zip(PARTS, ROWS):
        try:
            parts.append(b"".join(row.pack(*values) for values in rows[part]))
        except (OverflowError, struct.error) as error:
            raise SceneError(f"{part}: value does not fit its field") from error
    parts = [part + bytes(-len(part) % ALIGN) for part in parts]
    offsets, at = [], HEADER.size
    for part in parts:
        offsets.append(at)
        at += len(part)
    entry = HEADER.pack(VERSION, *counts, *offsets) + b"".join(parts)
    decode(entry)
    return entry


def append_constraint_sources(rows, constraint, index, where):
    first = len(rows)
    for source in constraint.sources:
        if source.target not in index:
            raise SceneError(f"{where}.sources.target: unknown object {source.target!r}")
        rows.append((name_hash(source.target), source.weight))
    return len(constraint.sources), first


def name_rows(objects):
    """Each entity's (name_hash, name); two names that share a hash, or one that hashes to NONE, are refused."""
    rows, seen = [], {}
    for obj in objects:
        hashed = name_hash(obj.name)
        if hashed == HASH_NONE:
            raise SceneError(f"entity {obj.name!r} hashes to NONE; rename it")
        if seen.setdefault(hashed, obj.name) != obj.name:
            raise SceneError(f"entities {seen[hashed]!r} and {obj.name!r} share a name hash; rename one")
        rows.append((hashed, field(obj.name, "entity")))
    return rows


def parent_index(obj, index):
    """The parent's entity index, PARENT_ROOT for none; a parent comes before its child."""
    parent = getattr(obj, "parent", None)
    if parent is None:
        return PARENT_ROOT
    if parent not in index or index[parent] >= index[obj.name]:
        raise SceneError(f"{obj.name}: parent {parent!r} must be an entity listed before it")
    for kind in ("camera", "light", "skinned_renderer"):
        if kind in obj.components:
            raise SceneError(f"{obj.name}: a {kind} has no parent yet")
    return index[parent]


def column_scales(matrix):
    return [math.sqrt(sum(matrix[r][c] ** 2 for r in range(3))) for c in range(3)]


def scale_is_even(scales):
    return max(scales) - min(scales) <= SCALE_TOLERANCE * max(abs(s) for s in scales)


def resolve_track(rows, director, path):
    """The target entity index of a track relative to a director's bindings."""
    role, *children = path.split("/")
    role = name_hash(role)
    first = director["binding_first"]
    bindings = rows["director_bindings"][first:first + director["binding_count"]]
    target = next((binding["entity"] for binding in bindings if binding["track"] == role), None)
    for child in children:
        if target is None or not child:
            return None
        target = next((index for index, row in enumerate(rows["entities"])
                       if row["parent"] == target and row["name"] == child), None)
    return target


def clip_owners(scene):
    """Each owner and the clip ids it can play."""
    for director in scene.get("directors", ()):
        yield director["entity"], director, (director["clip"],)
    for animator in scene["animators"]:
        first = animator["first_clip"]
        yield animator["entity"], None, scene["clips"][first:first + animator["clip_count"]]


def owned_tracks(scene, clips, owner, director, names):
    """Scene tracks and their resolved targets for one director or animator."""
    hashed = {row["name_hash"]: index for index, row in enumerate(scene["entities"])}
    for clip in names:
        for track in clips.get(clip, ()):
            if track["root"] != tracks_asset.ROOT_SCENE:
                continue
            path = track["path"]
            if director is not None:
                target = resolve_track(scene, director, path)
            else:
                target = owner if path == tracks_asset.TARGET_SELF else hashed.get(name_hash(path))
            yield clip, track, target


def constraint_claims(scene):
    """The transform fields owned by constraints and the paths they read."""
    parts = (("position_constraints", scene_fields.POSITION_CONSTRAINT, "position"),
             ("aim_constraints", scene_fields.AIM_CONSTRAINT, "rotation"))
    owners = {row["entity"] for part, _, _ in parts for row in scene[part]}
    hinged = {row["entity"] for row in scene["hinges"]}
    constrained = set()
    source_counts = {}
    protected = set()
    entities = scene["entities"]
    hashed = {row["name_hash"]: index for index, row in enumerate(entities)}
    for part, component, field in parts:
        for row in scene[part]:
            owner = row["entity"]
            if owner in hinged:
                raise SceneError(f"{entities[owner]['name']}: constraint owner has a hinge")
            source_counts[owner, component] = row["source_count"]
            first = row["source_first"]
            inputs = [entities[owner]["parent"]]
            inputs.extend(hashed[source["target"]] for source in scene["sources"][first:first + row["source_count"]])
            up = row.get("world_up_object", WORLD_UP_OBJECT_NONE)
            if up != WORLD_UP_OBJECT_NONE:
                inputs.append(up)
            for target in inputs:
                while target is not None and target not in protected:
                    if target in hinged:
                        raise SceneError(f"{entities[target]['name']}: constraint input has a hinge")
                    if target in owners:
                        raise SceneError(f"{entities[target]['name']}: constraint input is driven by a constraint")
                    protected.add(target)
                    target = entities[target]["parent"]
            constrained.add((owner, scene_fields.TRANSFORM, field))
    return constrained, owners | protected, source_counts, hinged


def key_stride(track):
    return tracks_asset.CUBIC_RUNS if track["interpolation"] == "CUBICSPLINE" else 1


def key_values(track):
    """The sampled key values, with cubic tangents skipped."""
    runs = key_stride(track)
    values = track["values"]
    return values[runs // 2::runs] if runs > 1 else values


def check_constraint_track(track, source_count, clip):
    fields = [field for component, field in scene_fields.fields() if component == track["component"]]
    if track["field"] not in fields[:scene_fields.CONSTRAINT_FIRST_SOURCE_FIELD + source_count]:
        raise SceneError(f"clip {clip}: {track['name']} has no such constraint source")
    if any(not constraint_weight_fits(value[0]) for value in key_values(track)):
        raise SceneError(f"clip {clip}: {track['name']} has a weight key outside the allowed range")


def scene_anim_targets(scene, component_parts):
    """The animation components attached to each entity row."""
    targets = [{scene_fields.TRANSFORM, scene_fields.ENTITY} for _ in scene["entities"]]
    for component, parts in component_parts.items():
        rows = set.intersection(*({row["entity"] for row in scene[part]} for part in parts))
        for row in rows:
            targets[row].add(component)
    return targets


def check_writers(scene, clips, durations):
    """Refuse competing writers and invalid constraint tracks."""
    constrained, protected, source_counts, hinged = constraint_claims(scene)
    hinge_fields = {(row, scene_fields.TRANSFORM, field) for row in hinged for field in ("position", "rotation")}
    claimed = set()
    component_parts = {
        scene_fields.CAMERA: ("cameras",),
        scene_fields.ANIMATOR: ("skinned_renderers", "animators"),
        scene_fields.POSITION_CONSTRAINT: ("position_constraints",),
        scene_fields.AIM_CONSTRAINT: ("aim_constraints",),
        scene_fields.HINGE: ("hinges",),
    }
    targets = scene_anim_targets(scene, component_parts)
    fields = scene_fields.fields()
    animator_clips = {entity: {name_hash(name) for name in names}
                      for entity, director, names in clip_owners(scene)
                      if director is None and scene_fields.ANIMATOR in targets[entity]}
    for owner, director, names in clip_owners(scene):
        if director is None and owner in animator_clips:
            continue
        owned = set()
        block_curves = {}
        for clip, track, target in owned_tracks(scene, clips, owner, director, names):
            if target is None:
                raise SceneError(f"clip {clip}: unresolved track {track['path']!r}")
            component = track["component"]
            if component in scene_fields.DIRECTOR_ONLY and director is None:
                raise SceneError(f"clip {clip}: {track['name']} needs a director")
            name = track["field"]
            value_type, step_only = fields.get((component, name), (None, False))
            if track["type"] != value_type:
                raise SceneError(f"clip {clip}: {track['name']} has an invalid field or value type")
            if step_only and track["interpolation"] != "STEP":
                raise SceneError(f"clip {clip}: {track['name']} requires step interpolation")
            if component not in targets[target]:
                parts = " and ".join(part.removesuffix("s") for part in component_parts[component])
                raise SceneError(f"clip {clip}: {track['name']} needs a target with {parts}")
            if component == scene_fields.ANIMATOR and name == tracks_asset.CLIP_FIELD:
                for value in track["values"]:
                    selected = scene_fields.decode_name(value)
                    if selected not in animator_clips[target]:
                        entity = scene["entities"][target]["name"]
                        raise SceneError(f"clip {clip}: {track['name']} [{selected:08x}] is absent from {entity}'s clips")
            field = (target, component, name)
            if field in hinge_fields:
                raise SceneError(f"clip {clip}: {track['name']} is written by a hinge")
            if field in constrained:
                raise SceneError(f"clip {clip}: {track['name']} is written by a constraint")
            if director is None and component == scene_fields.TRANSFORM and target in protected:
                raise SceneError(f"clip {clip}: {track['name']} writes a constraint input")
            if (target, component) in source_counts:
                check_constraint_track(track, source_counts[target, component], clip)
            if field in claimed or (director is not None and field in owned):
                raise SceneError(f"clip {clip}: multiple writers for {scene['entities'][target]['name']}.{track['field']}")
            if component in scene_fields.BLOCK_SAMPLED:
                curves = block_curves.setdefault((clip, component), {})
                curves[track["path"], name] = (track["name"], track["times"], track["values"])
            owned.add(field)
        for (clip, _), curves in block_curves.items():
            try:
                tracks_asset.check_block_timing(curves, min(durations[clip], tracks_asset.DURATION_MAX - 1))
            except tracks_asset.TracksError as error:
                raise SceneError(f"clip {clip}: {error}") from error
        claimed.update(owned)


def check_clip_scales(scene, clips):
    """Refuse uneven parent scale curves that would shear turned children."""
    entities = scene["entities"]
    parents = {row["parent"] for row in entities if row["parent"] is not None}
    for owner, director, names in clip_owners(scene):
        for clip, track, target in owned_tracks(scene, clips, owner, director, names):
            if track["component"] != tracks_asset.TRANSFORM or track["field"] != "scale":
                continue
            if target not in parents:
                continue
            target = entities[target]["name"]
            runs = key_stride(track)
            for index, value in enumerate(track["values"]):
                if not scale_is_even(value):
                    time = track["times"][index // runs]
                    raise SceneError(f"clip {clip}: entity {target}: scale is not even at {time:g}s")


def fold_parent_scales(objects, parents, drawn):
    """Each object's (matrix, position), with a parent's uneven scale moved down into its children.

    A parent keeps an even scale so every world below it is exact; the device refuses one that does not.
    Folding scale S out of a parent and into each child (S x matrix, S x position) draws the same, while
    each child stays rotation times scale. A parent that draws, or a child the fold would shear, is refused.
    """
    placements = [([list(row) for row in obj.matrix], list(obj.position)) for obj in objects]
    has_children = {parent for parent in parents if parent != PARENT_ROOT}
    for entity, obj in enumerate(objects):
        matrix, _ = placements[entity]
        scales = column_scales(matrix)
        if entity not in has_children or scale_is_even(scales):
            continue
        if obj.name in drawn:
            raise SceneError(f"{obj.name}: a parent that draws needs an even scale, the same on every axis")
        placements[entity] = ([[matrix[r][c] / scales[c] for c in range(3)] for r in range(3)], placements[entity][1])
        for child, parent in enumerate(parents):
            if parent != entity:
                continue
            child_matrix, child_position = placements[child]
            child_matrix = [[scales[r] * child_matrix[r][c] for c in range(3)] for r in range(3)]
            columns = [[child_matrix[r][c] for r in range(3)] for c in range(3)]
            lengths = column_scales(child_matrix)
            for a, b in ((0, 1), (0, 2), (1, 2)):
                if abs(sum(x * y for x, y in zip(columns[a], columns[b]))) > SCALE_TOLERANCE * lengths[a] * lengths[b]:
                    raise SceneError(f"{obj.name}: its uneven scale would shear its turned child "
                                     f"{objects[child].name}; scale the child's mesh instead")
            placements[child] = (child_matrix, [scales[r] * child_position[r] for r in range(3)])
    return placements


def bake(path, cache=None, offline=False):
    try:
        return encode(load_scene(path), cache, offline)
    except (SettingsError, OSError) as error:
        raise SceneError(f"{path}: {error}") from error


def section(entry, offset, count, row, table_end, what):
    if offset % ALIGN or offset < table_end or offset + count * row.size > len(entry):
        raise SceneError(f"the {what} leave the entry or are misaligned")
    return [row.unpack_from(entry, offset + i * row.size) for i in range(count)]


def nonnegative(value):
    return math.isfinite(value) and value >= 0


def decode(entry, *, colour_set_counts=None):
    """Read SCNE, with optional mesh-id to LCOL set counts from the containing pack."""
    if len(entry) >= VERSION_FIELD.size:
        version, = VERSION_FIELD.unpack_from(entry)
        if version != VERSION:
            raise SceneError(f"version {version}, this reads {VERSION}")
    if len(entry) < HEADER.size:
        raise SceneError("shorter than a header")
    if any(entry[COUNTS_END:OFFSETS_AT]):
        raise SceneError("the header's padding is not zero")
    _, *header = HEADER.unpack_from(entry)
    counts, offsets = header[:len(PARTS)], header[len(PARTS):]
    settings, parents = PARTS.index("settings"), PARTS.index("parents")
    if counts[0] != counts[1] or counts[0] != counts[parents] or counts[settings] != 1 or counts[0] >= PARENT_ROOT:
        raise SceneError("transforms and parents must match names and settings must have exactly one row")
    rows = {part: section(entry, at, count, row, HEADER.size, part)
            for part, at, count, row in zip(PARTS, offsets, counts, ROWS)}
    ranges = sorted((at, at + count * row.size + (-(count * row.size) % ALIGN), part)
                    for part, at, count, row in zip(PARTS, offsets, counts, ROWS) if count)
    for (_, end, left), (start, _, right) in zip(ranges, ranges[1:]):
        if end > start:
            raise SceneError(f"{left} and {right}: sections overlap")
    parents_end = offsets[parents] + counts[parents] * PARENT.size
    if any(entry[parents_end:parents_end + (-parents_end % ALIGN)]):
        raise SceneError("the padding after the parents is not zero")
    out = {part: [] for part in PARTS if part not in ("names", "transforms")}
    out["entities"] = [{"name": text_at(raw, "entity name"), "name_hash": hashed, **decode_transform(values),
                        "parent": None if parent == PARENT_ROOT else parent}
                       for (hashed, raw), values, (parent,) in zip(rows["names"], rows["transforms"], rows["parents"])]
    for entity, row in enumerate(out["entities"]):
        if row["name_hash"] == HASH_NONE or row["name_hash"] != name_hash(row["name"]):
            raise SceneError(f"entity {entity}: the stored name hash is NONE or not the name's")
        if row["parent"] is not None and row["parent"] >= entity:
            raise SceneError(f"entity {entity}: parent {row['parent']} is not listed before it")
        if row["parent"] is not None and not scale_is_even(column_scales(out["entities"][row["parent"]]["matrix"])):
            raise SceneError(f"entity {row['parent']}: a parent's scale is not even")
    for part in ("renderers", "skinned_renderers", "cameras", "lights", "animators"):
        seen = set()
        for row in rows[part]:
            entity = row[0]
            if entity >= counts[0] or (entity in seen and part in ("cameras", "lights", "animators", "skinned_renderers")):
                raise SceneError(f"{part}: entity out of range or duplicate")
            if part in ("cameras", "lights", "skinned_renderers") and out["entities"][entity]["parent"] is not None:
                raise SceneError(f"{part}: entity {entity} has a parent, which this part does not allow yet")
            seen.add(entity)
            if part == "animators":
                _, count, first, default, wrap, pad = row
                if pad or wrap not in WRAPS.values() or first + count > counts[7] \
                        or (default != DEFAULT_CLIP_NONE and default >= count):
                    raise SceneError("animator: invalid clip range, default_clip, wrap or padding")
                out[part].append(dict(entity=entity, clip_count=count, first_clip=first, default_clip=default, wrap=wrap))
                continue
            if part == "lights":
                _, kind, mode, *values = row
                if mode not in LIGHT_MODE_BYTES.values() or kind != DIRECTIONAL or not color_fits(values[:3]) or not nonnegative(values[3]):
                    raise SceneError("light: invalid kind, colour, intensity or mode")
                out[part].append(dict(entity=entity, kind=kind, mode=mode, color=values[:3], intensity=values[3]))
                continue
            if part != "renderers" and row[1]:
                raise SceneError(f"{part}: padding out of range")
            if part == "cameras":
                _, _, tan, near, clear = row
                if not (math.isfinite(tan) and tan > 0 and math.isfinite(near) and near > 0) or clear > 0xFFFFFF:
                    raise SceneError(f"camera {entity}: a field holds a value the entry does not allow")
                out[part].append(dict(entity=entity, half_fov_short_tan=tan, near_z=near, clear_rgb=clear))
            elif part == "renderers":
                _, colour_set, flags, raw = row
                if flags & ~(BACKDROP | TEXTURED):
                    raise SceneError(f"renderer of entity {entity}: unknown flags {flags:#x}")
                out[part].append(dict(entity=entity, mesh=text_at(raw, "mesh id"), colour_set=colour_set,
                                      backdrop=bool(flags & BACKDROP)))
                if flags & TEXTURED:
                    out[part][-1]["textured"] = True
            else:
                names = ("mesh", "skin", "skeleton")
                out[part].append(dict(entity=entity, **{key: text_at(raw, key + " id") for key, raw in zip(names, row[2:])}))
    decode_motion_rows(rows, out)
    out["batches"] = decode_batches(rows, out["renderers"], colour_set_counts)
    for part in ("chunks", "places", "turns", "fars"):
        del out[part]
    out["clips"] = [text_at(raw, "clip id") for (raw,) in rows["clips"]]
    color, intensity, white = rows["settings"][0][:3], *rows["settings"][0][3:]
    if not color_fits(color) or not nonnegative(intensity) or not nonnegative(white):
        raise SceneError("settings: invalid ambient or tonemap_white")
    out["settings"] = dict(ambient_color=list(color), ambient_intensity=intensity, tonemap_white=white)
    return out


def decode_motion_rows(rows, out):
    entities = out["entities"]
    for track, entity, pad in rows["director_bindings"]:
        if pad or track == HASH_NONE or entity >= len(entities):
            raise SceneError("director_binding: invalid track, entity or padding")
        out["director_bindings"].append(dict(track=track, entity=entity))
    first = 0
    seen = set()
    for entity, start, count, wrap, flags, pad, clip in rows["directors"]:
        if entity >= len(entities) or entity in seen:
            raise SceneError("director: entity out of range or duplicate")
        if pad or flags & ~DIRECTOR_PLAY:
            raise SceneError("director: invalid flags or padding")
        if wrap not in DIRECTOR_WRAPS.values():
            raise SceneError("director: invalid wrap")
        if start != first or first + count > len(rows["director_bindings"]):
            raise SceneError("director: invalid binding range")
        tracks = {row["track"] for row in out["director_bindings"][first:first + count]}
        if len(tracks) != count:
            raise SceneError("director: duplicate binding")
        out["directors"].append(dict(entity=entity, binding_first=start, binding_count=count, wrap=wrap,
                                     play=bool(flags & DIRECTOR_PLAY), clip=text_at(clip, "director clip")))
        first += count
        seen.add(entity)
    if first != len(rows["director_bindings"]):
        raise SceneError("director: unused bindings")
    targets = {row["name_hash"] for row in entities}
    for target, weight in rows["sources"]:
        if target not in targets or not constraint_weight_fits(weight):
            raise SceneError("constraint source: invalid target or weight")
        out["sources"].append(dict(target=target, weight=weight))
    for part in ("position_constraints", "aim_constraints", "hinges"):
        seen = set()
        for entity, *row in rows[part]:
            if entity >= len(entities) or entity in seen:
                raise SceneError(f"{part}: entity out of range or duplicate")
            seen.add(entity)
            if part == "hinges":
                decoded = decode_hinge(row)
            else:
                decoded = decode_constraint(part, row, len(entities), len(rows["sources"]))
            out[part].append(dict(entity=entity, **decoded))


def decode_constraint(part, row, entity_count, total_sources):
    mode, count, first, reference, weight, *values = row
    if not 1 <= count <= CONSTRAINT_SOURCES_MAX or first + count > total_sources:
        raise SceneError(f"{part}: invalid sources range")
    invalid_values = f"{part}: invalid weight or nonfinite vector or rotation"
    if not constraint_weight_fits(weight):
        raise SceneError(invalid_values)
    fields = dict(source_count=count, source_first=first, weight=weight)
    if part == "position_constraints":
        if not all(map(math.isfinite, values)):
            raise SceneError(invalid_values)
        if mode not in BINDS.values() or reference:
            raise SceneError(f"{part}: invalid binding_mode or padding")
        return dict(**fields, binding_mode=mode, translation_offset=tuple(values))
    if mode not in WORLD_UP.values():
        raise SceneError(f"{part}: invalid world_up_type")
    object_up = mode in (WORLD_UP[name] for name in WORLD_UP_OBJECT_TYPES)
    if not (reference < entity_count if object_up else reference == WORLD_UP_OBJECT_NONE):
        raise SceneError(f"{part}: invalid world_up_object")
    aim = tuple(values[:TRANSFORM_AXES])
    up = tuple(values[TRANSFORM_AXES:2 * TRANSFORM_AXES])
    world_up = tuple(values[2 * TRANSFORM_AXES:3 * TRANSFORM_AXES])
    rotation = tuple(values[3 * TRANSFORM_AXES:])
    directions = [("aim_vector", aim), ("up_vector", up)]
    if mode in (WORLD_UP["vector"], WORLD_UP["object_rotation_up"]):
        directions.append(("world_up_vector", world_up))
    for field, direction in directions:
        if not all(map(math.isfinite, direction)) or not any(direction):
            raise SceneError(f"{part}: {field} must be finite and nonzero")
    if not all(map(math.isfinite, rotation)):
        raise SceneError(invalid_values)
    length_squared = 0.0
    for value in rotation:
        length_squared = f32(length_squared + f32(value * value))
    if abs(f32(length_squared - 1)) > f32(AIM_ROTATION_TOLERANCE):
        raise SceneError(f"{part}: rotation_offset must be a unit quaternion")
    return dict(**fields, world_up_type=mode, world_up_object=reference, aim_vector=aim, up_vector=up,
                world_up_vector=world_up, rotation_offset=rotation)


def decode_hinge(row):
    pad, *values = row
    axis = values[:TRANSFORM_AXES]
    low, high, angle = values[TRANSFORM_AXES:]
    x, y, z = (f32(value * value) for value in axis)
    length_sq = f32(f32(x + y) + z)
    if pad or not abs(f32(length_sq - 1)) <= f32(HINGE_AXIS_TOLERANCE):
        raise SceneError("hinge: invalid unit axis or padding")
    if not all(map(math.isfinite, (low, high, angle))) or low > high:
        raise SceneError("hinge: invalid min, max or angle")
    return dict(axis=tuple(axis), min=low, max=high, angle=angle)


def decode_batches(rows, renderers, colour_set_counts=None):
    """Each batch's renderer and copies, (matrix rows, position, colour_set), checked as scene_asset_open() does."""
    if len(rows["turns"]) != len(rows["places"]):
        raise SceneError("batches: places and turns differ in count")
    out, copies, chunks, seen = [], 0, 0, set()
    batch_renderers = {batch[0] for batch in rows["batches"]}
    far_renderers, far_rows = set(), set()
    for renderer, count, first_copy, first_chunk, far, reserved in rows["batches"]:
        if renderer >= len(renderers) or renderer in seen or count == 0:
            raise SceneError("batch: renderer out of range or repeated, or no copies")
        if first_copy != copies or first_chunk != chunks:
            raise SceneError("batch: copies or chunks out of turn")
        if renderers[renderer]["colour_set"] != BATCH_COLOUR_SET:
            raise SceneError(f"batch: renderer {renderer} must open colour set {BATCH_COLOUR_SET}")
        seen.add(renderer)
        if reserved:
            raise SceneError("batch: reserved field is not zero")
        levels, previous = [], -1.0
        while far != FAR_NONE:
            if far >= len(rows["fars"]) or far in far_rows or len(levels) >= FARS_MAX:
                raise SceneError("batch: invalid, shared or overlong far chain")
            far_rows.add(far)
            far_renderer, far, error, kind, views, symmetric, far_reserved = rows["fars"][far]
            if (far_renderer >= len(renderers) or far_renderer in batch_renderers or far_renderer in far_renderers
                    or far_reserved or not math.isfinite(error) or error < 0 or error <= previous):
                raise SceneError("batch: invalid or repeated far renderer, reserved field or non-increasing error")
            if (kind not in (FAR_VIEWS, FAR_CARDS, FAR_AXIAL) or bool(views) != (kind == FAR_VIEWS)
                    or symmetric not in (0, 1) or (symmetric and kind != FAR_VIEWS)):
                raise SceneError("batch: invalid far kind, views or symmetry")
            alternate = renderers[far_renderer]
            if alternate["entity"] != renderers[renderer]["entity"] or alternate["colour_set"] != BATCH_COLOUR_SET:
                raise SceneError("batch: far renderer must share the entity and open colour set zero")
            if colour_set_counts is not None and colour_set_counts.get(alternate["mesh"], 0) != 1:
                raise SceneError("batch: far mesh must have exactly one colour set")
            far_renderers.add(far_renderer)
            levels.append(dict(renderer=far_renderer, error=error, kind=kind, views=views, symmetric=symmetric))
            previous = error
        runs = copy_batches.chunk_count(count)
        chunk_rows = rows["chunks"][chunks:chunks + runs]
        for *centre, reach in chunk_rows:
            if not all(math.isfinite(v) for v in centre) or not nonnegative(reach):
                raise SceneError("chunk: a centre is not finite or a reach is negative")
        turn_rows = rows["turns"][copies:copies + count]
        if any(turn[-1] >= copy_batches.QUATERNION for turn in turn_rows):
            raise SceneError("turn: largest names no quaternion component")
        out.append(dict(renderer=renderer, fars=levels, copies=copy_batches.unpack(
            chunk_rows, rows["places"][copies:copies + count], turn_rows)))
        copies += count
        chunks += runs
    if copies != len(rows["places"]) or chunks != len(rows["chunks"]):
        raise SceneError("batches: copies or chunks left over")
    if len(far_rows) != len(rows["fars"]):
        raise SceneError("batches: unused far rows")
    return out

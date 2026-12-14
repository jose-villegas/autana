"""Discover scene animation bindings from the C component and field tables."""
import functools
import pathlib
import re

from build.c_enum import read_define, read_enum, tag_text
from build.math_constants import INTEGER_DEFINE, blank_comments

MAIN = pathlib.Path(__file__).resolve().parents[2] / "main"
TRACK_HEADER = MAIN / "anim/anim_track.h"
TRACK_FORMAT_HEADER = MAIN / "anim/anim_tracks_format.h"
LENS_HEADER = MAIN / "scene/camera/lens.h"
ANIMATOR_HEADER = MAIN / "scene/animator/animator.h"
CONSTRAINT_HEADER = MAIN / "scene/constraint/constraint.h"
SCENE_FIELDS_EXTENSION = "AUTANA_scene_fields"
VALUE_TYPES = read_enum(TRACK_HEADER, "anim_value_t")
VALUE_FLOAT = VALUE_TYPES["ANIM_VALUE_FLOAT"]
VALUE_VEC2 = VALUE_TYPES["ANIM_VALUE_VEC2"]
VALUE_VEC3 = VALUE_TYPES["ANIM_VALUE_VEC3"]
VALUE_QUAT = VALUE_TYPES["ANIM_VALUE_QUAT"]
VALUE_COLOUR = VALUE_TYPES["ANIM_VALUE_COLOUR"]
VALUE_NAME = VALUE_TYPES["ANIM_VALUE_NAME"]
NAME_HALF_BITS = read_define(TRACK_HEADER, "ANIM_NAME_HALF_BITS")
NAME_HALF_MASK = (1 << NAME_HALF_BITS) - 1
ANIMATOR = read_define(ANIMATOR_HEADER, "ANIM_COMPONENT_ANIMATOR")
WIDTHS = read_define(TRACK_HEADER, "ANIM_VALUE_WIDTHS")
CAMERA = read_define(LENS_HEADER, "ANIM_COMPONENT_CAMERA")
TRANSFORM = read_define(TRACK_FORMAT_HEADER, "ANIM_COMPONENT_TRANSFORM")
POSITION_CONSTRAINT = read_define(CONSTRAINT_HEADER, "ANIM_COMPONENT_POSITION_CONSTRAINT")
AIM_CONSTRAINT = read_define(CONSTRAINT_HEADER, "ANIM_COMPONENT_AIM_CONSTRAINT")
HINGE = read_define(MAIN / "scene/hinge/hinge.h", "ANIM_COMPONENT_HINGE")
ENTITY = read_define(MAIN / "scene/entity/entity_internal.h", "ANIM_COMPONENT_ENTITY")
CONSTRAINT_FIRST_SOURCE_FIELD = read_define(CONSTRAINT_HEADER, "CONSTRAINT_FIRST_SOURCE_FIELD")

COMPONENT_DEFINITION = r"\banim_component_fields_t\s+(\w+)\s*="
COMPONENT_TABLE = re.compile(COMPONENT_DEFINITION + r"\s*\{\s*(\w+)\s*,\s*(\w+)\s*,")
COMPONENT_POLICY = re.compile(
    r"\s*X\(\s*\w+\s*,\s*(\w+)\s*,\s*\w+\s*,\s*\w+\s*,"
    r"\s*(ANY_WRITER|DIRECTOR_ONLY)\s*,\s*(FIELD|BLOCK)\s*,\s*\w+\s*\)")
FIELD_TABLE = re.compile(r"\banim_field_t\s+(\w+)\s*\[\s*\]\s*=\s*\{(.*?)\}", re.DOTALL)
FIELD_MACROS = {"ANIM_FIELD": False, "ANIM_FIELD_STEP": True}
FIELD_CALL = r"\b(" + "|".join(FIELD_MACROS) + r")\s*\("
FIELD_DECL = re.compile(FIELD_CALL + r"\s*\w+\s*,\s*(\w+)\s*,\s*(\w+)\s*\)")
TRANSFORM_FIELDS = {"position": "translation", "rotation": "rotation", "scale": "scale"}


def discover(root=MAIN):
    """Map (component tag, field name) to (value type, step only) from C."""
    return _discover(root)[0]


def _discover(root):
    tags, sources, field_lists = {}, {}, {}
    for path in sorted(root.rglob("*.[ch]")):
        source = path.read_text(encoding="utf-8")
        if "ASSET_TYPE" in source or "anim_component_fields_t" in source or "ANIM_FIELD" in source:
            sources[path] = blank_comments(source).replace("\\\n", " ")
    for path, source in sources.items():
        for definition in INTEGER_DEFINE.finditer(source):
            name, value = definition.groups()
            if re.search(FIELD_CALL, value):
                if field_lists.setdefault(name, value) != value:
                    raise ValueError(f"{path}: conflicting field lists named {name}")
            if re.match(r"ASSET_TYPE\s*\(", value):
                tag = read_define(path, name)
                if tags.setdefault(name, tag) != tag:
                    raise ValueError(f"{path}: conflicting definitions of {name}")
    fields, component_tags = {}, {}
    for path, source in sources.items():
        if path.suffix != ".c":
            continue
        components = COMPONENT_TABLE.findall(source)
        if len(components) != len(re.findall(COMPONENT_DEFINITION, source)):
            raise ValueError(f"{path}: unsupported animation component initializer")
        tables = dict(FIELD_TABLE.findall(source))
        matched = {}
        for descriptor, define, table in components:
            if define not in tags or table not in tables:
                raise ValueError(f"{path}: cannot resolve animation component {define} with field table {table}")
            tag = tags[define]
            component_tags[descriptor] = tag
            initializer = tables[table].strip()
            body = field_lists.get(initializer, initializer)
            declarations = FIELD_DECL.findall(body)
            if not declarations or len(declarations) != len(re.findall(FIELD_CALL, body)):
                raise ValueError(f"{path}: unsupported animation field declaration in {table}")
            matched[table] = len(re.findall(FIELD_CALL, initializer))
            for macro, field, value_type in declarations:
                if value_type not in VALUE_TYPES:
                    raise ValueError(f"{path}: {field} has unknown animation value type {value_type}")
                if (tag, field) in fields:
                    code = tag_text(tag)
                    raise ValueError(f"{path}: duplicate animation field {code}.{field}")
                fields[tag, field] = (VALUE_TYPES[value_type], FIELD_MACROS[macro])
        if sum(matched.values()) != len(re.findall(FIELD_CALL, source)):
            raise ValueError(f"{path}: animation field declaration outside a resolved component table")
    return fields, component_tags


@functools.cache
def _component_policies():
    header = MAIN / "scene/scene_internal.h"
    source = blank_comments(header.read_text(encoding="utf-8")).replace("\\\n", " ")
    rows = re.search(r"^#define[ \t]+SCENE_COMPONENT_LIST\(X\)([^\n]+)$", source, re.M)
    if rows is None or COMPONENT_POLICY.sub("", rows[1]).strip():
        raise ValueError(f"{header}: unsupported SCENE_COMPONENT_LIST")
    _, component_tags = _discover(MAIN)
    policies = [(component_tags[table], writer, sample)
                for table, writer, sample in COMPONENT_POLICY.findall(rows[1])]
    return {
        "DIRECTOR_ONLY": frozenset(tag for tag, writer, _ in policies if writer == "DIRECTOR_ONLY"),
        "BLOCK_SAMPLED": frozenset(tag for tag, _, sample in policies if sample == "BLOCK"),
    }


def __getattr__(name):
    """Discover the packer's component policies on demand."""
    if name in ("DIRECTOR_ONLY", "BLOCK_SAMPLED"):
        return _component_policies()[name]
    raise AttributeError(name)


@functools.cache
def fields():
    """The scene field table for this invocation of the tool."""
    return discover(MAIN)


def bake_inputs():
    """The component tags and field declarations used by baked track bindings."""
    return CAMERA, TRANSFORM, sorted(fields().items())


def encode_name(value):
    """Store a 32-bit hash as two exact float components."""
    return float(value >> NAME_HALF_BITS), float(value & NAME_HALF_MASK)


def decode_name(parts):
    """Read the high and low halves of a name hash."""
    hi, lo = parts
    if any(not 0 <= part <= NAME_HALF_MASK or int(part) != part for part in parts):
        raise ValueError("name values need two unsigned 16-bit halves")
    return (int(hi) << NAME_HALF_BITS) | int(lo)

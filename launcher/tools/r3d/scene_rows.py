"""Shared SCNE row layouts and codecs, independent of the scene writer."""

import pathlib
import struct

from asset.asset_pack import NAME_BYTES
from build.c_header import read_define, read_defines

OWNER = pathlib.Path(__file__).resolve().parents[2] / "main/scene/scene_format.h"
CONTACT_OWNER = OWNER.with_name("scene_contact_format.h")
COLOUR_SET_OWN = read_define(OWNER, "SCENE_ASSET_COLOUR_SET_OWN")
U16_MAX = (1 << 16) - 1
NAME = struct.Struct(f"<I{NAME_BYTES}s")  # name hash, then the NUL-padded text
CLIP = struct.Struct(f"<{NAME_BYTES}s")
assert (NAME.size == read_define(OWNER, "SCENE_ASSET_NAME_SIZE") and read_define(OWNER, "SCENE_ASSET_NAME_AT_HASH") == 0
        and read_define(OWNER, "SCENE_ASSET_NAME_AT_TEXT") == struct.calcsize("<I"))
TRANSFORM_AXES = 3
TRANSFORM = struct.Struct(f"<{TRANSFORM_AXES * (TRANSFORM_AXES + 1)}f")
RENDERER = struct.Struct(f"<HHH{NAME_BYTES}s")  # entity, colour set, flags, mesh id
BACKDROP = read_define(OWNER, "SCENE_RENDERER_BACKDROP")
CONTACT_SHAPE_SHIFT, CONTACT_SHAPE_MASK, CONTACT_PERCENT_SHIFT, CONTACT_PERCENT_MASK, CONTACT_PERCENT_MAX = read_defines(
    CONTACT_OWNER, "SCENE_RENDERER_CONTACT_", ("SHAPE_SHIFT", "SHAPE_MASK", "PERCENT_SHIFT", "PERCENT_MASK", "PERCENT_MAX"))
CONTACT_FLAGS = CONTACT_SHAPE_MASK | CONTACT_PERCENT_MASK
CONTACT_SHAPES = {name: read_define(CONTACT_OWNER, "SCENE_RENDERER_CONTACT_" + name.upper())
                  for name in ("blob", "feet", "silhouette")}


class SceneError(ValueError):
    """An authored scene or mapped row violates the scene format."""


def contact_flags(contact):
    """The flags of a renderer row that casts `contact`, a loaded contact_shadow component or None."""
    if contact is None:
        return 0
    return (CONTACT_SHAPES[contact.shape] << CONTACT_SHAPE_SHIFT
            | round(contact.strength * CONTACT_PERCENT_MAX) << CONTACT_PERCENT_SHIFT)


def decode_contact(flags, skinned, what):
    """{"contact_shadow": shape and strength} of a renderer row's contact flags, empty for none."""
    names = {code: name for name, code in CONTACT_SHAPES.items()}
    shape = names.get((flags & CONTACT_SHAPE_MASK) >> CONTACT_SHAPE_SHIFT)
    percent = (flags & CONTACT_PERCENT_MASK) >> CONTACT_PERCENT_SHIFT
    if shape is None or percent > CONTACT_PERCENT_MAX or (shape == "feet" and not skinned):
        raise SceneError(f"{what}: invalid contact shadow {flags:#x}")
    return {"contact_shadow": dict(shape=shape, strength=percent / CONTACT_PERCENT_MAX)} if percent else {}


def field(value, what):
    raw = value.encode("ascii")
    if len(raw) >= NAME_BYTES:
        raise SceneError(f"{what} {value!r} does not fit the entry's {NAME_BYTES - 1}-byte field")
    return raw


def text_at(raw, what):
    value, nul, rest = raw.partition(b"\0")
    if not value or not nul or any(rest):
        raise SceneError(f"{what} is not NUL terminated and padded")
    return value.decode("ascii")


def decode_transform(values):
    """The matrix and position fields of one SCNE transform row."""
    end = TRANSFORM_AXES * TRANSFORM_AXES
    return {"matrix": [list(values[i:i + TRANSFORM_AXES]) for i in range(0, end, TRANSFORM_AXES)],
            "position": list(values[end:])}

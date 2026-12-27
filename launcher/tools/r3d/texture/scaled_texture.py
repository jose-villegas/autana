"""LTEX entries whose palette is shifted down, so their pattern may pass twice its mean, or that always draw. The layout constants belong to
render/texture/r3d_texture_scale.h; an entry with neither is texture_asset.py's own."""
import dataclasses
import pathlib

from build.c_header import read_defines
from r3d.texture import texture_asset

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_texture_scale.h"
AT_SCALE, SCALE_MAX, AT_ALWAYS, AT_RESERVED, RESERVED_BYTES = read_defines(
    OWNER, "R3D_TEXTURE_", ("AT_SCALE", "SCALE_MAX", "AT_ALWAYS", "AT_RESERVED", "RESERVED_BYTES"))


@dataclasses.dataclass
class Scaled:
    indexed: texture_asset.Indexed  # its palette holds ONE >> scale for the pattern's display mean
    scale: int = 0
    always: bool = False  # drawn with the renderer's textures off too: it stands in for geometry


def pack(texture):
    """The LTEX entry of the Scaled `texture`."""
    if not 0 <= texture.scale <= SCALE_MAX:
        raise ValueError(f"LTEX scale {texture.scale} is not from 0 to {SCALE_MAX}")
    entry = bytearray(texture_asset.pack_ltex(texture.indexed))
    entry[AT_SCALE] = texture.scale
    entry[AT_ALWAYS] = texture.always
    return bytes(entry)


def unpack(entry):
    """The Scaled any LTEX entry holds."""
    indexed = texture_asset.decode(entry)
    if entry[AT_SCALE] > SCALE_MAX or entry[AT_ALWAYS] > 1 or any(entry[AT_RESERVED:AT_RESERVED + RESERVED_BYTES]):
        raise ValueError("LTEX scale or reserved bytes are invalid")
    return Scaled(indexed, entry[AT_SCALE], bool(entry[AT_ALWAYS]))

"""LTEX v1 textures: the entry of an indexed colour pattern (made by pattern.py) or of a card's mask.
The layout constants belong to render/texture/r3d_texture.h."""
import dataclasses
import pathlib

from build.c_header import read_define, read_defines, read_version
from r3d.mesh_asset import checked_struct

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_texture.h"
TYPE = b"LTEX"
UVS_TYPE = b"LUVS"  # a mesh's texturing, written by uv_transfer.py
VERSION = read_version(OWNER, "R3D_TEXTURE_VERSION")
INDEX4, MASK1, MASK1_PER_BYTE, MASK1_SIZE_LOG2_MIN, MASK1_MIP_KEPT, MASK1_COLOURS, INDEX4_PER_BYTE, \
    COLOURS, PALETTE_STRIDE, ONE, SIZE_LOG2_MIN, SIZE_LOG2_MAX, TINT_RGB = read_defines(OWNER, "R3D_TEXTURE_",
        ("INDEX4", "MASK1", "MASK1_PER_BYTE", "MASK1_SIZE_LOG2_MIN", "MASK1_MIP_KEPT", "MASK1_COLOURS",
         "INDEX4_PER_BYTE", "COLOURS", "PALETTE_STRIDE", "ONE", "SIZE_LOG2_MIN", "SIZE_LOG2_MAX", "TINT_RGB"))
TINT_PADDING = read_define(OWNER, "R3D_TEXTURE_TINT_BYTES") - TINT_RGB
HEADER_FIELDS = (("VERSION", "H"), ("FORMAT", "H"), ("SIZE_LOG2", "B"), ("LEVELS", "B"),
                 ("TINT", f"{TINT_RGB}s{TINT_PADDING}x"), ("PALETTE_OFF", "I"), ("TEXELS_OFF", "I"))
HEADER = checked_struct(OWNER, "R3D_TEXTURE", HEADER_FIELDS)
BYTE_MAX = 255
NIBBLE_BITS = 4


@dataclasses.dataclass
class Indexed:
    tint: tuple            # r, g, b the colormap lights the pattern with, 0..255 display
    palette: list          # COLOURS (r, g, b): a mask's ONE is the vertex light, a pattern's BYTE_MAX its channel's range
    levels: list           # each level's rows of palette indices, level 0 first, each half the last
    format: int = INDEX4


def size_log2_of(size, minimum=SIZE_LOG2_MIN):
    log2 = size.bit_length() - 1
    if size != 1 << log2 or not minimum <= log2 <= SIZE_LOG2_MAX:
        raise ValueError(f"texture size {size} is not a power of two from {1 << minimum} to {1 << SIZE_LOG2_MAX}")
    return log2


def mask_texture(pages_bits, levels, *, keep_any=False):
    """A MASK1 page and its coverage mips; palette colour 1 preserves vertex light."""
    import numpy as np

    bits = np.asarray(pages_bits, dtype=bool)
    log2 = size_log2_of(len(bits), MASK1_SIZE_LOG2_MIN)
    if bits.shape != (len(bits), len(bits)) or not 1 <= levels <= log2 - MASK1_SIZE_LOG2_MIN + 1:
        raise ValueError("MASK1 page shape or mip count is invalid")
    chain = [bits.astype(int).tolist()]
    for _ in range(1, levels):
        side = len(bits) // 2
        children = bits.reshape(side, 2, side, 2)
        bits = children.any(axis=(1, 3)) if keep_any else children.sum(axis=(1, 3)) >= MASK1_MIP_KEPT
        chain.append(bits.astype(int).tolist())
    palette = [(0,) * TINT_RGB, (ONE,) * TINT_RGB]
    return Indexed((BYTE_MAX,) * TINT_RGB, palette, chain, MASK1)


def pack_ltex(indexed):
    """The LTEX entry: header, palette, then levels, low bits holding the first texel."""
    import numpy as np

    if not indexed.levels:
        raise ValueError("LTEX needs at least one mip level")
    side = len(indexed.levels[0])
    masked = indexed.format == MASK1
    if indexed.format not in (INDEX4, MASK1):
        raise ValueError("LTEX format is invalid")
    minimum = MASK1_SIZE_LOG2_MIN if masked else SIZE_LOG2_MIN
    log2 = size_log2_of(side, minimum)
    count = MASK1_COLOURS if masked else COLOURS
    if len(indexed.palette) != count or not 1 <= len(indexed.levels) <= log2 - minimum + 1:
        raise ValueError("LTEX palette or mip count is invalid")
    palette = b"".join(bytes(colour) + bytes(PALETTE_STRIDE - TINT_RGB) for colour in indexed.palette)
    texels = bytearray()
    for level, rows in enumerate(indexed.levels):
        array = np.asarray(rows)
        expected = side >> level
        if array.shape != (expected, expected) or np.any((array < 0) | (array >= count)):
            raise ValueError("LTEX level shape or indices are invalid")
        if masked:
            texels.extend(np.packbits(array.astype(np.uint8).ravel(), bitorder="little").tobytes())
        else:
            for row in rows:
                texels.extend(row[x] | (row[x + 1] << NIBBLE_BITS) for x in range(0, len(row), INDEX4_PER_BYTE))
    header = HEADER.pack(VERSION, indexed.format, log2, len(indexed.levels), bytes(indexed.tint),
                         HEADER.size, HEADER.size + len(palette))
    return header + palette + bytes(texels)


def check(entry):
    """An LTEX entry's (format, size log2, levels, tint, palette offset, texels offset), after checking its header
    and that its levels fill the entry exactly; struct only, so a build without numpy can check a texture."""
    version, fmt, log2, count, tint, palette_off, texels_off = HEADER.unpack_from(entry)
    masked = fmt == MASK1
    minimum = MASK1_SIZE_LOG2_MIN if masked else SIZE_LOG2_MIN
    if (version != VERSION or fmt not in (INDEX4, MASK1) or count < 1 or
            not minimum <= log2 <= SIZE_LOG2_MAX or log2 - (count - 1) < minimum):
        raise ValueError("LTEX version, format or levels are invalid")
    colours = MASK1_COLOURS if masked else COLOURS
    if palette_off != HEADER.size or texels_off != palette_off + colours * PALETTE_STRIDE:
        raise ValueError("LTEX palette offsets are invalid")
    per_byte = MASK1_PER_BYTE if masked else INDEX4_PER_BYTE
    if texels_off + sum((1 << (log2 - level)) ** 2 // per_byte for level in range(count)) != len(entry):
        raise ValueError("LTEX levels do not match the entry size")
    return fmt, log2, count, tint, palette_off, texels_off


def decode(entry):
    """The Indexed an LTEX entry holds."""
    import numpy as np

    fmt, log2, count, tint, palette_off, texels_off = check(entry)
    masked = fmt == MASK1
    colours = MASK1_COLOURS if masked else COLOURS
    palette = [tuple(entry[palette_off + i * PALETTE_STRIDE:palette_off + i * PALETTE_STRIDE + TINT_RGB])
               for i in range(colours)]
    per_byte = MASK1_PER_BYTE if masked else INDEX4_PER_BYTE
    levels, at = [], texels_off
    for level in range(count):
        side = 1 << (log2 - level)
        size = side * side // per_byte
        packed = np.frombuffer(entry[at:at + size], dtype=np.uint8)
        if masked:
            indices = np.unpackbits(packed, bitorder="little")
        else:
            indices = np.column_stack([packed & ((1 << NIBBLE_BITS) - 1), packed >> NIBBLE_BITS]).ravel()
        levels.append(indices.reshape(side, side).astype(int).tolist())
        at += size
    return Indexed(tuple(tint), palette, levels, fmt)

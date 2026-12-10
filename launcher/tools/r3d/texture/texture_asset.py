"""LTEX v3 material textures: a source texture's albedo pattern around its mean, quantized to 16 colours.
The layout constants belong to render/texture/r3d_ltex_format.h."""
import dataclasses
import pathlib
import struct

from asset.asset_pack import PackError
from build.c_enum import read_define, tag_text
from build.c_header import read_defines
from r3d.mesh_asset import checked_struct
from r3d.texture import luvs_layout
from r3d.texture.mask_pages import MASK1_MIP_KEPT, MASK1_SIZE_LOG2_MIN, SIZE_LOG2_MIN, SIZE_LOG2_MAX, mask_levels, size_log2_of

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_ltex_format.h"
TYPE = tag_text(read_define(OWNER, "R3D_TEXTURE_ASSET")).encode("ascii")
VERSION, INDEX4, MASK1, MASK1_PER_BYTE, MASK1_COLOURS, INDEX4_PER_BYTE, \
    COLOURS, PALETTE_STRIDE, ONE = read_defines(OWNER, "R3D_TEXTURE_",
        ("VERSION", "INDEX4", "MASK1", "MASK1_PER_BYTE", "MASK1_COLOURS",
         "INDEX4_PER_BYTE", "COLOURS", "PALETTE_STRIDE", "ONE"))
CHANNELS = PALETTE_STRIDE - 1
UVS_TINT_VERSION = read_define(OWNER, "R3D_TEXTURE_UVS_TINT_VERSION")
RESERVED_BYTES = read_define(OWNER, "R3D_TEXTURE_RESERVED_BYTES")
HEADER_FIELDS = (("VERSION", "H"), ("FORMAT", "H"), ("SIZE_LOG2", "B"), ("LEVELS", "B"),
                 ("TINT", f"{CHANNELS}s"), ("RESERVED", f"{RESERVED_BYTES}s"), ("PALETTE_OFF", "I"), ("TEXELS_OFF", "I"))
HEADER = checked_struct(OWNER, "R3D_TEXTURE", HEADER_FIELDS)
BYTE_MAX = 255
NIBBLE_BITS = 4
# The source's transfer, as obj.Texture linearises it: a pure power, so a display-space product is the
# display value of the linear product and the pattern multiplies a vertex colour exactly.
GAMMA = 2.2


def bake_inputs():
    """Key the LTEX tag alongside the literal layout defines."""
    return TYPE.decode("ascii")


@dataclasses.dataclass
class Indexed:
    palette: list          # COLOURS (r, g, b), ONE = the pattern's display mean
    levels: list           # each level's rows of palette indices, level 0 first, each half the last
    format: int = INDEX4
    tint: tuple = (BYTE_MAX,) * CHANNELS


def material_texture(linear_rgb, size):
    """`linear_rgb` (h, w, 3) linear albedo, as obj.Texture's level 0, as an Indexed `size` texels a side: each
    level box-filtered from the source in linear light, then in display space divided by the source's mean there
    (the span multiplies display values, so the pattern averages 1.0 on screen) and quantized with Floyd-Steinberg
    to level 0's palette."""
    import numpy as np
    from PIL import Image

    log2 = size_log2_of(size)
    rgb = np.asarray(linear_rgb, dtype=np.float64)[..., :CHANNELS]
    display_mean = (rgb ** (1.0 / GAMMA)).reshape(-1, CHANNELS).mean(axis=0)
    mean = np.maximum(display_mean, np.finfo(np.float64).tiny)
    tint = tuple(np.rint(np.minimum(display_mean, 1.0) * BYTE_MAX).astype(int))

    def level_image(side):
        channels = [Image.fromarray(rgb[..., k].astype(np.float32), mode="F").resize((side, side), Image.BOX)
                    for k in range(CHANNELS)]
        linear = np.stack([np.asarray(channel, dtype=np.float64) for channel in channels], axis=2)
        pattern = np.maximum(linear, 0.0) ** (1.0 / GAMMA) / mean * ONE
        return Image.fromarray(np.clip(np.rint(pattern), 0, BYTE_MAX).astype(np.uint8), mode="RGB")

    first = level_image(size).quantize(COLOURS, dither=Image.Dither.FLOYDSTEINBERG)
    palette = first.getpalette()[:COLOURS * CHANNELS]
    palette += [0] * (COLOURS * CHANNELS - len(palette))
    levels = [np.asarray(first)]
    for level in range(1, log2 - SIZE_LOG2_MIN + 1):
        image = level_image(size >> level).quantize(palette=first, dither=Image.Dither.FLOYDSTEINBERG)
        levels.append(np.asarray(image))
    return Indexed([tuple(palette[i * CHANNELS:(i + 1) * CHANNELS]) for i in range(COLOURS)],
                   [level.astype(int).tolist() for level in levels], tint=tint)


def mask_texture(pages_bits, levels, *, keep_any=False):
    """A MASK1 page and its coverage mips."""
    return _indexed_mask(mask_levels(pages_bits, levels, keep_any=keep_any))


def _indexed_mask(levels):
    """Encode the mask with palette colour 1 preserving vertex light."""
    palette = [(0,) * CHANNELS, (ONE,) * CHANNELS]
    return Indexed(palette, levels, MASK1, tint=(0,) * CHANNELS)


def pack_mask_page(levels):
    """An LTEX entry for a card mask and its mips."""
    return pack_ltex(_indexed_mask(levels))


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
    palette = b"".join(bytes(colour) + bytes(PALETTE_STRIDE - CHANNELS) for colour in indexed.palette)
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
                         bytes(RESERVED_BYTES),
                         HEADER.size, HEADER.size + len(palette))
    return header + palette + bytes(texels)


def check(entry):
    """An LTEX entry's (format, size log2, levels, palette offset, texels offset), after checking its header
    and that its levels fill the entry exactly; struct only, so a build without numpy can check a texture."""
    version, fmt, log2, count, _tint, reserved, palette_off, texels_off = HEADER.unpack_from(entry)
    masked = fmt == MASK1
    minimum = MASK1_SIZE_LOG2_MIN if masked else SIZE_LOG2_MIN
    if (version != VERSION or fmt not in (INDEX4, MASK1) or count < 1 or
            not minimum <= log2 <= SIZE_LOG2_MAX or log2 - (count - 1) < minimum):
        raise ValueError("LTEX version, format or levels are invalid")
    if any(reserved):
        raise ValueError("LTEX reserved bytes must be zero")
    colours = MASK1_COLOURS if masked else COLOURS
    if palette_off != HEADER.size or texels_off != palette_off + colours * PALETTE_STRIDE:
        raise ValueError("LTEX palette offsets are invalid")
    per_byte = MASK1_PER_BYTE if masked else INDEX4_PER_BYTE
    if texels_off + sum((1 << (log2 - level)) ** 2 // per_byte for level in range(count)) != len(entry):
        raise ValueError("LTEX levels do not match the entry size")
    return fmt, log2, count, palette_off, texels_off


def check_bundle(entries):
    """Check that every LTEX page in a mesh bundle is a complete cutout and every LUVS names such pages."""
    textures = {name for name, kind, _ in entries if kind == TYPE}
    for name, kind, blob in entries:
        try:
            if kind == TYPE and check(blob)[0] != MASK1:
                raise ValueError("mesh bundle LTEX must be MASK1")
            if kind == luvs_layout.TYPE:
                stem = name.removesuffix(luvs_layout.NAME_SUFFIX)
                _, materials, *_ = luvs_layout.header(blob)
                for page in range(materials):
                    if luvs_layout.texture_name(stem, page) not in textures:
                        raise ValueError("LUVS material has no LTEX sibling")
        except (ValueError, struct.error) as error:
            raise PackError(f"{name}: {error}") from error


def decode(entry):
    """The Indexed an LTEX entry holds."""
    import numpy as np

    fmt, log2, count, palette_off, texels_off = check(entry)
    masked = fmt == MASK1
    colours = MASK1_COLOURS if masked else COLOURS
    palette = [tuple(entry[palette_off + i * PALETTE_STRIDE:palette_off + i * PALETTE_STRIDE + CHANNELS])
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
    _, _, _, _, tint, *_ = HEADER.unpack_from(entry)
    return Indexed(palette, levels, fmt, tuple(tint))

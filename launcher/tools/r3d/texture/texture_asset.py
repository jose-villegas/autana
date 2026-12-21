"""LTEX v1 material textures: a source texture's albedo pattern around its mean, quantized to 16 colours.
The layout constants belong to render/texture/r3d_texture.h."""
import dataclasses
import pathlib

from build.c_header import read_define, read_defines, read_version
from r3d.mesh_asset import checked_struct

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_texture.h"
TYPE = b"LTEX"
UVS_TYPE = b"LUVS"  # a mesh's texturing, written by uv_transfer.py
VERSION = read_version(OWNER, "R3D_TEXTURE_VERSION")
INDEX4, MASK1, MASK1_PER_BYTE, MASK1_SIZE_LOG2_MIN, MASK1_COLOURS, INDEX4_PER_BYTE, \
    COLOURS, PALETTE_STRIDE, ONE, SIZE_LOG2_MIN, SIZE_LOG2_MAX, TINT_RGB = read_defines(OWNER, "R3D_TEXTURE_",
        ("INDEX4", "MASK1", "MASK1_PER_BYTE", "MASK1_SIZE_LOG2_MIN", "MASK1_COLOURS",
         "INDEX4_PER_BYTE", "COLOURS", "PALETTE_STRIDE", "ONE", "SIZE_LOG2_MIN", "SIZE_LOG2_MAX", "TINT_RGB"))
TINT_PADDING = read_define(OWNER, "R3D_TEXTURE_TINT_BYTES") - TINT_RGB
HEADER_FIELDS = (("VERSION", "H"), ("FORMAT", "H"), ("SIZE_LOG2", "B"), ("LEVELS", "B"),
                 ("TINT", f"{TINT_RGB}s{TINT_PADDING}x"), ("PALETTE_OFF", "I"), ("TEXELS_OFF", "I"))
HEADER = checked_struct(OWNER, "R3D_TEXTURE", HEADER_FIELDS)
BYTE_MAX = 255
NIBBLE_BITS = 4
# The source's transfer, as obj.Texture linearises it: a pure power, so a display-space product is the
# display value of the linear product and the pattern multiplies a vertex colour exactly.
GAMMA = 2.2


@dataclasses.dataclass
class Indexed:
    tint: tuple            # r, g, b the colormap lights the pattern with, 0..255 display
    palette: list          # COLOURS (r, g, b), ONE = the pattern's display mean
    levels: list           # each level's rows of palette indices, level 0 first, each half the last
    format: int = INDEX4


def size_log2_of(size, minimum=SIZE_LOG2_MIN):
    log2 = size.bit_length() - 1
    if size != 1 << log2 or not minimum <= log2 <= SIZE_LOG2_MAX:
        raise ValueError(f"texture size {size} is not a power of two from {1 << minimum} to {1 << SIZE_LOG2_MAX}")
    return log2


def material_texture(linear_rgb, size, tint=None):
    """`linear_rgb` (h, w, 3) linear albedo, as obj.Texture's level 0, as an Indexed `size` texels a side: each
    level box-filtered from the source in linear light, then in display space divided by the source's mean there
    (the span multiplies display values, so the pattern averages 1.0 on screen) and quantized with Floyd-Steinberg
    to level 0's palette. `tint` (r, g, b, 0..255) is the hue the colormap lights it with, the display mean of the
    texture when None."""
    import numpy as np
    from PIL import Image

    log2 = size_log2_of(size)
    rgb = np.asarray(linear_rgb, dtype=np.float64)[..., :TINT_RGB]
    mean = np.maximum((rgb ** (1.0 / GAMMA)).reshape(-1, TINT_RGB).mean(axis=0), np.finfo(np.float64).tiny)

    def level_image(side):
        channels = [Image.fromarray(rgb[..., k].astype(np.float32), mode="F").resize((side, side), Image.BOX)
                    for k in range(TINT_RGB)]
        linear = np.stack([np.asarray(channel, dtype=np.float64) for channel in channels], axis=2)
        pattern = np.maximum(linear, 0.0) ** (1.0 / GAMMA) / mean * ONE
        return Image.fromarray(np.clip(np.rint(pattern), 0, BYTE_MAX).astype(np.uint8), mode="RGB")

    first = level_image(size).quantize(COLOURS, dither=Image.Dither.FLOYDSTEINBERG)
    palette = first.getpalette()[:COLOURS * TINT_RGB]
    palette += [0] * (COLOURS * TINT_RGB - len(palette))
    levels = [np.asarray(first)]
    for level in range(1, log2 - SIZE_LOG2_MIN + 1):
        image = level_image(size >> level).quantize(palette=first, dither=Image.Dither.FLOYDSTEINBERG)
        levels.append(np.asarray(image))
    if tint is None:
        tint = np.minimum(mean, 1.0) * BYTE_MAX
    return Indexed(tuple(int(round(float(c))) for c in tint),
                   [tuple(palette[i * TINT_RGB:(i + 1) * TINT_RGB]) for i in range(COLOURS)],
                   [level.astype(int).tolist() for level in levels])


def bayer(side):
    """The ordered-dither threshold matrix, side x side, values 0 .. side^2 - 1."""
    import numpy as np

    matrix = np.zeros((1, 1), dtype=np.int64)
    while len(matrix) < side:
        matrix = np.block([[4 * matrix, 4 * matrix + 2], [4 * matrix + 3, 4 * matrix + 1]])
    return matrix


def mask_ranks(blocks, parts, coverage, screen):
    """Rank equal blocks across the dominant bars. One-block-wide parts need the full screen along them."""
    import numpy as np

    def changes(axis):
        edges = np.diff(blocks, axis=axis).sum(axis=(1, 3))
        return np.bincount(parts.ravel(), weights=edges.ravel())

    across_rows, across_columns = changes(1), changes(3)
    corner = coverage[:-1, :-1]
    square = ((corner > 0) & (corner < 1) & (corner == coverage[1:, :-1])
              & (corner == coverage[:-1, 1:]) & (corner == coverage[1:, 1:]))
    wide = np.isin(parts, parts[:-1, :-1][square])
    ranks = np.where(wide & (across_rows > across_columns)[parts], screen[:, :1], screen)
    ranks = np.where(wide & (across_columns > across_rows)[parts], screen[:1, :], ranks)
    return ranks


def mask_texture(pages_bits, levels, *, directional=False):
    """Apportion the rounded page coverage among eight-connected parts by largest remainder."""
    import numpy as np
    from scipy.ndimage import generate_binary_structure, label

    bits = np.asarray(pages_bits, dtype=bool)
    log2 = size_log2_of(len(bits), MASK1_SIZE_LOG2_MIN)
    if bits.shape != (len(bits), len(bits)) or not 1 <= levels <= log2 - MASK1_SIZE_LOG2_MIN + 1:
        raise ValueError("MASK1 page shape or mip count is invalid")
    chain = [bits.astype(int).tolist()]
    neighbours = generate_binary_structure(bits.ndim, bits.ndim)
    for level in range(1, levels):
        block = 1 << level
        side = len(bits) // block
        blocks = bits.reshape(side, block, side, block)
        coverage = blocks.mean(axis=(1, 3))
        parts, count = label(coverage, neighbours)
        sums = np.bincount(parts.ravel(), weights=coverage.ravel(), minlength=count + 1)[1:]
        quotas = sums.astype(int)
        extra = round(sums.sum()) - quotas.sum()
        quotas[np.argsort(quotas - sums, kind="stable")[:extra]] += 1

        candidates = np.flatnonzero(parts)
        screen = bayer(side)
        ranks = mask_ranks(blocks, parts, coverage, screen) if directional else screen
        order = np.lexsort((screen.flat[candidates], ranks.flat[candidates],
                            -coverage.flat[candidates], parts.flat[candidates]))
        sizes = np.bincount(parts.ravel())[1:]
        starts = np.cumsum(sizes) - sizes
        mip = np.zeros_like(coverage, dtype=int)
        mip.flat[candidates[order]] = np.arange(len(order)) < np.repeat(starts + quotas, sizes)
        chain.append(mip.tolist())
    palette = [(0,) * TINT_RGB, (ONE,) * TINT_RGB]
    return Indexed((BYTE_MAX,) * TINT_RGB, palette, chain, MASK1)


def opaque_palette(samples):
    from PIL import Image

    return Image.fromarray(samples[None]).quantize(COLOURS)


def opaque_page(mask, pattern, levels, *, used=None):
    """Quantize an INDEX4 atlas from its occupied texels, with box-filtered mips."""
    import numpy as np
    from PIL import Image

    side = len(mask)
    max_levels = size_log2_of(side) - SIZE_LOG2_MIN + 1
    if mask.shape != (side, side) or pattern.shape != (*mask.shape, TINT_RGB) or not 1 <= levels <= max_levels:
        raise ValueError("INDEX4 page shape or mip count is invalid")
    if used is None:
        used = opaque_palette(pattern[mask])
    palette = used.getpalette()[:COLOURS * TINT_RGB]
    palette += [0] * (COLOURS * TINT_RGB - len(palette))
    colours = np.array(palette).reshape(COLOURS, TINT_RGB)
    chain = []
    rgb = pattern.astype(float)
    for level in range(levels):
        if level:
            side //= 2
            rgb = rgb.reshape(side, 2, side, 2, TINT_RGB).mean(axis=(1, 3))
        frame = Image.fromarray(np.rint(rgb).astype(np.uint8))
        chain.append(np.asarray(frame.quantize(palette=used, dither=Image.Dither.NONE)).tolist())
    return Indexed((BYTE_MAX,) * TINT_RGB, [tuple(colour) for colour in colours.tolist()], chain)


def display_luma(rgb):
    """Display-space luminance with the textured span's channel weights."""
    import numpy as np

    r, g, b, shift = read_defines(OWNER, "R3D_TEXTURE_LUMA_", ("R", "G", "B", "SHIFT"))
    return np.asarray(rgb) @ np.array([r, g, b]) / (1 << shift)


def entry_size(side, levels, masked=False):
    """LTEX bytes including its palette and all mip levels."""
    colours = MASK1_COLOURS if masked else COLOURS
    per_byte = MASK1_PER_BYTE if masked else INDEX4_PER_BYTE
    return HEADER.size + colours * PALETTE_STRIDE + sum((side >> level) ** 2 // per_byte for level in range(levels))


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

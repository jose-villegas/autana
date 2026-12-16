"""Colour textures (LTEX INDEX4): a source texture's albedo pattern around its mean, quantized to 16 colours, and the
range each channel of its palette reaches. Apart from texture_asset.py, which every card's mask goes through: a mesh's
bake key holds the code it runs, so a change here re-bakes textures and colours but no mesh."""
import dataclasses
import pathlib

from build.c_header import read_defines
from r3d.texture.texture_asset import (BYTE_MAX, COLOURS, INDEX4, SIZE_LOG2_MIN, TINT_RGB, Indexed, decode, pack_ltex,
                                       size_log2_of)

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_texture_range.h"
AT_RANGE, RANGE_ONE = read_defines(OWNER, "R3D_TEXTURE_", ("AT_RANGE", "RANGE_ONE"))
# The source's transfer, as obj.Texture linearises it: a pure power, so a display-space product is the
# display value of the linear product and the pattern multiplies a vertex colour exactly.
GAMMA = 2.2


@dataclasses.dataclass
class Pattern:
    indexed: Indexed
    reach: tuple  # r, g, b: what a palette byte of BYTE_MAX stands for, RANGE_ONE the pattern's display mean


def palette_factors(pattern):
    """The palette as (COLOURS, 3) factors of the pattern's mean."""
    import numpy as np

    return np.asarray(pattern.indexed.palette, dtype=np.float64) * pattern.reach / (BYTE_MAX * RANGE_ONE)


def material_texture(linear_rgb, size, tint=None):
    """`linear_rgb` (h, w, 3) linear albedo, as obj.Texture's level 0, as a Pattern `size` texels a side: each
    level box-filtered from the source in linear light, then in display space divided by the source's mean there
    (the span multiplies display values, so the pattern averages 1.0 on screen) and quantized with Floyd-Steinberg
    to level 0's palette. Each channel's range is its brightest level 0 texel, rounded up to the byte that holds it;
    a texel over BYTE_MAX / RANGE_ONE times the mean is cut to that. `tint` (r, g, b, 0..255) is the hue the colormap
    lights it with, the display mean of the texture when None."""
    import numpy as np
    from PIL import Image

    log2 = size_log2_of(size)
    rgb = np.asarray(linear_rgb, dtype=np.float64)[..., :TINT_RGB]
    mean = np.maximum((rgb ** (1.0 / GAMMA)).reshape(-1, TINT_RGB).mean(axis=0), np.finfo(np.float64).tiny)

    def level_pattern(side):
        channels = [Image.fromarray(rgb[..., k].astype(np.float32), mode="F").resize((side, side), Image.BOX)
                    for k in range(TINT_RGB)]
        linear = np.stack([np.asarray(channel, dtype=np.float64) for channel in channels], axis=2)
        return np.maximum(linear, 0.0) ** (1.0 / GAMMA) / mean

    full = level_pattern(size)
    reach = np.clip(np.ceil(full.max(axis=(0, 1)) * RANGE_ONE), 1, BYTE_MAX).astype(int)

    def image(pattern):
        share = np.rint(pattern * RANGE_ONE / reach * BYTE_MAX)
        return Image.fromarray(np.clip(share, 0, BYTE_MAX).astype(np.uint8), mode="RGB")

    first = image(full).quantize(COLOURS, dither=Image.Dither.FLOYDSTEINBERG)
    palette = first.getpalette()[:COLOURS * TINT_RGB]
    palette += [0] * (COLOURS * TINT_RGB - len(palette))
    levels = [np.asarray(first)]
    for level in range(1, log2 - SIZE_LOG2_MIN + 1):
        reduced = image(level_pattern(size >> level)).quantize(palette=first, dither=Image.Dither.FLOYDSTEINBERG)
        levels.append(np.asarray(reduced))
    if tint is None:
        tint = np.minimum(mean, 1.0) * BYTE_MAX
    indexed = Indexed(tuple(int(round(float(c))) for c in tint),
                      [tuple(palette[i * TINT_RGB:(i + 1) * TINT_RGB]) for i in range(COLOURS)],
                      [level.astype(int).tolist() for level in levels])
    return Pattern(indexed, tuple(reach.tolist()))


def pack_pattern(pattern):
    """The LTEX entry of a Pattern."""
    entry = bytearray(pack_ltex(pattern.indexed))
    entry[AT_RANGE:AT_RANGE + TINT_RGB] = bytes(pattern.reach)
    return bytes(entry)


def decode_pattern(entry):
    """The Pattern an LTEX entry holds."""
    indexed, reach = decode(entry), tuple(entry[AT_RANGE:AT_RANGE + TINT_RGB])
    if indexed.format != INDEX4 or not all(reach):
        raise ValueError("LTEX is not a colour pattern, or holds no range")
    return Pattern(indexed, reach)

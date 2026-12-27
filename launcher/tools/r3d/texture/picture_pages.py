"""Small pictures (a sign's face) packed onto shared INDEX4 pages.

A tile's sides are whole ALIGN texels and it starts on one, so each of the LEVELS stored levels holds whole texels of
one picture and needs no border. A page has one palette: a picture's colours over its own mean, channel by channel. The
renderer lights a page in its vertices' hue (render/texture/r3d_texture_tint.h), so a picture's vertices give back the
mean whatever page it is on. Pictures join a page while that costs no bytes and no picture's palette error grows by
more than LOSS."""
import itertools
from functools import cache
from typing import NamedTuple

import numpy as np

from build.c_header import read_define, read_defines
from r3d.texture import texture_asset
from r3d.texture.scaled_texture import SCALE_MAX, Scaled
from r3d.texture.texture_asset import BYTE_MAX, COLOURS, GAMMA, INDEX4_PER_BYTE, ONE, TINT_RGB

PAGE_SIDE = 128
# Of a tile step: a side that is whole steps long but for rounding error takes no step more.
SIDE_SPARE = 1e-6
LEVELS = 4
ALIGN = 1 << (LEVELS - 1)
# Display steps of 255, root mean square over a picture.
LOSS = 2.0
# A channel's brightest texel over its vertex colour, at most: past it the palette's steps are too coarse.
PEAK_SHIFT = 2
PEAK = BYTE_MAX / (ONE >> PEAK_SHIFT)
LUMA_R, LUMA_G, LUMA_B, LUMA_SHIFT, LIGHT_LEVELS = read_defines(
    texture_asset.OWNER, "R3D_TEXTURE_", ("LUMA_R", "LUMA_G", "LUMA_B", "LUMA_SHIFT", "LIGHT_LEVELS"))
UV_STEP = 1 / (1 << read_define(texture_asset.OWNER, "R3D_TEXTURE_UV_SHIFT"))
COLORMAP_BYTES = 2 * LIGHT_LEVELS * COLOURS  # RGB565
LUMA = np.array([LUMA_R, LUMA_G, LUMA_B]) / (1 << LUMA_SHIFT)
KMEANS_ROUNDS = 8
# Colours are told apart by brightness and by blue and red less it, those two weighing this much: channel by channel, a
# dark yellow is next to a dark grey.
HUE = 1.25
SEEN = np.array([LUMA, HUE * (np.array([0, 0, 1]) - LUMA), HUE * (np.array([1, 0, 0]) - LUMA)])
# The renderer dithers a triangle between two light levels in this many steps (r3d_span_textured.c).
DITHER_STEPS = 16
# Display steps a channel of a vertex colour moves at most to stand on a level.
NUDGE = 4


class Place(NamedTuple):
    page: int
    x: int
    y: int
    width: int
    height: int


class Packed(NamedTuple):
    pages: list        # scaled_texture.Scaled, its tint the pictures' mean hue: what a dark triangle draws in
    places: list       # a Place per picture
    means: np.ndarray  # (pictures, 3) the display colour, 0..255, its vertices take under white: its mean, a channel
                       # raised to its peak over PEAK


class _Fit(NamedTuple):
    palette: np.ndarray  # (COLOURS, 3) uint8
    scale: int
    errors: np.ndarray   # each member's palette error


def tile_sides(size, texel):
    """(width, height) of the tile for a picture `size` (width, height) long, its texels no longer than `texel`; one
    longer than a page is scaled to fit, both sides alike."""
    texel = max(texel, max(size) / PAGE_SIDE)
    return tuple(int(np.clip(np.ceil(side / texel / ALIGN - SIDE_SPARE), 1, PAGE_SIDE // ALIGN)) * ALIGN for side in size)


def place_texels(place, across):
    """The page texels of the points `across` a picture, (n, 2) shares of its width and height from its top left. They
    stay in the tile: its right and bottom edges are the next one's first texel."""
    size = np.array([place.width, place.height])
    return np.array([place.x, place.y]) + np.clip(across, 0.0, 1.0 - UV_STEP / size) * size


def _levels(picture):
    """`picture`'s LEVELS display images, 0..255, each box-filtered from the last in linear light."""
    levels = [np.asarray(picture, dtype=np.float64)]
    while len(levels) < LEVELS:
        h, w = levels[-1].shape[:2]
        levels.append(levels[-1].reshape(h // 2, 2, w // 2, 2, TINT_RGB).mean(axis=(1, 3)))
    return [BYTE_MAX * np.maximum(level, 0.0) ** (1.0 / GAMMA) for level in levels]


def _quantized(pattern, palette, mean):
    """Each texel's nearest palette entry as drawn over the vertex colour `mean`."""
    apart = np.linalg.norm((pattern.reshape(-1, 1, TINT_RGB) - palette.astype(np.float64)) * mean @ SEEN.T, axis=2)
    return apart.argmin(axis=1).reshape(pattern.shape[:-1])


def _fit(patterns, means):
    """The _Fit of tiles whose levels over their own vertex colours `means` are `patterns`."""
    from PIL import Image

    peak = max(level.max() for levels in patterns for level in levels)
    scale = 0
    while scale < SCALE_MAX and peak * (ONE >> scale) > BYTE_MAX:
        scale += 1
    unit = ONE >> scale
    # Each picture counts the same whatever its size, and a channel as bright as the pictures draw it.
    share = max(len(levels[0].reshape(-1, TINT_RGB)) for levels in patterns)
    texels = np.concatenate([np.resize(levels[0].reshape(-1, TINT_RGB), (share, TINT_RGB)) for levels in patterns])
    weight = means.mean(axis=0)
    seen = texels * weight @ SEEN.T
    low = seen.min(axis=0)
    step = max(np.ptp(seen, axis=0).max() / BYTE_MAX, 1e-9)
    strip = Image.fromarray(np.rint((seen - low) / step).astype(np.uint8)[None])
    found = strip.quantize(COLOURS, method=Image.Quantize.MEDIANCUT, kmeans=KMEANS_ROUNDS,
                           dither=Image.Dither.NONE).getpalette()[:COLOURS * TINT_RGB]
    drawn = np.array(found + [0] * (COLOURS * TINT_RGB - len(found))).reshape(COLOURS, TINT_RGB)
    drawn = (drawn * step + low) @ np.linalg.inv(SEEN).T
    palette = np.clip(np.rint(drawn / weight * unit), 0, BYTE_MAX).astype(np.uint8)
    errors = [np.sqrt((((palette[_quantized(levels[0] * unit, palette, mean)] / unit - levels[0]) * mean) ** 2).mean())
              for levels, mean in zip(patterns, means)]
    return _Fit(palette, scale, np.array(errors))


def _corners(sizes, side):
    """Each (width, height)'s corner on a `side` page, the longest first at the first free place down then across, or
    None when they do not fit."""
    taken = np.zeros((side // ALIGN,) * 2, dtype=bool)
    corners = [None] * len(sizes)
    for i in sorted(range(len(sizes)), key=lambda i: (-max(sizes[i]), -min(sizes[i]), i)):
        width, height = (length // ALIGN for length in sizes[i])
        if max(width, height) > len(taken):
            return None
        free = ~np.lib.stride_tricks.sliding_window_view(taken, (height, width)).any(axis=(2, 3))
        if not free.any():
            return None
        x, y = np.argwhere(free.T)[0]
        taken[y:y + height, x:x + width] = True
        corners[i] = int(x) * ALIGN, int(y) * ALIGN
    return corners


def _smallest(sizes):
    """(side, corners) of the smallest page holding `sizes`, or None past PAGE_SIDE."""
    side = 2 * ALIGN
    while side <= PAGE_SIDE:
        corners = _corners(sizes, side)
        if corners is not None:
            return side, corners
        side *= 2
    return None


def _page_cost(sizes):
    """Bytes of the smallest page holding `sizes` and of the colormap it needs in RAM, or None past PAGE_SIDE."""
    found = _smallest(sizes)
    return None if found is None else (sum((found[0] >> level) ** 2 for level in range(LEVELS)) // INDEX4_PER_BYTE
                                       + COLORMAP_BYTES)


def _on_a_level(mean):
    """The whole colour nearest `mean` whose luminance is a light level and part of one dither step more, clear of
    rounding on either side. White is the top level, which clamps."""
    steps = np.stack(np.meshgrid(*[np.arange(-NUDGE, NUDGE + 1)] * TINT_RGB, indexing="ij"), axis=-1).reshape(-1, TINT_RGB)
    near = np.rint(mean) + steps
    near = near[((near >= 1) & (near <= BYTE_MAX)).all(axis=1)]
    over = near @ LUMA * (LIGHT_LEVELS - 1) / BYTE_MAX % 1.0 * DITHER_STEPS
    flat = near[((over > 0.1) & (over < 0.9)) | (near == BYTE_MAX).all(axis=1)]
    return flat[((flat - mean) ** 2).sum(axis=1).argmin()] if len(flat) else np.rint(mean)


def picture_pages(pictures, loss=LOSS, lit=False):
    """The Packed of `pictures`, each (height, width, 3) linear with sides tile_sides() gives.
    `lit` ones already hold their light, so their vertices keep their means, moved onto a light level: a flat wall
    draws without dither."""
    for picture in pictures:
        if any(side % ALIGN or not 0 < side <= PAGE_SIDE for side in np.shape(picture)[:2]):
            raise ValueError(f"a {np.shape(picture)[1]} x {np.shape(picture)[0]} picture is no page tile")
    known, own = {}, []
    for picture in pictures:
        picture = np.asarray(picture, dtype=np.float64)
        own.append(known.setdefault((picture.shape, picture.tobytes()), len(known)))
    first = [own.index(k) for k in range(len(known))]
    shown = [_levels(pictures[i]) for i in first]
    means = np.array([np.maximum(levels[0].mean(axis=(0, 1)), levels[0].max(axis=(0, 1)) / PEAK) for levels in shown])
    means = np.maximum(means.reshape(-1, TINT_RGB), 1.0)
    if lit:
        means = np.array([_on_a_level(mean) for mean in means])
    patterns = [[level / mean for level in levels] for levels, mean in zip(shown, means)]
    sizes = [levels[0].shape[1::-1] for levels in shown]

    fits = {}

    def fit(group):
        if group not in fits:
            fits[group] = _fit([patterns[i] for i in group], means[list(group)])
        return fits[group]

    @cache
    def joined(a, b):
        """(the largest growth of a palette error, the members) of the groups `a` and `b` on one page, or None where it
        costs bytes or more than `loss`."""
        both = tuple(sorted(a + b))
        cost = _page_cost([sizes[i] for i in both])
        if cost is None or cost > sum(_page_cost([sizes[i] for i in group]) for group in (a, b)):
            return None
        worst = (fit(both).errors - alone[list(both)]).max()
        return (worst, both) if worst <= loss else None

    groups = [(i,) for i in range(len(shown))]
    alone = np.array([fit(group).errors[0] for group in groups])
    while True:
        joins = [(*found, a, b) for a, b in itertools.combinations(range(len(groups)), 2)
                 if (found := joined(groups[a], groups[b])) is not None]
        if not joins:
            break
        _, both, a, b = min(joins)
        groups = [group for k, group in enumerate(groups) if k not in (a, b)] + [both]
    groups.sort()

    pages, places = [], [None] * len(shown)
    for number, group in enumerate(groups):
        side, corners = _smallest([sizes[i] for i in group])
        palette, scale, _ = fit(group)
        levels = [np.zeros((side >> level,) * 2, dtype=int) for level in range(LEVELS)]
        for i, (x, y) in zip(group, corners):
            width, height = sizes[i]
            places[i] = Place(number, x, y, width, height)
            for level, texels in enumerate(levels):
                texels[y >> level:(y + height) >> level, x >> level:(x + width) >> level] = _quantized(
                    patterns[i][level] * (ONE >> scale), palette, means[i])
        hue = (means[list(group)] / (means[list(group)] @ LUMA)[:, None]).mean(axis=0)
        pages.append(Scaled(texture_asset.Indexed(
            tuple(int(c) for c in np.rint(BYTE_MAX * hue / hue.max())), [tuple(int(c) for c in row) for row in palette],
            [texels.tolist() for texels in levels]), scale, always=True))
    return Packed(pages, [places[k] for k in own], means[own])

"""Raster coverage and depth in orthographic image space."""

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt
from scipy.spatial import ConvexHull

# Pixels of triangle bounding boxes rasterised at once.
DEPTH_BATCH_PIXELS = 1 << 19
DEPTH_EDGE_TOLERANCE = 1e-6
PIXEL_HALF = 0.5
# A spill ignores its farthest 5% of pixels, and a thickness its thinnest 90%.
SPILL_PERCENTILE = 95
THICKNESS_PERCENTILE = 90


def polygon_mask(pixels, side):
    """Rasterise projected triangles into a square coverage mask."""
    image = Image.new("1", (side, side))
    draw = ImageDraw.Draw(image)
    for triangle in pixels.reshape(-1, 6).tolist():
        draw.polygon(triangle, fill=1)
    return np.asarray(image)


def polygon_depth(pixels, depths, side, *, conservative=False):
    """Rasterise both nearest depths, optionally sampling edges crossing each pixel."""
    front = np.full(side * side, np.inf)
    back = np.full(side * side, -np.inf)
    a, b, c = np.moveaxis(pixels, 1, 0)
    ab, ac = b - a, c - a
    area = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
    reach = PIXEL_HALF if conservative else 0.0
    low = np.maximum(np.ceil(pixels.min(axis=1) - 0.5 - reach), 0).astype(int)
    high = np.minimum(np.floor(pixels.max(axis=1) - 0.5 + reach), side - 1).astype(int)
    widths, heights = np.maximum(high - low + 1, 0).T
    visible = np.flatnonzero((conservative | (area != 0)) & (widths > 0) & (heights > 0))
    batch = np.cumsum(widths[visible] * heights[visible]) // DEPTH_BATCH_PIXELS
    for indices in np.split(visible, np.flatnonzero(np.diff(batch)) + 1):
        sizes = widths[indices] * heights[indices]
        starts = np.cumsum(sizes) - sizes
        tri = np.repeat(indices, sizes)
        offset = np.arange(len(tri)) - np.repeat(starts, sizes)
        y, x = np.divmod(offset, widths[tri])
        x += low[tri, 0]
        y += low[tri, 1]

        samples = np.column_stack((x, y)) + 0.5
        dx, dy = (samples - a[tri]).T
        denom = np.where(area[tri] != 0, area[tri], 1)
        u = (dx * ac[tri, 1] - dy * ac[tri, 0]) / denom
        v = (ab[tri, 0] * dy - ab[tri, 1] * dx) / denom
        w = 1 - u - v
        inside = ((area[tri] != 0) & (u >= -DEPTH_EDGE_TOLERANCE)
                  & (v >= -DEPTH_EDGE_TOLERANCE) & (w >= -DEPTH_EDGE_TOLERANCE))
        dst = y * side + x
        za, zb, zc = depths[tri[inside]].T
        depth = w[inside] * za + u[inside] * zb + v[inside] * zc
        np.minimum.at(front, dst[inside], depth)
        np.maximum.at(back, dst[inside], depth)
        if conservative:
            _edge_depth(samples[~inside], pixels[tri[~inside]], depths[tri[~inside]], dst[~inside], front, back)
    return front.reshape(side, side), back.reshape(side, side)


def _edge_depth(samples, corners, depths, dst, front, back):
    # Edge-on triangles and subpixel strips still cover the pixels their edges pass through.
    for a, b in ((0, 1), (1, 2), (2, 0)):
        edge = corners[:, b] - corners[:, a]
        delta = samples - corners[:, a]
        varying = edge != 0
        start = np.divide(delta - PIXEL_HALF, edge, out=np.full_like(edge, -np.inf), where=varying)
        end = np.divide(delta + PIXEL_HALF, edge, out=np.full_like(edge, np.inf), where=varying)
        enter = np.maximum(np.minimum(start, end).max(axis=1), 0)
        leave = np.minimum(np.maximum(start, end).min(axis=1), 1)
        hit = (enter <= leave) & np.all(varying | (np.abs(delta) <= PIXEL_HALF), axis=1)
        step = depths[hit, b] - depths[hit, a]
        first = depths[hit, a] + enter[hit] * step
        last = depths[hit, a] + leave[hit] * step
        np.minimum.at(front, dst[hit], np.minimum(first, last))
        np.maximum.at(back, dst[hit], np.maximum(first, last))


def mask_iou(source, drawn):
    union = np.count_nonzero(source | drawn)
    return float(np.count_nonzero(source & drawn) / union) if union else 1.0


def outline_thickness(mask):
    """Twice the distance from the inside to the outline that the thickest part of the mask reaches, in pixels."""
    inside = distance_transform_edt(mask)[mask]
    return 2 * float(np.percentile(inside, THICKNESS_PERCENTILE)) if len(inside) else 0.0


def outline_fill(mask) -> float:
    """Fraction of the convex hull of the covered pixel squares that is covered."""
    pixels = np.argwhere(mask)
    if not len(pixels):
        return 0.0
    corners = pixels[:, None] + ((0, 0), (0, 1), (1, 0), (1, 1))
    return float(len(pixels) / ConvexHull(corners.reshape(-1, 2)).volume)


def coverage_width(mask):
    """Covered area per pixel of longest span."""
    pixels = np.nonzero(mask)
    return len(pixels[0]) / (np.ptp(pixels, axis=1).max() + 1) if len(pixels[0]) else 0.0


def outline_spill(away, drawn):
    """How far, in pixels, the drawn mask reaches outside the source mask; `away` is each pixel's distance
    to the source mask. Drawing less than the source spills nothing."""
    spill = away[drawn & (away > 0)]
    return float(np.percentile(spill, SPILL_PERCENTILE)) if len(spill) else 0.0

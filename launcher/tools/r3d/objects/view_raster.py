"""Raster coverage and depth in orthographic image space."""

import ctypes
import functools
import pathlib

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt
from scipy.spatial import ConvexHull

from native.shared_library import build_shared, find_compiler
from r3d import log

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE / "view_depth.c"
CACHE = HERE.parent / ".cache"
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


@functools.cache
def load_library():
    """Load the compiled depth rasteriser, building the shared cache if necessary."""
    lib = build_shared("view_depth", CACHE, (SOURCE,), find_compiler("CC", ("cc", "gcc", "clang"), "C"),
                       flags=("-ffp-contract=off",), libraries=("-lm",), log=log)
    pointer = ctypes.c_void_p
    lib.view_depth_draw.restype = None
    lib.view_depth_draw.argtypes = pointer, pointer, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, pointer, pointer
    return lib


def polygon_depth(pixels, depths, side, *, conservative=False):
    """Rasterise both nearest depths, optionally sampling edges crossing each pixel."""
    pixels = np.ascontiguousarray(pixels, dtype=np.float64).reshape(-1, 3, 2)
    depths = np.ascontiguousarray(depths, dtype=np.float64).reshape(-1, 3)
    if len(pixels) != len(depths):
        raise ValueError("each triangle needs three depths")
    front = np.full((side, side), np.inf)
    back = np.full((side, side), -np.inf)
    load_library().view_depth_draw(pixels.ctypes.data, depths.ctypes.data, len(pixels), side, conservative,
                                   front.ctypes.data, back.ctypes.data)
    return front, back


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

"""Rasterize wall planes and locate enclosed uncovered regions."""

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from r3d.cards.openings.walls import WallPlane

# Wall-mask texel side in metres.
RASTER = 0.05
# Smallest opening area, in square metres.
MIN_AREA = 0.20 ** 2
# Closing radius in texels to seal hairline gaps.
CLOSE = 2
# Border around the projected wall raster, in texels.
BORDER = 1
# Largest wall raster to allocate.
MAX_PIXELS = 40_000_000
# How far behind the wall an opening extends, in metres.
DEPTH = 6.0


@dataclass(frozen=True)
class Hole:
    plane: WallPlane
    box: tuple[float, float, float, float]
    mask: np.ndarray
    res: float

    def contains(self, uv: np.ndarray, slack: float = 0.) -> np.ndarray:
        """Mask membership in wall coordinates, with optional square dilation."""
        x, y = np.floor((uv - self.box[:2]) / self.res).astype(int).T
        radius = int(np.ceil(slack / self.res))
        mask = self.mask
        if radius:
            mask = ndimage.maximum_filter(np.pad(mask, radius), size=2 * radius + 1)
            x, y = x + radius, y + radius
        height, width = mask.shape
        inside = (x >= 0) & (x < width) & (y >= 0) & (y < height)
        inside[inside] = mask[y[inside], x[inside]]
        return inside


def wall_holes(src, plane: WallPlane) -> list[Hole]:
    """Every sufficiently large gap bounded on all sides by the rasterized wall."""
    res = RASTER * plane.unit
    points = src.p[src.tri_v[plane.tris]]
    uv = points @ np.stack([plane.u, plane.v], axis=1)
    lo = uv.min(axis=(0, 1))
    pixels = (uv - lo) / res + BORDER
    width, height = np.ceil(pixels.max(axis=(0, 1))).astype(int) + BORDER
    if width * height > MAX_PIXELS:
        return []
    canvas = Image.new('1', (int(width), int(height)))
    draw = ImageDraw.Draw(canvas)
    for triangle in pixels:
        draw.polygon([tuple(point) for point in triangle], fill=1)
    covered = ndimage.binary_closing(np.asarray(canvas), iterations=CLOSE)
    labels, _ = ndimage.label(~covered)
    border = set(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    sizes = np.bincount(labels.ravel())
    holes = []
    for index, region in enumerate(ndimage.find_objects(labels), start=1):
        if region is None or index in border or sizes[index] * RASTER ** 2 < MIN_AREA:
            continue
        y, x = region
        bounds = (np.array([x.start, y.start, x.stop, y.stop]) - BORDER) * res + np.tile(lo, 2)
        holes.append(Hole(plane, tuple(bounds.tolist()), labels[region] == index, res))
    return holes

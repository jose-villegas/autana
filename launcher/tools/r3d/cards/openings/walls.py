"""Group nearly vertical opaque faces into overlapping azimuth and offset bins."""

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from r3d import log
from r3d.geometry import face_normals
from r3d.obj import alpha_tested

# Largest vertical normal component of a wall face.
VERTICAL_LIMIT = 0.1
# One azimuth bin, pooled with its immediate neighbours.
AZIMUTH_STEP = np.radians(1.0)
# Width of an offset histogram bin in metres.
OFFSET_STEP = 0.01
# Half thickness of the offset window in metres.
LAYER = 0.03
# Least face area that supports a wall plane, in square metres.
MIN_AREA = 2.0


@dataclass(frozen=True)
class WallPlane:
    n: np.ndarray
    d0: float
    u: np.ndarray
    v: np.ndarray
    tris: np.ndarray
    unit: float

    def depth(self, points: np.ndarray) -> np.ndarray:
        """Signed depth behind the wall, with a fixed-order coordinate contraction."""
        return self.d0 - np.einsum("...i,i->...", points, self.n)

    def uv(self, points: np.ndarray) -> np.ndarray:
        """Project points onto the wall raster axes without a BLAS reduction."""
        return np.einsum("...i,ji->...j", points, np.stack((self.u, self.v)))


def wall_planes(src, unit: float) -> list[WallPlane]:
    """Wall planes in descending azimuth support, with each face assigned at most once."""
    normals, area = face_normals(src.p, src.tri_v)
    centres = src.p[src.tri_v].mean(axis=1)
    opaque = ~alpha_tested(src.textures)[src.tri_m]
    free = (np.abs(normals[:, 1]) < VERTICAL_LIMIT) & (area > 0) & opaque
    count = round(2 * np.pi / AZIMUTH_STEP)
    azimuth = np.arctan2(normals[:, 2], normals[:, 0])
    bins = np.round(azimuth / AZIMUTH_STEP).astype(int) % count
    support = np.bincount(bins[free], weights=area[free], minlength=count)
    minimum = MIN_AREA * unit ** 2
    radius = round(LAYER / OFFSET_STEP)
    window = np.ones(2 * radius + 1)
    planes = []
    for index in np.argsort(-support):
        if support[index] < minimum:
            break
        neighbours = (index + np.arange(-1, 2)) % count
        pool = np.flatnonzero(free & np.isin(bins, neighbours))
        if area[pool].sum() < minimum:
            continue
        angle = index * AZIMUTH_STEP
        axis = np.array([np.cos(angle), 0, np.sin(angle)])
        offsets = np.einsum("ij,j->i", centres[pool], axis)
        while len(pool):
            rows = ((offsets - offsets.min()) / (OFFSET_STEP * unit)).astype(int)
            hist = np.bincount(rows, weights=area[pool])
            peaks = ndimage.convolve1d(hist, window, mode='constant')
            peak = np.argmax(peaks)
            if peaks[peak] < minimum:
                break
            take = np.abs(rows - peak) <= radius
            tris = pool[take]
            free[tris] = False
            pool, offsets = pool[~take], offsets[~take]
            n = (area[tris, None] * normals[tris]).sum(axis=0)
            n[1] = 0
            n /= np.linalg.norm(n, axis=0)
            u = np.array([-n[2], 0, n[0]])
            v = np.array([0., 1., 0.])
            # A detached relief can outweigh its supporting skin in triangle count.
            vertices = src.p[src.tri_v[tris]]
            uv = vertices @ np.stack((u, v)).T
            border = ((uv == uv.min(axis=(0, 1))) | (uv == uv.max(axis=(0, 1)))).any(axis=(1, 2))
            d0 = float(np.median(centres[tris[border]] @ n))
            tris = tris[(np.abs(vertices @ n - d0) <= LAYER * unit).any(axis=1)]
            if not len(tris):
                continue
            planes.append(WallPlane(n, d0, u, v, tris, unit))
    log(f"openings walls: {len(planes)} planes")
    return planes

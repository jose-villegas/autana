"""Capture reference-lit texels at the plane of an opening card."""

import numpy as np

from r3d.cards.bake import MIN_TEXELS, SUPERSAMPLES, texel_grid
from r3d.cards.openings.pockets import Pocket
from r3d.cards.pages import PAGE_CONTENT_SIDE
from r3d.poses import focal_px
from r3d.reference_render import shade_rays


def texel_size(pocket: Pocket, size: tuple[int, int], lens: float) -> float:
    """One camera pixel at the card from the nearest street eye that sees the opening."""
    plane = pocket.hole.plane
    lo_u, lo_v, hi_u, hi_v = pocket.hole.box
    centre = ((lo_u + hi_u) / 2 * plane.u + (lo_v + hi_v) / 2 * plane.v +
              (plane.d0 - pocket.card_depth) * plane.n)
    return float(np.linalg.norm(pocket.nearest_eye - centre) / focal_px(*size, lens))


def capture(pocket: Pocket, source, job, scene, texel: float) -> tuple[np.ndarray, np.ndarray]:
    """The opening mask resampled at texel centres and the inward rays' mean lit RGB."""
    hole = pocket.hole
    plane = hole.plane
    lo, hi = np.asarray(hole.box).reshape(2, 2)
    extent = hi - lo
    width, height = np.clip(np.ceil(extent / texel), MIN_TEXELS, PAGE_CONTENT_SIDE).astype(int)
    uv = lo + texel_grid(width, height, SUPERSAMPLES) * extent
    origins = (uv[:, :1] * plane.u + uv[:, 1:] * plane.v + (plane.d0 - pocket.card_depth) * plane.n)
    directions = np.broadcast_to(-plane.n, origins.shape)
    linear, *_ = shade_rays(source, job, scene, origins, directions)
    linear = linear.reshape(height, SUPERSAMPLES, width, SUPERSAMPLES, -1).mean(axis=(1, 3))
    mask = hole.contains(lo + texel_grid(width, height) * extent).reshape(height, width)
    linear[~mask] = 0.
    return mask, linear

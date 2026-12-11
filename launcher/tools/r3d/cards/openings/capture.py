"""Capture reference-lit texels at the plane of an opening card."""

import numpy as np

from r3d.cards.bake import MIN_TEXELS, SUPERSAMPLES
from r3d.cards.openings.pockets import Pocket
from r3d.cards.openings.rims import polygon
from r3d.poses import focal_px
from r3d.reference_render import shade_rays

# The cap budgets 189k captured texels across 69 openings on the measured facade.
MAX_TEXELS = 96
# Sample the path at the display frame interval.
PATH_STEP_MS = 16


def texel_grid(width, height, samples=1):
    """Row-major texel or subsample centres in the unit square."""
    x = (np.arange(width * samples) + 0.5) / (width * samples)
    y = (np.arange(height * samples) + 0.5) / (height * samples)
    return np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)


def texel_size(pocket: Pocket, size: tuple[int, int], lens: float) -> float:
    """One camera pixel at the card from the nearest eye that sees the opening."""
    return float(np.linalg.norm(pocket.nearest_eye - pocket.centre) / focal_px(*size, lens))


def rim_mask(pocket, width, height, samples=1):
    """The rim footprint in card texels, with any wall islands cut out."""
    lo, hi = pocket.box.reshape(2, 2)
    uv = lo + texel_grid(width, height, samples) * (hi - lo)
    mask = np.zeros(len(uv), dtype=bool)
    for loop in pocket.rim.polygons:
        mask ^= polygon(loop).contains_points(uv)
    return mask.reshape(height * samples, width * samples)


def capture(pocket: Pocket, source, job, scene, texel: float):
    """Average frontal shaded samples, filling misses from the hits inside the rim."""
    plane = pocket.hole.plane
    lo, hi = pocket.box.reshape(2, 2)
    span = hi - lo
    pitch = np.clip(texel, span.max() / MAX_TEXELS, span.max() / MIN_TEXELS)
    width, height = np.clip(np.ceil(span / pitch), 1, MAX_TEXELS).astype(int)
    uv = lo + texel_grid(width, height, SUPERSAMPLES) * span
    origins = uv @ np.array([plane.u, plane.v]) + (plane.d0 - pocket.card_depth) * plane.n
    directions = np.broadcast_to(-plane.n, origins.shape)
    inside = rim_mask(pocket, width, height, SUPERSAMPLES).ravel()
    linear, covered, *_ = shade_rays(source, job, scene, origins[inside], directions[inside])
    hits = covered.astype(bool)
    samples = np.zeros((len(uv), linear.shape[-1]))
    if hits.any():
        samples[:] = linear[hits].mean(axis=0)
        samples[np.flatnonzero(inside)[hits]] = linear[hits]
    return samples.reshape(height, SUPERSAMPLES, width, SUPERSAMPLES, -1).mean(axis=(1, 3))

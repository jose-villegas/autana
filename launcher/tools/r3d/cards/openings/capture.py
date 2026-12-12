"""Capture reference-lit texels in a plane-aligned slab."""

from copy import copy

import numpy as np

from r3d.cards.bake import KEEP_COVERAGE, MIN_TEXELS, SUPERSAMPLES
from r3d.cards.openings.pockets import Pocket
from r3d.cards.openings.rims import polygon as polygon_path
from r3d.mesh_source import with_triangles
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
    pitch = np.linalg.norm(pocket.nearest_eye - pocket.centre) / focal_px(*size, lens)
    span = np.ptp(pocket.box.reshape(2, 2), axis=0).max()
    minimum = np.nextafter(span / MAX_TEXELS, np.inf)
    return float(np.clip(pitch, minimum, span / MIN_TEXELS))


def rim_mask(loops, width, height, samples=1):
    """The rim footprint in card texels, with any wall islands cut out."""
    uv = loops[0].min(axis=0) + texel_grid(width, height, samples) * np.ptp(loops[0], axis=0)
    mask = np.zeros(len(uv), dtype=bool)
    for loop in loops:
        mask ^= polygon_path(loop).contains_points(uv)
    return mask.reshape(height * samples, width * samples)


def _slab_source(source, reach, triangles):
    """Restrict the primary rays and leave device lighting rays on the full mesh."""
    masked = copy(source)
    if triangles is not None:
        hidden = np.ones(len(source.tri_v), dtype=bool)
        hidden[triangles] = False
        hidden |= getattr(source, "camera_hidden", False)
        twin = source.twin
        if twin is not None:
            twin = np.where((twin >= 0) & ~hidden[twin], twin, -1)
        masked = with_triangles(source, source.tri_v, source.tri_t, source.tri_m, camera_hidden=hidden, twin=twin)
    if np.isfinite(reach):
        query = source.intersector

        def bounded_rays(origins, directions):
            ray = query.rays(origins, directions)
            ray.maxt = query.mi.Float(reach)
            return ray

        masked.intersector = copy(query)
        masked.intersector.rays = bounded_rays
    return masked


def _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles):
    span = np.ptp(polygon[0], axis=0)
    width, height = np.maximum(1, np.ceil(span / texel)).astype(int)
    uv = polygon[0].min(axis=0) + texel_grid(width, height, SUPERSAMPLES) * span
    near, far = depth_range
    origins = uv @ np.array([plane.u, plane.v]) + (plane.d0 - near) * plane.n
    directions = np.broadcast_to(-plane.n, origins.shape)
    inside = np.flatnonzero(rim_mask(polygon, width, height, SUPERSAMPLES))
    if triangles is not None or np.isfinite(far):
        source = _slab_source(source, far - near, triangles)
    linear, covered, *_ = shade_rays(source, job, scene, origins[inside], directions[inside])
    layout = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    valid = covered.astype(bool)
    hit_indices = inside[valid]
    hits = np.zeros(len(uv), dtype=bool)
    hits[hit_indices] = True
    samples = np.zeros((len(uv), linear.shape[-1]))
    samples[hit_indices] = linear[valid]
    return samples.reshape(*layout, -1), hits.reshape(layout)


def capture(plane, polygon, depth_range, texel, source, job, scene, triangles=None):
    """Linear RGB averaged over hits, with a majority-hit mask per texel."""
    samples, hits = _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles)
    count = hits.sum(axis=(1, 3))
    rgb = samples.sum(axis=(1, 3)) / np.maximum(count[..., None], 1)
    return rgb, hits.mean(axis=(1, 3)) >= KEEP_COVERAGE


def capture_opaque(plane, polygon, depth_range, texel, source, job, scene, triangles=None):
    """Fill missed subsamples with the picture's mean hit colour before downsampling."""
    samples, hits = _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles)
    if hits.any():
        samples[~hits] = samples[hits].mean(axis=0)
    return samples.mean(axis=(1, 3))

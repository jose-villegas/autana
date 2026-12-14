"""Capture reference-lit texels in a plane-aligned slab."""

from copy import copy

import numpy as np

from r3d import log
from r3d.cards.bake import KEEP_COVERAGE, MIN_TEXELS, SUPERSAMPLES
from r3d.cards.openings.pockets import Pocket
from r3d.cards.openings.rims import polygon as polygon_path
from r3d.cards.pages import PAGE_CONTENT_SIDE
from r3d.mesh_source import with_triangles
from r3d.poses import focal_px
from r3d.reference_render import shade_rays

# Bound the longest side so a nearby probe cannot exhaust the texture page budget.
MAX_TEXELS = 96


def texel_grid(width, height, samples=1):
    """Row-major texel or subsample centres in the unit square."""
    x = (np.arange(width * samples) + 0.5) / (width * samples)
    y = (np.arange(height * samples) + 0.5) / (height * samples)
    return np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)


def _capture_frame(corners):
    axes = corners[[1, -1]] - corners[0]
    return axes, np.linalg.norm(axes, axis=1)


def texel_size(pocket: Pocket, size: tuple[int, int], lens: float, slot=None, *, choice=None) -> float:
    """One camera pixel at the card from the nearest probe eye that sees the opening."""
    probe_pixel = np.linalg.norm(pocket.nearest_eye - pocket.centre) / focal_px(*size, lens)
    span = np.ptp(pocket.aperture @ pocket.axes.T, axis=0).max()
    minimum = np.nextafter(span / MAX_TEXELS, np.inf)
    maximum = span / MIN_TEXELS
    pitch = np.clip(probe_pixel, minimum, maximum)
    _, sides = _capture_frame(pocket.loops[0])
    if sides.max() / pitch > PAGE_CONTENT_SIDE:
        pitch = np.nextafter(sides.max() / PAGE_CONTENT_SIDE, np.inf)
        bound = "page"
    elif probe_pixel < minimum:
        bound = "MAX_TEXELS"
    elif probe_pixel > maximum:
        bound = "MIN_TEXELS"
    else:
        bound = "none"
    fields = dict(probe_pixel=float(probe_pixel), pitch=float(pitch),
                  pitch_ratio=float(pitch / probe_pixel) if probe_pixel else None, pitch_bound=bound)
    if choice is not None:
        choice.update(fields)
    if slot is not None:
        log(f"opening card {slot}: " + " ".join(f"{key}={value}" for key, value in fields.items()))
    return float(pitch)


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


def _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles, *, opaque=False):
    corners = polygon[0]
    axes, span = _capture_frame(corners)
    width, height = np.maximum(1, np.ceil(span / texel)).astype(int)
    if opaque and max(width, height) > PAGE_CONTENT_SIDE:
        raise ValueError(f"opening capture exceeds one page at pitch {texel}")
    uv = corners[0] + texel_grid(width, height, SUPERSAMPLES) @ axes
    near, far = depth_range
    origins = uv @ np.array([plane.u, plane.v]) + (plane.d0 - near) * plane.n
    directions = np.broadcast_to(-plane.n, origins.shape)
    if triangles is not None or np.isfinite(far):
        source = _slab_source(source, far - near, triangles)
    linear, covered, *surface = shade_rays(source, job, scene, origins, directions)
    layout = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    hits = covered.astype(bool)
    if opaque and surface:
        # A proud frame can shadow a whole strip. Preserve authored black materials.
        unlit = (surface[0] > 0).any(axis=1) & ~(linear > 0).any(axis=1)
        if (hits & ~unlit).any():
            hits &= ~unlit
    samples = np.where(hits[:, None], linear, 0.)
    return samples.reshape(*layout, -1), hits.reshape(layout)


def capture(plane, polygon, depth_range, texel, source, job, scene, triangles=None):
    """Linear RGB averaged over hits, with a majority-hit mask per texel."""
    samples, hits = _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles)
    count = hits.sum(axis=(1, 3))
    rgb = samples.sum(axis=(1, 3)) / np.maximum(count[..., None], 1)
    return rgb, hits.mean(axis=(1, 3)) >= KEEP_COVERAGE


def capture_opaque(plane, polygon, depth_range, texel, source, job, scene, triangles=None):
    """Fill missed and unlit samples with the picture's mean hit colour before downsampling."""
    samples, hits = _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles, opaque=True)
    if hits.any():
        samples[~hits] = samples[hits].mean(axis=0)
    return samples.mean(axis=(1, 3))

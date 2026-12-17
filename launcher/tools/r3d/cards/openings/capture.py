"""Capture reference-lit texels in a plane-aligned slab."""

from copy import copy

import numpy as np

from r3d import log
from r3d.cards.bake import KEEP_COVERAGE, SUPERSAMPLES
from r3d.cards.openings.pockets import Pocket
from r3d.cards.openings.rims import polygon as polygon_path
from r3d.cards.pages import PAGE_CONTENT_SIDE
from r3d.mesh_source import with_triangles
from r3d.poses import focal_px
from r3d.reference_render import shade_rays
from r3d.ray_query import STEP


def texel_grid(width, height, samples=1):
    """Row-major texel or subsample centres in the unit square."""
    x = (np.arange(width * samples) + 0.5) / (width * samples)
    y = (np.arange(height * samples) + 0.5) / (height * samples)
    return np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)


def picture_size(corners, pitch):
    span = np.linalg.norm(corners[[1, -1]] - corners[0], axis=1)
    if not np.isfinite(pitch) or pitch <= 0:
        raise ValueError("opening capture needs a positive finite pitch")
    return np.maximum(1, np.ceil(span / pitch)).astype(int)


def probe_pixels(pocket, eyes, focal):
    nearest = np.linalg.norm(pocket.nearest_eye - pocket.centre) / focal
    reference = nearest
    if eyes is not None and pocket.visible_eyes is not None and len(pocket.visible_eyes):
        reference = np.median(np.linalg.norm(eyes[pocket.visible_eyes] - pocket.centre, axis=1)) / focal
    if reference <= 0 or not np.isfinite(reference):
        raise ValueError("opening needs a positive finite probe pixel")
    return float(reference), float(nearest)


def texel_size(pocket: Pocket, size: tuple[int, int], lens: float, slot=None, *, choice=None,
               eyes=None, scale=1., tiles=1) -> float:
    """One pixel at median visible distance, coarsened uniformly for the texture budget."""
    reference, nearest = probe_pixels(pocket, eyes, focal_px(*size, lens))
    pitch = reference * scale
    fields = dict(probe_pixel=reference, nearest_probe_pixel=nearest, pitch=pitch, pitch_ratio=pitch / reference,
                  nearest_pitch_ratio=pitch / nearest if nearest else None, scale=scale, tiles=tiles,
                  pitch_bound="budget" if scale > 1 else "none")
    if choice is not None:
        choice.update(fields)
    if slot is not None:
        unseen = pocket.visible_eyes is None or not len(pocket.visible_eyes)
        fallback = "nearest fallback (no visible probes) " if unseen else ""
        log(f"opening card {slot}: {fallback}" + " ".join(f"{key}={value}" for key, value in fields.items()))
    return pitch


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


def _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles, *, opaque=False, tiled=False,
                     footprint=None, background=None, resolution=None):
    corners = polygon[0]
    axes = corners[[1, -1]] - corners[0]
    width, height = resolution or picture_size(corners, texel)
    if opaque and not tiled and max(width, height) > PAGE_CONTENT_SIDE:
        raise ValueError(f"opening capture exceeds one page at pitch {texel}")
    uv = corners[0] + texel_grid(width, height, SUPERSAMPLES) @ axes
    near, far = depth_range
    points = uv @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    directions = np.broadcast_to(-plane.n, points.shape)
    if footprint is None:
        masked = _slab_source(source, far - near, triangles) if triangles is not None or np.isfinite(far) else source
        linear, covered, *surface = shade_rays(masked, job, scene, points - near * plane.n, directions)
    else:
        inside = polygon_path(footprint).contains_points(uv)
        linear = np.zeros_like(points)
        covered = np.zeros(len(points), dtype=bool)
        surface = [np.zeros_like(points)]

        def trace(mask, start, end, rows):
            if not mask.any() or end < start or not len(rows):
                return
            masked = _slab_source(source, end - start + 2 * STEP, rows)
            origins = points[mask] - (start - STEP) * plane.n
            linear[mask], covered[mask], surface[0][mask], _ = shade_rays(masked, job, scene, origins, directions[mask])

        trace(inside, near, far, triangles)
        trace(~inside, 0., far, triangles)
        # Recess contents verified as hidden by the card supply its background, never a crossing face's tail.
        trace(inside & ~covered, far, np.inf, background)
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


def capture_opaque(plane, polygon, depth_range, texel, source, job, scene, triangles=None, *, tiled=False,
                   footprint=None, background=(), resolution=None):
    """Fill missed and unlit samples with the picture's mean hit colour before downsampling."""
    samples, hits = _capture_samples(plane, polygon, depth_range, texel, source, job, scene, triangles, opaque=True,
                                     tiled=tiled, footprint=footprint, background=background, resolution=resolution)
    if hits.any():
        samples[~hits] = samples[hits].mean(axis=0)
    return samples.mean(axis=(1, 3))

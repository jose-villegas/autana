"""Capture cut faces and the visible backing of each window."""

from copy import copy

import numpy as np

from r3d.cards.bake import SUPERSAMPLES
from r3d.cards.pages import PAGE_CONTENT_SIDE
from r3d.mesh_source import with_triangles
from r3d.reference_render import shade_rays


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


def backing_source(source, unit):
    """Share one view of the visible source behind the cuts across all windows."""
    from .holes import DEPTH
    from .ornaments import BEHIND

    return _slab_source(source, (DEPTH - BEHIND) * unit, np.flatnonzero(~source.camera_hidden))


def capture_opaque(plane, polygon, depth_range, texel, source, job, scene, triangles, *, resolution, backing):
    """Continue missed rays behind the cut without taking ownership of the backing."""
    corners = polygon[0]
    axes = corners[[1, -1]] - corners[0]
    width, height = resolution or picture_size(corners, texel)
    if max(width, height) > PAGE_CONTENT_SIDE:
        raise ValueError(f"opening capture exceeds one page at pitch {texel}")
    uv = corners[0] + texel_grid(width, height, SUPERSAMPLES) @ axes
    near, far = depth_range
    points = uv @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    directions = np.broadcast_to(-plane.n, points.shape)
    masked = _slab_source(source, far - near, triangles)
    linear, covered, *surface = shade_rays(masked, job, scene, points - near * plane.n, directions)
    layout = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    hits = covered.astype(bool)
    if surface:
        # A proud frame can shadow a whole strip. Preserve authored black materials.
        unlit = (surface[0] > 0).any(axis=1) & ~(linear > 0).any(axis=1)
        if (hits & ~unlit).any():
            hits &= ~unlit
    samples = np.where(hits[:, None], linear, 0.)
    if hits.any():
        samples[~hits] = samples[hits].mean(axis=0)
    # Keep shallow lighting samples in their original order. A shadowed hit still stops the ray.
    missed = np.flatnonzero(covered == 0)
    if len(missed):
        origins = points[missed] - far * plane.n
        colour, found, *_ = shade_rays(backing, job, scene, origins, directions[missed])
        seen = found.astype(bool)
        samples[missed[seen]] = colour[seen]
        if not hits.any() and seen.any():
            samples[missed[~seen]] = colour[seen].mean(axis=0)
    return samples.reshape(*layout, -1).mean(axis=(1, 3))


def measure_misses(cards, query):
    """Report unobstructed sky separately from hits behind the slab."""
    from .holes import RASTER
    from .ornaments import FRONT, BEHIND

    for card in cards:
        plane = card.plane
        size = picture_size(card.outline, RASTER * plane.unit)
        uv = card.lo + texel_grid(*size) * (card.hi - card.lo)
        start = plane.d0 + FRONT * plane.unit
        origins = uv @ np.array([plane.u, plane.v]) + start * plane.n
        hit, distance, _ = query.first_hits(origins, np.broadcast_to(-plane.n, origins.shape))
        card.sky = float((~hit).mean())
        card.beyond = float((hit & (distance > (FRONT + BEHIND) * plane.unit)).mean())

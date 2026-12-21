"""Capture cut faces and the visible backing of each window."""

from copy import copy

import numpy as np

from r3d.cards.pages import PAGE_CONTENT_SIDE
from r3d.ray_query import STEP, STEP_RELATIVE
from r3d.reference_render import shade_rays


# Stagger a rotated grid in each quadrant so thin bars cross 16 distinct rows and columns.
WINDOW_SITES = np.array([
    [(7, 1), (15, 5), (3, 9), (11, 13)],
    [(23, 3), (31, 7), (19, 11), (27, 15)],
    [(5, 17), (13, 21), (1, 25), (9, 29)],
    [(21, 19), (29, 23), (17, 27), (25, 31)],
]) / 32


def texel_grid(width, height, sites=None):
    """Unit-square positions, interleaving each texel's (quadrant, site, xy) offsets or using its centre."""
    grid = np.stack(np.meshgrid(np.arange(width), np.arange(height)), axis=-1)
    if sites is None:
        return (grid.reshape(-1, 2) + .5) / [width, height]
    points = grid[:, None, :, None, :] + sites[:, None, :, :]
    return points.reshape(-1, 2) / [width, height]


def picture_size(corners, pitch):
    span = np.linalg.norm(corners[[1, -1]] - corners[0], axis=1)
    if not np.isfinite(pitch) or pitch <= 0:
        raise ValueError("opening capture needs a positive finite pitch")
    return np.maximum(1, np.ceil(span / pitch)).astype(int)


def _slab_source(source, reach):
    """Restrict the primary rays and leave device lighting rays on the full mesh."""
    masked = copy(source)
    masked.camera_hidden = None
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

    return _slab_source(source, (DEPTH - BEHIND) * unit)


def _foreground(source, plane, triangles):
    """Skip uncut foreground at each hit. A single face can cross the wall."""
    dr, mi = source.intersector.dr, source.intersector.mi
    touched = np.zeros(len(source.tri_v), bool)
    touched[triangles] = True
    cut = mi.Bool(touched)
    normal = mi.Vector3f(*map(float, plane.n))
    offset = float(plane.d0)

    def clip(face, where, active):
        # A separation smaller than the ray's next step is indistinguishable from contact.
        step = dr.maximum(STEP, STEP_RELATIVE * dr.max(dr.abs(where)))
        front = dr.dot(where, normal) > offset + step
        return front & ~dr.gather(mi.Bool, cut, face, active)

    return clip


def capture_opaque(plane, polygon, depth_range, texel, source, job, scene, triangles, *, resolution, backing):
    """Continue missed rays behind the cut without taking ownership of the backing."""
    corners = polygon[0]
    axes = corners[[1, -1]] - corners[0]
    width, height = resolution or picture_size(corners, texel)
    if max(width, height) > PAGE_CONTENT_SIDE:
        raise ValueError(f"opening capture exceeds one page at pitch {texel}")
    uv = corners[0] + texel_grid(width, height, WINDOW_SITES) @ axes
    near, far = depth_range
    points = uv @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    directions = np.broadcast_to(-plane.n, points.shape)
    masked = _slab_source(source, far - near)
    masked.camera_clip = _foreground(source, plane, triangles)
    linear, covered, *_ = shade_rays(masked, job, scene, points - near * plane.n, directions)
    layout = (height, WINDOW_SITES.shape[0], width, WINDOW_SITES.shape[1])
    hits = covered.astype(bool)
    samples = linear.copy()
    missed = np.flatnonzero(~hits)
    if len(missed):
        origins = points[missed] - far * plane.n
        colour, found, *_ = shade_rays(backing, job, scene, origins, directions[missed])
        seen = found.astype(bool)
        samples[missed[seen]] = colour[seen]
        if not seen.all() and (hits.any() or seen.any()):
            fill = linear[hits] if hits.any() else colour[seen]
            samples[missed[~seen]] = fill.mean(axis=0)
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

"""Capture reference-lit texels at the plane of an opening card."""

import numpy as np

from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.bake import MIN_TEXELS, SUPERSAMPLES
from r3d.cards.openings.pockets import Pocket
from r3d.cards.openings.rims import polygon
from r3d.cards.pages import PAGE_SIDE
from r3d.poses import focal_px
from r3d.reference_render import drawn_hit_rows, shade_rays


# Match the mip border budget in cards.choose.split_cards.
PAGE_CONTENT_SIDE = PAGE_SIDE - 2 * (1 << (CARD_MIP_LEVELS - 1))
# 0.20 m covers the measured median gap (0.16 m) to a room face, before the upper quartile at 0.28 m.
ROOM_FACE_BAND = 0.20
# Back, low and high u walls, floor, ceiling in the pocket's (u, v, depth) frame.
ROOM_CORNERS = np.array([
    [(0, 0, 1), (0, 1, 1), (1, 0, 1), (1, 1, 1)],
    [(0, 0, 0), (0, 1, 0), (0, 0, 1), (0, 1, 1)],
    [(1, 0, 0), (1, 0, 1), (1, 1, 0), (1, 1, 1)],
    [(0, 0, 0), (0, 0, 1), (1, 0, 0), (1, 0, 1)],
    [(0, 1, 0), (1, 1, 0), (0, 1, 1), (1, 1, 1)],
])
FACE_AXES = np.argmin(np.ptp(ROOM_CORNERS, axis=1), axis=1)
FACE_HIGH = ROOM_CORNERS[np.arange(len(ROOM_CORNERS)), 0, FACE_AXES].astype(bool)


def texel_grid(width, height, samples=1):
    """Row-major texel or subsample centres in the unit square."""
    # Match the subsample grid in cards.bake.bake_pixels.
    x = (np.arange(width * samples) + 0.5) / (width * samples)
    y = (np.arange(height * samples) + 0.5) / (height * samples)
    return np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)


def texel_size(pocket: Pocket, size: tuple[int, int], lens: float) -> float:
    """One camera pixel at the card from the nearest street eye that sees the opening."""
    plane = pocket.hole.plane
    lo_u, lo_v, hi_u, hi_v = pocket.box
    centre = ((lo_u + hi_u) / 2 * plane.u + (lo_v + hi_v) / 2 * plane.v +
              (plane.d0 - pocket.card_depth) * plane.n)
    return float(np.linalg.norm(pocket.nearest_eye - centre, axis=0) / focal_px(*size, lens))


def rim_mask(pocket, width, height):
    """The rim footprint in card texels, with any wall islands cut out."""
    lo, hi = pocket.box.reshape(2, 2)
    uv = lo + texel_grid(width, height) * (hi - lo)
    mask = np.zeros(len(uv), dtype=bool)
    for loop in pocket.rim.polygons:
        mask ^= polygon(loop).contains_points(uv)
    return mask.reshape(height, width)


def room_faces(plane, bounds, points):
    """Distance from each hit to the nearest bounded room face, and that face's index."""
    lo, hi = bounds
    local = np.column_stack((plane.uv(points), plane.depth(points)))
    outside = np.maximum(np.maximum(lo - local, local - hi), 0.)
    distance_sq = np.square(outside)
    surfaces = np.where(FACE_HIGH, hi[FACE_AXES], lo[FACE_AXES])
    gaps = local[:, FACE_AXES] - surfaces
    distance = np.sqrt(distance_sq.sum(axis=1, keepdims=True) - distance_sq[:, FACE_AXES] + gaps ** 2)
    nearest = np.argmin(distance, axis=1)
    return distance[np.arange(len(points)), nearest], nearest


def tile_slices(width, height):
    """Page-sized slices of the card's single texel grid."""
    for y in range(0, height, PAGE_CONTENT_SIDE):
        for x in range(0, width, PAGE_CONTENT_SIDE):
            yield np.s_[y:min(height, y + PAGE_CONTENT_SIDE), x:min(width, x + PAGE_CONTENT_SIDE)]


def tile_bounds(pocket, width, height, tile):
    """Wall coordinates of the edges of a tile's texel rectangle."""
    y, x = tile
    lo, hi = pocket.box.reshape(2, 2)
    uv = np.array([[x.start, y.start], [x.stop, y.stop]]) / (width, height)
    return lo + uv * (hi - lo)


def _capture_tile(pocket, source, job, scene, inside, corners, room, sums, counts):
    plane = pocket.hole.plane
    height, width = inside.shape
    lo, hi = corners
    uv = lo + texel_grid(width, height, SUPERSAMPLES) * (hi - lo)
    origins = uv[:, :1] * plane.u + uv[:, 1:] * plane.v + (plane.d0 - pocket.card_depth) * plane.n
    directions = np.broadcast_to(-plane.n, origins.shape)
    linear, covered, *_ = shade_rays(source, job, scene, origins, directions)
    double = [source.names.index(name) for name in job.settings.double_sided]
    hits = drawn_hit_rows(source, double, origins, directions)
    sample_shape = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    inside_rays = np.broadcast_to(inside[:, None, :, None], sample_shape).ravel()
    distance, faces = room_faces(plane, room, hits.where)
    room_hits = inside_rays[hits.rays] & (distance <= ROOM_FACE_BAND * plane.unit)
    room_rays = hits.rays[room_hits]
    np.add.at(sums, faces[room_hits], linear[room_rays])
    np.add.at(counts, faces[room_hits], 1)
    furniture = covered.astype(bool)
    furniture[room_rays] = False
    furniture = furniture.reshape(sample_shape)
    mask = inside & (furniture.mean(axis=(1, 3)) >= 0.5)
    channels = linear.shape[-1]
    samples = linear.reshape(*sample_shape, channels)
    rgb = (samples * furniture[..., None]).sum(axis=(1, 3))
    rgb /= np.maximum(furniture.sum(axis=(1, 3)), 1)[..., None]
    return mask, rgb, linear[inside_rays].sum(axis=0), int(inside_rays.sum())


def capture(pocket: Pocket, source, job, scene, texel: float, bounds):
    """Capture the rim's furniture and room orthographically along its wall normal.

    The same card faces every street eye, so its texture carries the plane's own frontal view.
    """
    from r3d.lit_mesh import RGB_CHANNELS

    lo, hi = pocket.box.reshape(2, 2)
    width, height = np.maximum(np.ceil((hi - lo) / texel), MIN_TEXELS).astype(int)
    inside = rim_mask(pocket, width, height)
    mask = np.zeros_like(inside)
    linear = np.zeros((*inside.shape, RGB_CHANNELS))
    sums = np.zeros((len(FACE_AXES), RGB_CHANNELS))
    counts = np.zeros(len(FACE_AXES), dtype=int)
    total = np.zeros(RGB_CHANNELS)
    samples = 0
    for tile in tile_slices(width, height):
        if inside[tile].any():
            corners = tile_bounds(pocket, width, height, tile)
            mask[tile], linear[tile], tilesum, count = _capture_tile(
                pocket, source, job, scene, inside[tile], corners, bounds, sums, counts)
            total += tilesum
            samples += count
    if counts.any():
        fallback = sums.sum(axis=0) / counts.sum()
    elif mask.any():
        fallback = linear[mask].mean(axis=0)
    else:
        fallback = total / max(samples, 1)
    colours = np.broadcast_to(fallback, sums.shape).copy()
    np.divide(sums, counts[:, None], out=colours, where=counts[:, None] > 0)
    return mask, linear, colours

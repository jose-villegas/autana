"""Bake and measure the final geometry level of a carved prototype."""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import binary_erosion

from r3d.cards import IMPOSTOR_TEXELS
from r3d.cards.bake import bake_card
from r3d.cards.choose import material_samples, plane_axes
from r3d.cards.emit import card_corners, masked_shape
from r3d.cards.volume import crossed_cards, ring_directions
from r3d.geometry import compact
from r3d.light import AlphaTest
from r3d.objects.instances import place
from r3d.ray_query import RayQuery

SILHOUETTE_SAMPLES_PER_TEXEL = 2


@dataclass(frozen=True)
class Impostor:
    shape: dict
    silhouette: float
    depth: float
    openness: float
    error: float


def card_depths(origins, direction, cards, masks):
    """First covered card texel along each parallel ray."""
    nearest = np.full(len(origins), np.inf)
    for card, mask in zip(cards, masks):
        divisor = direction @ card['n']
        if abs(divisor) <= np.finfo(float).eps:
            continue
        relative = origins - card['c']
        distance = -(relative @ card['n']) / divisor
        points = relative + distance[:, None] * direction
        uv = (np.column_stack([points @ card['a'], points @ card['b']]) - card['lo']) / (card['hi'] - card['lo'])
        inside = (distance >= 0) & (distance < nearest) & (uv >= 0).all(axis=1) & (uv < 1).all(axis=1)
        size = np.asarray(mask.shape[::-1])
        x, y = np.minimum((uv[inside] * size).astype(int), size - 1).T
        indices = np.flatnonzero(inside)[mask[y, x]]
        nearest[indices] = distance[indices]
    return nearest


def view_errors(query, bounds, quads, cards, masks, texel_size):
    """Measure silhouette error and the projected-area mean depth error."""
    pixel = texel_size / SILHOUETTE_SAMPLES_PER_TEXEL
    axes = np.eye(bounds.shape[1])
    vertices = np.concatenate([bounds, *quads])
    xor = perimeter = 0
    depth_sum = shared_samples = 0
    for direction in (*axes, *-axes, *ring_directions()):
        right, up = plane_axes(direction)
        xy = np.column_stack([bounds @ right, bounds @ up])
        lo, hi = xy.min(axis=0), xy.max(axis=0)
        width, height = np.maximum(1, np.ceil((hi - lo) / pixel).astype(int))
        x, y = np.meshgrid(*(mid + (np.arange(count) - (count - 1) / 2) * pixel
                             for mid, count in zip((lo + hi) / 2, (width, height))))
        near = (vertices @ direction).min() - pixel
        origins = x.ravel()[:, None] * right + y.ravel()[:, None] * up + near * direction
        source, source_depth, _ = query.first_hits(origins, np.broadcast_to(direction, origins.shape))
        nearest_card = card_depths(origins, direction, cards, masks)
        predicted = np.isfinite(nearest_card)
        shared = source & predicted
        depth_sum += np.abs(source_depth[shared] - nearest_card[shared]).sum()
        shared_samples += np.count_nonzero(shared)
        xor += np.count_nonzero(source ^ predicted)
        outline = source.reshape(height, width)
        perimeter += np.count_nonzero(outline & ~binary_erosion(outline))
    silhouette = xor * pixel / perimeter if perimeter else 0.0
    depth = float(depth_sum / shared_samples) if shared_samples else 0.0
    return silhouette, depth


def row_span_count(mask):
    occupied = mask[mask.any(axis=1)]
    return (mask.shape[1] - occupied.argmax(axis=1) - occupied[:, ::-1].argmax(axis=1)).sum()


def make_impostor(src, carved, keep_alpha, seed) -> Impostor | None:
    first, _ = carved['copies'][0]
    ids = np.flatnonzero(src.tri_o == int(first.object_name))
    sub, _, (points, _, area, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    if not opaque.any():
        return None
    material = int(np.bincount(sub.tri_m[hits[opaque]], weights=area[opaque]).argmax())
    bounds, triangles = compact(sub.p, sub.tri_v)
    candidates = crossed_cards(points[opaque], area[opaque], bounds, bounded=True)
    if not candidates:
        return None
    texel_size = max(max(card['hi'] - card['lo']) for card in candidates) / IMPOSTOR_TEXELS
    query = RayQuery(bounds, triangles, hit_filter=AlphaTest(sub, keep_alpha))
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    quads, colours, masks, cards = [], [], [], []
    openness_sum = card_area = 0.0
    for card in candidates:
        baked = bake_card(dict(card, texel_size=texel_size), query)
        if baked is None:
            continue
        card, mask, albedo, coverage = baked
        quad, rgb = card_corners(card, mask, albedo, coverage, kd, src.textures[material])
        quads.append(quad)
        colours.append(rgb)
        masks.append(mask)
        cards.append(card)
        extent = (card['hi'] - card['lo']).prod()
        covered = np.count_nonzero(mask)
        openness_sum += (1 - covered / row_span_count(mask)) * extent
        card_area += extent
    if not cards:
        return None
    silhouette, depth = view_errors(query, bounds, quads, cards, masks, texel_size)
    openness = float(openness_sum / card_area)
    shape = masked_shape(name, material, quads, colours, masks, cards, side=None)
    shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
    shape['normals'] = place(shape['normals'], first.linear.T, 0.0)
    return Impostor(shape, silhouette, depth, openness, max(silhouette, depth))

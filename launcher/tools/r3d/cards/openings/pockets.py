"""Select closed pockets and assign only their wholly contained visible parts."""

from dataclasses import dataclass

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.cards.openings.street import StreetViews
from r3d.geometry import face_normals, grouped_indices
from r3d.ray_query import RayQuery

# Depth in metres beyond which a hit counts toward the pocket's deep share.
DEEP = 0.4
# Required shares of inward rays hitting within DEPTH and between DEEP and DEPTH.
CLOSED = 0.95
DEEP_SHARE = 0.1
# Percentile of inward hit depths used to place the card.
CARD_PCT = 10
# Least opening mask area to trace, in square metres.
MIN_AREA = 0.1
# Maximum inward rays per opening and seed for their locations.
RAYS = 400
SEED = 1
# Start inward rays this far in front of the wall, in metres.
START_OFFSET = 0.02
# Allow parts to extend this fraction of the opening size past each edge.
FOOTPRINT_MARGIN = 0.5
# Normal cosine and area share that classify a part as a flat facing layer.
FLAT_COSINE = 0.9
FLAT_SHARE = 0.9
# Required share of a part's visible street rays through this hole.
THROUGH_SHARE = 0.9
# At least one dropped part must have this many visible rays.
ANCHOR_SEEN = 3


@dataclass(frozen=True)
class Pocket:
    hole: Hole
    card_depth: float
    parts: tuple[int, ...]
    tris: np.ndarray
    nearest_eye: np.ndarray


def _card_depth(hole: Hole, query: RayQuery, rng: np.random.Generator) -> float | None:
    plane = hole.plane
    y, x = np.nonzero(hole.mask)
    if len(x) * (hole.res / plane.unit) ** 2 < MIN_AREA:
        return None
    pick = rng.choice(len(x), min(RAYS, len(x)), replace=False)
    u = hole.box[0] + (x[pick] + rng.random(len(pick))) * hole.res
    v = hole.box[1] + (y[pick] + rng.random(len(pick))) * hole.res
    offset = START_OFFSET * plane.unit
    origins = u[:, None] * plane.u + v[:, None] * plane.v + (plane.d0 + offset) * plane.n
    hit, distance, _ = query.first_hits(origins, np.broadcast_to(-plane.n, origins.shape))
    depth = np.where(hit, distance - offset, np.inf)
    closed = depth < DEPTH * plane.unit
    if closed.mean() < CLOSED or (closed & (depth > DEEP * plane.unit)).mean() < DEEP_SHARE:
        return None
    return max(float(np.percentile(depth, CARD_PCT)), 0.)


def pockets(src, holes: list[Hole], views: StreetViews, query: RayQuery) -> list[Pocket]:
    """Assign parts in hole order, keeping the claims of pockets with a visible anchor."""
    parts = grouped_indices(views.labels)
    normals, areas = face_normals(src.p, src.tri_v)
    claimed = set()
    result = []
    rng = np.random.default_rng(SEED)
    for index, hole in enumerate(holes):
        card = _card_depth(hole, query, rng)
        if card is None:
            continue
        plane = hole.plane
        x0, y0, x1, y1 = hole.box
        mx, my = FOOTPRINT_MARGIN * (x1 - x0), FOOTPRINT_MARGIN * (y1 - y0)
        drop = []
        for part, through in sorted(views.through[index].items()):
            seen = views.seen[part]
            if part in claimed or not seen or through < THROUGH_SHARE * seen:
                continue
            tris = parts[part]
            vertices = src.p[np.unique(src.tri_v[tris])]
            depth = plane.d0 - vertices @ plane.n
            u, v = vertices @ plane.u, vertices @ plane.v
            inside = ((depth > card) & (depth < DEPTH * plane.unit) &
                      (u > x0 - mx) & (u < x1 + mx) & (v > y0 - my) & (v < y1 + my))
            facing = np.abs(normals[tris] @ plane.n) > FLAT_COSINE
            if inside.all() and areas[tris[facing]].sum() < FLAT_SHARE * areas[tris].sum():
                drop.append(int(part))
        if any(views.seen[part] >= ANCHOR_SEEN for part in drop):
            claimed.update(drop)
            tris = np.sort(np.concatenate([parts[part] for part in drop]))
            result.append(Pocket(hole, card, tuple(drop), tris, views.nearest[index]))
    log(f"openings pockets: {len(result)} pockets, {sum(len(p.tris) for p in result)} triangles")
    return result

"""Select closed pockets and assign only their wholly contained visible parts."""

from dataclasses import dataclass
from functools import cached_property

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.cards.openings.rims import Rim, hole_rim, wall_rims
from r3d.cards.openings.street import StreetViews
from r3d.geometry import face_normals, grouped_indices
from r3d.ray_query import RayQuery

# Depth in metres beyond which a hit counts toward the pocket's deep share.
DEEP = 0.4
# Required shares of inward rays hitting within DEPTH and between DEEP and DEPTH.
CLOSED = 0.95
DEEP_SHARE = 0.1
# Glazing must lie within this many metres of the wall plane.
GLASS_BAND = 0.6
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
    rim: Rim
    has_glass: bool

    @cached_property
    def box(self):
        uv = self.rim.polygons[0]
        return np.concatenate((uv.min(axis=0), uv.max(axis=0)))


def _closed_pockets(holes: list[Hole], query: RayQuery) -> list[int]:
    """Trace inward rays in hole order to find closed, deep pockets."""
    rng = np.random.default_rng(SEED)
    origins, directions, sizes, indices = [], [], [], []
    for index, hole in enumerate(holes):
        plane = hole.plane
        y, x = np.nonzero(hole.mask)
        if len(x) * hole.res * hole.res < MIN_AREA * plane.unit ** 2:
            continue
        pick = rng.choice(len(x), min(RAYS, len(x)), replace=False)
        u = hole.box[0] + (x[pick] + rng.random(len(pick))) * hole.res
        v = hole.box[1] + (y[pick] + rng.random(len(pick))) * hole.res
        start = plane.d0 + START_OFFSET * plane.unit
        points = u[:, None] * plane.u + v[:, None] * plane.v + start * plane.n
        origins.append(points)
        directions.append(np.broadcast_to(-plane.n, points.shape))
        sizes.append(len(points))
        indices.append(index)
    if not origins:
        return []
    hit, distance, _ = query.first_hits(np.concatenate(origins), np.concatenate(directions))
    depths = np.split(np.where(hit, distance, np.inf), np.cumsum(sizes[:-1]))
    cards = []
    for index, distance in zip(indices, depths, strict=True):
        unit = holes[index].plane.unit
        depth = distance - START_OFFSET * unit
        closed = depth < DEPTH * unit
        if closed.mean() >= CLOSED and (closed & (depth > DEEP * unit)).mean() >= DEEP_SHARE:
            cards.append(index)
    return cards


def _inside_pocket(points, plane, card, lo, hi):
    depth = plane.depth(points)
    uv = plane.uv(points)
    return (depth > card) & (depth < DEPTH * plane.unit) & ((uv > lo) & (uv < hi)).all(axis=1)


def pockets(src, holes: list[Hole], views: StreetViews, query: RayQuery, glass=()) -> list[Pocket]:
    """Assign parts in hole order, keeping the claims of pockets with a visible anchor."""
    parts = grouped_indices(views.labels)
    normals, areas = face_normals(src.p, src.tri_v)
    claimed = set()
    eligible = [part for part, through in views.through.items()
                if through >= THROUGH_SHARE * views.seen[part]]
    rows = np.isin(views.labels, eligible)
    labels = views.labels[rows]
    centres = src.p[src.tri_v[rows]].mean(axis=1)
    result = []
    rims = {}
    glass = np.asarray(glass).reshape(-1, *src.tri_v.shape[1:], src.p.shape[-1])
    glass_centres = glass.mean(axis=1)
    for index in _closed_pockets(holes, query):
        hole = holes[index]
        plane = hole.plane
        key = id(plane)
        if key not in rims:
            rims[key] = wall_rims(src, plane)
        rim = hole_rim(hole, rims[key])
        if rim is None:
            continue
        glass_depth = plane.depth(glass)
        pane = (np.abs(glass_depth) <= GLASS_BAND * plane.unit).all(axis=1)
        pane &= hole.contains(plane.uv(glass_centres))
        has_glass = bool(pane.any())
        depths = glass_depth[pane].mean(axis=1) if has_glass else rim.depths
        card = float(np.median(depths))
        x0, y0, x1, y1 = hole.box
        mx, my = FOOTPRINT_MARGIN * (x1 - x0), FOOTPRINT_MARGIN * (y1 - y0)
        lo, hi = (x0 - mx, y0 - my), (x1 + mx, y1 + my)
        drop = []
        for part in np.unique(labels[_inside_pocket(centres, plane, card, lo, hi)]):
            if part in claimed:
                continue
            tris = parts[part]
            vertices = src.p[np.unique(src.tri_v[tris])]
            if not _inside_pocket(vertices, plane, card, lo, hi).all():
                continue
            facing = np.abs(np.einsum("ij,j->i", normals[tris], plane.n)) > FLAT_COSINE
            if areas[tris[facing]].sum() < FLAT_SHARE * areas[tris].sum():
                drop.append(int(part))
        if any(views.seen[part] >= ANCHOR_SEEN for part in drop):
            claimed.update(drop)
            tris = np.sort(np.concatenate([parts[part] for part in drop]))
            eye = views.nearest.get(index)
            if eye is None:
                # A part can qualify through another opening.
                centre = (x0 + x1) / 2 * plane.u + (y0 + y1) / 2 * plane.v + (plane.d0 - card) * plane.n
                nearby = np.array([views.part_eyes[part] for part in drop])
                eye = nearby[np.argmin(np.linalg.norm(nearby - centre, axis=1))]
            result.append(Pocket(hole, card, tuple(drop), tris, eye, rim, has_glass))
    log(f"openings pockets: {len(result)} pockets, {sum(len(p.tris) for p in result)} triangles")
    log(f"openings pocket triangles: {[len(p.tris) for p in result]}")
    return result

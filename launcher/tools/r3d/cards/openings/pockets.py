"""Select closed, deep pockets and the source triangles behind their cards."""

from dataclasses import dataclass, replace
from functools import cached_property

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.cards.openings.rims import Rim, hole_rim, wall_rims
from r3d.ray_query import LAUNCH, STEP, RayQuery, chunks
from r3d.surface_samples import uniform_barycentric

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
COVERAGE_SAMPLES = 3


@dataclass(frozen=True)
class Pocket:
    hole: Hole
    card_depth: float
    tris: np.ndarray
    rim: Rim
    has_glass: bool
    nearest_eye: np.ndarray | None = None

    @cached_property
    def box(self):
        uv = self.rim.polygons[0]
        return np.concatenate((uv.min(axis=0), uv.max(axis=0)))


    @cached_property
    def centre(self):
        plane = self.hole.plane
        u, v = self.box.reshape(2, 2).mean(axis=0)
        return u * plane.u + v * plane.v + (plane.d0 - self.card_depth) * plane.n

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


def pockets(src, holes: list[Hole], query: RayQuery, glass=()) -> list[Pocket]:
    """Find every source triangle wholly inside each pocket's prism."""
    from shapely import Polygon, covers, linestrings, prepare

    result = []
    previous = None
    points = src.p[src.tri_v]
    glass = np.asarray(glass).reshape(-1, *src.tri_v.shape[1:], src.p.shape[-1])
    glass_centres = glass.mean(axis=1)
    for index in _closed_pockets(holes, query):
        hole = holes[index]
        plane = hole.plane
        if plane is not previous:
            previous = plane
            loops = wall_rims(src, plane)
            depth, uv = plane.depth(points), plane.uv(points)
        rim = hole_rim(hole, loops)
        if rim is None:
            continue
        glass_depth = plane.depth(glass)
        pane = (np.abs(glass_depth) <= GLASS_BAND * plane.unit).all(axis=1)
        pane &= hole.contains(plane.uv(glass_centres))
        has_glass = bool(pane.any())
        depths = glass_depth[pane].mean(axis=1) if has_glass else rim.depths
        card = float(np.median(depths))
        pocket = Pocket(hole, card, np.empty(0, dtype=int), rim, has_glass)
        lo, hi = pocket.box.reshape(2, 2)
        candidates = np.flatnonzero(((depth > card) & (depth < DEPTH * plane.unit)).all(axis=1)
                                    & ((uv >= lo) & (uv <= hi)).all(axis=(1, 2)))
        outer = Polygon(rim.polygons[0])
        prepare(outer)
        corners = uv[candidates]
        boundaries = np.concatenate((corners, corners[:, :1]), axis=1)
        tris = candidates[covers(outer, linestrings(boundaries))]
        result.append(replace(pocket, tris=tris))
    log(f"openings pockets: {len(result)} pockets")
    return result


def card_query(meshes):
    """Only opaque, double-sided cards can cover a ray that reached its source sample."""
    points, faces = [], []
    base = 0
    for positions, _, triangles in meshes:
        points.append(positions)
        faces.append(triangles + base)
        base += len(positions)
    return RayQuery(np.concatenate(points), np.concatenate(faces))


def unowned_rows(pocket, units, points):
    """Full-source rows belonging to units that extend outside the rim or in front of the card."""
    from shapely import Polygon, convex_hull, covers, multipoints, prepare

    plane = pocket.hole.plane
    outer, *islands = pocket.rim.polygons
    rim = Polygon(outer, islands)
    prepare(rim)
    unowned = []
    for unit in units:
        corners = points[unit]
        if ((plane.depth(corners) <= pocket.card_depth).any()
                or not covers(rim, convex_hull(multipoints(plane.uv(corners)))).all()):
            unowned.append(unit)
    return np.concatenate(unowned) if unowned else np.empty(0, dtype=int)


def paying_cards(src, detected, source, eyes, seed):
    """Remove unprofitable cards until every remaining card pays for its own distinct faces."""
    from r3d.cards.openings.emit import rim_mesh

    active = list(enumerate(detected))
    meshes = [rim_mesh(pocket) for pocket in detected]
    all_rows = np.unique(np.concatenate([pocket.tris for pocket in detected]))
    corners = src.p[src.tri_v[all_rows]]
    weights = uniform_barycentric(np.random.default_rng(seed), (len(corners), COVERAGE_SAMPLES))
    samples = np.einsum("tsv,tvc->tsc", weights, corners)
    traced = np.zeros(2, dtype=np.int64)
    round_index = 0
    while active:
        round_index += 1
        indices, candidates = zip(*active)
        cards = [meshes[index] for index in indices]
        rows = np.unique(np.concatenate([pocket.tris for pocket in candidates]))
        covered = np.zeros(len(src.tri_v), dtype=bool)
        covered[rows], reached = verify_coverage(source, card_query(cards), eyes, rows,
                                                samples[np.searchsorted(all_rows, rows)])
        rays = len(eyes) * len(rows) * COVERAGE_SAMPLES
        traced += (rays, reached)
        log(f"openings coverage round {round_index}: {len(eyes)} eyes, {len(rows) * COVERAGE_SAMPLES} samples, "
            f"{rays} source rays and {reached} card rays traced")
        freed = np.zeros(len(src.tri_v), dtype=bool)
        survivors, kept, kept_meshes = [], [], []
        for (index, pocket), mesh in zip(active, cards, strict=True):
            tris = pocket.tris[covered[pocket.tris] & ~freed[pocket.tris]]
            cost = len(mesh[2])
            pays = len(tris) > cost
            log(f"openings pocket {index}: {len(pocket.tris)} prism triangles, {len(tris)} freed, "
                f"{cost} card triangles, {'kept' if pays else 'dropped'}")
            if pays:
                survivors.append((index, pocket))
                kept.append((index, replace(pocket, tris=tris)))
                kept_meshes.append(mesh)
                freed[tris] = True
        log(f"openings round {round_index}: {len(kept)} of {len(active)} cards kept, "
            f"{len(rows)} prism triangles, {freed.sum()} freed, {sum(len(mesh[2]) for mesh in kept_meshes)} card triangles")
        if len(survivors) == len(active) or not survivors:
            log(f"openings coverage total: {traced[0]} source rays and {traced[1]} card rays traced")
            return kept, kept_meshes, freed
        active = survivors


def verify_coverage(source, cards, eyes, rows, samples):
    """A row is covered if every eye ray reaching one of its samples hits a card first."""
    samples = samples.reshape(-1, samples.shape[-1])
    covered = np.ones(len(rows), dtype=bool)
    traced = 0
    for start, count in chunks(len(eyes) * len(samples), LAUNCH):
        eye, sample = np.divmod(np.arange(start, start + count), len(samples))
        origins = eyes[eye]
        directions = samples[sample] - origins
        distance = np.linalg.norm(directions, axis=1)
        directions /= np.maximum(distance[:, None], STEP)
        hit, depth, tri = source.first_hits(origins, directions)
        owner = sample // COVERAGE_SAMPLES
        reached = hit & (tri == rows[owner])
        traced += np.count_nonzero(reached)
        if reached.any():
            blocked = cards.blocked(origins[reached], directions[reached], depth[reached])
            covered[owner[reached][~blocked]] = False
    return covered, traced

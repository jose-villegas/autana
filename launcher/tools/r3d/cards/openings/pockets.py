"""Select closed, deep pockets and the source triangles behind their cards."""

from dataclasses import dataclass, field, replace
from functools import cached_property

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.cards.openings.rims import Rim, hole_rim, quad_axes, wall_rims
from r3d.ray_query import LAUNCH, STEP, RayQuery, chunks

# Depth in metres beyond which a hit counts toward the pocket's deep share.
DEEP = 0.4
# Required shares of inward rays hitting within DEPTH and between DEEP and DEPTH.
CLOSED = 0.95
DEEP_SHARE = 0.5
CLEARANCE_STEPS = 1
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
# Allow one centimetre of rim registration error between wall bins.
RIM_SLACK = 0.01
# Limit related layers to half the longer opening span on either side.
DEPTH_SHARE = 0.5
# Rotate the capture only when it saves at least a tenth of the wall-aligned area.
ROTATED_AREA_RATIO = 0.9
# Layers of the same cut must cover this share of both projected rectangles.
OVERLAP_SHARE = 0.9


@dataclass(frozen=True)
class Pocket:
    hole: Hole
    card_depth: float
    tris: np.ndarray
    rim: Rim
    has_glass: bool
    nearest_eye: np.ndarray | None = None
    front: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))
    footprint: np.ndarray | None = None
    clearance: float = 0.
    picture: tuple = ()
    layers: tuple = ()
    plane_name: str = "rim"
    lip: float | np.ndarray = 0.
    visible_eyes: np.ndarray | None = None
    envelope: np.ndarray | None = None
    near: float = 0.
    painted: tuple[int, ...] = ()
    shifted: tuple[int, ...] = ()
    crossing: tuple[int, ...] = ()
    fragments: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))

    @property
    def reach(self):
        return DEPTH_SHARE * np.ptp(self.outline, axis=0).max()

    @property
    def aperture(self):
        return self.outline

    @cached_property
    def outline(self):
        from shapely import MultiPoint

        uv = self.rim.polygons[0] if self.footprint is None else self.footprint
        if self.envelope is not None:
            uv = np.vstack((uv, self.envelope))
        lo, hi = uv.min(axis=0), uv.max(axis=0)
        rotated = MultiPoint(uv).minimum_rotated_rectangle
        if rotated.area < ROTATED_AREA_RATIO * np.prod(hi - lo):
            ring = rotated.exterior
            return np.asarray(ring.coords if ring.is_ccw else ring.reverse().coords)[:-1]
        return np.array([lo, [hi[0], lo[1]], hi, [lo[0], hi[1]]])

    @cached_property
    def axes(self):
        return quad_axes(self.outline)

    def behind_wall(self, eyes, wall, tick=STEP, depth=None):
        """Project the local cut edge onto the first clear plane behind the skin."""
        plane = self.hole.plane
        depths = plane.depth(wall)
        near = depths.min()
        if wall.ndim == 3:
            # Only faces reaching the aperture can supply its foremost edge.
            uv = plane.uv(wall)
            lo, hi = self.box.reshape(2, 2)
            local = ((uv.max(axis=1) >= lo) & (uv.min(axis=1) <= hi)).all(axis=1)
            depths = depths[local] if local.any() else np.array([0.])
            near = depths.min()
        # A planar skin and its cut share output ticks. Relief needs clearance for rounding.
        clearance = min(STEP, tick) if depths.max() == near else tick
        if depth is None:
            depth = depths.max() + clearance * np.abs(plane.n).sum()
        distance = near - plane.depth(eyes)
        front = distance > STEP
        lip = np.full((2, 2), clearance, dtype=float)
        if clearance < tick and abs(depth - near) < tick:
            # Stay on the cut's output ticks even at a rounding boundary.
            corners = self.outline @ np.array([plane.u, plane.v]) + (plane.d0 - depth) * plane.n
            slack = tick / 2 - np.abs(corners - np.rint(corners / tick) * tick)
            lip = np.minimum(lip, max(0., slack.min()) / 2)
        elif front.any():
            delta = (plane.uv(eyes[front])[:, None] - self.outline[[0, 2]]) @ self.axes.T
            outward = delta * np.array([[1.], [-1.]])
            slope = np.maximum(0., outward / distance[front, None, None]).max(axis=0)
            # Limit grazing displacement to one aperture crossing along each card axis.
            span = np.ptp(self.aperture @ self.axes.T, axis=0)
            lip += np.minimum(max(0., depth - near) * slope, span)
        return replace(self, card_depth=depth, lip=lip, near=min(near, self.near),
                       clearance=CLEARANCE_STEPS * tick)

    @cached_property
    def loops(self):
        from r3d.cards.openings.emit import RIM_UVS

        low, high = np.broadcast_to(self.lip, (2, 2))
        return (self.outline + (RIM_UVS * high - (1 - RIM_UVS) * low) @ self.axes,)

    @cached_property
    def box(self):
        uv = self.outline
        return np.concatenate((uv.min(axis=0), uv.max(axis=0)))

    @cached_property
    def centre(self):
        plane = self.hole.plane
        u, v = self.box.reshape(2, 2).mean(axis=0)
        return u * plane.u + v * plane.v + (plane.d0 - self.card_depth) * plane.n


def lip_constraints(first, second):
    """Only retain separating axes that can shorten either lip."""
    from r3d.cards.openings.walls import AZIMUTH_STEP

    pockets = first, second
    planes = [p.hole.plane for p in pockets]
    axes = [p.axes @ np.array([wall.u, wall.v]) for p, wall in zip(pockets, planes, strict=True)]
    corners = [p.outline @ np.array([wall.u, wall.v]) + wall.d0 * wall.n
               for p, wall in zip(pockets, planes, strict=True)]
    i, j = 0, 1
    if (abs(planes[i].n @ planes[j].n) < np.cos(2 * AZIMUTH_STEP)
            or np.abs(planes[i].depth(corners[j])).min() > max(pockets[i].reach, pockets[j].reach)):
        return ()
    directions = np.vstack((axes[i], axes[j]))
    directions = np.vstack((directions, -directions))
    gaps = (corners[j] @ directions.T).min(axis=0) - (corners[i] @ directions.T).max(axis=0)
    axis = gaps.argmax()
    normal = directions[axis]
    half = max(0., gaps[axis]) / 2
    constraints = []
    for index, outward in ((i, normal), (j, -normal)):
        weights = axes[index] @ outward
        weights = np.maximum(0., np.array([-weights, weights]))
        if (pockets[index].lip * weights).sum() > half:
            constraints.append((index, weights, half))
    return constraints


def bounded_lips(pockets, constraints):
    """Apply gap limits in neighbour order, including earlier clips on the same axis."""
    limits = {}
    for index, weights, half in constraints:
        if index not in limits:
            limits[index] = pockets[index].lip.copy()
        extent = (limits[index] * weights).sum()
        if extent > half:
            limits[index][weights > 0] *= half / extent
    return [replace(p, lip=limits[i]) if i in limits else p for i, p in enumerate(pockets)]


def merge_pockets(detected):
    """Follow containment to the outermost rim, retaining detection order among survivors."""
    from shapely import Polygon
    from r3d.cards.openings.walls import AZIMUTH_STEP

    if len(detected) < 2:
        return detected
    planes = [p.hole.plane for p in detected]
    shapes = [Polygon(p.outline) for p in detected]
    walls = [p.outline @ np.array([wall.u, wall.v]) + wall.d0 * wall.n
             for p, wall in zip(detected, planes, strict=True)]
    normals = np.array([plane.n for plane in planes])
    # Adjacent azimuth pools overlap up to two bin steps apart.
    alignment = np.cos(2 * AZIMUTH_STEP)
    parents = [set() for _ in detected]
    for i, outer in enumerate(detected):
        plane = planes[i]
        boundary = shapes[i].buffer(RIM_SLACK * plane.unit)
        facing = normals @ plane.n
        for j in np.flatnonzero(np.abs(facing) >= alignment):
            if i == j:
                continue
            inner = shapes[j]
            if planes[j] is not plane:
                if np.abs(plane.depth(walls[j])).max() > outer.reach:
                    continue
                inner = Polygon(plane.uv(walls[j]))
            overlap = shapes[i].intersection(inner).area / max(shapes[i].area, inner.area)
            if overlap > OVERLAP_SHARE:
                parents[j].add(i)
            elif facing[j] > 0 and boundary.covers(inner):
                parents[j].add(i)

    # Prefer the largest face, then the streetmost layer for equal outlines.
    rank = [(shape.area, plane.d0, -i) for i, (shape, plane) in enumerate(zip(shapes, planes, strict=True))]
    groups = {}
    for i in range(len(detected)):
        path = []
        root = i
        while parents[root] and root not in path:
            path.append(root)
            root = max(parents[root], key=rank.__getitem__)
        if root in path:
            root = max(path[path.index(root):], key=rank.__getitem__)
        groups.setdefault(root, []).append(i)

    merged = []
    for root, indices in sorted(groups.items()):
        group = [detected[i] for i in indices]
        outer = detected[root]
        if len(group) > 1:
            front = np.unique(np.concatenate([p.front for p in group]))
            tris = np.setdiff1d(np.concatenate([p.tris for p in group]), front)
            outer = replace(outer, front=front, tris=tris, has_glass=any(p.has_glass for p in group),
                            layers=tuple(p.hole.plane.tris for p in group if p.hole.plane is not planes[root]))
        merged.append(outer)
    return merged


def _closed_pockets(holes, query, flat, keep_every=False):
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
        if closed.mean() < CLOSED:
            continue
        share = (closed & (depth > DEEP * unit)).mean()
        if keep_every or share >= DEEP_SHARE:
            cards.append(index)
        else:
            lo, hi = np.reshape(holes[index].box, (2, 2))
            plane = holes[index].plane
            centre = (lo + hi) / 2 @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
            flat(f"openings flat: {index} position={centre} size={hi - lo} deep_share={share:g} flat, left alone")
    return cards


def prism_rows(pocket, depth, uv):
    """Rows inside the quad, behind its plane within detector range."""
    from shapely import Polygon, intersects_xy

    lo, hi = pocket.box.reshape(2, 2)
    inside = (depth > pocket.card_depth) & (depth < DEPTH * pocket.hole.plane.unit)
    candidates = np.flatnonzero(inside.all(axis=1)
                                & ((uv >= lo) & (uv <= hi)).all(axis=(1, 2)))
    return candidates[intersects_xy(Polygon(pocket.outline), uv[candidates, :, 0], uv[candidates, :, 1]).all(axis=1)]


def pockets(src, holes: list[Hole], query: RayQuery, glass=(), *, flat=None, keep_every=False) -> list[Pocket]:
    """Find every source triangle wholly inside each pocket's prism."""
    result = []
    previous = None
    points = src.p[src.tri_v]
    glass = np.asarray(glass).reshape(-1, *src.tri_v.shape[1:], src.p.shape[-1])
    glass_centres = glass.mean(axis=1)
    for index in _closed_pockets(holes, query, flat or log, keep_every):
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
        tris = prism_rows(pocket, depth, uv)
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
    rim = Polygon(pocket.outline)
    prepare(rim)
    unowned = []
    for unit in units:
        corners = points[unit]
        if ((plane.depth(corners) <= pocket.card_depth).any()
                or not covers(rim, convex_hull(multipoints(plane.uv(corners)))).all()):
            unowned.append(unit)
    return np.concatenate(unowned) if unowned else np.empty(0, dtype=int)


def verify_coverage(source, cards, eyes, rows, samples, visible):
    """A row is covered if every eye ray reaching one of its samples hits a card first."""
    from r3d.cards.emit import QUAD_TRIANGLES
    from r3d.geometry import face_normals

    normals, _ = face_normals(cards.positions, cards.tris)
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
            # Only the front image represents a source surface coincident with its card.
            rays = directions[reached]
            hit, distance, face = cards.first_hits(origins[reached], rays)
            gap = depth[reached] - distance
            coincident = hit & (np.abs(gap) <= STEP)
            blocked = hit & (gap > STEP)
            blocked[coincident] = np.einsum("ij,ij->i", normals[face[coincident]], rays[coincident]) < 0
            visible[face[blocked] // len(QUAD_TRIANGLES), eye[reached][blocked]] = True
            covered[owner[reached][~blocked]] = False
    return covered, traced

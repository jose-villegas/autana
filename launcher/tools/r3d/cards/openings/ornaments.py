"""Grow wall rectangles and clip connected source parts in barycentric coordinates."""

from dataclasses import dataclass

import numpy as np
from shapely import MultiPoint, Polygon, STRtree, box, constrained_delaunay_triangles, union_all

from r3d.cards.openings.holes import RASTER
from r3d.cards.openings.rims import hole_rim, wall_rims
from r3d.geometry import (WELD_TOLERANCE, grouped_indices, part_labels, triangle_areas, triangle_search,
                          triangles_within, weld_map)
from r3d.mesh_source import with_triangles

# Distances in metres, converted once per plane.
MARGIN = .50
STRIP = RASTER
COVERAGE = .95
FRONT = 1.
BEHIND = .50
FLATTEN = .25
NEIGHBOURHOOD = 1.
# Suppress roundoff slivers where half-spaces meet on a source edge.
BARYCENTRIC_GRID = 1e-12


@dataclass(eq=False)
class Rectangle:
    plane: object
    members: list
    lo: np.ndarray
    hi: np.ndarray
    margin: np.ndarray
    wall: int
    rows: object = None
    touched: object = None
    objects: object = None
    swallowed: object = None
    mesh: object = None
    sky: float = 0.
    beyond: float = 0.

    @property
    def outline(self):
        from .emit import RIM_UVS
        return self.lo + RIM_UVS * (self.hi - self.lo)

    @property
    def corners(self):
        plane = self.plane
        return self.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n


def strip_extent(covered, strip, side, sign, pitch, unit):
    """Furthest covered coordinate in a strip with enough occupied cell interiors."""
    lo, hi = np.sort(strip.reshape(2, -1), axis=0)
    axis = (side + 1) % len(lo)
    starts = np.arange(0., hi[axis] - lo[axis], pitch)
    lower = np.tile(lo, (len(starts), 1))
    upper = np.tile(hi, (len(starts), 1))
    lower[:, axis] += starts
    upper[:, axis] = np.minimum(lower[:, axis] + pitch, hi[axis])
    inset = BARYCENTRIC_GRID * unit
    valid = ((upper - lower) > 2 * inset).all(axis=1)
    cells = box(*(lower[valid] + inset).T, *(upper[valid] - inset).T)
    hits, shapes = covered.query(cells, predicate="intersects")
    if not len(cells) or len(np.unique(hits)) < COVERAGE * len(cells):
        return None
    # Another coplanar wall can extend the overall bounds past this edge.
    region = box(*lo, *hi)
    return sign * max(sign * covered.geometries[i].intersection(region).bounds[side] for i in np.unique(shapes))


def rectangles(src, plane, holes, wall=0, indices=None):
    """Grow each side only over wall or opening, then merge to a fixed point."""
    loops = wall_rims(src, plane)
    outlines = []
    for index, hole in zip(range(len(holes)) if indices is None else indices, holes, strict=True):
        rim = hole_rim(hole, loops)
        outline = box(*hole.box) if rim is None else Polygon(rim).buffer(0)
        outlines.append((index, outline))
    if not outlines:
        return []
    faces = plane.uv(src.p[src.tri_v[plane.tris]])
    pitch = STRIP * plane.unit
    covered = STRtree([Polygon(face) for face in faces] + [shape for _, shape in outlines])
    result = []
    for index, shape in outlines:
        bounds = np.array(shape.bounds)
        growth = np.zeros_like(bounds)
        for side in range(len(bounds)):
            sign = -1 if side < len(bounds) // 2 else 1
            start = previous = bounds[side]
            advanced = 0.
            for step_index in range(1, int(np.ceil(MARGIN / STRIP)) + 1):
                target = min(MARGIN, step_index * STRIP)
                strip = bounds.copy()
                strip[(side + 2) % len(strip)] = previous
                previous = strip[side] = previous + sign * (target - advanced) * plane.unit
                advanced = target
                extent = strip_extent(covered, strip, side, sign, pitch, plane.unit)
                if extent is None:
                    break
                # Keep testing on the strip grid across seams, but end on the actual wall.
                growth[side] = min(target, sign * (extent - start) / plane.unit)
                bounds[side] = extent
        lo, hi = bounds.reshape(2, -1)
        members = [index]
        while True:
            other = next((r for r in result if (r.lo <= hi + WELD_TOLERANCE).all()
                          and (lo <= r.hi + WELD_TOLERANCE).all()), None)
            if other is None:
                break
            result.remove(other)
            members += other.members
            growth = np.where(np.r_[other.lo < lo, other.hi > hi], other.margin, growth)
            lo, hi = np.minimum(lo, other.lo), np.maximum(hi, other.hi)
        result.append(Rectangle(plane, sorted(members), lo, hi, growth, wall))
    return result


BASIS = np.array([[0., 0.], [1., 0.], [0., 1.]])
FACE = Polygon(BASIS)


def polygon_parts(section):
    """Keep area-bearing pieces at any depth, dropping edge and point contacts."""
    if isinstance(section, Polygon):
        if section.area:
            yield section
    elif section.area:
        for part in section.geoms:
            yield from polygon_parts(part)


def slab_section(face, depth, aperture, far):
    """Pull the aperture prism back to the triangle, including faces edge-on to the wall."""

    def half_space(values):
        inside = values >= 0
        if inside.all():
            return FACE
        if not inside.any():
            return Polygon()
        a = np.flatnonzero(inside != np.roll(inside, -1))
        b = (a + 1) % len(values)
        fraction = values[a] / (values[a] - values[b])
        cross = BASIS[a] + fraction[:, None] * (BASIS[b] - BASIS[a])
        return MultiPoint(np.vstack((BASIS[inside], cross))).convex_hull

    slab = half_space(depth).intersection(half_space(far - depth))
    if not slab.area:
        return Polygon()
    lo, hi = np.array(aperture.bounds).reshape(2, -1)
    for values in (face - lo, hi - face):
        for distances in values.T:
            if distances.max() <= 0:
                return Polygon()
            slab = slab.intersection(half_space(distances))
    return slab


def crosses(card, faces):
    """Intersect the triangle with the plane, then test that section against the open rectangle."""
    uv, depth = card.plane.uv(faces), card.plane.depth(faces)
    depth[np.abs(depth) < BARYCENTRIC_GRID * card.plane.unit] = 0.
    lo, hi = card.lo + WELD_TOLERANCE, card.hi - WELD_TOLERANCE
    possible = ((depth.min(axis=1) <= 0.) & (depth.max(axis=1) >= 0.)
                & (uv.max(axis=1) > lo).all(axis=1) & (uv.min(axis=1) < hi).all(axis=1))
    region = box(*lo, *hi)
    for i in np.flatnonzero(possible):
        z, points = depth[i], uv[i]
        a = np.flatnonzero(z * np.roll(z, -1) < 0)
        b = (a + 1) % len(z)
        hits = points[a] + (z[a] / (z[a] - z[b]))[:, None] * (points[b] - points[a])
        section = MultiPoint(np.vstack((points[z == 0], hits))).convex_hull
        possible[i] = region.intersects(section)
    return possible


def changed_crossings(card, source, faces):
    """New intersections and the original crossing rows. Corner order can change during compaction."""
    hits = np.flatnonzero(crosses(card, faces))
    if not len(hits):
        return hits, hits
    original = np.flatnonzero(crosses(card, source))
    allowed = {frozenset(map(tuple, face)) for face in source[original]}
    changed = [i for i in hits if frozenset(map(tuple, faces[i])) not in allowed]
    return np.asarray(changed, dtype=int), original


def crossing_patch(cards, points, active, faces, origins):
    """Source faces to keep at a changed intersection, or the incident fan of a new crossing."""
    source = points[active]
    reject = np.zeros(len(active), bool)
    for card in cards:
        changed, through = changed_crossings(card, source, faces)
        if not len(changed):
            continue
        if len(through):
            strip = source[through]
            lo, hi = strip.min(axis=1), strip.max(axis=1)
            fans = []
            for i in changed:
                face = faces[i]
                nearby = (hi >= face.min(axis=0)).all(axis=1) & (lo <= face.max(axis=0)).all(axis=1)
                if nearby.any():
                    reject[through[nearby]] = True
                else:
                    fans.append(i)
            changed = fans
        if len(changed):
            reject |= np.isin(active, origins[changed]).any(axis=1)
    return reject


def cut_wall(src, cards, *, sections=None, separate=None):
    """Subtract all prisms from each source face once, including edge-on faces."""
    # The retained set is a subset of the same cards on the same uncut source.
    cuts = {}
    if sections is None:
        sections = {}
    if any(card not in sections for card in cards):
        labels, _ = part_labels(src.p, src.tri_v, src.tri_o)
        search = triangle_search(src.p[src.tri_v])
        parts = grouped_indices(labels)
        protected = set(labels[separate]) if separate is not None else set()
    for card in cards:
        if card in sections:
            for row, section in sections[card]:
                cuts.setdefault(row, []).append(section)
            continue
        sections[card] = []
        plane = card.plane
        near, far = -FRONT * plane.unit, BEHIND * plane.unit
        radius = np.linalg.norm(np.r_[(card.hi - card.lo) / 2, max(-near, far)])
        candidates = triangles_within(search, card.corners.mean(axis=0), radius)
        points = search.corners[candidates]
        faces, z = plane.uv(points), plane.depth(points)
        nearby = ((faces.min(axis=1) < card.hi).all(axis=1) & (faces.max(axis=1) > card.lo).all(axis=1)
                  & (z.min(axis=1) <= far) & (z.max(axis=1) >= near))
        region = box(*card.lo, *card.hi)
        card.rows = candidates[nearby]
        wall = set(labels[plane.tris])
        allowed = {part for part in np.unique(labels[card.rows])
                   if part in wall or plane.depth(search.corners[parts[part]]).min() >= -FLATTEN * plane.unit}
        removed = []
        for local in np.flatnonzero(nearby):
            row = candidates[local]
            if labels[row] not in allowed or labels[row] in protected:
                continue
            section = slab_section(faces[local], z[local] - near, region, far - near)
            if section.area:
                cuts.setdefault(row, []).append(section)
                sections[card].append((row, section))
                removed.append(row)
        card.touched = np.asarray(removed, dtype=int)
        card.objects = np.unique(src.tri_o[card.touched])
    weights, rows = [], []
    for row, pieces in cuts.items():
        areas = [part for section in pieces for part in polygon_parts(section)]
        outside = FACE.difference(union_all(areas), grid_size=BARYCENTRIC_GRID)
        for piece in constrained_delaunay_triangles(outside).geoms:
            if piece.area <= np.finfo(float).eps:
                continue
            pairs = np.asarray(piece.exterior.coords)[:-1]
            if not piece.exterior.is_ccw:
                pairs = pairs[::-1]
            weights.append(np.column_stack((1 - pairs.sum(axis=1), pairs)))
            rows.append(row)
    removed = np.array(list(cuts), dtype=int)
    keep = np.setdiff1d(np.arange(len(src.tri_v)), removed)
    owners = np.concatenate((keep, np.asarray(rows, dtype=int)))
    weights = np.asarray(weights).reshape(-1, src.tri_v.shape[1], src.tri_v.shape[1])

    # Original indices also address the light-only faces. Append only new positions.
    def interpolate(values, indices):
        return (weights @ values[indices[rows]]).reshape(-1, values.shape[1])

    used = np.unique(src.tri_v[removed])
    added = interpolate(src.p, src.tri_v)
    first, inverse = weld_map(np.vstack((src.p[used], added)))
    fresh = first >= len(used)
    new = first[fresh] - len(used)
    ids = np.empty(len(first), dtype=int)
    ids[~fresh] = used[first[~fresh]]
    ids[fresh] = len(src.p) + np.arange(len(new))
    points = np.vstack((src.p, added[new]))
    faces = np.vstack((src.tri_v[keep], ids[inverse[len(used):]].reshape(-1, 3)))
    # Welding can collapse a positive barycentric area to an edge in model space.
    valid = np.ones(len(faces), dtype=bool)
    valid[len(keep):] = triangle_areas(points, faces[len(keep):]) > 0
    colours = src.colors
    if colours is not None:
        colours = np.vstack((colours, interpolate(colours, src.tri_v)[new]))

    uv, textures = src.uv, faces.copy()
    if len(uv):
        added = interpolate(uv, src.tri_t)
        textures = np.vstack((src.tri_t[keep], len(uv) + np.arange(len(added)).reshape(-1, 3)))
        uv = np.vstack((uv, added))
    return with_triangles(src, faces[valid], textures[valid], src.tri_m[owners[valid]], p=points, uv=uv,
                          colors=colours, tri_o=src.tri_o[owners[valid]], original_rows=owners[valid])


def collapse_edges(cards, surface, p, t, labels, cap, fixed, *, planar=False):
    """Contract adjacent border points only along one side, preserving owners and orientation."""
    from .emit import edge_runs

    for card in cards:
        for _, run in edge_runs(card, p, WELD_TOLERANCE):
            active = list(run[np.isin(run, t)])
            for vertex in active.copy():
                if fixed[vertex] or np.min(np.linalg.norm(card.corners - p[vertex], axis=1)) <= WELD_TOLERANCE:
                    continue
                at = active.index(vertex)
                incident = (t == vertex).any(axis=1)
                neighbours = active[max(0, at - 1):at] + active[at + 1:at + 2]
                if planar:
                    ring, counts = np.unique(t[incident], return_counts=True)
                    ends = ring[(ring != vertex) & (counts == 1)]
                    if len(ends) != 2 or set(ends) != set(neighbours):
                        continue
                    if np.any(np.abs(card.plane.depth(p[ring])) > BARYCENTRIC_GRID):
                        continue
                for other in neighbours:
                    removed = incident & (t == other).any(axis=1)
                    if not removed.any() or not np.isin(labels[removed], labels[~removed]).all():
                        continue
                    changed = t[incident & ~removed]
                    trial = np.where(changed == vertex, other, changed)
                    before, after = p[changed], p[trial]
                    normals = [np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0]) for f in (before, after)]
                    if (np.einsum("ij,ij->i", *normals) <= 0).any() or any(crosses(c, after).any() for c in cards):
                        continue
                    candidate = np.where(t[~removed] == vertex, other, t[~removed])
                    if surface.error(p, candidate) <= cap:
                        t, labels = candidate, labels[~removed]
                        active.remove(vertex)
                        break
    return t, labels

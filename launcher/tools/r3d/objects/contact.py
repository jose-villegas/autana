"""Deterministic vertex-to-surface contacts with border vertices on both objects."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache, cached_property
from typing import NamedTuple

import numpy as np
from scipy.spatial import cKDTree

from r3d.geometry import (TriangleSearch, closest_point_on_triangles, face_normals, grouped_indices, nearest_triangles, open_edges,
                          trial_key, triangle_search, triangles_near, weld_map)
from r3d.lit_mesh import POSITION_SCALE
from r3d.repair import seal_tolerance


@dataclass(frozen=True)
class Contact:
    a: int
    b: int
    vertices_a: np.ndarray
    vertices_b: np.ndarray
    unshared: bool = False


# Bounds candidate pairs in flight. A vertex with more candidates runs alone.
PAIR_BATCH = 1 << 20


def surface_border(pos, vertices, faces, tolerance):
    """(vertices within `tolerance` of a face, every corner of those faces, whether a touching vertex sits on no
    face corner); vertices are queried and tested PAIR_BATCH candidate pairs at a time."""
    vertices = np.asarray(vertices, dtype=int)
    if not len(vertices) or not len(faces):
        return set(), set(), False
    points, inverse = np.unique(pos[vertices], axis=0, return_inverse=True)
    return _surface_border(vertices, points, inverse, _face_query(pos, faces, tolerance), tolerance)


class _FaceQuery(NamedTuple):
    faces: np.ndarray
    corners: np.ndarray
    centres: np.ndarray
    radii: np.ndarray
    search: TriangleSearch
    reach: float | np.ndarray


def _face_query(pos, faces, tolerance):
    corners = pos[faces]
    search = triangle_search(corners)
    centres = search.tree.data
    radii = np.empty(len(faces))
    for _, rows, radius in search.groups:
        radii[rows] = radius
    reach = tolerance
    if np.issubdtype(pos.dtype, np.floating) and pos.dtype != np.float64:
        # Cover the rounding and squared-distance underflow of the native-dtype radius screen.
        precision = np.finfo(pos.dtype)
        centres = corners.mean(axis=1)
        centre_shift = np.linalg.norm(centres - search.tree.data, axis=1)
        native_radii = np.linalg.norm(corners - centres[:, None], axis=2).max(axis=1)
        threshold = (native_radii + tolerance).astype(np.float64)
        reach = np.maximum(0, np.maximum(np.sqrt(precision.tiny), threshold * (1 + np.sqrt(precision.eps)))
                           + centre_shift - radii)
        radii = native_radii
    return _FaceQuery(faces, corners, centres, radii, search, reach)


def _surface_border(vertices, points, inverse, query, tolerance):
    faces, corners, centres, radii, search, reach = query
    touched, shared = np.zeros(len(points), bool), np.zeros(len(points), bool)
    # All corners of a touched face must stay fixed: locking just the
    # incoming point would let the supporting surface move away from it.
    hit = np.zeros(len(faces), bool)
    for owner, candidate in triangles_near(search, points, reach, PAIR_BATCH):
        _mark_border(points, owner, candidate, corners, centres, radii, tolerance, touched, shared, hit)
    return set(vertices[touched[inverse]].tolist()), set(np.unique(faces[hit]).tolist()), bool(np.any(touched & ~shared))


def _mark_border(points, owner, candidate, corners, centres, radii, tolerance, touched, shared, hit):
    keep = np.linalg.norm(centres[candidate] - points[owner], axis=1) <= radii[candidate] + tolerance
    owner, candidate = owner[keep], candidate[keep]
    if len(owner):
        _, distance = closest_point_on_triangles(points[owner], *corners[candidate].transpose(1, 0, 2))
        near = distance <= tolerance
        owner, candidate = owner[near], candidate[near]
        touched[owner] = True
        on_corner = np.any(np.all(corners[candidate].astype(np.float32) ==
                                  points[owner, None].astype(np.float32), axis=2), axis=1)
        shared[owner[on_corner]] = True
        hit[candidate] = True


def _overlapping_pairs(lows, highs, incident):
    """Array-based sort and sweep (Ericson, Real-Time Collision Detection, section 7.5.2)."""
    order = np.argsort(lows[:, 0], kind="stable")
    ends = np.searchsorted(lows[order, 0], highs[order, 0], side="right")
    for start, (a, end) in enumerate(zip(order, ends), 1):
        others = order[start:end]
        others = others[(incident[a] | incident[others]) &
                        ~np.any(lows[a, 1:] > highs[others, 1:], axis=1) &
                        ~np.any(lows[others, 1:] > highs[a, 1:], axis=1)]
        yield from ((min(a, b), max(a, b)) for b in others)


def contact_pairs(pos, tris, tri_o, position_scale=POSITION_SCALE, among=None, *, reuse=None):
    """Surface contacts after a bounds sweep; `among` limits the incident objects."""
    groups = grouped_indices(tri_o)
    if not groups:
        return []
    tolerance = seal_tolerance(position_scale)
    owners = list(groups)
    objects = [tris[rows] for rows in groups.values()]
    vertices = [np.unique(faces).astype(int, copy=False) for faces in objects]
    points = [np.unique(pos[ids], axis=0, return_inverse=True) for ids in vertices]
    lows = np.array([p.min(axis=0) for p, _ in points]) - tolerance
    highs = np.array([p.max(axis=0) for p, _ in points]) + tolerance
    incident = np.array([among is None or obj in among for obj in owners])

    @cache
    def query(index):
        return _face_query(pos, objects[index], tolerance)

    @cache
    def geometry(index):
        ids = vertices[index]
        return trial_key(pos[ids], np.searchsorted(ids, objects[index]), tolerance)

    edges = []
    for a, b in sorted(_overlapping_pairs(lows, highs, incident)):
        key = (geometry(a), geometry(b)) if reuse is not None else None
        if key is not None and key in reuse:
            left, right, unshared = reuse[key]
            if len(left):
                edges.append(Contact(owners[a], owners[b], vertices[a][left], vertices[b][right], unshared))
            continue
        sa, sb, unshared_a = _surface_border(vertices[a], *points[a], query(b), tolerance)
        rb, ra, unshared_b = _surface_border(vertices[b], *points[b], query(a), tolerance)
        left = np.array(sorted(sa | ra), dtype=int)
        right = np.array(sorted(sb | rb), dtype=int)
        unshared = unshared_a or unshared_b
        if len(left):
            edges.append(Contact(owners[a], owners[b], left, right, unshared))
        if key is not None:
            reuse[key] = np.searchsorted(vertices[a], left), np.searchsorted(vertices[b], right), unshared
    return edges


def contact_graph(pos, tris, tri_o, position_scale=POSITION_SCALE, *, reuse=None):
    return contact_pairs(pos, tris, tri_o, position_scale, reuse=reuse)


# A probe must step past the one-tick contact tolerance to identify an open border.
CONTINUATION_TICKS = 2
# Two adjoining matches distinguish a seam from a single coincident edge.
MIN_SEAM_EDGES = 2


@dataclass(frozen=True)
class _Surface:
    points: np.ndarray
    faces: np.ndarray
    vertices: np.ndarray
    tolerance: float

    @cached_property
    def key(self):
        return trial_key(self.points, self.faces, self.tolerance)

    @cached_property
    def query(self):
        return _face_query(self.points, self.faces, self.tolerance)

    @property
    def search(self):
        return self.query.search

    @cached_property
    def normals(self):
        return face_normals(self.points, self.faces)[0]

    @cached_property
    def border(self):
        return open_edges(self.faces)[0]

    @cached_property
    def bounds(self):
        return self.points.min(axis=0) - self.tolerance, self.points.max(axis=0) + self.tolerance

    def near(self, samples):
        samples = samples.reshape(-1, 3)
        low, high = self.bounds
        near = np.all((samples >= low) & (samples <= high), axis=1)
        vertices = np.flatnonzero(near)
        if len(vertices):
            points, inverse = np.unique(samples[vertices], axis=0, return_inverse=True)
            hits, _, _ = _surface_border(vertices, points, inverse, self.query, self.tolerance)
            near[vertices] = np.isin(vertices, list(hits))
        return near

    def _front_normals(self, midpoint, distance, direction, normals, fronts):
        front = np.sum(np.cross(direction, normals) * fronts, axis=1) > 0
        away = np.flatnonzero(~front)
        if not len(away):
            return front
        # A crease can have two nearest faces, with only one that continues the parent winding.
        points = midpoint[away]
        reach = distance[away] + self.tolerance * np.finfo(np.float32).eps
        chosen = np.full(len(points), len(self.faces), dtype=int)
        for owner, candidate in triangles_near(self.search, points, reach.max(), PAIR_BATCH):
            rows = away[owner]
            facing = np.sum(np.cross(direction[rows], self.normals[candidate]) * fronts[rows], axis=1) > 0
            owner, candidate = owner[facing], candidate[facing]
            _, gap = closest_point_on_triangles(points[owner], *self.search.corners[candidate].transpose(1, 0, 2))
            tied = gap <= reach[owner]
            np.minimum.at(chosen, owner[tied], candidate[tied])
        found = chosen < len(self.faces)
        normals[away[found]] = self.normals[chosen[found]]
        front[away[found]] = True
        return front

    def edge_contact(self, ends, fronts=None):
        """Touching edge rows, continuation flags, partner normals and sample distances."""
        samples = np.concatenate((ends, ends.mean(axis=1, keepdims=True)), axis=1)
        rows = np.flatnonzero(self.near(samples).reshape(samples.shape[:2]).all(axis=1))
        samples = samples[rows]
        if not len(rows):
            return rows, np.empty(0, bool), np.empty((0, 3)), samples, np.empty(samples.shape[:2])
        nearest, _, distance = nearest_triangles(samples, self.search)
        distance = distance.reshape(samples.shape[:2])
        normals = self.normals[nearest.reshape(samples.shape[:2])[:, -1]]
        direction = ends[rows, 1] - ends[rows, 0]
        if fronts is not None:
            front = self._front_normals(samples[:, -1], distance[:, -1], direction, normals, fronts[rows])
            rows, samples, normals = rows[front], samples[front], normals[front]
            distance, direction = distance[front], direction[front]
        sideways = np.cross(normals, direction)
        length = np.linalg.norm(sideways, axis=1)
        valid = length > 0
        shift = sideways[valid] * (CONTINUATION_TICKS * self.tolerance / length[valid, None])
        mid = samples[valid, -1]
        resting = np.zeros(len(rows), dtype=bool)
        resting[valid] = self.near(np.stack((mid + shift, mid - shift), axis=1)).reshape(-1, 2).all(axis=1)
        return rows, resting, normals, samples, distance


def _seam_pairs(surface, partner):
    """Match connected open borders where the partner surface ends."""
    edges = surface.border
    if not len(edges) or not len(partner.border):
        return np.empty((0, 2), dtype=int)
    nodes, other = np.unique(edges), np.unique(partner.border)
    distance, index = cKDTree(partner.points[other]).query(surface.points[nodes])
    targets = np.full(len(surface.points), -1, dtype=int)
    close = distance <= surface.tolerance
    targets[nodes[close]] = other[index[close]]
    partner_edges = set(map(tuple, np.sort(partner.border, axis=1)))
    edges = edges[[(min(a, b), max(a, b)) in partner_edges for a, b in targets[edges]]]
    if not len(edges):
        return np.empty((0, 2), dtype=int)
    touching, resting, *_ = partner.edge_contact(surface.points[edges])
    edges = edges[touching[~resting]]
    # A matched edge belongs to a seam if its component contains at least two edges.
    degree = np.bincount(edges.ravel(), minlength=len(surface.points))
    nodes = np.unique(edges[(degree[edges].sum(axis=1) - 1) >= MIN_SEAM_EDGES])
    return np.column_stack((nodes, targets[nodes]))


def classify_contacts(points, faces, owners, links, tolerance, *, reuse=None):
    """Find seam snaps and cache the supporting surfaces of prepared rest objects."""
    partners = defaultdict(list)
    pairs = set()
    groups = grouped_indices(owners)

    @cache
    def surface(owner):
        used, local = np.unique(faces[groups[owner]], return_inverse=True)
        first, welded = weld_map(points[used].astype(np.float32), tolerance=None)
        return _Surface(points[used[first]], welded[local.reshape(-1, 3)], used[first], tolerance)

    for link in links:
        if link.a not in groups or link.b not in groups:
            continue
        for owner, other in ((link.a, link.b), (link.b, link.a)):
            a, b = surface(owner), surface(other)
            if reuse is None:
                seam = _seam_pairs(a, b)
            else:
                key = (_seam_pairs, a.key, b.key)
                if key not in reuse:
                    reuse[key] = _seam_pairs(a, b)
                seam = reuse[key]
            pairs.update((min(i, j), max(i, j)) for i, j in zip(a.vertices[seam[:, 0]], b.vertices[seam[:, 1]]))
            partners[owner].append((other, b, cKDTree(a.points[seam[:, 0]]) if len(seam) else None))
    return sorted(pairs), dict(partners)

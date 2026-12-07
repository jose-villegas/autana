"""Deterministic vertex-to-surface contacts with border vertices on both objects."""

from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from functools import cache, cached_property

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from r3d.geometry import (closest_point_on_triangles, edge_uses, face_normals, grouped_indices, nearest_triangles,
                          triangle_search, triangles_near, weld_map)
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
    return faces, corners, centres, radii, search, reach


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


def contact_pairs(pos, tris, tri_o, position_scale=POSITION_SCALE, among=None):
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

    edges = []
    for a, b in sorted(_overlapping_pairs(lows, highs, incident)):
        sa, sb, unshared_a = _surface_border(vertices[a], *points[a], query(b), tolerance)
        rb, ra, unshared_b = _surface_border(vertices[b], *points[b], query(a), tolerance)
        if sa or rb:
            edges.append(Contact(owners[a], owners[b], np.array(sorted(sa | ra), dtype=int),
                                 np.array(sorted(sb | rb), dtype=int), unshared_a or unshared_b))
    return edges


def contact_graph(pos, tris, tri_o, position_scale=POSITION_SCALE):
    return contact_pairs(pos, tris, tri_o, position_scale)


CONTINUATION_TICKS = 2
MIN_SEAM_EDGES = 2


class ContactKind(Enum):
    RESTING = "resting"
    EDGE = "edge-to-edge"
    PARTIAL = "partial or point"


@dataclass(frozen=True)
class _Surface:
    points: np.ndarray
    faces: np.ndarray
    vertices: np.ndarray
    tolerance: float

    @cached_property
    def query(self):
        return _face_query(self.points, self.faces, self.tolerance)

    @cached_property
    def normals(self):
        return face_normals(self.points, self.faces)[0]

    @cached_property
    def edges(self):
        return edge_uses(self.faces)

    @cached_property
    def border(self):
        edges, _, uses = self.edges
        return edges[(uses == 1) & (edges[:, 0] != edges[:, 1])]

    def near(self, samples):
        samples = np.asarray(samples).reshape(-1, 3)
        if not len(samples):
            return np.zeros(0, dtype=bool)
        vertices = np.arange(len(samples))
        points, inverse = np.unique(samples, axis=0, return_inverse=True)
        hits, _, _ = _surface_border(vertices, points, inverse, self.query, self.tolerance)
        return np.isin(vertices, list(hits))

    def continues(self, ends):
        if not len(ends):
            return np.zeros(0, dtype=bool)
        midpoint = ends.mean(axis=1)
        *_, search, _reach = self.query
        nearest, _, _ = nearest_triangles(midpoint, search)
        sideways = np.cross(self.normals[nearest], ends[:, 1] - ends[:, 0])
        length = np.linalg.norm(sideways, axis=1)
        valid = length > 0
        shift = np.divide(sideways, length[:, None], out=np.zeros_like(sideways), where=valid[:, None])
        shift *= CONTINUATION_TICKS * self.tolerance
        return valid & self.near(np.stack((midpoint + shift, midpoint - shift), axis=1)).reshape(-1, 2).all(axis=1)


def _object_surfaces(points, faces, owners, involved, tolerance):
    surfaces = {}
    for owner, rows in grouped_indices(owners).items():
        if owner in involved:
            used, local = np.unique(faces[rows], return_inverse=True)
            first, welded = weld_map(points[used].astype(np.float32), tolerance=None)
            vertices = used[first]
            surfaces[owner] = _Surface(points[vertices], welded[local.reshape(-1, 3)], vertices, tolerance)
    return surfaces


def _components(pairs):
    nodes, local = np.unique(pairs, return_inverse=True)
    a, b = local.reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(nodes),) * 2)
    count, groups = connected_components(graph, directed=False)
    return nodes, groups, count, a


def _seam_pairs(surface, partner):
    """Keep vertex matches along consecutive edges of both open borders."""
    edges = surface.border
    if not len(edges) or not len(partner.border):
        return np.empty((0, 2), dtype=int)
    nodes, other = np.unique(edges), np.unique(partner.border)
    distance, index = cKDTree(partner.points[other]).query(surface.points[nodes])
    targets = np.full(len(surface.points), -1, dtype=int)
    close = distance <= surface.tolerance
    targets[nodes[close]] = other[index[close]]
    partner_edges = set(map(tuple, partner.border))
    keep = [(min(a, b), max(a, b)) in partner_edges for a, b in targets[edges]]
    edges = edges[keep]
    if not len(edges):
        return np.empty((0, 2), dtype=int)
    nodes, groups, _, a = _components(edges)
    nodes = nodes[np.bincount(groups[a])[groups] >= MIN_SEAM_EDGES]
    return np.column_stack((nodes, targets[nodes]))


def _classify(surface, partner):
    touching = partner.near(surface.points)
    edges = surface.edges[0]
    edges = edges[touching[edges].all(axis=1) & (edges[:, 0] != edges[:, 1])]
    ends = surface.points[edges]
    on_partner = partner.near(ends.mean(axis=1))
    resting = np.zeros(len(surface.points), dtype=bool)
    resting[edges[on_partner][partner.continues(ends[on_partner])].ravel()] = True
    joined = np.zeros(len(surface.points), dtype=bool)
    joined[_seam_pairs(surface, partner)[:, 0]] = True
    return {
        ContactKind.RESTING: surface.vertices[touching & resting],
        ContactKind.EDGE: surface.vertices[touching & ~resting & joined],
        ContactKind.PARTIAL: surface.vertices[touching & ~resting & ~joined],
    }


def classify_contacts(source, points, faces, owners, position_scale):
    """Classify source contacts and find their seam pairs on the prepared rest."""
    source_points, source_faces, source_owners = source
    source_rows = np.isin(source_owners, np.unique(owners))
    source_faces, source_owners = source_faces[source_rows], source_owners[source_rows]
    links = contact_graph(source_points, source_faces, source_owners, position_scale)
    involved = {obj for link in links for obj in (link.a, link.b)}
    tolerance = seal_tolerance(position_scale)
    original = _object_surfaces(source_points, source_faces, source_owners, involved, tolerance)
    prepared = _object_surfaces(points, faces, owners, involved, tolerance)
    classes, partners = defaultdict(set), defaultdict(list)
    pairs = set()
    for link in links:
        for owner, other in ((link.a, link.b), (link.b, link.a)):
            partner = original[other]
            for kind, vertices in _classify(original[owner], partner).items():
                classes[kind].update((owner, i) for i in vertices)
            a, b = prepared[owner], prepared[other]
            seam = _seam_pairs(a, b)
            nearby = a.border[np.isin(a.border, seam[:, 0]).all(axis=1)]
            supported = nearby[partner.continues(a.points[nearby])].ravel()
            seam = seam[~np.isin(seam[:, 0], supported)]
            pairs.update((min(i, j), max(i, j)) for i, j in zip(a.vertices[seam[:, 0]], b.vertices[seam[:, 1]]))
            partners[owner].append((partner, cKDTree(a.points[seam[:, 0]]) if len(seam) else None))
    seen = set()
    for kind in ContactKind:
        classes[kind].difference_update(seen)
        seen.update(classes[kind])
    return classes, sorted(pairs), dict(partners)


def partial_edges(ends, partners):
    """Select border edges on a partner surface that neither continues nor forms a seam."""
    samples = np.concatenate((ends, ends.mean(axis=1, keepdims=True)), axis=1)
    resting = np.zeros(len(ends), dtype=bool)
    partial = np.zeros(len(ends), dtype=bool)
    for partner, seam in partners:
        touching = partner.near(samples).reshape(len(ends), samples.shape[1]).all(axis=1)
        if touching.any():
            resting[touching] |= partner.continues(ends[touching])
            if seam is not None:
                touching &= ~(seam.query(ends)[0] <= partner.tolerance).all(axis=1)
            partial |= touching
    return partial & ~resting


def snap_seams(points, triangles, pairs, held):
    """Snap whole position components, keeping vertex attributes and locking rejected moves."""
    first, same = weld_map(points.astype(np.float32), tolerance=None)
    pairs = same[np.asarray(pairs, dtype=int).reshape(-1, 2)]
    apart = pairs[pairs[:, 0] != pairs[:, 1]]
    if not len(apart):
        return points, held, 0, 0
    nodes, groups, count, _ = _components(apart)
    held_positions = np.full(len(first), len(points), dtype=int)
    np.minimum.at(held_positions, same[held], np.flatnonzero(held))
    pinned = held_positions[nodes] < len(points)
    leaders = np.full(count, len(points), dtype=int)
    np.minimum.at(leaders, groups[pinned], held_positions[nodes[pinned]])
    free = leaders == len(points)
    np.minimum.at(leaders, groups[free[groups]], first[nodes[free[groups]]])
    stuck = np.bincount(groups[pinned], minlength=count) > 1
    position_groups = np.full(len(first), -1, dtype=int)
    position_groups[nodes] = groups
    vertex_groups = position_groups[same]
    incident = triangles[np.any(vertex_groups[triangles] >= 0, axis=1)]
    before = points[incident]
    normals = np.cross(before[:, 1] - before[:, 0], before[:, 2] - before[:, 0])
    valid = np.any(normals != 0, axis=1)
    snapped = points.copy()
    while True:
        moving = (vertex_groups >= 0) & ~stuck[vertex_groups]
        snapped[moving] = points[leaders[vertex_groups[moving]]]
        after = snapped[incident].astype(np.float32).astype(np.float64)
        new_normals = np.cross(after[:, 1] - after[:, 0], after[:, 2] - after[:, 0])
        folded = valid & moving[incident].any(axis=1) & (np.sum(normals * new_normals, axis=1) <= 0)
        if not folded.any():
            break
        rejected = incident[folded]
        stuck[vertex_groups[rejected[moving[rejected]]]] = True
        snapped[:] = points
    locked = held | ((vertex_groups >= 0) & stuck[vertex_groups])
    return snapped, locked, int(np.count_nonzero(np.any(snapped != points, axis=1))), int(stuck.sum())

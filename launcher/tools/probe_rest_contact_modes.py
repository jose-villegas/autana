"""Classify rest contact borders for the allocation floor probe."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from r3d.geometry import (distinct_corners, edge_uses, face_normals, grouped_indices, nearest_triangles,
                          triangle_search, weld_map)
from r3d.objects import contact


CONTINUATION_TICKS = 2
MIN_SEAM_EDGES = 2
RESTING = "resting"
EDGE = "edge-to-edge"
PARTIAL = "partial or point"


@dataclass(frozen=True)
class Surface:
    points: np.ndarray
    triangles: np.ndarray
    ids: np.ndarray

    @cached_property
    def search(self):
        return triangle_search(self.points[self.triangles])

    @cached_property
    def normals(self):
        return face_normals(self.points, self.triangles)[0]

    @cached_property
    def edges(self):
        return edge_uses(self.triangles)

    @cached_property
    def border(self):
        edges, _, uses = self.edges
        return edges[(uses == 1) & (edges[:, 0] != edges[:, 1])]

    def near(self, samples, tolerance):
        samples = np.asarray(samples).reshape(-1, 3)
        query = np.concatenate((self.points, samples))
        indices = np.arange(len(self.points), len(query))
        hits, _, _ = contact.surface_border(query, indices, self.triangles, tolerance)
        return np.isin(indices, list(hits))

    def continues(self, ends, tolerance):
        if not len(ends):
            return np.zeros(0, dtype=bool)
        midpoint = ends.mean(axis=1)
        nearest, _, _ = nearest_triangles(midpoint, self.search)
        sideways = np.cross(self.normals[nearest], ends[:, 1] - ends[:, 0])
        length = np.linalg.norm(sideways, axis=1)
        valid = length > 0
        shift = np.divide(sideways, length[:, None], out=np.zeros_like(sideways), where=valid[:, None])
        shift *= CONTINUATION_TICKS * tolerance
        # Both samples distinguish a continuing surface from a second surface that ends at this seam.
        h = self.near(np.stack((midpoint + shift, midpoint - shift), axis=1), tolerance)
        return valid & h.reshape(-1, 2).all(axis=1)


def object_surfaces(points, triangles, owners):
    surfaces = {}
    for owner, rows in grouped_indices(owners).items():
        used, local = np.unique(triangles[rows], return_inverse=True)
        first, welded = weld_map(points[used].astype(np.float32), tolerance=None)
        representatives = used[first]
        surfaces[owner] = Surface(points[representatives], welded[local.reshape(-1, 3)], representatives)
    return surfaces


def seam_components(surface, partner, tolerance):
    """Vertex pairs on consecutive edges of both open borders."""
    edges = surface.border
    if not len(edges) or not len(partner.border):
        return np.empty((0, 2), dtype=int)
    nodes = np.unique(edges)
    other_nodes = np.unique(partner.border)
    tree = cKDTree(partner.points[other_nodes])
    distance, index = tree.query(surface.points[nodes])
    targets = np.full(len(surface.points), -1, dtype=int)
    close = distance <= tolerance
    targets[nodes[close]] = other_nodes[index[close]]
    matches = targets[edges]
    partner_edges = set(map(tuple, partner.border))
    keep = np.array([a >= 0 and b >= 0 and (min(a, b), max(a, b)) in partner_edges
                     for a, b in matches])
    edges = edges[keep]
    if not len(edges):
        return np.empty((0, 2), dtype=int)
    nodes, local = np.unique(edges, return_inverse=True)
    a, b = local.reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(nodes), len(nodes)))
    _, components = connected_components(graph, directed=False)
    counts = np.bincount(components[a])
    nodes = nodes[counts[components] >= MIN_SEAM_EDGES]
    return np.column_stack((nodes, targets[nodes]))


def classified_vertices(surface, partner, seam, tolerance):
    touching = partner.near(surface.points, tolerance)
    edges = surface.edges[0]
    edges = edges[np.all(touching[edges], axis=1) & (edges[:, 0] != edges[:, 1])]
    candidates = surface.points[edges]
    if len(candidates):
        on_partner = partner.near(candidates.mean(axis=1), tolerance)
        edges, candidates = edges[on_partner], candidates[on_partner]
    resting = np.zeros(len(surface.points), dtype=bool)
    resting[edges[partner.continues(candidates, tolerance)].ravel()] = True
    joined = np.zeros(len(surface.points), dtype=bool)
    joined[seam[:, 0]] = True
    return {
        RESTING: surface.ids[touching & resting],
        EDGE: surface.ids[touching & ~resting & joined],
        PARTIAL: surface.ids[touching & ~resting & ~joined],
    }


def classify_contacts(source, surfaces, links, tolerance):
    """Source vertex counts, prepared seam pairs and donor surfaces for partial borders."""
    classes = defaultdict(set)
    seam_pairs = set()
    donors = defaultdict(list)
    for link in links:
        if link.a not in surfaces or link.b not in surfaces:
            continue
        for obj, other in ((link.a, link.b), (link.b, link.a)):
            original, partner = source[obj], source[other]
            correspondence = seam_components(original, partner, tolerance)
            for kind, ids in classified_vertices(original, partner, correspondence, tolerance).items():
                classes[kind].update((obj, int(i)) for i in ids)
            a, b = surfaces[obj], surfaces[other]
            seam = seam_components(a, b, tolerance)
            nearby = a.border[np.isin(a.border, seam[:, 0]).all(axis=1)]
            resting = partner.continues(a.points[nearby], tolerance)
            supported = set(nearby[resting].ravel())
            seam = np.array([(i, j) for i, j in seam if i not in supported], dtype=int).reshape(-1, 2)
            matches = np.column_stack((a.ids[seam[:, 0]], b.ids[seam[:, 1]]))
            seam_pairs.update((min(i, j), max(i, j)) for i, j in matches)
            tree = cKDTree(a.points[seam[:, 0]]) if len(seam) else None
            donors[obj].append((partner, tree))
    order = (RESTING, EDGE, PARTIAL)
    seen = set()
    counts = {}
    for kind in order:
        counts[kind] = len(classes[kind] - seen)
        seen.update(classes[kind])
    return counts, sorted(seam_pairs), donors


def partial_edge_count(ends, _source, donors, tolerance):
    """Only partial contacts add skirts. A surface that continues covers the slit."""
    midpoint = ends.mean(axis=1, keepdims=True)
    samples = np.concatenate((ends, midpoint), axis=1)
    resting = np.zeros(len(ends), dtype=bool)
    partial = np.zeros(len(ends), dtype=bool)
    for partner, seam in donors:
        touching = partner.near(samples, tolerance).reshape(len(ends), -1).all(axis=1)
        if not touching.any():
            continue
        resting[touching] |= partner.continues(ends[touching], tolerance)
        if seam is not None:
            touching &= ~(seam.query(ends)[0] <= tolerance).all(axis=1)
        partial |= touching
    return int(np.count_nonzero(partial & ~resting))


def weld_seams(points, colours, triangles, labels, pairs, held, *, weld):
    """Remap compatible seam corners and lock the vertices of any unmatched seam."""
    pairs = np.asarray(pairs, dtype=int).reshape(-1, 2)
    if not len(pairs):
        return triangles, held, 0
    _, same_position = weld_map(points.astype(np.float32), tolerance=None)

    def lock(corners):
        return held | np.isin(same_position, same_position[np.unique(corners)])

    if not weld:
        return triangles, lock(pairs), 0
    incident = grouped_indices(triangles.ravel())
    different = pairs[:, 0] != pairs[:, 1]
    distinct = pairs[different]
    material = {i: set(labels[incident[i] // triangles.shape[1]]) for i in np.unique(distinct)}
    compatible = [np.array_equal(colours[a], colours[b]) and material[a] == material[b]
                  and not (held[a] and held[b] and same_position[a] != same_position[b]) for a, b in distinct]
    compatible = np.asarray(compatible, dtype=bool)
    welded = distinct[compatible]
    if not len(welded):
        return triangles, lock(distinct), 0
    nodes, corners = np.unique(welded, return_inverse=True)
    a, b = corners.reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(nodes), len(nodes)))
    size, components = connected_components(graph, directed=False)
    leaders = np.full(size, len(points), dtype=int)
    held_nodes = held[nodes]
    np.minimum.at(leaders, components[held_nodes], nodes[held_nodes])
    free = leaders[components] == len(points)
    np.minimum.at(leaders, components[free], nodes[free])
    remap = np.arange(len(points))
    remap[nodes] = leaders[components]
    result = remap[triangles]
    degenerate = distinct_corners(triangles) & ~distinct_corners(result)
    changed_held = held_nodes & (same_position[nodes] != same_position[remap[nodes]])
    rejected = np.concatenate((result[degenerate].ravel(), remap[nodes[changed_held]]))
    reject = np.isin(leaders[components], rejected)
    if reject.any():
        remap[nodes[reject]] = nodes[reject]
        result = remap[triangles]
    locks = lock(np.concatenate((distinct[~compatible].ravel(), nodes[reject])))
    locks[remap[locks]] = True
    return result, locks, int(np.count_nonzero(remap[nodes] != nodes))


def snap_seams(points, triangles, pairs, held):
    """Move each seam pair onto one position, keeping both vertices and their attributes, and lock what cannot move."""
    pairs = np.asarray(pairs, dtype=int).reshape(-1, 2)
    _, same_position = weld_map(points.astype(np.float32), tolerance=None)
    apart = pairs[same_position[pairs[:, 0]] != same_position[pairs[:, 1]]]
    if not len(apart):
        return points, held, 0, 0
    nodes, corners = np.unique(apart, return_inverse=True)
    a, b = corners.reshape(-1, 2).T
    size, components = connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(len(nodes),) * 2),
                                            directed=False)
    held_nodes = held[nodes]
    held_positions = defaultdict(set)
    for component, position in zip(components[held_nodes], same_position[nodes[held_nodes]]):
        held_positions[component].add(position)
    leaders = np.full(size, len(points), dtype=int)
    np.minimum.at(leaders, components[held_nodes], nodes[held_nodes])
    free = leaders[components] == len(points)
    np.minimum.at(leaders, components[free], nodes[free])
    stuck = np.array([len(held_positions[c]) > 1 for c in range(size)], dtype=bool)
    snapped = points.copy()
    moving = ~stuck[components]
    snapped[nodes[moving]] = points[leaders[components][moving]]
    _, after = weld_map(snapped.astype(np.float32), tolerance=None)
    before_ok = distinct_corners(same_position[triangles])
    folded = before_ok & ~distinct_corners(after[triangles])
    if folded.any():
        bad = np.isin(nodes, triangles[folded].ravel())
        stuck[np.unique(components[bad])] = True
        moving = ~stuck[components]
        snapped = points.copy()
        snapped[nodes[moving]] = points[leaders[components][moving]]
    locks = held | np.isin(same_position, same_position[nodes[~moving]])
    return snapped, locks, int(np.count_nonzero(moving & (nodes != leaders[components]))), int(stuck.sum())

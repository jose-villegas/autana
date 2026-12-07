"""Extend partial rest contacts inward from the simplified open border."""

from dataclasses import dataclass

import numpy as np

from r3d.geometry import corner_edges, edge_uses, face_normals, grouped_indices, weld_map
from .contact import partial_edges
from .detail import surface_error


TRIANGLES_PER_QUAD = 2


@dataclass(frozen=True)
class SkirtEdges:
    corners: np.ndarray
    adjacent: np.ndarray
    normals: np.ndarray


def skirt_edges(points, faces, owners, partners):
    """Keep the directed corners of each matching open edge in the simplified piece."""
    borders = {}
    _, welded = weld_map(points.astype(np.float32), tolerance=None)
    edges, slots, uses = edge_uses(welded[faces])
    open_edge = (uses[slots] == 1) & (edges[slots, 0] != edges[slots, 1])
    adjacent = np.flatnonzero(open_edge) % len(faces)
    corners = corner_edges(faces)[open_edge]
    for owner, rows in grouped_indices(owners[adjacent]).items():
        if owner not in partners:
            continue
        parent = adjacent[rows]
        ends = corners[rows]
        normals, areas = face_normals(points, faces[parent])
        keep = (areas > 0) & partial_edges(points[ends], partners[owner])
        if np.any(keep):
            borders[owner] = SkirtEdges(ends[keep], parent[keep], normals[keep])
    return borders


def append_skirts(points, attributes, faces, labels, borders, source_points, source_faces, source_owners, owners, tick):
    """Continue the surface winding over each quad, copying the adjacent edge attributes."""
    mesh = points, attributes, faces, labels
    if not borders:
        return mesh, None
    positions, values, triangles, materials = [points], [attributes], [faces], [labels]
    corner_sources = [np.arange(faces.size).reshape(faces.shape)]
    offset = len(points)
    for owner, border in borders.items():
        depth = max(tick, surface_error(source_points, source_faces[source_owners == owner], points, faces[owners == owner]))
        ends = border.corners
        lowered = points[ends] - depth * border.normals[:, None, :]
        a, b = ends.T
        lower_a, lower_b = np.arange(offset, offset + ends.size).reshape(ends.shape).T
        positions.append(lowered.reshape(-1, points.shape[1]))
        values.append(attributes[ends.ravel()])
        triangles.append(np.column_stack((b, a, lower_a, b, lower_a, lower_b)).reshape(-1, 3))
        materials.append(np.repeat(labels[border.adjacent], TRIANGLES_PER_QUAD))
        slots = np.argmax(faces[border.adjacent, :, None] == ends[:, None, :], axis=1)
        edge_a, edge_b = (border.adjacent[:, None] * faces.shape[1] + slots).T
        corner_sources.append(np.column_stack((edge_b, edge_a, edge_a, edge_b, edge_a, edge_b)).reshape(-1, 3))
        offset += ends.size
    return tuple(np.concatenate(parts) for parts in (positions, values, triangles, materials)), np.concatenate(corner_sources)

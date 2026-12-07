"""Extend simplified open borders into their contact partners (Ulrich 2002)."""

from dataclasses import dataclass

import numpy as np

from r3d.geometry import (face_normals, grouped_indices, nearest_triangles, open_edges, triangle_search,
                          weld_map)


TRIANGLES_PER_QUAD = 2


@dataclass(frozen=True)
class SkirtEdges:
    adjacent: np.ndarray
    corners: np.ndarray
    normals: np.ndarray
    depth: np.ndarray


def skirt_edges(points, faces, owners, partners):
    """Return one strip per exposed contact edge, wound as the adjoining face."""
    if not partners or not len(faces):
        return None
    _, welded = weld_map(points.astype(np.float32), tolerance=None)
    edges, parents = open_edges(welded[faces])
    if not len(edges):
        return None
    # Position welding can hide a colour seam, so recover corners from the parent face.
    corners = np.argmax(welded[faces[parents, :, None]] == edges[:, None, :], axis=1)
    ends = points[faces[parents[:, None], corners]]
    groups = grouped_indices(owners)
    searches = {}
    depth = np.zeros(len(ends))
    normals = np.zeros((len(ends), points.shape[1]))
    for owner, indices in grouped_indices(owners[parents]).items():
        if owner not in partners:
            continue
        border = ends[indices]
        a, b = border.transpose(1, 0, 2)
        parent_normals = face_normals(points, faces[parents[indices]])[0]
        for other, source, seam in partners[owner]:
            if other not in groups:
                continue
            touching, resting, normal, samples, source_distance = source.edge_contact(border)
            direction = (b - a)[touching]
            keep = np.sum(np.cross(direction, normal) * parent_normals[touching], axis=1) > 0
            if seam is not None:
                keep &= ~(seam.query(border[touching])[0] <= source.tolerance).all(axis=1)
            if not keep.any():
                continue
            if other not in searches:
                searches[other] = triangle_search(points[faces[groups[other]]])
            search = searches[other]
            samples = samples[keep]
            tri, bary, distance = nearest_triangles(samples, search)
            closest = np.einsum('ij,ijk->ik', bary, search.corners[tri]).reshape(samples.shape)
            # A resting edge needs a skirt when the gap opens along the extension.
            away = np.einsum('ijk,ik->ij', samples - closest, normal[keep])
            exposed = (away > source.tolerance * np.finfo(np.float32).eps).any(axis=1) | ~resting[keep]
            gap = np.maximum(distance.reshape(samples.shape[:2]), source_distance[keep]).max(axis=1)
            ticks = np.maximum(1, np.ceil(gap / source.tolerance))
            lengths = np.where(exposed, ticks * source.tolerance, 0)
            rows = indices[touching[keep]]
            better = lengths > depth[rows]
            depth[rows[better]] = lengths[better]
            normals[rows[better]] = normal[keep][better]
    keep = depth > 0
    return SkirtEdges(parents[keep], corners[keep], normals[keep], depth[keep]) if keep.any() else None


def append_skirts(points, attributes, faces, labels, borders):
    """Continue the parent winding and copy its final corner attributes."""
    if borders is None:
        return points, attributes, faces, labels
    ends = faces[borders.adjacent[:, None], borders.corners]
    lowered = points[ends] - borders.depth[:, None, None] * borders.normals[:, None, :]
    a, b = ends.T
    lower_a, lower_b = np.arange(len(points), len(points) + ends.size).reshape(ends.shape).T
    quads = np.column_stack((b, a, lower_a, b, lower_a, lower_b)).reshape(-1, faces.shape[1])
    return (np.concatenate((points, lowered.reshape(-1, points.shape[1]))),
            np.concatenate((attributes, attributes[ends.ravel()])),
            np.concatenate((faces, quads)),
            np.concatenate((labels, np.repeat(labels[borders.adjacent], TRIANGLES_PER_QUAD, axis=0))))

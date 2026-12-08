"""Whole objects a source places twice on one spot: the same surface drawn twice, which ties with itself in depth."""

from dataclasses import dataclass

import numpy as np

from r3d.geometry import closest_point_on_triangles, face_normals, triangle_search, triangles_near

# Faces closer to parallel than this cosine (2.6 degrees) are one surface to the depth test, which tells layers apart
# only along their normal.
COINCIDENT_PARALLEL = 0.999
# A face counts as lying on another when its centroid and its corners pulled this share of the way in all do, so a
# face that only shares an edge with it does not.
COVER_INSET = 0.02
COVER_PAIR_BATCH = 1 << 22


@dataclass(frozen=True)
class StackedCopies:
    """What stacked_copies drops: `drop` per face, and per dropped object the object that keeps its surface."""
    drop: np.ndarray
    kept_by: dict


def stacked_copies(p, tris, objects, tolerance):
    """Whole objects that lie, face by face, on another object's faces: facing the same way, parallel and within
    `tolerance` (model units), the same surface placed twice. The depth test picks between such copies pixel by
    pixel; dropping one leaves the other drawing the same surface. Of two copies the object of larger area stays,
    then the lower index; an object drops only when every face lies on faces that stay."""
    p = np.asarray(p, dtype=np.float64)
    tris = np.asarray(tris)
    objects = np.asarray(objects)
    normal, area = face_normals(p, tris)
    corners = p[tris]
    centre = corners.mean(axis=1)
    object_area = np.zeros(objects.max() + 1 if len(objects) else 0)
    np.add.at(object_area, objects, area)
    points = np.concatenate([centre[:, None], corners + COVER_INSET * (centre[:, None] - corners)], axis=1)
    slots = points.shape[1]
    points = points.reshape(-1, 3)
    point_face = np.repeat(np.arange(len(tris)), slots)
    found = []
    for query, face in triangles_near(triangle_search(corners), points, tolerance, COVER_PAIR_BATCH):
        own = point_face[query]
        mine, theirs = objects[own], objects[face]
        larger = (object_area[theirs] > object_area[mine]) | ((object_area[theirs] == object_area[mine]) & (theirs < mine))
        keep = larger & ((normal[face] * normal[own]).sum(axis=1) > COINCIDENT_PARALLEL)
        query, face = query[keep], face[keep]
        _, distance = closest_point_on_triangles(points[query], *(corners[face, k] for k in range(3)))
        found.append(np.column_stack([query[distance <= tolerance], face[distance <= tolerance]]))
    cover = np.concatenate(found) if found else np.zeros((0, 2), dtype=int)
    drop = np.zeros(len(tris), dtype=bool)
    drop[point_face[cover[:, 0]]] = True
    while True:
        live = cover[~drop[cover[:, 1]]]
        covered = np.zeros(len(points), dtype=bool)
        covered[live[:, 0]] = True
        lies = covered.reshape(-1, slots).all(axis=1)
        whole = np.ones(len(object_area), dtype=bool)
        np.logical_and.at(whole, objects, lies)
        settled = drop & whole[objects]
        if (settled == drop).all():
            break
        drop = settled
    live = cover[drop[point_face[cover[:, 0]]] & ~drop[cover[:, 1]]]
    kept_by = {int(lost): int(by) for lost, by in zip(objects[point_face[live[:, 0]]], objects[live[:, 1]])}
    return StackedCopies(drop, kept_by)

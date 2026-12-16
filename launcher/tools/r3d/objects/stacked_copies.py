"""Whole objects a source places twice on one spot: the same surface drawn twice, which ties with itself in depth."""

from dataclasses import dataclass

import numpy as np

from r3d import log
from r3d.geometry import closest_point_on_triangles, face_normals, triangle_search, triangles_near
from r3d.lit_mesh import POSITION_SCALE
from r3d.mesh_source import with_triangles
from r3d.objects.contact import PAIR_BATCH
from r3d.repair import seal_tolerance
from r3d.worker_pool import NULL_RECORDER

# Faces closer to parallel than this cosine (2.6 degrees) are one surface to the depth test, which tells layers apart
# only along their normal.
COINCIDENT_PARALLEL = 0.999
# A face lies on another when its corners pulled this share of the way in all lie on that one face. The other face is
# convex, so the whole inset face is on it; a face that only shares an edge with it does not count.
COVER_INSET = 0.02


@dataclass(frozen=True)
class StackedCopies:
    """What stacked_copies drops: `drop` per face, and per dropped object the object that keeps its surface."""
    drop: np.ndarray
    kept_by: dict


def stacked_copies(p, tris, objects, tolerance, *, materials=None):
    """Whole objects that lie, face by face, on another object's faces: facing the same way, parallel and within
    `tolerance` (model units), the same surface placed twice. The depth test picks between such copies pixel by
    pixel; dropping one leaves the other drawing the same surface. Of two copies the object of larger area stays,
    then the lower index. An object drops only when each of its faces lies on one face of an object that stays, so
    a copy triangulated another way stays too. A cover always outranks what it covers, so deciding objects from the
    largest down settles each one once: in a chain A on B on C, B drops and A stays, its cover gone."""
    p = np.asarray(p, dtype=np.float64)
    tris = np.asarray(tris)
    objects = np.asarray(objects)
    normal, area = face_normals(p, tris)
    corners = p[tris]
    object_area = np.zeros(objects.max() + 1 if len(objects) else 0)
    np.add.at(object_area, objects, area)
    points = corners + COVER_INSET * (corners.mean(axis=1, keepdims=True) - corners)
    slots = points.shape[1]
    points = points.reshape(-1, 3)
    point_face = np.repeat(np.arange(len(tris)), slots)
    search = triangle_search(corners)

    def covered(rows):
        found = []
        ids = (rows[:, None] * slots + np.arange(slots)).ravel()
        for query, face in triangles_near(search, points[ids], tolerance, PAIR_BATCH):
            query = ids[query]
            own = point_face[query]
            mine, theirs = objects[own], objects[face]
            larger = (object_area[theirs] > object_area[mine]) | ((object_area[theirs] == object_area[mine]) & (theirs < mine))
            keep = larger & ((normal[face] * normal[own]).sum(axis=1) > COINCIDENT_PARALLEL)
            if materials is not None:
                keep &= materials[own] == materials[face]
            if not keep.any():
                continue
            query, face = query[keep], face[keep]
            _, distance = closest_point_on_triangles(points[query], *(corners[face, k] for k in range(3)))
            found.append(np.column_stack([query[distance <= tolerance], face[distance <= tolerance]]))
        cover = np.unique(np.concatenate(found), axis=0) if found else np.zeros((0, 2), dtype=int)
        pairs, counts = np.unique(point_face[cover[:, 0]].astype(np.int64) * len(tris) + cover[:, 1], return_counts=True)
        return np.divmod(pairs[counts == slots], len(tris))

    # One uncovered face rules out the whole object. Test the largest first to avoid tracing every leaf corner.
    ranked = np.argsort(-area, kind="stable")
    _, first = np.unique(objects[ranked], return_index=True)
    held, by = covered(ranked[first])
    rest = np.isin(objects, objects[held])
    rest[ranked[first]] = False
    if rest.any():
        more, covering = covered(np.flatnonzero(rest))
        held, by = np.r_[held, more], np.r_[by, covering]
        order = np.lexsort((by, held))
        held, by = held[order], by[order]
    faces_of = np.bincount(objects, minlength=len(object_area))
    candidates = np.flatnonzero(np.bincount(objects[np.unique(held)], minlength=len(object_area)) == faces_of)
    candidates = candidates[faces_of[candidates] > 0]
    kept = np.ones(len(object_area), dtype=bool)
    kept_by = {}
    for obj in candidates[np.lexsort((candidates, -object_area[candidates]))]:
        mine = objects[held] == obj
        live = kept[objects[by[mine]]]
        if len(np.unique(held[mine][live])) == faces_of[obj]:
            kept[obj] = False
            kept_by[int(obj)] = int(objects[by[mine][live][0]])
    return StackedCopies(~kept[objects], kept_by)


def unique_source(src, settings, recorder=NULL_RECORDER):
    """Use one surface for all claims, including camera matches reconstructed from a bundle."""
    if getattr(src, "tri_o", None) is None:
        return src, np.empty(0, dtype=int)
    scale = getattr(settings, "position_scale", None) or POSITION_SCALE
    with recorder.step("stacked copies", len(src.tri_v)) as step:
        copies = stacked_copies(src.p, src.tri_v, src.tri_o, seal_tolerance(scale),
                                materials=getattr(src, 'tri_m', None))
        for obj, covering in copies.kept_by.items():
            log(f"stacked copies: {src.object_names[obj]} lies on {src.object_names[covering]}")
        if copies.drop.any():
            keep = ~copies.drop
            uv = None if src.tri_t is None else src.tri_t[keep]
            src = with_triangles(src, src.tri_v[keep], uv, src.tri_m[keep], tri_o=src.tri_o[keep])
        step["triangles_out"] = len(src.tri_v)
    return src, np.asarray(sorted(copies.kept_by), dtype=int)

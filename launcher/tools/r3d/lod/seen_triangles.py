"""Find the fitted rest triangles visible from probes in the camera region."""

import numpy as np

from r3d.geometry import face_normals, weld_map
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, RayQuery, chunks
from r3d.simplify import object_groups
from r3d.views import probes

# Fewer jittered probe sets can miss visible triangles.
PROBE_SETS = 10
FACE_PIXELS = 160
PIXEL_SAMPLES = 1


def seen_triangles(positions, tris, double, camera):
    """Mask in triangle row order, using only the fitted rest to occlude rays."""
    seen = np.zeros(len(tris), dtype=bool)
    if not len(seen):
        return seen
    normals, areas = face_normals(positions, tris)
    region, near = camera
    lo, hi = region if region is not None else (positions.min(axis=0), positions.max(axis=0))
    spacing = probes.spacing_for(lo, hi, None, near)
    query = RayQuery(positions, tris)
    double = np.asarray(double, dtype=bool)
    rays_per_face = (FACE_PIXELS * PIXEL_SAMPLES) ** 2
    face_rays = np.array([camera_rays(FACE_PIXELS, FACE_PIXELS, probes.FACE_LENS, (0, 0, 0), face,
                                      PIXEL_SAMPLES)[1] for face in probes.FACES])
    poses = []
    for seed in range(PROBE_SETS):
        faces, _ = probes.region_poses(query, normals, lo, hi, spacing, near, seed)
        poses.extend(faces)
    for first, count in chunks(len(poses), LAUNCH // rays_per_face):
        origins = np.repeat(np.asarray(poses[first:first + count])[:, :3], rays_per_face, axis=0)
        directions = face_rays[np.arange(first, first + count) % len(face_rays)].reshape(-1, 3)
        active = np.ones(len(origins), dtype=bool)
        for hit, rays, _ in query.hit_rounds(origins, directions, active):
            front = double[hit] | (np.einsum("ij,ij->i", normals[hit], directions[rays]) < 0)
            active[rays[front]] = False
            seen[hit[front]] = True

    _, welded = weld_map(positions, tolerance=None)
    parts = object_groups(positions, tris, np.arange(len(tris)), welded=welded)
    hidden = np.flatnonzero(~np.isin(parts, parts[seen]))
    largest_first = hidden[np.argsort(-areas[hidden], kind="stable")]
    _, biggest = np.unique(parts[largest_first], return_index=True)
    seen[largest_first[biggest]] = True
    return seen

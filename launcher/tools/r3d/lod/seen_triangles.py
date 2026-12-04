"""Find the fitted rest triangles visible from probes in the camera region."""

import pathlib
import tempfile

import numpy as np

from r3d.appearance_simplify import start_mesh, start_parts
from r3d.fit.copies import joined, placed_copies
from r3d.geometry import face_normals
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, RayQuery, chunks
from r3d.views import probes

# Six sets leave holes in Sponza's fitted scene, ten none.
PROBE_SETS = 10
FACE_PIXELS = 160
PIXEL_SAMPLES = 1


def seen_triangles(data, camera, *, start=None):
    """Mask in finest_triangles row order. When given, start supplies the copies and curves."""
    with tempfile.TemporaryDirectory() as work:
        bundle = pathlib.Path(work) / "rest.bundle"
        bundle.write_bytes(data)
        rest = start_mesh(bundle)
        if start is not None:
            bundle.write_bytes(start)
        drawn = joined(rest, placed_copies(bundle, rest.flat))

    seen = np.zeros(len(rest.tris), dtype=bool)
    if not len(seen):
        return seen
    positions, tris = drawn.points, drawn.vertex_point[drawn.tris]
    normals, areas = face_normals(positions, tris)
    region, near = camera
    lo, hi = region if region is not None else (positions.min(axis=0), positions.max(axis=0))
    spacing = probes.spacing_for(lo, hi, None, near)
    query = RayQuery(positions, tris)
    double = drawn.double.astype(bool)
    batches = [np.arange(first, first + count) for first, count in chunks(FACE_PIXELS ** 2, LAUNCH)]
    for seed in range(PROBE_SETS):
        poses, _ = probes.region_poses(query, normals, lo, hi, spacing, near, seed)
        for pose in poses:
            for pixels in batches:
                origins, directions = camera_rays(FACE_PIXELS, FACE_PIXELS, probes.FACE_LENS, pose[:3], pose[3:],
                                                  PIXEL_SAMPLES, pixels=pixels)
                active = np.ones(len(pixels), dtype=bool)
                for hit, rays, _ in query.hit_rounds(origins, directions, active):
                    front = double[hit] | (np.einsum("ij,ij->i", normals[hit], directions[rays]) < 0)
                    active[rays[front]] = False
                    seen[hit[front & (hit < len(seen))]] = True

    parts = start_parts(rest)[tris[:len(seen), 0]]
    hidden = np.flatnonzero(~np.isin(parts, parts[seen]))
    largest_first = hidden[np.argsort(-areas[hidden], kind="stable")]
    _, biggest = np.unique(parts[largest_first], return_index=True)
    seen[largest_first[biggest]] = True
    return seen

"""Cull fitted rest triangles using camera probes while preserving the cluster tree."""

import numpy as np

from r3d import lit_mesh, mesh_bundle
from r3d.cluster_tree import node_bounds
from r3d.geometry import compact, face_normals
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, RayQuery, chunks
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
    normals, _ = face_normals(positions, tris)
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

    return seen


def cut_clusters(mesh, keep):
    """Compact a part in place, keeping at least one triangle per finest cluster."""
    clusters, vertices, faces, tris = [], [], [], []
    vbase = tbase = 0
    for cluster, fine in zip(mesh.clusters, lit_mesh.finest(mesh)):
        vb, vc, tb, tc, lo, hi, double = cluster
        rows = np.arange(tb, tb + tc)
        if fine:
            kept = rows[keep[rows]]
            if not len(kept):
                _, areas = face_normals(mesh.pos, mesh.tris[rows])
                kept = rows[[np.argmax(areas)]]
            used, local = np.unique(mesh.tris[kept], return_inverse=True)
            points = mesh.pos[used]
            lo, hi = points.min(axis=0), points.max(axis=0)
        else:
            kept, used = rows, np.arange(vb, vb + vc)
            local = mesh.tris[rows] - vb
        vertices.append(used)
        faces.append(kept)
        tris.append(local.reshape(-1, 3) + vbase)
        clusters.append((vbase, len(used), tbase, len(kept), lo, hi, double))
        vbase += len(used)
        tbase += len(kept)

    vertices, faces = np.concatenate(vertices), np.concatenate(faces)
    for attrs, rows in ((("pos", "rgb", "back_rgb"), vertices), (("face_colors", "back_face_colors"), faces)):
        for attr in attrs:
            values = getattr(mesh, attr)
            if values is not None:
                setattr(mesh, attr, values[rows])
    mesh.tris, mesh.clusters = np.concatenate(tris), clusters
    node_bounds(mesh.nodes, clusters)
    if mesh.groups is not None:
        mesh.groups = lit_mesh.with_saves(mesh.lod, mesh.groups[:, :-1], clusters)
    lit_mesh.validate(mesh.pos, mesh.rgb, mesh.tris, clusters, mesh.nodes, mesh.face_colors)
    lit_mesh.validate_levels(mesh.lod, mesh.groups, clusters)


def cull_rest(entries, camera, morph):
    """Trace all parts together, then trim and re-emit each part in its original order."""
    parts = mesh_bundle.rest_parts(entries, [])
    meshes = [lit_mesh.read_bundle_mesh(entries, name) for name in parts]
    positions, tris, sides, finest = [], [], [], []
    vbase = 0
    for mesh in meshes:
        counts = [c[3] for c in mesh.clusters]
        fine = np.repeat(lit_mesh.finest(mesh), counts)
        positions.append(mesh.pos / mesh.position_scale)
        tris.append(mesh.tris[fine] + vbase)
        sides.append(np.repeat([c[-1] for c in mesh.clusters], counts)[fine])
        finest.append(fine)
        vbase += len(mesh.pos)

    points, faces = compact(np.concatenate(positions), np.concatenate(tris))
    seen = seen_triangles(points, faces, np.concatenate(sides), camera)
    result, start = [], 0
    for name, mesh, fine in zip(parts, meshes, finest):
        end = start + np.count_nonzero(fine)
        keep = ~fine
        keep[fine] = seen[start:end]
        cut_clusters(mesh, keep)
        result.extend(lit_mesh.bundle_entries(name, mesh, morph))
        start = end
    return result

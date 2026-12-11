"""Cull fitted rest triangles using camera probes while preserving the cluster tree."""

import numpy as np

from r3d import lit_mesh, log, mesh_bundle
from r3d.cluster_tree import node_bounds
from r3d.geometry import compact, face_normals
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, STEP, STEP_RELATIVE, RayQuery, chunks
from r3d.views import probes

# Fewer jittered probe sets can miss visible triangles.
PROBE_SETS = 10
FACE_PIXELS = 160
# Separate opposite faces by more than a ray step so advancing a ray cannot skip the facing side.
# The unshifted copy closes cracks between the shifted faces at convex edges.
FACE_SHIFT_STEPS = 4


def seen_triangles(positions, tris, double, camera):
    """Mask in triangle row order, using only the fitted rest to occlude rays."""
    if not len(tris):
        return np.zeros(0, dtype=bool)
    normals, _ = face_normals(positions, tris)
    region, near = camera
    region = region if region is not None else (positions.min(axis=0), positions.max(axis=0))
    lo, hi = region
    spacing = probes.spacing_for(lo, hi, None, near)
    shift = FACE_SHIFT_STEPS * max(STEP, STEP_RELATIVE * float(np.abs(positions).max()))
    corners = positions[tris]
    solid = np.concatenate((corners + shift * normals[:, None], corners)).reshape(-1, 3)
    query = RayQuery(solid, np.arange(len(solid)).reshape(-1, 3))
    normals = np.tile(normals, (2, 1))
    double = np.tile(np.asarray(double, dtype=bool), 2)
    seen = np.zeros(len(double), dtype=bool)
    poses = []
    for seed in range(PROBE_SETS):
        faces, _ = probes.region_poses(query, normals, lo, hi, spacing, near, seed)
        poses.extend(faces)
    if not poses:
        raise ValueError(f"no free-space probes in camera region {region}")

    rays_per_face = FACE_PIXELS ** 2
    face_rays = np.array([camera_rays(FACE_PIXELS, FACE_PIXELS, probes.FACE_LENS, (0, 0, 0), face, 1)[1]
                          for face in probes.FACES])
    for first, count in chunks(len(poses), LAUNCH // rays_per_face):
        origins = np.repeat(np.asarray(poses[first:first + count])[:, :3], rays_per_face, axis=0)
        directions = face_rays[np.arange(first, first + count) % len(face_rays)].reshape(-1, 3)
        active = np.ones(len(origins), dtype=bool)
        for hit, rays, _ in query.hit_rounds(origins, directions, active):
            front = double[hit] | (np.einsum("ij,ij->i", normals[hit], directions[rays]) < 0)
            active[rays[front]] = False
            seen[hit[front]] = True

    return seen.reshape(2, -1).any(axis=0)


def cut_clusters(mesh, keep):
    """Compact a part in place, keeping at least one triangle per finest cluster."""
    entries = []
    rgb = lit_mesh.both_sides(mesh.rgb, mesh.back_rgb)
    face = lit_mesh.both_sides(mesh.face_colors, mesh.back_face_colors)
    for (_, _, tb, tc, lo, hi, double), fine in zip(mesh.clusters, lit_mesh.finest(mesh)):
        rows = np.arange(tb, tb + tc)
        if fine:
            kept = rows[keep[rows]]
            if not len(kept):
                _, areas = face_normals(mesh.pos, mesh.tris[rows])
                kept = rows[[np.argmax(areas)]]
            rows = kept
        tris = mesh.tris[rows]
        entries.append(dict(double=double, tris=tris, face=None if face is None else face[rows],
                            box=lit_mesh.box_of(mesh.pos, tris) if fine else (lo, hi)))

    mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, mesh.face_colors = lit_mesh.lay_out(mesh.pos, rgb, entries)
    lit_mesh.split_back(mesh, mesh.back_rgb is not None or mesh.back_face_colors is not None)
    node_bounds(mesh.nodes, mesh.clusters)
    if mesh.groups is not None:
        mesh.groups = lit_mesh.with_saves(mesh.lod, mesh.groups[:, :-1], mesh.clusters)
    lit_mesh.validate(mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, mesh.nodes, mesh.face_colors)
    lit_mesh.validate_levels(mesh.lod, mesh.groups, mesh.clusters)


def cull_rest(entries, camera, morph, *, locked_ticks=None, occluders=()):
    """Trace all parts together, then trim and re-emit each part in its original order."""
    parts = mesh_bundle.rest_parts(entries, [])
    meshes = [lit_mesh.read_bundle_mesh(entries, name) for name in parts]
    joined = lit_mesh.join_rest_meshes(meshes)
    counts = [c[3] for c in joined.clusters]
    fine = np.repeat(lit_mesh.finest(joined), counts)
    sides = np.repeat([c[-1] for c in joined.clusters], counts)
    points, faces = compact(joined.pos / joined.position_scale, joined.tris[fine])
    double = sides[fine]
    if occluders:
        cards = np.concatenate(occluders).reshape(-1, points.shape[-1])
        card_faces = np.arange(len(cards)).reshape(-1, faces.shape[-1]) + len(points)
        points = np.concatenate((points, cards))
        faces = np.concatenate((faces, card_faces))
        double = np.concatenate((double, np.ones(len(card_faces), dtype=bool)))
    seen = seen_triangles(points, faces, double, camera)[:np.count_nonzero(fine)]
    if locked_ticks is not None:
        from r3d.cards.openings.rims import rim_locks

        locked = rim_locks(joined.pos, locked_ticks)
        seen |= locked[joined.tris[fine]].any(axis=1)
    keep = ~fine
    keep[fine] = seen

    result = []
    ends = np.cumsum([len(mesh.tris) for mesh in meshes[:-1]], dtype=np.intp)
    for name, mesh, mask in zip(parts, meshes, np.split(keep, ends)):
        cut_clusters(mesh, mask)
        result.extend(lit_mesh.bundle_entries(name, mesh, morph))
    cut = len(seen) - sum(lit_mesh.finest_count(mesh) for mesh in meshes)
    log(f"camera probes cut {cut} of {len(seen)} finest triangles")
    return result

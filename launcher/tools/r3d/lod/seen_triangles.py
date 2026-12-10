"""Cut fitted triangles that camera probes see only through cracks, rest and copies together, keeping the cluster tree."""

from collections import defaultdict
from typing import NamedTuple

import numpy as np

from r3d import lcol_asset, lit_mesh, log, mesh_bundle
from r3d.cluster_tree import node_bounds
from r3d.fit.copies import drawn_copies
from r3d.geometry import face_normals
from r3d.mesh_asset import back_runs
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, STEP, STEP_RELATIVE, RayQuery, chunks
from r3d.texture import uv_transfer
from r3d.views import probes

# Fewer jittered probe sets can miss visible triangles.
PROBE_SETS = 10
FACE_PIXELS = 160
# Separate opposite faces by more than a ray step so advancing a ray cannot skip the facing side.
# The unshifted copy closes cracks between the shifted faces at convex edges.
FACE_SHIFT_STEPS = 4
# A triangle hit first by fewer than this share of the probe rays that cross its front is seen only through cracks
# between other triangles, so it is cut.
SEEN_SHARE = 0.01
# Hits along a ray that count toward the rays crossing a triangle's front; past them a ray only looks for its first.
REACH_HITS = 12


class Seen(NamedTuple):
    """Probe rays per triangle: `first` hit its front before any other front, `reach` crossed its front at any of
    the ray's first REACH_HITS hits."""
    first: np.ndarray
    reach: np.ndarray

    def share(self):
        return self.first / np.maximum(self.reach, 1)

    def kept(self):
        return (self.first > 0) & (self.first >= SEEN_SHARE * self.reach)


def seen_rays(positions, tris, double, camera):
    """Seen counts in triangle row order; the triangles given are the only occluders."""
    if not len(tris):
        return Seen(np.zeros(0), np.zeros(0))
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
    first = np.zeros(len(double))
    reach = np.zeros(len(double))
    poses = []
    for seed in range(PROBE_SETS):
        faces, _ = probes.region_poses(query, normals, lo, hi, spacing, near, seed)
        poses.extend(faces)
    if not poses:
        raise ValueError(f"no free-space probes in camera region {region}")

    rays_per_face = FACE_PIXELS ** 2
    face_rays = np.array([camera_rays(FACE_PIXELS, FACE_PIXELS, probes.FACE_LENS, (0, 0, 0), face, 1)[1]
                          for face in probes.FACES])
    for start, count in chunks(len(poses), LAUNCH // rays_per_face):
        origins = np.repeat(np.asarray(poses[start:start + count])[:, :3], rays_per_face, axis=0)
        directions = face_rays[np.arange(start, start + count) % len(face_rays)].reshape(-1, 3)
        active = np.ones(len(origins), dtype=bool)
        blocked = np.zeros(len(origins), dtype=bool)
        for hits, (hit, rays, _) in enumerate(query.hit_rounds(origins, directions, active), 1):
            front = double[hit] | (np.einsum("ij,ij->i", normals[hit], directions[rays]) < 0)
            np.add.at(reach, hit[front], 1)
            np.add.at(first, hit[front & ~blocked[rays]], 1)
            blocked[rays[front]] = True
            if hits >= REACH_HITS:
                active &= ~blocked
    # A face and its shifted twin are one triangle: the twin in front takes the first hits.
    return Seen(first.reshape(2, -1).max(axis=0), reach.reshape(2, -1).max(axis=0))


def cut_clusters(mesh, keep, score):
    """Compact a mesh in place, keeping in each emptied finest cluster its best-scored triangle (the largest on a
    tie). Returns (old vertex row of each new vertex, old triangle row of each new triangle)."""
    entries, rows_kept = [], []
    rgb = lit_mesh.both_sides(mesh.rgb, mesh.back_rgb)
    face = lit_mesh.both_sides(mesh.face_colors, mesh.back_face_colors)
    for (_, _, tb, tc, lo, hi, double), fine in zip(mesh.clusters, lit_mesh.finest(mesh)):
        rows = np.arange(tb, tb + tc)
        if fine:
            kept = rows[keep[rows]]
            if not len(kept):
                _, areas = face_normals(mesh.pos, mesh.tris[rows])
                kept = rows[[np.lexsort((areas, score[rows]))[-1]]]
            rows = kept
        tris = mesh.tris[rows]
        rows_kept.append(rows)
        entries.append(dict(double=double, tris=tris, face=None if face is None else face[rows],
                            box=lit_mesh.box_of(mesh.pos, tris) if fine else (lo, hi)))

    vertices = np.concatenate([lit_mesh.local_vertices(entry["tris"])[0] for entry in entries])
    mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, mesh.face_colors = lit_mesh.lay_out(mesh.pos, rgb, entries)
    lit_mesh.split_back(mesh, mesh.back_rgb is not None or mesh.back_face_colors is not None)
    node_bounds(mesh.nodes, mesh.clusters)
    if mesh.groups is not None:
        mesh.groups = lit_mesh.with_saves(mesh.lod, mesh.groups[:, :-1], mesh.clusters)
    lit_mesh.validate(mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, mesh.nodes, mesh.face_colors)
    lit_mesh.validate_levels(mesh.lod, mesh.groups, mesh.clusters)
    return vertices, np.concatenate(rows_kept)


def gather_colours(blob, old_clusters, new_clusters, rows):
    """An LCOL entry with every set's front and back colours taken through `rows`, the old entry row (vertex for
    RGB888, triangle for RGB565) of each new one, as cut_clusters returns them."""
    encoding, count, back_count, sets = lcol_asset.decode(blob)
    stride = lcol_asset.STRIDES[encoding]
    per_vertex = encoding == lcol_asset.RGB888
    back_of = np.full(count, -1, dtype=np.int64)
    for first, length, back_first in back_runs(old_clusters, per_vertex):
        back_of[first:first + length] = np.arange(back_first, back_first + length)
    back_rows = np.concatenate([rows[first:first + length] for first, length, _ in back_runs(new_clusters, per_vertex)]
                               + [rows[:0]])
    gathered = []
    for colours in sets:
        stored = np.frombuffer(colours, "u1").reshape(-1, stride)
        front, back = stored[:count], stored[count:]
        gathered.append(front[rows].tobytes() + (back[back_of[back_rows]].tobytes() if back_count else b""))
    return lcol_asset.encode(encoding, len(rows), len(back_rows) if back_count else 0, gathered)


def finest_rows(mesh):
    """(finest triangle rows, their double-sided flags) of a mesh."""
    counts = [cluster[3] for cluster in mesh.clusters]
    fine = np.repeat(lit_mesh.finest(mesh), counts)
    sides = np.repeat([cluster[-1] for cluster in mesh.clusters], counts).astype(bool)
    return np.flatnonzero(fine), sides[fine]


def cull_scene(rest_entries, entries, copies, camera, morph):
    """Trace the rest's parts and every drawn copy placed in the scene as one solid; cut the rest's finest triangles
    seen only through cracks, and a copy shape's where every copy of it is. Returns (rest entries in their
    original order, `entries` with each cut shape's LMSH, LLOD and LCOL replaced)."""
    parts = mesh_bundle.rest_parts(rest_entries, [])
    meshes = [lit_mesh.read_bundle_mesh(rest_entries, name) for name in parts]
    joined = lit_mesh.join_rest_meshes(meshes)
    rest_rows, rest_double = finest_rows(joined)
    scale = joined.position_scale
    corners, double, owners = [joined.pos[joined.tris[rest_rows]] / scale], [rest_double], [len(rest_rows)]

    keys = {key for key, _, _ in entries}
    placements = defaultdict(list)
    for row in drawn_copies(entries, copies):
        if uv_transfer.name_for_mesh(row["mesh"]) not in keys:
            placements[row["mesh"]].append(row)
    shapes = {}
    for name, rows in placements.items():
        mesh = lit_mesh.read_bundle_mesh(entries, name)
        fine, sides = finest_rows(mesh)
        local = mesh.pos[mesh.tris[fine]] / mesh.position_scale
        shapes[name] = (mesh, fine, len(rows))
        for row in rows:
            corners.append(local @ np.asarray(row["matrix"], dtype=np.float64).T + np.asarray(row["position"]))
            double.append(sides)
            owners.append(len(fine))

    corners = np.concatenate(corners)
    seen = seen_rays(corners.reshape(-1, 3), np.arange(corners.size // 3).reshape(-1, 3), np.concatenate(double), camera)
    kept, share = np.split(seen.kept(), np.cumsum(owners)[:-1]), np.split(seen.share(), np.cumsum(owners)[:-1])

    keep = np.ones(len(joined.tris), dtype=bool)
    score = np.zeros(len(joined.tris))
    keep[rest_rows], score[rest_rows] = kept[0], share[0]
    rest = []
    ends = np.cumsum([len(mesh.tris) for mesh in meshes[:-1]], dtype=np.intp)
    for name, mesh, mask, best in zip(parts, meshes, np.split(keep, ends), np.split(score, ends)):
        cut_clusters(mesh, mask, best)
        rest.extend(lit_mesh.bundle_entries(name, mesh, morph))
    cut = len(rest_rows) - sum(lit_mesh.finest_count(mesh) for mesh in meshes)

    replaced, copy_cut, offset = {}, 0, 1
    blobs = {key: blob for key, _, blob in entries}
    for name, (mesh, fine, count) in shapes.items():
        shape_keep = np.any(kept[offset:offset + count], axis=0)
        shape_share = np.max(share[offset:offset + count], axis=0)
        offset += count
        if shape_keep.all():
            continue
        keep = np.ones(len(mesh.tris), dtype=bool)
        score = np.zeros(len(mesh.tris))
        keep[fine], score[fine] = shape_keep, shape_share
        old_clusters = list(mesh.clusters)
        vertices, triangles = cut_clusters(mesh, keep, score)
        if lit_mesh.finest_count(mesh) == len(fine):
            continue
        copy_cut += len(fine) - lit_mesh.finest_count(mesh)
        for key, kind, blob in lit_mesh.bundle_entries(name, mesh):
            replaced[key] = (kind, blob)
        colours = lcol_asset.name_for_mesh(name)
        if colours in blobs:
            per_vertex = lcol_asset.decode(blobs[colours])[0] == lcol_asset.RGB888
            replaced[colours] = (lcol_asset.TYPE, gather_colours(blobs[colours], old_clusters, mesh.clusters,
                                                                 vertices if per_vertex else triangles))
    log(f"camera probes cut {cut} of {len(rest_rows)} finest rest triangles and {copy_cut} of "
        f"{sum(len(fine) for _, fine, _ in shapes.values())} finest copy-shape triangles")
    return rest, [(key, *replaced.get(key, (kind, blob))) for key, kind, blob in entries]

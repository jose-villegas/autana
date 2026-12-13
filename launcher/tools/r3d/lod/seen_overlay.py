"""The track scorecard's overlay for the never-seen cut: on each tip picture, the pixels whose ray, through the uncut
fit, meets a triangle the levels cut first (full weight) or right behind the surface it meets first (BEHIND_WEIGHT).

    scorecard.py table ... --overlay r3d.lod.seen_overlay:overlay --tip-tree TREE
"""
import numpy as np

from r3d import lit_mesh, mesh_bundle
from r3d.import_settings import flight_camera, load_scene, seal_camera
from r3d.lod import seen_triangles
from r3d.lod.levels_stage import levels
from r3d.poses import camera_rays
from r3d.ray_query import STEP, STEP_RELATIVE, RayQuery

# The weight of a cut triangle that lies right behind the first surface, where seams in the fit would show it.
BEHIND_WEIGHT = 0.5


def scene_cuts(scene_path):
    """The cut each levels bake of a scene plans, from the fit and start its key names."""
    from bake import bake, produce

    cache, lock, cuts = bake.default_cache(), bake.read_lock(), []
    for item in bake.bakes([scene_path]):
        if item.kind != "levels":
            continue
        start = produce.input_file(item.start, cache, lock).read_bytes()
        uncut = levels(produce.input_file(item, cache, lock).read_bytes(), item.job.asset_name, item.job.settings.lod,
                       item.job.settings.meshlet_triangles, start=start)
        entries, copies = mesh_bundle.decode(uncut)
        parts = mesh_bundle.rest_parts(entries, copies)
        cuts.append(seen_triangles.plan_cut([lit_mesh.read_bundle_mesh(entries, name) for name in parts],
                                            entries, copies, seal_camera(item.scene)))
    return cuts


def masks(cut, poses, size, lens):
    """One mask per pose, (height, width): 1 where the ray's first hit in the uncut fit is a cut triangle,
    BEHIND_WEIGHT where its second is, else 0."""
    width, height = size
    flat = cut.corners.reshape(-1, 3)
    query = RayQuery(flat, np.arange(len(flat)).reshape(-1, 3))
    step = max(STEP, STEP_RELATIVE * float(np.abs(flat).max()))
    result = []
    for pose in poses:
        pose = np.asarray(pose, dtype=float)
        origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:6], 1)
        hit, distance, tri = query.first_hits(origins, directions)
        mask = np.where(hit & ~cut.kept[np.where(hit, tri, 0)], 1.0, 0.0)
        behind = np.flatnonzero(hit & (mask == 0))
        again, _, next_tri = query.first_hits(origins[behind] + directions[behind] * (distance[behind, None] + step),
                                              directions[behind])
        mask[behind[again & ~cut.kept[np.where(again, next_tri, 0)]]] = BEHIND_WEIGHT
        result.append(mask.reshape(height, width))
    return result


def overlay(scene_path, tree, poses, size):
    """The scorecard's overlay callable: a mask per pose for the tip scene at `scene_path`."""
    camera, _ = flight_camera(load_scene(scene_path))
    lens = camera.components["camera"].half_fov_short_tan
    total = None
    for cut in scene_cuts(scene_path):
        layer = masks(cut, poses, size, lens)
        total = layer if total is None else [np.maximum(a, b) for a, b in zip(total, layer)]
    return total if total is not None else [np.zeros(size[::-1]) for _ in poses]

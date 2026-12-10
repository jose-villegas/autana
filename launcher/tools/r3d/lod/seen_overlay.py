"""The track scorecard's overlay for the never-seen cut: on each tip picture, the pixels whose ray crosses a
triangle the levels cut, drawn through whatever is in front of it.

    scorecard.py table ... --overlay r3d.lod.seen_overlay:overlay --tip-tree TREE
"""
import numpy as np

from r3d import lit_mesh, mesh_bundle
from r3d.import_settings import flight_camera, load_scene, seal_camera
from r3d.lod import seen_triangles
from r3d.lod.levels_stage import levels
from r3d.poses import camera_rays
from r3d.ray_query import RayQuery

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
    """One mask per pose, (height, width): 1 where the pixel's ray crosses a cut triangle, else 0."""
    width, height = size
    dropped = cut.corners[~cut.kept].reshape(-1, 3)
    query = RayQuery(dropped, np.arange(len(dropped)).reshape(-1, 3)) if len(dropped) else None
    result = []
    for pose in poses:
        pose = np.asarray(pose, dtype=float)
        origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:6], 1)
        hit = query.first_hits(origins, directions)[0] if query is not None else np.zeros(len(origins), dtype=bool)
        result.append(hit.reshape(height, width).astype(float))
    return result


def overlay(scene_path, tree, poses, size):
    """The scorecard's overlay callable: a mask per pose for the tip scene at `scene_path`."""
    lens = flight_camera(load_scene(scene_path)).half_fov_short_tan
    total = None
    for cut in scene_cuts(scene_path):
        layer = masks(cut, poses, size, lens)
        total = layer if total is None else [np.maximum(a, b) for a, b in zip(total, layer)]
    return total if total is not None else [np.zeros(size[::-1]) for _ in poses]

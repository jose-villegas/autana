"""The track scorecard's overlay for the never-seen cut: on each tip picture, the triangles the levels cut as
seen only through cracks, drawn through whatever is in front of them, and the kept triangles tinted by how close
their seen share came to the cut.

    scorecard.py table ... --overlay r3d.lod.seen_overlay:overlay --tip-tree TREE

Mask weight per pixel: 1 where a cut triangle lies along the pixel's ray; otherwise KEPT_WEIGHT times
SEEN_SHARE over the share of the kept triangle the ray hits first, at most KEPT_WEIGHT; 0 where it hits nothing.
"""
import numpy as np

from r3d import lit_mesh, mesh_bundle
from r3d.import_settings import flight_camera, load_scene, seal_camera
from r3d.lod import seen_triangles
from r3d.lod.levels_stage import levels
from r3d.poses import camera_rays
from r3d.ray_query import RayQuery

# The most a kept triangle is tinted, so cut triangles stand out at full weight.
KEPT_WEIGHT = 0.5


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
    """One mask per pose, (height, width), as the module docstring weighs it."""
    width, height = size
    kept, dropped = np.flatnonzero(cut.kept), np.flatnonzero(~cut.kept)
    weight = np.minimum(KEPT_WEIGHT, KEPT_WEIGHT * seen_triangles.SEEN_SHARE /
                        np.maximum(cut.seen.share()[kept], np.finfo(float).tiny))

    def query(rows):
        corners = cut.corners[rows].reshape(-1, 3)
        return RayQuery(corners, np.arange(len(corners)).reshape(-1, 3)) if len(rows) else None

    front, behind = query(kept), query(dropped)
    result = []
    for pose in poses:
        pose = np.asarray(pose, dtype=float)
        origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:6], 1)
        mask = np.zeros(len(origins))
        if front is not None:
            hit, _, tri = front.first_hits(origins, directions)
            mask[hit] = weight[tri[hit]]
        if behind is not None:
            hit, _, _ = behind.first_hits(origins, directions)
            mask[hit] = 1.0
        result.append(mask.reshape(height, width))
    return result


def overlay(scene_path, tree, poses, size):
    """The scorecard's overlay callable: a mask per pose for the tip scene at `scene_path`."""
    lens = flight_camera(load_scene(scene_path)).half_fov_short_tan
    total = None
    for cut in scene_cuts(scene_path):
        layer = masks(cut, poses, size, lens)
        total = layer if total is None else [np.maximum(a, b) for a, b in zip(total, layer)]
    return total if total is not None else [np.zeros(size[::-1]) for _ in poses]

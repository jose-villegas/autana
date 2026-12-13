"""Write the CPU bundle mesh_import.py would bake for MESH of SCENE into OUT as MESH.bundle, taking the
bake from launcher/bakes.lock when the lock holds its key, so no locked bake is made again.

A fitted renderer's CPU bundle is its start with levels (mesh_import.bake): a locked start is fetched and
only the levels stage runs. A scene the lock does not hold, such as a look study's copy of a committed
scene, is baked by mesh_import.bake.

Usage: scratch_bake.py SCENE MESH OUT
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from bake import bake  # noqa: E402
from r3d import log, mesh_bundle, mesh_import  # noqa: E402
from r3d.import_settings import seal_camera  # noqa: E402


def mesh_bake(scene_path, mesh):
    """The CPU mesh bake (a fitted renderer's start) of MESH in the scene at `scene_path`."""
    return next(item for item in bake.bakes([scene_path]) if item.kind == "mesh" and item.job.asset_name == mesh)


def scratch_bake(scene_path, mesh, out):
    """Writes OUT/MESH.bundle; returns the locked key it took, or None when it baked here."""
    item = mesh_bake(scene_path, mesh)
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if item.key not in bake.read_lock():
        mesh_import.bake(item.job, item.scene, out)
        return None
    job = item.job
    data = bake.fetch(item).read_bytes()
    if job.renderer.fit:
        from r3d.lod.levels_stage import levels

        data = levels(data, job.asset_name, job.settings.lod, job.settings.meshlet_triangles,
                      camera=seal_camera(item.scene))
    (out / f"{mesh}{mesh_bundle.SUFFIX}").write_bytes(data)
    log(f"{mesh}: locked bake {item.key[:12]}" + (" with levels" if job.renderer.fit else ""))
    return item.key


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    scratch_bake(pathlib.Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3])

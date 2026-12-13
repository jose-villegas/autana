"""Write the CPU bundle mesh_import.py would bake for OBJECT's renderer in SCENE into OUT, taking the bake
from launcher/bakes.lock when the lock holds its key, so no locked bake is made again.

A fitted renderer's CPU bundle is its start with levels (mesh_import.bake): a locked start is fetched and
only the levels stage runs. A scene the lock does not hold, such as a look study's copy of a committed
scene, is baked by mesh_import.bake. The levels call repeats mesh_import.bake's own, because changing
mesh_import.py re-keys every bake; a test holds the two calls equal.

Usage: scratch_bake.py SCENE OBJECT OUT
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from bake import bake  # noqa: E402
from r3d import log, mesh_bundle, mesh_import  # noqa: E402
from r3d.import_settings import seal_camera  # noqa: E402


def scratch_bake(scene_path, object_name, out):
    """Writes OUT/<asset name>.bundle; returns the locked key it took, or None when it baked here."""
    item = bake.locked_bake(scene_path, object_name, "mesh")
    job = item.job
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if item.key not in bake.read_lock():
        mesh_import.bake(job, item.scene, out)
        return None
    data = bake.fetch(item).read_bytes()
    if job.renderer.fit:
        from r3d.lod.levels_stage import levels

        data = levels(data, job.asset_name, job.settings.lod, job.settings.meshlet_triangles,
                      camera=seal_camera(item.scene))
    (out / f"{job.asset_name}{mesh_bundle.SUFFIX}").write_bytes(data)
    log(f"{job.asset_name}: locked bake {item.key[:12]}" + (" with levels" if job.renderer.fit else ""))
    return item.key


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    scratch_bake(pathlib.Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3])

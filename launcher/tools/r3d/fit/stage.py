"""The fit stage of a fitted renderer (bake/bake.py STAGES): its start and its reference set in, its mesh out.

fitted_variant.py prepares the start and the references; this fits the start to them with the renderer's
recipe (appearance_simplify.py) and writes the renderer's mesh. Everything the fit reads is a named input:
the start's bytes and the training and closure probe references.
"""

import json
import pathlib

from r3d import mesh_bundle, mesh_asset, log
from r3d.reference_set import fit_sets
from r3d.fit.copies import drawn_copies, hidden_cards
from r3d.curves import curve_asset

# The G-buffer front term pushes the rest behind copies; depth holds it to the source surface. Probe fits also
# use independent close geometry views: colour training views alone can miss rest movement over a nearby copy.
FRONT_WEIGHT = 3.0e4
DEPTH_WEIGHT = 30.0


def write_seal_poses(scene, work):
    """Write the camera samples drawn after each frame step, if there is a path."""
    from r3d.import_settings import FLIGHT_SIZE, FLIGHT_STEP_MS, flight_camera
    from r3d.poses import sample_camera_rows
    from r3d.reference_set import poses_text
    from render.pinhole_rays import flythrough_poses

    camera = flight_camera(scene)
    if camera is None:
        return None
    path = camera.path
    *_, nominal = sample_camera_rows(path.animation, path.node, FLIGHT_STEP_MS, *FLIGHT_SIZE,
                                     camera.half_fov_short_tan, camera.near_z)
    frames = len(nominal)
    width, height, lens, near, rows = flythrough_poses(camera, FLIGHT_STEP_MS, FLIGHT_SIZE, frames)
    target = pathlib.Path(work) / "seal.poses"
    target.write_text(poses_text(width, height, lens, near, rows[1:frames + 1]), encoding="utf-8")
    return target


def fit(scene_path, scene, job, work, cost_weight=0.0, smoke=False, target=None, inputs=None,
        start=None, seal_poses=None):
    """Fit `start` (the variant's start in `inputs` when None) to the reference set in `inputs` (`work` when
    None) and write the renderer's mesh to `target`. A carved start bundle fits its rest with its copies drawn
    and passes the copy-coverage gate over the held-out probe faces; its copies are written back unchanged. The
    variant's ceiling caps the fitted bundle. The fit keeps every start triangle and caps the split rest at
    the variant's `triangles`. The start leaves `split_reserve` for splits."""
    from r3d.appearance_simplify import main as fit_main
    from r3d.objects.budget import bundle_count
    from r3d.import_settings import SettingsError
    from r3d.simplify import check_ceiling

    renderer = job.renderer
    variant, recipe = renderer.variant, renderer.fit
    inputs = pathlib.Path(work) if inputs is None else pathlib.Path(inputs)
    start = mesh_bundle.start_file(job, inputs) if start is None else pathlib.Path(start)
    bundle = start
    bundle_entries, copies = mesh_bundle.decode(start.read_bytes())
    bundle_entries = mesh_bundle.rename_rest(bundle_entries, copies, job.asset_name)
    rest = next(data for name, kind, data in bundle_entries if name == job.asset_name)
    shapes = [row["mesh"] for row in copies]
    ceiling = getattr(variant, "ceiling", None)
    reserve = variant.split_reserve
    start = pathlib.Path(work) / f"{job.asset_name}{mesh_bundle.SUFFIX}"
    start.write_bytes(mesh_bundle.encode([(job.asset_name, mesh_asset.TYPE, rest)], []))
    out = work / "fitted"
    steps = min(recipe.steps, 8) if smoke else recipe.steps
    command = ["--scene", str(scene_path), "--start", str(start),
               "--hidden-cards", json.dumps(hidden_cards(bundle_entries, copies))]
    sets = fit_sets()
    for poses, reference in sets.training:
        command += ["--poses", str(inputs / poses), "--reference", str(inputs / reference)]
    for poses, reference in sets.held_out:
        command += ["--held-out-poses", str(inputs / poses), "--held-out-reference", str(inputs / reference)]
    command += ["--closure"]
    if seal_poses is not None:
        command += ["--seal-poses", str(seal_poses)]
    command += ["--out", str(out),
                "--steps", str(steps), "--batch", str(recipe.batch),
                "--laplacian", str(recipe.laplacian), "--normal-weight", str(recipe.normal_weight),
                "--object", job.object.name, "--surface-weight", str(recipe.surface_weight),
                "--surface-margin", str(recipe.surface_margin)]
    frozen = bool(drawn_copies(bundle_entries, copies)) or any(kind == curve_asset.TYPE and curve_asset.HEADER.unpack_from(data)[0]
                                 for _name, kind, data in bundle_entries or ())
    if frozen:
        # Each fit checks its copies and curves in its own held-out views.
        command += ["--copies", str(bundle), "--copy-poses", str(inputs / sets.held_out[0][0]),
                    "--front-weight", str(FRONT_WEIGHT), "--depth-weight", str(DEPTH_WEIGHT)]
    if cost_weight:
        command += ["--cost-model", str(pathlib.Path(__file__).parents[1] / "board_cost_weights.txt"),
                    "--cost-weight", str(cost_weight)]
    fit_main(command)
    if target is None:
        target = pathlib.Path(work) / f"{job.asset_name}.bundle"
    fitted_entries, _ = mesh_bundle.decode((out / start.name).read_bytes())
    fitted = next(data for name, kind, data in fitted_entries if name == job.asset_name)
    limit = variant.triangles
    fitted_count = mesh_asset.read_mesh_header(fitted).triangles
    if fitted_count > limit:
        start_count = mesh_asset.read_mesh_header(rest).triangles
        splits = json.loads((out / "stretch.json").read_text(encoding="utf-8"))["split_triangles"]
        raise SettingsError(f"{variant.name}: start rest {start_count}, split added {splits}, "
                            f"fitted rest {fitted_count} exceeds triangles {limit} "
                            f"with split_reserve {reserve}; raise split_reserve")
    entries = [(name, kind, fitted if name == job.asset_name else data) for name, kind, data in bundle_entries]
    check_ceiling(bundle_count(entries, [*shapes, job.asset_name]), ceiling)
    target.write_bytes(mesh_bundle.encode(entries, copies))
    log(f"wrote {target}")
    return target


def fit_point(point, point_dir, scene_path, scene, job, inputs, smoke=False, target=None, recorder=None):
    import contextlib
    import traceback
    from r3d.process_budget import NULL_RECORDER
    from r3d.lit_mesh import read_lit_mesh
    from r3d.mesh_bundle import start_file
    target = pathlib.Path(point_dir).parent / f"{pathlib.Path(point_dir).name}.bundle" if target is None else target
    log_path = pathlib.Path(point_dir) / "fit.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    recording = recorder is not None
    recorder = NULL_RECORDER if recorder is None else recorder
    start = start_file(job, inputs)
    triangles = len(read_lit_mesh(start).tris) if recording else 0
    try:
        with recorder.step("fit", triangles, gpu=True) as step:
            with log_path.open("w") as output, contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                seal_poses = write_seal_poses(scene, point_dir)
                mesh = fit(scene_path, scene, job, pathlib.Path(point_dir),
                           cost_weight=point.get("cost_weight", 0.0), smoke=smoke, target=target, inputs=inputs,
                           start=start, seal_poses=seal_poses)
            if recording:
                step["triangles_out"] = len(read_lit_mesh(mesh).tris)
        return {"mesh": str(mesh)}
    except Exception as error:
        with log_path.open("a") as output:
            traceback.print_exc(file=output)
        raise RuntimeError(f"fit failed: {log_path}\n" + "\n".join(log_path.read_text().splitlines()[-30:])) from error

"""The fit stage of a fitted renderer (bake/bake.py STAGES): its start and its reference set in, its mesh out.

fitted_variant.py prepares the start and the references; this fits the start to them with the renderer's
recipe (appearance_simplify.py) and writes the renderer's mesh. Everything the fit reads is a named input:
the start's bytes and the training and closure probe references.
"""

import json
import pathlib

from r3d import mesh_bundle, log
from r3d.reference_set import fit_sets
from r3d.import_settings import SettingsError
from r3d.objects import allocate
from r3d.fit.copies import drawn_copies, hidden_materials
from r3d.curves import curve_asset

# The G-buffer front term pushes the rest behind copies; depth holds it to the source surface. Probe fits also
# use independent close geometry views: colour training views alone can miss rest movement over a nearby copy.
FRONT_WEIGHT = 3.0e4
DEPTH_WEIGHT = 30.0


def fit(scene_path, scene, job, work, cost_weight=0.0, smoke=False, target=None, inputs=None,
        start=None):
    """Fit `start` (the variant's start in `inputs` when None) to the reference set in `inputs` (`work` when
    None) and write the renderer's mesh to `target`. A carved start bundle fits its rest with its copies drawn,
    and passes the copy-coverage gate over the held-out poses; its copies are written back unchanged. The
    start leaves room for seam splits within the variant's drawn and stored limits."""
    from r3d.objects.budget import bundle_count

    renderer = job.renderer
    variant, recipe = renderer.variant, renderer.fit
    inputs = pathlib.Path(work) if inputs is None else pathlib.Path(inputs)
    start = mesh_bundle.start_file(job, inputs) if start is None else pathlib.Path(start)
    bundle = start
    bundle_entries, copies = mesh_bundle.decode(start.read_bytes())
    try:
        bundle_entries = mesh_bundle.rename_rest(bundle_entries, copies, job.asset_name)
    except mesh_bundle.PackError as error:
        raise SettingsError(f"fitted variant {variant.name!r}: {error}") from error
    parts = mesh_bundle.rest_parts(bundle_entries, copies)
    rest_assets = mesh_bundle.rest_asset_names(bundle_entries, parts)
    rest = [row for row in bundle_entries if row[0] in rest_assets]
    shapes = [row["mesh"] for row in copies]
    ceiling = getattr(variant, "ceiling", None)
    rest_dir = pathlib.Path(work) / "rest"
    rest_dir.mkdir(exist_ok=True)
    start = mesh_bundle.start_file(job, rest_dir)
    start.write_bytes(mesh_bundle.encode(rest, []))
    out = work / "fitted"
    steps = min(recipe.steps, 8) if smoke else recipe.steps
    command = ["--scene", str(scene_path), "--start", str(start),
               "--hidden-materials", *sorted(hidden_materials(bundle_entries, copies))]
    sets = fit_sets()
    for poses, reference in sets.training:
        command += ["--poses", str(inputs / poses), "--reference", str(inputs / reference)]
    for poses, reference in sets.held_out:
        command += ["--held-out-poses", str(inputs / poses), "--held-out-reference", str(inputs / reference)]
    command += ["--closure"]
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
    from r3d.appearance_simplify import main as fit_main

    fit_main(command)
    if target is None:
        target = pathlib.Path(work) / f"{job.asset_name}.bundle"
    fitted_entries, _ = mesh_bundle.decode((out / start.name).read_bytes())
    entries = [row for row in bundle_entries if row[0] not in rest_assets] + fitted_entries
    rest_count = bundle_count(fitted_entries, [job.asset_name])
    counts = {name: bundle_count(entries, [name]) for name in set(shapes)}
    drawn = rest_count + sum(counts[name] for name in shapes)
    limit = getattr(variant, "triangles", None)
    stored = rest_count + sum(counts.values())
    try:
        allocate.check(drawn, stored, limit, ceiling)
    except SettingsError as error:
        if limit is None or drawn <= limit:
            raise
        start_count = bundle_count(rest, [job.asset_name])
        added = rest_count - start_count
        reserve = getattr(variant, "split_reserve", 0)
        raise SettingsError(f"{error}. {variant.name}: start rest {start_count}, split added {added}, "
                            f"exceeds triangles {limit} with split_reserve {reserve}; raise split_reserve") from error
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
                mesh = fit(scene_path, scene, job, pathlib.Path(point_dir),
                       cost_weight=point.get("cost_weight", 0.0), smoke=smoke, target=target, inputs=inputs, start=start)
            if recording:
                step["triangles_out"] = len(read_lit_mesh(mesh).tris)
        return {"mesh": str(mesh)}
    except Exception as error:
        with log_path.open("a") as output:
            traceback.print_exc(file=output)
        raise RuntimeError(f"fit failed: {log_path}\n" + "\n".join(log_path.read_text().splitlines()[-30:])) from error

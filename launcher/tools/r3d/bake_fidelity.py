#!/usr/bin/env python3
"""Score scratch bakes of one flat mesh against a source reference.

    python launcher/tools/r3d/bake_fidelity.py SCENE.scene.toml --mesh NAME \\
        --host EXECUTABLE --render-args "ARGS" --reference DIR --work DIR \\
        [--variant LABEL=SPEC ...]

Each variant re-lights the mesh's simplified geometry, which is baked once,
writes the result under --work (nothing tracked is touched), packs it in
place of the tracked mesh for the scene's host renderer (AUTANA_ASSET_DIR),
renders --render-args with a video, and scores the frames against the reference
images from reference_render.py with render_compare.py. Prints one table
sorted by mean error.

SPEC is comma-separated KEY=VALUE, every key optional:

    samples=fixed:N | auto:MIN:MAX:AREA   AREA is median, a number, or median*K
    sky=N                                 sky directions per face sample
    place=stratified | centroid           where a face's samples sit

No --variant scores the mesh as its import file declares it.
"""

import argparse
import os
import pathlib
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from render.host_build import build_host as build_renderer
from r3d import log  # noqa: E402
from r3d.import_settings import SettingsError, load_scene  # noqa: E402
from r3d.light import triangle_areas  # noqa: E402
from r3d.build_pack import pack_bytes, write_packs  # noqa: E402
from r3d.lit_mesh import write_lit_mesh  # noqa: E402
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.mesh_bundle import start_file
from r3d.mesh_import import REPO, bake_geometry, finish_skirts, flat_colours  # noqa: E402

LAUNCHER = REPO / "launcher"


def parse_samples(text, median):
    """(samples, min, max, area) from `fixed:N` or `auto:MIN:MAX:AREA`."""
    fields = text.split(":")
    if fields[0] == "fixed" and len(fields) == 2:
        return int(fields[1]), 1, int(fields[1]), None
    if fields[0] == "auto" and len(fields) == 4:
        area = fields[3]
        if area.startswith("median"):
            area = median * float(area.partition("*")[2] or 1.0)
        return "auto", int(fields[1]), int(fields[2]), float(area)
    raise SettingsError(f"samples must be fixed:N or auto:MIN:MAX:AREA, not {text!r}")


def parse_spec(spec, declared, median):
    """The bake options for one variant: (face_samples, flat_colours knobs)."""
    options = dict(item.split("=", 1) for item in spec.split(",") if item)
    unknown = set(options) - {"samples", "sky", "place"}
    if unknown:
        raise SettingsError(f"unknown variant keys {sorted(unknown)}")
    samples = parse_samples(options["samples"], median) if "samples" in options else declared
    knobs = {}
    if "sky" in options:
        knobs["sky_rays"] = int(options["sky"])
    if "place" in options:
        knobs["placement"] = options["place"]
    return samples, knobs


def declared_samples(renderer, median):
    """The renderer's face samples, with its area resolved to a number."""
    samples, low, high, area = renderer.face_samples
    return samples, low, high, median if samples == "auto" and area is None else area


def build_host(script, out_dir, scene):
    """The scene's host renderer; returns its path."""
    return build_renderer(script, out_dir, scene.as_posix())


def write_assets(name, mesh_file, out, scene):
    """Pack the supplied scene with one scratch mesh;
    returns out/assets."""
    assets = out / "assets"
    write_packs(assets, pack_bytes([scene], [f"{name}={mesh_file}"]))
    return assets


def write_variant(job, scene, geometry, spec, out):
    """Bakes `spec` (see the module docstring) over `geometry` into
    out/<name>.bundle; returns its path."""
    renderer = job.renderer
    median = float(np.median(triangle_areas(geometry.positions, geometry.tris)))
    samples, knobs = parse_spec(spec, declared_samples(renderer, median), median)
    face_rgb = flat_colours(job, scene, geometry, samples, **knobs)
    geometry, face_rgb = finish_skirts(geometry, face_rgb)
    out.mkdir(parents=True, exist_ok=True)
    write_lit_mesh(out, job.asset_name, geometry.positions, None, geometry.tris, geometry.tri_double,
                   face_rgb=face_rgb, mesh_builder=bake_lit_mesh, lod=job.settings.lod, **geometry.scale)
    return start_file(job, out)


def score(args, host, assets, work):
    """The reference scores of the frames `host` renders from `assets`."""
    from render.doc_tables import scores
    video = work / "frames.avi"
    render_args = args.render_args.split() if isinstance(args.render_args, str) else args.render_args
    subprocess.run([host.as_posix(), *render_args, "-o", (work / "last.bmp").as_posix(), "--video", video.as_posix()],
                   check=True, capture_output=True, env={**os.environ, "AUTANA_ASSET_DIR": assets.as_posix()})
    compare = LAUNCHER / "tools" / "render" / "render_compare.py"
    done = subprocess.run([sys.executable, compare.as_posix(), "--out", (work / "unused.png").as_posix(), "--reference-video",
                           video.as_posix(), pathlib.Path(args.reference).as_posix(), "--reference-scale", str(args.reference_scale),
                           "--heatmap-dir", (work / "heatmaps").as_posix()], check=True, capture_output=True, text=True)
    summary = work / "score.txt"
    summary.write_text(done.stdout, encoding="utf-8")
    return scores(summary)["frames mean"]


def table(rows):
    from render.doc_tables import score_table

    return score_table(sorted(rows, key=lambda row: row[1][0]))



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene")
    parser.add_argument("--mesh", required=True, help="the scene object, a flat renderer, to re-bake")
    parser.add_argument("--host", required=True, help="an already built host renderer")
    parser.add_argument("--render-args", required=True, help="the host renderer's arguments, without -o and --video")
    parser.add_argument("--reference", required=True, help="reference_render.py's output directory")
    parser.add_argument("--reference-scale", type=int, default=2, help="host render pixels per reference pixel")
    parser.add_argument("--work", required=True, help="scratch directory for bakes, renders and heatmaps")
    parser.add_argument("--variant", action="append", default=[], metavar="LABEL=SPEC")
    args = parser.parse_args(argv)
    path = pathlib.Path(args.scene).resolve()
    scene = load_scene(path)
    jobs = [item for item in scene.renderers if item.object.name == args.mesh and item.renderer.face_samples]
    if not jobs:
        parser.error(f"{args.mesh!r} is not a flat mesh of {path.name}")
    job = jobs[0]
    variant = job.renderer.variant
    log(f"geometry of {variant.name}")
    geometry = bake_geometry(job, scene)
    work = pathlib.Path(args.work).resolve()
    host = pathlib.Path(args.host).resolve()
    rows = []
    for item in args.variant or ["declared="]:
        label, _, spec = item.partition("=")
        out = work / label
        log(f"variant {label}")
        mesh_file = write_variant(job, scene, geometry, spec, out)
        rows.append((label, score(args, host, write_assets(job.asset_name, mesh_file, out, pathlib.Path(args.scene)), out)))
        print(f"{label}: mean dE76 {rows[-1][1][0]:.3f}", flush=True)
    print(table(rows))
    (work / "table.md").write_text(table(rows) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""A scene's textured look against its source: LTEX.md's sheet of one path frame, drawn plain and with its textures.

    python launcher/tools/r3d/texture/texture_figures.py --scene SCENE.scene.toml --object NAME
        --frame N --dt MS --title TEXT --image NAME.png [--divides 1,0,16,8 --divide-image NAME.png]
        [--far-frame N --far-image NAME.png] --out DIR

Renders frame N of the object's path on host (scene_viewer.sh) plain and with the object's textures (--textured),
takes the same pose from the cached held-out set, scaled to the render's size,
and lays the three out with render_compare.py: the source, the plain draw, the textured draw and each one's error
against the source. Frame N is the pose at (N + 1) * MS, as the viewer steps the path before it draws; it must be
one of the camera path's held-out poses.

--divides draws the textured frame at each texture.divide_px value, the first the truth (1, with affine_bend 0, so
every triangle divides). --divide-image writes the squares of the frame's lowest third where the second value differs
most from it: a row per square, a column per value, each headed with its CIE76 dE against the truth over that third.
Its draws read every level's texels (texture.far_level 0), so they differ by the divide alone.

--far-image writes path frame --far-frame textured with every level's texels and with the default texture.far_level,
whose far levels draw untextured, one colour a triangle, beside the source, as the first sheet, with its crops.
"""
import argparse
import pathlib
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[4]
VIEWER = ROOT / "launcher/tools/render/scene_viewer.sh"
COMPARE = ROOT / "launcher/tools/render/render_compare.py"
sys.path.insert(0, str(COMPARE.parent))
sys.path.insert(0, str(ROOT / "launcher/tools"))
import render_compare  # noqa: E402
from r3d.import_settings import load_scene  # noqa: E402
from r3d.fitted_variant import placed_variant  # noqa: E402
from r3d.reference_set import HELD_OUT  # noqa: E402
REFERENCE_FRAME = HELD_OUT[1] + "/{index:04d}.png"
# The draws compared: whether textured, and its label.
DRAWS = ((False, "vertex colours"), (True, "textured"))
# Squares render_compare.py zooms on.
CROPS = 3
# The quarter turn the frame is drawn at: portrait, as the reference.
PORTRAIT = 0
# The share of the frame's height, from the bottom, the divide sheet measures: the floor nearest the camera.
NEAR_SHARE = 1 / 3
# The tunables the divide sheet sets: the divide spacing, and the bend under which a triangle steps affine, 0 for
# the truth so every triangle divides.
DIVIDE_TUNABLE = "render.texture_divide_px"
AFFINE_TUNABLE = "render.texture_bend_steps"
# texture.affine_level 0: no level steps affine for its coarseness.
LEVEL_TUNABLE = "render.texture_affine_level"
TRUTH = 1
# The tunable of the first level drawn untextured, one colour a triangle; 0 textures every level.
FAR_TUNABLE = "render.texture_far_level"
EVERY_LEVEL = 0
# Squares the divide sheet zooms on.
DIVIDE_CROPS = 4
# The divide sheet's square side in pixels.
DIVIDE_CELL = 240


def run(command):
    done = subprocess.run([str(part) for part in command], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"{' '.join(str(part) for part in command)} failed:\n{done.stderr[-2000:]}")
    return done.stdout


def draw(args, textured, work, name, frame=None, sets=()):
    """Path frame `frame` (args.frame when None) of the object, textured when `textured`, with the tunables `sets`
    ((name, value) pairs), as the PNG work/name.png."""
    bmp = work / f"{name}.bmp"
    tune = [part for tunable, value in sets for part in ("--set", f"{tunable}={value}")]
    frames = (args.frame if frame is None else frame) + 1
    run(["sh", VIEWER, args.scene, "--object", args.object, "--quarter", PORTRAIT, "--frames", frames,
         "--dt", args.dt, *(["--textured", args.object] if textured else []), *tune, "-o", bmp])
    png = work / f"{name}.png"
    Image.open(bmp).convert("RGB").save(png)
    return png


def divide_sets(divide):
    """The tunables of a divide sheet's draw: every `divide` pixels, every level's texels, and for the truth no bend
    and no level allowed to step affine."""
    truth = ((AFFINE_TUNABLE, 0), (LEVEL_TUNABLE, 0)) if divide == TRUTH else ()
    return ((DIVIDE_TUNABLE, divide), (FAR_TUNABLE, EVERY_LEVEL), *truth)


def reference_member(fit, frame, dt_ms):
    """The held-out picture at the time of the viewer's path frame."""
    time_ms = (frame + 1) * dt_ms
    index, remainder = divmod(time_ms, fit.score.every_ms)
    if index < 1 or remainder:
        raise SystemExit(f"frame {frame} at {time_ms} ms is outside the held-out set")
    return REFERENCE_FRAME.format(index=index - 1)


def reference(folder, name, size, work):
    """The cached held-out picture scaled to the host render size."""
    with Image.open(folder / name) as picture:
        image = picture.convert("RGB")
    png = work / "reference.png"
    image.resize(size, Image.NEAREST).save(png)
    return png


def divide_label(divide):
    return "affine" if divide == 0 else "true" if divide == TRUTH else f"N{divide}"


def square_box(cluster, size):
    """The square around `cluster`, its longer side, centred on it and moved inside a `size` picture, so every
    square of the sheet is one cell whatever the cluster's shape."""
    side = min(max(cluster.x1 - cluster.x0, cluster.y1 - cluster.y0), *size)
    x0 = min(max((cluster.x0 + cluster.x1 - side) // 2, 0), size[0] - side)
    y0 = min(max((cluster.y0 + cluster.y1 - side) // 2, 0), size[1] - side)
    return (x0, y0, x0 + side, y0 + side)


def divide_sheet(args, work):
    """The squares of the near floor where the second --divides value differs most from the first: a row per
    square, a column per value, each column headed with its dE against the truth over the near floor."""
    divides = [int(value) for value in args.divides.split(",")]
    pictures = [Image.open(draw(args, True, work, f"divide{divide}", sets=divide_sets(divide))).convert("RGB")
                for divide in divides]
    truth = pictures[0]
    top = round(truth.height * (1 - NEAR_SHARE))
    labels = []
    for divide, picture in zip(divides, pictures):
        error = render_compare.delta_e76(picture, truth)[top:]
        labels.append(f"{divide_label(divide)}: dE {error.mean():.2f}, p95 {np.percentile(error, 95):.1f}")
        print(labels[-1])
    lower = truth.copy()
    lower.paste(pictures[1].crop((0, top, truth.width, truth.height)), (0, top))
    clusters = render_compare.find_clusters(truth, lower, None, DIVIDE_CROPS,
                                           crop=lambda cluster: square_box(cluster, truth.size))
    rows = []
    for cluster in clusters:
        box = square_box(cluster, truth.size)
        crops = [picture.crop(box).resize((DIVIDE_CELL, DIVIDE_CELL), Image.NEAREST) for picture in pictures]
        rows.append(list(zip(labels, crops)))
    sheet = render_compare.still_sheet(rows)
    sheet.save(args.out / args.divide_image, optimize=True)


def far_sheet(args, name, folder, work):
    """Path frame args.far_frame textured with every level's texels and with the default far level, beside the
    source."""
    every = draw(args, True, work, "far_every", args.far_frame, ((FAR_TUNABLE, EVERY_LEVEL),))
    far = draw(args, True, work, "far_default", args.far_frame)
    source = reference(folder, name, Image.open(every).size, work)
    run([sys.executable, COMPARE, "--out", args.out / args.far_image, "--reference-stills", args.far_title, source,
         every, far, "--label-a", "every level's texels", "--label-b", "far levels: one colour", "--crops", CROPS])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scene", required=True)
    parser.add_argument("--object", required=True)
    parser.add_argument("--frame", type=int, required=True)
    parser.add_argument("--dt", type=int, required=True, help="milliseconds a path frame")
    parser.add_argument("--title", required=True)
    parser.add_argument("--image", required=True, help="the sheet's file name")
    parser.add_argument("--divides", help="texture.divide_px values, comma-separated, the truth first")
    parser.add_argument("--divide-image", help="the divide sheet's file name")
    parser.add_argument("--far-frame", type=int, help="the path frame of the far-level sheet")
    parser.add_argument("--far-image", help="the far-level sheet's file name")
    parser.add_argument("--far-title", help="the far-level sheet's title")
    parser.add_argument("--out", required=True, type=pathlib.Path)
    args = parser.parse_args(argv)
    if bool(args.divides) != bool(args.divide_image):
        parser.error("--divides and --divide-image go together")
    if len({args.far_frame is None, args.far_image is None, args.far_title is None}) != 1:
        parser.error("--far-frame, --far-image and --far-title go together")
    from bake import bake, produce

    scene = load_scene(args.scene)
    job = placed_variant(scene, args.object)
    fit = job.renderer.fit
    name = reference_member(fit, args.frame, args.dt)
    far_name = reference_member(fit, args.far_frame, args.dt) if args.far_frame is not None else None
    tools = {stage: bake.tool_digest(stage) for stage in bake.STAGES}
    folder = produce.held_out_set(job, scene, bake.default_cache(), bake.held_out_key(job, scene, tools), tools)
    with tempfile.TemporaryDirectory() as scratch:
        work = pathlib.Path(scratch)
        plain, textured = (draw(args, value, work, f"draw{value}") for value, _ in DRAWS)
        source = reference(folder, name, Image.open(plain).size, work)
        args.out.mkdir(parents=True, exist_ok=True)
        run([sys.executable, COMPARE, "--out", args.out / args.image, "--reference-stills", args.title, source,
             plain, textured, "--label-a", DRAWS[0][1], "--label-b", DRAWS[1][1], "--crops", CROPS])
        if args.divides:
            divide_sheet(args, work)
        if args.far_image:
            far_sheet(args, far_name, folder, work)


if __name__ == "__main__":
    main()

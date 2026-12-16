#!/usr/bin/env python3
"""Count the sky that bundles of a scene show where its source has a surface, by view and by source object.

    stage_sky.py SCENE.scene.toml --object OBJECT --poses POSES.txt BUNDLE [BUNDLE ...]
        [--size 192] [--objects 12] [--out FOLDER]

Give one object's bundles in the order its bakes make them (start, fit, levels), and the first count to grow names the
step that opens the holes. A pixel counts when its ray and its eight neighbours' meet the source and the bundle shows
nothing there: outlines that only moved stay out. The source is drawn without the triangles its alpha mask drops, a
bundle at its finest level, and one-sided triangles from their front only. POSES.txt is a pose file, such as a
reference archive's probes.txt. --out writes a picture for each view with any: the source's surface grey, its sky
black, the opened pixels magenta, the bundles side by side.
Needs Mitsuba with its LLVM or CUDA variant.
"""
import argparse
import collections
import pathlib
import sys

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.colours.colour_solve import scene_cuts
from r3d.colours.stored_colours import stored_colours
from r3d.import_settings import load_scene, scene_mesh_renderer
from r3d.mesh_source import alpha_kept_source, load_source
from r3d.poses import read_poses
from render.pinhole_rays import FrontMesh, front_hits, pose_rays

ROUND_VIEW = np.ones((3, 3), dtype=bool)  # a pixel and its eight neighbours
OPENED, SURFACE = (255, 0, 255), (96, 96, 96)


def enclosed(seen, size):
    """Which pixels of a size x size view, and all their neighbours in it, hold a triangle."""
    return ndimage.binary_erosion((seen >= 0).reshape(size, size), ROUND_VIEW, border_value=1).ravel()


def opened(source, stages, views, size):
    """(source triangles (views, pixels), sky (stages, views, pixels) bool) of the FrontMeshes `source` and `stages`
    from each (lens, near, pose) of `views`."""
    behind, sky = [], []
    for lens, near, pose in views:
        rays = pose_rays(size, size, lens, near, pose)
        behind.append(front_hits(source, pose[:3], *rays)[0])
        inside = enclosed(behind[-1], size)
        sky.append([inside & (front_hits(stage, pose[:3], *rays)[0] < 0) for stage in stages])
    return np.array(behind), np.array(sky).transpose(1, 0, 2)


def stage_mesh(path):
    cut = scene_cuts(stored_colours(path.read_bytes()), {})[0][0]
    return FrontMesh(cut.points, cut.tris, cut.double)


def report(names, behind, sky, owner, owner_names, most):
    """The printed rows: each stage's total, what it kept of the stage before, its worst views, then the objects."""
    counts = sky.sum(axis=2)
    for k, name in enumerate(names):
        kept = f", {np.count_nonzero(sky[k] & sky[k - 1])} of them already in {names[k - 1]}" if k else ""
        worst = ", ".join(f"{v} ({counts[k][v]})" for v in np.argsort(-counts[k], kind="stable")[:6] if counts[k][v])
        yield f"{name}: {counts[k].sum()} px of {behind.size}{kept}; worst views {worst or 'none'}"
    per = [collections.Counter(owner[behind[stage]].tolist()) for stage in sky]
    for index, _ in sum(per, collections.Counter()).most_common(most):
        yield f"  {owner_names[index]}: " + ", ".join(f"{name} {count[index]}" for name, count in zip(names, per))


def pictures(behind, sky, size, out):
    from PIL import Image

    out.mkdir(parents=True, exist_ok=True)
    for view in np.flatnonzero(sky.any(axis=(0, 2))):
        surface = np.where((behind[view] >= 0)[:, None], SURFACE, 0)
        row = [np.where(stage[view][:, None], OPENED, surface).reshape(size, size, 3) for stage in sky]
        Image.fromarray(np.concatenate(row, axis=1).astype(np.uint8)).save(out / f"{view:04}.png")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene", type=pathlib.Path)
    parser.add_argument("--object", required=True)
    parser.add_argument("--poses", required=True, type=pathlib.Path)
    parser.add_argument("--size", type=int, default=192, help="a view's side in pixels (default: %(default)s)")
    parser.add_argument("--objects", type=int, default=12, help="objects listed (default: %(default)s)")
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("bundles", nargs="+", type=pathlib.Path)
    args = parser.parse_args(argv)
    job = scene_mesh_renderer(load_scene(args.scene), args.object)
    if job is None:
        parser.error(f"{args.object} is no mesh renderer of {args.scene}")
    source = alpha_kept_source(load_source(job.settings, np.float32), job.settings.alpha_keep)[0]
    double = np.isin(source.names, sorted(job.settings.double_sided))[source.tri_m]
    _, _, lens, near, poses = read_poses(args.poses)
    behind, sky = opened(FrontMesh(source.p, source.tri_v, double), [stage_mesh(path) for path in args.bundles],
                         [(lens, near, pose) for pose in poses], args.size)
    names = [path.name for path in args.bundles]
    print("\n".join(report(names, behind, sky, np.asarray(source.tri_o), source.object_names, args.objects)))
    if args.out:
        pictures(behind, sky, args.size, args.out)


if __name__ == "__main__":
    main()

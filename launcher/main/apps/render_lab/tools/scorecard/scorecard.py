#!/usr/bin/env python3
"""Measure and compare the fitted rendering track across two engine revisions."""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import multiprocessing
import os
import pathlib
import subprocess
import sys
import tempfile
import time

SCRIPT = pathlib.Path(__file__).resolve()
LAB_TOOLS = SCRIPT.parents[1]
LAUNCHER = SCRIPT.parents[5]
REPO = LAUNCHER.parent
TOOLS = LAUNCHER / "tools"
sys.path[:0] = [str(TOOLS), str(LAB_TOOLS)]

from captures import labeled_capture, scene_captures
from report import overlay_callable, write_report
from r3d.host_memory import windows_memory
from r3d.process_budget import FLOORS, GIB, MEASURE_BYTES, available_bytes, cores_available, worker_capacity
from r3d.scene_name import scene_id
from render.host_build import build_host

RESULTS = TOOLS / "results" / "scorecard"
ENTRY = SCRIPT.relative_to(REPO)
POSE_COUNT = 4
POSE_SAMPLE_MS = 100
SOURCE_SAMPLES_ENV = "AUTANA_SCORECARD_SOURCE_SAMPLES"
ARM_ENV = "AUTANA_SCORECARD_ARM"
# Bistro part batches peak at about 283 MB RSS (WSL peak_rss) and 286 MB RSS / 1.83 GB commit
# (Windows GetProcessMemoryInfo). Private mappings reserve commit on Windows.
PART_RSS_BYTES = 5 * GIB // 16
PART_COMMIT_BYTES = 2 * GIB
HOST_SCRIPTS = (
    pathlib.Path("launcher/tools/render/scenes/scene_viewer_render_host.sh"),
    pathlib.Path("launcher/main/apps/render_lab/tools/render_lab_render_host.sh"),
)


def git(tree, *args):
    return subprocess.check_output(["git", "-C", tree, *args], text=True).strip()


def parse_capture(spec):
    label, equals, path = spec.partition("=")
    if not equals or not label or not path:
        raise ValueError(f"capture {spec!r} needs LABEL=PATH")
    return label, pathlib.Path(path).resolve()


def render_poses(scene, key, output, binary, assets, camera_flight):
    import numpy as np
    from PIL import Image

    from check_avi import read_video
    from render.pinhole_rays import VIDEO_SCALE
    from r3d.poses import path_poses
    from r3d.reference_set import poses_text
    from see_through import LANDSCAPE_QUARTER, RENDER_SIZE

    width, height, lens, near, path = path_poses(camera_flight, RENDER_SIZE, POSE_SAMPLE_MS)
    # A loop's last pose can repeat its opening view.
    indices = np.linspace(0, len(path), min(POSE_COUNT, len(path)), endpoint=False, dtype=int)
    poses = [path[index] for index in indices]
    pose_file = output / "poses.txt"
    pose_file.write_text(poses_text(width, height, lens, near, poses), encoding="utf-8")
    video = output / "poses.avi"
    subprocess.run([binary, "--scene", key, "--camera-poses", pose_file, "--size", f"{height}x{width}",
                    "--quarter", LANDSCAPE_QUARTER, "-o", output / "last.bmp", "--video", video],
                   check=True, cwd=REPO, env=dict(os.environ, AUTANA_ASSET_DIR=str(assets)))
    images = []
    for index, frame in enumerate(read_video(video)[1]):
        pixels = frame[::VIDEO_SCALE, ::VIDEO_SCALE]
        if pixels.shape[:2] != (height, width):
            raise ValueError(f"{scene.path}: unexpected output dimensions {pixels.shape[:2]}")
        picture = output / f"pose-{index}.png"
        Image.fromarray(pixels).save(picture)
        images.append(picture)
    video.unlink()
    if len(images) != len(poses):
        raise ValueError(f"{scene.path}: wanted {len(poses)} rendered poses, read {len(images)}")
    return images, [pose.tolist() for pose in poses], [width, height]


@contextmanager
def timed_row(scene, row):
    """Log the wall time of a scorecard measurement in seconds."""
    start = time.perf_counter()
    try:
        yield
    finally:
        arm = os.environ.get(ARM_ENV)
        scope = f"{arm}/{scene}" if arm else scene
        print(f"scorecard timing: {scope} | {row} | {time.perf_counter() - start:.3f} s", flush=True)


def scene_paths(paths):
    """Index the selected scene files by their pack ids."""
    indexed = {}
    for path in paths:
        path = path.resolve()
        key = scene_id(path)
        if indexed.setdefault(key, path) != path:
            raise ValueError(f"{path}: duplicate scene id {key!r} also used by {indexed[key]}")
    return indexed


def measure_scene(key, path, capture, output, viewer, sky_binary, assets, pack_size, locked, part_workers, ray_workers):
    import drjit

    from bake import bake
    from r3d.fit.copies import drawn_mesh
    from r3d.import_settings import content_checksum, flight_camera, load_scene
    from held_out_reference import measure_held_out
    from r3d.objects.part_shape import measure_parts
    from see_through import SceneSources, measure_see_through, see_through_ceiling
    from source_sample_cache import source_sample_cache
    from sky_through_walls import MOST_HOLED_FRAMES, SkyUnavailable, measure_sky

    drjit.set_thread_count(ray_workers)
    scene = load_scene(path)
    camera_flight = flight_camera(scene)
    sources = SceneSources(scene)
    job, = (job for job in scene.renderers if job.renderer.fit)
    folder = output / key
    folder.mkdir(parents=True, exist_ok=True)
    captures = scene_captures(capture, key)
    drawn_bakes = {renderer.object.name: locked[renderer.object.name, "levels" if renderer.renderer.fit else "mesh"]
                   for renderer in scene.renderers if renderer.bake}
    with timed_row(key, "see-through"):
        see_through = dict(pixels=sum(measure_see_through(scene, sources, drawn_bakes, camera_flight=camera_flight)),
                           ceiling=see_through_ceiling(key))
    with timed_row(key, "sky holes"):
        try:
            with tempfile.TemporaryDirectory(dir=folder) as sky_work:
                holed, frames = measure_sky(scene, key, pathlib.Path(sky_work), sky_binary, sources,
                                          assets=assets, camera_flight=camera_flight)
            sky = dict(holed=len(holed), frames=frames, ceiling=MOST_HOLED_FRAMES.get(key))
        except SkyUnavailable as error:
            sky = dict(reason=str(error))
    with timed_row(key, "held-out mean dE76"):
        fit = locked[job.object.name, "fit"]
        cache = bake.default_cache()
        with tempfile.TemporaryDirectory(dir=folder) as work:
            held_out = measure_held_out(fit, cache, pathlib.Path(work), drawn_mesh(bake.fetch(fit, cache)),
                                        camera_flight=camera_flight)
    with timed_row(key, "part shapes"):
        drawn = drawn_mesh(bake.fetch(drawn_bakes[job.object.name], cache))
        cache_dir = os.environ.get(SOURCE_SAMPLES_ENV)
        source_oid = content_checksum(job.settings.source["path"]).decode() if cache_dir else None
        source = sources.mesh(job)
        del sources
        source.textures = ()
        with source_sample_cache(pathlib.Path(cache_dir) if cache_dir else None, source_oid) as sample:
            parts = measure_parts(source, drawn.points[drawn.vertex_point], drawn.tris,
                                  sample=sample, workers=part_workers)
    with timed_row(key, "comparison poses"):
        images, poses, size = render_poses(scene, key, folder, viewer, assets, camera_flight)
    return dict(path=scene.path.relative_to(REPO).as_posix(), captures=captures,
                pack_bytes=pack_size, see_through=see_through, sky=sky, held_out=held_out, parts=parts,
                images=[p.relative_to(output.parent).as_posix() for p in images], poses=poses, size=size)


def host_signature(tree, script, out):
    """Compiler flags and content of this renderer's build inputs."""
    from build.compile_db import parse_dependencies

    result = subprocess.run(["sh", tree / script, "--deps", "-o", out], cwd=tree, capture_output=True,
                            text=True, timeout=900)
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-2000:])
    flags, _, rules = result.stdout.partition("\n")
    if not flags.startswith("flags ") or not rules:
        raise ValueError(f"{script}: missing host dependency listing")
    inputs = {}
    for name in set(parse_dependencies(rules, tree)):
        path = pathlib.Path(name)
        relative = path.relative_to(tree) if path.is_relative_to(tree) else path
        inputs[relative] = hashlib.sha256(path.read_bytes()).digest()
    return flags.replace(tree.as_posix(), ".").replace(str(tree), "."), inputs


def build_hosts(out, tree=REPO, scope="all scenes"):
    """Build both host executables with their asset packs supplied at launch."""
    with timed_row(scope, "host viewers"):
        return [build_host(tree / script, out / script.stem, "--no-packs", cwd=tree) for script in HOST_SCRIPTS]


def pack_scenes(scenes, host):
    """Write each scene's packs and resolve its measurement bakes in one process."""
    from bake import bake
    from r3d.build_pack import pack_bytes, write_packs

    packed = {}
    for key, path in scenes.items():
        with timed_row(key, "pack bytes"):
            paths = [path]
            packs = pack_bytes(paths)
            write_packs(host / key, packs)
            locked = {(item.job.object.name, item.kind): item for item in bake.bakes(paths)
                      if item.kind in ("fit", "levels") or (item.kind == "mesh" and item.packed)}
            packed[key] = len(packs[key]), locked
    return packed


def part_worker_count(concurrent_scenes):
    # Use the Windows commit budget here pending the process_budget change (autana-w4kzj).
    if sys.platform == "win32":
        physical, commit = windows_memory()
        available = physical, float("inf"), commit
        limit_bytes = PART_COMMIT_BYTES
    else:
        available = available_bytes()
        limit_bytes = PART_RSS_BYTES
    estimates = PART_RSS_BYTES, 0, limit_bytes
    floors = tuple(floor + concurrent_scenes * reserve for floor, reserve in zip(FLOORS, MEASURE_BYTES, strict=True))
    capacity = worker_capacity(available, estimates, floors, cores_available())
    return max(1, capacity // concurrent_scenes)


def measure(out, specs, scenes, hosts=None, part_workers=None):
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    readings = []
    for spec in specs:
        label, path = parse_capture(spec)
        readings.extend(labeled_capture(label, path))
    output = out.parent / f"{out.stem}-renders"
    output.mkdir(parents=True, exist_ok=True)
    scenes = scene_paths(scenes)
    result = dict(revision=git(REPO, "rev-parse", "HEAD"), scenes={})
    with tempfile.TemporaryDirectory(prefix="scorecard-host-") as work:
        host = pathlib.Path(work)
        viewer, sky = hosts or build_hosts(host)
        packed = pack_scenes(scenes, host)
        part_workers = part_workers or part_worker_count(len(scenes))
        ray_workers = max(1, part_workers // len(scenes))
        scope = os.environ.get(ARM_ENV, "measure")
        print(f"scorecard: {scope} | {part_workers} part workers per scene", flush=True)
        with ProcessPoolExecutor(max_workers=len(scenes), mp_context=multiprocessing.get_context("spawn"),
                                 max_tasks_per_child=1) as pool:
            jobs = {key: pool.submit(measure_scene, key, path, readings, output, viewer, sky, host / key,
                                     *packed[key], part_workers, ray_workers)
                    for key, path in scenes.items()}
            result["scenes"] = {key: job.result() for key, job in jobs.items()}
    out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(out)


def table(parent, tip, out, overlay=None, tip_tree=None):
    paths = (parent.resolve(), tip.resolve())
    revisions = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    if overlay and tip_tree is None:
        tip_tree = REPO
    if tip_tree is not None and git(tip_tree, "rev-parse", "HEAD") != revisions[1]["revision"]:
        raise ValueError("--tip-tree does not match the measured tip revision")
    print(write_report(out, revisions, [path.parent for path in paths], overlay, tip_tree))


def compare(args):
    refs = {"parent": args.parent, "tip": args.tip}
    revisions = {arm: git(REPO, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}") for arm, ref in refs.items()}
    for arm, revision in revisions.items():
        exists = subprocess.run(["git", "-C", REPO, "cat-file", "-e", f"{revision}:{ENTRY.as_posix()}"],
                                stderr=subprocess.DEVNULL)
        if exists.returncode:
            raise ValueError(f"{arm} {refs[arm]} ({revision}) has no scorecard at {ENTRY}")
    captures = []
    for arm, spec in args.capture:
        if arm not in refs:
            raise ValueError(f"capture arm {arm!r} must be parent or tip")
        label, path = parse_capture(spec)
        captures.extend(("--capture", arm, f"{label}={path}"))
    selection = [part for path in scene_paths(args.scene).values() for part in ("--scene", path.relative_to(REPO))]
    RESULTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RESULTS) as scratch:
        # The shared checkout helper owns submodule setup and worktree removal.
        helper = TOOLS / "revision_worktree.sh"
        subprocess.run(
            ["sh", "-c", '''
                set -eu
                . "$1"
                revision_worktree_setup "$2" "$3"
                trap revision_worktree_cleanup EXIT
                parent=$(revision_worktree_checkout "$4" parent)
                tip=$(revision_worktree_checkout "$5" tip)
                shift 5
                "$@" "$parent" "$tip"
             ''', "scorecard", helper, REPO, scratch, *revisions.values(),
             sys.executable, SCRIPT, "_pair", "--out", args.out.resolve(),
             *captures, *selection,
             *(("--overlay", args.overlay) if args.overlay else ())], check=True)


def measure_pair(args):
    scenes = tuple(dict.fromkeys(args.scene))
    selection = [word for scene in scenes for word in ("--scene", scene)]

    def measured(arm, tree, sample_cache, hosts, workers):
        extra = ["--part-workers", str(workers)]
        if hosts:
            extra.extend(("--hosts", *hosts))
        out = args.out / f"{arm}.json"
        captures = [word for side, spec in args.capture if side == arm for word in ("--capture", spec)]
        subprocess.run([sys.executable, tree / ENTRY, "measure", "--out", out, *captures, *selection, *extra],
                       cwd=tree, check=True, env=dict(os.environ, **{SOURCE_SAMPLES_ENV: str(sample_cache), ARM_ENV: arm}))
        return out

    args.out.mkdir(parents=True, exist_ok=True)
    trees = [args.parent_tree.resolve(), args.tip_tree.resolve()]
    with tempfile.TemporaryDirectory(prefix="shared-", dir=args.out) as work:
        shared = pathlib.Path(work)
        hosts = None
        with timed_row("both arms", "viewer dependencies"):
            same_sources = git(trees[0], "rev-parse", "HEAD") == git(trees[1], "rev-parse", "HEAD")
            if not same_sources:
                same_sources = all(host_signature(trees[0], script, shared / "deps-parent") ==
                                   host_signature(trees[1], script, shared / "deps-tip")
                                   for script in HOST_SCRIPTS)
        if same_sources:
            hosts = build_hosts(shared, trees[0], scope="both arms")
        workers = part_worker_count(len(scenes) * len(trees))
        with ThreadPoolExecutor(max_workers=len(trees)) as pool:
            jobs = [pool.submit(measured, arm, tree, shared / "samples", hosts, workers)
                    for arm, tree in zip(("parent", "tip"), trees, strict=True)]
            files = [job.result() for job in jobs]
    table(*files, args.out, overlay_callable(args.overlay) if args.overlay else None, args.tip_tree)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    measuring = commands.add_parser("measure", help="measure the current worktree")
    measuring.add_argument("--out", type=pathlib.Path, required=True)
    measuring.add_argument("--capture", action="append", default=[], metavar="LABEL=PATH")
    measuring.add_argument("--hosts", nargs=len(HOST_SCRIPTS), type=pathlib.Path,
                           help="reuse the scene viewer and Render Lab host executables")
    measuring.add_argument("--part-workers", type=int, help=argparse.SUPPRESS)
    tabling = commands.add_parser("table", help="join existing revision JSONs and pictures")
    comparing = commands.add_parser("compare", help="measure two detached revisions and join them")
    pair = commands.add_parser("_pair")
    for command in (tabling, comparing, pair):
        command.add_argument("--out", type=pathlib.Path, required=True, help="report directory")
        command.add_argument("--overlay", metavar="MODULE:FUNCTION")
    for name in ("parent", "tip"):
        tabling.add_argument(f"--{name}", type=pathlib.Path, required=True)
        comparing.add_argument(f"--{name}", required=True)
        pair.add_argument(f"{name}_tree", type=pathlib.Path)
    tabling.add_argument("--tip-tree", type=pathlib.Path)
    for command in (measuring, comparing, pair):
        command.add_argument("--scene", action="append", type=pathlib.Path, required=True, metavar="PATH",
                             help="scene settings file (repeatable)")
    for command in (comparing, pair):
        command.add_argument("--capture", nargs=2, action="append", default=[], metavar=("ARM", "LABEL=PATH"))
    args = parser.parse_args()
    try:
        if args.command == "measure":
            measure(args.out, args.capture, args.scene, args.hosts, args.part_workers)
        elif args.command == "table":
            table(args.parent, args.tip, args.out, overlay_callable(args.overlay) if args.overlay else None,
                  args.tip_tree.resolve() if args.tip_tree else None)
        elif args.command == "compare":
            compare(args)
        else:
            measure_pair(args)
    except (OSError, RuntimeError, ValueError, ImportError, AttributeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"scorecard: {error}\n")


if __name__ == "__main__":
    main()

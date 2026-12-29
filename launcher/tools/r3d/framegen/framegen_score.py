"""How well a forward-warped frame stands in for a rendered one along a
scene's camera path: the host renderer draws the path at one render size
with --dump, then every SAMPLE_EVERY-th frame is warped AHEAD display steps
on (warp.py) and scored against the frame really drawn there with the
reference scorer (render_compare.reference_measure). Repeating the last
frame, what the panel shows today between renders, is scored beside it.

    framegen_score.py --renderer EXE --scene KEY --scene-file SCENE.toml
        --camera NAME --size WxH --csv OUT.csv
        [--video OUT.mp4] [--still OUT.png] [--clip OUT.webp] [--sheet OUT.png] [--work DIR]

Each row also scores the cracks: the pinholes a one-pixel splat leaves
(warp.warp), and the luma error on them with the frame before's pixel there
against the landed neighbour warp.close_cracks gives them.

--video writes every frame of the path: the true frame, the frame generated
from the one before it (warped, its holes filled from that frame as the
render context does), and the holes in red over the warp.
--still writes that picture for the sampled frame whose one-step warp opens
the most holes that are not pinholes (disocclusions and screen edges), and
--clip CLIP_FRAMES of them around it as a WebP at the display rate. --sheet
writes render_compare's sheet of that frame and the sampled frame the
generated one strays from most (true | generated | difference), and beside it
the crops of where they differ most. --cracks writes the sampled frame whose
one-step one-pixel warp leaves the most cracks: its cracks filled from the
frame before, closed from their landed neighbours, and the true frame.
Needs the r3d and render scoring requirements.
"""
import argparse
import csv
import pathlib
import shutil
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS / "render"), str(TOOLS / "device"), str(HERE)]
from render import render_compare  # noqa: E402
from gfx_color import rgb888_array_of_rgb565  # noqa: E402
from video_encode import VideoWriter  # noqa: E402
import warp  # noqa: E402
from build.c_header import read_define  # noqa: E402
from docs.figures import save_animation  # noqa: E402
from board import PANEL_HEIGHT, PANEL_WIDTH  # noqa: E402
from r3d.import_settings import flight_clip, load_scene  # noqa: E402
from r3d.poses import sample_camera_rows  # noqa: E402

# The panel the raster stretches to, portrait (the dynres ladder's shape).
PANEL = (PANEL_WIDTH, PANEL_HEIGHT)
# One displayed frame: the render lab's frame target.
DISPLAY_STEP_MS = read_define(TOOLS.parent / "main/apps/render_lab/render_lab_dynres.h",  # magic: a header path, not a name
                              "RENDER_LAB_FRAME_TARGET_MS")
# Display steps a generated frame looks ahead of the frame it warps: one for
# 1 rendered + 1 generated, two for the second of 1 + 2.
AHEAD = (1, 2)
SAMPLE_EVERY = 20
# Host frame i is drawn after its frame() advanced the clock by one step,
# at (i + 1) steps: the convention dynres_quality.sh reads poses by.
FRAME_POSE_LAG = 1
HOLE_RED = (255, 0, 0)
VIDEO_ZOOM = 2
# A clip's frames at the raster's own size, so a clip stays a docs-sized file.
CLIP_ZOOM = 1
CLIP_FRAMES = 60
MS_PER_SECOND = 1000
# The places --sheet's crops show per frame.
SHEET_CROPS = 2
FILLS = ("row", "previous")
CRACK_ZOOM = 2
CSV_FIELDS = ("scene", "width", "height", "frame", "ahead", "holes_pct", "pinholes_pct",
              "cracks_pct", "crack_luma_one_pixel", "crack_luma_closed", "fill",
              *(field for field, _, _ in render_compare.REFERENCE_SCORES))


def camera_poses(scene_file, camera_name):
    """(lens, poses) of the camera's path, one per display step."""
    scene = load_scene(scene_file)
    camera = next(obj for obj in scene.objects if obj.name == camera_name and "camera" in obj.components)
    lens = camera.components["camera"]
    _, _, sampled_lens, _, rows = sample_camera_rows(*flight_clip(scene, camera), DISPLAY_STEP_MS, *PANEL,
                                                     lens.half_fov_short_tan, lens.near_z)
    return sampled_lens, np.array(rows)


def render_path(renderer, scene_key, camera_name, size, frames, out):
    subprocess.run([str(renderer), "--quarter", "0", "--no-hud", "--scene", scene_key, "--camera", camera_name,
                    "--size", size, "--frames", str(frames), "--dt", str(DISPLAY_STEP_MS), "-o", str(out / "last.bmp"),
                    "--dump", str(out)], check=True, capture_output=True)


def filled(fill, colour, depth, written, previous_colour):
    if fill == "row":
        return warp.fill_row(colour, depth, written)
    return warp.fill_previous(colour, written, previous_colour)


def luma(rgb):
    return rgb.astype(float) @ np.asarray(render_compare.REC709_LUMA)


def cracks(colour, depth, depth_near, lens, pose_from, pose_to, truth, shown):
    """(share %, luma error from the frame before, luma error closed) on the
    pinholes a one-pixel splat leaves: filled from `colour` (the frame before),
    against `shown`, the warp with its cracks closed and the rest so filled.
    Errors are blank with no crack."""
    moved, _, written = warp.warp(colour, depth, depth_near, lens, pose_from, pose_to)
    crack = warp.pinholes(written)
    if not crack.any():
        return 0.0, "", ""
    one_pixel = rgb888_array_of_rgb565(warp.fill_previous(moved, written, colour))
    true_luma = luma(truth)
    return (100.0 * float(crack.mean()), float(np.abs(luma(one_pixel) - true_luma)[crack].mean()),
            float(np.abs(luma(shown) - true_luma)[crack].mean()))


def score(frame_path, lens, poses, frame, ahead):
    """Rows (holes and cracks, fill, stats) for frame `frame` warped `ahead` steps."""
    colour, depth, depth_near = warp.read_dump(frame_path(frame))
    true_rgb = rgb888_array_of_rgb565(warp.read_dump(frame_path(frame + ahead))[0])
    truth = Image.fromarray(true_rgb)
    pose, pose_to = poses[frame + FRAME_POSE_LAG], poses[frame + ahead + FRAME_POSE_LAG]
    moved, moved_depth, written = warp.close_cracks(*warp.warp(colour, depth, depth_near, lens, pose, pose_to))
    shown = rgb888_array_of_rgb565(warp.fill_previous(moved, written, colour))
    holes = (100.0 * float((~written).mean()), 100.0 * float(warp.pinholes(written).mean()),
             *cracks(colour, depth, depth_near, lens, pose, pose_to, true_rgb, shown))
    rows = [(holes, "repeat", render_compare.reference_measure(Image.fromarray(rgb888_array_of_rgb565(colour)), truth))]
    for fill in FILLS:
        out = filled(fill, moved, moved_depth, written, colour)
        rows.append((holes, fill, render_compare.reference_measure(Image.fromarray(rgb888_array_of_rgb565(out)), truth)))
    return rows


def generated(frame_path, lens, poses, frame):
    """(true, generated, warped with holes in red, hole share) for frame
    `frame`, generated from the one before it."""
    colour, depth, depth_near = warp.read_dump(frame_path(frame - 1))
    truth = rgb888_array_of_rgb565(warp.read_dump(frame_path(frame))[0])
    moved, _, written = warp.close_cracks(*warp.warp(colour, depth, depth_near, lens,
                                                     poses[frame - 1 + FRAME_POSE_LAG], poses[frame + FRAME_POSE_LAG]))
    shown = rgb888_array_of_rgb565(warp.fill_previous(moved, written, colour))
    holes = np.where(written[..., None], rgb888_array_of_rgb565(moved), np.array(HOLE_RED, dtype=np.uint8))
    return truth, shown, holes, float((~written).mean())


def write_cracks(frame_path, lens, poses, frame, out):
    """Cracks from the frame before | cracks closed | true, frame `frame`
    generated from the one before, its other holes filled from that frame."""
    colour, depth, depth_near = warp.read_dump(frame_path(frame - 1))
    truth = rgb888_array_of_rgb565(warp.read_dump(frame_path(frame))[0])
    pose_from, pose_to = poses[frame - 1 + FRAME_POSE_LAG], poses[frame + FRAME_POSE_LAG]
    tiles = []
    warped = warp.warp(colour, depth, depth_near, lens, pose_from, pose_to)
    for label, (moved, _, written) in (("cracks from the frame before", warped), ("cracks closed", warp.close_cracks(*warped))):
        tiles.append((label, rgb888_array_of_rgb565(warp.fill_previous(moved, written, colour))))
    tiles.append(("true", truth))
    row = [np.asarray(render_compare.captioned(Image.fromarray(rgb).resize(
        (rgb.shape[1] * CRACK_ZOOM, rgb.shape[0] * CRACK_ZOOM), Image.NEAREST), label)) for label, rgb in tiles]
    Image.fromarray(np.concatenate(row, axis=1)).save(out)


def video_frame(frame_path, lens, poses, frame, zoom=VIDEO_ZOOM):
    """True | generated from the frame before | holes in red."""
    truth, shown, holes, share = generated(frame_path, lens, poses, frame)
    panels = [("true", truth), ("generated", shown), ("holes %.1f%%" % (100.0 * share), holes)]
    tiles = []
    for label, rgb in panels:
        big = Image.fromarray(rgb).resize((rgb.shape[1] * zoom, rgb.shape[0] * zoom), Image.NEAREST)
        tiles.append(np.asarray(render_compare.captioned(big, label)))
    return np.concatenate(tiles, axis=1)


def write_video(frame_path, lens, poses, frames, out):
    video = VideoWriter(str(out), MS_PER_SECOND / DISPLAY_STEP_MS)
    for frame in range(1, frames):  # from the first frame with one before it
        video.add(Image.fromarray(video_frame(frame_path, lens, poses, frame)))
    video.close()


def write_clip(frame_path, lens, poses, frames, out):
    save_animation([video_frame(frame_path, lens, poses, frame, CLIP_ZOOM) for frame in frames], out, DISPLAY_STEP_MS)


def write_sheet(frame_path, lens, poses, frames, out):
    """render_compare's sheet of `frames` (title, frame), true against
    generated, and its crops beside it."""
    rows, entries = [], []
    for title, frame in frames:
        truth, shown, _, _ = generated(frame_path, lens, poses, frame)
        a, b = Image.fromarray(truth), Image.fromarray(shown)
        rows.append((title, a, b))
        entries.append((title, [a, b], render_compare.find_clusters(a, b, None, SHEET_CROPS)))
    render_compare.sheet(rows, None, "true", "generated").save(out)
    render_compare.write_crops(entries, render_compare.crops_path(out), ["true", "generated"])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--renderer", required=True)
    parser.add_argument("--scene", required=True)
    parser.add_argument("--scene-file", required=True)
    parser.add_argument("--camera", required=True)
    parser.add_argument("--size", required=True)
    parser.add_argument("--csv", required=True)
    parser.add_argument("--video")
    parser.add_argument("--still")
    parser.add_argument("--clip")
    parser.add_argument("--sheet")
    parser.add_argument("--cracks")
    parser.add_argument("--work")
    args = parser.parse_args()
    width, height = map(int, args.size.split("x"))
    lens_tan, poses = camera_poses(args.scene_file, args.camera)
    lens = warp.Lens(*PANEL, lens_tan, width, height)
    frames = len(poses) - FRAME_POSE_LAG
    work = pathlib.Path(args.work or tempfile.mkdtemp(prefix="framegen_"))
    work.mkdir(parents=True, exist_ok=True)
    try:
        render_path(args.renderer, args.scene, args.camera, args.size, frames, work)

        def frame_path(index):
            return work / ("%04d.raw" % index)

        gaps = {}
        strays = {}
        cracked = {}
        with open(args.csv, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_FIELDS)
            for frame in range(0, frames - max(AHEAD), SAMPLE_EVERY):
                for ahead in AHEAD:
                    for holes, fill, stats in score(frame_path, lens, poses, frame, ahead):
                        writer.writerow((args.scene, width, height, frame, ahead,
                                         *(share if share == "" else f"{share:.3f}" for share in holes), fill,
                                         *stats.cells(missing="")))
                        if ahead == AHEAD[0]:
                            gaps[frame] = holes[0] - holes[1]
                            cracked[frame] = holes[2]
                        if ahead == AHEAD[0] and fill == "previous":
                            strays[frame] = stats.mean_delta_e
        shown = max(gaps, key=gaps.get) + AHEAD[0]
        if args.still:
            Image.fromarray(video_frame(frame_path, lens, poses, shown)).save(args.still)
        if args.sheet:
            worst = max(strays, key=strays.get) + AHEAD[0]
            write_sheet(frame_path, lens, poses, (("most holes", shown), ("most error", worst)), args.sheet)
        if args.cracks:
            write_cracks(frame_path, lens, poses, max(cracked, key=cracked.get) + AHEAD[0], args.cracks)
        if args.clip:
            first = min(max(shown - CLIP_FRAMES // 2, 1), frames - CLIP_FRAMES)
            write_clip(frame_path, lens, poses, range(first, first + CLIP_FRAMES), args.clip)
        if args.video:
            write_video(frame_path, lens, poses, frames, args.video)
    finally:
        if not args.work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()

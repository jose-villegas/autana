"""What the doc-figure producers share: a C probe built against the engine's libraries, a scene viewer run,
and the one way to write a PNG or an animation, a WebP.

    python launcher/tools/docs/figures.py clip AVI... OUT --fps 15 [--rate R] [--first N] [--end N] [--seconds S]
        [--quarter Q] [--crop-box LEFT TOP RIGHT BOTTOM] [--pixels N] [--cut N FIRST END]... [--fade N]...
    python launcher/tools/docs/figures.py png PICTURE PNG [--quarter Q]
"""
import argparse
import bisect
import colorsys
import fractions
import io
import itertools
import json
import os
import pathlib
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageSequence

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools"))
from build.packages import include_roots  # noqa: E402
from docs.probe_standard import PROBE_STANDARD  # noqa: E402
from docs.producer import DEPENDS_FOLDER  # noqa: E402
from render.check_avi import read_video  # noqa: E402
from render.colour_maths import oklab_from_linear, srgb_decode  # noqa: E402

# Every probe links the packages whole, as a library: a package function an engine source starts
# calling never leaves a probe with an undefined reference.
PROBE_SUPPORT = tuple(sorted((ROOT / "launcher/packages").glob("*/src/**/*.c")))


def build_probe(cc, sources, directory, engine=None):
    """Build a probe with its optional engine sources and flags."""
    binary = pathlib.Path(directory) / "probe"
    flags = [f"-std={PROBE_STANDARD}", *(flag for root in include_roots() for flag in ("-I", str(root)))]
    if engine:
        flags.extend(engine.FLAGS)
        sources = (*sources, *engine.SOURCES)
    sources = list(dict.fromkeys(str(pathlib.Path(source).resolve()) for source in (*sources, *PROBE_SUPPORT)))
    if os.environ.get(DEPENDS_FOLDER):
        for source in sources:
            listing = tempfile.NamedTemporaryFile(suffix=".d", dir=os.environ[DEPENDS_FOLDER], delete=False).name
            subprocess.run([cc, *flags, "-MM", "-MF", listing, source], check=True)
    subprocess.run([cc, *flags, "-O1", *sources, "-lm", "-o", str(binary)], check=True)
    return binary


def probe_json(binary, *arguments):
    """Run a built probe; its JSON is every number a figure shows."""
    out = subprocess.run([str(binary), *map(str, arguments)], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def run_probe(cc, sources, *arguments):
    """Build and run a probe once."""
    with tempfile.TemporaryDirectory() as work:
        return probe_json(build_probe(cc, sources, work), *arguments)


def probe_into_folder(description, sources, *arguments):
    """A producer's --cc CC --out DIR: makes DIR and runs the probe; returns (its JSON, DIR)."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--cc", required=True)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    return run_probe(args.cc, sources, *arguments), args.out


SCENE_VIEWER = ROOT / "launcher/tools/render/scene_viewer.sh"
# The variable a host renderer reads its asset folder from (launcher/main/asset/asset_store.h).
ASSET_DIR_ENV = "AUTANA_ASSET_DIR"  # magic: the C side names it in a header Python cannot include


def render_scene(scene, *flags, log):
    """Run the scene viewer on `scene` with `flags`; its stdout and stderr go to `log`, whose text is returned."""
    with open(log, "w") as handle:
        subprocess.run(["sh", str(SCENE_VIEWER), str(scene), *map(str, flags)], check=True, stdout=handle,
                       stderr=subprocess.STDOUT)
    return pathlib.Path(log).read_text(encoding="utf-8", errors="replace")


def save_png(picture, out):
    """Write `picture`, a Pillow image or a file Pillow opens (a BMP, say), as a PNG with no metadata, so an
    unchanged picture always gives the same bytes."""
    image = picture.copy() if isinstance(picture, Image.Image) else Image.open(picture)
    image.load()
    image.info = {}
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out, format="PNG", optimize=True)


def oklab(colours):
    """sRGB colours, (n, 3) uint8, in OKLab, where distance follows how different two colours look."""
    return oklab_from_linear(srgb_decode(np.asarray(colours, np.float64) / 255))


def rgb(name):
    """A "#rrggbb" colour as (r, g, b)."""
    return tuple(int(name[at:at + 2], 16) for at in (1, 3, 5))


GOLDEN_ANGLE = 0.381966
INDEX_SATURATION = 0.75
INDEX_VALUE = 0.95
BYTE_CHANNEL_MAX = (1 << 8) - 1


def index_hue(index, stride=GOLDEN_ANGLE, saturation=INDEX_SATURATION, value=INDEX_VALUE, *, byte=False):
    """An index's RGB at a fixed stride around the hue wheel, in unit or byte channels."""
    colour = colorsys.hsv_to_rgb((index * stride) % 1.0, saturation, value)
    return tuple(int(BYTE_CHANNEL_MAX * channel) for channel in colour) if byte else colour


def frame_delays(count, frame_ms):
    """`count` frame delays in whole ms, as a WebP stores them, each frame starting at the ms nearest its
    time, so the animation plays `count * frame_ms` long."""
    starts = [int(index * frame_ms + 0.5) for index in range(count + 1)]
    return [after - before for before, after in zip(starts, starts[1:])]


def checked_delays(count, frame_ms, delays):
    """`delays`, or `count` of `frame_ms` where none are given; exactly one of the two must be."""
    if (frame_ms is None) == (delays is None):
        raise ValueError("an animation takes frame_ms or delays, not both or neither")
    delays = frame_delays(count, frame_ms) if delays is None else list(delays)
    if len(delays) != count:
        raise ValueError(f"{len(delays)} delays for {count} frames")
    return delays


def rgb_pixels(frames):
    """Pillow images or (h, w, 3) arrays, all of one size, as one (n, h, w, 3) array."""
    return np.stack([np.asarray(frame.convert("RGB") if isinstance(frame, Image.Image) else frame)
                     for frame in frames])


# The lowest quality, in steps of 5, at which every frame of the Bistro flight, the busiest clip, is within
# JUST_NOTICEABLE. The slowest method takes many times longer for a few percent.
WEBP_QUALITY = 80
WEBP_METHOD = 4
# The OKLab distance CSS Color 4 takes as just noticeable.
JUST_NOTICEABLE = 0.02
# Lossy smears single-pixel colour (a dither), which a frame's mean distance hides, so it must save this much.
LOSSY_SHARE = 0.5


def webp_bytes(images, delays, **mode):
    """A looping WebP of Pillow images; the same images give the same bytes."""
    out = io.BytesIO()
    images[0].save(out, format="WEBP", save_all=True, append_images=images[1:], loop=0, duration=delays,
                   method=WEBP_METHOD, quality=WEBP_QUALITY, **mode)
    return out.getvalue()


def worst_frame_distance(pixels, delays, source):
    """The largest mean OKLab distance of a frame of `pixels` from what the animation `source` shows at its
    start: an encoder may merge frames, so they pair by time."""
    ends = list(itertools.accumulate(animation_delays(source)))
    worst = 0.0
    with Image.open(source) as animation:
        for frame, start in zip(pixels, itertools.accumulate(delays, initial=0)):
            animation.seek(min(bisect.bisect_right(ends, start), len(ends) - 1))
            shown = np.asarray(animation.convert("RGB"))
            apart = oklab(frame.reshape(-1, 3)) - oklab(shown.reshape(-1, 3))
            worst = max(worst, float(np.sqrt((apart ** 2).sum(1)).mean()))
    return worst


def save_animation(frames, out, frame_ms=None, *, delays=None, lossless=False):
    """Write a looping WebP of `frames` (Pillow images or (h, w, 3) arrays of one size), each shown `frame_ms`,
    or each its own of `delays`, whole ms; give exactly one. It is lossless, or lossy where that takes at most
    LOSSY_SHARE of the bytes and no frame's mean distance from its source is noticeable; `lossless` rules lossy
    out, for drawn lines and text."""
    out = pathlib.Path(out)
    if out.suffix != ".webp":
        raise ValueError(f"an animation is a .webp, not {out}")
    pixels = rgb_pixels(frames)
    delays = checked_delays(len(pixels), frame_ms, delays)
    images = [Image.fromarray(frame) for frame in pixels]
    data = webp_bytes(images, delays, lossless=True)
    if not lossless:
        lossy = webp_bytes(images, delays)
        if (len(lossy) <= LOSSY_SHARE * len(data)
                and worst_frame_distance(pixels, delays, io.BytesIO(lossy)) <= JUST_NOTICEABLE):
            data = lossy
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


def animation_delays(source):
    """The per-frame delays in ms of the animation `source` (a path or a file); 0 where a frame has none."""
    delays = []
    with Image.open(source) as animation:
        for frame in ImageSequence.Iterator(animation):
            frame.load()  # a WebP frame's delay is known once it is decoded
            delays.append(frame.info.get("duration", 0))
    return delays


def shrink_animation(source, out, width, min_frame_ms):
    """A copy of the animation `source` (a path or a file) at most `width` wide and as long as it: while a kept
    frame is shown less than `min_frame_ms`, the next is dropped and its delay added to it, and a last
    frame shorter than that is folded into the one before. A copy links to its source, so it is lossy at any
    distance: lossless takes several times the time and, for most, the size."""
    frames, delays = [], []
    with Image.open(source) as animation:
        for frame in ImageSequence.Iterator(animation):
            frame.load()
            if delays and delays[-1] < min_frame_ms:
                delays[-1] += frame.info.get("duration", 0)
                continue
            picture = frame.convert("RGB")
            if picture.width > width:
                height = max(1, round(picture.height * width / picture.width))
                picture = picture.resize((width, height), Image.Resampling.LANCZOS)
            frames.append(picture)
            delays.append(frame.info.get("duration", 0))
    if len(frames) > 1 and delays[-1] < min_frame_ms:
        frames.pop()
        delays[-2] += delays[-1]
        delays.pop()
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(webp_bytes(frames, delays))


def clip(frames, rate, fps, *, first=0, end=None, seconds=None):
    """The frames an animation at `fps` shows of `frames` taken at `rate`: frames `first` up to `end`, at most
    `seconds` of them. As ffmpeg's fps filter does, each frame lands on the shown frame nearest its time, and
    each shown frame is the last one landed on it or before."""
    frames = list(frames)[first:end]
    if seconds is not None:
        frames = frames[:max(1, int(seconds * rate + 0.5))]
    landed = [int(index * fps / rate + 0.5) for index in range(len(frames))]
    count = max(1, int(len(frames) * fps / rate + 0.5))
    return [frames[bisect.bisect_right(landed, tick) - 1] for tick in range(count)]


def rendered_pixels(frame, side):
    """One pixel of each `side` x `side` block of `frame`, which the renderer drew as one. A frame with a mixed
    block (a HUD, a filtered upscale) holds more than that and is refused."""
    picked = frame[::side, ::side]
    if not np.array_equal(picked.repeat(side, 0).repeat(side, 1), frame):
        raise ValueError(f"the frame is not whole {side}x{side} blocks")
    return picked.copy()  # a view would keep every full frame of a long render in memory


FADE_MS = 300  # down to black, and again up from it


def join(parts, fps, fades=()):
    """The frames of `parts` one after another. After each part numbered from 1 in `fades`, the picture goes down
    to black and the next part comes up from it; after the last part, that is the first on the loop."""
    parts = [list(part) for part in parts]
    count = max(1, round(FADE_MS * fps / 1000))
    for number in fades:
        if not 1 <= number <= len(parts):
            raise ValueError(f"no part {number} to fade after, of {len(parts)}")
        before, after = parts[number - 1], parts[number % len(parts)]
        for step in range(min(count, len(before), len(after))):
            level = step / count
            before[-1 - step] = (before[-1 - step] * level).astype(np.uint8)
            after[step] = (after[step] * level).astype(np.uint8)
    return [frame for part in parts for frame in part]


def animation_from_avis(avis, out, fps, *, rate=None, first=0, end=None, seconds=None, quarter=0, crop=None,
                        pixels=1, cuts=None, fades=()):
    """Host renders' AVIs, joined, as one doc animation at `fps`. Each is cut, turned `quarter` quarters
    counterclockwise and cropped alike; `rate` replaces its own frame rate, so rate == fps shows every frame
    once. `cuts` gives the part numbered from 1 its own (first, end), `pixels` above 1 keeps the rendered pixels
    only (rendered_pixels), and `fades` is join's."""
    cuts = dict(cuts or {})
    if not set(cuts) <= set(range(1, len(avis) + 1)):
        raise ValueError(f"no part to cut among {sorted(cuts)}, of {len(avis)}")
    parts = []
    for number, avi in enumerate(avis, 1):
        begin, stop = cuts.get(number, (first, end))
        source_rate, frames = read_video(avi)
        if pixels > 1:
            frames = (rendered_pixels(frame, pixels) for frame in frames)
        shown = clip(frames, rate or source_rate, fps, first=begin, end=stop, seconds=seconds)
        shown = [np.rot90(frame, quarter) for frame in shown]
        if crop:
            left, top, right, bottom = crop
            shown = [frame[top:bottom, left:right] for frame in shown]
        parts.append(shown)
    save_animation(join(parts, fps, fades), out, 1000 / fps)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write a doc animation from host renders' AVIs, or a doc PNG.")
    commands = parser.add_subparsers(dest="command", required=True)
    moving = commands.add_parser("clip", help="AVIs, one after another, to a looping .webp")
    moving.add_argument("avis", type=pathlib.Path, nargs="+", metavar="avi")
    moving.add_argument("out", type=pathlib.Path)
    moving.add_argument("--fps", type=fractions.Fraction, required=True, help="the frame rate, e.g. 15 or 25/2")
    moving.add_argument("--rate", type=fractions.Fraction, help="each AVI's frame rate instead of its own")
    moving.add_argument("--first", type=int, default=0, help="the first frame shown of each AVI")
    moving.add_argument("--end", type=int, help="the frame after the last one shown of each AVI")
    moving.add_argument("--seconds", type=float, help="show at most this much of each AVI")
    moving.add_argument("--quarter", type=int, default=0, help="quarter turns counterclockwise")
    moving.add_argument("--crop-box", nargs=4, type=int, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="crop after rotation")
    moving.add_argument("--pixels", type=int, default=1, metavar="N",
                        help="write one pixel for each NxN block the renderer drew as one")
    moving.add_argument("--cut", type=int, nargs=3, action="append", default=[], metavar=("N", "FIRST", "END"),
                        help="show frames FIRST up to END of the Nth AVI, instead of --first and --end; repeatable")
    moving.add_argument("--fade", type=int, action="append", default=[], metavar="N",
                        help="go through black after the Nth AVI, the last one's into the loop; repeatable")
    png = commands.add_parser("png", help="any picture Pillow opens to a PNG with no metadata")
    png.add_argument("picture", type=pathlib.Path)
    png.add_argument("png", type=pathlib.Path)
    png.add_argument("--quarter", type=int, default=0, help="quarter turns counterclockwise")
    args = parser.parse_args(argv)
    if args.command == "png":
        save_png(Image.open(args.picture).rotate(90 * args.quarter, expand=True), args.png)
    else:
        animation_from_avis(args.avis, args.out, args.fps, rate=args.rate, first=args.first, end=args.end,
                            seconds=args.seconds, quarter=args.quarter, crop=args.crop_box, pixels=args.pixels,
                            cuts={number: cut for number, *cut in args.cut}, fades=args.fade)


if __name__ == "__main__":
    main()

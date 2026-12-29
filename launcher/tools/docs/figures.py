"""What the doc-figure producers share: a C probe built against the engine's libraries, a scene viewer run,
and the one way to write a PNG or an animation, a GIF or a WebP by its name.

    python launcher/tools/docs/figures.py clip AVI... OUT --fps 15 [--rate R] [--first N] [--end N] [--seconds S]
        [--quarter Q] [--crop-box LEFT TOP RIGHT BOTTOM] [--pixels N] [--cut N FIRST END]... [--fade N]...
    python launcher/tools/docs/figures.py png PICTURE PNG [--quarter Q]
"""
import argparse
import bisect
import colorsys
import fractions
import functools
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


# Every doc GIF is drawn from one palette, so a colour has the same index in all of them: white, black and
# the plot_style theme, then GIF_FITTED, k-means centres in OKLab fitted once to the doc GIFs.
GIF_COLOURS = 256
GIF_FITTED = (
    "#c4d8f1", "#b3bca8", "#946984", "#b9a387", "#fdfdfc", "#292418", "#f3fde3", "#1c0401",
    "#7ba284", "#f9fbfc", "#ff00e7", "#c8c9ca", "#423c31", "#ac714b", "#443225", "#998c70",
    "#adaead", "#292c39", "#181a0c", "#031f4b", "#030303", "#101008", "#8cd4ff", "#c3c3c3",
    "#bae6d6", "#6a6a6a", "#101010", "#fef9f7", "#31799c", "#462b19", "#f9dde8", "#7d7b7b",
    "#312c21", "#453927", "#313431", "#f8e1b8", "#1d1f0d", "#312821", "#a5ae8c", "#464c57",
    "#112030", "#000800", "#110c08", "#d89360", "#636584", "#101829", "#0d1200", "#80867a",
    "#061e00", "#cc895a", "#1e5917", "#0b2302", "#605f5d", "#fefdfd", "#9cbace", "#21170c",
    "#8a8a89", "#7b6d5a", "#ececeb", "#83887f", "#fdfdfd", "#181c21", "#bcc4b0", "#181810",
    "#5b5548", "#404040", "#c27748", "#383426", "#fdfcfc", "#282828", "#292421", "#181818",
    "#9a6847", "#41422a", "#00dbff", "#89b1e2", "#310502", "#62412c", "#fb0025", "#dad9d8",
    "#212018", "#e5e3f2", "#714628", "#aab39e", "#e9e8e6", "#b0cbda", "#861310", "#1f490e",
    "#b977b1", "#f4c2d0", "#5496e0", "#390a03", "#080808", "#deff8c", "#b6b5b5", "#7b6984",
    "#39cb52", "#12356b", "#292e2d", "#5a5b5a", "#474139", "#244c6d", "#aed8b9", "#4c4635",
    "#cedce8", "#393831", "#15417a", "#73a2bd", "#061800", "#28290e", "#c2e5fc", "#171412",
    "#322217", "#222121", "#617070", "#f4d832", "#fe7b00", "#423831", "#390400", "#5403fb",
    "#1d170f", "#232110", "#290400", "#211c10", "#4b4b44", "#9cc3e7", "#01ffef", "#2c1704",
    "#322f29", "#a72508", "#d8bffd", "#905b3a", "#795034", "#5a86a5", "#847584", "#6f7885",
    "#484848", "#c6c7c6", "#393431", "#f59f9e", "#585041", "#080800", "#140000", "#393429",
    "#253b5f", "#828284", "#f4f4f4", "#ced6de", "#f5c48e", "#4a3421", "#efff00", "#000400",
    "#7b8684", "#636163", "#260b02", "#636664", "#cab190", "#70f6a0", "#181c18", "#18556b",
    "#112c07", "#4c5667", "#e5e5e5", "#345c43", "#2c1007", "#5d4d2b", "#0021ff", "#847456",
    "#ff008c", "#e78cff", "#f8f8f8", "#6b6355", "#8b00ff", "#394552", "#10140d", "#a79a82",
    "#ff5101", "#847d84", "#c300ff", "#e8e9e9", "#040000", "#0e151c", "#18140c", "#e7a66b",
    "#23483d", "#112c57", "#acb6a1", "#dfeaf8", "#d4d3cf", "#180c07", "#635b45", "#f0f0f0",
    "#737173", "#7b9284", "#959593", "#b04fd4", "#322818", "#292018", "#6f654d", "#edfebf",
    "#fce9e1", "#535351", "#4a8ead", "#f8ecc7", "#bcfebc", "#dbfced", "#a0a0a0", "#392a1d",
    "#b97d54", "#4b9531", "#221b17", "#080c08", "#480a03", "#737573", "#1a2606", "#cdcdcd",
    "#5e6068", "#fcfcfc", "#91816a", "#bdbebe", "#0061ff", "#3efd53", "#6e160e", "#c1fef2",
    "#5a0f04", "#393827", "#393021", "#3a393c", "#154a91", "#28baea", "#fe0900", "#4c4331",
    "#321c08", "#f1f1f1", "#3c537a", "#5a92ad", "#171407", "#e0e0df", "#5a3824",
)
NEAREST_CHUNK = 8192  # colours compared against a table at once


def packed_colours(pixels):
    """One integer per RGB pixel of a (..., 3) array."""
    pixels = np.asarray(pixels, np.int64)
    return pixels[..., 0] << 16 | pixels[..., 1] << 8 | pixels[..., 2]


def unpacked_colours(keys):
    """The (n, 3) uint8 colours of packed_colours keys."""
    return np.stack([keys >> 16, keys >> 8 & 255, keys & 255], -1).astype(np.uint8)


def oklab(colours):
    """sRGB colours, (n, 3) uint8, in OKLab, where distance follows how different two colours look."""
    return oklab_from_linear(srgb_decode(np.asarray(colours, np.float64) / 255))


def nearest(points, table):
    """For each point, the index of the nearest row of `table`."""
    return np.concatenate([((part[:, None, :] - table[None]) ** 2).sum(2).argmin(1)
                           for part in np.array_split(points, max(1, -(-len(points) // NEAREST_CHUNK)))])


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


@functools.cache
def gif_palette():
    """The GIF palette as (GIF_COLOURS, 3) sRGB and as OKLab."""
    from docs import plot_style  # plot_style imports this module
    theme = ("#ffffff", "#000000", plot_style.INK, plot_style.MUTED, plot_style.FAINT, *plot_style.SLOTS,
             plot_style.DARK_BACKGROUND, plot_style.DARK_INK, plot_style.DARK_MUTED, plot_style.DARK_FAINT)
    names = (*dict.fromkeys(theme), *GIF_FITTED)
    if len(names) != GIF_COLOURS:
        raise ValueError(f"the theme and GIF_FITTED make {len(names)} colours, not {GIF_COLOURS}")
    colours = np.array([rgb(name) for name in names], np.uint8)
    return colours, oklab(colours)


GIF_TICK_MS = 10  # a GIF stores its delays in centiseconds
WEBP_TICK_MS = 1


def frame_delays(count, frame_ms, tick_ms=GIF_TICK_MS):
    """`count` frame delays in ms, whole ticks as the format stores them, each frame starting at the
    tick nearest its time, so the animation plays `count * frame_ms` long."""
    starts = [int(index * frame_ms / tick_ms + 0.5) * tick_ms for index in range(count + 1)]
    return [after - before for before, after in zip(starts, starts[1:])]


def checked_delays(count, frame_ms, delays, tick_ms):
    """`delays`, or `count` of `frame_ms` where none are given; exactly one of the two must be."""
    if (frame_ms is None) == (delays is None):
        raise ValueError("an animation takes frame_ms or delays, not both or neither")
    delays = frame_delays(count, frame_ms, tick_ms) if delays is None else list(delays)
    if len(delays) != count:
        raise ValueError(f"{len(delays)} delays for {count} frames")
    return delays


def rgb_pixels(frames):
    """Pillow images or (h, w, 3) arrays, all of one size, as one (n, h, w, 3) array."""
    return np.stack([np.asarray(frame.convert("RGB") if isinstance(frame, Image.Image) else frame)
                     for frame in frames])


def save_gif(frames, out, frame_ms=None, *, delays=None):
    """Write a looping GIF of `frames` (Pillow images or (h, w, 3) arrays of one size), each shown `frame_ms`,
    or each its own of `delays` (ms in whole centiseconds, as a GIF stores them); give exactly one.
    Every pixel takes the gif_palette colour nearest it in OKLab, without dithering."""
    pixels = rgb_pixels(frames)
    delays = checked_delays(len(pixels), frame_ms, delays, GIF_TICK_MS)
    colours, lab = gif_palette()
    keys = packed_colours(pixels)
    unique, inverse = np.unique(keys, return_inverse=True)
    planes = nearest(oklab(unpacked_colours(unique)), lab)[inverse].reshape(keys.shape).astype(np.uint8)
    images = []
    for plane in planes:
        image = Image.fromarray(plane, "P")
        image.putpalette(colours.tobytes())
        images.append(image)
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(out, save_all=True, append_images=images[1:], loop=0, duration=delays, optimize=False)


# The lowest quality, in steps of 5, at which every frame of the Bistro flight, the busiest clip, is within
# JUST_NOTICEABLE. The slowest method takes many times longer for a few percent.
WEBP_QUALITY = 80
WEBP_METHOD = 4
# The OKLab distance CSS Color 4 takes as just noticeable.
JUST_NOTICEABLE = 0.02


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


def save_webp(frames, out, frame_ms=None, *, delays=None, lossless=False):
    """Write a looping WebP of `frames`, timed as save_gif's but in whole ms. It is lossless, or lossy where
    that is smaller and no frame's mean distance from its source is noticeable; `lossless` rules lossy out."""
    pixels = rgb_pixels(frames)
    delays = checked_delays(len(pixels), frame_ms, delays, WEBP_TICK_MS)
    images = [Image.fromarray(frame) for frame in pixels]
    data = webp_bytes(images, delays, lossless=True)
    if not lossless:
        lossy = webp_bytes(images, delays)
        if len(lossy) < len(data) and worst_frame_distance(pixels, delays, io.BytesIO(lossy)) <= JUST_NOTICEABLE:
            data = lossy
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


def save_animation(frames, out, frame_ms=None, *, delays=None, lossless=False):
    """Write a looping animation of `frames`, a GIF (save_gif) or a WebP (save_webp) by `out`'s suffix. Ask for
    `lossless` where the picture is drawn lines and text; a GIF has one way of storing colours."""
    suffix = pathlib.Path(out).suffix
    if suffix == ".gif":
        save_gif(frames, out, frame_ms, delays=delays)
    elif suffix == ".webp":
        save_webp(frames, out, frame_ms, delays=delays, lossless=lossless)
    else:
        raise ValueError(f"an animation is a .gif or a .webp, not {out}")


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
    frame shorter than that is folded into the one before."""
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
    save_animation(frames, out, delays=delays)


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
    moving = commands.add_parser("clip", help="AVIs, one after another, to a looping .gif or .webp")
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

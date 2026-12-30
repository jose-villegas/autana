"""What a frame costs on the board with one thing changed: Flattening.md's plot and Texture-Mapping.md's block from
docs/render/data/<pair>-board.log, each two runs of either arm, alternating, on one board.

    python launcher/demo/board_pairs.py [--check]    the block
    python launcher/demo/board_pairs.py --out DIR    the plot

board_pairs.sh makes a capture. A run is an `arm: NAME` line, its board and build, then `dynres_steps:` lines
(suite_render_lab_frame_profile.c) of the camera path's frames in order at the half size, each frame as
whole:draw:upscale:triangles with the times in microseconds.
"""
import argparse
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "launcher/tools/render"))
sys.path.insert(0, str(ROOT / "launcher/tools/r3d"))
sys.path.insert(0, str(ROOT / "launcher/tools"))
sys.path.insert(0, str(ROOT / "launcher/demo/bistro"))
from docs.producer import Producer  # noqa: E402
from dynres_replay import LINE, US_PER_MS, whole  # noqa: E402
from flattening_figures import SPOTS, VIEW_SECONDS, VIEW_STILL  # noqa: E402
from generated_blocks import replace_block  # noqa: E402

PRODUCER = Producer(area="render", needs=("host",), run=("--out", "{out}"), outputs=("flattening-board.png",),
                    reads=("docs/render/data/flattening-board.log",))
PLOT, PLOT_SIZE = "flattening-board.png", (8.0, 2.6)  # inches
TICKS = 5
FLATTENING, LIGHT_DITHER = (ROOT / f"docs/render/data/{pair}-board.log" for pair in ("flattening", "light-dither"))
PAGE = ROOT / "docs/render/frame/Texture-Mapping.md"
COMMAND = "python launcher/demo/board_pairs.py --check"
ARM = "arm: "
RUNS = 2
SCENES = {"bistro-textures": "Bistro's street", "sponza-textures": "Sponza's atrium"}
MS_PER_S = 1000


def read(text, arms):
    """{arm: [{scene: [(milliseconds, triangles) of each frame]} of each run]}, the arms in the order of `arms`."""
    runs, order = {arm: [] for arm in arms}, []
    for line in text.splitlines():
        if line.startswith(ARM):
            order.append(line.removeprefix(ARM))
            runs[order[-1]].append({})
        elif "dynres_steps:" in line:
            if not whole(line):
                raise ValueError(f"a broken line in run {len(order)}: {line[:80]}")
            found = LINE.search(line)
            frames = runs[order[-1]][-1].setdefault(found[1], [])
            if int(found[6]) == 0:
                frames.clear()  # the harness ran the test again to check its heap: either flight serves
            if int(found[6]) != len(frames):
                raise ValueError(f"run {len(order)} of {found[1]} misses frames before {found[6]}")
            values = (field.split(":") for field in found[8].split())
            frames.extend((int(us) / US_PER_MS, int(triangles)) for us, _, _, triangles in values)
    if order != list(arms) * RUNS:
        raise ValueError(f"the runs are {order}, not {list(arms) * RUNS}")
    if len({tuple((scene, len(frames)) for scene, frames in run.items()) for arm in runs.values() for run in arm}) != 1:
        raise ValueError("the runs hold different frames")
    return runs


def light_dither(text):
    """A frame of each scene's flight with the light dither on and off, and how far two runs of one setting are apart."""
    runs = read(text, ("on", "off"))
    said = []
    for scene, title in SCENES.items():
        on, off = ([statistics.fmean(ms for ms, _ in run[scene]) for run in runs[arm]] for arm in ("on", "off"))
        apart = max(max(arm) - min(arm) for arm in (on, off))
        said.append(f"{title}: {statistics.fmean(on) * US_PER_MS:,.0f} us a frame on, "
                    f"{statistics.fmean(off) * US_PER_MS:,.0f} us off; "
                    f"two runs of one setting are up to {apart * US_PER_MS:,.0f} us apart.")
    return "\n".join(said)


def held_views(text):
    """{view: {arm: (triangles, milliseconds a frame)}} of Bistro's street held still, without the three settings and
    with them."""
    runs = read(text, ("without", "with"))
    (scene,) = runs["with"][0]
    step = int(LINE.search(text)[5]) / MS_PER_S

    def held(arm, index):
        first, last = (round((index * VIEW_SECONDS + t) / step) for t in VIEW_STILL)
        frames = [frame for run in runs[arm] for frame in run[scene][first - 1:last]]
        (triangles,) = {count for _, count in frames}
        return triangles, statistics.fmean(ms for ms, _ in frames)

    return {view: {arm: held(arm, index) for arm in runs} for index, view in enumerate(SPOTS)}


def draw_flattening(views, path):
    """A bar for each view and arm: the triangles of the clusters it keeps, and its frame."""
    from docs.plot_style import SLOTS, save, stacked_barh, style_axes, subplots

    figure, axes = subplots(1, 2, PLOT_SIZE)
    bars = [(view, arm, value) for view, arms in views.items() for arm, value in arms.items()]
    colours = dict(zip(("without", "with"), SLOTS))
    for axis, index, title, form in zip(axes, (0, 1), ("Triangles in the clusters kept", "Milliseconds a frame"), ("{:,}", "{:.1f}")):
        stacked_barh(axis, [(f"{view}, {arm}", [(arm, value[index])]) for view, arm, value in bars], colours,
                     [form.format(value[index]) for *_, value in bars])
        style_axes(axis, title)
        axis.locator_params(axis="x", nbins=TICKS)
    axes[1].tick_params(labelleft=False)
    save(figure, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    made = parser.add_mutually_exclusive_group()
    made.add_argument("--check", action="store_true", help="fail when Texture-Mapping.md differs from its capture")
    made.add_argument("--out", type=pathlib.Path, help="draw Flattening.md's plot into this folder instead")
    args = parser.parse_args(argv)
    if args.out:
        draw_flattening(held_views(FLATTENING.read_text(encoding="utf-8")), args.out / PLOT)
        return 0
    body = light_dither(LIGHT_DITHER.read_text(encoding="utf-8"))
    if replace_block(PAGE, "light-dither-board", body, args.check, COMMAND) and args.check:
        print(f"{PAGE.name}: not what the capture says; run python launcher/demo/board_pairs.py")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

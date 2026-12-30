"""What a frame costs on the board with one thing changed: the blocks Flattening.md and Texture-Mapping.md take from
docs/render/data/<pair>-board.log, each two runs of either arm, alternating, on one board.

    python launcher/demo/board_pairs.py [--check]

board_pairs.sh makes a capture: an `arm: NAME` line before each run, then its `dynres_steps:` lines
(suite_render_lab_frame_profile.c), a frame of the camera path each at the half size.
"""
import argparse
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "launcher/demo/bistro"), str(ROOT / "launcher/tools"), str(ROOT / "launcher/tools/r3d"),
                str(ROOT / "launcher/tools/render")]
from doc_tables import markdown  # noqa: E402
from dynres_replay import LINE, US_PER_MS, whole  # noqa: E402
from flattening_figures import SPOTS, VIEW_SECONDS, VIEW_STILL  # noqa: E402
from generated_blocks import replace_block  # noqa: E402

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
    """What turning the light dither off changes, beside how far two runs of one setting are apart."""
    runs = read(text, ("on", "off"))
    said = []
    for scene, title in SCENES.items():
        on, off = ([statistics.fmean(ms for ms, _ in run[scene]) for run in runs[arm]] for arm in ("on", "off"))
        change, apart = statistics.fmean(off) - statistics.fmean(on), max(max(arm) - min(arm) for arm in (on, off))
        said.append(f"- **{title}:** {statistics.fmean(on):.1f} ms a frame with it on. Off, "
                    + ("the change is smaller than two runs of one setting are apart" if abs(change) <= apart
                       else f"{abs(change):.2f} ms {'more' if change > 0 else 'less'}")
                    + f" ({apart:.2f} ms).")
    return "\n".join(said)


def flattening(text):
    """Each held view's triangles and frame, without the three settings and with them."""
    runs = read(text, ("without", "with"))
    (scene,) = runs["with"][0]
    step = int(LINE.search(text)[5]) / MS_PER_S

    def held(arm, index):
        first, last = (round((index * VIEW_SECONDS + t) / step) for t in VIEW_STILL)
        frames = [frame for run in runs[arm] for frame in run[scene][first - 1:last]]
        (triangles,) = {count for _, count in frames}
        return triangles, statistics.fmean(ms for ms, _ in frames)

    rows = []
    for index, view in enumerate(SPOTS):
        (more, slow), (fewer, fast) = held("without", index), held("with", index)
        rows.append((view.capitalize(), f"{more:,}", f"{fewer:,}", f"{slow:.1f}", f"{fast:.1f}"))
    return markdown(["View", "Triangles without", "Triangles with", "Frame without, ms", "Frame with, ms"], rows)


BLOCKS = (("flattening", flattening, "docs/render/offline/Flattening.md"),
          ("light-dither", light_dither, "docs/render/frame/Texture-Mapping.md"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when a page differs from its capture")
    args = parser.parse_args(argv)
    stale = []
    for name, body, page in BLOCKS:
        text = (ROOT / f"docs/render/data/{name}-board.log").read_text(encoding="utf-8")
        if replace_block(ROOT / page, f"{name}-board", body(text), args.check, COMMAND):
            stale.append(page)
    if args.check and stale:
        print(f"{', '.join(stale)}: not what the capture says; run python launcher/demo/board_pairs.py")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

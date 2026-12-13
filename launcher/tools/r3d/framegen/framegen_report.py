"""The tables and figures of docs/render/frame/Frame-Generation.md.

From framegen_score.py's CSVs: per scene, render size and look-ahead, the
holes the warp leaves and the reference scorer's numbers for the warp (each
hole fill) against repeating the last frame, the cracks a one-pixel splat
leaves and the error on them, and one scene's frames along its
path. From the board captures (the render lab's framegen_perf and
framegen_modes suites): what a generated frame costs, where the warp's time
goes, and each scene played in every mode.

    framegen_report.py --tables DIR --path-plot PNG --plot-scene KEY --plot-size WxH
        --board LOG [--board LOG ...] CSV [CSV ...]

Needs matplotlib, Pillow and numpy (tools/r3d/requirements.txt).
"""
import argparse
import collections
import csv
import pathlib
import re
import sys

import numpy as np

TOOLS = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from docs.plot_style import FIGURE_SIZE, SLOTS, figure, save_themed_plot  # noqa: E402
from r3d.framegen.framegen_score import DISPLAY_STEP_MS  # noqa: E402
from render.reference_scores import REFERENCE_MEAN_SCORES  # noqa: E402

# The worst frames are the ones a viewer sees; the mean hides them.
WORST_PERCENTILE = 95
US_PER_MS = 1000
MS_PER_SECOND = 1000
# A board line: its kind, the scene, an optional size, then name=value fields (a/b is mean/worst).
BOARD_LINE = re.compile(r"(?P<kind>framegen|framegen_profile|framegen_modes): (?P<scene>\S+)"
                        r"(?: (?P<size>\d+x\d+))? (?P<fields>\S+=.*)$")


def read_rows(paths):
    rows = []
    for path in paths:
        with open(path, newline="") as f:
            rows.extend(csv.DictReader(f))
    return rows


def grouped(rows):
    """{(scene, size, ahead): {fill: [rows]}} in the order first seen."""
    groups = collections.OrderedDict()
    for row in rows:
        key = (row["scene"], "%sx%s" % (row["width"], row["height"]), int(row["ahead"]))
        groups.setdefault(key, collections.defaultdict(list))[row["fill"]].append(row)
    return groups


def column(rows, name):
    return np.array([float(row[name]) for row in rows])


def scores_table(groups):
    (mean_field, mean_label, mean_format), *perceptual_scores = REFERENCE_MEAN_SCORES
    headers = ["Scene", "Size", "Ahead", "Holes % (pinholes)",
               f"{mean_label} warp, row fill", f"{mean_label} warp, previous fill", f"{mean_label} repeat",
               f"p{WORST_PERCENTILE} frame {mean_label} warp / repeat",
               *(f"{label} warp / previous / repeat" for _, label, _ in perceptual_scores)]
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for (scene, size, ahead), fills in groups.items():
        warp, previous, repeat = fills["row"], fills["previous"], fills["repeat"]
        groups_by_fill = (warp, previous, repeat)
        means = [column(rows, mean_field) for rows in groups_by_fill]
        worst = [format(np.percentile(values, WORST_PERCENTILE), mean_format) for values in (means[0], means[-1])]
        cells = [scene, size, str(ahead), f'{column(warp, "holes_pct").mean():.1f} ({column(warp, "pinholes_pct").mean():.1f})',
                 *(format(values.mean(), mean_format) for values in means), " / ".join(worst)]
        for field, _, precision in perceptual_scores:
            values = [[float(row[field]) for row in rows if row.get(field)] for rows in groups_by_fill]
            cells.append(" / ".join(format(np.mean(known), precision) if known else "-" for known in values))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def cracks_table(groups):
    """Per scene, size and look-ahead: the cracks a one-pixel splat leaves and
    the pinholes left once they are closed, and the luma error on the cracks
    with the frame before's pixel there against the closed crack's."""
    lines = ["| Scene | Size | Ahead | Cracks %, one-pixel splat | Pinholes %, closed | "
             "Luma error on the cracks, frame before / closed |", "|---|---|---|---|---|---|"]
    for (scene, size, ahead), fills in groups.items():
        rows = fills["previous"]
        cracked = [row for row in rows if row["crack_luma_one_pixel"]]
        errors = " / ".join("%.2f" % column(cracked, field).mean()
                            for field in ("crack_luma_one_pixel", "crack_luma_closed")) if cracked else "-"
        lines.append("| %s | %s | %d | %.2f | %.2f | %s |" % (
            scene, size, ahead, column(rows, "cracks_pct").mean(), column(rows, "pinholes_pct").mean(), errors))
    return "\n".join(lines) + "\n"


def path_plot(groups, scene, size, path):
    """Mean dE per sampled frame along the path, warp (row fill) and repeat, for each look-ahead."""
    fig = figure(FIGURE_SIZE)
    axis = fig.add_subplot()
    slot = 0
    for (row_scene, row_size, ahead), fills in groups.items():
        if (row_scene, row_size) != (scene, size):
            continue
        for fill, label in (("row", "warped"), ("repeat", "last frame repeated")):
            rows = fills[fill]
            t = column(rows, "frame") * float(DISPLAY_STEP_MS) / MS_PER_SECOND
            axis.plot(t, column(rows, "mean_delta_e"), color=SLOTS[slot], label="%s, %d ahead" % (label, ahead))
            slot += 1
    axis.set_ylim(bottom=0)
    axis.set_xlabel("time along the camera path (s)")
    axis.set_ylabel("mean dE76 against the true frame")
    save_themed_plot(fig, axis, path, "%s at %s: generated frame against the true one" % (scene, size))


def read_board(paths):
    """{kind: {(scene, size or mode): {field: mean}}} from board captures; a
    repeated row keeps its last line, so a later capture replaces an earlier one."""
    rows = collections.defaultdict(collections.OrderedDict)
    for path in paths:
        for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
            match = BOARD_LINE.search(line)
            if match is None:
                continue
            fields = {name: float(value.split("/")[0])
                      for name, value in (pair.split("=", 1) for pair in match["fields"].split())}
            key = match["size"] or (fields["framegen"], fields["budget_ms"])
            rows[match["kind"]][(match["scene"], key)] = fields
    return rows


def generated_ms(f):
    """A generated frame's cost: the warp on both cores, the fill and its compose."""
    # The first capture timed the warp on one core too (warp1_us) and called both cores warp2_us.
    return (f.get("warp2_us", f.get("warp_us")) + f["fill_us"] + f["compose_us"]) / US_PER_MS


def cost_table(rows):
    """Per scene and size: the drawn frame and a generated frame's parts and sum."""
    lines = ["| Scene | Size | Drawn frame | Warp | Fill | Compose | Generated frame |",
             "|---|---|---|---|---|---|---|"]
    for (scene, size), f in rows.items():
        lines.append("| %s | %s | %.1f ms | %.1f ms | %.1f ms | %.1f ms | %.1f ms |" % (
            scene, size, f["frame_us"] / US_PER_MS, f.get("warp2_us", f.get("warp_us")) / US_PER_MS,
            f["fill_us"] / US_PER_MS, f["compose_us"] / US_PER_MS, generated_ms(f)))
    return "\n".join(lines) + "\n"


def profile_table(rows):
    """The warp timed four ways: the target's clear alone, every splat off
    screen (clear, maths and source reads), to the drawn view (adds the writes
    in order) and to the next view (adds their scatter)."""
    lines = ["| Scene | Size | Clear | Off screen | To the drawn view | To the next view |",
             "|---|---|---|---|---|---|"]
    for (scene, size), f in rows.items():
        lines.append("| %s | %s | %.1f ms | %.1f ms | %.1f ms | %.1f ms |" % (
            scene, size, f["clear_us"] / US_PER_MS, f["offscreen_us"] / US_PER_MS, f["same_view_us"] / US_PER_MS,
            f["warp_us"] / US_PER_MS))
    return "\n".join(lines) + "\n"


def modes_table(rows):
    """Each scene's path played in real time per mode: frames shown per second,
    the slowest twentieth, how many were drawn, and the drawn height."""
    lines = ["| Scene | Frame generation | Budget | Shown | p%d frame | Drawn | Drawn height |" % WORST_PERCENTILE,
             "|---|---|---|---|---|---|---|"]
    for (scene, _), f in rows.items():
        budget = "off" if f["budget_ms"] == 0 else "%d ms" % f["budget_ms"]
        lines.append("| %s | %s | %s | %.1f fps | %.1f ms | %d%% | %d |" % (
            scene, "on" if f["framegen"] else "off", budget, MS_PER_SECOND * US_PER_MS / f["mean_us"],
            f["p95_us"] / US_PER_MS, round(100 * f["drawn"] / f["frames"]), f["mean_height"]))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tables", type=pathlib.Path, required=True)
    parser.add_argument("--path-plot", type=pathlib.Path, required=True)
    parser.add_argument("--plot-scene", required=True)
    parser.add_argument("--plot-size", required=True)
    parser.add_argument("--board", action="append", default=[])
    parser.add_argument("csv", nargs="+")
    args = parser.parse_args()
    groups = grouped(read_rows(args.csv))
    board = read_board(args.board)
    tables = {"framegen-scores": scores_table(groups), "framegen-cracks": cracks_table(groups),
              "framegen-board": cost_table(board["framegen"]),
              "framegen-profile": profile_table(board["framegen_profile"]),
              "framegen-modes": modes_table(board["framegen_modes"])}
    for name, text in tables.items():
        (args.tables / (name + ".md")).write_text(text, newline="\n")
    path_plot(groups, args.plot_scene, args.plot_size, args.path_plot)


if __name__ == "__main__":
    main()

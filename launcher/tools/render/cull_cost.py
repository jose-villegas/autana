#!/usr/bin/env python3
"""What each kept cluster, transformed vertex, submitted triangle and set-up
triangle costs one core, apart, from the board's cull-cost suite
(render_lab tests/suite_cull_cost.c). launcher/tools/render/render_doc_images.sh
runs it on the capture kept in docs/render/data/.

    python launcher/tools/render/cull_cost.py LOG --tables DIR --chart PNG
    python launcher/tools/render/cull_cost.py --header HEADER

Each `cull_cost:` line is one pose of one variant: the counts and the best
one-core time of each stage. Each stage is fitted by non-negative least
squares over every line to the counts that can drive it:

    cull      = a + b * nodes visited + c * clusters tested
    transform = a + b * clusters kept + c * vertices transformed
    set-up    = a + b * clusters kept + c * triangles submitted + d * triangles set up

where set-up is the draw stopped once each triangle is set up, so pixels
are not in it. The halved and mirrored variants move submitted and set-up
triangles apart from clusters, which a capture of baked poses alone cannot do.
Writes the `cull-cost` table for Mesh-Rendering.md and a chart of each
fit against what was measured. The firmware header fits the full-occluder
scan and the rejected draw from their own captures. The draw varies the
triangle count and covered area independently.
"""

import argparse
import pathlib
import re
import sys

import numpy as np
from scipy.optimize import nnls

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools"))
from docs.plot_style import INK, SLOTS, save, style_axes, subplots
from render.doc_tables import markdown

BLOCK = "cull-cost"
LINE = re.compile(r"cull_cost: (.*)")
FIELD = re.compile(r"(\w+)=(\S+)")
SCAN_PREFIX = "hidden cluster scan:"
SCAN_LINE = re.compile(rf"{re.escape(SCAN_PREFIX)} (\d+) tests, (\d+) pixels/test, (\d+) us\s*$")
DRAW_PREFIX = "hidden cluster draw:"
DRAW_LINE = re.compile(
    rf"{re.escape(DRAW_PREFIX)} (\d+) draws, (\d+) triangles/draw, (\d+) pixels/draw, (\d+) us\s*$"
)
CULL_LOG = ROOT / "docs/render/data/cull-cost-board.log"
SCAN_LOG = ROOT / "docs/render/data/hidden-scan-board.log"
DRAW_LOG = ROOT / "docs/render/data/hidden-draw-board.log"
# Provisional cluster and triangle setup estimates plus a rejected depth walk.
PROVISIONAL_DRAW_NS = (3476.0, 460.0, 32.0)
NUMBER = re.compile(r"-?\d+(\.\d+)?")
NANOSECONDS_PER_MICROSECOND = 1000
FIGURE_SIZE = (10, 3.4)
MARKER_SIZE = 9

# Each stage: its time field, then the count fields that drive it.
STAGES = (
    ("cull", "cull_us", ("nodes", "tested")),
    ("transform", "transform_us", ("clusters", "vertices")),
    ("set-up", "setup_us", ("clusters", "submitted", "set_up")),
)
TERMS = {
    "nodes": "node visited",
    "tested": "cluster tested",
    "clusters": "cluster kept",
    "vertices": "vertex transformed",
    "submitted": "triangle submitted",
    "set_up": "triangle set up",
}


def read(path):
    """Each line's fields, the numeric ones as numbers."""
    rows = []
    for line in pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        found = LINE.search(line)
        if found:
            rows.append({key: float(value) if NUMBER.fullmatch(value) else value
                         for key, value in FIELD.findall(found[1])})
    if not rows:
        raise SystemExit(f"{path}: no cull_cost lines")
    return rows


def fit(rows, time_key, terms):
    """Constant then one weight per term, microseconds, and the fitted times."""
    design = np.array([[1.0] + [row[t] for t in terms] for row in rows])
    measured = np.array([row[time_key] for row in rows])
    weights, _ = nnls(design, measured)
    return weights, design @ weights, measured


def read_hidden_samples(path, prefix, pattern, terms):
    """A batch's counts and microseconds per repetition."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise SystemExit(f"{path}: missing {prefix.rstrip(':')} log") from None
    rows = []
    for line in lines:
        if prefix not in line:
            continue
        match = pattern.search(line)
        if not match:
            raise SystemExit(f"{path}: malformed {prefix} {line}")
        runs, *counts, elapsed = map(int, match.groups())
        if not runs or not all(counts) or not elapsed:
            raise SystemExit(f"{path}: {prefix} counts and time must be positive")
        rows.append(dict(zip(terms, counts), time=elapsed / runs))
    if not rows:
        raise SystemExit(f"{path}: no {prefix.rstrip(':')} samples")
    return rows


def fit_scan(path):
    """Non-negative fixed and per-pixel times in nanoseconds per test."""
    rows = read_hidden_samples(path, SCAN_PREFIX, SCAN_LINE, ("pixels",))
    if len({row["pixels"] for row in rows}) < 3:
        raise SystemExit(f"{path}: expected hidden cluster scan samples for at least three box sizes")
    weights, _, _ = fit(rows, "time", ("pixels",))
    return weights * NANOSECONDS_PER_MICROSECOND


def fit_draw(path):
    """Cluster, triangle and box-pixel savings in nanoseconds."""
    terms = ("triangles", "pixels")
    rows = read_hidden_samples(path, DRAW_PREFIX, DRAW_LINE, terms)
    if np.linalg.matrix_rank([[1, row["triangles"], row["pixels"]] for row in rows]) < 1 + len(terms):
        raise SystemExit(f"{path}: expected at least three independent hidden cluster draw samples")
    weights, _, _ = fit(rows, "time", terms)
    return weights * NANOSECONDS_PER_MICROSECOND


def write_hidden_header(path, scan_log, draw_log):
    """Write the rejected draw and scan models used by the hidden gates."""
    scan_test, scan_pixel = fit_scan(scan_log)
    if draw_log.exists():
        cluster, triangle, box_pixel = fit_draw(draw_log)
        marker = ""
    else:
        cluster, triangle, box_pixel = PROVISIONAL_DRAW_NS
        marker = "/* PROVISIONAL: hidden draw cost awaits a board capture. */\n"
    path.write_text(
        "/* GENERATED FILE - do not edit.\n"
        " *     python tools/render/cull_cost.py ../docs/render/data/cull-cost-board.log"
        " --header main/render/hidden_gate_cost.h\n"
        " */\n"
        "#pragma once\n\n"
        f"{marker}#define HIDDEN_DRAW_NS_PER_CLUSTER   {cluster:.6f}F\n"
        f"#define HIDDEN_DRAW_NS_PER_TRIANGLE  {triangle:.6f}F\n"
        f"#define HIDDEN_DRAW_NS_PER_BOX_PIXEL {box_pixel:.6f}F\n"
        f"#define HIDDEN_SCAN_NS_PER_TEST      {scan_test:.6f}F\n"
        f"#define HIDDEN_SCAN_NS_PER_PIXEL     {scan_pixel:.6f}F\n",
        encoding="utf-8",
        newline="\n",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("log", nargs="?", type=pathlib.Path, default=CULL_LOG)
    parser.add_argument("--tables", type=pathlib.Path)
    parser.add_argument("--chart", type=pathlib.Path)
    parser.add_argument("--header", type=pathlib.Path)
    parser.add_argument("--scan-log", type=pathlib.Path, default=SCAN_LOG)
    parser.add_argument("--draw-log", type=pathlib.Path, default=DRAW_LOG)
    args = parser.parse_args(argv)
    if bool(args.tables) != bool(args.chart) or not (args.header or args.tables):
        parser.error("give --header, --tables and --chart, or all three")
    if args.header:
        write_hidden_header(args.header, args.scan_log, args.draw_log)
    if not args.tables:
        return

    rows = read(args.log)
    fits = [fit(rows, time_key, terms) for _, time_key, terms in STAGES]
    table = []
    fig, axes = subplots(1, len(STAGES), FIGURE_SIZE)
    scenes = sorted({row["scene"] for row in rows})
    for axis, (stage, _, terms), (weights, predicted, measured) in zip(axes, STAGES, fits):
        worst = float(np.max(np.abs(predicted - measured)))
        for term, weight in zip(terms, weights[1:]):
            table.append((stage, f"per {TERMS[term]}", f"{weight * NANOSECONDS_PER_MICROSECOND:.0f} ns"))
        table.append((stage, "constant", f"{weights[0]:.0f} µs"))
        table.append((stage, "worst error over the poses", f"{worst:.0f} µs"))
        for colour, scene in zip(SLOTS, scenes):
            mine = [i for i, row in enumerate(rows) if row["scene"] == scene]
            axis.scatter(measured[mine], predicted[mine], s=MARKER_SIZE, color=colour, label=scene)
        top = float(max(measured.max(), predicted.max()))
        axis.plot([0, top], [0, top], color=INK, linewidth=0.8)
        style_axes(axis, f"{stage}, one core")
        axis.set_xlabel("measured µs")
        axis.set_ylabel("fitted µs")
        axis.set_xlim(0, top)
        axis.set_ylim(0, top)
    axes[0].legend(frameon=False, fontsize="small")
    save(fig, args.chart)

    args.tables.mkdir(parents=True, exist_ok=True)
    body = markdown(["Stage", "Term", "One core"], table)
    (args.tables / f"{BLOCK}.md").write_text(body + "\n", encoding="utf-8")
    print(body)


if __name__ == "__main__":
    main()

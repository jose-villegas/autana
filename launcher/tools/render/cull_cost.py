#!/usr/bin/env python3
"""What each kept cluster, transformed vertex, submitted triangle and set-up
triangle costs one core, apart, from the board's cull-cost suite
(render_lab tests/suite_cull_cost.c). launcher/tools/render/render_doc_images.sh
runs it on the capture kept in docs/render/data/.

    python launcher/tools/render/cull_cost.py LOG --tables DIR --chart PNG
    python launcher/tools/render/cull_cost.py LOG --header HEADER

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
fit against what was measured.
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
SCAN_LINE = re.compile(r"hidden cluster scan: \d+ ns/px \((\d+) us over (\d+) pixels\)")
SCAN_LOG = ROOT / "docs/render/data/hidden-scan-board.log"
PROVISIONAL_SCAN_NS = 25.0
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


def write_hidden_header(path, scan_log, setup_weights):
    """Write one set-up model for the gates and the culling table."""
    scan_cost = PROVISIONAL_SCAN_NS
    marker = "/* PROVISIONAL (autana-gi46): not measured on the board yet */\n"
    if scan_log.exists():
        samples = [(int(us), int(px)) for us, px in SCAN_LINE.findall(scan_log.read_text(encoding="utf-8"))]
        squared_pixels = sum(px * px for _, px in samples)
        if not squared_pixels:
            raise SystemExit(f"{scan_log}: no hidden cluster scan samples")
        scan_cost = NANOSECONDS_PER_MICROSECOND * sum(us * px for us, px in samples) / squared_pixels
        marker = ""
    _, cluster, submitted, _ = setup_weights
    path.write_text(
        "/* GENERATED FILE - do not edit.\n"
        " *     python tools/render/cull_cost.py ../docs/render/data/cull-cost-board.log"
        " --header main/render/hidden_gate_cost.h\n"
        " */\n"
        "#pragma once\n\n"
        f"#define HIDDEN_CLUSTER_SETUP_NS  {cluster * NANOSECONDS_PER_MICROSECOND:.0f}U\n"
        f"#define HIDDEN_TRIANGLE_SETUP_NS {submitted * NANOSECONDS_PER_MICROSECOND:.0f}U\n"
        f"{marker}#define HIDDEN_SCAN_NS_PER_PIXEL {scan_cost:.6f}F\n",
        encoding="utf-8",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("log", type=pathlib.Path)
    parser.add_argument("--tables", type=pathlib.Path)
    parser.add_argument("--chart", type=pathlib.Path)
    parser.add_argument("--header", type=pathlib.Path)
    parser.add_argument("--scan-log", type=pathlib.Path, default=SCAN_LOG)
    args = parser.parse_args(argv)
    if bool(args.tables) != bool(args.chart) or not (args.header or args.tables):
        parser.error("give --header, --tables and --chart, or all three")
    rows = read(args.log)
    fits = [fit(rows, time_key, terms) for _, time_key, terms in STAGES]
    if args.header:
        write_hidden_header(args.header, args.scan_log, fits[-1][0])
    if not args.tables:
        return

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

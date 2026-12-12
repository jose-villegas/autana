"""The charts of docs/render/offline/Bake-Quality.md, read back from the fidelity tables doc_tables.py writes.

    python launcher/tools/render/bake_charts.py TABLES RENDER SCENE_ID

TABLES holds <scene>-fidelity.md, -indirect.md and -indirect-look.md; each makes the chart of
the same name in RENDER. doc_images_demo.sh runs it right after the tables, so a chart always shows its table's
numbers, and a table without the columns read here fails.
"""
import argparse
import pathlib
import sys
import textwrap

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from doc_tables import look_score_columns, parse_table  # noqa: E402
from render.render_compare import REFERENCE_SCORES  # noqa: E402
from docs.plot_style import LABEL_SIZE, MUTED, SLOTS, TITLE_SIZE, save, subplots  # noqa: E402

SCORE_LABELS = {field: label for field, label, _ in REFERENCE_SCORES}
MEAN, P95, EDGE, INTERIOR, SSIM = (SCORE_LABELS[field] for field in
                                  ("mean_delta_e", "p95_delta_e", "edge_delta_e", "interior_delta_e", "ssim_luma"))
LOOK_MEAN_COLUMNS = tuple(label for _, field, label, _ in look_score_columns() if field == "mean_delta_e")
DELTA_E = (MEAN, P95, EDGE, INTERIOR)
PANEL = (3.6, 2.8)  # inches per panel
BAR_SPAN = 0.8
# Category labels wrap between words past this many characters, so neighbours never overlap.
LABEL_WRAP = 8
# The space under a chart its legend takes.
LEGEND_DROP = -0.18


def rows(path, key, columns):
    """{key cell: {header: cell}} of the one table in `path`, which must have `columns`."""
    _, found = parse_table(path.read_text(encoding="utf-8"), key, (key, *columns))
    return {row[key]: row for row in found}


def number(cell):
    return float(cell) if cell not in ("", "-") else np.nan


def grouped_bars(axis, groups, series, values, colours, title, ylabel):
    """Bars per group, one per series; values[series][group]. Bars start at 0."""
    width = BAR_SPAN / len(series)
    x = np.arange(len(groups))
    for index, name in enumerate(series):
        offset = (index - (len(series) - 1) / 2) * width
        axis.bar(x + offset, values[name], width, label=name, color=colours[index])
    axis.set_xticks(x, [textwrap.fill(group.replace(",", ""), LABEL_WRAP, break_long_words=False) for group in groups])
    axis.set_ylim(bottom=0)
    axis.set_title(title, fontsize=TITLE_SIZE)
    axis.set_ylabel(ylabel, fontsize=LABEL_SIZE)
    axis.tick_params(labelsize=LABEL_SIZE)


def legend_below(axis, columns):
    """The legend under the axis, where it covers no bar."""
    axis.legend(fontsize=LABEL_SIZE, ncol=columns, loc="upper center", bbox_to_anchor=(0.5, LEGEND_DROP), frameon=False)


def fidelity_chart(table, path):
    variants = list(table)
    fig, (error_axis, ssim_axis) = subplots(1, 2, (PANEL[0] * 2.6, PANEL[1]), width_ratios=(3, 2))
    grouped_bars(error_axis, variants, DELTA_E, {name: [number(table[v][name]) for v in variants] for name in DELTA_E},
                 SLOTS, "Colour error against the reference (lower is better)", "dE76")
    legend_below(error_axis, len(DELTA_E))
    grouped_bars(ssim_axis, variants, (SSIM,), {SSIM: [number(table[v][SSIM]) for v in variants]}, SLOTS[4:],
                 "Structure (higher is better)", SSIM)
    ssim_axis.set_ylim(0, 1)
    save(fig, path)


def indirect_chart(table, path):
    """Direct beside indirect light for each mesh, on the mean and p95 error and the SSIM."""
    meshes = list(dict.fromkeys(label.split(",")[0] for label in table))
    lights = ("direct light", "indirect light")
    fig, axes = subplots(1, 3, (PANEL[0] * 3, PANEL[1]))
    for axis, metric, better in zip(axes, (MEAN, P95, SSIM), ("lower", "lower", "higher")):
        values = {light: [number(table[f"{mesh}, {light}"][metric]) for mesh in meshes] for light in lights}
        grouped_bars(axis, meshes, lights, values, (MUTED, SLOTS[0]), f"{metric} ({better} is better)", metric)
    legend_below(axes[0], len(lights))
    axes[2].set_ylim(0, 1)
    save(fig, path)


def look_chart(table, path):
    """Each look's mean error against the physical reference and against its own."""
    looks = list(table)
    columns = {"against the physical reference": LOOK_MEAN_COLUMNS[0], "against its own reference": LOOK_MEAN_COLUMNS[1]}
    fig, axis = subplots(1, 1, (PANEL[0] * 1.6, PANEL[1] * 1.25))
    grouped_bars(axis, looks, list(columns), {name: [number(table[look][column]) for look in looks]
                                              for name, column in columns.items()},
                 (MUTED, SLOTS[0]), "Mean dE76 per look (lower is better)", "dE76")
    legend_below(axis, len(columns))
    save(fig, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tables", type=pathlib.Path)
    parser.add_argument("render", type=pathlib.Path)
    parser.add_argument("scene_id")
    args = parser.parse_args()
    write_charts(args.tables, args.render, args.scene_id)


def write_charts(tables, render, scene_id):
    scores = lambda name: rows(tables / f"{scene_id}-{name}.md", "Variant", (MEAN, P95, SSIM, EDGE, INTERIOR))  # noqa: E731
    chart = lambda name: render / f"{scene_id}-{name}.png"  # noqa: E731
    fidelity_chart(scores("fidelity"), chart("fidelity"))
    indirect_chart(scores("indirect"), chart("indirect"))
    look_chart(rows(tables / f"{scene_id}-indirect-look.md", "Look", LOOK_MEAN_COLUMNS), chart("indirect-look"))


if __name__ == "__main__":
    main()

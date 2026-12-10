#!/usr/bin/env python3
"""The figures and tables of docs/render/offline/Impostors.md.
launcher/tools/render/render_doc_images.sh runs each subcommand.

    python launcher/tools/render/impostor_figures.py bound OUT.png
    python launcher/tools/render/impostor_figures.py switch DATA.csv... --chart OUT.png --tables DIR
    python launcher/tools/render/impostor_figures.py path --scene SCENE.scene.toml --object NAME --camera NAME
        --stem STEM --label TEXT --out DIR --tables DIR --work DIR [--config TOML] [--orbit-out GIF]

bound: a point off a card seen at an angle, and how far it shifts on screen.
switch: from the switch rows octahedral/compare.py writes, one per prototype, method and height, the parallax
  error and silhouette overlap against the copy's height per method, and DIR/STEM.md per scene: each
  prototype's switch height and packed page bytes per method.
path: the scene viewer's counts along the camera path with impostors drawn and with render.lod.far off: STEM.png,
  the triangles the impostors save and the copies drawn far; STEM-sheet.png, the frame whose pictures differ most
  both ways, their difference, and its changed places enlarged; DIR/STEM.md, the path's triangles both ways, and
  the frames whose saving is negative with the level pick spread and with it every frame.
"""

import argparse
import csv
import pathlib
import sys
from collections import defaultdict

import numpy as np
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools"))
sys.path.insert(0, str(ROOT / "launcher/tools/render"))
from check_avi import read_video
from cull_figures import FRAMES, cull, path_ms, read_counts, video, viewer
from docs.figures import save_png
from docs.plot_style import FAINT, INK, LABEL_SIZE, MUTED, SLOTS, figure, save_themes, style_axes, subplots
from r3d.cards.impostor import IMPOSTOR_MAX_DEVIATION_PX
from render.doc_tables import markdown
from render_compare import diff_panel, find_clusters, still_sheet

PERCENTILE = 95
SWITCH_SIZE = (10, 7)
PATH_SIZE = (10, 4.2)
BOUND_SIZE = (8, 3.6)
BOUND_ANGLE_DEGREES = 35  # the view's angle from the card's normal the figure draws
CROSSED = "crossed"
FAR_OFF = ("--set", "render.lod.far=0")
EVERY_FRAME = 1  # lod.pick_every that picks every copy's level each frame
SHEET_PLACES = 3  # the changed places the sheet enlarges below the frame
PLACE_SIDE = 48  # a changed place's square, in frame pixels
PLACE_ZOOM = 8  # how many times the sheet enlarges a changed place


def error_px(row):
    """The row's on-screen error: the card deviation, and an octahedral view's pop toward its neighbours."""
    return max(row["deviation_px"], row["pop_px"])


def read_switch(path):
    """Switch rows with their numbers parsed."""
    with open(path, newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        for key in ("side", "page_bytes", "triangles", "pixels", "wrong_order"):
            row[key] = int(row[key])
        for key in ("deviation", "pop", "iou", "deviation_px", "pop_px"):
            row[key] = float(row[key])
        row["switches"] = row["switches"] == "True"
    return rows


def methods(rows):
    """The methods in the rows, crossed cards first, then octahedral grids by side."""
    sides = {row["method"]: row["side"] for row in rows}
    return sorted(sides, key=lambda method: (method != CROSSED, sides[method]))


def medians(rows, method, value):
    """(heights, median of value(row) over the prototypes at each height) for one method."""
    at = defaultdict(list)
    for row in rows:
        if row["method"] == method:
            at[row["pixels"]].append(value(row))
    heights = sorted(at)
    return heights, [float(np.median(at[height])) for height in heights]


def switch_height(rows):
    """The largest height whose row switches, or None."""
    return max((row["pixels"] for row in rows if row["switches"]), default=None)


def switch_table(rows):
    """A markdown table: each prototype's switch height and packed page bytes per method."""
    names = methods(rows)
    lines = []
    for prototype in sorted({row["prototype"] for row in rows}):
        cells = [prototype]
        for method in names:
            own = [row for row in rows if row["prototype"] == prototype and row["method"] == method]
            height = switch_height(own)
            cells.append(f"{'never' if height is None else f'{height} px'}, {own[0]['page_bytes']:,} B")
        lines.append(cells)
    return markdown(["Prototype", *(f"{method}: switch, page bytes" for method in names)], lines)


def switch(args):
    scenes = [(pathlib.Path(path).stem.removesuffix("-switch").capitalize(), read_switch(path)) for path in args.data]
    fig, axes = subplots(len(scenes), 2, SWITCH_SIZE, squeeze=False)
    for (scene, rows), (error, overlap) in zip(scenes, axes):
        for colour, method in zip(SLOTS, methods(rows)):
            error.plot(*medians(rows, method, error_px), color=colour, marker="o", markersize=3, label=method)
            overlap.plot(*medians(rows, method, lambda row: row["iou"]), color=colour, marker="o", markersize=3,
                         label=method)
        error.axhline(IMPOSTOR_MAX_DEVIATION_PX, color=MUTED, linestyle="--", linewidth=1)
        error.set(xscale="log", yscale="log", ylabel="parallax error, panel pixels")
        overlap.set(xscale="log", ylabel="silhouette overlap with the source")
        style_axes(error, f"{scene}: error, median over prototypes")
        style_axes(overlap, f"{scene}: overlap, median over prototypes")
        for axis in (error, overlap):
            axis.set_xlabel("copy height, panel pixels")
            axis.grid(color=FAINT)
        (args.tables / f"impostor-switch-{scene.lower()}.md").write_text(switch_table(rows) + "\n", encoding="utf-8")
    axes[0][0].legend(fontsize=LABEL_SIZE)
    save_themes(fig, args.chart)


def bound(args):
    """A card edge-on and a source point at depth d off it, which the card draws at its foot. Seen at angle theta
    from the card's normal, the view rays through the point and through its foot lie d sin(theta) apart on screen."""
    fig = figure(BOUND_SIZE)
    axis = fig.add_subplot(1, 1, 1)
    depth, angle = 1.0, np.radians(BOUND_ANGLE_DEGREES)
    axis.plot([0, 0], [-1.2, 2.4], color=INK, linewidth=3)
    axis.text(0.08, -1.15, "card", color=INK, fontsize=LABEL_SIZE)
    point, foot = np.array([-depth, 0.0]), np.array([0.0, 0.0])
    toward = np.array([np.cos(angle), np.sin(angle)])
    for start, reach, label in ((point, 3.4, "view ray through the point"),
                                (foot, 2.2, "view ray through where the card draws it")):
        end = start + reach * toward
        axis.plot([start[0], end[0]], [start[1], end[1]], color=SLOTS[0], linewidth=1)
        axis.text(*end, "  " + label, color=SLOTS[0], fontsize=LABEL_SIZE, va="center")
    axis.plot([point[0], foot[0]], [0, 0], color=MUTED, linestyle="--", linewidth=1)
    axis.text(-depth / 2, -0.2, "d", color=MUTED, fontsize=LABEL_SIZE, ha="center")
    axis.text(point[0] + 0.32, 0.06, "θ", color=SLOTS[0], fontsize=LABEL_SIZE)
    across = np.array([-toward[1], toward[0]])  # perpendicular to the rays, from the foot's ray to the point's
    base = foot + 1.2 * toward
    tip = base + depth * np.sin(angle) * across
    axis.plot([base[0], tip[0]], [base[1], tip[1]], color=SLOTS[2], linewidth=4, solid_capstyle="butt")
    axis.text(*(base + tip) / 2 + 0.12 * toward, " d sin(θ) on screen", color=SLOTS[2], fontsize=LABEL_SIZE,
              va="top")
    for spot, colour in ((point, SLOTS[1]), (foot, INK)):
        axis.plot(*spot, "o", color=colour)
    axis.text(point[0] - 0.08, 0.1, "source point", color=SLOTS[1], fontsize=LABEL_SIZE, ha="right")
    axis.set(xlim=(-2.0, 5.2), ylim=(-1.3, 2.5), aspect="equal")
    axis.axis("off")
    style_axes(axis, "A point d off its card shifts d sin(θ) on screen")
    save_themes(fig, args.out)


def below_zero(on, off):
    """Frames whose saving is negative, and frames whose two runs test different clusters."""
    return (sum(far_off["triangles_submitted"] < drawn["triangles_submitted"] for drawn, far_off in zip(on, off)),
            sum(far_off["clusters_tested"] != drawn["clusters_tested"] for drawn, far_off in zip(on, off)))


def path_table(label, runs, far):
    def cells(rows):
        triangles = np.array([row["triangles_submitted"] for row in rows])
        return [f"{triangles.mean():.0f}", f"{np.percentile(triangles, PERCENTILE):.0f}", f"{triangles.max():.0f}"]

    far = np.array(far)
    lines = [["Impostors drawn", *cells(runs["on"])], ["render.lod.far off", *cells(runs["off"])]]
    body = markdown([f"{label}: triangles submitted per frame", "Mean", f"p{PERCENTILE}", "Max"], lines)
    spread, every = below_zero(runs["on"], runs["off"]), below_zero(runs["on-every"], runs["off-every"])
    picks = markdown([f"Path frames, of {len(far)}", "lod.pick_every as set", f"lod.pick_every {EVERY_FRAME}"],
                     [["saving below zero", spread[0], every[0]],
                      ["the two runs test different clusters", spread[1], every[1]]])
    return (body + f"\nFrames with a copy drawn far: {np.count_nonzero(far)} of {len(far)}; "
            f"most copies far in one frame: {far.max()}.\n\n" + picks + "\n")


def place_box(size):
    """A cluster's PLACE_SIDE square, centred on it and kept inside a picture of `size`."""
    def box(cluster):
        x = min(max((cluster.x0 + cluster.x1 - PLACE_SIDE) // 2, 0), size[0] - PLACE_SIDE)
        y = min(max((cluster.y0 + cluster.y1 - PLACE_SIDE) // 2, 0), size[1] - PLACE_SIDE)
        return x, y, x + PLACE_SIDE, y + PLACE_SIDE
    return box


def place_panel(a, b, box):
    """Enlarge the changed pixels and their margin inside a selected place."""
    label, picture = diff_panel(a.crop(box), b.crop(box), zoom=PLACE_ZOOM)
    return label.replace(" changed", ""), picture


def path_rows(a, b, label_a, label_b):
    """Put the full path frames above the cropped overall and local diffs."""
    box = place_box(a.size)
    places = find_clusters(a, b, None, count=SHEET_PLACES, threshold=0, crop=box)
    rows = [[(label_a, a), (label_b, b)], [diff_panel(a, b)]]
    if places:
        rows.append([place_panel(a, b, box(place)) for place in places])
    return rows


def path(args):
    for folder in (args.out, args.tables, args.work):
        folder.mkdir(parents=True, exist_ok=True)
    dt = path_ms(args) // FRAMES
    runs = {}
    every = ("--set", f"render.lod.pick_every={EVERY_FRAME}")
    for name, flags in (("on", ()), ("off", FAR_OFF), ("on-every", every), ("off-every", (*FAR_OFF, *every))):
        counts = args.work / f"{args.stem}-{name}.csv"
        viewer(args, *cull(), *flags, "--counts", str(counts), "--frames", str(FRAMES), "--dt", str(dt),
               "-o", str(args.work / f"{name}.bmp"), log=args.work / f"{args.stem}-{name}-counts.log")
        runs[name] = read_counts(counts)
    on, off = runs["on"], runs["off"]
    far = [row["copies_far"] for row in on]
    seconds = [row["ms"] / 1000 for row in on]

    fig, (saved, copies) = subplots(1, 2, PATH_SIZE)
    saving = [far_off["triangles_submitted"] - drawn["triangles_submitted"] for drawn, far_off in zip(on, off)]
    saved.plot(seconds, saving, color=SLOTS[0])
    copies.plot(seconds, far, color=SLOTS[1])
    style_axes(saved, f"{args.label}: triangles the impostors save")
    style_axes(copies, f"{args.label}: copies drawn far")
    for axis in (saved, copies):
        axis.set_xlabel("seconds along the camera path")
        axis.grid(color=FAINT)
    save_themes(fig, args.out / f"{args.stem}.png")

    shaded = ["--view", "shaded"]
    with_far = list(read_video(video(args, "on", shaded, dt))[1])
    without = list(read_video(video(args, "off", [*shaded, *FAR_OFF], dt))[1])
    changed = [int(np.any(a != b, axis=2).sum()) for a, b in zip(without, with_far)]
    index = max(range(len(far)), key=lambda frame: (changed[frame], far[frame]))
    a, b = (Image.fromarray(frames[index]) for frames in (without, with_far))
    at = f"{index * dt / 1000:.1f} s"
    rows = path_rows(a, b, f"render.lod.far off, {at}", f"impostors drawn, {far[index]} far")
    object_rows = []
    if args.config is not None:
        from r3d.cards.octahedral.orbit import eyes, orbit_rows, write_orbit

        prototype, objects = orbit_rows(args.scene, args.object, args.config)
        object_rows = [row.panels(eyes(row.centre, row.radius)[0]) for row in objects]
        if args.orbit_out is not None:
            write_orbit(args.orbit_out, [prototype, *objects])
    save_png(still_sheet(rows + object_rows), args.out / f"{args.stem}-sheet.png")
    (args.tables / f"{args.stem}.md").write_text(path_table(args.label, runs, far), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    drawn = commands.add_parser("bound")
    drawn.add_argument("out", type=pathlib.Path)
    rows = commands.add_parser("switch")
    rows.add_argument("data", nargs="+", type=pathlib.Path, help="SCENE-switch.csv rows from octahedral/compare.py")
    rows.add_argument("--chart", required=True, type=pathlib.Path)
    rows.add_argument("--tables", required=True, type=pathlib.Path)
    walk = commands.add_parser("path")
    for name in ("--scene", "--out", "--tables", "--work"):
        walk.add_argument(name, required=True, type=pathlib.Path)
    for name in ("--object", "--camera", "--stem", "--label"):
        walk.add_argument(name, required=True)
    walk.add_argument("--config", type=pathlib.Path)
    walk.add_argument("--orbit-out", type=pathlib.Path)
    args = parser.parse_args(argv)
    if args.command == "path" and args.orbit_out and not args.config:
        walk.error("--orbit-out needs --config")
    {"bound": bound, "switch": switch, "path": path}[args.command](args)


if __name__ == "__main__":
    main()

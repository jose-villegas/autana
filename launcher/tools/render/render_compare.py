"""Lay renders of two revisions side by side and say how they differ.

    render_compare.py --out sheet.png --label-a TEXT --label-b TEXT
        [--summary summary.txt] [--clear RRGGBB] --row LABEL A.bmp B.bmp [--row ...]
    render_compare.py --out video.mp4 --video A.avi B.avi --label-a TEXT
        --label-b TEXT [--csv frames.csv] [--fps N] [--clear RRGGBB]
    render_compare.py --out unused.png --reference-video VIDEO REFERENCE_DIR [--csv frames.csv]
    render_compare.py --out sheet.png --reference-bakes REFERENCE_DIR
        --bake LABEL A.avi [--bake LABEL B.avi ...] [--sheet-frames 2,4]
        [--reference-sheet PNG]

    render_compare.py --out sheet.png --reference-stills TITLE REFERENCE A B
        --label-a TEXT --label-b TEXT [--crops N]

    render_compare.py --out angles.png --angle-column LABEL DIR [--angle-column ...]

For --material-ids usage, see launcher/tools/r3d/README.md.

--reference-stills writes the reference sheet of one frame from three PNGs:
the reference, A and B, then A's and B's dE heatmaps; with --crops N,
<out>.crops.png holds the N places A and B differ most, the reference above.

--angle-column writes one sheet of normal-angle heatmaps, a column per DIR of
NNNN.angle.npy files (appearance_simplify.py --score --angle-dir), a row per
file.

Either form takes --crops N: a second picture, <out>.crops.png, of
the N places the two differ most, each cut with a margin, A above B and
enlarged ZOOM (4) times without smoothing. Places with holes come first,
then the strongest; changed pixels near each other are one place. A video
takes them from its two most different frames.

--reference-bakes puts the ground truth in the comparison: per --sheet-frames
frame one row of the reference then each bake, and under it each bake's CIE76 dE
heatmap against the reference with its scores; a --bake-reference adds the reference made with
that bake's own settings and the heatmap against it. With --crops N the crops
sheet shows the places the first and last bake differ most, the reference above
every bake. --reference-sheet writes the same frames one row each: the
reference, each bake, then each bake's heatmap, all on one colour scale.

One row per render: A | B | a greyscale heatmap of the absolute per-pixel
difference, scaled by GAIN (8) so a small colour shift shows. Every panel of a
sheet, crops sheet, reference sheet or video sits under a LABEL_BAR naming it:
--label-a and --label-b for A and B ("difference xN", "dE76" for the
others), and a still without them is refused. With --reference-video,
--label-a names the render and the other panel is "reference". With --clear (the
colour the scene clears to) a pixel that is clear on one side and drawn on the
other is red in the heatmap and counted as a hole on the side that left it
clear; a silhouette that moved counts too, so read the count beside the sheet.
--clear is matched as given and as a 16-bit framebuffer holds it once
expanded to 24 bits. render_compare.sh drives this.

--video takes the two AVIs a renderer's own --video wrote over the same
frames and writes one H.264 .mp4 of A | B | heatmap per frame, each panel
labelled, plus with --csv one line of numbers per frame. The AVIs come from
the renderer's own encoder; ffmpeg only packs the composed frames, as
render_doc_images.sh does for its GIFs. --fps defaults to the AVIs' rate.

Reference scores report mean pixelwise CIE76 dE, mean dE after a 6 px Gaussian
blur, mean LDR-FLIP perceptual error (Andersson et al. 2020), and mean Rec.709
luma SSIM (Wang et al. 2004). The p95 and the edge/interior split use unblurred
dE. See docs/Citations.md.

Install requirements.txt and requirements-scoring.txt from launcher/tools/render/.
Video output also needs ffmpeg.
"""

import argparse
import csv
import pathlib
import shlex
import sys
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "device"))
from video_encode import VideoWriter
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d import material_ids
from render import reference_poses
from render.check_avi import read_video
from render.colour_maths import GAMMA, expand_565, lab

HOLE_RED = (255, 0, 0)
LABEL_BAR = 22
GAIN = 8
ZOOM = 4
CROP_FRAMES = 2
CSV_HEADER = "frame,time_ms,changed_pct,mean_abs,holes_a,holes_b"
CHANGED_MAGENTA = (255, 0, 255)
DIFF_ZOOM = 3  # a diff panel enlarges the changed pixels' box this many times
DIFF_DIM = 0.5  # the share of B's brightness a diff panel keeps under its changed pixels
DIFF_MARGIN = 4  # pixels kept around the changed box
BLUR_SIGMA = 6
RGB_CHANNEL_MAX = 255
REC709_LUMA = (0.2126, 0.7152, 0.0722)
SSIM_DEFAULT_WINDOW = 7
REFERENCE_SCORES = (
    ("mean_delta_e", "Mean dE76", ".3f"),
    ("p95_delta_e", "p95 dE76", ".3f"),
    ("blurred_delta_e", "Blurred dE76", ".3f"),
    ("mean_flip", "Mean FLIP", ".4f"),
    ("ssim_luma", "Luma SSIM", ".4f"),
    ("edge_delta_e", "Edge dE76", ".3f"),
    ("interior_delta_e", "Interior dE76", ".3f"),
)
EDGE_SHARE = ("edge_share", "edge share", ".4f")
REFERENCE_IMAGE_SCORES = REFERENCE_SCORES[:-2]
REFERENCE_MEAN_SCORES = tuple(score for score in REFERENCE_IMAGE_SCORES if score[0] != "p95_delta_e")


@dataclass
class ReferenceStats:
    """Perceptual error of a host render against an offline reference."""

    mean_delta_e: float | None = None
    p95_delta_e: float | None = None
    ssim_luma: float | None = None
    blurred_delta_e: float | None = None
    mean_flip: float | None = None
    edge_delta_e: float | None = None
    interior_delta_e: float | None = None
    edge_share: float | None = None

    def cells(self, columns=REFERENCE_SCORES, missing="-"):
        """Render the selected scores in their shared display precision."""
        return [format(value, precision) if (value := getattr(self, field)) is not None else missing
                for field, _, precision in columns]


@dataclass
class Stats:
    changed: int
    total: int
    mean_abs: float
    holes_a: int
    holes_b: int


def parse_rgb(text):
    """(r, g, b) from RRGGBB hex."""
    if len(text) != 6:
        raise ValueError("colour must be RRGGBB, got %r" % text)
    return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))


def _pixels(picture):
    return np.asarray(picture.convert("RGB")).astype(np.int32)


def _linear_rgb(picture):
    rgb = np.asarray(picture.convert("RGB"), dtype=np.float32) / RGB_CHANNEL_MAX
    return rgb**GAMMA


def _lab(picture):
    """CIELAB (D65) from this project's gamma-encoded RGB images."""
    return lab(np, np.asarray(picture.convert("RGB"), dtype=float) / RGB_CHANNEL_MAX)


def delta_e76(a, b):
    """Per-pixel CIE76 ΔE for two equal-sized RGB pictures."""
    _same_size(a, b)
    return np.linalg.norm(_lab(a) - _lab(b), axis=2)


def luma_ssim(a, b):
    """Wang et al. 2004 on encoded Rec.709 luma with the default uniform window."""
    from skimage.metrics import structural_similarity

    _same_size(a, b)
    if min(a.size) < SSIM_DEFAULT_WINDOW:
        raise ValueError(f"SSIM requires images at least {SSIM_DEFAULT_WINDOW}×{SSIM_DEFAULT_WINDOW} pixels")
    la = np.asarray(a.convert("RGB"), dtype=float) / RGB_CHANNEL_MAX @ REC709_LUMA
    lb = np.asarray(b.convert("RGB"), dtype=float) / RGB_CHANNEL_MAX @ REC709_LUMA
    return float(structural_similarity(la, lb, data_range=1.0))


def mean_flip(render, reference):
    """Mean of the LDR-FLIP error map (Andersson et al. 2020)."""
    from flip_evaluator import evaluate

    _same_size(render, reference)
    error, _, _ = evaluate(_linear_rgb(reference), _linear_rgb(render), "LDR",
                           inputsRGB=False, applyMagma=False, computeMeanError=False)
    return float(error.mean(dtype=np.float64))


EDGE_GRADIENT = 0.06
HEAT_FULL_SCALE = 50


def edge_mask(reference):
    """Pixels on or beside a sharp change of the reference's luma: a lit or
    shadowed boundary, or a silhouette. The step is in gamma-encoded luma per
    pixel, and the mask grows one pixel each way."""
    luma = np.asarray(reference.convert("L"), dtype=float) / RGB_CHANNEL_MAX
    if min(luma.shape) < 2:
        return np.zeros(luma.shape, dtype=bool)
    gy, gx = np.gradient(luma)
    edge = np.pad(np.hypot(gx, gy) > EDGE_GRADIENT, 1)
    grown = np.zeros(luma.shape, dtype=bool)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            grown |= edge[dy : dy + luma.shape[0], dx : dx + luma.shape[1]]
    return grown


def reference_measure(render, reference, *, error=None):
    """Score one reference pair, reusing its CIE76 map when supplied."""
    if error is None:
        error = delta_e76(render, reference)
    blur = ImageFilter.GaussianBlur(BLUR_SIGMA)
    blurred = delta_e76(render.convert("RGB").filter(blur), reference.convert("RGB").filter(blur))
    edge = edge_mask(reference)
    on_edge = float(error[edge].mean()) if edge.any() else 0.0
    inside = float(error[~edge].mean()) if (~edge).any() else 0.0
    share = float(error[edge].sum() / error.sum()) if error.sum() > 0 else 0.0
    return ReferenceStats(mean_delta_e=float(error.mean()), p95_delta_e=float(np.percentile(error, 95)),
                          blurred_delta_e=float(blurred.mean()), mean_flip=mean_flip(render, reference),
                          ssim_luma=luma_ssim(render, reference), edge_delta_e=on_edge,
                          interior_delta_e=inside, edge_share=share)


def edge_overlay(reference):
    """The reference dimmed, with its edge pixels (see edge_mask) in magenta."""
    return Image.fromarray(diff_pixels(reference.convert("RGB"), edge_mask(reference)))


def diff_pixels(pixels, changed):
    """`pixels` (H x W x 3) dimmed to DIFF_DIM, with the `changed` ones in CHANGED_MAGENTA, as uint8."""
    out = np.asarray(pixels, dtype=float) * DIFF_DIM
    out[changed] = CHANGED_MAGENTA
    return out.astype(np.uint8)


def diff_panel(a, b, zoom=DIFF_ZOOM):
    """(label, picture): B dimmed with the pixels that differ from A in magenta, cut to the box around them plus
    DIFF_MARGIN, enlarged `zoom` times; the label counts the changed pixels. Whole and unenlarged when none do."""
    _same_size(a, b)
    pa, pb = _pixels(a), _pixels(b)
    changed = np.any(pa != pb, axis=2)
    picture = Image.fromarray(diff_pixels(pb, changed))
    count = int(changed.sum())
    if count:
        ys, xs = np.nonzero(changed)
        box = (max(0, xs.min() - DIFF_MARGIN), max(0, ys.min() - DIFF_MARGIN),
               min(picture.width, xs.max() + 1 + DIFF_MARGIN), min(picture.height, ys.max() + 1 + DIFF_MARGIN))
        picture = picture.crop(box)
        picture = picture.resize((picture.width * zoom, picture.height * zoom), Image.Resampling.NEAREST)
    return f"{count} px changed" + (f", x{zoom}" if count else ""), picture


def heat_scale(width, caption="CIE76 dE per pixel: black matches, red about 20, yellow 50 or more"):
    """A strip of the reference heatmap's colours from 0 to HEAT_FULL_SCALE, with ticks and a caption."""
    strip = np.tile(np.arange(width) / (width - 1) * HEAT_FULL_SCALE, (14, 1))
    picture = Image.new("RGB", (width, 70), (24, 24, 24))
    picture.paste(reference_heatmap_from_error(strip), (0, 0))
    draw, font = ImageDraw.Draw(picture), _font()
    for tick in range(0, HEAT_FULL_SCALE + 1, 10):
        x = round(tick / HEAT_FULL_SCALE * (width - 1))
        draw.line([(x, 14), (x, 19)], fill=(230, 230, 230))
        outlined_text(draw, (min(x, width - 24), 20), str(tick), (230, 230, 230), font)
    outlined_text(draw, (0, 42), caption, (230, 230, 230), font)
    return picture


def reference_sheet(items, labels, tile=0.6):
    """Each (row title, renders, reference) as reference | each render | each
    render's dE heatmap, shrunk by `tile`, each under its label (`labels` name
    the renders), over the one colour scale every heatmap shares."""
    rows, after = [], []
    for title, renders, reference in items:
        if len(renders) != len(labels):
            raise ValueError("a reference sheet needs one label per render")
        rows.append((title, reference, renders[0]))
        after.append(list(zip(labels[1:], renders[1:]))
                     + [("dE76 " + label, reference_heatmap(render, reference)) for label, render in zip(labels, renders)])
    picture = _compose(list(zip(rows, after)), "reference", labels[0], tile)
    out = Image.new("RGB", (picture.width, picture.height + 70))
    out.paste(picture, (0, 0))
    out.paste(heat_scale(picture.width), (0, picture.height))
    return out


def reference_bake_sheet(frames, tile=0.8):
    """One sheet of every frame's reference beside each bake. `frames` is
    [(title, reference, [(label, render, own)])]: per frame a row of the
    reference then the bakes, and under it the reference's edge pixels then
    each bake's dE heatmap, captioned with its scores, over the heatmap's
    colour scale. A bake with its own reference (`own`, rendered with the
    bake's own settings) gets two more rows: that reference, then the heatmap
    against it."""
    rows = []
    for title, reference, bakes in frames:
        size = (round(reference.width * tile), round(reference.height * tile))

        def shrink(picture):
            return picture.convert("RGB").resize(size, Image.Resampling.BOX)

        def caption(render, against):
            error = delta_e76(render, against)
            stats = reference_measure(render, against, error=error)
            text = "\n".join(f"{label} {cell}" for (_, label, _), cell in
                             zip(REFERENCE_IMAGE_SCORES, stats.cells(REFERENCE_IMAGE_SCORES)))
            return text, error

        top = [captioned(shrink(reference), "reference  " + title)]
        under = [captioned(shrink(edge_overlay(reference)), "reference edge pixels" + "\n" * (len(REFERENCE_IMAGE_SCORES) - 1))]
        own_top = [None]
        own_under = [None]
        for label, render, own in bakes:
            text, error = caption(render, reference)
            top.append(captioned(shrink(render), label))
            under.append(captioned(shrink(reference_heatmap_from_error(error)), text))
            if own is not None:
                text, error = caption(render, own)
                own_top.append(captioned(shrink(own), "own reference: " + label))
                own_under.append(captioned(shrink(reference_heatmap_from_error(error)), text))
            else:
                own_top.append(None)
                own_under.append(None)
        sections = [top, under] + ([own_top, own_under] if any(cell is not None for cell in own_top) else [])
        for cells in sections:
            row = Image.new("RGB", (sum(cell.width for cell in top), max(cell.height for cell in cells if cell is not None)))
            for column, cell in enumerate(cells):
                if cell is not None:
                    row.paste(cell, (column * top[0].width, 0))
            rows.append(row)
    picture = Image.new("RGB", (rows[0].width, sum(row.height for row in rows) + 70))
    offset = 0
    for row in rows:
        picture.paste(row, (0, offset))
        offset += row.height
    picture.paste(heat_scale(rows[0].width), (0, offset))
    return picture


def angle_sheet(columns, tile=0.6):
    """Each (label, directory of NNNN.angle.npy) as a column of normal-angle
    heatmaps, one row per file, on the dE heatmap's colours with degrees in
    place of dE. A panel's label carries its mean angle over the pixels both
    meshes cover; uncovered pixels are black."""
    names = sorted(path.name for path in pathlib.Path(columns[0][1]).glob("*.angle.npy"))
    strips = []
    for name in names:
        pictures = []
        for label, directory in columns:
            angle = np.load(pathlib.Path(directory) / name)
            heat = reference_heatmap_from_error(np.nan_to_num(angle, nan=0.0))
            pictures.append(captioned(_scaled(heat, tile), "%s: %.1f deg" % (label, np.nanmean(angle))))
        strips.append(np.concatenate([_pixels(picture) for picture in pictures], axis=1))
    picture = Image.fromarray(np.concatenate(strips, axis=0).astype(np.uint8))
    out = Image.new("RGB", (picture.width, picture.height + 70))
    out.paste(picture, (0, 0))
    out.paste(heat_scale(picture.width, "normal angle per pixel, degrees: black matches, red about 20, yellow 50 or more"),
              (0, picture.height))
    return out


def reference_heatmap(render, reference):
    """A perceptual-error heatmap: black is zero, then red, then yellow at 50."""
    return reference_heatmap_from_error(delta_e76(render, reference))


def reference_heatmap_from_error(error):
    """The heatmap's colours for a per-pixel ΔE array."""
    error = np.clip(error, 0, HEAT_FULL_SCALE) / HEAT_FULL_SCALE
    red = np.clip(2 * error, 0, 1)
    green = np.clip(2 * error - 1, 0, 1)
    return Image.fromarray(np.round(np.stack([red, green, np.zeros_like(red)], axis=2) * 255).astype(np.uint8))


def _is_clear(pixels, clear):
    hit = np.zeros(pixels.shape[:2], dtype=bool)
    if clear is not None:
        for colour in {clear, expand_565(clear)}:
            hit |= (pixels == colour).all(axis=2)
    return hit


def _holes(a, b, clear):
    clear_a, clear_b = _is_clear(a, clear), _is_clear(b, clear)
    return clear_a & ~clear_b, clear_b & ~clear_a


def _same_size(a, b):
    if a.size != b.size:
        raise ValueError("size %dx%d vs %dx%d" % (*a.size, *b.size))


def measure(a, b, clear):
    """Stats for two same-sized images; clear may be None."""
    _same_size(a, b)
    pa, pb = _pixels(a), _pixels(b)
    diff = np.abs(pa - pb)
    holes_a, holes_b = _holes(pa, pb, clear)
    return Stats(
        changed=int((diff.max(axis=2) > 0).sum()),
        total=diff.shape[0] * diff.shape[1],
        mean_abs=float(diff.mean()),
        holes_a=int(holes_a.sum()),
        holes_b=int(holes_b.sum()),
    )


def heatmap(a, b, clear, gain=GAIN):
    """Greyscale |a - b| times gain, holes in red."""
    _same_size(a, b)
    pa, pb = _pixels(a), _pixels(b)
    grey = np.clip(np.abs(pa - pb).max(axis=2) * gain, 0, 255).astype(np.uint8)
    heat = np.stack([grey] * 3, axis=2)
    holes_a, holes_b = _holes(pa, pb, clear)
    heat[holes_a | holes_b] = HOLE_RED
    return Image.fromarray(heat)


def _panel_rows(rows, clear, gain, panels):
    """Per (title, a, b) row, [(label, picture)] for the panels after B: the
    heatmap unless panels(a, b) names others."""
    out = []
    for _title, a, b in rows:
        _same_size(a, b)
        out.append([("difference x%d" % gain, heatmap(a, b, clear, gain))] if panels is None else panels(a, b))
    return out


def _compose(rows, label_a, label_b, tile=1.0):
    """The panel rows as A | B | the rest, each panel under its label bar,
    stacked, black-padded to the widest. Pictures are shrunk by tile before
    they are labelled so the text stays full size."""
    if not label_a or not label_b:
        raise ValueError("a sheet needs a label for each of A and B")
    strips = []
    for (_title, a, b), after in rows:
        named = [(label_a, a), (label_b, b), *after]
        pictures = [_pixels(captioned(_scaled(picture, tile), text)) for text, picture in named]
        height = max(len(picture) for picture in pictures)
        strips.append(np.concatenate([np.pad(picture, ((0, height - len(picture)), (0, 0), (0, 0)))
                                      for picture in pictures], axis=1))
    widest = max(strip.shape[1] for strip in strips)
    padded = [np.pad(strip, ((0, 0), (0, widest - strip.shape[1]), (0, 0))) for strip in strips]
    return Image.fromarray(np.concatenate(padded, axis=0).astype(np.uint8))


def still_row(panels):
    """One labelled row of still pictures, [(label, picture), ...]."""
    if len(panels) == 1:
        label, picture = panels[0]
        return captioned(picture, label)
    (label_a, a), (label_b, b), *after = panels
    return _compose([(("", a, b), after)], label_a, label_b)


def still_sheet(rows):
    """still_row() per row of panels, stacked top to bottom on white."""
    pictures = [still_row(panels) for panels in rows]
    sheet = Image.new("RGB", (max(p.width for p in pictures), sum(p.height for p in pictures)), "white")
    top = 0
    for picture in pictures:
        sheet.paste(picture, (0, top))
        top += picture.height
    return sheet


def _scaled(picture, tile):
    if tile == 1.0:
        return picture
    return picture.resize((round(picture.width * tile), round(picture.height * tile)), Image.Resampling.BOX)


def sheet(rows, clear, label_a, label_b, gain=GAIN):
    """One picture: each (title, a, b) row as A | B | heatmap, each panel under
    a label bar, stacked, black-padded to the widest."""
    return _compose(list(zip(rows, _panel_rows(rows, clear, gain, None))), label_a, label_b)


@dataclass
class Cluster:
    """A group of changed pixels: its rect (x1, y1 exclusive), holes, size and strength."""

    x0: int
    y0: int
    x1: int
    y1: int
    holes: int
    size: int
    strength: int


def _grow(mask, radius):
    """mask with every set pixel widened by radius in each direction."""
    grown = mask
    for axis in (0, 1):
        widened = grown.copy()
        for step in range(1, radius + 1):
            lo, hi = [slice(None)] * 2, [slice(None)] * 2
            lo[axis], hi[axis] = slice(step, None), slice(None, -step)
            widened[tuple(lo)] |= grown[tuple(hi)]
            widened[tuple(hi)] |= grown[tuple(lo)]
        grown = widened
    return grown


def _root(parent, node):
    while parent[node] != node:
        parent[node] = parent[parent[node]]
        node = parent[node]
    return node


def _row_runs(row):
    """[start, end) of each run of set pixels in one mask row."""
    edges = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
    return list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))


def _components(mask):
    """8-connected labels of mask (0 is background), by joining runs row to row."""
    labels = np.zeros(mask.shape, dtype=np.int32)
    parent = [0]
    previous = []
    for y in range(mask.shape[0]):
        current = []
        above = 0
        for start, end in _row_runs(mask[y]):
            while above < len(previous) and previous[above][1] < start:
                above += 1
            touching, scan = [], above
            while scan < len(previous) and previous[scan][0] <= end:
                touching.append(previous[scan][2])
                scan += 1
            if touching:
                label = _root(parent, touching[0])
                for other in touching[1:]:
                    parent[_root(parent, other)] = label
            else:
                label = len(parent)
                parent.append(label)
            labels[y, start:end] = label
            current.append((start, end, label))
        previous = current
    roots = np.array([_root(parent, node) for node in range(len(parent))], dtype=np.int32)
    return roots[labels]


def window_sums(values, width, height):
    """Sum every width by height window of a 2-D array using an integral image."""
    total = np.pad(values.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)))
    return total[height:, width:] - total[:-height, width:] - total[height:, :-width] + total[:-height, :-width]


def _busiest_window(weight, wide, high):
    """Top-left (x, y) of the wide x high window of weight with the largest sum."""
    sums = window_sums(weight, wide, high)
    y, x = np.unravel_index(int(sums.argmax()), sums.shape)
    return int(x), int(y)


def _rect(xs, ys, weight, margin, max_side):
    """(x0, y0, x1, y1) around the pixels xs, ys, plus margin, clamped to weight's image.

    A cluster wider or taller than max_side is cut to the max_side window of
    it that holds the most weight, so one picture-wide cluster still gives a
    crop that can be looked at.
    """
    height, width = weight.shape
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    if x1 - x0 > max_side or y1 - y0 > max_side:
        wide, high = min(x1 - x0, max_side), min(y1 - y0, max_side)
        x0, y0 = _busiest_window(weight, wide, high)
        x1, y1 = x0 + wide, y0 + high
    return max(0, x0 - margin), max(0, y0 - margin), min(width, x1 + margin), min(height, y1 + margin)


def find_clusters(a, b, clear, count=4, margin=8, threshold=8, grow=3, max_side=64, crop=None):
    """The count most telling clusters of changed pixels between a and b.

    A pixel changed if any channel moved by more than threshold, or it is a
    hole (clear on one side only). Changed pixels within grow of each other
    are one cluster. Clusters with holes come first, the most holes first,
    then the rest by total difference. Each rect is the changed pixels'
    bounding box plus margin, clamped to the image; a cluster larger than
    max_side is cut to its strongest max_side window.

    The clusters are exclusive: one whose crop overlaps a stronger one's is
    dropped and the next taken, so no two crops show the same pixels. A
    cluster's crop is its rect, or crop(cluster) for a sheet that cuts a
    different box around it.
    """
    _same_size(a, b)
    pa, pb = _pixels(a), _pixels(b)
    diff = np.abs(pa - pb).max(axis=2)
    holes_a, holes_b = _holes(pa, pb, clear)
    holes = holes_a | holes_b
    changed = (diff > threshold) | holes
    if not changed.any():
        return []
    labels = _components(_grow(changed, grow))
    ys, xs = np.nonzero(changed)
    owner = labels[ys, xs]
    clusters = []
    for label in np.unique(owner):
        pick = owner == label
        cy, cx = ys[pick], xs[pick]
        weight = np.zeros(diff.shape, dtype=np.int64)
        weight[cy, cx] = diff[cy, cx] + 255 * holes[cy, cx]
        x0, y0, x1, y1 = _rect(cx, cy, weight, margin, max_side)
        clusters.append(Cluster(x0, y0, x1, y1, int(holes[cy, cx].sum()), int(pick.sum()), int(diff[cy, cx].sum())))
    clusters.sort(key=lambda c: (c.holes, c.strength), reverse=True)
    crop = crop or (lambda c: (c.x0, c.y0, c.x1, c.y1))
    kept, boxes = [], []
    for cluster in clusters:
        box = crop(cluster)
        if not any(_overlap(box, other) for other in boxes):
            kept.append(cluster)
            boxes.append(box)
        if len(kept) == count:
            break
    return kept


def _overlap(a, b):
    """Whether boxes a and b, each (x0, y0, x1, y1) with x1 and y1 exclusive, share a pixel."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def crop_sheet(entries, labels, zoom=ZOOM):
    """One picture of zoomed crops: per entry a row, per cluster the entry's
    pictures stacked top to bottom.

    entries is [(title, pictures, clusters)]; every cluster is headed with its
    title and where it was cut, and each crop sits under a bar naming its
    picture, `labels` holding one per picture. A crop over 512 px is zoomed
    less so the sheet stays a size a viewer opens.
    """
    if not labels or not all(labels) or any(len(pictures) != len(labels) for _t, pictures, _c in entries):
        raise ValueError("a crops sheet needs a label for each picture")
    font, cell_min, gap, bar = _font(), 150, 6, 36
    rows = []
    for title, pictures, clusters in entries:
        cells = []
        for cluster in clusters:
            box = (cluster.x0, cluster.y0, cluster.x1, cluster.y1)
            scale = max(1, min(zoom, 512 // max(cluster.x1 - cluster.x0, cluster.y1 - cluster.y0)))
            size = ((cluster.x1 - cluster.x0) * scale, (cluster.y1 - cluster.y0) * scale)
            cells.append((box, [p.convert("RGB").crop(box).resize(size, Image.NEAREST) for p in pictures]))
        if cells:
            rows.append((title, cells))
    heights = [bar + len(cells[0][1]) * (LABEL_BAR + max(c[1][0].size[1] for c in cells) + gap) for _t, cells in rows]
    widths = [sum(max(c[1][0].size[0], cell_min) + gap for c in cells) for _t, cells in rows]
    canvas = Image.new("RGB", (max(widths or [cell_min]), max(sum(heights), 1)), (24, 24, 24))
    draw, top = ImageDraw.Draw(canvas), 0
    for (title, cells), height in zip(rows, heights):
        left = 0
        for box, crops in cells:
            place = "x%d y%d  %dx%d" % (box[0], box[1], box[2] - box[0], box[3] - box[1])
            outlined_text(draw, (left, top), title, (255, 255, 255), font)
            outlined_text(draw, (left, top + 17), place, (200, 200, 200), font)
            width = max(crops[0].size[0], cell_min)
            below = top + bar
            for crop, label in zip(crops, labels):
                captioned_crop = captioned(crop, label, width)
                canvas.paste(captioned_crop, (left, below))
                below += captioned_crop.size[1] + gap
            left += width + gap
        top += height
    return canvas


def reference_crop_sheet(reference, a, b, count, label_reference, label_a, label_b, zoom=ZOOM):
    """Crops where a and b differ, with their reference above each pair."""
    _same_size(reference, a)
    _same_size(reference, b)
    clusters = find_clusters(a, b, None, count)
    if not clusters:
        raise ValueError("reference crops need images that differ")
    font, cell_min, gap, bar = _font(), 150, 6, 36
    cells = []
    for cluster in clusters:
        box = (cluster.x0, cluster.y0, cluster.x1, cluster.y1)
        scale = max(1, min(zoom, 512 // max(cluster.x1 - cluster.x0, cluster.y1 - cluster.y0)))
        size = ((cluster.x1 - cluster.x0) * scale, (cluster.y1 - cluster.y0) * scale)
        cells.append((box, [picture.convert("RGB").crop(box).resize(size, Image.NEAREST) for picture in (reference, a, b)]))
    height = bar + 3 * (LABEL_BAR + max(cell[1][0].size[1] for cell in cells)) + 2 * gap
    width = sum(max(cell[1][0].size[0], cell_min) + gap for cell in cells)
    canvas = Image.new("RGB", (width, height), (24, 24, 24))
    draw, left = ImageDraw.Draw(canvas), 0
    for box, crops in cells:
        place = "x%d y%d  %dx%d" % (box[0], box[1], box[2] - box[0], box[3] - box[1])
        outlined_text(draw, (left, 0), "largest difference", (255, 255, 255), font)
        outlined_text(draw, (left, 17), place, (200, 200, 200), font)
        width = max(crops[0].size[0], cell_min)
        top = bar
        for crop, label in zip(crops, (label_reference, label_a, label_b)):
            panel = captioned(crop, label, width)
            canvas.paste(panel, (left, top))
            top += panel.size[1] + gap
        left += width + gap
    return canvas


def crops_path(out):
    """Where the crops sheet for a sheet or video written to out goes."""
    return out.rsplit(".", 1)[0] + ".crops.png"


def _font():
    try:
        return ImageFont.load_default(size=14)
    except TypeError:
        return ImageFont.load_default()


def outlined_text(draw, xy, text, fill, font):
    """Draw text ringed in the opposite shade of its fill, so a label reads over any panel."""
    light = 0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2] >= 128
    draw.text(xy, text, fill=fill, font=font, stroke_width=1, stroke_fill=(0, 0, 0) if light else (255, 255, 255))


def captioned(picture, text, width=0):
    """Picture under one label bar per text line, on a canvas at least width wide.

    The default font has no Greek or multiplication sign, so labels are ASCII.
    """
    picture = picture.convert("RGB")
    lines = text.split("\n")
    bar = LABEL_BAR * len(lines)
    canvas = Image.new("RGB", (max(picture.width, width), picture.height + bar), (0, 0, 0))
    canvas.paste(picture, (0, bar))
    draw, font = ImageDraw.Draw(canvas), _font()
    for index, line in enumerate(lines):
        outlined_text(draw, (6, 3 + LABEL_BAR * index), line, (255, 255, 255), font)
    return canvas


def compose_frame(a, b, clear, gain, label_a, label_b, note=""):
    """A | B | heatmap under a bar naming each; the heatmap's label carries note."""
    _same_size(a, b)
    texts = ("A  " + label_a, "B  " + label_b, ("diff x%d  " % gain + note).strip())
    panels = (a, b, heatmap(a, b, clear, gain))
    return Image.fromarray(np.concatenate([_pixels(captioned(p, t)) for p, t in zip(panels, texts)], axis=1).astype(np.uint8))


def frame_note(index, dt_ms, stats):
    """A video frame's label: its index and time, so a frame can be named and rendered again, and how much changed."""
    return "frame %d  %d ms  changed %.1f%%" % (index, round(index * dt_ms), 100.0 * stats.changed / stats.total)


def frame_line(index, dt_ms, stats):
    """One CSV row: frame, time, changed share, mean abs diff, holes per side."""
    return "%d,%d,%.4f,%.4f,%d,%d" % (
        index,
        round(index * dt_ms),
        100.0 * stats.changed / stats.total,
        stats.mean_abs,
        stats.holes_a,
        stats.holes_b,
    )


def video_summary(all_stats, dt_ms):
    """One line about a whole video: the worst frame and the averages."""
    shares = [100.0 * s.changed / s.total for s in all_stats]
    worst = max(range(len(shares)), key=shares.__getitem__)
    return (
        "video: %d frames, changed share mean %.2f%% max %.2f%% (frame %d, %.1f s), "
        "mean abs diff %.3f/255, holes A peak %d, holes B peak %d"
        % (
            len(all_stats),
            sum(shares) / len(shares),
            shares[worst],
            worst,
            worst * dt_ms / 1000.0,
            sum(s.mean_abs for s in all_stats) / len(all_stats),
            max(s.holes_a for s in all_stats),
            max(s.holes_b for s in all_stats),
        )
    )


def worst_frames(all_stats, count):
    """Indices of the count frames that differ most: holes first, then changed pixels."""
    order = sorted(range(len(all_stats)), key=lambda i: (all_stats[i].holes_a + all_stats[i].holes_b, all_stats[i].changed), reverse=True)
    return sorted(order[:count])


def write_crops(entries, out, labels, zoom=ZOOM):
    """Save the crops sheet of entries unless nothing differs; True if written."""
    if not any(clusters for _t, _pictures, clusters in entries):
        print("no differences: no crops written")
        return False
    crop_sheet(entries, labels, zoom).save(out)
    return True


def write_video_crops(path_a, path_b, indices, out, clear, count, zoom, dt_ms, label_a, label_b):
    """A crops sheet of the given frames of two AVIs, one row per frame."""
    wanted = set(indices)
    picked = {}
    for name, path in (("a", path_a), ("b", path_b)):
        for index, raw in enumerate(read_video(path)[1]):
            if index in wanted:
                picked[(name, index)] = Image.fromarray(raw)
    entries = []
    for index in indices:
        a, b = picked[("a", index)], picked[("b", index)]
        title = "frame %d (%.1f s)" % (index, index * dt_ms / 1000.0)
        entries.append((title, [a, b], find_clusters(a, b, clear, count)))
    write_crops(entries, out, [label_a, label_b], zoom)


def compare_videos(path_a, path_b, out, csv_path, clear, gain, label_a, label_b, fps=None, crops=0, zoom=ZOOM):
    """Write the side-by-side mp4, the per-frame CSV and, with crops, the crops sheet.

    Returns the summary line.
    """
    fps_a, frames_a = read_video(path_a)
    fps_b, frames_b = read_video(path_b)
    if fps_a != fps_b:
        raise ValueError("frame rate %g vs %g: render both with the same --dt" % (fps_a, fps_b))
    dt_ms = 1000.0 / fps_a
    writer = VideoWriter(out, fps or fps_a)
    lines, all_stats = [CSV_HEADER], []
    try:
        for index, (raw_a, raw_b) in enumerate(zip(frames_a, frames_b)):
            a, b = Image.fromarray(raw_a), Image.fromarray(raw_b)
            stats = measure(a, b, clear)
            all_stats.append(stats)
            lines.append(frame_line(index, dt_ms, stats))
            picture = compose_frame(a, b, clear, gain, label_a, label_b, frame_note(index, dt_ms, stats))
            writer.add(picture)
    finally:
        writer.close()
    if not all_stats:
        raise ValueError("no frames to compare")
    if csv_path:
        with open(csv_path, "w") as handle:
            handle.write("\n".join(lines) + "\n")
    if crops:
        worst = worst_frames(all_stats, CROP_FRAMES)
        write_video_crops(path_a, path_b, worst, crops_path(out), clear, crops, zoom, dt_ms, label_a, label_b)
    return video_summary(all_stats, dt_ms)


def summary_line(label, stats):
    """One line of numbers for a render."""
    return "%s: changed %d/%d (%.2f%%), mean abs diff %.3f/255, holes A %d, holes B %d" % (
        label,
        stats.changed,
        stats.total,
        100.0 * stats.changed / stats.total,
        stats.mean_abs,
        stats.holes_a,
        stats.holes_b,
    )


def reference_line(label, stats):
    """The frame-mean line averages the frames' own p95 values."""
    columns = (*REFERENCE_SCORES, EDGE_SHARE)
    scores = ", ".join(f"{name} {cell}" for (_, name, _), cell in zip(columns, stats.cells(columns)))
    return f"{label}: {scores}"


def parse_reference_lines(text: str) -> dict[str, ReferenceStats]:
    """Read score lines by label, including captures with missing scores."""
    fields = {label.casefold(): field for field, label, _ in (*REFERENCE_SCORES, EDGE_SHARE)}
    scores = {}
    for line in text.splitlines():
        label, separator, cells = line.rpartition(": ")
        if not separator:
            continue
        values = {}
        for cell in cells.split(", "):
            name, _, value = cell.rpartition(" ")
            field = fields.get(name.casefold().replace("deltae76", "de76"))
            if field:
                values[field] = None if value == "-" else float(value)
        if values:
            scores[label] = ReferenceStats(**values)
    return scores


def reference_video(path, reference_dir, scale=None, heatmaps=None, keep=None, sink=None, first=0):
    """Score every AVI frame against ordered reference PNGs and return their
    mean. `scale` is the render's pixels per reference pixel, found from the
    first frame when None. `keep`, a dict of frame index to None, is filled
    with the (render, reference) pairs of those frames; `sink(fps, index,
    render, reference)` is called for every frame. The first `first` video
    frames are skipped, for references that cover only a later segment. A
    reference set that records its poses refuses a frame drawn elsewhere
    (reference_poses.checker)."""
    stands = reference_poses.checker(path, reference_dir)
    fps, frames = read_video(path)
    references = sorted(pathlib.Path(reference_dir).glob("*.png"))
    values = []
    for position, raw in enumerate(frames):
        index = position - first
        if index < 0:
            continue
        if index >= len(references):
            raise ValueError("more video frames than reference images")
        if stands is not None:
            stands(position, index)
        render = Image.fromarray(raw)
        reference = Image.open(references[index])
        if scale is None:
            scale = render.width // reference.width
        if scale != 1:
            reference = reference.resize((reference.width * scale, reference.height * scale), Image.Resampling.NEAREST)
        stats = reference_measure(render, reference)
        if sink is not None:
            sink(fps, index, render, reference)
        values.append(stats)
        if heatmaps is not None:
            captioned(reference_heatmap(render, reference), "dE76").save(heatmaps / ("%04d.png" % index))
        if keep is not None and index in keep:
            keep[index] = (render, reference)
    if len(values) != len(references):
        raise ValueError("more reference images than video frames")
    return values, ReferenceStats(**{
        field: sum(getattr(item, field) for item in values) / len(values)
        for field, _, _ in (*REFERENCE_SCORES, EDGE_SHARE)
    })


def write_reference_bake_sheet(reference_dir, bakes, scale, frame_indices, out, crops=0, own=None, sheet=None):
    """Score each (label, AVI) bake against the reference frames, write the
    sheet of `frame_indices` beside the reference (and, with crops, the places
    the first and last bake differ most; with `sheet`, reference_sheet of those
    frames there), and return a score line per bake.
    `own` maps a bake's label to the reference directory made with that
    bake's own settings; it is scored and shown as well."""
    own = own or {}
    kept, kept_own, lines = {}, {}, []
    for label, path in bakes:
        keep = {index: None for index in frame_indices}
        _frames, total = reference_video(path, reference_dir, scale, None, keep)
        kept[label] = keep
        lines.append(reference_line(label, total))
        if label in own:
            keep = {index: None for index in frame_indices}
            _frames, total = reference_video(path, own[label], scale, None, keep)
            kept_own[label] = keep
            lines.append(reference_line(label + " (own reference)", total))
    first = bakes[0][0]
    frames = [("frame %d" % index, kept[first][index][1],
               [(label, kept[label][index][0], kept_own[label][index][1] if label in kept_own else None) for label, _path in bakes])
              for index in frame_indices]
    reference_bake_sheet(frames).save(out, optimize=True)
    if sheet:
        reference_sheet([(title, [render for _label, render, _own in renders], reference) for title, reference, renders in frames],
                        [label for label, _path in bakes]).save(sheet, optimize=True)
    if crops:
        entries = []
        for title, reference, renders in frames:
            clusters = find_clusters(renders[0][1], renders[-1][1], None, crops)
            entries.append((title, [reference] + [render for _label, render, _own in renders], clusters))
        write_crops(entries, crops_path(out), ["reference"] + [label for label, _path in bakes], ZOOM)
    return lines


class ReferenceVideoWriter:
    """Packs reference_sheet's one-frame sheets into an mp4 through ffmpeg."""

    def __init__(self, out, label, fps=None):
        self.out, self.label, self.fps, self.video = out, label, fps, None

    def add(self, fps, index, render, reference):
        picture = reference_sheet([("frame %d" % index, [render], reference)], [self.label], tile=1.0)
        if self.video is None:
            self.video = VideoWriter(self.out, self.fps or fps)
        self.video.add(picture)

    def close(self):
        if self.video is not None:
            self.video.close()


def video_sheet(rows, out, label_a, label_b, fps, crop):
    """Synchronous video pairs as labelled rows, cropped identically, sampled into one GIF."""
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    from docs.figures import save_gif
    runs = [read_video(path) for _, a, b in rows for path in (a, b)]
    rate = runs[0][0]
    if any(other != rate for other, _ in runs):
        raise ValueError("video rows need the same frame rate")
    shown = []
    for frame, tiles in enumerate(zip(*(frames for _, frames in runs))):
        if int(frame * fps / rate) == int((frame - 1) * fps / rate) and frame > 0:
            continue
        pictures = [Image.fromarray(tile).crop(crop) if crop else Image.fromarray(tile) for tile in tiles]
        panels = [[(f"{title}: {label_a}", pictures[2 * row]),
                   (f"{title}: {label_b}", pictures[2 * row + 1])] for row, (title, _, _) in enumerate(rows)]
        shown.append(still_sheet(panels))
    save_gif(shown, out, 1000 / fps)


MATERIAL_PANEL_MIN = 180
MATERIAL_VIEWS = 4
MATERIAL_EMPTY = (24, 24, 24)
MATERIAL_CLASS_COLOURS = ((24, 24, 24), (60, 190, 110), (130, 150, 160),
                          (255, 180, 20), (230, 45, 80), (100, 120, 255), (190, 90, 220), (40, 205, 230))


def material_id_inputs(scene_path, object_name, poses_path, ids_dir, selectors=()):
    """Verified reference and captured material maps for a scene renderer."""
    from functools import partial
    from types import SimpleNamespace

    from r3d.ray_query import RayQuery
    from r3d.reference_render import drawn_hits

    source, job, bundle, texture_pack, placement = material_ids.drawn_assets(scene_path, object_name)
    root = pathlib.Path(ids_dir)
    capture_log = root / 'capture.poses.csv'
    _, _, lens, _, logged = reference_poses.capture_poses(capture_log)
    check = reference_poses.checker(root / 'capture', pathlib.Path(poses_path).parent, poses_path, lens=lens)
    if check is None:
        raise ValueError('reference poses are missing')
    for frame in range(len(logged)):
        check(frame, frame)
    drawn_objects = set() if (material_ids.EXCLUDE, material_ids.NOT_DRAWN) in selectors else None
    drawn, textured = material_ids.drawn_ids(root, bundle, source, placement, texture_pack,
                                             drawn_objects=drawn_objects)
    views = reference_poses.capture_views(capture_log)
    source.intersector = RayQuery(source.p, source.tri_v, hit_filter=source.alpha_test)
    double_materials = [source.names.index(name) for name in job.settings.double_sided]
    query = SimpleNamespace(first_hit=partial(drawn_hits, source, double_materials))
    references, objects = material_ids.source_ids(source, query, views, placement)
    excluded, totals = None, []
    if selectors:
        excluded = material_ids.exclusion_ids(source, references, objects, selectors, drawn_objects or ())
        totals = material_ids.material_exclusions(references, objects, excluded, selectors, source)
    has_texture = [texture is not None for texture in source.textures]
    return references, drawn, textured, source.names, has_texture, (excluded, totals)


def material_id_sheet(references, drawn, textured, names, has_texture, out, reference=None,
                      views=MATERIAL_VIEWS, crops=0, *, selectors=(), exclusions=(None, ())):
    """Worst material disagreements, their shared material palette and per-material CSV totals."""
    from docs.figures import index_hue

    if not references or len(references) != len(drawn) or len(drawn) != len(textured) or views < 1:
        raise ValueError('material comparison needs matching frames and positive --views')
    excluded, excluded_rows = exclusions
    if excluded is None:
        excluded = [None] * len(references)
    classes = [material_ids.diff_classes(ref, own, pattern, has_texture, skip)
               for ref, own, pattern, skip in zip(references, drawn, textured, excluded)]
    arguments = shlex.join([arg for selector in selectors for arg in selector])
    header = 'Exclusions: ' + (arguments or '(none)')
    header = header.replace('\r', r'\r').replace('\n', r'\n')
    header_width = _font().getbbox(header)[2] + LABEL_BAR
    ranked = sorted(range(len(classes)), key=lambda i: -np.isin(classes[i], material_ids.DISAGREEMENTS).sum())[:views]
    palette = np.array([MATERIAL_EMPTY] + [index_hue(i, byte=True) for i in range(len(names))], dtype=np.uint8)
    class_palette = np.asarray(MATERIAL_CLASS_COLOURS, dtype=np.uint8)
    rows, crop_entries, shown = [], [], set()
    labels = ['reference materials', 'drawn materials', 'diff classes']
    if reference:
        labels.insert(0, 'reference shaded')
    for frame in ranked:
        ref, own, diff = references[frame], drawn[frame], classes[frame]
        shown.update(int(i) for i in np.unique(np.concatenate([ref.ravel(), own.ravel()])) if i >= 0)
        pictures = [Image.fromarray(palette[ref + 1]), Image.fromarray(palette[own + 1]),
                    Image.fromarray(class_palette[diff])]
        if reference:
            path = pathlib.Path(reference) / f'{frame:04d}.png'
            if not path.is_file():
                raise ValueError(f'missing reference image for frame {frame}: {path}')
            with Image.open(path) as image:
                shade = image.convert('RGB').resize(pictures[0].size)
            pictures.insert(0, shade)
        width = max(MATERIAL_PANEL_MIN, pictures[0].width)
        rows.append([(f'{frame}: {label}', captioned(picture, '', width))
                     for label, picture in zip(labels, pictures)])
        if crops:
            empty, plain = np.asarray(MATERIAL_EMPTY, dtype=np.uint8), class_palette[material_ids.AGREE_PLAIN]
            reference_mask = np.where((ref == material_ids.EMPTY)[..., None], empty, plain)
            blank = (own == material_ids.EMPTY) & (diff != material_ids.EXCLUDED)
            drawn_mask = np.where(blank[..., None], empty, plain)
            drawn_mask[np.isin(diff, [material_ids.MISS, material_ids.WRONG_MATERIAL])] = HOLE_RED
            clusters = find_clusters(Image.fromarray(reference_mask), Image.fromarray(drawn_mask),
                                     MATERIAL_EMPTY, count=crops)
            crop_entries.append((f'frame {frame}', pictures, clusters))
    canvas = captioned(still_sheet(rows), header, header_width)
    legend = [(names[i], tuple(palette[i + 1])) for i in sorted(shown)]
    legend += list(zip(material_ids.CLASS_NAMES, MATERIAL_CLASS_COLOURS))
    result = Image.new('RGB', (canvas.width, canvas.height + len(legend) * LABEL_BAR), 'white')
    result.paste(canvas, (0, 0))
    painter = ImageDraw.Draw(result)
    for row, (name, colour) in enumerate(legend):
        y = canvas.height + row * LABEL_BAR
        painter.rectangle((0, y, LABEL_BAR, y + LABEL_BAR - 1), fill=colour)
        painter.text((LABEL_BAR + 4, y), name, fill='black', font=_font())
    out = pathlib.Path(out)
    result.save(out)
    reports = (
        ('.csv', ['material', 'name', *material_ids.CLASS_NAMES],
         material_ids.material_table(references, drawn, classes, names)),
        ('.confusions.csv', ['reference_material', 'drawn_material', 'pixels'],
         material_ids.material_confusions(references, drawn, classes)),
        ('.excluded.csv', ['selector', 'object', 'name', 'material', 'pixels'], excluded_rows),
    )
    for suffix, fields, totals in reports:
        with out.with_suffix(suffix).open('w', newline='', encoding='utf-8') as handle:
            handle.write(f'# {header}\n')
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(totals)
    crop_out = pathlib.Path(crops_path(str(out)))
    if any(clusters for _title, _pictures, clusters in crop_entries):
        captioned(crop_sheet(crop_entries, labels), header, header_width).save(crop_out)
    else:
        crop_out.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--summary")
    parser.add_argument("--clear", type=parse_rgb)
    parser.add_argument("--row", nargs=3, action="append", metavar=("LABEL", "A", "B"))
    parser.add_argument("--reference-row", nargs=3, action="append", metavar=("LABEL", "RENDER", "REFERENCE"))
    parser.add_argument("--reference-crops", nargs=3, metavar=("REFERENCE", "A", "B"))
    parser.add_argument("--reference-stills", nargs=4, metavar=("TITLE", "REFERENCE", "A", "B"))
    parser.add_argument("--reference-video", nargs=2, metavar=("VIDEO", "REFERENCE_DIR"))
    parser.add_argument("--reference-scale", type=int, help="render pixels per reference pixel; default from the first frame")
    parser.add_argument("--reference-first", type=int, default=0, help="video frames to skip before the reference images begin")
    parser.add_argument("--reference-mp4", metavar="MP4", help="with --reference-video, the sheet of every frame as a video")
    parser.add_argument("--reference-bakes", metavar="REFERENCE_DIR",
                        help="the reference PNGs the --bake videos are scored against; --out is then their sheet")
    parser.add_argument("--bake", nargs=2, action="append", metavar=("LABEL", "VIDEO"))
    parser.add_argument("--bake-reference", nargs=2, action="append", metavar=("LABEL", "REFERENCE_DIR"),
                        help="the reference made with that --bake's own settings, scored and shown beside the common one")
    parser.add_argument("--still-column", nargs=2, action="append", metavar=("LABEL", "FILE"),
                        help="a labelled column of still pixels; at least two columns")
    parser.add_argument("--angle-column", nargs=2, action="append", metavar=("LABEL", "DIR"),
                        help="a column of the --out normal-angle sheet: appearance_simplify.py --score --angle-dir's output")
    parser.add_argument("--heatmap-dir")
    parser.add_argument("--reference-sheet", metavar="PNG",
                        help="with --reference-video or --reference-bakes, one sheet of --sheet-frames")
    parser.add_argument("--sheet-frames", default="2,4", help="comma-separated video frame indices for --reference-sheet")
    parser.add_argument("--video-row", nargs=3, action="append", metavar=("LABEL", "A", "B"))
    parser.add_argument("--crop-box", nargs=4, type=int, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    parser.add_argument("--video", nargs=2, metavar=("A.avi", "B.avi"))
    parser.add_argument("--csv")
    parser.add_argument("--fps", type=float)
    parser.add_argument("--label-a", help="what A shows; required with --row, --video and the reference sheet or mp4")
    parser.add_argument("--label-b", help="what B shows; required with --row and --video")
    parser.add_argument("--crops", type=int, default=0)
    parser.add_argument('--material-ids', nargs=4, metavar=('SCENE', 'OBJECT', 'POSES', 'IDS_DIR'))
    for option, metavar, parse, help_text in (
        (material_ids.EXCLUDE_MATERIAL, 'GLOB', str, 'exclude matching source materials'),
        (material_ids.EXCLUDE_OBJECT, 'GLOB', str, 'exclude matching source objects'),
        (material_ids.EXCLUDE, 'SELECTOR', material_ids.selector, material_ids.SELECTOR_HELP),
    ):
        parser.add_argument(option, metavar=metavar, dest='selectors', action='append', default=[],
                            type=lambda value, option=option, parse=parse: (option, parse(value)), help=help_text)
    parser.add_argument('--reference', metavar='DIR')
    parser.add_argument('--views', type=int, default=MATERIAL_VIEWS)
    args = parser.parse_args()
    if args.material_ids:
        *inputs, exclusions = material_id_inputs(*args.material_ids, selectors=args.selectors)
        material_id_sheet(*inputs, args.out, reference=args.reference, views=args.views, crops=args.crops,
                          selectors=args.selectors, exclusions=exclusions)
        return

    if args.selectors:
        parser.error('exclusion options require --material-ids')

    if (args.row or args.video or args.reference_crops or args.reference_stills) and not (args.label_a and args.label_b):
        parser.error("--label-a and --label-b are required: every panel is labelled")
    if args.reference_video and (args.reference_sheet or args.reference_mp4) and not args.label_a:
        parser.error("--label-a, naming the render, is required with --reference-sheet or --reference-mp4")
    if args.video_row:
        if not args.label_a or not args.label_b or not args.fps:
            parser.error("--video-row needs --label-a, --label-b and --fps")
        video_sheet(args.video_row, args.out, args.label_a, args.label_b, args.fps, args.crop_box)
        return
    if args.still_column:
        if len(args.still_column) < 2:
            parser.error("--still-column needs at least two columns")
        panels = []
        for label, path in args.still_column:
            with Image.open(path) as picture:
                panels.append((label, picture.convert("RGB")))
        still_row(panels).save(args.out, optimize=True)
        return
    if args.angle_column:
        angle_sheet(args.angle_column).save(args.out, optimize=True)
        return
    if args.video:
        line = compare_videos(*args.video, args.out, args.csv, args.clear, GAIN, args.label_a, args.label_b, args.fps, args.crops, ZOOM)
        print(line)
        if args.summary:
            with open(args.summary, "a") as handle:
                handle.write(line + "\n")
        return
    if args.reference_bakes:
        if not args.bake:
            parser.error("--reference-bakes needs at least one --bake")
        indices = [int(index) for index in args.sheet_frames.split(",")]
        lines = write_reference_bake_sheet(args.reference_bakes, args.bake, args.reference_scale, indices, args.out, args.crops,
                                            dict(args.bake_reference or []), args.reference_sheet)
        print("\n".join(lines))
        if args.summary:
            with open(args.summary, "a") as handle:
                handle.write("\n".join(lines) + "\n")
        return
    if args.reference_stills:
        title, *paths = args.reference_stills
        reference, a, b = (Image.open(path).convert("RGB") for path in paths)
        reference_sheet([(title, [a, b], reference)], [args.label_a, args.label_b]).save(args.out, optimize=True)
        if args.crops:
            out = pathlib.Path(args.out)
            reference_crop_sheet(reference, a, b, args.crops, "reference", args.label_a, args.label_b).save(
                out.with_suffix(".crops.png"), optimize=True)
        return

    if not args.row and not args.reference_row and not args.reference_video and not args.reference_crops:
        parser.error("--row, --reference-row, --reference-bakes or --video is required")

    if args.reference_crops:
        reference, a, b = (Image.open(path) for path in args.reference_crops)
        reference_crop_sheet(reference, a, b, args.crops, "reference", args.label_a, args.label_b).save(args.out, optimize=True)
        return

    if args.reference_row:
        heatmaps = None if args.heatmap_dir is None else pathlib.Path(args.heatmap_dir)
        if heatmaps is not None:
            heatmaps.mkdir(parents=True, exist_ok=True)
        lines = []
        for label, render_path, reference_path in args.reference_row:
            render, reference = Image.open(render_path), Image.open(reference_path)
            stats = reference_measure(render, reference)
            lines.append(reference_line(label, stats))
            if heatmaps is not None:
                captioned(reference_heatmap(render, reference), "dE76").save(heatmaps / (label + ".png"))
        print("\n".join(lines))
        if args.summary:
            with open(args.summary, "a") as handle:
                handle.write("\n".join(lines) + "\n")
        if not args.row:
            return

    if args.reference_video:
        if args.reference_scale is not None and args.reference_scale < 1:
            parser.error("--reference-scale must be positive")
        heatmaps = None if args.heatmap_dir is None else pathlib.Path(args.heatmap_dir)
        if heatmaps is not None:
            heatmaps.mkdir(parents=True, exist_ok=True)
        keep = {int(index): None for index in args.sheet_frames.split(",")} if args.reference_sheet else None
        video = ReferenceVideoWriter(args.reference_mp4, args.label_a, args.fps) if args.reference_mp4 else None
        try:
            frames, total = reference_video(*args.reference_video, args.reference_scale, heatmaps, keep,
                                            None if video is None else video.add, args.reference_first)
        finally:
            if video is not None:
                video.close()
        if keep is not None:
            sheet_rows = [("frame %d" % index, [pair[0]], pair[1]) for index, pair in keep.items() if pair]
            reference_sheet(sheet_rows, [args.label_a]).save(args.reference_sheet, optimize=True)
        if args.csv:
            with open(args.csv, "w", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(("frame", *(field for field, _, _ in REFERENCE_SCORES)))
                writer.writerows((index, *stats.cells(missing="")) for index, stats in enumerate(frames))
        lines = [reference_line("frame %d" % index, stats) for index, stats in enumerate(frames)]
        lines.append(reference_line("frames mean", total))
        print("\n".join(lines))
        if args.summary:
            with open(args.summary, "a") as handle:
                handle.write("\n".join(lines) + "\n")
        if not args.row:
            return

    rows = [(label, Image.open(a), Image.open(b)) for label, a, b in args.row]
    sheet(rows, args.clear, args.label_a, args.label_b).save(args.out)
    if args.crops:
        entries = [(label, [a, b], find_clusters(a, b, args.clear, args.crops)) for label, a, b in rows]
        write_crops(entries, crops_path(args.out), [args.label_a, args.label_b], ZOOM)
    lines = [summary_line(label, measure(a, b, args.clear)) for label, a, b in rows]
    print("\n".join(lines))
    if args.summary:
        with open(args.summary, "a") as handle:
            handle.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

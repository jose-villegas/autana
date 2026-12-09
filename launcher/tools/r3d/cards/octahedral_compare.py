#!/usr/bin/env python3
"""Compare a prototype's crossed-card impostor with octahedral ones of several grid sides.

Each --match substring picks source objects; objects whose names differ only in a trailing number are one
prototype, measured at its first object. Each --material names a prototype by the material most of its first
object's triangles use, for sources whose object names say nothing. Every impostor is swept as the far level is, against the object's own
source triangles, over the scene camera's region. Writes compare.csv, compare.md and crops.png under --out.
"""

import argparse
import csv
from pathlib import Path
import re
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from r3d.cards.impostor import IMPOSTOR_MAX_DEVIATION_PX, make_impostor, measured_switch, shape_sphere  # noqa: E402
from r3d.cards.impostor_sweep import colour_ids  # noqa: E402
from r3d.cards.octahedral import UP_AXIS, make_view_impostor  # noqa: E402
from r3d.cards.switch_inputs import bake_inputs  # noqa: E402
from r3d.geometry import compact  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer, world_placement  # noqa: E402
from r3d.light import AlphaTest  # noqa: E402
from r3d.mesh_import import REPO  # noqa: E402
from r3d.mesh_source import load_source  # noqa: E402
from r3d.objects.instances import Instance, place  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.texture import texture_asset  # noqa: E402

DEFAULT_SIDES = (2, 4, 8, 12, 16)
CROSSED = 'crossed'
FIELDS = ('prototype', 'method', 'side', 'hemi', 'page_bytes', 'triangles', 'deviation', 'pop', 'pixels', 'iou',
          'wrong_order', 'deviation_px', 'pop_px')
TRAILING_NUMBER = re.compile(r'_\d+$')
LABEL_GAP = 6
CROP_HEIGHT = 96
CANVAS = '#20242b'
INK = '#f0f3f5'
WRONG_ORDER = (246, 94, 74)


def prototypes(src, matches, materials):
    """(name, object id) of each prototype: the first object of every name, trailing number dropped, that a match
    picks, then the first object drawn mostly in each named material, in source order."""
    picked = {}
    for index, name in enumerate(src.object_names):
        if any(match in name for match in matches):
            picked.setdefault(TRAILING_NUMBER.sub('', name), index)
    if materials:
        main = np.bincount(src.tri_o * len(src.names) + src.tri_m, minlength=len(src.object_names) * len(src.names))
        main = main.reshape(len(src.object_names), len(src.names)).argmax(axis=1)
        for material in materials:
            owners = np.flatnonzero(np.asarray(src.names)[main] == material)
            if len(owners):
                picked.setdefault(material, int(owners[0]))
    return list(picked.items())


def carved_object(src, object_id):
    points, triangles = compact(src.p, src.tri_v[src.tri_o == object_id])
    copy = Instance(str(object_id), np.eye(3), np.zeros(3), False, 0.0)
    return dict(copies=[(copy, None)], positions=points), (points, triangles)


def projected_px(model_units, pixels, radius):
    """Model units at a copy whose sphere spans `pixels`, as the sweep states its card deviation."""
    return model_units * pixels / (2 * radius)


def switch_px(rows, *errors):
    """The largest height whose errors all stay within a pixel."""
    passing = [row['pixels'] for row in rows if all(row[error] <= IMPOSTOR_MAX_DEVIATION_PX for error in errors)]
    return max(passing, default=None)


def measure(src, carved, level, impostor, scene, query, tolerance, size, placement, details):
    _, radius = shape_sphere(carved)
    object_id = int(carved['copies'][0][0].object_name)
    _, sweep = measured_switch(src, carved, impostor, scene, query, {object_id: lambda _tolerance: level}, tolerance,
                               size=size, placement=placement, details=details)
    return radius, sweep


def compare(src, scene, job, name, object_id, sides, query, size, tolerance, placement):
    carved, level = carved_object(src, object_id)
    camera = scene.camera.component
    centre, _ = shape_sphere(carved)
    world = centre if placement is None else place(centre[None], placement.matrix, placement.position)[0]
    # Eyes that never fall below the prototype's centre need only the upper half of the octahedron.
    hemi = bool(np.asarray(camera.region)[0][UP_AXIS] >= world[UP_AXIS])
    keep_alpha, seed = job.settings.alpha_keep, job.settings.seed
    methods = []
    crossed = make_impostor(src, carved, keep_alpha, seed)
    if crossed is not None:
        page_bytes = sum(len(texture_asset.pack_ltex(page)) for page in crossed.shape['pages'])
        methods.append((CROSSED, 0, crossed, 0.0, page_bytes))
    for side in sides:
        made = make_view_impostor(src, carved, keep_alpha, seed, side, hemi)
        if made is not None:
            impostor, pop, page_bytes = made
            methods.append((f'octahedral {side}', side, impostor, pop, page_bytes))
    rows, crops = [], {}
    for method, side, impostor, pop, page_bytes in methods:
        details = {}
        radius, sweep = measure(src, carved, level, impostor, scene, query, tolerance, size, placement, details)
        crops[method] = {pixels: detail.crop for pixels, detail in details.items()}
        for row in sweep:
            rows.append(dict(prototype=name, method=method, side=side, hemi=hemi, page_bytes=page_bytes,
                             triangles=len(impostor.shape['tris']), deviation=impostor.deviation, pop=pop,
                             pixels=row.pixels, iou=row.iou, wrong_order=row.wrong_order,
                             deviation_px=row.deviation_px, pop_px=projected_px(pop, row.pixels, radius)))
    return rows, crops


def summary(rows):
    """Per prototype: each method's one-pixel switch with its IoU and bytes, then the fewest views whose pop stays
    within a pixel at each height."""
    lines = ['# Octahedral vs crossed-card impostors', '',
             f'Switch: the largest height (px) where the deviation, and for a view grid its pop, are at most '
             f'{IMPOSTOR_MAX_DEVIATION_PX:g} panel px. IoU and wrong-order pixels are against the source at that height.']
    for prototype in dict.fromkeys(row['prototype'] for row in rows):
        mine = [row for row in rows if row['prototype'] == prototype]
        methods = list(dict.fromkeys(row['method'] for row in mine))
        hemi = mine[0]['hemi']
        lines += ['', f'## {prototype}', '', f'{"Hemi" if hemi else "Full"} octahedral grid.', '',
                  '| Method | Views | Mask bytes | Switch (px) | IoU there | Wrong order there |',
                  '|---|---:|---:|---:|---:|---:|']
        for method in methods:
            sweep = [row for row in mine if row['method'] == method]
            errors = ('deviation_px',) if method == CROSSED else ('deviation_px', 'pop_px')
            switch = switch_px(sweep, *errors)
            at = next((row for row in sweep if row['pixels'] == switch), None)
            side = sweep[0]['side']
            views = 1 if method == CROSSED else side * side
            lines.append(f'| {method} | {views} | {sweep[0]["page_bytes"]} | {switch if switch else "none"} | '
                         f'{"" if at is None else f"{at["iou"]:.3f}"} | {"" if at is None else at["wrong_order"]} |')
        heights = sorted({row['pixels'] for row in mine}, reverse=True)
        grids = [method for method in methods if method != CROSSED]
        lines += ['', 'IoU against the source at each height; for each view grid, its pop in panel px after the IoU.', '',
                  '| Height (px) | ' + ' | '.join(methods) + ' | Fewest views, pop within 1 px (mask bytes) |',
                  '|---:|' + '---:|' * len(methods) + '---:|']
        for pixels in heights:
            at = {row['method']: row for row in mine if row['pixels'] == pixels}
            cells = []
            for method in methods:
                row = at.get(method)
                cells.append('' if row is None else f"{row['iou']:.3f}" if method == CROSSED else
                             f"{row['iou']:.3f} ({row['pop_px']:.2f})")
            fits = [at[method] for method in grids if method in at and at[method]['pop_px'] <= IMPOSTOR_MAX_DEVIATION_PX]
            best = min(fits, key=lambda row: row['side'], default=None)
            fewest = 'none swept' if best is None else f"{best['side'] ** 2} ({best['page_bytes']})"
            lines.append(f'| {pixels} | ' + ' | '.join(cells) + f' | {fewest} |')
    return '\n'.join(lines) + '\n'


def crop_sheet(path, sheets):
    """Per prototype, at its largest swept height: the source, then each method, wrong-order pixels in red."""
    font = ImageFont.load_default()
    _, top, _, bottom = font.getbbox('Ag')
    line = bottom - top + LABEL_GAP
    strips = []
    for prototype, crops in sheets:
        methods = [method for method in crops if crops[method]]
        if not methods:
            continue
        pixels = max(crops[methods[0]])
        source, *_rest, object_id = crops[methods[0]][pixels]
        panels = [('source', colour_ids(source, object_id))]
        for method in methods:
            if pixels in crops[method]:
                _, _, actual, wrong, _ = crops[method][pixels]
                tinted = colour_ids(actual, object_id)
                tinted[wrong] = WRONG_ORDER
                panels.append((method, tinted))
        strips.append((f'{prototype} | {pixels} px', panels))
    if not strips:
        return
    widths = [[max(1, round(image.shape[1] * CROP_HEIGHT / image.shape[0])) for _, image in panels] for _, panels in strips]
    width = max(sum(w + LABEL_GAP for w in row) + LABEL_GAP for row in widths)
    height = len(strips) * (CROP_HEIGHT + 2 * line + LABEL_GAP) + LABEL_GAP
    sheet = Image.new('RGB', (max(width, 640), height), CANVAS)
    draw = ImageDraw.Draw(sheet)
    y = LABEL_GAP
    for (title, panels), row in zip(strips, widths):
        draw.text((LABEL_GAP, y), title, fill=INK, font=font)
        x = LABEL_GAP
        for (label, image), w in zip(panels, row):
            draw.text((x, y + line), label, fill=INK, font=font)
            sheet.paste(Image.fromarray(image).resize((w, CROP_HEIGHT), Image.Resampling.NEAREST), (x, y + 2 * line))
            x += w + LABEL_GAP
        y += CROP_HEIGHT + 2 * line + LABEL_GAP
    sheet.save(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object', required=True)
    parser.add_argument('--match', action='append', default=[])
    parser.add_argument('--material', action='append', default=[])
    parser.add_argument('--sides', default=','.join(map(str, DEFAULT_SIDES)))
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if out.is_relative_to(REPO):
        parser.error('--out must be outside the repository')
    scene = load_scene(args.scene)
    job = scene_mesh_renderer(scene, args.object)
    if job is None:
        parser.error('--object must name a mesh renderer')
    if not args.match and not args.material:
        parser.error('give a --match or a --material')
    if scene.camera is None or scene.camera.component.region is None:
        parser.error('the scene camera needs a region')
    sides = tuple(int(side) for side in args.sides.split(','))
    src = load_source(job.settings)
    query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, job.settings.alpha_keep))
    placement = world_placement(scene, job.object) if job.object is not None else None
    size, tolerance, _ = bake_inputs()
    out.mkdir(parents=True, exist_ok=True)
    rows, sheets = [], []
    with (out / 'compare.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for name, object_id in prototypes(src, args.match, args.material):
            print(f'{name}: measuring', flush=True)
            found, crops = compare(src, scene, job, name, object_id, sides, query, size, tolerance, placement)
            writer.writerows(found)
            stream.flush()
            rows += found
            sheets.append((name, crops))
            (out / 'compare.md').write_text(summary(rows), encoding='utf-8')
    crop_sheet(out / 'crops.png', sheets)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

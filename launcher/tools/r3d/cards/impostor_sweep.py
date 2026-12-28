#!/usr/bin/env python3
"""Report where a scene renderer's carved copies can switch to impostors.

Writes switch.md, switch.csv and crops.png under --out. Each --shape
substring matches a carved shape's first copy.
"""

import argparse
import csv
from dataclasses import asdict
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from r3d.cards.impostor import BACKGROUND_ID, IMPOSTOR_MAX_DEVIATION_PX, SwitchRow  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer  # noqa: E402
from r3d.mesh_import import REPO, bake_geometry  # noqa: E402

FIELDS = ('shape', 'depth_error', 'switch_px', 'pixels', 'iou', 'level_iou', 'wrong_order', 'level_wrong_order',
          'pass', 'summed_iou', 'summed_level_iou', 'summed_wrong_order', 'summed_level_wrong_order', 'summed_pass',
          'deviation_px', 'source_pixels', 'summed_source_pixels', 'switches', 'distance_min', 'distance_max')
PANELS = ('Source', 'Drawn level', 'Impostor', 'Impostor wrong order')
MIN_CROP_HEIGHT = 96
LABEL_GAP = 6
CANVAS = '#20242b'
INK = '#f0f3f5'
BACKGROUND = (21, 24, 30)
NEIGHBOUR = (108, 116, 128)
COPY = (112, 200, 219)
WRONG_ORDER = (246, 94, 74)


def report_tables(out, shapes, details):
    lines = ['# Impostor switch sweep', '', 'Eye distances are in source units.', '',
             'Each height compares the impostor with the level the copy draws there. The switch is the largest height',
             f'where the card deviation is at most {IMPOSTOR_MAX_DEVIATION_PX:g} panel px, IoU from summed intersections and',
             'unions meets or exceeds that level and summed wrong-order pixels are no higher. Each sum covers that',
             'height and smaller rows and must include visible source pixels for a switch.',
             'Cards alone require a switch at every measured height and acceptable deviation at every height.']
    with (out / 'switch.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for shape in shapes:
            name, depth, switch = (shape[key] for key in ('shape', 'depth', 'switch_px'))
            title = name.replace('\n', ' ')
            lines += ['', f'## {title}', '', f'Depth error {depth:.4g} source units.']
            lines += ['', '| Height (px) | Impostor IoU | Level IoU | Impostor wrong order | Level wrong order |'
                      ' Pass | Summed impostor IoU | Summed level IoU | Summed impostor wrong order |'
                      ' Summed level wrong order | Summed pass | Card deviation (panel px) | Source pixels |'
                      ' Summed source pixels | Switches | Eye distance |',
                      '|---:|---:|---:|---:|---:|:---:|---:|---:|---:|---:|:---:|---:|---:|---:|:---:|---:|']
            for entry in shape['sweep']:
                row = SwitchRow(**entry)
                distances = details[name][row.pixels].distances
                near, far = min(distances), max(distances)
                passed = row.passes()
                summed_pass, switches = row.summed_passes(), row.switches()
                writer.writerow(dict(shape=name, depth_error=depth, switch_px=switch, **asdict(row), **{'pass': passed},
                                     summed_pass=summed_pass, switches=switches, distance_min=near, distance_max=far))
                agreement = 'yes' if row.measured() else 'no evidence'
                decision = 'no' if row.measured() and not switches else agreement
                lines.append(f'| {row.pixels} | {row.iou:.3f} | {row.level_iou:.3f} | {row.wrong_order} | '
                             f'{row.level_wrong_order} | {agreement if passed else "no"} | {row.summed_iou:.3f} | '
                             f'{row.summed_level_iou:.3f} | {row.summed_wrong_order} | {row.summed_level_wrong_order} | '
                             f'{agreement if summed_pass else "no"} | {row.deviation_px:.2f} | '
                             f'{row.source_pixels} | {row.summed_source_pixels} | {decision} | '
                             f'{near:.4g}–{far:.4g} |')
            verdict = ('No switch: keeps its geometry.' if switch is None else
                       f'Cards only, {shape["dropped_triangles"]} level triangles and '
                       f'{shape["dropped_bytes"]} bytes dropped.' if shape.get('cards_only') else f'Switch at {switch} px.')
            lines += ['', verdict]
    (out / 'switch.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def colour_ids(ids, object_id):
    rgb = np.full((*ids.shape, len(BACKGROUND)), BACKGROUND, dtype=np.uint8)
    rgb[ids != BACKGROUND_ID] = NEIGHBOUR
    rgb[ids == object_id] = COPY
    return rgb


def report_crops(path, shapes, details):
    strips = []
    for shape in shapes:
        name, switch = shape['shape'], shape['switch_px']
        heights = [step['pixels'] for step in shape['sweep']]
        if switch is None:
            selected = heights[:1]
        else:
            step = heights.index(switch)
            selected = heights[max(0, step - 1):step + 1][::-1]
        for pixels in selected:
            source, level, actual, wrong, object_id = details[name][pixels].crop
            tinted = colour_ids(actual, object_id)
            tinted[wrong] = WRONG_ORDER
            images = (colour_ids(source, object_id), colour_ids(level, object_id), colour_ids(actual, object_id), tinted)
            strips.append((f'{name} | {pixels} px', images))
    font = ImageFont.load_default()
    _, top, _, bottom = font.getbbox('Ag')
    line_height = bottom - top + LABEL_GAP
    labels = [title for title, _ in strips] or ['No measured views']
    crop_height = max([MIN_CROP_HEIGHT] + [images[0].shape[0] for _, images in strips])
    widths = [max(1, round(images[0].shape[1] * crop_height / images[0].shape[0])) for _, images in strips]
    panel_width = max([round(font.getlength(label)) for label in PANELS] + widths)
    panel_stride = panel_width + LABEL_GAP
    strip_height = crop_height + line_height + LABEL_GAP
    width = max(len(PANELS) * panel_stride + LABEL_GAP, round(max(map(font.getlength, labels))) + 2 * LABEL_GAP)
    height = LABEL_GAP + line_height + max(1, len(strips)) * strip_height
    sheet = Image.new('RGB', (width, height), CANVAS)
    draw = ImageDraw.Draw(sheet)
    if not strips:
        draw.text((LABEL_GAP, LABEL_GAP), labels[0], fill=INK, font=font)
    else:
        for column, panel in enumerate(PANELS):
            draw.text((LABEL_GAP + column * panel_stride, LABEL_GAP), panel, fill=INK, font=font)
        for row, (title, images) in enumerate(strips):
            y = LABEL_GAP + line_height + row * strip_height
            draw.text((LABEL_GAP, y), title, fill=INK, font=font)
            for column, image in enumerate(images):
                panel = Image.fromarray(image).resize((widths[row], crop_height), Image.Resampling.NEAREST)
                sheet.paste(panel, (LABEL_GAP + column * panel_stride, y + line_height))
    sheet.save(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--shape', action='append', default=[])
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if out.is_relative_to(REPO):
        parser.error('--out must be outside the repository')
    scene = load_scene(args.scene)
    job = scene_mesh_renderer(scene, args.object)
    if job is None:
        parser.error('--object must name a mesh renderer')
    if scene.region is None:
        parser.error('the scene camera needs a region')
    details = {}

    def collect(name):
        if not args.shape or any(match in name for match in args.shape):
            return details.setdefault(name, {})
        return None

    report = bake_geometry(job, scene, carve=True, sweep_details=collect).mesh_report
    shapes = sorted((shape for shape in report['impostors'] if shape['shape'] in details),
                    key=lambda shape: -shape['depth'])
    out.mkdir(parents=True, exist_ok=True)
    report_tables(out, shapes, details)
    report_crops(out / 'crops.png', shapes, details)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

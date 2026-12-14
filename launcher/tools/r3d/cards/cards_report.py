#!/usr/bin/env python3
"""Report candidate cards and their share of a scene renderer's triangle ceiling."""

import argparse
from copy import copy
import csv
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from r3d.cards import decide  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer  # noqa: E402
from r3d.mesh_import import bake_geometry, load_source  # noqa: E402
from r3d.mesh_source import alpha_kept_source  # noqa: E402
from r3d.scene_name import scene_id  # noqa: E402

REPO = Path(__file__).resolve().parents[4]
FIELDS = ('material', 'see_through', 'covered', 'covered_area', 'silhouette', 'epsilon', 'copies', 'drawn',
          'accepted', 'replaced', 'cards', 'pages', 'texture_bytes', 'triangles', 'ceiling', 'budget', 'scene_total',
          'group', 'kind', 'ring_iou', 'held_out_iou', 'card_count', 'spill', 'objects_kept', 'objects_rest')


def rows_for(job, scene):
    job = copy(job)
    job.bake = None
    src = load_source(job.settings)
    _, kept = alpha_kept_source(src, job.settings.alpha_keep)
    geometry = bake_geometry(job, scene, carve=True)
    rows = []
    for name, material in geometry.mesh_report.get('cards', {}).items():
        for report in material.get('groups', [material]):
            match = report['match']
            group_faces = kept & decide.replaced_triangles(src, [match] if match is not None else ())
            objects_kept = len(report['objects_kept'])
            rows.append(dict(material=name, group=report.get('group', name), kind=report.get('kind'),
                             see_through='always' if report['forced'] else report['see_through'],
                             **{key: report.get(key) for key in ('covered', 'covered_area', 'epsilon', 'silhouette',
                                                                'ring_iou', 'copies', 'drawn', 'accepted', 'pages',
                                                                'texture_bytes')},
                             held_out_iou=(report.get('held_out') or {}).get('iou'),
                             spill=report['spill'], objects_kept=objects_kept,
                             objects_rest=report['object_count'] - objects_kept,
                             replaced=int(np.count_nonzero(group_faces)), card_count=report['cards'],
                             cards=report['triangles']))
    requested = job.renderer.variant.triangles
    ceiling = getattr(job.renderer.variant, 'ceiling', None)
    rows.append(dict(triangles=requested, ceiling='' if ceiling is None else ceiling,
                     budget=geometry.mesh_report.get('rest_budget', requested),
                     scene_total=geometry.mesh_report.get('scene_total', len(geometry.tris))))
    return rows


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def table(data):
    with data.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError(f'{data}: expected fields {FIELDS}')
        rows = list(reader)
    lines = ['| Material | Group | Kind | See-through | Covered (seen) | Covered (all area) | Training IoU | Ring IoU | Held-out IoU | Epsilon | Copies | Drawn | Carded | Objects kept | Objects in rest | Spill | Replaced triangles | Baked cards | Stored card triangles | Pages | Texture bytes |',
             '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for row in rows[:-1]:
        material, group = (row[key].replace('|', '\\|').replace('\n', ' ') for key in ('material', 'group'))
        share = row['see_through']
        see_through = share if share == 'always' else f'{float(share):.1%}'
        training, ring, held_out = (f"{float(row[key]):.1%}" if row[key] else ''
                                    for key in ('silhouette', 'ring_iou', 'held_out_iou'))
        epsilon = f"{float(row['epsilon']):g}" if row['epsilon'] else ''
        accepted = 'yes' if row['accepted'] == str(True) else 'no'
        spill = f"{float(row['spill']):.1%}" if row['spill'] else ''
        lines.append(f"| {material} | {group} | {row['kind']} | {see_through} | {float(row['covered']):.1%} | "
                     f"{float(row['covered_area']):.1%} | {training} | {ring} | {held_out} | {epsilon} | "
                     f"{row['copies']} | {row['drawn']} | {accepted} | {row['objects_kept']} | {row['objects_rest']} | {spill} | {row['replaced']} | {row['card_count']} | "
                     f"{row['cards']} | {row['pages']} | {row['texture_bytes']} |")
    scene = rows[-1]
    lines += ['', f"requested {scene['triangles']}, ceiling {scene['ceiling'] or 'none'}, "
                  f"rest budget {scene['budget']}, emitted by the unlit import {scene['scene_total']}", '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--docs', action='store_true')
    modes.add_argument('--audit', type=Path, metavar='BUNDLE',
                       help='audit an existing start or fit and write opening counts beside it')
    parser.add_argument('--table', nargs='?', const='-', metavar='OUTPUT')
    args = parser.parse_args(argv)
    if args.audit and args.table is not None:
        parser.error('--audit cannot produce a CSV table')
    if not args.docs and not args.audit and args.table is None:
        parser.error('specify --docs, --audit or --table')
    path = args.scene
    if args.docs or args.audit:
        if not args.object:
            parser.error('--docs and --audit require --object')
        scene = load_scene(args.scene)
        job = scene_mesh_renderer(scene, args.object)
        if job is None:
            parser.error('--object must name a mesh renderer')
        if args.audit:
            from r3d.cards.openings.report import report_opening_leaks

            try:
                report_opening_leaks(job, scene, args.audit)
            except ValueError as error:
                print(error, file=sys.stderr)
                return 1
            return 0
        name = f'{scene_id(args.scene)}-{job.object.name}'.replace('_', '-')
        path = REPO / 'docs/render/offline/data' / f'{name}-cards.csv'
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, rows_for(job, scene))
    if args.table == '-':
        print(table(path), end='')
    elif args.table is not None:
        Path(args.table).write_text(table(path), encoding='utf-8')
    else:
        print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

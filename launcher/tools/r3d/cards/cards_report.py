#!/usr/bin/env python3
"""Report candidate cards and their share of a scene renderer's triangle ceiling."""

import argparse
from copy import copy
import csv
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from r3d.import_settings import load_scene  # noqa: E402
from r3d.mesh_import import bake_geometry, load_source  # noqa: E402
from r3d.mesh_source import alpha_kept_source  # noqa: E402
from r3d.scene_name import scene_id  # noqa: E402

REPO = Path(__file__).resolve().parents[4]
FIELDS = ('material', 'see_through', 'covered', 'covered_area', 'silhouette', 'epsilon', 'copies', 'drawn',
          'accepted', 'replaced', 'cards', 'pages', 'texture_bytes', 'triangles', 'ceiling', 'budget', 'scene_total',
          'group', 'kind', 'ring_iou', 'held_out_iou', 'card_count', 'freed')


def rows_for(job, scene):
    job = copy(job)
    job.bake = None
    src = load_source(job.settings)
    kept, _ = alpha_kept_source(src, job.settings.alpha_keep)
    geometry = bake_geometry(job, scene, carve=True)
    rows = []
    for name, material in geometry.mesh_report.get('cards', {}).items():
        matching = kept.tri_m == src.names.index(name)
        for report in material.get('groups', [material]):
            owners = report.get('source_objects')
            group_faces = matching & np.isin(kept.tri_o, owners) if owners else matching
            rows.append(dict(material=name, group=report.get('group', name), kind=report.get('kind'),
                             see_through='always' if report['forced'] else report['see_through'],
                             **{key: report.get(key) for key in ('covered', 'covered_area', 'epsilon', 'silhouette',
                                                                'ring_iou', 'copies', 'drawn', 'accepted', 'pages',
                                                                'texture_bytes')},
                             held_out_iou=(report.get('held_out') or {}).get('iou'),
                             replaced=int(np.count_nonzero(group_faces)), card_count=report['cards'],
                             cards=report['triangles']))
    requested = job.renderer.variant.triangles
    ceiling = getattr(job.renderer.variant, 'ceiling', None)
    rows.append(dict(triangles=requested, ceiling='' if ceiling is None else ceiling,
                     freed=geometry.mesh_report.get('freed', 0),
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
    lines = ['| Material | Group | Kind | See-through | Covered (seen) | Covered (all area) | Training IoU | Ring IoU | Held-out IoU | Epsilon | Copies | Drawn | Carded | Triangles without cards | Baked cards | Stored card triangles | Pages | Texture bytes |',
             '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|']
    for row in rows[:-1]:
        material, group = (row[key].replace('|', '\\|').replace('\n', ' ') for key in ('material', 'group'))
        share = row['see_through']
        see_through = share if share == 'always' else f'{float(share):.1%}'
        training, ring, held_out = (f"{float(row[key]):.1%}" if row[key] else ''
                                    for key in ('silhouette', 'ring_iou', 'held_out_iou'))
        epsilon = f"{float(row['epsilon']):g}" if row['epsilon'] else ''
        accepted = 'yes' if row['accepted'] == str(True) else 'no'
        lines.append(f"| {material} | {group} | {row['kind']} | {see_through} | {float(row['covered']):.1%} | "
                     f"{float(row['covered_area']):.1%} | {training} | {ring} | {held_out} | {epsilon} | "
                     f"{row['copies']} | {row['drawn']} | {accepted} | {row['replaced']} | {row['card_count']} | "
                     f"{row['cards']} | {row['pages']} | {row['texture_bytes']} |")
    scene = rows[-1]
    lines += ['', f"requested {scene['triangles']}, ceiling {scene['ceiling'] or 'none'}, freed {scene['freed']}, "
                  f"rest budget {scene['budget']}, emitted by the unlit import {scene['scene_total']}", '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--docs', action='store_true')
    mode.add_argument('--table', type=Path)
    args = parser.parse_args(argv)
    if args.table:
        args.table.write_text(table(args.scene), encoding='utf-8')
        return 0
    if not args.object:
        parser.error('--docs requires --object')
    scene = load_scene(args.scene)
    job = next((job for job in scene.renderers if job.object.name == args.object), None)
    if job is None or job.object.kind != 'mesh_renderer':
        parser.error('--object must name a mesh renderer')
    name = f'{scene_id(args.scene)}-{job.object.name}'.replace('_', '-')
    path = REPO / 'docs/render/offline/data' / f'{name}-cards.csv'
    write(path, rows_for(job, scene))
    print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

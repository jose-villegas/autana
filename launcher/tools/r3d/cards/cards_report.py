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
from r3d.import_settings import load_scene  # noqa: E402
from r3d.light import drop_masked  # noqa: E402
from r3d.mesh_import import bake_geometry, load_source  # noqa: E402
from r3d.scene_name import scene_id  # noqa: E402

REPO = Path(__file__).resolve().parents[4]
FIELDS = ('material', 'see_through', 'covered', 'covered_area', 'epsilon', 'spill', 'accepted', 'objects_kept', 'replaced', 'cards',
          'pages', 'texture_bytes', 'triangles', 'ceiling', 'budget', 'scene_total')


def rows_for(job, scene):
    job = copy(job)
    job.bake = None
    src = load_source(job.settings)
    kept = np.ones(len(src.tri_m), bool)
    if job.settings.alpha_keep is not None:
        *_, kept = drop_masked(src.p, src.uv, src.tri_v, src.tri_t, src.tri_m,
                               src.textures, job.settings.alpha_keep)
    geometry = bake_geometry(job, scene)
    matches = {shape['name']: shape['rule']['match'] for shape in geometry.shapes or ()}
    rows = []
    for name, report in geometry.mesh_report.get('cards', {}).items():
        match = matches[name] if report['accepted'] else dict(material=name)
        replaced = kept & decide.replaced_triangles(src, [match])
        rows.append(dict(material=name, see_through='always' if report['forced'] else report['see_through'],
                         covered=report['covered'], covered_area=report['covered_area'], epsilon=report['epsilon'],
                         accepted=report['accepted'], spill=report['spill'], objects_kept=len(report['objects_kept']),
                         replaced=int(np.count_nonzero(replaced)),
                         cards=report['triangles'] if report['accepted'] else 0,
                         pages=report['pages'] if report['accepted'] else 0,
                         texture_bytes=report['texture_bytes'] if report['accepted'] else 0))
    requested = job.renderer.variant.triangles
    ceiling = getattr(job.renderer.variant, 'ceiling', None)
    rows.append(dict(triangles=requested, ceiling='' if ceiling is None else ceiling,
                     budget=geometry.mesh_report.get('rest_budget', requested),
                     scene_total=geometry.mesh_report.get('scene_total', len(geometry.tris))))
    return rows


def write(path, rows):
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
    lines = ['| Material | See-through | Covered (seen) | Covered (all area) | Epsilon | Spill | Carded | Objects kept | Triangles without cards | Card triangles | Pages | Texture bytes |',
             '|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|']
    for row in rows[:-1]:
        name = row['material'].replace('|', '\\|').replace('\n', ' ')
        share = row['see_through']
        see_through = share if share == 'always' else f'{float(share):.1%}'
        lines.append(f"| {name} | {see_through} | {float(row['covered']):.1%} | {float(row['covered_area']):.1%} | {float(row['epsilon']):g} | "
                     f"{float(row['spill']):.1%} | {'yes' if row['accepted'] == str(True) else 'no'} | {row['objects_kept']} | "
                     f"{row['replaced']} | {row['cards']} | {row['pages']} | {row['texture_bytes']} |")
    scene = rows[-1]
    lines += ['', f"requested {scene['triangles']}, ceiling {scene['ceiling'] or 'none'}, "
                  f"rest budget {scene['budget']}, emitted by the unlit import {scene['scene_total']}", '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object')
    parser.add_argument('--docs', action='store_true')
    parser.add_argument('--table', nargs='?', const='-', metavar='OUTPUT')
    args = parser.parse_args(argv)
    if not args.docs and args.table is None:
        parser.error('specify --docs or --table')
    path = args.scene
    if args.docs:
        if not args.object:
            parser.error('--docs requires --object')
        scene = load_scene(args.scene)
        job = next((job for job in scene.renderers if job.object.name == args.object), None)
        if job is None or 'mesh_renderer' not in job.object.components:
            parser.error('--object must name a mesh renderer')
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

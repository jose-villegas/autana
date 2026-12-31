#!/usr/bin/env python3
"""Measure a prototype's crossed-card impostor against octahedral view grids of several sides.

Each --match substring names a prototype by the first object whose name holds it; each --material by the first
object drawn mostly in that material, for sources whose object names say nothing. Every impostor is swept as the far
level is, against the object's own source triangles, over the scene camera's region. Writes one CSV row per
prototype, method and height to --csv.
"""

import argparse
import csv
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from r3d.cards import IMPOSTOR_MAX_DEVIATION_PX  # noqa: E402
from r3d.cards.impostor import (SwitchView, make_impostor, measured_switch,  # noqa: E402
                                shape_sphere)
from r3d.cards.octahedral.views import UP_AXIS, make_view_impostor  # noqa: E402
from r3d.cards.switch_inputs import bake_inputs  # noqa: E402
from r3d.geometry import compact  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer, world_placement  # noqa: E402
from r3d.light import AlphaTest  # noqa: E402
from r3d.mesh_source import load_source  # noqa: E402
from r3d.objects.instances import Instance, place  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.texture import texture_asset  # noqa: E402

DEFAULT_SIDES = (2, 4, 8, 12, 16)
CROSSED = 'crossed'
FIELDS = ('prototype', 'method', 'side', 'hemi', 'page_bytes', 'triangles', 'deviation', 'pop', 'pixels', 'iou',
          'wrong_order', 'deviation_px', 'pop_px', 'source_pixels', 'summed_source_pixels', 'switches')


def prototypes(src, matches, materials):
    """(name, object id) of each prototype: the first object whose name holds each match, then the first object drawn
    mostly in each named material, in argument order."""
    picked = {}
    for match in matches:
        owners = [index for index, name in enumerate(src.object_names) if match in name]
        if owners:
            picked.setdefault(match, owners[0])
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


def measure(src, carved, level, impostor, scene, view):
    _, radius = shape_sphere(carved)
    object_id = int(carved['copies'][0][0].object_name)
    _, sweep = measured_switch(src, carved, impostor, scene, {object_id: lambda _tolerance: level}, view)
    return radius, sweep


def compare(src, scene, job, name, object_id, sides, view):
    carved, level = carved_object(src, object_id)
    centre, _ = shape_sphere(carved)
    placement = view.placement
    world = centre if placement is None else place(centre[None], placement.matrix, placement.position)[0]
    # Eyes that never fall below the prototype's centre need only the upper half of the octahedron.
    hemi = bool(np.asarray(scene.region)[0][UP_AXIS] >= world[UP_AXIS])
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
    rows = []
    for method, side, impostor, pop, page_bytes in methods:
        radius, sweep = measure(src, carved, level, impostor, scene, view)
        for row in sweep:
            pop_px = projected_px(pop, row.pixels, radius)
            rows.append(dict(prototype=name, method=method, side=side, hemi=hemi, page_bytes=page_bytes,
                             triangles=len(impostor.shape['tris']), deviation=impostor.deviation, pop=pop,
                             pixels=row.pixels, iou=row.iou, wrong_order=row.wrong_order,
                             deviation_px=row.deviation_px, pop_px=pop_px,
                             source_pixels=row.source_pixels, summed_source_pixels=row.summed_source_pixels,
                             switches=row.switches() and pop_px <= IMPOSTOR_MAX_DEVIATION_PX))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object', required=True)
    parser.add_argument('--match', action='append', default=[])
    parser.add_argument('--material', action='append', default=[])
    parser.add_argument('--sides', default=','.join(map(str, DEFAULT_SIDES)))
    parser.add_argument('--csv', required=True, type=Path)
    args = parser.parse_args(argv)
    scene = load_scene(args.scene)
    job = scene_mesh_renderer(scene, args.object)
    if job is None:
        parser.error('--object must name a mesh renderer')
    if not args.match and not args.material:
        parser.error('give a --match or a --material')
    if scene.camera is None or scene.region is None:
        parser.error('the scene camera needs a region')
    sides = tuple(int(side) for side in args.sides.split(','))
    src = load_source(job.settings)
    query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, job.settings.alpha_keep))
    placement = world_placement(scene, job.object) if job.object is not None else None
    size, tolerance, _ = bake_inputs()
    view = SwitchView(query, size, 1.0, tolerance, 0.0, placement)
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for name, object_id in prototypes(src, args.match, args.material):
            print(f'{name}: measuring', flush=True)
            writer.writerows(compare(src, scene, job, name, object_id, sides, view))
            stream.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

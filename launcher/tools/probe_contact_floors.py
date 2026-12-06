"""Measure source contact locks at the allocation floor without baking a scene."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from scipy.spatial import cKDTree

from r3d import mesh_import, simplify
from r3d.geometry import weld_map
from r3d.lit_mesh import POSITION_SCALE
from r3d.mapped_file import write_mapped
from r3d.meshopt import load_library
from r3d.objects import allocate, contact
from r3d.repair import _border_edges, seal_tolerance


FORMS = ("A", "B-wide", "B-narrow")
LARGEST_INCREASES = 5


class FloorsMeasured(Exception):
    """Stop the import at the first allocation, before emitting any mesh."""


def source_contacts(source, scale):
    directional = []
    surface_border = contact._surface_border

    def record(vertices, points, inverse, query, tolerance):
        result = surface_border(vertices, points, inverse, query, tolerance)
        if result[0]:
            directional.append((np.array(sorted(result[0]), dtype=int), query[0]))
        return result

    with patch.object(contact, "_surface_border", record):
        contact.contact_graph(source.p, source.tri_v, source.tri_o, scale)
    return directional


def lock_forms(pos, tris, source, directional, scale):
    first, welded = weld_map(pos.astype(np.float32), tolerance=None)
    points = pos[first]
    border = _border_edges(welded, tris)
    touching = np.unique(np.concatenate([vertices for vertices, _ in directional])) if directional else []
    near = cKDTree(source.p[touching])
    tolerance = seal_tolerance(scale)
    touching = near.query(points)[0] <= tolerance
    touching_border = np.unique(border)
    wide = border[np.all(touching[border], axis=1)]
    return points, welded, touching_border[touching[touching_border]], wide


def narrow_curve(points, wide, source, directional, scale):
    endpoints = np.unique(wide)
    mesh_points = np.concatenate((source.p, points[wide].mean(axis=1)))
    tolerance = seal_tolerance(scale)
    narrow = np.zeros(len(wide), dtype=bool)
    for vertices, faces in directional:
        touching = cKDTree(source.p[vertices]).query(points[endpoints])[0] <= tolerance
        candidates = np.flatnonzero(~narrow & np.all(touching[np.searchsorted(endpoints, wide)], axis=1))
        if len(candidates):
            hits, _, _ = contact.surface_border(mesh_points, len(source.p) + candidates, faces, tolerance)
            narrow[np.array(sorted(hits), dtype=int) - len(source.p)] = True
    return np.unique(wide[narrow])


def measure_floors(pieces, shares, fixed, splits, workers):
    with TemporaryDirectory(prefix="contact-floors-") as directory:
        path = Path(directory) / "pieces"
        layout = write_mapped(path, pieces)
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                                 initializer=allocate._init_worker, initargs=(path, layout)) as pool:
            outlines = sorted((i for i, p in enumerate(pieces) if not p.constant and
                               "_outline_floor" not in p.__dict__), key=lambda i: -len(pieces[i].triangles))
            for index, floor in zip(outlines, pool.map(allocate._outline_piece, outlines)):
                pieces[index].__dict__["_outline_floor"] = floor
            for share in shares:
                caps = [allocate.cap(piece, share) for piece in pieces]
                allocate._measure(pieces, caps, lambda: pool)
                counts = {p.name: allocate.piece_count(p, cap, share) for p, cap in zip(pieces, caps)}
                reserve = allocate.split_reserve(sum(counts[n] for n in splits.pieces) + splits.held, splits.rate)
                stored = sum(counts.values()) + reserve
                drawn = sum(p.copies * counts[p.name] for p in pieces) + reserve
                yield share, drawn + fixed[0], stored + fixed[1], counts


def print_floors(form, pieces, shares, fixed, splits, budget, workers):
    reserves = tuple(allocate.FLOOR_BUDGET_SHARE * (limit - cost) for limit, cost in zip(budget, fixed))
    print(f"\n{form} | fixed drawn/stored {fixed[0]}/{fixed[1]} | reserves {reserves[0]:g}/{reserves[1]:g}")
    print("| Share | Drawn | Stored | Pass |\n|---:|---:|---:|:---:|")
    first = None
    for share, drawn, stored, counts in measure_floors(pieces, shares, fixed, splits, workers):
        passed = allocate.within(drawn - fixed[0], stored - fixed[1], *reserves)
        if passed and first is None:
            first = share
        print(f"| {share:.6g} | {drawn:,} | {stored:,} | {'yes' if passed else 'no'} |", flush=True)
    print(f"First passing share: {first if first is not None else 'none'}", flush=True)
    return first, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("renderer")
    parser.add_argument("--workers", type=int, required=True)
    args = parser.parse_args()
    scene = mesh_import.load_scene(args.scene)
    job = next(item for item in scene.renderers if item.object.name == args.renderer)
    scale = job.settings.position_scale or POSITION_SCALE
    load_source = mesh_import.load_source
    original_simplify = simplify._simplify_meshes
    load_library()

    def record_source(settings):
        nonlocal source, touching
        source = load_source(settings)
        touching = source_contacts(source, scale)
        return source

    def record_mesh(pos, rgb, tris, labels, owners, budget, settings, *rest):
        points, welded, form_a, wide = lock_forms(pos, tris, source, touching, scale)
        prepared = []
        original_prepare = simplify._prepare_pass

        def record_piece(*args, **kwargs):
            used, collapse = original_prepare(*args, **kwargs)
            prepared.append((used, collapse))
            return used, collapse

        def probe(pieces, drawn, stored, fixed, costs, splits):
            budget = drawn, stored
            _, baseline = print_floors("Baseline", pieces, (allocate.FLOOR_SHARES[-1],), fixed, splits,
                                       budget, args.workers)
            used_by_collapse = {id(collapse): used for used, collapse in prepared}
            for form in FORMS:
                if form == "A":
                    locked = form_a
                elif form == "B-wide":
                    locked = np.unique(wide)
                else:
                    locked = narrow_curve(points, wide, source, touching, scale)
                locked_pieces = []
                counted = set()
                for piece in pieces:
                    if piece.measure is not None:
                        collapse = piece.measure.func.__self__
                        ids = welded[used_by_collapse[id(collapse)]]
                        mask = np.isin(ids, locked)
                        counted.update(ids[mask])
                        held = piece.measure.keywords["held"]
                        if np.any(mask & ~held):
                            piece = replace(piece, measure=partial(collapse.run, held=held | mask))
                    locked_pieces.append(piece)
                print(f"\n{form} locked positions after weld and densify: {len(counted):,}", flush=True)
                first, counts = print_floors(form, locked_pieces, allocate.FLOOR_SHARES, fixed, splits,
                                             budget, args.workers)
                increases = sorted(counts, key=lambda name: baseline[name] - counts[name])[:LARGEST_INCREASES]
                print("| Piece (first object) | Baseline at max share | Locked at max share | Increase |")
                print("|:---|---:|---:|---:|")
                for name in increases:
                    obj = settings.object_names[int(name)] if name in splits.pieces else name
                    print(f"| {obj} | {baseline[name]:,} | {counts[name]:,} | {counts[name]-baseline[name]:+,} |")
                print(flush=True)
                if form == "A" and first is not None:
                    break
            raise FloorsMeasured

        with patch.object(simplify, "_prepare_pass", record_piece), patch.object(allocate, "allocate", probe):
            return original_simplify(pos, rgb, tris, labels, owners, budget, settings, *rest)

    source = touching = None
    with patch.object(mesh_import, "load_source", record_source), patch.object(simplify, "_simplify_meshes", record_mesh):
        try:
            mesh_import.bake_geometry(job, scene, carve=True)
        except FloorsMeasured:
            return
    raise RuntimeError("import ended before measuring allocation floors")


if __name__ == "__main__":
    main()

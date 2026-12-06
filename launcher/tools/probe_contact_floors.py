"""Measure the allocation floors with and without rest contact skirts."""

import argparse
from collections import defaultdict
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
from r3d.geometry import edge_uses, grouped_indices, weld_map
from r3d.lit_mesh import POSITION_SCALE
from r3d.mapped_file import write_mapped
from r3d.meshopt import load_library
from r3d.objects import allocate, contact, detail
from r3d.repair import _border_edges, seal_tolerance


TRIANGLES_PER_QUAD = 2
LARGEST_INCREASES = 5


class FloorsMeasured(Exception):
    """Stop the import at the first allocation, before emitting any mesh."""


def source_contacts(source, scale):
    directional = []
    surface_border = contact._surface_border

    def record(vertices, points, inverse, query, tolerance):
        result = surface_border(vertices, points, inverse, query, tolerance)
        if result[0]:
            directional.append(np.array(sorted(result[0]), dtype=int))
        return result

    with patch.object(contact, "_surface_border", record):
        edges = contact.contact_graph(source.p, source.tri_v, source.tri_o, scale)
    return edges, directional


def form_a_locks(pos, tris, source, directional, scale):
    first, welded = weld_map(pos.astype(np.float32), tolerance=None)
    border = np.unique(_border_edges(welded, tris))
    if not directional:
        return np.zeros(len(pos), dtype=bool)
    touching = np.unique(np.concatenate(directional))
    near = cKDTree(source.p[touching])
    locked = np.zeros(len(first), dtype=bool)
    locked[border] = near.query(pos[first[border]])[0] <= seal_tolerance(scale)
    return locked[welded]


def skirt_charges(piece, error, source, partners, owner_by_label, skirt_owners, tolerance):
    """Two faces per qualifying edge and the measured depth per source object."""
    source_owners = owner_by_label[piece.measure.func.__self__.labels]
    eligible = skirt_owners.intersection(partners)
    if not eligible or not np.isin(source_owners, list(eligible)).any():
        return {}
    points, tris, (_, labels) = piece.measure(error)
    owners = owner_by_label[labels]
    charges = {}
    for owner, rows in grouped_indices(owners).items():
        if owner not in eligible:
            continue
        faces = tris[rows]
        first, welded = weld_map(points.astype(np.float32), tolerance=None)
        edges, slots, uses = edge_uses(welded[faces])
        face_edges = (uses[slots] == 1) & (edges[slots, 0] != edges[slots, 1])
        edge_ids = slots[face_edges]
        adjacent = np.flatnonzero(face_edges) % len(faces)
        corners = points[faces[adjacent]]
        normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        border = edges[edge_ids[np.any(normals != 0, axis=1)]]
        ends = points[first[border]]
        if not len(ends):
            continue
        samples = np.concatenate((ends, ends.mean(axis=1, keepdims=True)), axis=1)
        query = np.concatenate((source.p, samples.reshape(-1, 3)))
        remaining = np.arange(len(border))
        for partner in partners[owner]:
            if not len(remaining):
                break
            indices = len(source.p) + np.arange(samples.shape[1]) + remaining[:, None] * samples.shape[1]
            hits, _, _ = contact.surface_border(query, indices.ravel(), partner, tolerance)
            if hits:
                matched = np.isin(indices, list(hits)).all(axis=1)
                remaining = remaining[~matched]
        count = TRIANGLES_PER_QUAD * (len(border) - len(remaining))
        if count:
            source_faces = piece.triangles[source_owners == owner]
            depth = max(tolerance, detail.surface_error(piece.positions, source_faces, points, faces))
            charges[owner] = count, depth
    return charges


def measure_floors(pieces, shares, fixed, splits, workers, charge):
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
                counts = {}
                skirts = {}
                for piece, cap in zip(pieces, caps, strict=True):
                    count = allocate.piece_count(piece, cap, share)
                    if charge is not None and piece.measure is not None:
                        error = allocate.sample_error(piece, cap)
                        charges = charge(piece, error)
                        count += sum(n for n, _ in charges.values())
                        skirts.update(charges)
                    counts[piece.name] = count
                reserve = allocate.split_reserve(sum(counts[n] for n in splits.pieces) + splits.held, splits.rate)
                stored = sum(counts.values()) + reserve
                drawn = sum(p.copies * counts[p.name] for p in pieces) + reserve
                yield share, drawn + fixed[0], stored + fixed[1], counts, skirts


def print_floors(form, pieces, shares, fixed, splits, budget, workers, charge=None, baseline=None, names=None):
    reserves = tuple(allocate.FLOOR_BUDGET_SHARE * (limit - cost) for limit, cost in zip(budget, fixed))
    print(f"\n{form} | fixed drawn/stored {fixed[0]}/{fixed[1]} | reserves {reserves[0]:g}/{reserves[1]:g}")
    print("| Share | Drawn | Stored | Pass | Skirt triangles |\n|---:|---:|---:|:---:|---:|")
    first = None
    for share, drawn, stored, counts, skirts in measure_floors(pieces, shares, fixed, splits, workers, charge):
        passed = allocate.within(drawn - fixed[0], stored - fixed[1], *reserves)
        if passed and first is None:
            first = share
        print(f"| {share:.6g} | {drawn:,} | {stored:,} | {'yes' if passed else 'no'} | "
              f"{sum(n for n, _ in skirts.values()):,} |", flush=True)
    print(f"First passing share: {first if first is not None else 'none'}", flush=True)
    if baseline is not None:
        increases = sorted(counts, key=lambda name: baseline[name] - counts[name])[:LARGEST_INCREASES]
        print("| Piece (first object) | Baseline at max share | Candidate at max share | Increase |")
        print("|:---|---:|---:|---:|")
        for piece in increases:
            name = names[int(piece)] if piece in splits.pieces else piece
            print(f"| {name} | {baseline[piece]:,} | {counts[piece]:,} | {counts[piece]-baseline[piece]:+,} |")
    if skirts:
        largest = sorted(skirts, key=lambda owner: -skirts[owner][1])[:LARGEST_INCREASES]
        print("| Object | Skirt depth (units) | Skirt triangles |\n|:---|---:|---:|")
        for owner in largest:
            count, depth = skirts[owner]
            print(f"| {names[owner]} | {depth:.6g} | {count:,} |")
    print(flush=True)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("renderer")
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--hybrid-skirt-object", required=True)
    args = parser.parse_args()
    scene = mesh_import.load_scene(args.scene)
    job = next(item for item in scene.renderers if item.object.name == args.renderer)
    scale = job.settings.position_scale or POSITION_SCALE
    load_source = mesh_import.load_source
    original_simplify = simplify._simplify_meshes
    load_library()

    def record_source(settings):
        nonlocal source, edges, touching
        source = load_source(settings)
        edges, touching = source_contacts(source, scale)
        return source

    def record_mesh(pos, rgb, tris, labels, owners, budget, settings, *rest):
        form_a = form_a_locks(pos, tris, source, touching, scale)
        owner_by_label = np.unique(np.column_stack([owners, labels]), axis=0)[:, 0]
        prepared = []
        original_prepare = simplify._prepare_pass

        def record_piece(*args, **kwargs):
            used, collapse = original_prepare(*args, **kwargs)
            prepared.append((used, collapse))
            return used, collapse

        def probe(pieces, drawn, stored, fixed, costs, splits):
            budget = drawn, stored
            max_share = allocate.FLOOR_SHARES[-1:]
            baseline = print_floors("Baseline", pieces, max_share, fixed, splits, budget, args.workers)
            rest_owners = {int(owner) for piece in pieces if piece.measure is not None
                           for owner in owner_by_label[piece.measure.func.__self__.labels]}
            source_faces = {owner: source.tri_v[rows] for owner, rows in grouped_indices(source.tri_o).items()}
            partners = defaultdict(list)
            for edge in edges:
                if edge.a in rest_owners and edge.b in rest_owners:
                    partners[edge.a].append(source_faces[edge.b])
                    partners[edge.b].append(source_faces[edge.a])
            hybrid_owners = {obj for obj in rest_owners if settings.object_names[obj] == args.hybrid_skirt_object}
            used_by_collapse = {id(collapse): used for used, collapse in prepared}
            locked_pieces = []
            for piece in pieces:
                if piece.measure is not None:
                    collapse = piece.measure.func.__self__
                    lockable = ~np.isin(owner_by_label[collapse.labels], list(hybrid_owners))
                    local = np.unique(collapse.triangles[lockable])
                    held = piece.measure.keywords["held"]
                    mask = held.copy()
                    mask[local] |= form_a[used_by_collapse[id(collapse)][local]]
                    if np.any(mask != held):
                        piece = replace(piece, measure=partial(collapse.run, held=mask))
                locked_pieces.append(piece)

            for form, candidates, skirt_owners in (("Skirts", pieces, rest_owners),
                                                   ("Hybrid", locked_pieces, hybrid_owners)):
                charge = partial(skirt_charges, source=source, partners=partners, owner_by_label=owner_by_label,
                                 skirt_owners=skirt_owners, tolerance=seal_tolerance(scale))
                print_floors(form, candidates, allocate.FLOOR_SHARES, fixed, splits, budget, args.workers,
                             charge, baseline, settings.object_names)
            raise FloorsMeasured

        with patch.object(simplify, "_prepare_pass", record_piece), patch.object(allocate, "allocate", probe):
            return original_simplify(pos, rgb, tris, labels, owners, budget, settings, *rest)

    source = edges = touching = None
    with patch.object(mesh_import, "load_source", record_source), patch.object(simplify, "_simplify_meshes", record_mesh):
        try:
            mesh_import.bake_geometry(job, scene, carve=True)
        except FloorsMeasured:
            return
    raise RuntimeError("import ended before measuring allocation floors")


if __name__ == "__main__":
    main()

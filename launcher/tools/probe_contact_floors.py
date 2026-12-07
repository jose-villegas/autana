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

from probe_rest_contact_modes import classify_contacts, object_surfaces, partial_edge_count, snap_seams, weld_seams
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


def contact_edge_count(ends, source, partners, tolerance):
    samples = np.concatenate((ends, ends.mean(axis=1, keepdims=True)), axis=1)
    query = np.concatenate((source.p, samples.reshape(-1, 3)))
    remaining = np.arange(len(ends))
    for partner in partners:
        if not len(remaining):
            break
        indices = len(source.p) + np.arange(samples.shape[1]) + remaining[:, None] * samples.shape[1]
        hits, _, _ = contact.surface_border(query, indices.ravel(), partner, tolerance)
        if hits:
            matched = np.isin(indices, list(hits)).all(axis=1)
            remaining = remaining[~matched]
    return len(ends) - len(remaining)


def skirt_charges(piece, error, source, partners, owner_by_label, skirt_owners, tolerance,
                  edge_count=contact_edge_count):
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
        count = TRIANGLES_PER_QUAD * edge_count(ends, source, partners[owner], tolerance)
        if count:
            source_faces = piece.triangles[source_owners == owner]
            depth = max(tolerance, detail.surface_error(piece.positions, source_faces, points, faces))
            charges[owner] = count, depth
    return charges


def measure_floors(pieces, shares, fixed, splits, workers, charge):
    charged = {}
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
                        key = piece.name, error
                        if key not in charged:
                            charged[key] = charge(piece, error)
                        charges = charged[key]
                        count += sum(n for n, _ in charges.values())
                        skirts.update(charges)
                    counts[piece.name] = count
                reserve = allocate.split_reserve(sum(counts[n] for n in splits.pieces) + splits.held, splits.rate)
                stored = sum(counts.values()) + reserve
                drawn = sum(p.copies * counts[p.name] for p in pieces) + reserve
                yield share, drawn + fixed[0], stored + fixed[1], counts, skirts


def print_floors(form, pieces, shares, fixed, splits, budget, workers, charge=None, baseline=None, names=None,
                 *, max_share_first=False):
    reserves = tuple(allocate.FLOOR_BUDGET_SHARE * (limit - cost) for limit, cost in zip(budget, fixed))
    print(f"\n{form} | fixed drawn/stored {fixed[0]}/{fixed[1]} | reserves {reserves[0]:g}/{reserves[1]:g}")
    print("| Share | Drawn | Stored | Pass | Skirt triangles |\n|---:|---:|---:|:---:|---:|")
    first = None
    largest_share = shares[-1]
    order = (largest_share, *shares[:-1]) if max_share_first else shares
    for share, drawn, stored, counts, skirts in measure_floors(pieces, order, fixed, splits, workers, charge):
        passed = allocate.within(drawn - fixed[0], stored - fixed[1], *reserves)
        if passed and first is None:
            first = share
        print(f"| {share:.6g} | {drawn:,} | {stored:,} | {'yes' if passed else 'no'} | "
              f"{sum(n for n, _ in skirts.values()):,} |", flush=True)
        if share == largest_share:
            floor_counts, floor_skirts = counts, skirts
            if max_share_first and passed:
                break
    print(f"First passing share: {first if first is not None else 'none'}", flush=True)
    if baseline is not None:
        increases = sorted(floor_counts, key=lambda name: baseline[name] - floor_counts[name])[:LARGEST_INCREASES]
        print("| Piece (first object) | Baseline at max share | Candidate at max share | Increase |")
        print("|:---|---:|---:|---:|")
        for piece in increases:
            name = names[int(piece)] if piece in splits.pieces else piece
            count = floor_counts[piece]
            print(f"| {name} | {baseline[piece]:,} | {count:,} | {count-baseline[piece]:+,} |")
    if floor_skirts:
        largest = sorted(floor_skirts, key=lambda owner: -floor_skirts[owner][1])[:LARGEST_INCREASES]
        print("\n| Object | Skirt depth (units) | Skirt triangles |\n|:---|---:|---:|")
        for owner in largest:
            count, depth = floor_skirts[owner]
            print(f"| {names[owner]} | {depth:.6g} | {count:,} |")
    print(flush=True)
    return floor_counts


def prepare_floors(mesh, simplify_meshes=simplify._simplify_meshes):
    prepared = {}
    original = simplify._prepare_pass
    result = None

    def record(*args, **kwargs):
        used, collapse = original(*args, **kwargs)
        prepared[id(collapse)] = used
        return used, collapse

    def capture(pieces, drawn, stored, fixed, costs, splits):
        nonlocal result
        result = pieces, (drawn, stored), fixed, splits
        raise FloorsMeasured

    with patch.object(simplify, "_prepare_pass", record), patch.object(allocate, "allocate", capture):
        try:
            simplify_meshes(*mesh)
        except FloorsMeasured:
            return result, prepared
    raise RuntimeError("geometry ended before floor preparation")


def measure_classified(source, links, mesh, workers, snap_only=False):
    pos, rgb, tris, labels, owners, _, settings, _, _, scale, held_locks, *_ = mesh
    (pieces, budget, fixed, splits), prepared = prepare_floors(mesh)
    owner_by_label = np.unique(np.column_stack([owners, labels]), axis=0)[:, 0]
    source_group = {owner: piece.name for piece in pieces if piece.measure is not None
                    for owner in owner_by_label[piece.measure.func.__self__.labels]}
    rest = np.isin(owners, list(source_group))
    original = object_surfaces(source.p, source.tri_v, source.tri_o)
    surfaces = object_surfaces(pos, tris[rest], owners[rest])
    tolerance = seal_tolerance(scale)
    class_counts, seam_pairs, partners = classify_contacts(original, surfaces, links, tolerance)
    print("| Rest contact class | Source contact vertices |\n|:---|---:|")
    for kind, count in class_counts.items():
        print(f"| {kind} | {count:,} |")
    print(flush=True)
    baseline = print_floors("Classified reference", pieces, allocate.FLOOR_SHARES[-1:], fixed, splits,
                            budget, workers)
    charge = partial(skirt_charges, source=source, partners=partners, owner_by_label=owner_by_label,
                     skirt_owners=set(source_group), tolerance=tolerance, edge_count=partial_edge_count)

    def lock_piece(piece):
        if piece.measure is None:
            return piece
        collapse = piece.measure.func.__self__
        held = piece.measure.keywords["held"]
        stronger = held | lock_mask[prepared[id(collapse)]]
        return piece if np.array_equal(held, stronger) else replace(piece, measure=partial(collapse.run, held=stronger))

    if snap_only:
        return measure_snaps(mesh, pieces, seam_pairs, owner_by_label, source_group, baseline, charge, workers)
    _, lock_mask, _ = weld_seams(pos, rgb, tris, labels, seam_pairs, held_locks, weld=False)
    print_floors("Classified locks", list(map(lock_piece, pieces)), allocate.FLOOR_SHARES, fixed, splits,
                 budget, workers, charge, baseline, settings.object_names, max_share_first=True)

    welded, weld_locks, welded_pairs = weld_seams(pos, rgb, tris, labels, seam_pairs, held_locks, weld=True)
    print(f"Classified welds merged vertex pairs: {welded_pairs:,}", flush=True)
    weld_mesh = (*mesh[:2], welded, *mesh[3:10], weld_locks, *mesh[11:])
    (weld_pieces, budget, fixed, splits), _ = prepare_floors(weld_mesh)
    originals = {piece.name: piece for piece in pieces}
    counts = {}
    for index, piece in enumerate(weld_pieces):
        if piece.measure is None:
            counts[piece.name] = baseline[piece.name]
            weld_pieces[index] = originals[piece.name]
            continue
        collapse = piece.measure.func.__self__
        groups = {source_group[obj] for obj in owner_by_label[collapse.labels]}
        counts[piece.name] = sum(baseline[name] for name in groups)
        previous = originals[piece.name]
        if (len(groups) == 1 and np.array_equal(piece.positions, previous.positions)
                and np.array_equal(piece.triangles, previous.triangles)
                and np.array_equal(collapse.labels, previous.measure.func.__self__.labels)
                and np.array_equal(collapse.colours, previous.measure.func.__self__.colours)
                and np.array_equal(piece.measure.keywords["held"], previous.measure.keywords["held"])):
            weld_pieces[index] = previous
    print_floors("Classified welds", weld_pieces, allocate.FLOOR_SHARES, fixed, splits,
                 budget, workers, charge, counts, settings.object_names, max_share_first=True)


def measure_snaps(mesh, pieces, seam_pairs, owner_by_label, source_group, baseline, charge, workers):
    pos, _, tris, *_ = mesh
    held_locks = mesh[10]
    _, same = weld_map(pos.astype(np.float32), tolerance=None)
    pairs = np.asarray(seam_pairs, int).reshape(-1, 2)
    print(f"Seam pairs: {len(pairs):,}; one vertex: {int((pairs[:, 0] == pairs[:, 1]).sum()):,}; "
          f"bit-equal: {int((same[pairs[:, 0]] == same[pairs[:, 1]]).sum()):,}", flush=True)
    snapped, locks, moved, stuck = snap_seams(pos, tris, pairs, held_locks)
    print(f"Classified snaps moved vertices: {moved:,}; components left locked: {stuck:,}; "
          f"extra locks: {int((locks & ~held_locks).sum()):,}", flush=True)
    snap_mesh = (snapped, *mesh[1:10], locks, *mesh[11:])
    (snap_pieces, budget, fixed, splits), _ = prepare_floors(snap_mesh)
    print(f"Pieces: {len(pieces):,} before, {len(snap_pieces):,} after snapping", flush=True)
    counts = {}
    for piece in snap_pieces:
        if piece.measure is None:
            counts[piece.name] = baseline[piece.name]
            continue
        groups = {source_group[obj] for obj in owner_by_label[piece.measure.func.__self__.labels]}
        counts[piece.name] = sum(baseline[name] for name in groups)
    print_floors("Classified snaps + skirts", snap_pieces, allocate.FLOOR_SHARES, fixed, splits,
                 budget, workers, charge, counts, mesh[6].object_names, max_share_first=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("renderer")
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--hybrid-skirt-object")
    parser.add_argument("--classified-only", action="store_true")
    parser.add_argument("--snap-only", action="store_true")
    args = parser.parse_args()
    if not args.classified_only and not args.hybrid_skirt_object:
        parser.error("--hybrid-skirt-object is required for baseline, skirts and hybrid")
    scene = mesh_import.load_scene(args.scene)
    job = next(item for item in scene.renderers if item.object.name == args.renderer)
    scale = job.settings.position_scale or POSITION_SCALE
    load_source = mesh_import.load_source
    load_library()

    def record_source(settings):
        nonlocal source, edges, touching
        source = load_source(settings)
        edges, touching = source_contacts(source, scale)
        return source

    def record_mesh(pos, rgb, tris, labels, owners, budget, settings, *rest):
        mesh = pos, rgb, tris, labels, owners, budget, settings, *rest
        if args.classified_only:
            measure_classified(source, edges, mesh, args.workers, args.snap_only)
            raise FloorsMeasured
        form_a = form_a_locks(pos, tris, source, touching, scale)
        owner_by_label = np.unique(np.column_stack([owners, labels]), axis=0)[:, 0]
        (pieces, budget, fixed, splits), prepared = prepare_floors(mesh)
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
        locked_pieces = []
        for piece in pieces:
            if piece.measure is not None:
                collapse = piece.measure.func.__self__
                lockable = ~np.isin(owner_by_label[collapse.labels], list(hybrid_owners))
                local = np.unique(collapse.triangles[lockable])
                held = piece.measure.keywords["held"]
                mask = held.copy()
                mask[local] |= form_a[prepared[id(collapse)][local]]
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

    source = edges = touching = None
    with patch.object(mesh_import, "load_source", record_source), patch.object(simplify, "_simplify_meshes", record_mesh):
        try:
            mesh_import.bake_geometry(job, scene, carve=True)
        except FloorsMeasured:
            return
    raise RuntimeError("import ended before measuring allocation floors")


if __name__ == "__main__":
    main()

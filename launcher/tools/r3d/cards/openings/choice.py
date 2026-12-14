"""Price a flat capture against the source visible from the region."""

from dataclasses import replace
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.cards.floor_saving import floor_saving
from r3d.cards.openings.pockets import COVERAGE_SAMPLES, card_query, verify_coverage
from r3d.geometry import compact, grouped_indices, weld_map
from r3d.objects.allocate import FLOOR_SHARE, Piece
from r3d.ray_query import LAUNCH, STEP, chunks
from r3d.surface_samples import uniform_barycentric

# Provisional screen-space tolerance in pixels for a flat replacement.
PARALLAX_LIMIT = 2.0
# Discount isolated grazing rays while retaining systematic shifts.
PARALLAX_PERCENTILE = 95
# Sample near each extremity without tracing ambiguous shared edges.
CORNER_INSET = 0.1
# Preserve the rim or glazing on a tie, then prefer the wall over moving the card.
RIM, WALL, FRONT = "rim", "wall", "front"


class Choice(NamedTuple):
    saved: int
    floor_saved: int
    cost: int
    parallax_px: float
    card: bool


def flat_parallax(pocket, rows, eyes, query, focal_px, depths, seen=None):
    """Measure pixel displacement on the image plane looking along each clear sight line."""
    corners = query.positions[query.tris[rows]]
    samples = corners + CORNER_INSET * (corners.mean(axis=1, keepdims=True) - corners)
    plane = pocket.hole.plane
    points = samples.reshape(-1, len(plane.n))
    offsets = plane.depth(points)
    shifts = {name: [] for name in depths}
    for start, count in chunks(len(eyes) * len(points), LAUNCH):
        eye, sample = np.divmod(np.arange(start, start + count), len(points))
        origins = eyes[eye]
        rays = points[sample] - origins
        rays /= np.maximum(np.linalg.norm(rays, axis=1, keepdims=True), STEP)
        hit, _, tri = query.first_hits(origins, rays)
        visible = hit & (tri == rows[sample // samples.shape[1]])
        if visible.any():
            if seen is not None:
                seen[eye[visible]] = True
            sight = rays[visible]
            ids = sample[visible]
            for name, depth in depths.items():
                flat = points[ids] + (offsets[ids] - depth)[:, None] * plane.n
                image = flat - origins[visible]
                along = np.einsum("ij,ij->i", image, sight)
                lateral = np.linalg.norm(np.cross(image, sight), axis=1)
                shifts[name].append(focal_px * lateral / np.maximum(along, STEP))
    return {name: float(np.percentile(np.concatenate(values), PARALLAX_PERCENTILE)) if values else 0.
            for name, values in shifts.items()}


def _floor_savings(src, groups, pieces, owned, removed):
    """Add each card back to the common remainder to measure its marginal cost in every touched group."""
    rests = {}
    for saved in owned:
        saving = 0
        for group, local in grouped_indices(groups[saved]).items():
            if group not in rests:
                rows = pieces[group]
                left = rows[~removed[rows]]
                rest = Piece(str(group), *compact(src.p, src.tri_v[left]), 1) if len(left) else None
                rests[group] = left, rest
            left, rest = rests[group]
            rows = np.union1d(left, saved[local])
            whole = Piece(str(group), *compact(src.p, src.tri_v[rows]), 1)
            # Openings precede the budget search, so price at its starting share.
            saving += floor_saving(whole, rest, FLOOR_SHARE)
        yield saving


def chosen_cards(src, detected, source, eyes, seed, focal_px, choice):
    """Remove unprofitable cards until every remaining card pays for its own distinct faces."""
    from r3d.cards.openings.emit import rim_mesh
    from r3d.simplify import object_groups

    _, welded = weld_map(src.p.astype(np.float32), tolerance=None)
    groups = object_groups(src.p, src.tri_v, src.tri_o, welded=welded)
    pieces = grouped_indices(groups)
    choices = [None] * len(detected)
    active, meshes, parallax = [], [], []
    seen = np.zeros((len(detected), len(eyes)), dtype=bool)
    for index, pocket in enumerate(detected):
        rows = np.union1d(pocket.front, pocket.tris)
        front = pocket.hole.plane.depth(src.p[src.tri_v[rows]]).min() if len(rows) else pocket.card_depth
        depths = {RIM: pocket.card_depth, WALL: 0., FRONT: front}
        shifts = flat_parallax(pocket, rows, eyes, source, focal_px, depths, seen[index])
        pick = min(shifts, key=shifts.get)
        parallax.append((len(rows), shifts[pick]))
        log(f"openings plane {index}: {shifts} px, picked {pick}")
        pocket = replace(pocket, card_depth=depths[pick])
        active.append((index, pocket))
        meshes.append(rim_mesh(pocket))
    all_rows = np.unique(np.concatenate([p.tris for p in detected]))
    corners = src.p[src.tri_v[all_rows]]
    weights = uniform_barycentric(np.random.default_rng(seed), (len(corners), COVERAGE_SAMPLES))
    samples = np.einsum("tsv,tvc->tsc", weights, corners)
    traced = np.zeros(2, dtype=np.int64)
    round_index = 0
    while active:
        round_index += 1
        indices, candidates = zip(*active)
        cards = [meshes[index] for index in indices]
        rows = np.unique(np.concatenate([pocket.tris for pocket in candidates]))
        covered = np.zeros(len(src.tri_v), dtype=bool)
        visible = seen[list(indices)]
        covered[rows], reached = verify_coverage(source, card_query(cards), eyes, rows,
                                                samples[np.searchsorted(all_rows, rows)], visible)
        rays = len(eyes) * len(rows) * COVERAGE_SAMPLES
        traced += (rays, reached)
        log(f"openings coverage round {round_index}: {len(eyes)} eyes, {len(rows) * COVERAGE_SAMPLES} samples, "
            f"{rays} source rays and {reached} card rays traced")
        removed = np.zeros(len(src.tri_v), dtype=bool)
        owned = []
        for pocket in candidates:
            rows_owned = np.union1d(pocket.front, pocket.tris[covered[pocket.tris]])
            owned.append(rows_owned[~removed[rows_owned]])
            removed[rows_owned] = True
        savings = _floor_savings(src, groups, pieces, owned, removed)
        freed = np.zeros_like(removed)
        survivors, kept, kept_meshes = [], [], []
        for (index, pocket), mesh, mask, saved, floor in zip(active, cards, visible, owned, savings, strict=True):
            cost = len(mesh[2])
            count, shift = parallax[index]
            if len(saved) != count:
                shift = flat_parallax(pocket, saved, eyes, source, focal_px, {RIM: pocket.card_depth})[RIM]
            card = floor > cost and (choice == "card" or (choice == "auto" and shift <= PARALLAX_LIMIT))
            choices[index] = Choice(len(saved), floor, cost, shift, card)
            if card:
                front = np.intersect1d(pocket.front, saved)
                tris = np.intersect1d(pocket.tris, saved)
                survivors.append((index, pocket))
                kept.append((index, replace(pocket, tris=tris, front=front, visible_eyes=np.flatnonzero(mask))))
                kept_meshes.append(mesh)
                freed[saved] = True
        log(f"openings round {round_index}: {len(kept)} of {len(active)} cards kept, "
            f"{len(rows)} prism triangles, {freed.sum()} freed, {sum(len(mesh[2]) for mesh in kept_meshes)} card triangles")
        if len(survivors) == len(active) or not survivors:
            log(f"openings coverage total: {traced[0]} source rays and {traced[1]} card rays traced")
            for index, result in enumerate(choices):
                log(f"openings pocket {index}: source saved {result.saved}, floor saved {result.floor_saved}, "
                    f"cost {result.cost}, parallax {result.parallax_px:g} px, {'kept' if result.card else 'dropped'}")
            log(f"openings floor saved: {sum(result.floor_saved for result in choices if result.card)}")
            return kept, kept_meshes, freed, choices
        active = survivors

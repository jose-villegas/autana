"""Price a flat capture against the source visible from the region."""

from dataclasses import replace
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.cards.openings.pockets import COVERAGE_SAMPLES, card_query, verify_coverage
from r3d.ray_query import LAUNCH, STEP, chunks
from r3d.surface_samples import uniform_barycentric

# Provisional screen-space tolerance in pixels for a flat replacement.
PARALLAX_LIMIT = 2.0
# Discount isolated grazing rays while retaining systematic shifts.
PARALLAX_PERCENTILE = 95
# Sample near each extremity without tracing ambiguous shared edges.
CORNER_INSET = 0.1


class Choice(NamedTuple):
    saved: int
    cost: int
    parallax_px: float
    card: bool


def flat_parallax(pocket, rows, eyes, query, focal_px):
    """Measure pixel displacement on the image plane looking along each clear sight line."""
    corners = query.positions[query.tris[rows]]
    samples = corners + CORNER_INSET * (corners.mean(axis=1, keepdims=True) - corners)
    plane = pocket.hole.plane
    points = samples.reshape(-1, len(plane.n))
    flat = points + (plane.depth(points) - pocket.card_depth)[:, None] * plane.n
    shifts = []
    for start, count in chunks(len(eyes) * len(points), LAUNCH):
        eye, sample = np.divmod(np.arange(start, start + count), len(points))
        origins = eyes[eye]
        rays = points[sample] - origins
        rays /= np.maximum(np.linalg.norm(rays, axis=1, keepdims=True), STEP)
        hit, _, tri = query.first_hits(origins, rays)
        visible = hit & (tri == rows[sample // samples.shape[1]])
        if visible.any():
            sight = rays[visible]
            image = flat[sample[visible]] - origins[visible]
            depth = np.einsum("ij,ij->i", image, sight)
            lateral = np.linalg.norm(np.cross(image, sight), axis=1)
            shifts.append(focal_px * lateral / np.maximum(depth, STEP))
    return float(np.percentile(np.concatenate(shifts), PARALLAX_PERCENTILE)) if shifts else 0.


def chosen_cards(src, detected, source, eyes, seed, focal_px, choice):
    """Remove unprofitable cards until every remaining card pays for its own distinct faces."""
    from r3d.cards.openings.emit import rim_mesh

    choices = [None] * len(detected)
    active = list(enumerate(detected))
    meshes = [rim_mesh(pocket) for pocket in detected]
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
        covered[rows], reached = verify_coverage(source, card_query(cards), eyes, rows,
                                                samples[np.searchsorted(all_rows, rows)])
        rays = len(eyes) * len(rows) * COVERAGE_SAMPLES
        traced += (rays, reached)
        log(f"openings coverage round {round_index}: {len(eyes)} eyes, {len(rows) * COVERAGE_SAMPLES} samples, "
            f"{rays} source rays and {reached} card rays traced")
        freed = np.zeros(len(src.tri_v), dtype=bool)
        survivors, kept, kept_meshes = [], [], []
        for (index, pocket), mesh in zip(active, cards, strict=True):
            tris = pocket.tris[covered[pocket.tris] & ~freed[pocket.tris]]
            cost = len(mesh[2])
            front = pocket.front[~freed[pocket.front]]
            saved = np.union1d(front, tris)
            shift = flat_parallax(pocket, saved, eyes, source, focal_px)
            card = len(saved) > cost and (choice == "card" or (choice == "auto" and shift <= PARALLAX_LIMIT))
            choices[index] = Choice(len(saved), cost, shift, card)
            if card:
                freed[front] = True
                survivors.append((index, pocket))
                kept.append((index, replace(pocket, tris=tris, front=front)))
                kept_meshes.append(mesh)
                freed[tris] = True
        log(f"openings round {round_index}: {len(kept)} of {len(active)} cards kept, "
            f"{len(rows)} prism triangles, {freed.sum()} freed, {sum(len(mesh[2]) for mesh in kept_meshes)} card triangles")
        if len(survivors) == len(active) or not survivors:
            log(f"openings coverage total: {traced[0]} source rays and {traced[1]} card rays traced")
            for index, result in enumerate(choices):
                log(f"openings pocket {index}: {result}")
            return kept, kept_meshes, freed, choices
        active = survivors

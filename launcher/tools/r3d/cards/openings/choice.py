"""Price a flat capture against the source visible from the region."""

from dataclasses import dataclass, field, replace
from functools import cache, partial
from time import perf_counter
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.cards.floor_saving import floor_saving
from r3d.cards.openings.pockets import COVERAGE_SAMPLES, card_query, verify_coverage
from r3d.geometry import compact, grouped_indices, weld_map
from r3d.objects.allocate import Piece, measure_floors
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


@dataclass(frozen=True)
class OpeningChoice:
    indices: tuple[int, ...]
    kept: list = field(compare=False)
    owned: np.ndarray = field(compare=False)
    prices: list = field(compare=False)
    sizing: tuple[float, int] | None = field(compare=False, default=None)


def opening_candidates(src, detected, source, eyes, seed, focal_px, choice, *, tick=None, budget=None):
    """Trace once per candidate set and retain measured pieces across floor shares."""
    from r3d.cards.openings.capture import picture_size, probe_pixels
    from r3d.cards.openings.emit import budget_scale, picture_tiles, rim_mesh
    from r3d.cards.openings.ornaments import FACE, cut_wall, pocket_faces, volume_cuts
    from r3d.cards.openings.street import nearest_opening_eye
    from r3d.cards.pages import PAGE_CONTENT_SIDE
    from r3d.geometry import triangle_search
    from r3d.simplify import object_groups

    _, welded = weld_map(src.p.astype(np.float32), tolerance=None)
    groups = object_groups(src.p, src.tri_v, src.tri_o, welded=welded)
    pieces = grouped_indices(groups)
    place = tick is not None and choice != "fit"
    search = triangle_search(src.p[src.tri_v]) if place else None
    active, meshes, parallax = [], [], []
    enclosed, fragments = [], []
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
        whole, partial_rows = [], []
        if place:
            wall = pocket.hole.plane.tris
            placed = pocket.behind_wall(eyes, src.p[src.tri_v[wall]], tick)
            for row, section in volume_cuts(placed, pocket_faces(placed, search), wall):
                (whole if section.covers(FACE) else partial_rows).append(row)
        # Charge only complete rows. The wall cut leaves each crossing face's exterior in the rest.
        enclosed.append(np.asarray(whole, dtype=int))
        fragments.append(np.asarray(partial_rows, dtype=int))
        if partial_rows:
            pocket = replace(pocket, tris=np.setdiff1d(pocket.tris, fragments[-1]))
        active.append(pocket)
        meshes.append(rim_mesh(pocket))
    all_rows = np.unique(np.concatenate([p.tris for p in active]))
    corners = src.p[src.tri_v[all_rows]]
    weights = uniform_barycentric(np.random.default_rng(seed), (len(corners), COVERAGE_SAMPLES))
    samples = np.einsum("tsv,tvc->tsc", weights, corners)

    @cache
    def piece(group, row_bytes):
        rows = np.frombuffer(row_bytes, dtype=np.intp)
        return Piece(str(group), *compact(src.p, src.tri_v[rows]), 1) if len(rows) else None

    @cache
    def ring_piece(index, group, row_bytes, depth, lip):
        """Cut the same remaining wall group as emission, with local triangle indices."""
        from r3d.cards.openings.rims import rim_locks
        from r3d.mesh_source import with_triangles

        rest = piece(group, row_bytes)
        rows = np.frombuffer(row_bytes, dtype=np.intp)
        pocket = active[index]
        plane = pocket.hole.plane
        wall = np.flatnonzero(np.isin(rows, plane.tris))
        plane = replace(plane, tris=wall)
        pocket = replace(pocket, hole=replace(pocket.hole, plane=plane), card_depth=depth,
                         lip=np.asarray(lip).reshape(2, 2))
        local = with_triangles(src, rest.triangles, rest.triangles, np.zeros(len(rows), dtype=int),
                               p=rest.positions, tri_o=groups[rows], colors=None, uv=())
        rim = dict(points=[])
        cut, _ = cut_wall(local, [(pocket, rim)], np.zeros(len(rows), dtype=bool))
        if not len(cut.tri_v):
            return None
        points, triangles = compact(cut.p, cut.tri_v)
        locks = None
        if rim["points"]:
            locks = rim_locks(np.rint(points / tick), np.rint(np.asarray(rim["points"]) / tick))
        return Piece(str(group), points, triangles, 1, vertex_lock=locks)

    @cache
    def coverage(indices):
        candidates = [active[index] for index in indices]
        cards = [meshes[index] for index in indices]
        rows = np.unique(np.concatenate([pocket.tris for pocket in candidates]))
        covered = np.zeros(len(src.tri_v), dtype=bool)
        visible = seen[list(indices)]
        covered[rows], reached = verify_coverage(source, card_query(cards), eyes, rows,
                                                samples[np.searchsorted(all_rows, rows)], visible)
        rays = len(eyes) * len(rows) * COVERAGE_SAMPLES
        log(f"openings coverage: {len(eyes)} eyes, {len(rows) * COVERAGE_SAMPLES} samples, "
            f"{rays} source rays and {reached} card rays traced")
        removed = np.zeros(len(src.tri_v), dtype=bool)
        owned = []
        for index, pocket in zip(indices, candidates, strict=True):
            rows_owned = np.union1d(pocket.front, pocket.tris[covered[pocket.tris]])
            rows_owned = np.union1d(rows_owned, enclosed[index])
            owned.append(rows_owned[~removed[rows_owned]])
            removed[rows_owned] = True
        rests = {}
        offers = []
        for index, pocket, mesh, mask, saved in zip(indices, candidates, cards, visible, owned, strict=True):
            count, shift = parallax[index]
            if len(saved) != count:
                shift = flat_parallax(pocket, saved, eyes, source, focal_px, {RIM: pocket.card_depth})[RIM]
            pairs = []
            for group, local in grouped_indices(groups[saved]).items():
                if group not in rests:
                    rows = pieces[group]
                    left = rows[~removed[rows]]
                    rests[group] = left, piece(group, left.astype(np.intp, copy=False).tobytes())
                left, rest = rests[group]
                whole = np.union1d(left, saved[local]).astype(np.intp, copy=False)
                pairs.append((piece(group, whole.tobytes()), rest))
            interior = np.intersect1d(pocket.tris, saved)
            kept = replace(pocket, tris=interior,
                           front=np.union1d(np.setdiff1d(saved, interior), fragments[index]),
                           visible_eyes=np.flatnonzero(mask))
            rings = []
            if place:
                eye = nearest_opening_eye(kept, eyes, source)
                if eye is None:
                    eye = eyes[np.argmin(np.linalg.norm(eyes - kept.centre, axis=1))]
                probes = eyes[mask] if mask.any() else eye[None]
                wall = src.p[src.tri_v[kept.hole.plane.tris]]
                kept = replace(kept, nearest_eye=eye).behind_wall(probes, wall, tick)
                nearby = pocket_faces(kept, search)[0]
                for group in np.unique(groups[nearby[~removed[nearby]]]):
                    rows = pieces[group]
                    key = rows[~removed[rows]].astype(np.intp, copy=False).tobytes()
                    cut = ring_piece(index, group, key, kept.card_depth, tuple(kept.lip.ravel()))
                    if cut is not None:
                        rings.append((cut, piece(group, key)))
            offers.append((index, kept, saved, len(mesh[2]), shift, pairs, rings))

        sizing = None
        if place:
            placed = [row[1] for row in offers]
            pitches = [probe_pixels(p, eyes, focal_px)[0] for p in placed]
            sizes = [picture_size(p.loops[0], pitch) for p, pitch in zip(placed, pitches, strict=True)]
            # Only a split can change the price. Otherwise leave the budget to the settled capture.
            if any(max(size) > PAGE_CONTENT_SIDE for size in sizes):
                sizing = budget_scale(placed, pitches, budget)
                for slot, (index, pocket, saved, cost, shift, pairs, rings) in enumerate(offers):
                    size = picture_size(pocket.loops[0], pitches[slot] * sizing[0])
                    offers[slot] = index, pocket, saved, cost * len(picture_tiles(size)), shift, pairs, rings
        return offers, sizing

    return partial(chosen_cards, coverage, len(detected), len(src.tri_v), choice)


def ring_cost(rings, share):
    """Charge each affected group's increase without credit for any material cut away."""
    return sum(max(0, floor_saving(cut, rest, share)) for cut, rest in rings)


def chosen_cards(coverage, count, triangles, choice, share):
    """Remove unprofitable cards until every survivor pays for its distinct faces at this share."""
    seconds = measured = measured_triangles = 0
    choices = [None] * count
    active = tuple(range(count))
    while active:
        freed = np.zeros(triangles, dtype=bool)
        kept = []
        offers, sizing = coverage(active)
        start = perf_counter()
        pieces = (piece for *_, pairs, rings in offers for pair in pairs + rings for piece in pair)
        batch, faces = measure_floors(pieces, share)
        measured += batch
        measured_triangles += faces
        for index, pocket, saved, cost, shift, pairs, rings in offers:
            floor = sum(floor_saving(whole, rest, share) for whole, rest in pairs)
            ring = ring_cost(rings, share)
            cost += ring
            card = floor > cost and (choice == "card" or (choice == "auto" and shift <= PARALLAX_LIMIT))
            choices[index] = Choice(len(saved), floor - ring, cost, shift, card)
            if card:
                kept.append((index, pocket))
                freed[saved] = True
        seconds += perf_counter() - start
        log(f"openings round: {len(kept)} of {len(active)} cards kept, {freed.sum()} freed")
        if len(kept) == len(active) or not kept:
            log(f"openings pricing: share {share:g}, {measured} pieces measured in {seconds:.3f}s, "
                f"{measured_triangles} triangles")
            for index, result in enumerate(choices):
                log(f"openings pocket {index}: source saved {result.saved}, floor saved {result.floor_saved}, "
                    f"cost {result.cost}, parallax {result.parallax_px:g} px, {'kept' if result.card else 'dropped'}")
            log(f"openings floor saved: {sum(result.floor_saved for result in choices if result.card)}")
            return OpeningChoice(tuple(index for index, _ in kept), kept, freed, choices, sizing)
        active = tuple(index for index, _ in kept)

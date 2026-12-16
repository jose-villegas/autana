"""Price a flat capture against the source visible from the region."""

from dataclasses import dataclass, field, replace
from functools import cache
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


class Choice(NamedTuple):
    saved: int
    floor_saved: int
    cost: int
    parallax_px: float
    card: bool
    ring: int
    triangles: int
    texels: int
    reason: str


def flat_parallax(pocket, rows, eyes, query, focal_px, seen=None):
    """Measure pixel displacement on the image plane looking along each clear sight line."""
    corners = query.positions[query.tris[rows]]
    samples = corners + CORNER_INSET * (corners.mean(axis=1, keepdims=True) - corners)
    plane = pocket.hole.plane
    points = samples.reshape(-1, len(plane.n))
    offsets = plane.depth(points)
    shifts = []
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
            flat = points[ids] + (offsets[ids] - pocket.card_depth)[:, None] * plane.n
            image = flat - origins[visible]
            along = np.einsum("ij,ij->i", image, sight)
            lateral = np.linalg.norm(np.cross(image, sight), axis=1)
            shifts.append(focal_px * lateral / np.maximum(along, STEP))
    return float(np.percentile(np.concatenate(shifts), PARALLAX_PERCENTILE)) if shifts else 0.


@dataclass(frozen=True)
class OpeningChoice:
    indices: tuple[int, ...]
    kept: list = field(compare=False)
    owned: np.ndarray = field(compare=False)
    prices: list = field(compare=False)
    variants: tuple
    evaluated: list = field(compare=False)
    sizing: tuple[float, int] | None = field(compare=False, default=None)


def opening_candidates(src, detected, source, eyes, seed, focal_px, choice, *, tick=None, budget=None,
                       curve_rows=(), growth=None):
    """Trace once per candidate set and retain measured pieces across floor shares."""
    from shapely import Polygon, covers, intersects_xy, relate_pattern
    from r3d.cards.openings.capture import picture_size, probe_pixels
    from r3d.cards.openings.emit import RIM_TRIANGLES, budget_scale, picture_tiles, rim_mesh
    from r3d.cards.openings.ornaments import FACE, cut_wall, pocket_faces, slab_section, volume_cuts
    from r3d.cards.openings.street import nearest_opening_eye
    from r3d.cards.openings.pockets import bounded_lips
    from r3d.cards.openings.rims import rim_locks
    from r3d.mesh_source import with_triangles
    from r3d.geometry import triangle_search, weld_keeping
    from r3d.simplify import object_groups, rest_piece

    _, welded = weld_map(src.p.astype(np.float32), tolerance=None)
    groups = object_groups(src.p, src.tri_v, src.tri_o, welded=welded)
    pieces = grouped_indices(groups)
    place = tick is not None and choice != "fit"
    points = src.p[src.tri_v]
    search = triangle_search(points) if place else None
    protected = np.zeros(len(src.tri_v), dtype=bool)
    for rows in curve_rows:
        protected[rows] = True
    curve_points = src.p[src.tri_v[protected]]
    curve_index = np.cumsum(protected) - 1
    growth = growth or [[] for _ in detected]
    for parts in growth:
        for part in parts:
            protected[part] = True

    def thin_capture(pocket, probes):
        """Classify whole source parts against the final prism and its visible probes."""
        plane = pocket.hole.plane
        outline = Polygon(pocket.outline)
        depths = plane.depth(curve_points) - pocket.near
        far = pocket.card_depth - pocket.near
        uv = plane.uv(curve_points)
        inside = (depths >= 0) & (depths <= far) & intersects_xy(outline, *np.moveaxis(uv, -1, 0))
        lo, hi = pocket.box.reshape(2, 2)
        possible = (depths.max(axis=1) >= 0) & (depths.min(axis=1) <= far)
        possible &= ((uv.max(axis=1) >= lo) & (uv.min(axis=1) <= hi)).all(axis=1)
        painted, shifted, crossing = [], [], []
        for index, rows in enumerate(curve_rows):
            local = curve_index[rows]
            if inside[local].all():
                shift = flat_parallax(pocket, rows, probes, source, focal_px)
                (painted if shift <= PARALLAX_LIMIT else shifted).append(index)
            elif any(slab_section(uv[i], depths[i], outline, far).area for i in local[possible[local]]):
                crossing.append(index)
        front = pocket.front
        if painted:
            front = np.union1d(front, np.concatenate([curve_rows[i] for i in painted]))
        return replace(pocket, front=front, painted=tuple(painted), shifted=tuple(shifted), crossing=tuple(crossing))

    @cache
    def candidate(index, selected):
        p = detected[index]
        plane = p.hole.plane
        if selected:
            part = np.concatenate([growth[index][i] for i in selected])
            behind = (plane.depth(points[part]) > p.card_depth).all(axis=1)
            p = replace(p, envelope=plane.uv(points[part]).reshape(-1, 2),
                        front=np.union1d(p.front, part[~behind]), tris=np.union1d(p.tris, part[behind]))
        seen = np.zeros(len(eyes), dtype=bool)
        if place:
            wall = points[np.concatenate((plane.tris, *p.layers))]
            near = plane.depth(points[p.front]).min(initial=0.)
            foremost = plane.depth(points[np.union1d(p.tris, p.front)]).min(initial=np.inf)
            p = replace(p, near=near).behind_wall(eyes, wall, tick)
            depths = {"bin": p.card_depth, "glass" if p.has_glass else "rim": detected[index].card_depth,
                      "wall": 0., "front": foremost}
            # A lip ahead of a supporting wall would obscure its uncut surface.
            skin = plane.depth(wall)
            depths = {name: d for name, d in depths.items() if np.isfinite(d) and d >= min(p.card_depth, skin.max())}
            eye = nearest_opening_eye(p, eyes, source)
            if eye is None:
                eye = eyes[np.argmin(np.linalg.norm(eyes - p.centre, axis=1))]
            p = replace(p, nearest_eye=eye)
        else:
            depths = {"rim": p.card_depth}
        samples = uniform_barycentric(np.random.default_rng(seed), (len(p.tris), COVERAGE_SAMPLES))
        samples = np.einsum("tsv,tvc->tsc", samples, points[p.tris])
        trials = []
        for name, depth in depths.items():
            if any(depth == q.card_depth for _, q in trials):
                continue
            seen.fill(False)
            q = replace(p, card_depth=depth, plane_name=name, lip=0.)
            covered, _ = verify_coverage(source, card_query([rim_mesh(q)]), eyes, p.tris, samples, seen[None])
            # A deeper trial cannot shed the thin part that set the foremost owned depth.
            if name == "front" and (not covered.all() or (trials and trials[0][1].painted)):
                continue
            q = replace(q, tris=p.tris[covered])
            if place:
                q = q.behind_wall(eyes[seen] if seen.any() else eyes, wall, tick, depth)
                if curve_rows:
                    front = min((plane.depth(points[part]).min() for part in growth[index]), default=q.near)
                    q = thin_capture(replace(q, near=min(q.near, front)), eyes[seen] if seen.any() else eyes)
                nearby = pocket_faces(q, search, protected)
                local, _, _, footprints = nearby
                outline = Polygon(q.outline)
                overlap = np.isin(local, plane.tris) & relate_pattern(footprints, outline, "T********")
                full = covers(outline, footprints)
                whole = local[overlap & full].tolist()
                fragments = local[overlap & ~full].tolist()
                for row, section in volume_cuts(q, nearby, plane.tris):
                    (whole if section.covers(FACE) else fragments).append(row)
                q = replace(q, front=np.union1d(q.front, np.asarray(whole, dtype=int)),
                            fragments=np.asarray(fragments, dtype=int))
            saved = np.union1d(q.front, q.tris)
            if selected and not np.isin(part, saved).all():
                continue
            shift = flat_parallax(q, saved, eyes, source, focal_px, seen)
            trials.append((shift, replace(q, visible_eyes=np.flatnonzero(seen))))
        return min(trials, key=lambda trial: trial[0], default=(np.inf, p))

    @cache
    def piece(group, row_bytes, cuts=()):
        rows = np.frombuffer(row_bytes, dtype=np.intp)
        if not len(rows):
            return None
        pos, tris = compact(src.p, src.tri_v[rows])
        if not place:
            return Piece(str(group), pos, tris, 1)
        owners = src.tri_o[rows]
        if cuts:
            local = with_triangles(src, tris, tris, np.zeros(len(rows), dtype=int),
                                   p=pos, tri_o=owners, colors=None, uv=())
            cards = []
            for key, lip in cuts:
                q = candidate(*key)[1]
                plane = q.hole.plane
                wall = replace(plane, tris=np.flatnonzero(np.isin(rows, plane.tris)))
                cards.append((replace(q, hole=replace(q.hole, plane=wall), lip=np.reshape(lip, (2, 2))), dict(points=[])))
            cut, _ = cut_wall(local, cards, np.zeros(len(rows), dtype=bool), protected=protected[rows])
            if not len(cut.tri_v):
                return None
            pos, tris = compact(cut.p, cut.tri_v)
            rim = np.concatenate([r["points"] for _, r in cards])
            owners = cut.tri_o
        pos, tris = weld_keeping(pos, tris)
        locks = rim_locks(np.rint(pos / tick), np.rint(rim / tick)) if cuts else np.zeros(len(pos), dtype=bool)
        pos[locks] = np.rint(pos[locks] / tick) * tick
        return rest_piece(group, pos, np.zeros_like(pos), tris, owners, owners, locks)[0]

    @cache
    def coverage(keys):
        shifts, pockets = zip(*(candidate(*key) for key in keys))
        sizing = None
        sizes = [None] * len(keys)
        if place:
            pockets = bounded_lips(pockets)
            pitches = [probe_pixels(p, eyes, focal_px)[0] for p in pockets]
            sizing = budget_scale(pockets, pitches, budget)
            sizes = [picture_size(p.loops[0], pitch * sizing[0]) for p, pitch in zip(pockets, pitches, strict=True)]
        removed = np.zeros(len(groups), dtype=bool)
        states, offers = {}, []
        for key, p, shift, size in zip(keys, pockets, shifts, sizes, strict=True):
            saved = np.union1d(p.front, p.tris)
            saved = saved[~removed[saved]]
            removed[saved] = True
            interior = np.intersect1d(p.tris, saved)
            p = replace(p, tris=interior, front=np.setdiff1d(saved, interior))
            nearby = pocket_faces(p, search, protected)[0] if place else saved[:0]
            nearby = np.union1d(nearby, p.fragments)
            pairs, rings = [], []
            for group in np.unique(groups[np.union1d(saved, nearby)]):
                rows = pieces[group]
                before, cuts = states.get(group, (piece(group, rows.astype(np.intp).tobytes()), ()))
                left = rows[~removed[rows]].astype(np.intp).tobytes()
                rest = piece(group, left, cuts)
                if before is not None:
                    pairs.append((before, rest))
                if place and np.any(groups[nearby] == group) and rest is not None:
                    cuts += ((key, tuple(p.lip.ravel())),)
                    cut = piece(group, left, cuts)
                    rings.append((cut, rest))
                    rest = cut
                states[group] = rest, cuts
            if place:
                p = replace(p, picture=tuple(size))
            cost = len(RIM_TRIANGLES) * (len(picture_tiles(size)) if place else 1)
            offers.append((key[0], p, saved, cost, shift, pairs, rings))
        return offers, sizing

    def price(share):
        def grow(indices):
            keys = [(i, ()) for i in indices]
            offers, sizing = coverage(tuple(keys))
            for slot, i in enumerate(indices):
                if offers[slot][4] > PARALLAX_LIMIT:
                    continue
                for j in range(len(growth[i])):
                    trial = keys.copy()
                    trial[slot] = i, (*keys[slot][1], j)
                    if candidate(*trial[slot])[0] > PARALLAX_LIMIT:
                        continue
                    proposed, scale = coverage(tuple(trial))
                    old, new = [price_offer(row, share, choice) for row in (offers[slot], proposed[slot])]
                    if new.floor_saved - new.triangles > old.floor_saved - old.triangles:
                        keys, offers, sizing = trial, proposed, scale
            return offers, sizing

        return chosen_cards(grow, len(detected), len(groups), choice, share)

    return price


def ring_cost(rings, share):
    """Signed change in the remaining groups at the allocation floor."""
    return sum(-floor_saving(rest, cut, share) for cut, rest in rings)


def price_offer(offer, share, choice):
    _, pocket, saved, triangles, shift, pairs, rings = offer
    texels = int(np.prod(pocket.picture)) if getattr(pocket, "picture", ()) else 0
    floor = sum(floor_saving(whole, rest, share) for whole, rest in pairs)
    ring = ring_cost(rings, share)
    card = len(saved) and floor > triangles + ring and (choice == "card" or (choice == "auto" and shift <= PARALLAX_LIMIT))
    reason = ("saving" if card else "fit" if choice == "fit" else "shift"
              if choice == "auto" and shift > PARALLAX_LIMIT else "no rows" if not len(saved) else "saving too low")
    return Choice(len(saved), floor - ring, triangles + ring, shift, bool(card), ring, triangles, texels, reason)


def chosen_cards(coverage, count, triangles, choice, share):
    """Reprice after drops so shared cuts are charged once in opening order."""
    choices, evaluated = [None] * count, [None] * count
    active = tuple(range(count))
    while active:
        freed = np.zeros(triangles, dtype=bool)
        kept = []
        offers, sizing = coverage(active)
        measure_floors((p for row in offers for pair in row[5] + row[6] for p in pair), share)
        for row in offers:
            index, pocket, saved = row[:3]
            evaluated[index] = pocket
            choices[index] = price_offer(row, share, choice)
            if choices[index].card:
                kept.append((index, pocket))
                freed[saved] = True
        log(f"openings round: {len(kept)} of {len(active)} cards kept, {freed.sum()} freed")
        if len(kept) == len(active) or not kept:
            variants = tuple((p.card_depth, p.loops[0].tobytes(), p.picture, p.tris.tobytes(), p.front.tobytes())
                             for _, p in kept if p is not None)
            return OpeningChoice(tuple(index for index, _ in kept), kept, freed, choices, variants, evaluated, sizing)
        active = tuple(index for index, _ in kept)

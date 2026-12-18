"""Price a flat capture against the source visible from the region."""

from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import cache
from hashlib import sha256
from itertools import combinations
import sqlite3
from time import perf_counter
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.cards.floor_saving import floor_saving
from r3d.cards.openings.pockets import COVERAGE_SAMPLES, card_query, verify_coverage
from r3d.geometry import compact, grouped_indices, weld_map
from r3d.objects.allocate import Piece, cap, measure_floors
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


# Bump when the collapse policy or shape thresholds change.
PRICE_VERSION = 1


def _piece_key(*arrays):
    digest = sha256()
    for array in arrays:
        if array is not None:
            digest.update(repr((array.dtype.str, array.shape)).encode())
            digest.update(np.ascontiguousarray(array))
    return digest.hexdigest()


def _measure_prices(pieces, share, prices, rest_keys, *, reused=0):
    """Share exact prices across drop rounds and imports, including the outline cap."""
    from bake.bake import default_cache

    begin = perf_counter()
    disk = 0
    pending, keyed, local = {}, [], []
    for piece in pieces:
        if piece is None:
            continue
        geometry = rest_keys.get(id(piece))
        if geometry is None:
            if piece.constant or piece.measure is not None:
                local.append(piece)
                continue
            geometry = _piece_key(piece.positions, piece.triangles, piece.vertex_lock)
        key = f"{geometry}-{piece.copies}-{piece.fixed}-{float(share).hex()}"
        keyed.append((piece, key))
        if key not in prices:
            pending[key] = piece
    if not pending:
        count = measure_floors(local, share)[0] if local else 0
    else:
        root = default_cache()
        root.mkdir(parents=True, exist_ok=True)
        # One transaction per batch, with no writer lock held during measurement.
        with closing(sqlite3.connect(root / f"opening-prices-{PRICE_VERSION}.sqlite")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS prices (key TEXT PRIMARY KEY, error REAL, floor INTEGER, "
                       "limit_error REAL, best INTEGER)")
            for key in list(pending):
                row = db.execute("SELECT error, floor, limit_error, best FROM prices WHERE key=?", (key,)).fetchone()
                if row is not None:
                    disk += 1
                    prices[key] = row
                    del pending[key]
            todo = [*local, *pending.values()]
            count = measure_floors(todo, share)[0] if todo else 0
            for key, piece in pending.items():
                limit = cap(piece, share)
                prices[key] = *piece._outline_floor, limit, piece._prices[limit]
            with db:
                db.executemany("INSERT OR IGNORE INTO prices VALUES (?, ?, ?, ?, ?)",
                               ((key, *prices[key]) for key in pending))
    for piece, key in keyed:
        error, floor, limit, best = prices[key]
        piece.__dict__["_outline_floor"] = error, floor
        piece._prices[limit] = best
    total = reused + len(keyed) + len(local)
    log(f"openings timing: pieces priced={total} memory={total - disk - count} disk={disk} "
        f"measured={count} {perf_counter() - begin:.3f}s")


def opening_candidates(src, detected, source, eyes, seed, focal_px, choice, *, tick=None, budget=None,
                       curve_rows=(), growth=None, preview=False, report=log):
    """Trace once per candidate set and retain measured pieces across floor shares."""
    from shapely import Polygon, covers, intersects_xy, relate_pattern
    from r3d.cards.openings.capture import picture_size, probe_pixels
    from r3d.cards.openings.emit import RIM_TRIANGLES, budget_scale, picture_tiles, rim_mesh
    from r3d.cards.openings.ornaments import FACE, cut_wall, pocket_faces, slab_section, volume_cuts
    from r3d.cards.openings.street import nearest_opening_eye
    from r3d.cards.openings.pockets import bounded_lips, lip_constraints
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

    endpoints = {}
    interned, rest_keys, prices = {}, {}, {}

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
                q = endpoints[key][1]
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
        owners = np.unique(owners, return_inverse=True)[1].reshape(-1)
        identity = _piece_key(pos, tris, owners, locks)
        if identity not in interned:
            interned[identity] = rest_piece(group, pos, np.zeros_like(pos), tris, owners, owners, locks)[0]
            rest_keys[id(interned[identity])] = identity
        return interned[identity]

    @cache
    def offer(key, lip, nearby, previous, scale):
        shift, p = endpoints[key]
        if place:
            p = replace(p, lip=np.reshape(lip, (2, 2)))
        wanted = np.union1d(p.front, p.tris)
        pairs, rings, changes, claimed = [], [], {}, []
        for group, row_bytes, cuts in previous:
            rows = np.frombuffer(row_bytes, dtype=np.intp)
            take = np.isin(rows, wanted)
            if not take.any() and group not in nearby:
                continue
            claimed.append(rows[take])
            left = rows[~take].tobytes()
            before = piece(group, row_bytes, cuts)
            rest = piece(group, left, cuts)
            if before is not None:
                pairs.append((before, rest))
            if place and group in nearby and rest is not None:
                cuts += ((key, lip),)
                cut = piece(group, left, cuts)
                rings.append((cut, rest))
            changes[group] = left, cuts
        saved = np.sort(np.concatenate(claimed)) if claimed else wanted[:0]
        interior = np.intersect1d(p.tris, saved)
        p = replace(p, tris=interior, front=np.setdiff1d(saved, interior))
        cost = len(RIM_TRIANGLES)
        if place:
            size = picture_size(p.loops[0], pitch(key) * scale)
            p = replace(p, picture=tuple(size))
            cost = corner_cost(p, 1 / tick) if preview else cost * len(picture_tiles(size))
        return (key[0], p, saved, cost, shift, pairs, rings), changes

    @cache
    def pitch(key):
        return probe_pixels(endpoints[key][1], eyes, focal_px)[0]

    @cache
    def original(group):
        return pieces[group].astype(np.intp).tobytes(), ()

    @cache
    def coverage(keys, layout=None):
        """Apply shared cuts in opening order at the joint lip and texture limits."""
        if layout is None:
            pockets = [endpoints[key][1] for key in keys]
            sizing = None
            if place:
                limits = ((pair[end], weights, half) for pair in combinations(range(len(keys)), 2)
                          for end, weights, half in lip_constraints(*(pockets[i] for i in pair)))
                pockets = bounded_lips(pockets, limits)
                sizing = budget_scale(pockets, [pitch(key) for key in keys], budget)
        else:
            # Keep the first lips and pitch. A drop must not buy extra tiles for its neighbours.
            initial, sizing = coverage(layout)
            pockets = [initial[i][1] for i, _ in keys]
        scale = sizing[0] if sizing else None
        states, offers = {}, []
        for key, p in zip(keys, pockets):
            local = pocket_faces(p, search, protected)[0] if place else p.tris[:0]
            nearby = frozenset(groups[np.union1d(local, p.fragments)])
            touched = sorted(nearby.union(groups[p.front], groups[p.tris]))
            previous = tuple((group, *states.get(group, original(group))) for group in touched)
            row, changes = offer(key, tuple(p.lip.ravel()) if place else (), nearby, previous, scale)
            states.update(changes)
            offers.append(row)
        return offers, sizing

    @cache
    def grow():
        start = perf_counter()
        rims = tuple((i, ()) for i in range(len(detected)))
        endpoints.update((key, candidate(*key)) for key in rims)
        log(f"openings timing: coverage {perf_counter() - start:.3f}s")
        start = perf_counter()
        grown = list(rims)
        trials = 0
        for i, rim in enumerate(rims):
            if endpoints[rim][0] > PARALLAX_LIMIT:
                continue
            best = endpoints[rim]
            for j in range(len(growth[i])):
                trials += 1
                trial = i, (*grown[i][1], j)
                result = candidate(*trial)
                if result[0] <= PARALLAX_LIMIT:
                    grown[i], best = trial, result
            endpoints[grown[i]] = best
        log(f"openings timing: growth trials={trials} {perf_counter() - start:.3f}s")
        return rims, tuple(grown)

    def price(share, *, rejected=None, report=report):
        start = perf_counter()
        rims, grown = grow()
        measured, priced = set(), {}

        def batch(rows):
            pending = {id(p): p for row in rows for pair in row[5] + row[6] for p in pair
                       if p is not None}
            if pending:
                fresh = [p for key, p in pending.items() if key not in measured]
                _measure_prices(fresh, share, prices, rest_keys, reused=len(pending) - len(fresh))
                measured.update(pending)
            for row in rows:
                if id(row) not in priced:
                    priced[id(row)] = price_offer(row, share, choice)

        base, _ = coverage(rims)
        full, _ = coverage(grown)
        batch(base + [full[i] for i, key in enumerate(grown) if key != rims[i]])
        selected = list(rims)
        for i, key in enumerate(grown):
            row = base[i]
            if key != rims[i]:
                old, new = priced[id(row)], priced[id(full[i])]
                if new.floor_saved - new.triangles > old.floor_saved - old.triangles:
                    selected[i] = key

        layout = tuple(selected)

        def joint(indices):
            keys = tuple(layout[i] for i in indices)
            rows, sizing = coverage(keys) if keys == layout else coverage(keys, layout)
            for_reprice = [row for row in rows if id(row) not in priced]
            batch(for_reprice)
            return rows, sizing

        def evaluate(row):
            if rejected and row[0] in rejected:
                return rejected[row[0]][1]
            return priced[id(row)]

        result = chosen_cards(joint, len(detected), len(groups), choice, share, evaluate=evaluate)
        if report is not None:
            for index, price in enumerate(result.prices):
                report_store(report, index, result.evaluated[index], price)
        log(f"openings timing: total share={share:g} {perf_counter() - start:.3f}s")
        return result

    return price


def ring_cost(rings, share):
    """Signed change in the remaining groups at the allocation floor."""
    return sum(-floor_saving(rest, cut, share) for cut, rest in rings)


def price_offer(offer, share, choice):
    _, pocket, saved, triangles, shift, pairs, rings = offer
    texels = int(np.prod(pocket.picture)) if getattr(pocket, "picture", ()) else 0
    floor = sum(floor_saving(whole, rest, share) for whole, rest in pairs)
    ring = ring_cost(rings, share)
    if not len(saved):
        card, reason = False, "no rows"
    elif choice is None:
        card, reason = True, "measurement"
    elif choice == "fit":
        card, reason = False, "fit"
    elif choice == "auto" and shift > PARALLAX_LIMIT:
        card, reason = False, "shift"
    elif floor <= triangles + ring:
        card, reason = False, "joint" if ring > 0 and ring >= floor else "saving too low"
    else:
        card, reason = True, "saving"
    return Choice(len(saved), floor - ring, triangles + ring, shift, card, ring, triangles, texels, reason)


def corner_cost(pocket, scale):
    """Price a tiled lid before a fitted wall boundary is available."""
    from r3d.cards.openings.emit import rim_mesh

    plane = pocket.hole.plane
    border = pocket.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    return sum(len(t) for _, _, t in rim_mesh(pocket, pocket.picture, border=border, scale=scale))


def report_store(report, index, p, price, *, preview=False):
    from r3d.cards.openings.emit import RIM_TRIANGLES, picture_tiles

    detected = replace(p, envelope=None)
    rim = np.ptp(detected.outline @ detected.axes.T, axis=0)
    size = np.ptp(p.outline @ p.axes.T, axis=0)
    card = len(RIM_TRIANGLES) * (len(picture_tiles(p.picture)) if p.picture else 1)
    triangles = price.triangles
    lid = triangles - card
    index = index if p.opening_id is None else p.opening_id
    replaced = price.floor_saved + price.ring
    stage = "preview" if preview else "store"
    report(f"openings {stage}: {index} position={p.centre} size={rim} "
           f"rim={rim} footprint={size} ratio={np.prod(size) / np.prod(rim):g} "
           f"plane={p.plane_name} depth={p.card_depth:g} shift_px={price.parallax_px:g} rows={price.saved} "
           f"floor={replaced} ring={price.ring} triangles={triangles} "
           f"card={card} lid={lid} joint={price.ring} replaced={replaced} "
           f"texels={price.texels} net={triangles + price.ring - replaced} {'kept' if price.card else 'dropped'} {price.reason}")


def chosen_cards(coverage, count, triangles, choice, share, *, evaluate=None):
    """Reprice after drops so shared cuts are charged once in opening order."""
    choices, evaluated = [None] * count, [None] * count
    prices = {}
    active = tuple(range(count))
    while active:
        freed = np.zeros(triangles, dtype=bool)
        kept = []
        offers, sizing = coverage(active)
        if evaluate is None:
            pieces = {id(p): p for row in offers for pair in row[5] + row[6] for p in pair}
            _measure_prices(pieces.values(), share, prices, {})
        for row in offers:
            index, pocket, saved = row[:3]
            evaluated[index] = pocket
            previous = choices[index]
            price = evaluate(row) if evaluate else price_offer(row, share, choice)
            if previous and previous.card and not price.card:
                price = price._replace(reason=f"dependent (previous_net={previous.triangles - previous.floor_saved})")
            choices[index] = price
            if choices[index].card:
                kept.append((index, pocket))
                freed[saved] = True
        log(f"openings round: {len(kept)} of {len(active)} cards kept, {freed.sum()} freed")
        if len(kept) == len(active) or not kept:
            variants = tuple((p.card_depth, p.loops[0].tobytes(), p.picture, p.tris.tobytes(), p.front.tobytes())
                             for _, p in kept if p is not None)
            return OpeningChoice(tuple(index for index, _ in kept), kept, freed, choices, variants, evaluated, sizing)
        active = tuple(index for index, _ in kept)

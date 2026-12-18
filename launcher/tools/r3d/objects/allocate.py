"""Allocate drawn and stored triangles by a shared shape error."""

import math
from bisect import bisect_right
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from functools import cache, cached_property
from multiprocessing import get_all_start_methods, get_context, set_forkserver_preload
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Callable

import numpy as np
from scipy.ndimage import distance_transform_edt

from r3d import log
from r3d.geometry import bounds_diagonal
from r3d.import_settings import SettingsError
from r3d.mapped_file import read_mapped, write_mapped
from r3d.meshopt import load_library
from r3d.objects.detail import SourceSurface, level, surface_limit
from r3d.objects.view_raster import coverage_width, mask_iou, outline_fill, outline_spill, outline_thickness, polygon_depth
from r3d.worker_pool import worker_pool

# The finest floor reserves more detail for each individual piece.
FLOOR_SHARE = 0.05
# A 488-triangle cafe chair held its shape at 0.2 of its diagonal
# and broke into eight shards at 0.4.
MAX_FLOOR_SHARE = 0.2
OUTLINE_SIDE = 64
# At 0.45 the street light keeps its post and arms (IoU 0.86 to 0.88 with them, 0.43 to 0.46 without), with the fewest floor triangles among measured thresholds.
OUTLINE_IOU = 0.45
# A dominant slab can hide lost arc coverage at the base overlap threshold.
REFINED_OUTLINE_IOU = 0.5
OUTLINE_VIEWS = ((1, 2), (0, 2), (0, 1))
# A collapse may draw outside each view's outline by this share of the outline's thickness, or one pixel:
# a 548-triangle arch ring keeps its curve (1 px of 4.5 at 94 triangles) and loses its 62-triangle zigzag
# stand-in (2 px). Drawing less, as pruning small separate parts does, spills nothing. The limit is set on
# the base view and held in source units when a view refines, so a floor follows the outline, not the side.
OUTLINE_SPILL = 0.3
OUTLINE_SPILL_PIXELS = 1.0
# An arcade's thin view needs more pixels to measure spill around its openings.
OUTLINE_SIDE_MAX = 256
OUTLINE_THICKNESS = 2 * OUTLINE_SPILL_PIXELS / OUTLINE_SPILL
# At 64 px the tilted wall and plank fill at least 70% of their hulls, the arcade 52%, and the arch ring 33%.
# The arcade on a slab dips to 57% at 128 px as its arches resolve.
# A quarter-cylinder wall refines like an arch ring because their views have the same shape.
OUTLINE_HULL_FILL = 0.60
# From 64 to 128 px the edge-on wavy sheet's width stays flat. The arcade and arcade on a slab gain at least 20%.
OUTLINE_WIDTH_GROWTH = 1.15
# A 4% diagonal tolerance admits measured relief even along the thin axis.
INSIDE_DEPTH = 0.04
# The lowest measured agreement, 0.30, needs the smallest budgets in both dense scenes.
INSIDE_AGREEMENT = 0.3
# A repeated shape is seen up close at each copy while runtime LOD thins it far away, so its relief keeps one
# outline pixel of depth over most of it: a 3,207-triangle lion relief reads as a face at 409 triangles, as a
# blob at 60.
REPEAT_INSIDE_AGREEMENT = 0.6
# Its features are mostly turns of the surface that depth barely sees, so it also keeps each pixel's slope at
# least as well as the lion at 444 triangles, which still reads as a face (54% within 20 degrees); at 358 (49%)
# its face is a blob.
REPEAT_SHADING_ANGLE = 20.0
REPEAT_SHADING_AGREEMENT = 0.5
# Seam splits a fit adds per triangle of its start's rest. Measured fits split 8.0% (5,422 of a 67,707-triangle
# rest), 3.8% (1,151 of 30,019) and 2.7% (352 of 12,913); 0.09 holds the highest with margin.
SPLIT_RATE = 0.09
# Leave part of each budget after fixed triangles for the shared error to spend.
FLOOR_BUDGET_SHARE = 0.75
# Small card batches cost less to sample locally than to start the worker processes.
FLOOR_POOL_TRIANGLES = 1024
# The simplifier takes a float32 error.
ERROR_RESOLUTION = float(np.finfo(np.float32).eps)
BISECTION_TOLERANCE = 1e-3
GRID_STEP = math.sqrt(2)
GRID_FINE_STEPS = math.ceil(math.log(FLOOR_SHARE / ERROR_RESOLUTION, GRID_STEP))
GRID_COARSE_STEPS = math.floor(2 * math.log2(MAX_FLOOR_SHARE / FLOOR_SHARE))
# Powers of two give exact floor shares on the even steps of the sqrt(2) grid.
FLOOR_SHARES = tuple(FLOOR_SHARE * 2 ** (k / 2) for k in range(GRID_COARSE_STEPS + 1))
REFINE_SLACK = 0.01
# Geometric halvings between the coarsest matching grid error and the next, failing one: a 2,215-triangle pot
# placed 8 times matches at 460 triangles three halvings past the grid's 753.
FLOOR_REFINE_STEPS = 3
REFINE_STEPS = 8
_worker_pieces = ()


@dataclass(frozen=True)
class Piece:
    """A rest group, prototype or stand-in with positions in source units."""

    name: str
    positions: np.ndarray
    triangles: np.ndarray
    copies: int
    measure: Callable | None = None
    fixed: int = 0
    constant: bool = False
    vertex_lock: np.ndarray | None = None
    without_rim: "Piece | None" = field(default=None, repr=False, compare=False)
    _prices: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def _candidate(self, error, *, beat=None):
        if self.constant:
            return self.positions, self.triangles, len(self.triangles)
        if self.measure is None:
            source = self._surface
            triangles = level(source.positions, self.triangles, error, source=source,
                              vertex_lock=self.vertex_lock, beat=beat)
            return self.positions, triangles, max(len(triangles), self.minimum)
        positions, triangles, _ = (self.measure(error) if beat is None
                                   else self.measure(error, beat=beat + self.fixed))
        return positions, triangles, len(triangles) - self.fixed

    def count(self, error):
        return self._candidate(error)[2]

    @cached_property
    def _outline_frame(self):
        points = self.positions[np.unique(self.triangles)]
        low = points.min(axis=0)
        extent = points.max(axis=0) - low
        # A shared scale keeps thin features from filling the view along their short axes.
        scale = extent.max() or self.diagonal * ERROR_RESOLUTION
        return low - (scale - extent) / 2, scale

    def _view_triangles(self, positions, triangles):
        low, extent = self._outline_frame
        return (positions[triangles] - low) / extent

    @cached_property
    def _source_outlines(self):
        """Each spill view's resolution, distances to the source mask and allowed spill."""
        outlines = []
        for axis, view in enumerate(self._source_depth[::2]):
            side, mask = OUTLINE_SIDE, np.isfinite(view)
            thickness = outline_thickness(mask)
            base_spill = max(OUTLINE_SPILL * thickness, OUTLINE_SPILL_PIXELS)
            while side < OUTLINE_SIDE_MAX and thickness < OUTLINE_THICKNESS:
                width = coverage_width(mask)
                if not width:
                    break
                finer = np.isfinite(next(self._depth_views(self.positions, self.triangles, side * 2, axes=(axis,))))
                if coverage_width(finer) < OUTLINE_WIDTH_GROWTH * width:
                    break
                if outline_fill(mask) >= OUTLINE_HULL_FILL and outline_fill(finer) >= OUTLINE_HULL_FILL:
                    break
                side, mask = side * 2, finer
                thickness = outline_thickness(mask)
            limit = base_spill * ((side - 1) / (OUTLINE_SIDE - 1))
            outlines.append((side, distance_transform_edt(~mask), limit))
        return tuple(outlines)

    def _outlines_stay(self, positions, triangles, views):
        for axis, (side, away, limit) in enumerate(self._source_outlines):
            drawn = (views[2 * axis] if side == OUTLINE_SIDE
                     else next(self._depth_views(positions, triangles, side, axes=(axis,))))
            mask = np.isfinite(drawn)
            if (outline_spill(away, mask) > limit
                    or (side != OUTLINE_SIDE and mask_iou(away == 0, mask) < REFINED_OUTLINE_IOU)):
                return False
        return True

    def _outline_iou(self, views):
        return tuple(mask_iou(np.isfinite(source), np.isfinite(drawn))
                     for source, drawn in zip(self._source_depth[::2], views[::2], strict=True))

    def outline_iou(self, positions, triangles):
        return self._outline_iou(tuple(self._depth_views(positions, triangles)))

    def _depth_views(self, positions, triangles, side=OUTLINE_SIDE, *, axes=range(len(OUTLINE_VIEWS))):
        corners = self._view_triangles(positions, triangles)
        depth_scale = self._outline_frame[1] / self.diagonal
        for axis in axes:
            pixels = corners[:, :, OUTLINE_VIEWS[axis]] * (side - 1)
            depths = corners[:, :, axis] * depth_scale
            yield from polygon_depth(pixels, depths, side, conservative=True)

    @cached_property
    def _pixel_depth(self):
        """One pixel of the base view in the depth views' units."""
        return self._outline_frame[1] / self.diagonal / (OUTLINE_SIDE - 1)

    @cached_property
    def _source_depth(self):
        return tuple(self._depth_views(self.positions, self.triangles))

    def _inside_matches(self, positions, triangles, *, views=None):
        if views is None:
            views = self._depth_views(positions, triangles)
        if self.copies > 1:
            tolerance, agreement = self._pixel_depth, REPEAT_INSIDE_AGREEMENT
        else:
            tolerance, agreement = INSIDE_DEPTH, INSIDE_AGREEMENT
        for source, drawn in zip(self._source_depth, views, strict=True):
            covered = np.isfinite(source)
            agree = np.abs(drawn[covered] - source[covered]) <= tolerance
            if np.count_nonzero(agree) < agreement * len(agree):
                return False
        return True

    def _view_normals(self, views):
        """Each pixel's surface normal from its depth slope, NaN where a neighbour is uncovered."""
        spacing = self._pixel_depth
        for depth in views:
            rows, columns = np.gradient(np.where(np.isfinite(depth), depth, np.nan), spacing)
            normal = np.stack((-columns, -rows, np.ones_like(rows)), axis=-1)
            yield normal / np.linalg.norm(normal, axis=-1, keepdims=True)

    @cached_property
    def _source_normals(self):
        return tuple(self._view_normals(self._source_depth))

    def _shading_matches(self, views):
        least = math.cos(math.radians(REPEAT_SHADING_ANGLE))
        for source, drawn in zip(self._source_normals, self._view_normals(views), strict=True):
            covered = np.isfinite(source[..., 0])
            # An uncovered drawn neighbour gives NaN, which never agrees.
            agree = np.sum(source[covered] * drawn[covered], axis=-1) >= least
            if np.count_nonzero(agree) < REPEAT_SHADING_AGREEMENT * len(agree):
                return False
        return True

    def _sample(self, error, *, beat=math.inf):
        if beat < math.inf and self.measure is None and not self.constant and self.minimum >= beat:
            return self.minimum, False
        positions, triangles, count = self._candidate(error, beat=None if beat == math.inf else beat)
        if count >= beat:
            return count, False
        if (self.constant or not len(self.triangles) or not self.diagonal
                or (positions is self.positions and triangles is self.triangles)):
            return count, True
        return count, self.matches_shape(positions, triangles)

    def matches_shape(self, positions, triangles):
        views = tuple(self._depth_views(positions, triangles))
        return (all(score >= OUTLINE_IOU for score in self._outline_iou(views))
                and self._inside_matches(positions, triangles, views=views)
                and (self.copies == 1 or self._shading_matches(views))
                and self._outlines_stay(positions, triangles, views))

    @cached_property
    def _outline_floor(self):
        """The coarsest error that meets all views, and its measured count: the coarsest matching grid point, refined
        toward the next grid point by FLOOR_REFINE_STEPS halvings."""
        if self.constant or not len(self.triangles) or not self.diagonal:
            return math.inf, None
        errors = list(self._measured_curve[0])
        for index in range(len(errors) - 1, -1, -1):
            count, matches = self._sample(errors[index])
            if not matches:
                continue
            low, high = errors[index], errors[index + 1] if index + 1 < len(errors) else None
            for _ in range(FLOOR_REFINE_STEPS if low > 0 and high is not None else 0):
                middle = math.sqrt(low * high)
                middle_count, middle_matches = self._sample(middle)
                if middle_matches:
                    low, count = middle, middle_count
                else:
                    high = middle
            return low, count
        return 0.0, len(self.triangles) - self.fixed

    @property
    def outline_limit(self):
        return self._outline_floor[0]

    @cached_property
    def _surface(self):
        return SourceSurface(self.positions - self.positions[0], self.triangles)

    @cached_property
    def minimum(self):
        from .stand_ins import box_minimum

        return box_minimum(self.positions, self.triangles)

    @cached_property
    def diagonal(self):
        return bounds_diagonal(self.positions)

    @cached_property
    def _measured_curve(self):
        """The error grid and the running minima for its measured prefix."""
        diagonal = self.diagonal
        errors = [0.0]
        if diagonal > 0 and not self.constant:
            errors.extend(diagonal * FLOOR_SHARE * GRID_STEP ** k for k in range(-GRID_FINE_STEPS, 0))
            errors.extend(diagonal * share for share in FLOOR_SHARES)
        return errors, []


@dataclass(frozen=True)
class Splits:
    """A fit's seam splits on the start's rest: the named pieces plus `held` rest triangles outside them, at `rate`
    added triangles per rest triangle."""

    rate: float = 0.0
    pieces: frozenset = frozenset()
    held: int = 0


def split_reserve(rest, rate=SPLIT_RATE) -> int:
    """The triangles a fitted start leaves free in both totals for the seam splits of its `rest` triangles."""
    return math.ceil(rate * rest)


@dataclass(frozen=True)
class SharedError:
    """The selected error, each piece's nominal count and the floor share."""

    error: float
    counts: dict[str, int]
    floor_share: float = FLOOR_SHARE


def _init_worker(path, layout):
    global _worker_pieces
    _worker_pieces = read_mapped(path, layout)


def _count_point(task):
    index, error = task
    return _worker_pieces[index]._sample(error)


def _outline_piece(index):
    return _worker_pieces[index]._outline_floor


@contextmanager
def _measurement_pool(pieces, *, outlines=True):
    with ExitStack() as stack:
        @cache
        def pool():
            load_library()
            method = "forkserver" if "forkserver" in get_all_start_methods() else "spawn"
            if method == "forkserver":
                set_forkserver_preload([__name__, "r3d.simplify"])
            directory = stack.enter_context(TemporaryDirectory(prefix="r3d-allocation-"))
            path = Path(directory) / "pieces"
            return stack.enter_context(worker_pool(initializer=_init_worker, initargs=(path, write_mapped(path, pieces)),
                                                   context=get_context(method)))

        if not outlines:
            yield pool
            return
        need_outlines = sorted((i for i, piece in enumerate(pieces)
                                if "_outline_floor" not in piece.__dict__ and not piece.constant),
                               key=lambda i: -len(pieces[i].triangles))
        if len(need_outlines) > 1:
            for index, floor in zip(need_outlines, pool().map(_outline_piece, need_outlines)):
                pieces[index].__dict__["_outline_floor"] = floor

        yield pool


def _measure(pieces, limits, pool=None):
    tasks, pending, floors = [], [], {}
    for index, (piece, limit) in enumerate(zip(pieces, limits)):
        errors, counts = piece._measured_curve
        floor, floor_count = piece.__dict__.get("_outline_floor", (None, None))
        # A refined outline floor joins the grid; cap() keeps every earlier measurement below it.
        if floor is not None and 0 < floor < math.inf and floor not in errors:
            position = bisect_right(errors, floor)
            assert position >= len(counts), f"{piece.name}: measured past its outline floor"
            errors.insert(position, floor)
        end = bisect_right(errors, limit) or len(errors)
        for error in errors[len(counts):end]:
            tasks.append((index, error))
            if error == floor:
                floors[index, error] = floor_count, True
            else:
                pending.append((index, error))
    if pool is not None and len(pending) > 1:
        # Stable order keeps each piece's results in ascending error order.
        pending.sort(key=lambda task: -len(pieces[task[0]].triangles))
        measured = pool().map(_count_point, pending)
    else:
        measured = (pieces[index]._sample(error) for index, error in pending)
    samples = dict(zip(pending, measured))
    samples.update(floors)
    for task in tasks:
        index, _ = task
        count, matches = samples[task]
        counts = pieces[index]._measured_curve[1]
        if counts:
            count = min(count, counts[-1]) if matches else counts[-1]
        counts.append(count)


def cap(piece, share) -> float:
    return min(share * piece.diagonal, piece.outline_limit)


def piece_error(piece, error, share=FLOOR_SHARE) -> float:
    """Maximum surface error in source units under the bounds and outline caps."""
    return min(error, cap(piece, share))


def _needs_measurement(piece, error):
    errors, counts = piece._measured_curve
    return len(counts) < bisect_right(errors, error)


def _price_piece(task):
    index, share = task
    return _floor_price(_worker_pieces[index], share)


def _floor_price(original, share):
    # Release surface and raster caches as soon as this price is known.
    piece = replace(original)
    if "_outline_floor" in original.__dict__:
        piece.__dict__["_outline_floor"] = original._outline_floor
    if not piece.constant and len(piece.triangles):
        piece.__dict__["_surface"] = SourceSurface(piece.positions - piece.positions[0], piece.triangles,
                                                  index_only=True)
    limit = cap(piece, share)
    floor, count = piece._outline_floor
    previous = max((error for error in original._prices if error <= limit), default=None)
    if previous is not None:
        best = original._prices[previous]
    else:
        best = count if floor == 0 else piece.count(0.)
        previous = 0.
    if floor <= limit:
        best = min(best, count)
    # Counts need not be monotone. Coarse candidates usually win, so try them first.
    for error in reversed(piece._measured_curve[0]):
        if previous < error <= limit and error != floor:
            candidate, matches = piece._sample(error, beat=best)
            if matches:
                best = candidate
    return piece._outline_floor, limit, best


def measure_floors(pieces, share):
    """Fill missing floor samples once per piece. The caller interns pieces by source rows."""
    unique = {id(piece): piece for piece in pieces if piece is not None}
    pending = [piece for piece in unique.values() if "_outline_floor" not in piece.__dict__
               or (cap(piece, share) not in piece._prices and _needs_measurement(piece, cap(piece, share)))]
    triangles = sum(len(piece.triangles) for piece in pending)
    if triangles >= FLOOR_POOL_TRIANGLES:
        surface_limit()
        pending.sort(key=lambda piece: -len(piece.triangles))
        with _measurement_pool(pending, outlines=False) as pool:
            tasks = ((index, share) for index in range(len(pending)))
            for piece, (floor, limit, best) in zip(pending, pool().map(_price_piece, tasks), strict=True):
                piece.__dict__["_outline_floor"] = floor
                piece._prices[limit] = best
    elif pending and all(piece.constant for piece in pending):
        _measure(pending, [cap(piece, share) for piece in pending])
    else:
        for piece in pending:
            floor, limit, best = _floor_price(piece, share)
            piece.__dict__["_outline_floor"] = floor
            piece._prices[limit] = best
    return len(pending), triangles


def piece_count(piece, error, share=FLOOR_SHARE) -> int:
    """Count a piece at its capped error, excluding faces charged separately."""
    error = piece_error(piece, error, share)
    if _needs_measurement(piece, error):
        _measure((piece,), (error,))
    errors, counts = piece._measured_curve
    return counts[bisect_right(errors, error) - 1]


def drawn_floor(piece, share) -> int:
    """The drawn triangles the floor check charges a piece at `share`: its count at its cap, once per copy."""
    if piece._prices and (limit := cap(piece, share)) in piece._prices:
        return piece.copies * piece._prices[limit]
    return piece.copies * piece_count(piece, math.inf, share)


def sample_error(piece, error) -> float:
    """Finest measured error that reaches the count available at an already capped error."""
    _measure((piece,), (error,))
    errors, counts = piece._measured_curve
    count = counts[bisect_right(errors, error) - 1]
    return errors[counts.index(count)]


def within(drawn, stored, triangles, ceiling) -> bool:
    """Whether the drawn and stored totals both fit."""
    return (triangles is None or drawn <= triangles) and (ceiling is None or stored <= ceiling)


def check(drawn, stored, triangles, ceiling):
    """Report both totals and limits when either budget is exceeded."""
    if not within(drawn, stored, triangles, ceiling):
        raise SettingsError(f"scene emitted {drawn} drawn triangles (budget {triangles}) and "
                            f"{stored} stored triangles (ceiling {ceiling})")


def _refine(pieces, below, best):
    calls = 0
    for piece in pieces:
        if below.counts[piece.name] == best.counts[piece.name]:
            continue
        limit = piece_error(piece, best.error, best.floor_share)
        errors, counts = piece._measured_curve
        high = bisect_right(errors, limit) - 1
        b = errors[high]
        if high <= 0:
            continue
        a = errors[high - 1]
        _measure((piece,), (a,))
        middle = math.sqrt(a * b) if a else b / 2
        if not a < middle < b:
            continue
        count, matches = piece._sample(middle)
        count = min(counts[high - 1], count) if matches else counts[high - 1]
        errors.insert(high, middle)
        counts.insert(high, count)
        counts[high + 1:] = np.minimum.accumulate([count, *counts[high + 1:]])[1:].tolist()
        calls += 1
    return calls


def allocate(pieces, drawn, stored, fixed=(0, 0), costs=None, splits=Splits()) -> SharedError:
    """Solve the floor and shared error, allowing estimated costs to overrun. `fixed` holds the (drawn, stored)
    triangles outside the pieces; each trial also charges both totals the split reserve of its rest."""
    pieces = tuple(pieces)
    estimated = costs is not None
    costs = {} if costs is None else costs

    def trial(error, share, full=False):
        counts = {}
        actual_drawn, actual_stored = fixed
        for piece in pieces:
            count = len(piece.triangles) - piece.fixed if full else piece_count(piece, error, share)
            counts[piece.name] = count
            extra, stored_meshes = costs.get(piece.name, (0, 1))
            actual_drawn += piece.copies * (count + extra)
            actual_stored += stored_meshes * (count + extra)
        reserve = split_reserve(sum(counts[name] for name in splits.pieces) + splits.held, splits.rate)
        return SharedError(error, counts, share), actual_drawn + reserve, actual_stored + reserve

    def fits(result):
        return within(result[1], result[2], drawn, stored)

    full = trial(0.0, FLOOR_SHARE, full=True)
    if fits(full):
        return full[0]

    walls = [piece for piece in pieces if piece.without_rim is not None]
    samples = (*pieces, *(piece.without_rim for piece in walls))
    history = []
    started = perf_counter()
    with _measurement_pool(samples) as pool:
        for share in FLOOR_SHARES:
            caps = [cap(piece, share) for piece in samples]
            high = max(caps[:len(pieces)], default=0.0)
            _measure(samples, caps, pool)
            floors = trial(high, share)
            # Charge only the incremental floor forced by locks. Trial counts already include it.
            held = [0, 0]
            wall = [0, 0]
            other = [0, 0]
            for piece in pieces:
                count = floors[0].counts[piece.name]
                stored_meshes = costs.get(piece.name, (0, 1))[1]
                category = other
                if piece.without_rim is not None:
                    free = min(count, piece_count(piece.without_rim, math.inf, share))
                    held[0] += piece.copies * (count - free)
                    held[1] += stored_meshes * (count - free)
                    count, category = free, wall
                category[0] += piece.copies * count
                category[1] += stored_meshes * count
            paid = tuple(base + rim for base, rim in zip(fixed, held))
            reserve = tuple(None if limit is None else FLOOR_BUDGET_SHARE * (limit - cost)
                            for limit, cost in zip((drawn, stored), paid))
            needed = tuple(total - cost for total, cost in zip(floors[1:], paid))
            split = (f"held rims {held[0]} drawn and {held[1]} stored, "
                     f"opening walls {wall[0]} drawn and {wall[1]} stored, "
                     f"other floors {other[0]} drawn and {other[1]} stored")
            log(f"  floors need {floors[1]} drawn and {floors[2]} stored triangles at share {share:g} "
                f"including {paid[0]} drawn and {paid[1]} stored fixed "
                f"({split}, drawn reserve {reserve[0]}, stored reserve {reserve[1]})")
            log(f"allocation timing: floors share={share:g} {perf_counter() - started:.3f}s")
            if within(*needed, *reserve):
                break
            over = [max(0, count - limit) if limit is not None else 0 for count, limit in zip(needed, reserve)]
            excess = [max(0, total - limit) if limit is not None else 0
                      for total, limit in zip(floors[1:], (drawn, stored))]
            history.append(f"share {share:g} floors {floors[1]}/{floors[2]}, held rims {held[0]}/{held[1]}, "
                           f"reserve over by {over[0]:g}/{over[1]:g}, budget over by {excess[0]}/{excess[1]}")
            started = perf_counter()
        else:
            if not estimated:
                raise SettingsError(f"floors need {floors[1]} drawn triangles and {floors[2]} stored triangles "
                                    f"including {paid[0]} drawn and {paid[1]} stored fixed triangles at share {share:g}, "
                                    f"over the reserve of {FLOOR_BUDGET_SHARE:g} after fixed triangles in budget "
                                    f"{drawn} and ceiling {stored} (drawn reserve {reserve[0]}, stored reserve "
                                    f"{reserve[1]}). Drawn/stored: " + " | ".join(history))
            return floors[0]

    minimum = ERROR_RESOLUTION * min((piece.diagonal for piece in pieces if piece.diagonal > 0), default=0.0)

    def bisect(best):
        below = full
        high = best[0].error
        low = high / 2
        while low > minimum:
            result = trial(low, share)
            if not fits(result):
                below = result
                break
            high, best = low, result
            low /= 2
        else:
            low = 0.0
        while (high - low > max(high * BISECTION_TOLERANCE, minimum)
               and below[0].counts != best[0].counts):
            middle = math.sqrt(low * high) if low > 0 else high / 2
            result = trial(middle, share)
            if fits(result):
                high, best = middle, result
            else:
                low, below = middle, result
        return below[0], best

    below, best = bisect(floors)
    started = perf_counter()
    rounds = calls = 0
    while rounds < REFINE_STEPS and all(
            limit is None or limit - total > REFINE_SLACK * limit
            for limit, total in zip((drawn, stored), best[1:])):
        added = _refine(pieces, below, best[0])
        if not added:
            break
        calls += added
        rounds += 1
        below, best = bisect(best)
    log(f"  refine: {rounds} rounds, {calls} extra level calls, {perf_counter() - started:.3f}s")
    return best[0]

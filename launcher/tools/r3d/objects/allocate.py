"""Allocate drawn and stored triangles by a shared shape error."""

import math
import mmap
import pickle
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from functools import cache, cached_property
from multiprocessing import get_all_start_methods, get_context, set_forkserver_preload
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Callable

import numpy as np

from r3d import log
from r3d.geometry import bounds_diagonal
from r3d.import_settings import SettingsError
from r3d.meshopt import load_library
from r3d.objects.detail import SourceSurface, level

# The finest floor reserves more detail for each individual piece.
FLOOR_SHARE = 0.05
# A 488-triangle cafe chair held its shape at 0.2 of its diagonal
# and broke into eight shards at 0.4.
MAX_FLOOR_SHARE = 0.2
# Leave part of each budget after fixed triangles for the shared error to spend.
FLOOR_BUDGET_SHARE = 0.75
# The simplifier takes a float32 error.
ERROR_RESOLUTION = float(np.finfo(np.float32).eps)
BISECTION_TOLERANCE = 1e-3
GRID_STEP = math.sqrt(2)
GRID_FINE_STEPS = math.ceil(math.log(FLOOR_SHARE / ERROR_RESOLUTION, GRID_STEP))
GRID_COARSE_STEPS = math.floor(2 * math.log2(MAX_FLOOR_SHARE / FLOOR_SHARE))
# Powers of two give exact floor shares on the even steps of the sqrt(2) grid.
FLOOR_SHARES = tuple(FLOOR_SHARE * 2 ** (k / 2) for k in range(GRID_COARSE_STEPS + 1))
REFINE_SLACK = 0.01
REFINE_STEPS = 8
# Keep mapped NumPy arrays aligned for their native kernels.
BUFFER_ALIGNMENT = 64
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

    def count(self, error):
        if self.constant:
            return len(self.triangles)
        if self.measure is None:
            source = self._surface
            count = len(level(source.positions, self.triangles, error, source=source))
            return max(count, self.minimum)
        return len(self.measure(error)[1]) - self.fixed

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
class SharedError:
    """The selected error, each piece's nominal count and the floor share."""

    error: float
    counts: dict[str, int]
    floor_share: float = FLOOR_SHARE


def _init_worker(path, graph_offset, spans):
    global _worker_pieces
    with path.open("rb") as stream:
        # NumPy views keep the mapping alive for the worker's lifetime.
        data = memoryview(mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_COPY))
        stream.seek(graph_offset)
        _worker_pieces = pickle.load(stream, buffers=(data[a:b] for a, b in spans))


def _piece_file(path, pieces):
    """Write the piece graph and its array buffers once for all worker processes."""
    spans = []
    with path.open("wb") as stream:
        def buffer(array):
            start = stream.tell()
            stream.write(bytes(-start % BUFFER_ALIGNMENT))
            start = stream.tell()
            stream.write(array.raw())
            spans.append((start, stream.tell()))

        graph = pickle.dumps(pieces, protocol=pickle.HIGHEST_PROTOCOL, buffer_callback=buffer)
        graph_offset = stream.tell()
        stream.write(graph)
    return graph_offset, spans


def _count_point(task):
    index, error = task
    return _worker_pieces[index].count(error)


def _measure(pieces, limits, pool=None):
    tasks = []
    for index, (piece, limit) in enumerate(zip(pieces, limits)):
        errors, counts = piece._measured_curve
        end = bisect_right(errors, limit) or len(errors)
        tasks.extend((index, error) for error in errors[len(counts):end])
    if pool is not None and len(tasks) > 1:
        # Stable order keeps each piece's results in ascending error order.
        tasks.sort(key=lambda task: -len(pieces[task[0]].triangles))
        measured = pool().map(_count_point, tasks)
    else:
        measured = (pieces[index].count(error) for index, error in tasks)
    for (index, _), count in zip(tasks, measured):
        counts = pieces[index]._measured_curve[1]
        counts.append(min(count, counts[-1]) if counts else count)


def cap(piece, share) -> float:
    return share * piece.diagonal


def piece_error(piece, error, share=FLOOR_SHARE) -> float:
    """Maximum surface error in source units, capped by the piece's own bounds."""
    return min(error, cap(piece, share))


def piece_count(piece, error, share=FLOOR_SHARE) -> int:
    """Count a piece at its capped error, excluding faces charged separately."""
    error = piece_error(piece, error, share)
    _measure((piece,), (error,))
    errors, counts = piece._measured_curve
    return counts[bisect_right(errors, error) - 1]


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
        errors, counts = piece._measured_curve
        high = bisect_right(errors, piece_error(piece, best.error, best.floor_share)) - 1
        if high <= 0:
            continue
        a, b = errors[high - 1:high + 1]
        middle = math.sqrt(a * b) if a else b / 2
        if not a < middle < b:
            continue
        count = min(counts[high - 1], piece.count(middle))
        errors.insert(high, middle)
        counts.insert(high, count)
        counts[high + 1:] = np.minimum.accumulate([count, *counts[high + 1:]])[1:].tolist()
        calls += 1
    return calls


def allocate(pieces, drawn, stored, fixed=0, costs=None) -> SharedError:
    """Solve the floor and shared error, allowing estimated costs to overrun."""
    pieces = tuple(pieces)
    estimated = costs is not None
    costs = {} if costs is None else costs

    def trial(error, share, full=False):
        counts = {}
        actual_drawn = actual_stored = fixed
        for piece in pieces:
            count = len(piece.triangles) - piece.fixed if full else piece_count(piece, error, share)
            counts[piece.name] = count
            extra, stored_meshes = costs.get(piece.name, (0, 1))
            actual_drawn += piece.copies * (count + extra)
            actual_stored += stored_meshes * (count + extra)
        return SharedError(error, counts, share), actual_drawn, actual_stored

    def fits(result):
        return within(result[1], result[2], drawn, stored)

    full = trial(0.0, FLOOR_SHARE, full=True)
    if fits(full):
        return full[0]

    floor_drawn = None if drawn is None else FLOOR_BUDGET_SHARE * (drawn - fixed)
    floor_stored = None if stored is None else FLOOR_BUDGET_SHARE * (stored - fixed)
    with ExitStack() as stack:
        @cache
        def pool():
            load_library()
            method = "forkserver" if "forkserver" in get_all_start_methods() else "spawn"
            if method == "forkserver":
                set_forkserver_preload([__name__, "r3d.simplify"])
            directory = stack.enter_context(TemporaryDirectory(prefix="r3d-allocation-"))
            path = Path(directory) / "pieces"
            graph_offset, spans = _piece_file(path, pieces)
            return stack.enter_context(ProcessPoolExecutor(mp_context=get_context(method), initializer=_init_worker,
                                                           initargs=(path, graph_offset, spans)))

        for share in FLOOR_SHARES:
            caps = [cap(piece, share) for piece in pieces]
            high = max(caps, default=0.0)
            _measure(pieces, caps, pool)
            floors = trial(high, share)
            if within(floors[1] - fixed, floors[2] - fixed, floor_drawn, floor_stored):
                break
        else:
            if not estimated:
                raise SettingsError(f"floors need {floors[1]} drawn triangles and {floors[2]} stored triangles "
                                    f"including {fixed} fixed triangles at share {share:g}, over the reserve of "
                                    f"{FLOOR_BUDGET_SHARE:g} after fixed triangles in budget {drawn} and ceiling "
                                    f"{stored} (drawn reserve {floor_drawn}, stored reserve {floor_stored})")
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

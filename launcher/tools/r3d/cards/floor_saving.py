"""Drawn floor triangles a card frees from the geometry it replaces."""

from contextlib import nullcontext

import numpy as np

from r3d.geometry import compact, grouped_indices
from r3d.meshopt import load_library
from r3d.objects import surface_distance, view_raster
from r3d.objects.allocate import FLOOR_SHARE, MAX_FLOOR_SHARE, Piece, drawn_floor
from r3d.worker_pool import worker_pool

# Starting workers costs more than measuring a few small objects locally.
SERIAL_OBJECTS = 4
# The coarsest floor decides. The finest is logged beside it.
SHARES = MAX_FLOOR_SHARE, FLOOR_SHARE
GEOMETRY = -1


def floor_saving(whole: Piece, rest: Piece | None, share: float) -> int:
    """Drawn floor triangles freed at the allocation's floor `share` when a card replaces part of `whole` and leaves
    `rest`, or all of it when `rest` is None. Subtract the card bill for the net saving. Faces the
    pieces hold fixed, measured overruns and the split reserve are left out, so the saving errs low; a share
    finer than the one the allocation settles on errs high."""
    return drawn_floor(whole, share) - (0 if rest is None else drawn_floor(rest, share))


def object_savings(task):
    """Price all groups on one object against the same unclaimed triangles."""
    name, positions, triangles, labels = task
    free = labels == GEOMETRY
    rest = Piece(name, *compact(positions, triangles[free]), 1) if free.any() else None
    savings = {}
    for group in np.unique(labels[~free]):
        whole = Piece(name, *compact(positions, triangles[free | (labels == group)]), 1)
        savings[group] = [floor_saving(whole, rest, share) for share in SHARES]
    return savings


def group_savings(src, rows, costs):
    """(savings at SHARES, whether each group frees more than its cost). A rejected group's triangles rejoin the
    geometry, which changes what the others on its objects free, so those are measured again."""
    savings = np.zeros((len(rows), len(SHARES)), dtype=int)
    active = np.ones(len(rows), dtype=bool)
    if not rows:
        return savings, active
    labels = np.full(len(src.tri_v), GEOMETRY)
    dirty = set()
    for group, ids in enumerate(rows):
        labels[ids] = group
        dirty.update(np.unique(src.tri_o[ids]))
    objects = grouped_indices(src.tri_o)
    prices = {}
    workers = nullcontext()
    if len(dirty) > SERIAL_OBJECTS:
        # Build the shared libraries once before the workers load them.
        load_library()
        surface_distance.load_library()
        view_raster.load_library()
        workers = worker_pool()
    with workers as pool:
        while dirty:
            order = sorted(dirty, key=lambda obj: -len(objects[obj]))
            tasks = ((src.object_names[obj], *compact(src.p, src.tri_v[objects[obj]]), labels[objects[obj]])
                     for obj in order)
            results = pool.map(object_savings, tasks) if pool else map(object_savings, tasks)
            prices.update(zip(order, results, strict=True))
            savings[active] = 0
            for prices_by_group in prices.values():
                for group, price in prices_by_group.items():
                    savings[group] += price
            rejected = active & (savings[:, 0] <= costs)
            active[rejected] = False
            dirty.clear()
            for group in np.flatnonzero(rejected):
                labels[rows[group]] = GEOMETRY
                dirty.update(np.unique(src.tri_o[rows[group]]))
            for obj in dirty:
                del prices[obj]
            dirty = {obj for obj in dirty if np.any(labels[objects[obj]] != GEOMETRY)}
    return savings, active

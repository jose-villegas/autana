"""Time first-share pricing on a merged wall or a growing storefront facade (--growth)."""

import sys
from dataclasses import replace
from time import perf_counter
import numpy as np

from test_card_floor_saving import plate
from r3d.cards.emit import QUAD_TRIANGLES
from r3d.cards.openings.choice import chosen_cards
from r3d.geometry import compact
from r3d.objects.allocate import FLOOR_SHARE, Piece

CELLS = 240
COLUMNS, ROWS = 5, 4
HALF_WIDTH = 8
DEPTH = 12
STORES = 40
PANELS = 3


def facade():
    """Repeat the panel fixture along one street, offering each lower panel separately."""
    from test_openings import EXTRA, WALL, fixture, frontal_pocket
    from r3d.cards.openings.choice import opening_candidates
    from r3d.ray_query import RayQuery, STEP

    src = fixture(window=(.05, PANELS, 1.))
    stride = np.ptp(src.p[:, 0]) + 1.
    offsets = (np.arange(STORES) - (STORES - 1) / 2) * stride
    square = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
    pockets, growth = [], []
    for i, x in enumerate(offsets):
        rows = np.arange(len(src.tri_v)) + i * len(src.tri_v)
        p = frontal_pocket((square - [x, 0.],), len(square), src.p + [x, 0., 0.])
        plane = replace(p.hole.plane, tris=rows[src.tri_o == WALL])
        pockets.append(replace(p, hole=replace(p.hole, plane=plane),
                               tris=rows[(src.tri_o != WALL) & (src.tri_o != EXTRA)]))
        growth.append(np.split(rows[src.tri_o == EXTRA], PANELS))
    src.tri_v = np.vstack([src.tri_v + i * len(src.p) for i in range(STORES)])
    src.p = np.vstack([src.p + [x, 0., 0.] for x in offsets])
    src.tri_o = np.concatenate([src.tri_o + i * (EXTRA + 1) for i in range(STORES)])
    src.tri_m = np.tile(src.tri_m, STORES)
    distance = np.ptp(offsets)
    eyes = np.array([[0., 0., distance]])
    return opening_candidates(src, pockets, RayQuery(src.p, src.tri_v), eyes, 1, distance, "auto",
                              tick=STEP, growth=growth)


def wall(cells=CELLS, columns=COLUMNS, rows=ROWS):
    """Sink square patches by one reveal, leaving the reveal in the shared rest."""
    points, faces = plate(cells)
    grid = np.rint(points[:, ::2] * cells).astype(int)
    pockets = []
    for i, j in np.ndindex(columns, rows):
        centre = (np.array([i, j]) + .5) * cells / [columns, rows]
        inside = np.max(np.abs(grid - centre), axis=1) < HALF_WIDTH
        points[inside, 1] = -(DEPTH + i + j) / cells
        pockets.append(np.flatnonzero(inside[faces].all(axis=1)))
    return points, faces, pockets


if __name__ == "__main__" and "--growth" in sys.argv:
    price = facade()
    start = perf_counter()
    result = price(FLOOR_SHARE)
    print(f"stores={STORES} kept={len(result.kept)} seconds={perf_counter() - start:.3f}")
elif __name__ == "__main__":
    points, faces, pockets = wall()

    def coverage(active):
        left = np.setdiff1d(np.arange(len(faces)), np.concatenate([pockets[i] for i in active]))
        rest = Piece("wall", *compact(points, faces[left]), 1)
        offers = []
        for i in active:
            whole = Piece("wall", *compact(points, faces[np.union1d(left, pockets[i])]), 1)
            offers.append((i, None, pockets[i], len(QUAD_TRIANGLES), 0., [(whole, rest)], []))
        print("batch triangles", (len(active) + 1) * len(left) + sum(len(pockets[i]) for i in active))
        return offers, None

    chosen_cards(coverage, len(pockets), len(faces), "card", FLOOR_SHARE)

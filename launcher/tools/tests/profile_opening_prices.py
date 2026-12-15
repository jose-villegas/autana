"""Time first-share pricing on one merged wall with recessed pockets."""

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


if __name__ == "__main__":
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

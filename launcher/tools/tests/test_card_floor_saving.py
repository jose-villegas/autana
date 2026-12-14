"""Drawn floor triangles a card frees from the geometry it replaces."""

import math
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.cards.floor_saving import floor_saving
from r3d.objects.allocate import FLOOR_SHARE, MAX_FLOOR_SHARE, Piece, piece_count
from test_r3d_detail import sphere

PLATE_CELLS = 16
# A card is one quad.
CARD_TRIANGLES = 2
COPIES = 3


def plate(cells=PLATE_CELLS):
    """A flat square grid of 2 * cells**2 triangles: dense in source, a few triangles at its floor."""
    side = np.linspace(0.0, 1.0, cells + 1)
    x, z = np.meshgrid(side, side, indexing="ij")
    positions = np.stack((x, np.zeros_like(x), z), axis=-1).reshape(-1, 3)
    index = lambda i, j: i * (cells + 1) + j
    triangles = []
    for i in range(cells):
        for j in range(cells):
            a, b, c, d = index(i, j), index(i + 1, j), index(i + 1, j + 1), index(i, j + 1)
            triangles += [[a, b, c], [a, c, d]]
    return positions, np.array(triangles)


def split(positions, triangles, carded, copies=1):
    whole = Piece("whole", positions, triangles, copies)
    rest = Piece("rest", positions, triangles[~carded], copies) if not carded.all() else None
    return whole, rest


class FloorSavingTest(unittest.TestCase):
    def test_a_card_over_flat_dense_geometry_frees_fewer_drawn_triangles_than_source_ones(self):
        positions, triangles = plate()
        carded = positions[triangles].mean(axis=1)[:, 0] < 0.5
        whole, rest = split(positions, triangles, carded)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        self.assertGreater(np.count_nonzero(carded), 100 * CARD_TRIANGLES)
        self.assertLessEqual(saving, CARD_TRIANGLES)

    def test_replacing_all_of_a_piece_frees_its_floor_once_per_copy(self):
        positions, triangles = sphere()
        whole, rest = split(positions, triangles, np.ones(len(triangles), dtype=bool), COPIES)
        self.assertIsNone(rest)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        self.assertEqual(saving, COPIES * piece_count(whole, math.inf, FLOOR_SHARE))
        self.assertGreater(saving, 0)

    def test_replacing_part_of_a_curved_piece_frees_the_floor_difference_at_the_allocation_share(self):
        # One copy: a repeated sphere keeps its relief and reaches the same floor at both shares.
        positions, triangles = sphere()
        carded = positions[triangles].mean(axis=1)[:, 1] > 0.0
        whole, rest = split(positions, triangles, carded)
        floors = {share: piece_count(Piece("w", positions, triangles, 1), math.inf, share)
                  for share in (FLOOR_SHARE, MAX_FLOOR_SHARE)}
        self.assertNotEqual(floors[FLOOR_SHARE], floors[MAX_FLOOR_SHARE])
        for share in (FLOOR_SHARE, MAX_FLOOR_SHARE):
            with self.subTest(share=share):
                expected = floors[share] - piece_count(Piece("r", positions, triangles[~carded], 1), math.inf, share)
                saving = floor_saving(whole, rest, share)
                self.assertEqual(saving, expected)
                self.assertGreater(saving, 0)
                self.assertLess(saving, np.count_nonzero(carded))


if __name__ == "__main__":
    unittest.main()

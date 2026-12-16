"""Drawn floor triangles a card frees from the geometry it replaces."""

import math
import pathlib
import sys
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.cards.floor_saving import floor_saving, settle_cards
from r3d.objects.allocate import (FLOOR_BUDGET_SHARE, FLOOR_SHARE, FLOOR_SHARES, MAX_FLOOR_SHARE,
                                  Piece, SharedError, allocate, drawn_floor, piece_count)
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
    def test_pockets_with_identical_local_indices_keep_their_own_floor(self):
        from r3d.objects.allocate import measure_floors

        # Two pockets have the same topology. Only one has a raised centre.
        points, faces = plate(cells=4)
        raised = points.copy()
        raised[len(points) // 2, 1] = 1.
        rest = Piece("wall", points, faces, 1)
        pocket = faces + len(points)
        both = np.vstack((faces, pocket))
        flat, peak = (Piece("wall", np.vstack((points, back + [2., 0., 0.])), both, 1)
                      for back in (points, raised))
        expected = [floor_saving(Piece(p.name, p.positions, p.triangles, 1),
                                 Piece(rest.name, points, faces, 1), FLOOR_SHARE) for p in (flat, peak)]
        self.assertNotEqual(*expected)
        with patch("r3d.objects.allocate.FLOOR_POOL_TRIANGLES", 1):
            measured = measure_floors([flat, rest, peak, rest], FLOOR_SHARE)
        self.assertEqual([floor_saving(p, rest, FLOOR_SHARE) for p in (flat, peak)], expected)
        self.assertEqual(measured, (3, len(faces) + 2 * len(both)))

    def test_card_breaking_even_at_the_settled_share_stays_in_geometry(self):
        positions, triangles = sphere()
        whole, rest = split(positions, triangles, positions[triangles].mean(axis=1)[:, 1] > 0.0)
        target = FLOOR_SHARES[1]
        cost = floor_saving(whole, rest, target)
        self.assertGreater(cost, 0)
        limit = math.ceil(drawn_floor(whole, target) / FLOOR_BUDGET_SHARE)
        choices = []

        def choose(share):
            pays = floor_saving(whole, rest, share) > cost
            choices.append((share, pays))
            return pays

        def budget(pays):
            fixed = cost if pays else 0
            return allocate([rest if pays else whole], limit, limit, fixed=(fixed, fixed))

        pays, result = settle_cards(choose, budget)
        self.assertEqual(choices, [(FLOOR_SHARE, True), (target, False)])
        self.assertFalse(pays)
        self.assertEqual(result.floor_share, target)
        self.assertEqual(set(result.counts), {whole.name})

    def test_unchanged_share_prices_once(self):
        calls = []
        result = SharedError(0.0, {})
        self.assertEqual(settle_cards(calls.append, lambda choice: result), (None, result))
        self.assertEqual(calls, [FLOOR_SHARE])

    def test_changed_share_with_equal_choices_allocates_once(self):
        choose = Mock(side_effect=[[], []])
        result = SharedError(0.0, {}, MAX_FLOOR_SHARE)
        budget = Mock(return_value=result)

        self.assertEqual(settle_cards(choose, budget), ([], result))
        self.assertEqual(choose.call_args_list, [call(FLOOR_SHARE), call(MAX_FLOOR_SHARE)])
        budget.assert_called_once_with([])

    def test_repeated_share_keeps_the_choice_and_allocation_with_the_finest_settled_share(self):
        shares = iter((MAX_FLOOR_SHARE, FLOOR_SHARE))
        calls = []

        def choose(share):
            calls.append(share)
            return len(calls)

        choice, result = settle_cards(choose, lambda choice: SharedError(0.0, {}, next(shares)))
        self.assertEqual(calls, [FLOOR_SHARE, MAX_FLOOR_SHARE])
        self.assertEqual(choice, 2)
        self.assertEqual(result.floor_share, FLOOR_SHARE)

    def test_a_card_over_flat_dense_geometry_frees_fewer_drawn_triangles_than_source_ones(self):
        positions, triangles = plate()
        carded = positions[triangles].mean(axis=1)[:, 0] < 0.5
        whole, rest = split(positions, triangles, carded)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        self.assertGreater(np.count_nonzero(carded), 100 * CARD_TRIANGLES)
        self.assertLessEqual(saving, CARD_TRIANGLES)

        # A hole adds an inner outline even though it removes source faces.
        from r3d.objects.allocate import measure_floors

        centre = positions.mean(axis=0)
        half_width = np.ptp(positions[:, 0]) / 4
        inside = np.max(np.abs(positions[triangles].mean(axis=1) - centre), axis=1) < half_width
        whole, rest = split(positions, triangles, inside)
        measure_floors([whole, rest], FLOOR_SHARE)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        direct = [piece_count(piece, math.inf, FLOOR_SHARE) for piece in split(positions, triangles, inside)]
        self.assertLess(saving, 0)
        self.assertEqual(saving, direct[0] - direct[1])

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

"""stacked_copies drops whole objects that lie on another object's faces, and nothing else."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.objects.stacked_copies import stacked_copies  # noqa: E402

SIDE = 10.0
TOLERANCE = 0.25
SQUARE = np.array([[0, 0, 0], [SIDE, 0, 0], [SIDE, SIDE, 0], [0, SIDE, 0]], dtype=float)
TWO = np.array([[0, 1, 2], [0, 2, 3]])


def squares(*heights, flip=()):
    """One two-face square per height, as one object each; `flip` lists the ones wound the other way."""
    points = np.concatenate([SQUARE + [0, 0, z] for z in heights])
    tris = np.concatenate([(TWO[:, ::-1] if i in flip else TWO) + 4 * i for i in range(len(heights))])
    return points, tris, np.repeat(np.arange(len(heights)), len(TWO))


class StackedCopiesTests(unittest.TestCase):
    def test_copies_on_one_spot_leave_the_lowest_index(self):
        result = stacked_copies(*squares(0.0, 0.01, 0.02), TOLERANCE)
        self.assertEqual(result.drop.tolist(), [False, False, True, True, True, True])
        self.assertEqual(result.kept_by, {1: 0, 2: 0})

    def test_the_larger_object_stays(self):
        points, tris, objects = squares(0.0, 0.01)
        tail = np.array([[SIDE, 0, 0.01], [2 * SIDE, 0, 0.01], [2 * SIDE, SIDE, 0.01]])
        points = np.concatenate([points, tail])
        tris = np.concatenate([tris, [[8, 9, 10]]])
        objects = np.concatenate([objects, [1]])
        result = stacked_copies(points, tris, objects, TOLERANCE)
        self.assertEqual(result.drop.tolist(), [True, True, False, False, False])
        self.assertEqual(result.kept_by, {0: 1})

    def test_layers_apart_or_facing_away_stay(self):
        for name, scene in (("apart", squares(0.0, 2 * TOLERANCE)), ("facing away", squares(0.0, 0.01, flip=(1,)))):
            with self.subTest(name):
                self.assertFalse(stacked_copies(*scene, TOLERANCE).drop.any())

    def test_an_object_partly_on_another_stays_whole(self):
        points, tris, objects = squares(0.0, 5.0)
        part = np.array([[2, 2, 0], [6, 2, 0], [6, 6, 0]], dtype=float)
        points = np.concatenate([points, part])
        tris = np.concatenate([tris, [[8, 9, 10]]])
        objects = np.concatenate([objects, [1]])
        self.assertFalse(stacked_copies(points, tris, objects, TOLERANCE).drop.any())

    def test_a_face_hanging_past_the_other_object_stays(self):
        points, tris, objects = squares(0.0)
        overhang = np.array([[5, 2, 0.01], [3 * SIDE, 2, 0.01], [5, 6, 0.01]], dtype=float)
        points = np.concatenate([points, overhang])
        tris = np.concatenate([tris, [[4, 5, 6]]])
        objects = np.concatenate([objects, [1]])
        self.assertFalse(stacked_copies(points, tris, objects, TOLERANCE).drop.any())

    def test_a_copy_on_an_object_that_stays_drops_though_that_object_was_a_candidate(self):
        points, tris, objects = squares(0.0, 0.01)
        points[4:8, 0] += SIDE / 2
        on_b = np.array([[12, 1, 0.02], [14, 1, 0.02], [14, 3, 0.02]], dtype=float)
        points = np.concatenate([points, on_b])
        tris = np.concatenate([tris, [[8, 9, 10]]])
        objects = np.concatenate([objects, [2]])
        result = stacked_copies(points, tris, objects, TOLERANCE)
        self.assertEqual(result.drop.tolist(), [False, False, False, False, True])
        self.assertEqual(result.kept_by, {2: 1})

    def test_in_a_chain_the_middle_drops_and_the_bottom_keeps_its_faces(self):
        sizes, heights = (2.0, 4.0, 8.0), (0.0, 0.2, 0.4)
        points = np.array([[1, 1, z] for z in heights], dtype=float).repeat(3, axis=0)
        for k, size in enumerate(sizes):
            points[3 * k + 1, 0] += size
            points[3 * k + 2, 1] += size
        tris = np.arange(9).reshape(3, 3)
        result = stacked_copies(points, tris, np.arange(3), TOLERANCE)
        self.assertEqual(result.drop.tolist(), [False, True, False])
        self.assertEqual(result.kept_by, {1: 2})

    def test_a_face_across_a_hole_stays_though_every_sample_lands_on_some_face(self):
        outer = [(0, 0), (SIDE, 0), (SIDE, SIDE), (0, SIDE)]
        inner = [(4, 4), (8, 4), (8, 8), (4, 8)]
        ring = np.array([(x, y, 0.0) for x, y in outer + inner])
        frame = [[k, (k + 1) % 4, 4 + (k + 1) % 4] for k in range(4)] + [[k, 4 + (k + 1) % 4, 4 + k] for k in range(4)]
        across = np.array([[0.5, 0.5, 0.01], [9.5, 0.5, 0.01], [0.5, 9.5, 0.01]])
        points = np.concatenate([ring, across])
        tris = np.concatenate([frame, [[8, 9, 10]]])
        objects = np.array([0] * len(frame) + [1])
        self.assertFalse(stacked_copies(points, tris, objects, TOLERANCE).drop.any())


if __name__ == "__main__":
    unittest.main()

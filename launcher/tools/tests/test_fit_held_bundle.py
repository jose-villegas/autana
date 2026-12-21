"""A written start's held faces must match the faces the fit reads back from the pack."""

import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import mesh_bundle
from r3d.fit import held_parts
from r3d.lit_mesh import POSITION_SCALE, rest_bundle_entries

NAME = "wall"
OWNER, MATERIAL = 3, 5


def start(points, tris, held_points=None, held_tris=None):
    """A flat start whose held faces are `held_tris` over `held_points`, the whole mesh when omitted."""
    entries, _ = rest_bundle_entries(NAME, points, None, tris, np.zeros(len(tris), int),
                                     face_rgb=np.full((len(tris), 3), 80))
    held_points = points if held_points is None else held_points
    held_tris = tris if held_tris is None else held_tris
    held = np.ones(len(held_tris), bool)
    rows = held_parts.records(held_points, held_tris, np.full(len(held_tris), OWNER),
                              np.full(len(held_tris), MATERIAL), held, POSITION_SCALE)
    entries.append(held_parts.entry(NAME, rows))
    return mesh_bundle.decode(mesh_bundle.encode(entries, []))


class HeldBundleTests(unittest.TestCase):
    def test_a_start_whose_held_faces_were_packed_passes(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        held_parts.check_bundle(*start(points, tris))

    def test_a_held_face_with_two_corners_on_one_tick_is_not_recorded(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        # A bar a tenth of a tick wide: two corners round together and the pack keeps no such face.
        sliver = np.array([[2., 0., 0.], [2. + .1 / POSITION_SCALE, 0., 0.], [2., 1., 0.]])
        entries, copies = start(points, tris, np.vstack([points, sliver]), np.vstack([tris, [[4, 5, 6]]]))
        held_parts.check_bundle(entries, copies)
        rows = held_parts.records(np.vstack([points, sliver]), np.vstack([tris, [[4, 5, 6]]]), np.zeros(3, int),
                                  np.zeros(3, int), np.ones(3, bool), POSITION_SCALE)
        self.assertEqual(len(rows), len(tris))

    def test_a_held_face_missing_from_the_pack_fails_as_the_start_is_written(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        far = points + [5., 0., 0.]
        with self.assertRaisesRegex(ValueError, "held source face missing"):
            held_parts.check_bundle(*start(points, tris, np.vstack([points, far]), np.vstack([tris, tris[:1] + 4])))

if __name__ == "__main__":
    unittest.main()

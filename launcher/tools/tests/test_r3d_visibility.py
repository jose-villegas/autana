"""Checks region visibility and coincident source triangles."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

try:
    import numpy as np
    from tests import soup

    from r3d import mesh_import
    from r3d.light import coincident_faces, visible_from_region
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402

def card(centre, half=1.0, away=False):
    """A square card facing +z (or -z) as four corners and two triangles."""
    x, y, z = centre
    corners = [[x - half, y - half, z], [x + half, y - half, z], [x + half, y + half, z], [x - half, y + half, z]]
    faces = [[0, 2, 1], [0, 3, 2]] if away else [[0, 1, 2], [0, 2, 3]]
    return corners, faces


def scene(*cards):
    positions, tris = [], []
    for corners, faces in cards:
        tris += [[len(positions) + i for i in face] for face in faces]
        positions += corners
    positions, tris = np.array(positions, dtype=float), np.array(tris)
    return positions, tris, soup.rays(soup.Soup(positions, tris))


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class CoincidentFaceTests(unittest.TestCase):
    def test_twins_need_the_other_winding_and_duplicates_share_a_group(self):
        positions, tris, _ = scene(card([0, 0, 0]), card([0, 0, 0], away=True), card([0, 0, 0]))
        twin, group = coincident_faces(positions, tris)
        self.assertEqual(twin[[0, 1, 4, 5]].tolist(), [2, 3, 2, 3])
        self.assertEqual(twin[[2, 3]].tolist(), [0, 1])
        self.assertEqual(group.tolist(), [0, 1, 2, 3, 0, 1])

@unittest.skipIf(np is None, "the r3d environment is not installed")
class ImportWiringTests(unittest.TestCase):
    def test_the_import_step_uses_the_camera_region(self):
        scene = SimpleNamespace(region=((-1, -1, -1), (1, 1, 1)))
        visibility = SimpleNamespace(rounds=2)
        with mock.patch.object(mesh_import, "visible_from_region") as region:
            mesh_import.visible_triangles(visibility, scene, "positions", "triangles", "double", "query", "rng")
        region.assert_called_once_with("positions", "triangles", "double", "query", 2, "rng", *scene.region)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class RegionTests(unittest.TestCase):
    BOX = ([-0.5, -0.5, 5.0], [0.5, 0.5, 6.0])

    def kept(self, positions, tris, intersector, seed, double=None, rounds=4):
        double = np.zeros(len(tris), dtype=bool) if double is None else double
        return visible_from_region(positions, tris, double, intersector, rounds, np.random.default_rng(seed), *self.BOX)

    def test_a_large_face_seen_only_through_a_window_is_kept_every_time(self):
        # A wall of small cards with one missing in the middle, and a backdrop card behind it as large as the wall:
        # from the box in front, the backdrop shows only through the window, a few percent of its area. card()
        # emits two triangles, so the backdrop is the last two.
        wall = [card([x, y, 0], half=0.5) for x in range(-10, 11) for y in range(-10, 11) if (x, y) != (0, 0)]
        positions, tris, intersector = scene(*wall, card([0, 0, -10], half=10.5))
        for seed in range(8):
            self.assertTrue(self.kept(positions, tris, intersector, seed)[-2:].all(),
                            f"seed {seed}: the backdrop behind the window was dropped")

    def test_a_large_face_behind_a_solid_wall_or_facing_away_is_dropped(self):
        # The same wall with no window: the backdrop behind it, and a second large card off to the side in open view
        # that faces away from the box, get many points each, and none may count.
        wall = [card([x, y, 0], half=0.5) for x in range(-10, 11) for y in range(-10, 11)]
        positions, tris, intersector = scene(*wall, card([0, 0, -10], half=10.5), card([0, 30, 2], half=10.5, away=True))
        for seed in range(8):
            kept = self.kept(positions, tris, intersector, seed)
            self.assertFalse(kept[-4:].any(), f"seed {seed}: a face the box cannot see was kept")
            self.assertTrue(kept[:-4].all(), f"seed {seed}: a wall face the box faces was dropped")

    def test_a_large_double_sided_face_seen_from_behind_is_kept(self):
        positions, tris, intersector = scene(card([0, 30, 2], half=10.5, away=True))
        for seed in range(8):
            self.assertTrue(self.kept(positions, tris, intersector, seed, double=np.ones(2, dtype=bool)).all())

    def test_a_round_casts_at_most_twice_as_many_rays_as_triangles(self):
        # Many small cards and one huge one: the huge one's share of the rays is bounded by the mean, not by its
        # area over the smallest or the median card.
        cards = [card([x, y, 0], half=0.1) for x in range(-5, 5) for y in range(-5, 5)]
        positions, tris, intersector = scene(*cards, card([0, 0, -50], half=200.0))
        counted = []

        class Counting:
            def first_hit(self, origin, direction):
                counted.append(len(origin))
                return intersector.first_hit(origin, direction)

        visible_from_region(positions, tris, np.ones(len(tris), dtype=bool), Counting(), 1, np.random.default_rng(0),
                            *self.BOX)
        self.assertGreater(sum(counted), len(tris), "the huge card got no extra points: the test proves nothing")
        self.assertLessEqual(sum(counted), 2 * len(tris))



@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class ExactRegionTests(unittest.TestCase):
    # Output digest from main e9dc4d138f, including the generator state after every call.
    REGION_DIGEST = "da968db2e185065b4675f746f9cafa852dd2926702c09c9c14154f5f8dfbc082"

    def test_region_preserves_mask_and_rng_with_unseen_faces(self):
        from tests.test_r3d_bake import exact_output_digest

        wall = [card([x, y, 0], half=0.5) for x in range(-3, 4) for y in range(-3, 4) if (x, y) != (0, 0)]
        p, tris, query = scene(*wall, card([0, 0, -5], half=3.5), card([0, 12, 0], away=True),
                              card([0, 16, 0], away=True))
        double = np.zeros(len(tris), dtype=bool)
        double[-2:] = True
        outputs = []
        for seed in range(4):
            for rounds in (0, 1, 4, 16):
                rng = np.random.default_rng(seed)
                seen = visible_from_region(p, tris, double, query, rounds, rng, [-0.5, -0.5, 5], [0.5, 0.5, 6])
                outputs.extend((seen, rng.bit_generator.state))
                self.assertFalse(seen[-4:-2].any())
                if rounds:
                    self.assertTrue(seen[-2:].all())
        self.assertEqual(exact_output_digest(*outputs), self.REGION_DIGEST)


if __name__ == "__main__":
    unittest.main()

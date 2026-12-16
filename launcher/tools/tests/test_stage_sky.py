"""Checks stage_sky.py: what a bundle opens in a wall its source has closed, stage by stage and by object."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from render import stage_sky
    from render.pinhole_rays import FrontMesh
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402

SIZE = 24


def surface(points, tris, double=False):
    return FrontMesh(np.asarray(points, dtype=float), np.asarray(tris), np.full(len(tris), double))


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class StageSkyTests(unittest.TestCase):
    """A wall of two triangles across the whole view, facing a camera at the origin that looks along +x."""

    WALL = [[2.0, -9.0, -9.0], [2.0, 7.0, -9.0], [2.0, 7.0, 8.0], [2.0, -9.0, 8.0]]  # no pixel on its diagonal
    TRIS = [[0, 2, 1], [0, 3, 2]]
    VIEWS = [(1.0, 0.5, np.array([0.0, 0.0, 0.0, 1.0, 0.0, 0.0]))]

    def opened(self, *stages):
        return stage_sky.opened(surface(self.WALL, self.TRIS), stages, self.VIEWS, SIZE)

    def test_a_stage_without_one_triangle_opens_its_pixels_and_no_others(self):
        behind, sky = self.opened(surface(self.WALL, self.TRIS), surface(self.WALL, self.TRIS[:1]))
        self.assertTrue((behind >= 0).all(), "the wall does not fill the fixture's view")
        self.assertFalse(sky[0].any())
        np.testing.assert_array_equal(sky[1][0], behind[0] == 1)

    def test_a_wall_moved_past_the_camera_is_sky_unless_it_has_two_sides(self):
        past = np.array(self.WALL) - (4.0, 0.0, 0.0)
        turned = [tri[::-1] for tri in self.TRIS]
        _, sky = self.opened(surface(past, self.TRIS), surface(self.WALL, turned), surface(self.WALL, turned, True))
        self.assertEqual([bool(stage.all()) for stage in sky], [True, True, False])
        self.assertFalse(sky[2].any())

    def test_a_drawn_wall_shows_through_the_back_of_one_at_the_same_depth(self):
        both = [tri[::-1] for tri in self.TRIS] + self.TRIS
        _, sky = self.opened(surface(self.WALL, both))
        self.assertFalse(sky.any())

    def test_a_wall_nearer_than_the_near_plane_is_sky(self):
        _, sky = self.opened(surface(np.array(self.WALL) - (1.75, 0.0, 0.0), self.TRIS))
        self.assertTrue(sky.all())

    def test_an_outline_that_moved_by_a_pixel_does_not_count(self):
        seen = np.full((SIZE, SIZE), 0)
        seen[:, SIZE // 2:] = -1
        inside = stage_sky.enclosed(seen.ravel(), SIZE).reshape(SIZE, SIZE)
        self.assertTrue(inside[:, :SIZE // 2 - 1].all(), "the view's own edge counted as sky")
        self.assertFalse(inside[:, SIZE // 2 - 1:].any())

    def test_what_a_card_replaces_is_not_missed(self):
        source = SimpleNamespace(p=np.array(self.WALL), tri_v=np.array(self.TRIS), tri_m=np.array([0, 1]),
                                 tri_o=np.array([4, 5]), names=["wall", "leaf"], object_names=[])
        front, owner = stage_sky.seen_source(source, {"leaf"}, [{"material": "leaf"}])
        self.assertEqual((len(front.triangles), front.double.tolist(), owner.tolist()), (1, [False], [4]))
        front, owner = stage_sky.seen_source(source, {"leaf"}, [])
        self.assertEqual((len(front.triangles), front.double.tolist(), owner.tolist()), (2, [False, True], [4, 5]))

    def test_the_report_names_the_step_and_the_object(self):
        behind = np.array([[0, 1, 1, -1]])
        sky = np.array([[[False, True, False, False]], [[True, True, True, False]]])
        rows = list(stage_sky.report(["start", "fit"], behind, sky, np.array([0, 1]), ["post", "wall"], 1))
        self.assertEqual(rows, ["start: 1 px of 4; worst views 0 (1)",
                                "fit: 3 px of 4, 1 of them already in start; worst views 0 (3)",
                                "  wall: start 1, fit 2"])


if __name__ == "__main__":
    unittest.main()

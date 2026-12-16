"""Checks the probe figure (r3d/views/probe_figures.py): each probe gets its fate and kept faces, its views frame the
box behind each cut, and its projection is camera_rays' inverse."""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tests.r3d_env import needs_llvm  # noqa: E402

try:
    import numpy as np

    from r3d.poses import camera_rays
    from r3d.views import probe_figures
except ImportError:
    np = None


LENS = 0.62


@unittest.skipIf(np is None, "the r3d environment is not installed")
class ProbeFigureViewTests(unittest.TestCase):
    def test_bistro_probes_include_the_held_out_path(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        scene = pathlib.Path(__file__).resolve().parents[2] / "demo/bistro/bistro.scene.toml"
        source = SimpleNamespace(p=[], tri_v=[], tri_m=np.zeros(0, dtype=int), names=[], textures=[])
        views = SimpleNamespace(training=[], record={})
        with patch.object(probe_figures, "load_source", return_value=source), \
             patch.object(probe_figures, "RayQuery"), \
             patch.object(probe_figures.probes, "select", return_value=views), \
             patch.object(probe_figures, "placed_training", return_value=[]):
            result = probe_figures.probed(scene, "street_fitted_full")  # magic: the Bistro scene's fitted object
        self.assertGreater(len(result.path), 0)

    def test_placed_gives_each_probe_its_fate_and_the_faces_picked_from_it(self):
        moved = np.arange(15.0).reshape(5, 3)
        state = np.array(["kept", "inside", "kept", "kept", "near"])
        # Picks index the live probes' cube faces in order: face 5 and face 0 of the third live probe, face 2 of the
        # first; the second live probe keeps none.
        faces = len(probe_figures.probes.FACES)
        placed = probe_figures.placed(moved, state, [2 * faces + 5, 2, 2 * faces])
        self.assertEqual([probe["fate"] for probe in placed], ["kept", "inside", "greedy", "kept", "near"])
        self.assertEqual([probe["faces"] for probe in placed], [[2], [], [], [0, 5], []])
        self.assertEqual([probe["at"] for probe in placed], moved.tolist())

    def test_each_view_stands_above_its_own_corner_and_frames_the_box_behind_its_cut(self):
        lo, hi = np.array([-4.0, 0.0, -2.0]), np.array([4.0, 3.0, 2.0])
        centre, views = probe_figures.views(lo, hi, LENS)
        np.testing.assert_allclose(centre, (lo + hi) / 2)
        self.assertEqual(len({(np.sign(eye[0]), np.sign(eye[2])) for eye, _ in views}), 4, "two views share a corner")
        lattice = probe_figures.frame_lattice(lo, hi)
        for eye, forward in views:
            self.assertGreater(eye[1], hi[1], "the view is not from above")
            behind = lattice[(lattice - centre) @ probe_figures.cut_normal(forward) >= 0]
            xy, front = probe_figures.project(behind, eye, forward, LENS)
            self.assertTrue(front.all())
            edge = np.abs(xy / probe_figures.VIEW_SIZE * 2 - 1).max()
            self.assertLessEqual(edge, 1 - probe_figures.FRAME_MARGIN + 1e-6, "the box behind the cut leaves the view")
            self.assertGreater(edge, 1 - 2 * probe_figures.FRAME_MARGIN, "the view stands farther back than it needs")

    def test_the_orbit_circles_the_centre_at_one_height_and_distance_and_keeps_the_whole_box_in_view(self):
        lo, hi = np.array([-4.0, 0.0, -2.0]), np.array([4.0, 1.0, 2.0])
        views = probe_figures.orbit_views(lo, hi, LENS)
        self.assertEqual(len(views), probe_figures.ORBIT_FRAMES)
        centre, lattice = (lo + hi) / 2, probe_figures.frame_lattice(lo, hi)
        offsets = np.array([eye - centre for eye, _ in views])
        np.testing.assert_allclose(np.linalg.norm(offsets, axis=1), np.linalg.norm(offsets[0]))
        np.testing.assert_allclose(np.degrees(np.arcsin(offsets[:, 1] / np.linalg.norm(offsets, axis=1))),
                                   probe_figures.ORBIT_ELEVATION)
        for eye, forward in views:
            np.testing.assert_allclose(forward, (centre - eye) / np.linalg.norm(centre - eye))
            xy, front = probe_figures.project(lattice, eye, forward, LENS, probe_figures.ORBIT_SIZE)
            self.assertTrue(front.all())
            edge = np.abs(xy / probe_figures.ORBIT_SIZE * 2 - 1).max()
            self.assertLessEqual(edge, 1 - probe_figures.FRAME_MARGIN + 1e-6, "the box leaves the orbit's view")

    def test_a_point_along_a_pixels_ray_projects_to_that_pixel(self):
        eye, forward = np.array([1.0, 5.0, -2.0]), np.array([0.3, -0.6, 0.7])
        width, height = probe_figures.VIEW_SIZE
        origin, direction = camera_rays(width, height, LENS, eye, forward, 1)
        pixels = [(0, 0), (width - 1, 0), (width // 3, height // 2), (width - 1, height - 1)]
        rows = [y * width + x for x, y in pixels]
        xy, front = probe_figures.project(origin[rows] + direction[rows] * 7.0, eye, forward, LENS)
        self.assertTrue(front.all())
        np.testing.assert_allclose(xy, np.array(pixels) + 0.5, atol=1e-6)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class SeeThroughTests(unittest.TestCase):
    def test_the_source_is_drawn_in_its_albedo_through_its_own_ray_query(self):
        from r3d.ray_query import RayQuery
        from tests.test_r3d_reference import plane_source, square

        source = plane_source(square())
        source.materials = {"plane": {"Kd": (1.0, 0.0, 0.0)}}
        source.tri_o = np.zeros(len(source.tri_v), int)
        source.intersector = RayQuery(source.p, source.tri_v, "llvm_ad_rgb")
        image = np.asarray(probe_figures.see_through(source, np.array([0.0, 0.0, 5.0]), np.array([0.0, 0.0, -1.0]),
                                                     LENS))
        width, height = probe_figures.VIEW_SIZE
        door = probe_figures.DOOR
        centre = image[height // 2 // door * door, width // 2 // door * door]
        self.assertEqual(centre.tolist(), [255, 0, 0], "a door pixel over the quad is not its albedo")
        self.assertEqual(image[0, 0].tolist(), list(probe_figures.BACKGROUND), "a ray past the quad is not background")


if __name__ == "__main__":
    unittest.main()

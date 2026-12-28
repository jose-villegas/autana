"""A copy's vertex colours stand for its faces, not for the light at its vertices."""

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import shade  # noqa: E402
from r3d.geometry import face_normals  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from soup import box  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

SIDE = 10.0
CREASE = 1.0


def square(z=0.0):
    """A wall of two triangles facing +z."""
    return (np.array([[0, 0, z], [SIDE, 0, z], [SIDE, SIDE, z], [0, SIDE, z]]), np.array([[0, 1, 2], [0, 2, 3]]))


@needs_llvm
class CopyColours(unittest.TestCase):
    def shade(self, drawn, source, light, two_sided=False, region=None):
        """The colours shade_lit gives the final copy `drawn`, lit by light(points, normals)."""
        p, tris = source
        src = SimpleNamespace(p=p, uv=None, tri_v=tris, tri_t=None, tri_m=np.zeros(len(tris), dtype=int),
                              names=['stone'], materials={}, textures=[None], colors=None, far_skin=None,
                              two_sided=two_sided)
        job = SimpleNamespace(settings=SimpleNamespace(position_scale=None, seed=1),
                              renderer=SimpleNamespace(visibility=region and SimpleNamespace(rounds=8)),
                              bake=SimpleNamespace(ray_offset=0.01, ao=None, colour_merge_step=6))
        scene = SimpleNamespace(region=region, lights=[], indirect=SimpleNamespace(intensity=1.0), tonemap_white=0.0)
        with patch.object(shade, 'light',
                          side_effect=lambda points, normals, *rest, **options: np.repeat(
                              np.asarray(light(points, normals), float)[:, None], 3, axis=1)):
            _, colours, _, _ = shade.shade_lit(src, job, scene, 0, *drawn, two_sided, RayQuery(p, tris), None,
                                                     labels=np.zeros(len(drawn[1]), dtype=int), preserve_corners=True)
        return colours

    def test_a_bright_wall_with_dark_corners_stays_bright(self):
        def dark_in_the_corners(points, _normals):
            return np.abs(points[:, :2] - SIDE / 2).max(axis=1) < SIDE / 2 - CREASE
        colours = self.shade(square(), square(), dark_in_the_corners)
        self.assertGreater(colours.reshape(-1, 3, 3).mean(axis=1).min(), 128)  # at each face's centre

    def test_two_sided_colours_fit_the_light_on_each_side(self):
        def different_gradients(points, normals):
            return np.where(normals[:, 2] > 0, points[:, 0] / SIDE, points[:, 1] / SIDE / 2) ** 2.2

        colours = self.shade(square(), square(), different_gradients, two_sided=True)
        points, tris = square()
        expected = 255 * points[tris.ravel(), :2] / [SIDE, 2 * SIDE]
        np.testing.assert_allclose(colours, np.repeat(expected, 3, axis=1), atol=16)

    def test_a_face_behind_its_source_is_lit_as_the_source(self):
        colours = self.shade(square(-1.0), square(), lambda points, _normals: points[:, 2] > -0.5)
        self.assertGreater(colours.min(), 250)

    def test_both_faces_of_a_plate_in_the_middle_of_a_board_are_lit_from_outside_it(self):
        board = box((SIDE, SIDE, 1.0))
        p, tris = square()
        p = p - [SIDE / 2, SIDE / 2, 0]
        for middle in (0.0, 0.3, -0.3):
            for winding in (tris, tris[:, ::-1]):
                with self.subTest(middle=middle, up=face_normals(p, winding)[0][0, 2] > 0):
                    colours = self.shade((p * 0.9 + [0, 0, middle], winding), (board.vertices, board.faces),
                                         lambda points, _normals: np.abs(points[:, 2]) > 0.499)
                    self.assertGreater(colours.min(), 250)

    def test_a_sheet_hung_before_a_wall_leaves_the_wall_its_own_light(self):
        p, tris = square()
        hung = (np.vstack([p, p + [0, 0, 1]]), np.vstack([tris, tris + len(p)]))
        turn = np.linalg.qr(np.array([[1, 2, 3], [0, 1, 4], [5, 6, 0.0]]))[0]
        turn[:, 0] *= np.linalg.det(turn)
        for name, rotation in (('axis-aligned', np.eye(3)), ('rotated', turn)):
            with self.subTest(name):
                colours = self.shade((p @ rotation.T, tris), (hung[0] @ rotation.T, hung[1]),
                                     lambda points, _normals: (points @ rotation)[:, 2] < 0.5)
                self.assertGreater(colours.min(), 250)

    def test_what_a_thing_covers_does_not_darken_what_shows_beside_it(self):
        p, tris = square()
        lid = box((SIDE / 2, 2 * SIDE, 1.0))  # over x < SIDE / 4, black beneath it
        source = np.vstack([p, lid.vertices + [0, SIDE / 2, 1.0]]), np.vstack([tris, lid.faces + len(p)])

        def light(points, _normals):
            return points[:, 0] > SIDE / 4
        region = [-SIDE, -SIDE, 5 * SIDE], [2 * SIDE, 2 * SIDE, 6 * SIDE]
        plain, seen = (self.shade((p, tris), source, light, region=each).reshape(-1, 3, 3) for each in (None, region))
        self.assertLess(plain[0, 0, 0], 150)  # the corner under the lid
        self.assertGreater(seen.min(), 240)

    def test_a_face_no_camera_sees_keeps_its_own_light(self):
        region = [0, 0, -2 * SIDE], [SIDE, SIDE, -SIDE]
        colours = self.shade(square(), square(), lambda points, _normals: np.full(len(points), 0.5), region=region)
        self.assertGreater(colours.min(), 100)

    def test_light_that_changes_across_a_face_is_kept(self):
        colours = self.shade(square(), square(), lambda points, _normals: (points[:, 0] / SIDE) ** 2.2)
        # Triangle (0, 1, 2) has its corners at x = 0, SIDE and SIDE.
        np.testing.assert_allclose(colours[:3, 0], [0, 255, 255], atol=16)


if __name__ == '__main__':
    unittest.main()

"""Ray-traced silhouettes of meshes with and without continuous rotational symmetry."""

import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.ray_query import RayQuery
from tests.r3d_env import needs_llvm
from tests.soup import box

CUBE_CHECK_TURNS = 8
CYLINDER_SIDES = 128
UP = (0.0, 1.0, 0.0)


@needs_llvm
class SymmetryTests(unittest.TestCase):
    def assert_symmetry(self, points, triangles, up, expected, **options):
        from r3d.cards.symmetry import is_symmetric, rotational_difference

        centre = (points.min(axis=0) + points.max(axis=0)) / 2
        radius = np.linalg.norm(points - centre, axis=1).max()
        difference = rotational_difference(RayQuery(points, triangles), centre, radius, up, **options)
        self.assertEqual(is_symmetric(difference), expected, difference)

    def test_cylinder_about_a_tilted_up_axis_is_symmetric(self):
        angle = np.linspace(0, 2 * np.pi, CYLINDER_SIDES, endpoint=False)
        ring = np.column_stack([np.cos(angle), np.sin(angle)])
        up = np.array([1.0, 0.0, 1.0]) / np.sqrt(2)
        across = np.cross(up, UP)
        ring = ring[:, :1] * UP + ring[:, 1:] * across
        points = np.concatenate([ring - up, ring + up, [-up, up]])
        first = np.arange(CYLINDER_SIDES)
        following = np.roll(first, -1)
        top, top_following = first + CYLINDER_SIDES, following + CYLINDER_SIDES
        triangles = np.concatenate([np.column_stack([first, following, top]),
                                    np.column_stack([top, following, top_following]),
                                    np.column_stack([first, following, np.full_like(first, len(points) - 2)]),
                                    np.column_stack([top, top_following, np.full_like(top, len(points) - 1)])])
        self.assert_symmetry(points, triangles, up, True)

    def test_elongated_box_is_asymmetric(self):
        mesh = box((4, 1, 1))
        self.assert_symmetry(mesh.vertices, mesh.faces, UP, False)

    def test_cube_differs_at_45_degrees(self):
        mesh = box((1, 1, 1))
        self.assert_symmetry(mesh.vertices, mesh.faces, UP, False, turns=CUBE_CHECK_TURNS)

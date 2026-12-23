"""Pixel centres and depth ordering for the floor's orthographic raster."""

from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from r3d.objects import view_raster


class PartShapeTests(unittest.TestCase):
    def test_depth_raster_interpolates_both_directions_and_leaves_empty_pixels(self):
        triangle = [[0., 0.], [3., 0.], [0., 3.]]
        pixels = np.array([triangle, triangle[::-1], [[0., 0.], [1., 1.], [2., 2.]]])
        depths = np.array([[0., 3., 3.], [4., 4., 4.], [-1., -1., -1.]])
        front, back = view_raster.polygon_depth(pixels, depths, 3)
        np.testing.assert_array_equal(front, [[1., 2., 3.], [2., 3., np.inf], [3., np.inf, np.inf]])
        np.testing.assert_array_equal(back, [[4., 4., 4.], [4., 4., -np.inf], [4., -np.inf, -np.inf]])

    def test_conservative_raster_draws_pixels_an_edge_crosses(self):
        edge_on = [[[0.2, 1.5], [2.8, 1.5], [1.5, 1.5]]]
        missed = view_raster.polygon_depth(np.array(edge_on), np.array([[0., 2.6, 1.3]]), 3)
        self.assertFalse(np.isfinite(missed).any())
        front, back = view_raster.polygon_depth(np.array(edge_on), np.array([[0., 2.6, 1.3]]), 3, conservative=True)
        np.testing.assert_allclose(front[1], [0., 0.8, 1.8])
        np.testing.assert_allclose(back[1], [0.8, 1.8, 2.6])
        self.assertFalse(np.isfinite(front[[0, 2]]).any())

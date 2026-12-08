"""depth_step is the gap after which the raster's stored depth first drops by one."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.depth_code import R3D_DEPTH_NEAREST, depth_step  # noqa: E402

DEPTH_NEAR = 6.0


def stored(z):
    return np.floor(R3D_DEPTH_NEAREST * DEPTH_NEAR / z)


class DepthCodeTests(unittest.TestCase):
    def test_the_nearest_code_fills_sixteen_bits(self):
        self.assertEqual(R3D_DEPTH_NEAREST, 0xFFFF)

    def test_one_step_behind_a_code_boundary_drops_the_code_by_one(self):
        for code in (40000, 1000, 100, 10):
            with self.subTest(code=code):
                z = R3D_DEPTH_NEAREST * DEPTH_NEAR / code
                step = float(depth_step(z, DEPTH_NEAR))
                self.assertEqual(stored(z * (1 + 1e-9)), code - 1)
                self.assertEqual(stored((z + step) * (1 + 1e-9)), code - 2)

    def test_the_step_grows_with_distance(self):
        steps = depth_step(np.array([100.0, 1000.0, 10000.0]), DEPTH_NEAR)
        self.assertTrue((np.diff(steps) > 0).all())


if __name__ == "__main__":
    unittest.main()

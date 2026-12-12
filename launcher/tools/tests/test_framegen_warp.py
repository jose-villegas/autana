"""Checks the frame generation warp (r3d/framegen/warp.py) reads a dump's depth
at the scale the frame was drawn with, not the camera's near plane."""

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d.framegen import warp
except ImportError:
    np = None

PANEL = (184, 224)
SIZE = (46, 56)
LENS = 0.6
# A wall straight ahead, drawn with a depth scale eight times the camera's near
# plane, as the renderer fits it to the nearest bound in view.
WALL = 400.0
DEPTH_NEAR = 48.0
STEP = 100.0
# A step toward the wall of about 3% of its distance.
APPROACH = 12.0
# A triangular hole's rows, in a picture with a landed border around it.
STAIRCASE_ROWS = 5
STAIRCASE_SIZE = (STAIRCASE_ROWS + 3, STAIRCASE_ROWS + 4)


@unittest.skipIf(np is None, "numpy is not installed")
class DumpDepthScaleTests(unittest.TestCase):
    def dump(self, depth_near, depth):
        folder = tempfile.TemporaryDirectory(prefix="framegen_warp_")
        self.addCleanup(folder.cleanup)
        path = pathlib.Path(folder.name) / "0000.raw"
        height, width = depth.shape
        colour = np.zeros(depth.shape, dtype="<u2")
        path.write_bytes(warp.DUMP_HEADER.pack(width, height, depth_near) + colour.tobytes()
                         + depth.astype("<u2").tobytes())
        return path

    def test_a_step_toward_a_wall_reads_the_wall_at_the_scale_it_was_drawn(self):
        lens = warp.Lens(*PANEL, LENS, *SIZE)
        sx, _ = lens.rays()
        # A wall facing the camera at view depth WALL: every pixel stores its inverse.
        stored = np.full(sx.shape, round(DEPTH_NEAR * warp.R3D_DEPTH_NEAREST / WALL), dtype=np.uint16)
        colour, depth, depth_near = warp.read_dump(self.dump(DEPTH_NEAR, stored))
        self.assertEqual(DEPTH_NEAR, depth_near)
        _, moved, written = warp.warp(colour, depth, depth_near, lens, (0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
                                      (0.0, 0.0, STEP, 0.0, 0.0, 1.0))
        centre = moved[SIZE[1] // 2, SIZE[0] // 2]
        self.assertTrue(written[SIZE[1] // 2, SIZE[0] // 2])
        self.assertAlmostEqual(WALL - STEP, depth_near * warp.R3D_DEPTH_NEAREST / centre, delta=0.1)

    def test_a_step_toward_a_wall_leaves_no_crack(self):
        lens = warp.Lens(*PANEL, LENS, *SIZE)
        sx, _ = lens.rays()
        stored = np.full(sx.shape, round(DEPTH_NEAR * warp.R3D_DEPTH_NEAREST / WALL), dtype=np.uint16)
        colour = np.zeros(sx.shape, dtype=np.uint16)
        # A few percent of the way: the wall grows by that much, its pixels a little over a pixel apart.
        warped = warp.warp(colour, stored, DEPTH_NEAR, lens, (0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
                           (0.0, 0.0, APPROACH, 0.0, 0.0, 1.0))
        _, _, written = warp.close_cracks(*warped)
        self.assertTrue(written.all())

    def test_a_staircase_hole_keeps_the_drawn_frames_pixel(self):
        # A disocclusion whose right edge steps left a pixel a row below its
        # first two, every row at least two pixels wide: no pixel of it is a crack.
        written = np.ones(STAIRCASE_SIZE, dtype=bool)
        for y in range(1, STAIRCASE_ROWS + 1):
            written[y, 1:STAIRCASE_ROWS + 3 - max(y, 2)] = False
        colour = np.zeros(written.shape, dtype=np.uint16)
        depth = np.zeros(written.shape, dtype=np.uint16)
        _, _, closed = warp.close_cracks(colour, depth, written)
        np.testing.assert_array_equal(closed, written)


if __name__ == "__main__":
    unittest.main()

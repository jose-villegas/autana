"""The sRGB transfer function and OKLab, held to the published values the C image package is held to."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from render.colour_maths import (oklab_from_linear, oklab_to_linear, srgb_decode, srgb_encode,  # noqa: E402
                                 srgb_encode_byte)

# Ottosson's sRGB primaries, as CSS Color 4 tabulates them.
PRIMARIES = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1))
PUBLISHED = ((0.627955, 0.224863, 0.125846), (0.866440, -0.233888, 0.179498), (0.452014, -0.032457, -0.311528),
             (1.0, 0.0, 0.0))
PUBLISHED_TOLERANCE = 1e-5


class SrgbTests(unittest.TestCase):
    def test_every_byte_round_trips(self):
        codes = np.arange(256)
        np.testing.assert_array_equal(srgb_encode_byte(srgb_decode(codes / 255)), codes)

    def test_encode_clamps_before_the_curve(self):
        np.testing.assert_allclose(srgb_encode([-1.0, 2.0]), [0.0, 1.0])

    def test_each_side_of_the_cutoff_takes_its_own_segment(self):
        self.assertAlmostEqual(float(srgb_decode(0.04)), 0.04 / 12.92)
        self.assertAlmostEqual(float(srgb_decode(0.5)), ((0.5 + 0.055) / 1.055) ** 2.4)


class OklabTests(unittest.TestCase):
    def test_primaries_match_published_oklab(self):
        np.testing.assert_allclose(oklab_from_linear(PRIMARIES), PUBLISHED, atol=PUBLISHED_TOLERANCE)

    def test_greys_have_no_chroma_and_rise_in_lightness(self):
        lab = oklab_from_linear(np.linspace(0, 1, 18)[:, None].repeat(3, 1))
        np.testing.assert_allclose(lab[:, 1:], 0, atol=1e-6)
        self.assertTrue(np.all(np.diff(lab[:, 0]) > 0))

    def test_round_trips(self):
        colours = np.array([[0.2, 0.5, 0.8], [0.9, 0.1, 0.05], [0.0, 0.0, 0.0]])
        np.testing.assert_allclose(oklab_to_linear(oklab_from_linear(colours)), colours, atol=1e-6)


if __name__ == "__main__":
    unittest.main()

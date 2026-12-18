"""A railing drawn as a MASK1 card covers what its rails and bars drawn as geometry cover, near and far.

    python -m unittest discover -s launcher/main/apps/render_lab/tools/tests -p test_railing_cards.py

Builds the host renderer once and draws the four railing presets
stress_preset.h names: each card wall beside its twin, whose rails and bars
are thin quads. Near, the bars are pixels wide; far, they are a fraction of a
pixel, where the card's coverage mips decide what is drawn. The card's drawn
pixels stay within COVERAGE_SLACK of the twin's at both sizes.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import host_render  # noqa: E402
from test_render_views import read_bmp  # noqa: E402
sys.path.insert(0, str(HERE.parents[5] / "launcher/tools"))
from build.c_header import read_define  # noqa: E402

# The card and the geometry rasterise the same bars by different rules (texel
# coverage against triangle edges), so their drawn pixels differ by a few
# percent at either size; a mip rule that thins or thickens the bars moves it
# by a multiple.
COVERAGE_SLACK = 0.10
# A drawn pixel differs from the clear colour by more than this, summed over its channels.
DRAWN_STEP = 30
# The railing mask's side in texels.
MASK_SIDE = 1 << read_define(HERE.parents[1] / "stress/stress_preset.h", "STRESS_MASK_SIZE_LOG2")


def drawn(path):
    """The pixels of a render that are not the clear colour, as a set of (x, y)."""
    width, height, rows = read_bmp(path)
    clear = rows[-1][-1]
    return {(x, y) for y in range(height) for x in range(width)
            if sum(abs(a - b) for a, b in zip(rows[y][x], clear)) > DRAWN_STEP}


def panel_widths(pixels):
    """The width in pixels of each 8-connected group of `pixels`: a panel's rails join its bars."""
    left = set(pixels)
    while left:
        stack = [left.pop()]
        xs = []
        while stack:
            x, y = stack.pop()
            xs.append(x)
            for step in ((dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                near = (x + step[0], y + step[1])
                if near in left:
                    left.remove(near)
                    stack.append(near)
        yield max(xs) - min(xs) + 1


class RailingCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = pathlib.Path(tempfile.mkdtemp(prefix="railing_cards_"))
        cls.binary = host_render.build_render_lab_host(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def render(self, key):
        picture = self.out / (key + ".bmp")
        run = subprocess.run([str(self.binary), "--quarter", "1", "--no-hud", "--scene", "stress-" + key,
                              "--frames", "2", "-o", str(picture)], capture_output=True, text=True, timeout=120)
        self.assertEqual(0, run.returncode, run.stderr[-2000:])
        return drawn(picture)

    def test_card_covers_what_its_bars_cover(self):
        for size in ("near", "far"):
            with self.subTest(size=size):
                card = self.render("railing-" + size)
                bars = self.render("railing-" + size + "-bars")
                self.assertTrue(bars, "the bars twin drew nothing")
                ratio = len(card) / len(bars)
                self.assertLess(abs(ratio - 1), COVERAGE_SLACK,
                                f"{size}: the card drew {len(card)} pixels, its bars {len(bars)}")

    def test_far_bars_are_under_a_pixel(self):
        """The far wall is the sub-pixel case: its widest panel spans fewer pixels than its mask has texels."""
        bars = self.render("railing-far-bars")
        self.assertLess(max(width for width in panel_widths(bars)), MASK_SIDE)


if __name__ == "__main__":
    unittest.main()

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
# coverage against triangle edges): their pixel counts differ by a few percent
# at either size, a mip rule that thickens the bars moves it by a multiple. The
# pixels themselves differ by a fifth even near, where each rule steps a
# slanted bar's edge at its own rows, so the count is what is held.
COVERAGE_SLACK = 0.10
# A drawn pixel differs from the clear colour by more than this, summed over its channels.
DRAWN_STEP = 30
HEADER = HERE.parents[1] / "stress/stress_preset.h"
# A rail runs from the first bar to the last, so a panel's drawn width spans this many texels.
RAIL_TEXELS = read_define(HEADER, "STRESS_RAILING_PITCH") * (read_define(HEADER, "STRESS_RAILING_BARS") - 1) + 1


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


class RailingCards(host_render.BuiltRenderer):
    prefix = "railing_cards_"

    def drawn(self, key):
        picture = self.out / (key + ".bmp")
        self.render("--quarter", "1", "--no-hud", "--scene", "stress-" + key, "--frames", "2", "-o", str(picture))
        return drawn(picture)

    def test_card_covers_what_its_bars_cover(self):
        for size in ("near", "far"):
            with self.subTest(size=size):
                card = self.drawn("railing-" + size)
                bars = self.drawn("railing-" + size + "-bars")
                self.assertTrue(bars, "the bars twin drew nothing")
                self.assertLess(abs(len(card) / len(bars) - 1), COVERAGE_SLACK,
                                f"{size}: the card drew {len(card)} pixels, its bars {len(bars)}")

    def test_far_bars_are_under_half_a_pixel(self):
        """The far wall is the sub-pixel case: a panel spans its rails' texels in under half as many pixels."""
        bars = self.drawn("railing-far-bars")
        self.assertLess(2 * max(panel_widths(bars)), RAIL_TEXELS)

if __name__ == "__main__":
    unittest.main()

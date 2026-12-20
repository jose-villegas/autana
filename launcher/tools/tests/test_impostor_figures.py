"""Tests for launcher/tools/render/impostor_figures.py and launcher/tools/r3d/cards/octahedral/orbit.py on rows and
masks made here.

    python -m unittest discover -s launcher/tools/tests
"""
import re
import sys
import types
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy is not installed")

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "render"))

import impostor_figures  # noqa: E402
from r3d.cards.octahedral import orbit  # noqa: E402
from r3d.cards.octahedral.views import UP_AXIS  # noqa: E402
from render_compare import CHANGED_MAGENTA  # noqa: E402


def row(method, side, pixels, switches, page_bytes=100, prototype="vase", iou=1.0, deviation_px=0.0, pop_px=0.0):
    return dict(prototype=prototype, method=method, side=side, pixels=pixels, switches=switches, page_bytes=page_bytes,
                iou=iou, deviation_px=deviation_px, pop_px=pop_px, source_pixels=1, summed_source_pixels=1)


class SwitchRowsTest(unittest.TestCase):
    def test_comparison_exports_source_counts(self):
        from r3d.cards.octahedral.compare import FIELDS

        self.assertIn('source_pixels', FIELDS)
        self.assertIn('summed_source_pixels', FIELDS)

    def test_crossed_cards_lead_and_grids_follow_by_side_not_by_name(self):
        rows = [row("octahedral 12", 12, 8, False), row("octahedral 8", 8, 8, False), row("crossed", 0, 8, False)]
        self.assertEqual(impostor_figures.methods(rows), ["crossed", "octahedral 8", "octahedral 12"])

    def test_the_switch_height_is_the_largest_that_switches(self):
        rows = [row("crossed", 0, pixels, pixels <= 12) for pixels in (8, 12, 16)]
        self.assertEqual(impostor_figures.switch_height(rows), 12)
        self.assertIsNone(impostor_figures.switch_height([row("crossed", 0, 8, False)]))

    def test_the_error_is_the_larger_of_deviation_and_pop(self):
        self.assertEqual(impostor_figures.error_px(row("octahedral 8", 8, 8, False, deviation_px=0.5, pop_px=2.0)), 2.0)

    def test_medians_are_over_prototypes_at_each_height(self):
        rows = [row("crossed", 0, 8, False, prototype=name, iou=iou) for name, iou in (("a", 0.2), ("b", 0.4),
                                                                                       ("c", 0.9))]
        rows.append(row("crossed", 0, 16, False, iou=0.5))
        self.assertEqual(impostor_figures.medians(rows, "crossed", lambda r: r["iou"]), ([8, 16], [0.4, 0.5]))

    def test_the_table_has_a_row_a_prototype_and_a_column_a_method(self):
        rows = [row("crossed", 0, 8, True, page_bytes=700), row("octahedral 8", 8, 8, False, page_bytes=10780)]
        table = impostor_figures.switch_table(rows).splitlines()
        self.assertEqual(len(table), 3)
        self.assertIn("crossed: switch, masks", table[0])
        self.assertEqual(table[2], "| vase | 8 px, 700 B | never, 10,780 B |")


class OrbitTest(unittest.TestCase):
    def test_eyes_circle_the_centre_at_the_orbit_distance_and_elevation(self):
        centre, radius = np.array([1.0, 2.0, 3.0]), 0.5
        eyes = orbit.eyes(centre, radius)
        offsets = eyes - centre
        np.testing.assert_allclose(np.linalg.norm(offsets, axis=1), orbit.ORBIT_DISTANCE * radius)
        np.testing.assert_allclose(offsets[:, UP_AXIS],
                                   orbit.ORBIT_DISTANCE * radius * np.sin(np.radians(orbit.ORBIT_ELEVATION_DEGREES)))
        self.assertEqual(len(np.unique(np.round(eyes, 9), axis=0)), len(eyes))

    def test_barycentric_weights_rebuild_the_point(self):
        corners = np.array([[[0.0, 0, 0], [2, 0, 0], [0, 2, 0]]])
        point = np.array([[0.5, 1.0, 0.0]])
        weights = orbit.barycentric(corners, point)
        np.testing.assert_allclose(weights, [[0.25, 0.25, 0.5]])
        np.testing.assert_allclose((corners * weights[:, :, None]).sum(axis=1), point)

    def test_a_picture_is_its_colours_on_white(self):
        hit = np.zeros(orbit.ORBIT_PIXELS ** 2, dtype=bool)
        hit[0] = True
        pixels = orbit.picture(hit, np.array([[orbit.BYTE, 0, 0]]))
        self.assertEqual(tuple(pixels[0, 0]), (orbit.BYTE, 0, 0))
        self.assertEqual(tuple(pixels[0, 1]), (orbit.BACKGROUND,) * 3)

    def test_the_dither_is_the_boards_bayer_matrix(self):
        header = (TOOLS.parent / "packages/image/include/image/pixel/bayer.h").read_text(encoding="utf-8")
        body = header[header.index("bayer4x4[BAYER4_SIDE][BAYER4_SIDE] = {"):]
        values = [int(v) for v in re.findall(r"\d+", body[:body.index("};")].split("= {", 1)[1])]
        np.testing.assert_array_equal(orbit.bayer(orbit.BAYER_SIDE).ravel(), values)

    def test_a_page_tint_is_its_cards_mean_corner_colour(self):
        shape = {"albedo": np.array([[1.0, 0, 0]] * 4 + [[0, 0, 1.0]] * 4), "tris": np.array([[0, 1, 2], [0, 2, 3],
                 [4, 5, 6], [4, 6, 7]]), "page_of_card": [0, 1]}
        tints = orbit.page_tints(shape)
        np.testing.assert_array_equal(tints[0], [orbit.BYTE, 0, 0])
        np.testing.assert_array_equal(tints[1], [0, 0, orbit.BYTE])

    def test_a_card_of_one_colour_draws_its_tint_at_its_own_level(self):
        grey = 0.5
        shape = {"albedo": np.full((4, 3), grey), "tris": np.array([[0, 1, 2], [0, 2, 3]]), "page_of_card": [0]}
        cards = types.SimpleNamespace(p=np.array([[0.0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]]),
                                      tri_v=shape["tris"])
        points = np.array([[0.5, 0.25, 0.0]] * orbit.BAYER_SIDE ** 2)
        where = np.array([y * orbit.ORBIT_PIXELS + x for y in range(orbit.BAYER_SIDE) for x in range(orbit.BAYER_SIDE)])
        drawn = orbit.card_pixels(cards, shape, 0, np.zeros(len(points), dtype=int), points, where)
        value = orbit.encode_srgb8(grey)
        # A grey page lights its tint at the corners' level, dithered between the two levels around it.
        levels = drawn[:, 0] * (orbit.LIGHT_LEVELS - 1) / orbit.BYTE
        self.assertTrue(np.all(drawn[:, 0] == drawn[:, 1]) and np.all(drawn[:, 1] == drawn[:, 2]))
        self.assertAlmostEqual(levels.mean(), value * (orbit.LIGHT_LEVELS - 1) / orbit.BYTE, delta=0.5)

    def test_the_silhouette_diff_marks_and_counts_coverage_that_differs_from_the_source(self):
        size = orbit.ORBIT_PIXELS ** 2
        source, impostor = np.zeros(size, dtype=bool), np.zeros(size, dtype=bool)
        source[0] = impostor[0] = impostor[1] = True
        pixels = orbit.picture(impostor, np.full((2, 3), orbit.BYTE // 2))
        marked, count = orbit.silhouette_diff(pixels, impostor, source)
        self.assertEqual(count, 1)
        self.assertEqual(tuple(marked[0, 1]), CHANGED_MAGENTA)
        self.assertLess(marked[0, 0, 0], pixels[0, 0, 0])



class PathTableTest(unittest.TestCase):
    @staticmethod
    def rows(*pairs):
        return [{"triangles_submitted": t, "clusters_tested": c} for t, c in pairs]

    def test_below_zero_counts_negative_savings_and_differing_cluster_tests(self):
        on = self.rows((10, 5), (12, 5), (9, 4))
        off = self.rows((11, 5), (10, 6), (9, 4))
        self.assertEqual(impostor_figures.below_zero(on, off), (1, 1))

    def test_the_table_lists_both_pick_spreads(self):
        same = self.rows((10, 5), (10, 5))
        runs = {"on": same, "off": self.rows((12, 5), (9, 6)), "on-every": same, "off-every": same}
        table = impostor_figures.path_table("Scene", runs, [1, 0])
        self.assertIn("| saving below zero | 1 | 0 |", table)
        self.assertIn("| the two runs test different clusters | 1 | 0 |", table)
        self.assertIn("Frames with a copy drawn far: 1 of 2", table)



class PlaceTest(unittest.TestCase):
    def test_a_place_box_is_a_square_kept_inside_the_picture(self):
        from render_compare import Cluster
        side = impostor_figures.PLACE_SIDE
        box = impostor_figures.place_box((side * 2, side * 2))(Cluster(0, 0, 2, 2, 0, 1, 1))
        self.assertEqual(box, (0, 0, side, side))

    def test_a_place_panel_marks_changed_pixels_and_enlarges(self):
        from PIL import Image
        side, zoom = impostor_figures.PLACE_SIDE, impostor_figures.PLACE_ZOOM
        a = Image.new("RGB", (side, side), (100, 100, 100))
        b = a.copy()
        b.putpixel((1, 1), (0, 0, 0))
        label, picture = impostor_figures.place_panel(a, b, (0, 0, side, side))
        self.assertEqual(label, f"1 px, x{zoom}")
        self.assertEqual(picture.size, (side * zoom, side * zoom))
        self.assertEqual(picture.getpixel((zoom, zoom)), CHANGED_MAGENTA)


if __name__ == "__main__":
    unittest.main()

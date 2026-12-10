"""Tests for launcher/tools/render/impostor_figures.py and launcher/tools/r3d/cards/octahedral/orbit.py on rows and
masks made here.

    python -m unittest discover -s launcher/tools/tests
"""
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy is not installed")

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "render"))

import impostor_figures  # noqa: E402
from r3d.batch.copy_batches import FAR_AXIAL, FAR_VIEWS
from r3d.cards.emit import QUAD_TRIANGLES, UV_SCALE
from r3d.cards.far_chain import FarLevel
from r3d.objects.instances import Instance
from r3d.texture import texture_asset
from r3d.cards.octahedral import orbit  # noqa: E402
from r3d.cards.views import UP_AXIS  # noqa: E402
from render_compare import CHANGED_MAGENTA, DIFF_MARGIN  # noqa: E402


def row(method, side, pixels, switches, page_bytes=100, prototype="vase", iou=1.0, deviation_px=0.0, pop_px=0.0):
    return dict(prototype=prototype, method=method, side=side, pixels=pixels, switches=switches, page_bytes=page_bytes,
                iou=iou, deviation_px=deviation_px, pop_px=pop_px)


class SwitchRowsTest(unittest.TestCase):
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
        self.assertIn("crossed: switch, page bytes", table[0])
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

    def test_a_picture_is_its_colours_on_white(self):
        hit = np.zeros(orbit.ORBIT_PIXELS ** 2, dtype=bool)
        hit[0] = True
        pixels = orbit.picture(hit, np.array([[texture_asset.BYTE_MAX, 0, 0]]))
        self.assertEqual(tuple(pixels[0, 0]), (texture_asset.BYTE_MAX, 0, 0))
        self.assertEqual(tuple(pixels[0, 1]), (orbit.BACKGROUND,) * 3)

    def test_named_parts_keep_their_own_faces_and_materials(self):
        src = SimpleNamespace(object_names=['body', 'glass', 'other'], p=np.eye(3), colors=None,
                              tri_o=np.arange(3), tri_v=np.tile(np.arange(3), (3, 1)),
                              tri_t=np.tile(np.arange(3), (3, 1)), tri_m=np.arange(3))
        row = orbit.source_row(src, ['body', 'glass'])
        np.testing.assert_array_equal(row.tri_m, [0, 1])
        np.testing.assert_array_equal(row.tri_o, [0, 0])

    def test_far_pages_cut_holes_and_keep_palette_colours_when_facing(self):
        if importlib.util.find_spec("mitsuba") is None:
            self.skipTest("requires Mitsuba")
        src = SimpleNamespace(p=np.empty((0, 3)), tri_v=np.empty((0, 3), dtype=int),
                              tri_m=np.empty(0, dtype=int), tri_t=np.empty((0, 3), dtype=int),
                              uv=np.empty((0, 2)), textures=[], colors=None)
        side = 1 << texture_asset.SIZE_LOG2_MIN
        filled = np.indices((side, side))[1] < side // 2
        rgb = np.broadcast_to([1.0, 0.0, 0.0], (side, side, 3))
        page = texture_asset.cut_texture(filled, rgb, 1)
        shape = dict(positions=np.array([[-1, -1, 0], [1, -1, 0], [-1, 1, 0], [1, 1, 0]]),
                     tris=QUAD_TRIANGLES, pages=[page], page_of_card=[0],
                     vertex_uvs=np.array([[0, side], [side, side], [0, 0], [side, 0]]) * UV_SCALE)
        copy = Instance('0', np.eye(3), np.array([4.0, 0, 0]), False, 0.0)
        eye = copy.position + np.array([orbit.ORBIT_DISTANCE, 0, 0])
        for kind, symmetric in ((FAR_AXIAL, False), (FAR_VIEWS, True)):
            with self.subTest(kind=kind):
                level = FarLevel(kind, shape, 0.0, 1, symmetric)
                pixels = np.asarray(orbit.Drawn(src, level, copy).draw(eye, copy.position, np.sqrt(2)))
                row = pixels[len(pixels) // 2]
                red = (row == [texture_asset.BYTE_MAX, 0, 0]).all(axis=1)
                self.assertGreater(red.sum(), 0)
                self.assertTrue((row[~red] == orbit.BACKGROUND).all())
                self.assertLess(red.sum(), len(row) // 2)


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
        cropped = (2 + DIFF_MARGIN) * zoom
        self.assertEqual(picture.size, (cropped, cropped))
        self.assertEqual(picture.getpixel((zoom, zoom)), CHANGED_MAGENTA)


if __name__ == "__main__":
    unittest.main()

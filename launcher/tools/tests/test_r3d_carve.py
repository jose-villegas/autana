"""Checks free repeats, measured carve limits and the projected authoring report."""

import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d.objects import carve, detail
    from test_r3d_detail import sphere
except ImportError:
    np = None

SCALE = 4  # position ticks per unit: the seal tolerance is a quarter unit


def scene(*offsets, wall=False):
    """One sphere per offset and an optional wall tangent to the sphere at the origin, all of material 0."""
    positions, tris = sphere()
    pos, tri_v, tri_o = [], [], []
    names = [f"ball_{i}" for i in range(len(offsets))]
    for index, offset in enumerate(offsets):
        tri_v.append(tris + len(positions) * index)
        pos.append(positions + offset)
        tri_o.append(np.full(len(tris), index))
    if wall:
        corners = np.array([[1., -2., -2.], [1., 2., -2.], [1., 0., 2.]])
        pos.append(corners)
        tri_v.append((np.arange(len(corners)) + len(positions) * len(offsets))[None, :])
        tri_o.append(np.array([len(names)]))
        names.append("wall")
    tri_v = np.concatenate(tri_v)
    return np.concatenate(pos), tri_v, np.zeros(len(tri_v), dtype=int), np.concatenate(tri_o), names


def odd_scene():
    """Two free copies of a sphere, then a lone larger sphere touching neither."""
    pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0])
    big, tris = sphere(radius=2.0)
    return (np.concatenate([pos, big + [0, 10, 0]]), np.concatenate([tri_v, tris + len(pos)]),
            np.concatenate([tri_m, np.zeros(len(tris), dtype=int)]), np.concatenate([tri_o, np.full(len(tris), 2)]),
            names + ["lone"])


@unittest.skipIf(np is None, "needs the r3d environment")
class FreeRepeatTest(unittest.TestCase):
    def test_copies_that_touch_nothing_are_carved_and_a_lone_object_is_not(self):
        pos, tri_v, tri_m, tri_o, names = odd_scene()
        found = carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE)
        self.assertEqual(sorted(found), [0, 1])
        self.assertTrue(all(rule is carve.FREE_REPEAT for rule in found.values()))

    def test_two_free_copies_are_carved_when_another_copy_touches_a_wall(self):
        from r3d.simplify import Allocation, simplify

        pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0], [20, 0, 0], wall=True)
        self.assertEqual(carve.touching(pos, tri_v, tri_o, {0, 1, 2}, SCALE), {0})
        selected = carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE)
        self.assertEqual(selected, {1: carve.FREE_REPEAT, 2: carve.FREE_REPEAT})

        shapes, report = [], {}
        _, _, rest, _ = simplify(pos, np.zeros_like(pos), tri_v, tri_m, len(tri_v),
                                 colour_deviation=1.0, position_scale=SCALE,
                                 allocation=Allocation(tri_o=tri_o, object_names=names, selection=selected,
                                                       shapes=shapes, report=report))
        shape, = shapes
        self.assertEqual([int(copy.object_name) for copy, _ in shape['copies']], [1, 2])
        self.assertEqual(len(rest), sum(report['object_triangles'][obj] for obj in (0, 3)))
        self.assertEqual(report['stored_total'], len(rest) + len(shape['tris']))

    def test_one_free_copy_stays_in_the_rest_when_the_other_touches_a_wall(self):
        pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0], wall=True)
        self.assertEqual(carve.touching(pos, tri_v, tri_o, {0, 1}, SCALE), {0})
        self.assertEqual(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE), {})

    def test_one_free_copy_stays_in_the_rest_when_two_copies_touch_each_other(self):
        pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0], [12, 0, 0])
        self.assertEqual(carve.touching(pos, tri_v, tri_o, {0, 1, 2}, SCALE), {1, 2})
        self.assertEqual(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE), {})

    def test_objects_a_rule_carves_are_left_to_it(self):
        pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0], [20, 0, 0])
        rule = {"match": {"object": "ball_0"}}
        self.assertEqual(sorted(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {0: rule}, SCALE)), [1, 2])

    def test_free_copies_with_an_alpha_tested_material_stay_in_the_rest(self):
        pos, tri_v, tri_m, tri_o, names = scene([0, 0, 0], [10, 0, 0])
        per_copy = len(tri_m) // 2
        tri_m = np.where(np.arange(len(tri_m)) % per_copy % 7 == 0, 1, 0)  # each copy: the same few leaf cards
        self.assertEqual(sorted(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE, masked=[0])), [])
        self.assertEqual(sorted(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE, masked=[1])), [])
        self.assertEqual(sorted(carve.free_repeats(pos, tri_v, tri_m, tri_o, names, {}, SCALE, masked=[2])), [0, 1])

    def test_a_material_is_alpha_tested_when_its_texture_cuts_a_texel(self):
        from r3d.obj import ALPHA_OPAQUE, alpha_tested

        def texture(alpha):
            return SimpleNamespace(levels=[np.dstack([np.ones((2, 2, 3)), np.full((2, 2), alpha)])])
        opaque, cut = texture(1.0), texture(1.0)
        cut.levels[0][0, 0, 3] = ALPHA_OPAQUE
        self.assertEqual(alpha_tested([None, opaque, cut]).tolist(), [False, False, True])


@unittest.skipIf(np is None, "needs the r3d environment")
class CarveWithinTest(unittest.TestCase):
    def test_the_carve_adds_triangles_until_its_measured_move_fits(self):
        from r3d.geometry import bounds_diagonal
        from r3d.meshopt import PERMISSIVE, REGULARIZE
        from r3d.objects.allocate import FLOOR_SHARE
        from r3d.simplify import stand_in_within

        positions, tris = sphere()
        rgb = np.where(positions[:, :1] > 0, 255.0, 0.0).repeat(3, axis=1)
        materials = np.zeros(len(tris), dtype=int)
        options = REGULARIZE | PERMISSIVE
        error = FLOOR_SHARE * bounds_diagonal(positions)
        floor = len(detail.level(positions, tris, error))
        _, _, kept, unbounded = stand_in_within(positions, rgb, tris, materials, floor, options, None, None)
        self.assertEqual(kept, floor)
        _, _, budget, moved = stand_in_within(positions, rgb, tris, materials, floor, options, None, error)
        self.assertLessEqual(moved, error)
        self.assertGreaterEqual(budget, floor)
        if unbounded > error:
            self.assertGreater(budget, floor)


@unittest.skipIf(np is None, "needs the r3d environment")
class DetailReportTest(unittest.TestCase):
    def test_each_shape_s_surface_move_is_reported_in_pixels_at_its_nearest_view(self):
        from r3d import mesh_import
        from r3d.objects import objects_report

        near, surface_error = 2.0, 0.05
        camera = SimpleNamespace(half_fov_short_tan=0.5, near_z=near)
        scene = SimpleNamespace(camera=SimpleNamespace(component=camera))
        job = SimpleNamespace(object=SimpleNamespace(name="room"), bake=object())
        row = dict(objects=["a", "b"], surface_error=surface_error, budget=40,
                   output_triangles=48, stored_triangles=48, stand_in="original")
        report = dict(meshes=[row], scene_total=100, stored_total=70)
        cli = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "device"
        tool_paths = [path for path in sys.path if pathlib.Path(path).resolve() != cli]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                mesh_import, "bake_geometry", return_value=SimpleNamespace(mesh_report=report)), \
                mock.patch.object(sys, "path", tool_paths), mock.patch.dict(sys.modules):
            sys.modules.pop("device", None)
            from device.board import PANEL_HEIGHT, PANEL_WIDTH

            out = pathlib.Path(directory)
            objects_report.write_authoring(scene, job, out)
            detail_row, = json.loads((out / "detail.json").read_text(encoding="utf-8"))
            table = (out / "authoring.md").read_text(encoding="utf-8")
        self.assertEqual((detail_row["budget"], detail_row["output_triangles"]), (40, 48))
        self.assertAlmostEqual(detail_row["error_px"], surface_error * min(PANEL_WIDTH, PANEL_HEIGHT) / near)
        self.assertIn(f"| a | {detail_row['error_px']:.2f} | original |", table)
        self.assertIn("| 100 | 70 | 48 |", table)


if __name__ == "__main__":
    unittest.main()

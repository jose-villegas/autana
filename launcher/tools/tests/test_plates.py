"""Screen limits and source ownership of joined plates."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import BOX_FACES, face_normals  # noqa: E402
from r3d.source import plates  # noqa: E402


def panels(gap=1., count=3, width=20., depth=0.):
    p, t = [], []
    for i in range(count):
        x = i * (gap + width)
        t.extend(len(p) + (BOX_FACES if depth else BOX_FACES[:2]))
        p.extend([[x + width * (k & 1), 30. * ((k >> 1) & 1), depth * (k >> 2)] for k in range(8)])
    return SimpleNamespace(p=np.array(p), tri_v=np.array(t), tri_o=np.zeros(len(t), int), tri_m=np.zeros(len(t), int),
                           textures=[None, None], names=['a', 'b'], colors=None, materials={}, tri_t=None)


def joined(src, pixel=1., held=(), light=None):
    free = np.ones(len(src.tri_v), bool)
    free[list(held)] = False
    options = {} if light is None else dict(light=light)
    return list(plates.joined(src, free, lambda p, n: np.full(len(p), pixel * 100), 100, **options))


class Plates(unittest.TestCase):
    def test_one_outline_with_the_same_front_and_two_triangles(self):
        src = panels()
        plate, = joined(src)
        self.assertEqual(len(plate.faces), 2)
        self.assertFalse(plate.double)
        self.assertTrue((face_normals(plate.points, plate.faces)[0][:, 2] > .99).all())
        np.testing.assert_array_equal(np.sort(plate.rows), np.arange(len(src.tri_v)))
        np.testing.assert_allclose(np.ptp(plate.points, axis=0), [62, 30, 0], atol=1e-6)

    def test_gap_and_depth_follow_the_closest_view(self):
        src = panels(gap=2.1, depth=1)
        self.assertFalse(joined(src))
        plate, = joined(src, 2)
        self.assertTrue(plate.double)
        self.assertEqual(len(plate.faces), 2)
        np.testing.assert_allclose(plate.points[:, 2], .5)
        src = panels(depth=4.1)
        self.assertFalse(joined(src))
        self.assertTrue(joined(src, 2))

    def test_another_owner_material_plane_or_winding_stays_apart(self):
        for field in ('tri_m', 'tri_o', 'height', 'winding'):
            with self.subTest(field=field):
                src = panels(count=2)
                if field == 'height':
                    src.p[8:, 2] += 12
                elif field == 'winding':
                    src.tri_v[2:] = src.tri_v[2:, ::-1]
                else:
                    getattr(src, field)[2:] = 1
                self.assertFalse(joined(src))

    def test_open_row_and_stacked_layers_stay_open(self):
        self.assertFalse(joined(panels(width=1, gap=1.5, count=8)))
        self.assertFalse(joined(panels(gap=-19, count=2)))
        overlapping = panels(gap=-3, count=2)
        overlapping.p[8:, 2] += 1
        self.assertFalse(joined(overlapping))

    def test_a_double_sided_sheet_sees_the_closer_eye_behind_it(self):
        src = panels(gap=1.5)

        def nearest(p, n):
            return np.where(n[:, 2] > 0, 100., 50.)

        free = np.ones(len(src.tri_v), bool)
        self.assertFalse(list(plates.joined(src, free, nearest, 100, ('a',))))

    def test_a_surface_can_hold_a_gradual_colour_change(self):
        src = panels()
        src.colors = np.broadcast_to(.25 + .01 * src.p[:, :1], src.p.shape)
        plate, = joined(src)
        self.assertEqual(len(plate.faces), 2)
        self.assertGreater(np.ptp(plate.colours[:, 0]), 80)

    def test_cannot_cover_a_stripe_of_another_material_or_a_held_part(self):
        src = panels(width=1, gap=0, count=3)
        src.tri_m[2:4] = 1
        self.assertFalse(joined(src))
        src.tri_m[:] = 0
        self.assertFalse(joined(src, held=[2]))

    def test_different_colours_stay_apart(self):
        src = panels(count=2)
        src.colors = np.ones_like(src.p)
        src.colors[:8, 0] = 0
        self.assertFalse(joined(src))
        src.colors[:] = .4
        self.assertTrue(joined(src))

    def test_a_stepped_edge_cannot_cost_more_than_the_source(self):
        src = panels(count=2)
        src.p[8:, 1] += 5
        self.assertFalse(joined(src))

    def test_a_cutout_material_never_becomes_a_solid(self):
        src = panels()
        src.textures[0] = SimpleNamespace(levels=[np.zeros((2, 2, 4))])
        self.assertFalse(joined(src))

    def test_an_unseen_plate_cannot_claim_anything(self):
        self.assertFalse(joined(panels(), np.inf))

    def test_a_thin_foreign_strip_between_separate_parts_stays_clear(self):
        src = panels(count=3)
        src.p[8:16, 0] = 20.25 + .5 * (src.p[8:16, 0] > 21.)
        src.p[16:, 0] -= 21
        src.tri_m[2:4] = 1
        self.assertFalse(joined(src))

    def test_a_support_behind_the_gaps_does_not_break_up_a_top(self):
        src = panels(depth=1)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES[:2]])
        src.p = np.vstack([src.p, [[0, 13, -0.25], [62, 13, -0.25], [0, 17, -0.25], [62, 17, -0.25]]])
        src.tri_m = np.r_[src.tri_m, 1, 1]
        src.tri_o = np.r_[src.tri_o, 0, 0]
        plate, = joined(src)
        self.assertEqual(len(plate.faces), 2)
        self.assertFalse(src.tri_m[plate.rows].any())

    def test_a_tilted_row_can_show_overlapping_edges(self):
        src = panels(gap=-.5, count=5, width=8)
        src.p[:, 2] += np.tile([-1., 1.], len(src.p) // 2)
        plate, = joined(src)
        self.assertEqual(len(plate.faces), 2)

    def test_a_small_overlap_of_parallel_layers_stays_separate(self):
        src = panels(gap=-.5, count=2)
        src.p[8:, 2] += .5
        self.assertFalse(joined(src))

    def test_one_corner_can_touch_inside_a_pixel(self):
        src = panels(count=2)
        src.p[8, 0] = 19.9
        self.assertEqual(len(joined(src)), 1)

    def test_a_fitted_outline_keeps_a_step_beyond_one_pixel(self):
        src = panels(count=4, depth=1)
        src.p[16:, 1] += 5
        plate, = joined(src)
        self.assertGreater(len(plate.faces), 2)
        self.assertLessEqual(len(plate.faces), 6)
        self.assertAlmostEqual(np.ptp(plate.points[:, 1]), 35)

    def test_front_and_underneath_keep_their_own_light(self):
        def light(p, n, rgb):
            return np.where(n[:, 2:] > 0, 210, 40) * rgb

        plate, = joined(panels(depth=1), light=light)
        front = face_normals(plate.points, plate.faces)[0][0, 2] > 0
        self.assertTrue((plate.colours[:, :3] == (210 if front else 40)).all())
        self.assertTrue((plate.colours[:, 3:] == (40 if front else 210)).all())

    def test_unseen_underside_does_not_veto_a_plain_top(self):
        src = panels(depth=1)

        def light(p, n, rgb):
            stripe = (p[:, :1] > 20) & (p[:, :1] < 42)
            return rgb * np.where((n[:, 2:] < 0) & stripe, 225, 40)

        def nearest(p, n):
            return np.where(n[:, 2] > 0, 100., np.inf)

        free = np.ones(len(src.tri_v), bool)
        plate, = plates.joined(src, free, nearest, 100, light=light)
        self.assertEqual(len(plate.faces), 2)
        self.assertTrue(plate.double)
        self.assertEqual(plate.colours.shape, (4, 6))

    def test_a_shadow_across_the_middle_gets_one_extra_cut(self):
        def light(p, n, rgb):
            return rgb * (30 + 6 * abs(p[:, :1] - 31))

        plate, = joined(panels(), light=light)
        self.assertEqual(len(plate.faces), 4)
        self.assertLess(plate.colours.min(), 55)
        self.assertGreater(plate.colours.max(), 190)

    def test_only_visible_free_pieces_pay_for_an_outline(self):
        from r3d.source.selection import plate_floors

        src = panels(depth=1)
        seen = np.zeros(len(src.tri_v), bool)
        claimed = np.zeros_like(seen)
        plan = SimpleNamespace(source=src, returned=claimed.copy(), ownership=SimpleNamespace(claimed=claimed))
        rows = np.arange(len(seen))
        def nearest(p, n):
            return np.full(len(p), 100.)

        for count in (0, 1, 2):
            seen[:count] = True
            found = list(plate_floors(plan, rows, np.ones_like(seen), seen, nearest, 100, (), None))
            self.assertEqual(len(found), int(count == 2))
        claimed[0] = True
        self.assertFalse(list(plate_floors(plan, rows, np.ones_like(seen), seen, nearest, 100, (), None)))

    def test_stripes_the_reduced_mesh_keeps_are_not_painted_over(self):
        def light(p, n, rgb):
            return rgb * np.where((p[:, :1] > 20) & (p[:, :1] < 42), 220, 40)

        self.assertFalse(joined(panels(), light=light))

    def test_panel_focal_ignores_the_smaller_training_picture(self):
        from r3d.source.selection import drawn_focal

        job = SimpleNamespace(renderer=SimpleNamespace(fit=SimpleNamespace(score=SimpleNamespace(size=(184, 224)))))
        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": SimpleNamespace(half_fov_short_tan=.62)}))
        self.assertAlmostEqual(drawn_focal(job, scene, panel=True), 368 / 1.24)

    def test_a_missing_back_cannot_win_the_simplifier_comparison(self):
        p = np.array([[0., 0, 0], [10, 0, 0], [0, 10, 0]])
        on = np.ones((3, 3), bool)
        _, loss = plates._fit(p, np.array([[0, 1, 2]]), on.shape, [(-1, on, np.full((9, 3), 150))])
        self.assertGreater(loss, 100)

    def test_a_plate_alone_is_held_and_charged_once(self):
        from r3d import mesh_import
        from r3d.source import selection

        src = panels(depth=1)
        src.object_names, src.two_sided = ["one"], False
        rows = np.arange(len(src.tri_v))
        views = SimpleNamespace(training=[], held_out=[], face_lens=1.)
        plan = SimpleNamespace(source=src, kept=src, keep=slice(None), selected={}, units=[], rows=rows,
                               cut=np.zeros(2, bool), pictures=[], walls=[], bodies=[], copy_objects=[], meshes=[],
                               returned=np.zeros(len(rows), bool), ownership=selection.StandInOwnership(len(rows)),
                               reference=False, query=lambda: None, bar_views=lambda: (views, 32), masked_objects=[],
                               accepted=[], reports=None, picture_report=None, body_report=None, rest=None, dropped=None)
        steps = SimpleNamespace(dense_edge=None, colour_deviation=1., seal_seams=False)
        settings = SimpleNamespace(position_scale=None, double_sided=[], curves=False, simplify=steps, alpha_keep=None,
                                   seed=1, thin=None, fit=SimpleNamespace(probes=SimpleNamespace()))
        renderer = SimpleNamespace(visibility=None, variant=SimpleNamespace(triangles=4), fit=SimpleNamespace())
        job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
        camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=1., half_fov_short_tan=.62)})
        scene = SimpleNamespace(camera=camera, region=None)
        with patch.object(selection, "nearest_seen", return_value=lambda p, n: np.full(len(p), 300.)):
            geometry = mesh_import.allocated_geometry(job, scene, src, plan, False)
        self.assertEqual(len(geometry.tris), 2)
        self.assertTrue(geometry.tri_double.all())
        self.assertEqual(geometry.rgb.shape[1], 6)
        self.assertTrue(plan.ownership.claimed.all())
        self.assertEqual(geometry.mesh_report["scene_total"], 2)
        self.assertEqual(geometry.mesh_report["stored_total"], 2)
        self.assertEqual(geometry.mesh_report["object_triangles"], [dict(name="one", triangles=2)])
        self.assertEqual(len(geometry.held), 2)

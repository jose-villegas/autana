"""Screen limits and source ownership of joined plates."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import BOX_FACES, face_normals  # noqa: E402
from r3d.source import plate_fit, plates  # noqa: E402


def panels(gap=1., count=3, width=20., depth=0.):
    p, t = [], []
    for i in range(count):
        x = i * (gap + width)
        t.extend(len(p) + (BOX_FACES if depth else BOX_FACES[:2]))
        p.extend([[x + width * (k & 1), 30. * ((k >> 1) & 1), depth * (k >> 2)] for k in range(8)])
    return SimpleNamespace(p=np.array(p), tri_v=np.array(t), tri_o=np.zeros(len(t), int), tri_m=np.zeros(len(t), int),
                           textures=[None, None], names=['a', 'b'], colors=None, materials={}, tri_t=None, uv=None,
                           double_sided=())


def offers(src, pixel=1., held=(), light=None, *, eyes=None, drawn=None, doubles=(), turn=None, faces=None,
           protected=None):
    free = np.ones(len(src.tri_v), bool)
    free[list(held)] = False
    if eyes is None:
        eyes = [pixel * 100, -pixel * 100] if np.isfinite(pixel) else []
    turn = np.eye(3) if turn is None else turn
    poses = [[*turn @ [31., 15., z], *turn @ [0., 0., -np.sign(z)]] for z in eyes]
    views = SimpleNamespace(training=poses, held_out=[], face_lens=1., record={'spacing': 100.})
    if drawn is None:
        drawn = np.arange(len(src.tri_v))
    rgb = np.ones_like(src.p) * 255 if src.colors is None else 255 * src.colors ** (1 / 2.2)
    if light:
        rgb = light(src.p, np.broadcast_to([0, 0, 1], src.p.shape), rgb / 255, np.zeros(len(src.p), bool))
    mesh = src.p, rgb, src.tri_v[drawn], src.tri_m[drawn]
    owners = src.tri_o[drawn]
    if faces is not None:
        # Simplified faces of the first object and material that need not lie on the source.
        added = np.reshape(faces, (-1, 3))
        mesh = (np.vstack([src.p, added]), np.vstack([rgb, np.full_like(added, 255.)]),
                np.vstack([mesh[2], len(src.p) + np.arange(len(added)).reshape(-1, 3)]),
                np.r_[mesh[3], np.zeros(len(faces), int)])
        owners = np.r_[owners, np.zeros(len(faces), int)]
    query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
    return list(plates.offers(src, free, views, query, 100, mesh, owners, doubles, light, protected=protected))


def joined(*args, **kwargs):
    return [offer.plate for offer in offers(*args, **kwargs)]


class Plates(unittest.TestCase):
    def card(self):
        from r3d.cards import decide, emit
        from r3d.objects.instances import Instance

        src = panels()
        panel = np.array([[0., 0, 0], [62, 0, 0], [0, 30, 0], [62, 30, 0]])
        rail = panel * [.03, 1, 1] + [-1.5, 0, -.2]
        src.tri_v = np.vstack([src.tri_v, len(src.p) + emit.QUAD_TRIANGLES])
        src.p = np.vstack([src.p, rail])
        src.tri_o = np.r_[src.tri_o, 0, 0]
        src.tri_m = np.r_[src.tri_m, 1, 1]
        src.object_names = ['group']
        unit = SimpleNamespace(triangles=np.arange(len(src.tri_v)), lattice=False, outline=None, is_row=True)
        copy = Instance('0', np.eye(3), np.zeros(3), False, 0.)
        group = decide.CardGroup(0, None, (copy,), unit.triangles, unit, {0: decide.UnitCopy(0, 0, unit)})
        masks = [np.ones((32, 64), bool), np.ones((24, 6), bool)]
        masks[0][:, 12:18] = False
        shape = emit.masked_shape('a', 0, [panel, rail], [np.ones_like(panel)] * 2, masks, [dict(n=[0, 0, 1])] * 2)
        shape['rule'] = dict(match={'unit': [['group', 0]]})
        p = shape['positions']
        rgb = np.full((len(p), 6), 255)
        shape['copies'] = [(copy, (p, rgb, shape['tris'], shape['labels']))]
        views = SimpleNamespace(training=[[31., 15., 100., 0., 0., -1.]], held_out=[],
                                face_lens=1., record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        return src, group, shape, views, query, plates.Surroundings(src), 100, (1,), None

    def test_only_the_winning_quad_loses_its_mask_and_the_other_gets_a_smaller_page(self):
        from r3d.cards import decide
        from r3d.source import card_plates

        args = self.card()
        src, group, shape = args[:3]
        plane, remaining = card_plates.replace_quad(*args)
        self.assertNotIn('vertex_uvs', plane)
        self.assertEqual(len(plane['copies'][0][1][2]), 2)
        np.testing.assert_array_equal(remaining['copies'][0][1][0], src.p[-4:])
        np.testing.assert_array_equal(remaining['masks'][0], shape['masks'][1])
        self.assertLess(len(remaining['pages'][0].levels[0]), len(shape['pages'][0].levels[0]))
        self.assertEqual(len(shape['tris']), 4)
        hidden = decide.replaced_triangles(src, [remaining['rule']['match']], units=[group.unit])
        np.testing.assert_array_equal(hidden, src.tri_m == 1)

    def test_a_panel_quad_that_also_carries_the_rail_stays_masked(self):
        from r3d.source import card_plates

        args = self.card()
        shape = args[2]
        shape['positions'][[0, 2], 0] = -1.5
        shape['masks'][1][:] = False
        self.assertIsNone(card_plates.replace_quad(*args))

    def test_a_fitting_inside_the_outline_tolerance_can_keep_the_existing_quad(self):
        from r3d.source import card_plates

        args = self.card()
        shape = args[2]
        shape['positions'][[0, 2], 0] = -.7
        shape['masks'][1][:] = False
        plane, _ = card_plates.replace_quad(*args)
        self.assertAlmostEqual(plane['copies'][0][1][0][:, 0].min(), -.7)

    def test_only_opaque_texels_define_the_card_outline(self):
        from r3d.source import card_plates

        args = self.card()
        shape = args[2]
        shape['positions'][[0, 2], 0] = -1.5
        shape['masks'][0][:, 0] = False
        shape['masks'][1][:] = False
        plane, _ = card_plates.replace_quad(*args)
        edge = plane['copies'][0][1][0][:, 0].min()
        self.assertTrue(-1. <= edge < 0.)

    def test_new_coverage_of_one_fitting_cannot_pay_for_losing_another(self):
        from r3d.source import card_plates

        src, _, shape, views, query, _, _, doubles, _ = self.card()
        src.p = np.vstack([src.p, src.p[-4:] + [55, 0, 0]])
        src.tri_v = np.vstack([src.tri_v, src.tri_v[-2:] + 4])
        src.tri_m = np.r_[src.tri_m, 1, 1]
        mesh = shape['copies'][0][1]
        points = mesh[0][:4].copy()
        mesh[0][[0, 2], 0] = -1.5
        shape['masks'][0][:, 50:] = False
        shape['masks'][1][:] = False
        kept = card_plates._keeps_fittings(src, np.arange(6, 10), mesh, shape['masks'], 0,
                                          points, mesh[2][:2], True, views, query, doubles)
        self.assertFalse(kept)

    def test_a_shared_plane_must_match_each_placed_outline(self):
        from r3d.source import card_plates

        src, group, shape, *options = self.card()
        copy, mesh = shape['copies'][0]
        prototype = 0, mesh[0][:4] + [1.5, 0., 0.], mesh[2][:2], False
        self.assertIsNone(card_plates._candidate(src, group.triangles, mesh, shape, *options, prototype, copy))

    def shared_card(self, scores):
        from dataclasses import replace

        from r3d.source import card_plates

        src, group, shape, *options = self.card()
        group = replace(group, copies=group.copies * len(scores))
        shape['copies'] *= len(scores)
        seen = []

        def loss(samples, *args):
            weight, before, after = scores[len(seen) % len(scores)]
            samples.weight[:] = weight / len(samples.weight)
            seen.append(after)
            return before

        def fit(samples, target, points, faces, double):
            return np.zeros_like(points), seen[-1]

        with patch.object(plate_fit.Samples, 'loss', loss), patch.object(plate_fit.Samples, 'fit', fit):
            result = card_plates.replace_quad(src, group, shape, *options)
        self.assertEqual(len(seen), len(scores) * (1 if result else 2))
        return result

    def test_two_placements_of_a_unit_each_get_their_own_plane_and_claim(self):
        import json

        from r3d.cards import decide
        from r3d.objects.instances import Instance, place
        from r3d.source import card_plates, selection

        a = np.radians(35)
        turn = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
        for mirrored, turned_first in [(False, False), (False, True), (True, False), (True, True)]:
            with self.subTest(mirrored=mirrored, turned_first=turned_first):
                src, group, shape, views, query, _, focal, *_ = self.card()
                linear = turn @ np.diag([-1. if mirrored else 1., 1., 1.])
                there = np.array([400., 20., -90.])
                size, count = len(src.p), len(src.tri_v)
                second = src.tri_v + size
                src.tri_v = np.vstack([src.tri_v, second[:, ::-1] if mirrored else second])
                src.colors = np.repeat([.9, .2], size)[:, None] * np.ones(3)
                src.p = np.vstack([src.p, place(src.p, linear, there)])
                src.tri_m, src.tri_o = np.tile(src.tri_m, 2), np.repeat([0, 1], count)
                src.object_names = ['here', 'there']
                eye = np.array([views.training[0][:3], views.training[0][3:]])
                views.training.append([*place(eye[:1], linear, there)[0], *(linear @ eye[1])])
                rows = np.arange(count)
                fields = vars(group.unit)
                units = {i: decide.UnitCopy(i, 0, SimpleNamespace(**{**fields, 'triangles': rows + i * count}))
                         for i in (0, 1)}
                copies = Instance('0', np.eye(3), np.zeros(3), False, 0.), Instance('1', linear, there, mirrored, 0.)
                copies = copies[::-1] if turned_first else copies
                group = decide.CardGroup(0, None, copies, rows, units[int(copies[0].object_name)].unit, units)
                shape['rule'] = dict(match={'unit': [['here', 0], ['there', 0]]})
                old = json.dumps(shape['rule']['match'], sort_keys=True)
                ownership = selection.StandInOwnership(len(src.tri_v))
                ownership.claim(np.arange(len(src.tri_v)), 'card')
                ownership.cards.update({('here', old): 1, ('there', old): 1})
                report = {}
                plan = SimpleNamespace(source=src, accepted=[(group, shape, report)], cut=np.zeros(2, bool),
                                       bar_views=lambda: (views, 32), query=lambda: query, ownership=ownership,
                                       reports={'a': dict(groups=[report])})
                job = SimpleNamespace(settings=SimpleNamespace(double_sided=[]), bake=None)
                card_plates.replace_units(plan, job, None, focal, None, None)
                _, rest, _ = plan.accepted[0]
                near, far = (mesh for _, mesh in sorted(rest['plane']['copies'], key=lambda c: c[0].object_name))
                np.testing.assert_allclose(place(near[0], linear, there), far[0], atol=1e-9)
                self.assertGreater(near[1].min(), far[1].max() + 50, 'each copy takes the light of its own source')
                for mesh, normal in ((near, [0, 0, 1]), (far, turn[:, 2])):
                    self.assertGreater((face_normals(mesh[0], mesh[2])[0] @ normal).min(), .99)
                match = rest['plane']['rule']['match']
                self.assertEqual(match['plane_rows'], [list(range(6))] * 2)
                self.assertEqual(+ownership.cards, {(name, json.dumps(match, sort_keys=True)): 1
                                                    for name in ('here', 'there')})
                claimed = [ownership.labels[i] for i in ownership.owners]
                self.assertEqual(claimed, (['plate'] * 6 + ['card'] * 2) * 2)
                self.assertEqual((report['cards'], report['plane_copies']), (1, 2))
                self.assertEqual(plan.reports['a']['texture_bytes'], report['texture_bytes'])

    def test_one_slightly_worse_copy_cannot_veto_a_better_shared_plane(self):
        plane, _ = self.shared_card([(1, 10, 11), (1, 10, 8), (1, 10, 9)])
        self.assertEqual(len(plane['copies']), 3)

    def test_one_better_copy_cannot_save_a_worse_shared_plane(self):
        self.assertIsNone(self.shared_card([(1, 11, 10), (1, 8, 10), (1, 9, 10)]))

    def test_shared_loss_pools_weighted_squares_and_gives_the_plane_a_tie(self):
        self.assertIsNone(self.shared_card([(1, 10, 1), (1, 10, 16)]))
        self.assertIsNotNone(self.shared_card([(5, 10, 1), (1, 10, 16)]))
        self.assertIsNotNone(self.shared_card([(1, 10, 11), (1, 11, 10)]))

    def test_a_one_sided_placement_cannot_point_away_from_the_source(self):
        src, group, shape, *_ = self.card()
        rows = group.triangles[:6]
        points = shape['positions'][:4]
        faces = shape['tris'][:2]
        if face_normals(points, faces)[0][0, 2] > 0:
            faces = faces[:, ::-1]
        self.assertIsNone(plates._outline(src, np.split(rows, 3), rows, None, [], None, 1., False, placed=(points, faces)))

    def test_one_outline_with_the_same_front_and_two_triangles(self):
        src = panels()
        plate, = joined(src)
        self.assertEqual(len(plate.faces), 2)
        self.assertFalse(plate.double)
        self.assertTrue((face_normals(plate.points, plate.faces)[0][:, 2] > .99).all())
        np.testing.assert_array_equal(np.sort(plate.rows), np.arange(len(src.tri_v)))
        np.testing.assert_allclose(np.ptp(plate.points, axis=0), [62, 30, 0], atol=1e-6)

    def test_gap_and_depth_follow_the_usual_view(self):
        src = panels(gap=2.1, depth=1)
        self.assertFalse(joined(src))
        plate, = joined(src, 2, drawn=[])
        self.assertTrue(plate.double)
        self.assertEqual(len(plate.faces), 2)
        np.testing.assert_allclose(plate.points[:, 2], .5)
        src = panels(depth=4.1)
        self.assertFalse(joined(src))
        self.assertTrue(joined(src, 2, drawn=[]))
        self.assertTrue(joined(src, eyes=[70., 220., 240.], drawn=[]))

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

    def test_a_double_sided_sheet_sees_the_eyes_behind_it(self):
        src = panels(gap=1.5)
        self.assertFalse(joined(src, eyes=[100., -50., -55.], doubles=(0,)))

    def test_a_surface_can_hold_a_gradual_colour_change(self):
        src = panels()
        src.colors = np.broadcast_to(.25 + .01 * src.p[:, :1], src.p.shape)
        plate, = joined(src, drawn=[])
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
        self.assertTrue(joined(src, drawn=[]))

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
        src.tri_o[2:4] = 1
        self.assertFalse(joined(src), 'the strip belongs to another object')
        src.p[8:16, 2] -= 5
        self.assertTrue(joined(src, drawn=[]), 'the strip lies well behind the gap')

    def test_a_foreign_part_blocks_unless_it_rises_out_on_a_side_the_eyes_see(self):
        below, above, both = [-100], [100], [100, -100]
        for name, (low, high), eyes, found in [
                ('stands on the slats', (.2, 10), above, True), ('stands on the slats', (.2, 10), below, False),
                ('stands on the slats', (.2, 10), both, True), ('hangs in the gap', (-10, .2), above, False),
                ('hangs in the gap', (-10, .2), below, True), ('lies in the gap', (0, .2), both, False)]:
            with self.subTest(name=name, eyes=eyes):
                src = panels(count=2, depth=.2)
                corners = [[18 + 5 * (k & 1), 5 + 5 * ((k >> 1) & 1), high if k >> 2 else low] for k in range(8)]
                src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES])
                src.p = np.vstack([src.p, corners])
                src.tri_m = np.zeros(len(src.tri_v), int)
                src.tri_o = np.repeat([0, 1], [2 * len(BOX_FACES), len(BOX_FACES)])
                self.assertEqual(bool(joined(src, drawn=[], eyes=eyes)), found)
        src.p[16:, 2] = np.where(src.p[16:, 2] > 0, 10, .1)
        self.assertTrue(joined(src, drawn=[], eyes=above))
        src.tri_o[:] = 0
        self.assertFalse(joined(src, drawn=[], eyes=above), "the object's own part blocks even where it rises out")

    def test_a_strip_stays_buried_when_it_only_rises_outside_the_outline(self):
        for at, found in [(35, False), (15, True)]:
            with self.subTest(at=at):
                src = panels(count=2)
                # A strip along the gap with an upright flange welded across it at y = `at`.
                strip = [[x, y, z] for y, z in [(0, 0), (at, 0), (at, 10)] for x in (20.25, 20.75)]
                added = [[0, 1, 2], [1, 3, 2], [2, 3, 4], [3, 5, 4]]
                src.tri_v = np.vstack([src.tri_v, len(src.p) + np.array(added)])
                src.p = np.vstack([src.p, strip])
                src.tri_m = np.zeros(len(src.tri_v), int)
                src.tri_o = np.repeat([0, 1], [4, 4])
                self.assertEqual(bool(joined(src, drawn=[], eyes=[100])), found)

    def test_only_a_foreign_strip_gets_the_depth_tolerance(self):
        for off, own in [(0., False), (.01, True)]:
            with self.subTest(off=off):
                src = panels(count=2)
                strip = np.array([[20.25, 5, -off], [20.75, 5, -off], [20.25, 9, -off], [20.75, 9, -off]])
                src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES[:2]])
                src.p = np.vstack([src.p, strip])
                src.tri_m = src.tri_o = np.zeros(len(src.tri_v), int)
                self.assertEqual(bool(joined(src, drawn=[], eyes=[100])), own)
                src.tri_m = np.r_[src.tri_m[:-2], 1, 1]
                self.assertFalse(joined(src, drawn=[], eyes=[100]))

    def test_a_foreign_strip_stays_clear_when_flat_panels_lie_off_the_axes(self):
        a, b = np.radians([33, 21])
        turn = (np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
                @ np.array([[1, 0, 0], [0, np.cos(b), -np.sin(b)], [0, np.sin(b), np.cos(b)]]))
        for owner in (0, 1):
            src = panels(count=3)
            src.p[8:16, 0] = 20.25 + .5 * (src.p[8:16, 0] > 21.)
            src.p[16:, 0] -= 21
            src.p = src.p @ turn.T
            src.tri_m[2:4] = 1
            src.tri_o[2:4] = owner
            self.assertFalse(joined(src, drawn=[], turn=turn))
            src.p[8:16] += .05 * turn[:, 2]
            self.assertFalse(joined(src, drawn=[], turn=turn), 'a twentieth of a pixel is no depth')
            src.p[8:16] += [0, 200, 0]
            self.assertTrue(joined(src, drawn=[], turn=turn))

    def railed(self):
        """Three slats and a deep rail of the same material beside them. Its front spans 63 to 65."""
        src = panels()
        first = len(src.tri_v)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES])
        src.p = np.vstack([src.p, [[63 + 2 * (k & 1), 30 * ((k >> 1) & 1), -20 * (k >> 2)] for k in range(8)]])
        src.tri_m = np.zeros(len(src.tri_v), int)
        src.tri_o = np.zeros(len(src.tri_v), int)
        return src, first

    def test_a_face_that_also_draws_the_next_rail_pays_for_losing_it(self):
        src, first = self.railed()
        slats = np.arange(first)

        def lower(x):
            return [[[58, 0, .1], [x, 0, .1], [58, 30, .1]]]

        upper = [[65, 0, .1], [65, 30, .1], [58, 30, .1]]
        self.assertFalse(joined(src, drawn=slats, faces=[*lower(65), upper], eyes=[100]))
        self.assertTrue(joined(src, drawn=slats, faces=[*lower(62), upper], eyes=[100]))
        covered = np.arange(len(src.tri_v))
        self.assertTrue(joined(src, drawn=covered, faces=[*lower(65), upper], eyes=[100]))
        # The slats are missing here, so the plane gains far more than the strip of rail it loses.
        loses, keeps = (offers(src, drawn=[], faces=[*lower(x), upper], eyes=[100])[0] for x in (65, 62))
        self.assertGreater(loses.before, 200)
        self.assertGreater(loses.after, 0)
        self.assertEqual(keeps.after, 0)

    def test_two_planes_cannot_both_leave_a_rail_to_the_face_the_other_removes(self):
        src = panels()
        size, count = len(src.p), len(src.tri_v)
        rail = [[90 + 23 * (k & 1), 10 + 4 * ((k >> 1) & 1), -4 * (k >> 2)] for k in range(8)]
        src.tri_v = np.vstack([src.tri_v, src.tri_v + size, 2 * size + BOX_FACES])
        src.p = np.vstack([src.p, src.p + [141, 0, 0], rail])
        src.tri_m = src.tri_o = np.zeros(len(src.tri_v), int)
        # Each face belongs to one panel and covers the whole rail on its way to the other.
        faces = [[[20, 0, .1], [140, 12, .1], [20, 30, .1]], [[183, 0, .1], [183, 30, .1], [63, 12, .1]]]
        far = np.arange(count, 2 * count)
        for drawn, found in [(far, [0]), (np.arange(count, len(src.tri_v)), [0, count])]:
            with self.subTest(rail=len(drawn) > count):
                chosen = offers(src, drawn=drawn, faces=faces, eyes=[250])
                self.assertEqual([offer.plate.rows.min() for offer in chosen], found)
                self.assertGreater(chosen[0].cost, 0)

    def test_a_neighbour_with_its_own_plane_is_not_lost(self):
        src = panels()
        size, count = len(src.p), len(src.tri_v)
        src.p = np.vstack([src.p, src.p + [200, 0, 0]])
        src.tri_v = np.vstack([src.tri_v, src.tri_v + size])
        src.tri_m = src.tri_o = np.zeros(len(src.tri_v), int)
        # One face of the far panel also draws the last slat of the near one.
        across = [[[262, 0, .1], [262, 30, .1], [45, 15, .1]]]
        for near, found in ([0, 1], 2), ([], 1):
            with self.subTest(near=near):
                drawn = np.r_[near, np.arange(count, 2 * count)].astype(int)
                self.assertEqual(len(joined(src, drawn=drawn, faces=across, eyes=[250])), found)

    def test_a_neighbour_lost_within_a_pixel_of_the_plane_does_not_count(self):
        src, first = self.railed()
        faces = [[[58, 0, .1], [63.9, 0, .1], [58, 30, .1]]]
        self.assertFalse(joined(src, drawn=np.arange(first), faces=faces, eyes=[100]))
        self.assertTrue(joined(src, drawn=np.arange(first), faces=faces, eyes=[200]))

    def test_a_protected_face_cannot_be_replaced(self):
        src = panels()
        protected = np.zeros(len(src.tri_v), bool)
        self.assertTrue(joined(src, protected=protected))
        protected[3] = True
        self.assertFalse(joined(src, protected=protected))

    def test_pieces_of_one_merged_object_are_grouped_once(self):
        src = panels(depth=1)
        size = len(src.p)
        src.p = np.vstack([src.p + [0, 0, -500. * i] for i in range(6)])
        src.tri_v = np.vstack([src.tri_v + size * i for i in range(6)])
        src.tri_o = np.zeros(len(src.tri_v), int)
        src.tri_m = np.zeros(len(src.tri_v), int)
        with patch.object(plates, 'object_groups', wraps=plates.object_groups) as groups, \
                patch.object(plates, '_rim', wraps=plates._rim) as rim:
            found = joined(src, drawn=[], eyes=[100])
        self.assertGreater(len(found), 1)
        self.assertEqual(groups.call_count, 1)
        self.assertEqual(rim.call_count, 0, 'a part far from the panel was tried as its rim')

    def test_a_support_behind_the_gaps_does_not_break_up_a_top(self):
        src = panels(depth=1)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES[:2]])
        src.p = np.vstack([src.p, [[0, 13, -0.25], [62, 13, -0.25], [0, 17, -0.25], [62, 17, -0.25]]])
        src.tri_m = np.r_[src.tri_m, 1, 1]
        src.tri_o = np.r_[src.tri_o, 0, 0]
        plate, = joined(src, drawn=[])
        self.assertEqual(len(plate.faces), 2)
        self.assertFalse(src.tri_m[plate.rows].any())

    def test_a_border_touching_the_outline_is_not_a_strip_between_pieces(self):
        src = panels(depth=1)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES[:2]])
        src.p = np.vstack([src.p, [[0, 0, .5], [62, 0, .5], [0, .75, .5], [62, .75, .5]]])
        src.tri_m = np.r_[src.tri_m, 1, 1]
        src.tri_o = np.r_[src.tri_o, 0, 0]
        self.assertTrue(joined(src, drawn=[]))

    def test_a_missing_or_back_facing_rim_gets_its_own_lit_faces_against_the_panel_edge(self):
        src = panels(depth=1)
        first = len(src.tri_v)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES])
        src.p = np.vstack([src.p, [[62 * (k & 1), 30.25 + 6 * ((k >> 1) & 1), k >> 2] for k in range(8)]])
        src.tri_m = np.r_[src.tri_m, np.ones(len(BOX_FACES), int)]
        src.tri_o = np.zeros(len(src.tri_v), int)
        src.colors = np.ones_like(src.p)
        src.colors[-8:] = 0.
        for drawn in ([], [first + 2, first + 3]):
            panel, rim = joined(src, drawn=drawn)
            self.assertTrue(rim.double)
            self.assertEqual(len(rim.faces), 2)
            self.assertEqual(len({*map(tuple, panel.points)} & {*map(tuple, rim.points)}), 2)
            np.testing.assert_array_equal(rim.rows, np.arange(first, len(src.tri_v)))
            self.assertEqual(rim.colours.max(), 0)
        self.assertEqual(len(joined(src, held=[first], drawn=[])), 1)
        for scale, offset in [(.5, 0), (1., 3)]:
            src.p[-8:] = [[62 * scale * (k & 1), 30.25 + offset + 6 * ((k >> 1) & 1), k >> 2] for k in range(8)]
            self.assertEqual(len(joined(src, drawn=[])), 1)
        src.p[-8:] = [[62 * (k & 1), 30.1 + 1.5 * ((k >> 1) & 1), (k >> 2) + 1.2 * ((k >> 1) & 1)]
                      for k in range(8)]
        self.assertEqual(len(joined(src, drawn=[])), 1)

    def test_a_missing_subpixel_rim_between_panels_must_earn_the_repair_price(self):
        src = panels(depth=1)
        first = len(src.tri_v)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES, len(src.p) + 8 + BOX_FACES[:2]])
        rim = [[62 * (k & 1), 30.05 + .7 * ((k >> 1) & 1), .4 + .2 * (k >> 2)] for k in range(8)]
        neighbour = [[0, 30.75, .5], [62, 30.75, .5], [0, 50, .5], [62, 50, .5]]
        src.p = np.vstack([src.p, rim, neighbour])
        src.tri_m = np.r_[src.tri_m, np.ones(len(BOX_FACES), int), 0, 0]
        src.tri_o = np.zeros(len(src.tri_v), int)
        edge = first + len(BOX_FACES)
        choices = offers(src, drawn=[*range(len(BOX_FACES)), edge, edge + 1], held=[edge, edge + 1])
        self.assertEqual(len(choices), 2)
        panel, strip = choices
        self.assertEqual(strip.cost, 2)
        self.assertGreater(strip.gain, 0)
        np.testing.assert_array_equal(strip.plate.rows, np.arange(first, edge))
        np.testing.assert_allclose(np.unique(strip.plate.points[:, 1]), [30., 30.75])
        self.assertEqual(list(plates.choose(choices, strip.gain, lambda delta: delta <= 0)), [panel, strip])
        self.assertEqual(list(plates.choose(choices, strip.gain + 1, lambda delta: True)), [panel])

    def surviving_rim(self, start):
        src = panels()
        first = len(src.tri_v)
        front = len(src.p) + BOX_FACES[:2]
        src.tri_v = np.vstack([src.tri_v, front, front[:, ::-1]])
        rim = [[0, start, 0], [62, start, 0], [0, start + 6, 0], [62, start + 6, 0]]
        src.p = np.vstack([src.p, rim])
        src.tri_m = np.r_[src.tri_m, 1, 1, 1, 1]
        src.tri_o = np.zeros(len(src.tri_v), int)

        def shade(p, n, rgb, double):
            return rgb * np.clip((p[:, 1:2] - start) * 40, 0, 255)

        drawn = [0, 1, first, first + 1]
        choices = offers(src, drawn=drawn, light=shade, eyes=[100])
        self.assertEqual(len(choices), 1)
        return choices[0], rim

    def test_a_panel_can_share_the_open_edge_of_a_better_surviving_rim(self):
        panel, rim = self.surviving_rim(30.25)
        self.assertEqual(panel.cost, 0)
        self.assertEqual(panel.after, 0)
        self.assertTrue(set(map(tuple, rim[:2])).issubset(map(tuple, panel.plate.points)))

    def test_attaching_must_not_lose_the_top_of_the_panel(self):
        panel, _ = self.surviving_rim(29.5)
        self.assertAlmostEqual(panel.plate.points[:, 1].max(), 30.)

    def test_a_rim_cannot_attach_by_its_far_edge_or_an_internal_diagonal(self):
        panel = joined(panels(), drawn=[])[0]
        edge = np.array([[0, 30., 0], [62, 30., 0]])
        corners = panel.points[panel.faces]
        far = edge + [0, .5, 0]
        inner = np.array([15, 30.1, 0])
        outer = np.array([45, 32., 0])
        for drawn in ([*far, inner], [*far, inner, *far, outer]):
            self.assertIsNone(plates._attached(panel, edge, np.reshape(drawn, (-1, 3, 3)), corners, 1.))

    def test_a_strip_crossing_the_gaps_can_have_its_centre_over_a_piece(self):
        src = panels(depth=1)
        src.tri_v = np.vstack([src.tri_v, len(src.p) + BOX_FACES[:2]])
        src.p = np.vstack([src.p, [[0, 13, .5], [48, 13, .5], [0, 17, .5], [48, 17, .5]]])
        src.tri_m = np.r_[src.tri_m, 1, 1]
        src.tri_o = np.r_[src.tri_o, 0, 0]
        self.assertFalse(joined(src, drawn=[]))

    def test_a_tilted_row_can_show_overlapping_edges(self):
        src = panels(gap=-.5, count=5, width=8)
        src.p[:, 2] += np.tile([-1., 1.], len(src.p) // 2)
        plate, = joined(src, drawn=[])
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
        plate, = joined(src, drawn=np.arange(6))
        self.assertGreater(len(plate.faces), 2)
        self.assertLessEqual(len(plate.faces), 6)
        self.assertAlmostEqual(np.ptp(plate.points[:, 1]), 35)

    def test_front_and_underneath_keep_their_own_light(self):
        def light(p, n, rgb, double):
            return np.where(n[:, 2:] > 0, 210, 40) * rgb

        plate, = joined(panels(), doubles=(0,), light=light, drawn=[])
        front = face_normals(plate.points, plate.faces)[0][0, 2] > 0
        self.assertTrue((plate.colours[:, :3] == (210 if front else 40)).all())
        self.assertTrue((plate.colours[:, 3:] == (40 if front else 210)).all())

    def test_the_source_light_knows_which_materials_are_double_sided(self):
        src = panels()
        src.tri_m[2:4], src.double_sided = 1, {'b'}
        views = SimpleNamespace(training=[[31., 15., 100., 0., 0., -1.]], held_out=[], face_lens=1.,
                                record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        samples = plate_fit.visible(src.p, src.tri_v, False, views, query)
        target = samples.colours(src, np.arange(6), lambda p, n, rgb, double: np.where(double[:, None], 210, 40) * rgb)
        middle = samples.face[samples.index] // 2 == 1
        self.assertTrue(middle.any() and (~middle).any())
        self.assertTrue((target[middle] == 210).all() and (target[~middle] == 40).all())

    def test_unseen_underside_does_not_veto_a_plain_top(self):
        src = panels(depth=1)

        def light(p, n, rgb, double):
            stripe = (p[:, :1] > 20) & (p[:, :1] < 42)
            return rgb * np.where((n[:, 2:] < 0) & stripe, 225, 40)

        plate, = joined(src, eyes=[100.], light=light, drawn=[])
        self.assertEqual(len(plate.faces), 2)
        self.assertTrue(plate.double)
        self.assertEqual(plate.colours.shape, (4, 6))

    def test_a_shadow_across_the_middle_gets_one_extra_cut(self):
        def light(p, n, rgb, double):
            return rgb * (30 + 6 * abs(p[:, :1] - 31))

        plate, = joined(panels(), light=light)
        self.assertEqual(len(plate.faces), 4)
        self.assertLess(plate.colours.min(), 55)
        self.assertGreater(plate.colours.max(), 190)

    def test_the_same_stripes_can_replace_a_hole_but_not_intact_pieces(self):
        src = panels()
        src.colors = np.ones_like(src.p)
        src.colors[8:16] = 0.
        self.assertFalse(joined(src))
        for drawn in ([], [0], [1, 2]):
            plate, = joined(src, drawn=drawn)
            self.assertEqual(len(plate.faces), 2)

    def test_savings_pay_for_missing_pieces_in_gain_order_at_the_scene_price(self):
        def offer(old, gain):
            return plates.Offer(SimpleNamespace(faces=[0, 1]), np.arange(old), 1., 0., gain)

        free, low, high, cheap = offer(5, 1), offer(0, 9), offer(0, 20), offer(1, 8)
        offers = [low, cheap, high, free]
        self.assertEqual(list(plates.choose(offers, 5, lambda delta: delta <= 0)), [free, high, cheap])
        self.assertEqual(list(plates.choose(offers, 9, lambda delta: True)), [free, high])
        self.assertEqual(list(plates.choose(offers, 0, lambda delta: delta <= -2)), [free, cheap])

    def restored(self, *, triangles=None, ceiling=None, loss=140):
        """Select a missing panel after a paid repair, with 40 drawn, 30 stored and 5 held back for splits."""
        src = panels()
        src.object_names = ['one']
        views = SimpleNamespace(training=[[31., 15., 100., 0., 0., -1.]], held_out=[], face_lens=1.,
                                record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        white = np.full_like(src.p, 255.)
        empty = src.p, white, src.tri_v[:0], src.tri_m[:0]
        repaired = src.p, np.full_like(src.p, float(loss)), src.tri_v, src.tri_m
        report = dict(scene_total=40, stored_total=30, split_reserve=5, object_triangles={0: 0})
        allocation = SimpleNamespace(report=report, double_sided=(), split_rate=.25, ceiling=ceiling, shade=None,
                                     shade_shared=None, last_repair=(np.array([[0, 0]]), [empty], [repaired], 2))
        chosen = plates.select(src, np.ones(len(src.tri_v), bool), views, query, 100, empty, np.empty(0, int),
                               allocation, triangles, None, None)
        return chosen, report

    def test_a_restored_panel_fits_both_limits_with_its_split_reserve(self):
        # Two more triangles add one to the reserve: 40 + 2 + 5 + 1 drawn, 30 + 2 + 5 + 1 stored.
        for limits, count in [(dict(triangles=48, ceiling=38), 1), (dict(triangles=47, ceiling=38), 0),
                              (dict(triangles=48, ceiling=37), 0)]:
            with self.subTest(**limits):
                chosen, report = self.restored(**limits)
                self.assertEqual(len(chosen), count)
                self.assertEqual((report['scene_total'], report['stored_total'], report['split_reserve']),
                                 (42, 32, 6) if count else (40, 30, 5))
        chosen, report = self.restored(triangles=48, ceiling=38)
        self.assertGreater(report['plate_price'], 0)
        self.assertGreaterEqual(chosen[0].gain, report['plate_price'])

    def test_stripes_the_reduced_mesh_keeps_are_not_painted_over(self):
        def light(p, n, rgb, double):
            return rgb * np.where((p[:, :1] > 20) & (p[:, :1] < 42), 220, 40)

        self.assertFalse(joined(panels(), light=light))

    def test_panel_focal_ignores_the_smaller_training_picture(self):
        from r3d.source.selection import drawn_focal

        job = SimpleNamespace(renderer=SimpleNamespace(fit=SimpleNamespace(score=SimpleNamespace(size=(184, 224)))))
        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": SimpleNamespace(half_fov_short_tan=.62)}))
        self.assertAlmostEqual(drawn_focal(job, scene, panel=True), 368 / 1.24)

    def test_a_miss_is_fully_wrong_even_on_black(self):
        self.assertEqual(plate_fit.rms(np.zeros((2, 3)), np.array([1., 3.]), np.array([False, True]),
                                       np.zeros((1, 3))), 127.5)

    def test_the_sample_count_is_bounded_even_for_many_tiny_faces(self):
        src = panels(count=600)
        views = SimpleNamespace(training=[[6300., 15., 10000., 0., 0., -1.]], held_out=[],
                                face_lens=1., record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        seen = plate_fit.visible(src.p, src.tri_v, True, views, query)
        self.assertLessEqual(len(seen.points), plate_fit.SAMPLES)
        self.assertAlmostEqual(seen.area.sum(), 600 * 20 * 30.)

    def test_repair_uses_the_same_source_light_as_the_offer(self):
        src = panels(count=1)
        views = SimpleNamespace(training=[[10., 15., 100., 0., 0., -1.]], held_out=[],
                                face_lens=1., record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        mesh = src.p, np.zeros_like(src.p), src.tri_v, src.tri_m
        empty = src.p, mesh[1], src.tri_v[:0], src.tri_m[:0]
        repair = np.array([[0, 0]]), [empty], [mesh], 2
        def relight(p, c, t, m):
            return (p, np.full_like(c, 140), t, m), np.arange(len(t))

        price = plate_fit.repair_price(repair, (), views, query, src, lambda p, n, rgb, double: rgb * 140, relight)
        self.assertAlmostEqual(price, 255. ** 2 * .06 / 2)

    def test_only_a_paid_repair_sets_the_price(self):
        from r3d import simplify

        src = panels()
        def run(pins, added=0):
            mesh = src.p, src.p, src.tri_v[:2 + added], src.tri_m[:2 + added]
            return None, dict(output_triangles=len(mesh[2])), [mesh]

        paid = simplify._Pass(np.arange(6), np.zeros(len(src.p), bool), run, 2, grow=True)
        saved = vars(paid).copy()
        self.assertIsNone(paid.last_repair)
        self.assertFalse(paid.relock(np.array([1]), True, 0))
        self.assertIsNone(paid.last_repair)
        self.assertTrue(paid.relock(np.array([1, 2]), True, 2))
        _, before, after, cost = paid.last_repair
        self.assertEqual((len(before[0][2]), len(after[0][2]), cost), (2, 4, 2))
        vars(paid).update(saved)
        self.assertIsNone(paid.last_repair)

    def test_a_plate_alone_is_held_and_charged_once(self):
        from r3d import mesh_import
        from r3d.source import selection

        src = panels()
        src.object_names, src.two_sided = ["one"], False
        rows = np.arange(len(src.tri_v))
        views = SimpleNamespace(training=[[31, 15, 300, 0, 0, -1]], held_out=[], face_lens=1., record={'spacing': 100.})
        query = SimpleNamespace(first_hits=lambda o, v: (np.zeros(len(v), bool), np.zeros(len(v)), np.zeros(len(v), int)))
        plan = SimpleNamespace(source=src, kept=src, keep=slice(None), selected={}, units=[], rows=rows,
                               cut=np.zeros(2, bool), pictures=[], walls=[], bodies=[], copy_objects=[], meshes=[],
                               returned=np.zeros(len(rows), bool), ownership=selection.StandInOwnership(len(rows)),
                               query=lambda: query, bar_views=lambda: (views, 32), masked_objects=[],
                               accepted=[], reports=None, picture_report=None, body_report=None, rest=None, dropped=None)
        steps = SimpleNamespace(dense_edge=100., colour_deviation=1., seal_seams=False)
        settings = SimpleNamespace(position_scale=None, double_sided=[], curves=False, simplify=steps, alpha_keep=None,
                                   seed=1, thin=None, fit=SimpleNamespace(probes=SimpleNamespace()))
        renderer = SimpleNamespace(visibility=None, variant=SimpleNamespace(triangles=4), fit=SimpleNamespace())
        job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
        camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=1., half_fov_short_tan=.62)})
        scene = SimpleNamespace(camera=camera, region=None)
        def reduced(p, c, t, m, budget, *, allocation, **kw):
            allocation.output_owners = np.zeros(3, int)
            allocation.report.update(scene_total=3, stored_total=3, object_triangles={0: 3}, split_reserve=1)
            return p, c, t[:3], m[:3]

        with patch.object(mesh_import, "simplify", reduced):
            geometry = mesh_import.allocated_geometry(job, scene, src, plan, False)
        self.assertEqual(len(geometry.tris), 2)
        self.assertFalse(geometry.tri_double.any())
        self.assertTrue(plan.ownership.claimed.all())
        self.assertEqual(geometry.mesh_report["scene_total"], 2)
        self.assertEqual(geometry.mesh_report["stored_total"], 2)
        self.assertEqual(geometry.mesh_report["object_triangles"], [dict(name="one", triangles=2)])
        self.assertEqual(len(geometry.held), 2)
        renderer.face_samples = (1, 1, 1, 1)
        plan.ownership = selection.StandInOwnership(len(rows))
        with patch.object(mesh_import, "simplify", reduced):
            flat = mesh_import.allocated_geometry(job, scene, src, plan, False)
        self.assertEqual(len(flat.tris), 3)

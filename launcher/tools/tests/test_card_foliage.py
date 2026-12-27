"""A residual foliage fit competes with the leaves already chosen for the rest mesh."""

import pathlib
import sys
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards import CARD_LIMIT, CARD_RADIUS, CARD_SPILL_MAX, choose, decide, emit, foliage, volume
from r3d.fit.held_parts import EXACT, FREE, PINNED
from r3d.objects.instances import place
from r3d.source import selection
from r3d.source.selection import StandInOwnership
from r3d.thin import AGGREGATE_PIECES_MIN
from r3d.views import probes
from r3d.views.probes import ProbeViews
from tests.r3d_env import needs_llvm


class CoverageTest(unittest.TestCase):
    def test_many_connected_solid_faces_do_not_trigger_foliage_probes(self):
        # A fan with separate source indices along the seams still welds into one piece.
        n = AGGREGATE_PIECES_MIN
        x = np.arange(n + 1)
        edge = np.column_stack([x, np.ones_like(x), np.zeros_like(x)])
        points = np.stack([np.zeros_like(edge[:-1]), edge[:-1], edge[1:]], axis=1).reshape(-1, 3)
        tris = np.arange(len(points)).reshape(-1, 3)
        src = NS(p=points, tri_v=np.vstack([tris, tris]), tri_m=np.repeat([0, 1], n), tri_o=np.repeat([0, 1], n))
        self.assertFalse(foliage.covered_branches(src, np.array([True, False]), self.fail, self.fail).any())

    @needs_llvm
    def test_only_stems_showing_through_cutouts_need_a_floor(self):
        from r3d.obj import Texture
        from r3d.worker_pool import NULL_RECORDER

        # Two ranks of stems, each behind separate leaves. The lower rank shows through the bottom half
        # of its texture. A different owner has no stem visible at all.
        n = AGGREGATE_PIECES_MIN
        centres = np.array([(x, y, 0.) for y in (-1, 1) for x in range(n)], float)
        centres[:, 0] -= centres[:, 0].mean()
        quad = np.array([[-1., -1., 0.], [-1., 1., 0.], [1., 1., 0.], [1., -1., 0.]])
        leaves = centres[:, None] + quad * .45
        stems = centres[:, None] + quad * [.15, .35, 1.] + [0., 0., .1]
        points = np.vstack([leaves, stems]).reshape(-1, 3)
        uv = np.tile(quad[:, :2] * .5 + .5, (len(centres) * 2, 1))
        uv[n * len(quad):len(centres) * len(quad), 1] = .75
        texture = np.ones((2, 2, 4))
        texture[1, :, 3] = 0.
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        tris = (np.arange(0, len(points), len(quad))[:, None, None] + faces).reshape(-1, 3)
        owners = np.repeat([0, 0, 1, 2], n * len(faces))
        rows = np.arange(len(tris))
        src = NS(p=points, tri_v=tris, tri_t=tris, uv=uv, tri_o=owners, tri_m=(owners != 0).astype(int),
                 names=['cut', 'solid'], textures=[Texture.from_levels([texture]), None], object_names=['a', 'b', 'c'])
        settings = NS(position_scale=None, double_sided=[], curves=False, simplify=True, alpha_keep=.5,
                      seed=1, thin=None, fit=NS())
        job = NS(settings=settings, renderer=NS(visibility=NS(rounds=1), variant=NS(triangles=n)), bake=None)
        pose = np.array([0., 0., -n, 0., 0., 1.])

        def covered():
            return foliage.covered_branches(src, plan.cut, plan.bar_views, lambda: emit.source_query(src, settings))

        plan = NS(source=src, kept=src, keep=slice(None), selected={}, units=[], ownership=StandInOwnership(len(rows)),
                  rows=rows, cut=np.array([True, False]), pictures=[], walls=[], copy_objects=[], meshes=[],
                  returned=np.zeros(len(rows), bool), covered_branches=covered,
                  bar_views=lambda: (ProbeViews([], [pose], {}), n * 16))
        plan.ownership.claim(rows[owners == 0], 'leaf cards')
        with patch.object(selection, 'visible_triangles', side_effect=lambda *a: np.ones(len(a[3]), bool)):
            rest = selection.rest_geometry(job, NS(), src, plan, carve=False, recorder=NULL_RECORDER)
        np.testing.assert_array_equal(rest.shown[0], tris[owners == 1])
        np.testing.assert_array_equal(rest.visible_rows, rows[owners == 1])
        np.testing.assert_array_equal(rest.drawn_elsewhere, [0, 2])
        np.testing.assert_array_equal(plan.ownership.claimed, owners == 0)

        # A distant screen hides the same pixels but doesn't belong to the stems.
        src.p = points.copy()
        behind = src.p[len(leaves) * len(quad):]
        behind += behind - pose[:3]
        self.assertFalse(covered().any())

    def test_one_sided_price_looks_past_a_back_face(self):
        points = np.array([[0., 0., 1.], [1., 0., 1.], [0., 1., 1.]])
        p = np.vstack([points, 2 * points])
        t = np.array([[0, 1, 2], [3, 5, 4]])
        eyes = np.zeros((2, 3))
        directions = np.array([[0., 0., 1.], [0., 0., -1.]])

        def hits(eyes, rays, active):
            for index in range(2):
                if active[0]:
                    yield np.array([index]), np.array([0]), p[[3 * index]]

        with patch.object(foliage, 'RayQuery', return_value=NS(hit_rounds=hits)):
            for double, expected in ((False, 1), (True, 0)):
                query = foliage.ThinnedQuery(p, t, double)
                pos, rows, triangles = query.first_hit(eyes, directions)
                np.testing.assert_array_equal(rows, [0])
                np.testing.assert_array_equal(triangles, [expected])
                np.testing.assert_array_equal(pos, p[[3 * expected]])

    def test_symmetric_missing_and_excess_with_local_depth(self):
        source = np.zeros((12, 12), bool)
        source[:, :6] = True
        drawn = source.copy()
        drawn[1:4, 1:4] = False
        drawn[5:9, 7:11] = True
        depth = np.where(source, 1., 3.)
        actual = np.where(drawn, 1., 3.)
        a = foliage.error(source, depth, drawn, actual)
        b = foliage.error(drawn, actual, source, depth)
        self.assertEqual(a, b)
        self.assertEqual((a.wrong, a.deep), (25, 25))
        self.assertLess(a.blurred, a.wrong)
        self.assertEqual(foliage.error(source, depth, drawn, depth).deep, 0)
        self.assertEqual((a + a).deep, 25)  # Worst face, independent of how many other faces improve.
        self.assertFalse(replace(a, wrong=1, blurred=1., deep=26).beats(a))
        self.assertTrue(replace(a, wrong=1, blurred=1.).beats(a))
        self.assertFalse(a.beats(a))

    def test_baked_shortfall_directs_the_next_plane_and_respects_the_cap(self):
        p = np.repeat(np.arange(4), 12)[:, None] * np.array([4 * CARD_RADIUS, 0., 0.])
        p[:, :2] += np.random.default_rng(42).random((len(p), 2))
        normals = np.tile([0., 0., 1.], (len(p), 1))
        areas = np.ones(len(p))
        owners = np.repeat([10, 20], 24)
        areas[:24] *= 100
        planes = [(c, sign * n) for c, n in zip(p[::12], normals[::12]) for sign in (1, -1)]
        with patch.object(choose, 'candidates', return_value=planes):
            batches = choose.residual_batches((p, normals, areas), np.random.default_rng(1), areas, owners,
                                              epsilon=5., extra_planes=[], limit=2)
            self.assertLess(next(batches)[0]['c'][0], CARD_RADIUS)
            # The first mask covered most, but not all, of its owner's samples.
            covered = np.arange(len(p)) < 17
            self.assertGreater(batches.send(covered)[0]['c'][0], 7 * CARD_RADIUS)
            with self.assertRaises(StopIteration):
                batches.send(covered)

    def test_majority_support_precedes_mask_coverage(self):
        mask = np.array([[True, True], [False, True]])
        card = dict(c=np.zeros(3), a=np.eye(3)[0], b=np.eye(3)[1], lo=np.zeros(2), hi=np.ones(2))

        def support(points):
            np.testing.assert_array_equal(points, [[.25, .25, 0], [.75, .25, 0], [.75, .75, 0]])
            return np.array([3., 2., 0.]), np.array([2., 1., 0.])

        emit.filter_mask(card, mask, support)
        np.testing.assert_array_equal(mask, [[False, True], [False, True]])


class ResidualTest(unittest.TestCase):
    def setUp(self):
        owners = np.repeat(np.arange(4), 6)
        offsets = np.array([0., 10., 10.5, 20.])[owners] * CARD_RADIUS
        points = np.tile(np.eye(3), (len(owners), 1))
        points[:, 0] += np.repeat(offsets, 3)
        points[:, 1] *= 1 + np.repeat(owners, 3)  # No two objects are copies.
        tris = np.arange(len(points)).reshape(-1, 3)
        materials = np.zeros(len(owners), int)
        self.src = NS(p=points, tri_v=tris, tri_t=tris, tri_m=materials, tri_o=owners,
                      names=['fern'], object_names=['A', 'B', 'C', 'D'], textures=[None])
        first = decide.Instance('0', np.eye(3), np.zeros(3), False, 0.)
        group = decide.CardGroup(0, .6, (first,), np.arange(len(owners)))
        self.parent = group, {}, dict(kind='fit', accepted=True, objects_kept=[0], candidates=CARD_LIMIT - 3,
                                      copies=1, triangles=2, drawn=2, texture_bytes=10, pages=1, see_through=.6,
                                      forced=False, covered=.9, covered_area=.8, opaque_area=2., seen_area=1.,
                                      silhouette=.7, epsilon=5., spill=.1)
        shown = np.array([6, 8, 10, 12, 15, 17, 18, 19, 20])
        rest = NS(points=points, shown=(tris[shown], materials[shown], owners[shown], np.full(len(shown), EXACT)),
                  visible_rows=np.arange(6, len(owners)), drawn_elsewhere=np.array([0]), selected={}, copy_objects=[],
                  aggregates=None)
        self.plan = NS(rest=rest, ownership=StandInOwnership(len(owners)), accepted=[self.parent],
                       reports={'fern': self.parent[2]}, selected={}, returned=np.zeros(len(owners), bool), meshes=[])
        self.plan.ownership.claim(np.arange(6), 'original')
        self.pricing = NS(src=self.src)

    def test_returned_groups_settle_before_any_retry(self):
        src, plan = self.src, self.plan
        job = NS(settings=NS(cards=True, simplify=True, fit=True, alpha_keep=.5, thin=None,
                             position_scale=None), bake=None,
                 renderer=NS(variant=NS(triangles=100)))
        self.parent[1]['rule'] = dict(match=dict(material='fern', objects=['A']))
        kept = np.ones(len(src.tri_v), bool)
        floor = NS(tris=np.zeros((1, 3), int))
        rows, floor_owners = np.array([12]), np.array([2])

        def standard(*args, lost, returned, **kwargs):
            returned[rows] = True
            lost.append((self.parent[0], self.parent[1], {}, rows))
            return plan.accepted, plan.reports

        def rest_geometry(job, scene, src, trial, **kwargs):
            trial.ownership.claim(np.array([18]), 'held floor')
            return plan.rest

        def select(changed):
            plan.returned = np.zeros(len(src.tri_v), bool)
            with patch.object(emit, 'card_rules', return_value=(src, kept, {})), \
                    patch.object(decide, 'source_units', return_value=[]), \
                    patch.object(decide, 'alpha_dropped', return_value=~kept), \
                    patch.object(emit, 'carded', side_effect=standard), patch.object(emit, 'source_query'), \
                    patch.object(selection, 'probe_views'), patch.object(selection, 'probe_face'), \
                    patch.object(selection, 'returned_floor', return_value=(floor, floor_owners)), \
                    patch.object(selection, 'rest_geometry', side_effect=rest_geometry), \
                    patch.object(foliage, 'recover', return_value=changed) as retry:
                result = selection.select_source(job, NS(), src, None, carve=True)
            retry.assert_called_once()
            return result

        result = select(False)
        self.assertTrue(result.returned[12])
        self.assertIsNone(result.rest)
        self.assertEqual(result.meshes, [(rows, floor, floor_owners)])
        np.testing.assert_array_equal(result.ownership.claimed, plan.ownership.claimed)
        # A plant that got its solid body changes the rest without a new card.
        self.assertIs(select(True).rest, plan.rest)

    def test_components_use_only_unclaimed_complete_thinned_owners(self):
        def left():
            return [g.triangles.tolist() for g in foliage.components(self.src, self.plan, self.parent)]

        self.assertEqual(left(), [list(range(6, 18)), list(range(18, 24))])
        self.plan.rest.aggregates = {(1, 0), (3, 0)}
        self.assertEqual(left(), [list(range(6, 12)), list(range(18, 24))])
        self.plan.rest.aggregates = None
        self.plan.ownership.claim(np.array([6]), 'row')
        self.plan.returned[15] = True
        self.assertEqual(left(), [list(range(18, 24))])
        self.plan.rest.shown[3][-1] = PINNED
        self.assertEqual(left(), [])

    def test_copies_share_one_group_wherever_they_stand(self):
        src = self.src
        src.p[36:54, 1] *= 4 / 3  # C becomes a copy of D, which stands far from it. B, beside C, is another shape.
        first, second = foliage.components(src, self.plan, self.parent)
        self.assertEqual([[c.object_name for c in g.copies] for g in (first, second)], [['2', '3'], ['1']])
        self.assertEqual([g.triangles.tolist() for g in (first, second)], [list(range(12, 18)), list(range(6, 12))])
        self.assertEqual(foliage.members(src, first).tolist(), list(range(12, 24)))
        self.assertEqual(foliage.members(src, second).tolist(), list(range(6, 12)))

    def test_excluded_row_and_a_stacked_copy_stay_out_of_the_retry(self):
        group, shape, report = self.parent
        group = replace(group, excluded=(NS(owner=1),))
        self.plan.rest.copy_objects = np.array([2])
        groups = list(foliage.components(self.src, self.plan, (group, shape, report)))
        self.assertEqual([g.triangles.tolist() for g in groups], [list(range(18, 24))])

    def test_only_partial_world_materials_qualify(self):
        group, shape, report = self.parent
        self.assertEqual(list(foliage.partial(self.src, self.plan)), [self.parent])
        self.assertEqual(list(foliage.partial(self.src, self.plan, NS(material='fern'))), [])
        for g in [replace(group, unit=object()), replace(group, copies=group.copies * 2),
                  replace(group, triangles=np.arange(6)), replace(group, share=None)]:
            self.plan.accepted = [(g, shape, report)]
            self.assertEqual(list(foliage.partial(self.src, self.plan)), [])
        self.plan.accepted = [self.parent]
        self.plan.selected = {2: {}}
        self.assertEqual(list(foliage.partial(self.src, self.plan)), [])

    def test_each_component_has_all_planes_and_the_original_samples(self):
        group, _, _ = self.parent
        proposals = list(foliage.components(self.src, self.plan, self.parent))
        points = np.arange(72).reshape(24, 3)
        sampled = points, points, np.ones(24), np.ones(24, bool), np.arange(24)
        rng = np.random.default_rng(12)
        attempts = []

        def fit(src, sub, settings, seed, alpha, *, query, views, retry):
            limit, surface = retry
            _, gen, (p, _, _, _, hits) = surface
            np.testing.assert_array_equal(p, points[sub.triangles])
            np.testing.assert_array_equal(hits, np.arange(len(sub.triangles)))
            attempts.append((limit, gen.random()))
            return None, dict(candidates=limit)

        self.pricing.settings = NS(cards=None, seed=12, alpha_keep=.5)
        self.pricing.query = None
        views = ProbeViews([None], [], {})
        with patch.object(foliage, 'material_samples', return_value=(self.src, rng, sampled)) as sample, \
                patch.object(emit, 'make_shape', side_effect=fit):
            list(foliage.fits(self.pricing, self.parent, [(p, views) for p in proposals]))
        self.assertEqual(sample.call_count, 1)
        np.testing.assert_array_equal(sample.call_args.args[1], group.triangles)
        self.assertEqual([a[0] for a in attempts], [CARD_LIMIT, CARD_LIMIT])
        self.assertEqual(attempts[0][1], attempts[1][1])

    def test_compare_against_real_rows_and_commit_only_the_winner(self):
        group = next(iter(foliage.components(self.src, self.plan, self.parent)))
        match = dict(material='fern', objects=['B', 'C'])
        shape = dict(rule=dict(match=match), tris=np.zeros((2, 3), int))
        report = dict(self.parent[2], objects_kept=[1, 2], object_coverage={1: .8, 2: .8}, candidates=2)
        rest = self.plan.rest
        before = rest.shown
        claimed = self.plan.ownership.claimed.copy()
        returned = self.plan.returned.copy()
        self.plan.meshes.append('existing floor')
        claim = lambda plan, rows: plan.ownership.claim(rows[0][0].triangles, 'retry')

        def run(row, better):
            with patch.object(foliage, 'training', return_value=[]), \
                    patch.object(foliage, 'fits', return_value=[(group, shape, row)]), \
                    patch.object(foliage, 'progressed') as progressed, \
                    patch.object(foliage, 'stand_body', return_value=False) as stand_body, \
                    patch.object(foliage, 'beats_leaves', return_value=better):
                foliage.recover(self.pricing, self.plan, [self.parent], claim)
            progressed.assert_called_once()
            return stand_body.call_count

        for row, better in [(report.copy(), False), (dict(report, spill=CARD_SPILL_MAX + .01), True),
                            (dict(report, object_coverage={1: .8, 2: .5}), True)]:
            self.assertEqual(run(row, better), 1)
            self.assertIs(rest.shown, before)
            self.assertEqual(self.plan.accepted, [self.parent])
            np.testing.assert_array_equal(self.plan.ownership.claimed, claimed)
            np.testing.assert_array_equal(self.plan.returned, returned)
            self.assertEqual(self.plan.meshes, ['existing floor'])
            self.assertIs(self.plan.reports['fern'], self.parent[2])
        dense, shape['tris'] = shape['tris'], np.zeros((6, 3), int)
        run(report.copy(), True)  # As many triangles as the leaves it would replace.
        self.assertEqual(self.plan.accepted, [self.parent])
        shape['tris'] = dense
        self.assertEqual(run(report, True), 0)
        self.assertEqual(self.plan.accepted[-1][2]['geometry_drawn'], 6)
        self.assertEqual(self.plan.accepted[-1][2]['thinned_by_owner'], {1: 3, 2: 3})
        self.assertEqual(self.plan.reports['fern']['drawn'], 4)
        np.testing.assert_array_equal(rest.shown[2], [3, 3, 3])
        np.testing.assert_array_equal(rest.visible_rows, np.arange(18, 24))
        np.testing.assert_array_equal(rest.drawn_elsewhere, [0, 1, 2])
        np.testing.assert_array_equal(self.plan.ownership.claimed, np.arange(24) < 18)
        np.testing.assert_array_equal(self.plan.returned, returned)
        self.assertEqual(self.plan.meshes, ['existing floor'])

    @needs_llvm
    def test_a_spent_first_fit_leaves_planes_for_every_separate_plant(self):
        plan, _ = self.recovered_quads(1.5)
        self.assertEqual([r['candidates'] for _, _, r in plan.accepted], [CARD_LIMIT, 1, 1])

    @needs_llvm
    def test_copies_share_one_card_set_and_its_page(self):
        plan, corners = self.recovered_quads(1.)
        self.assertEqual([r['candidates'] for _, _, r in plan.accepted], [CARD_LIMIT, 1])
        group, shape, report = plan.accepted[-1]
        self.assertEqual((report['copies'], report['drawn'], report['pages'], report['objects_kept']), (2, 4, 1, [1, 2]))
        for copy, source in zip(group.copies, corners[1:], strict=True):
            centre = place(shape['positions'], copy.linear, copy.position).mean(axis=0)
            np.testing.assert_allclose(centre, source.mean(axis=0), atol=CARD_RADIUS / 10)
    def recovered_quads(self, stretch):
        """Three leaf quads far apart, the last one `stretch` times as high, after a first fit that kept only the first."""
        from r3d.mesh_source import load_source
        from tests.test_cards import SIDE, card_settings, leaf_import, quads

        p, t = quads()
        offsets = np.array([-3., 0., 3.]) * CARD_RADIUS
        corners = [p * [1., high, 1.] + [x, 0, 0] for x, high in zip(offsets, (1., 1., stretch))]
        points = np.vstack(corners)
        triangles = np.vstack([t + i * len(p) for i in range(len(offsets))])
        uv = np.tile(p[:, :2] / SIDE + .5, (len(offsets), 1))
        with tempfile.TemporaryDirectory() as directory:
            settings = card_settings(leaf_import(pathlib.Path(directory), points, triangles, uv))
            src = load_source(settings)
        src.tri_o = np.r_[np.repeat(np.arange(3), len(t)), 3]
        src.object_names = ['first', 'second', 'third', 'wall']
        scene = NS(camera=NS(components={'camera': NS(near_z=.1)}),
                   region=([-400., -100., -100.], [400., 100., 100.]))
        group = replace(self.parent[0], triangles=np.arange(len(triangles)))
        poses = [np.array([x, 0., -SIDE, 0., 0., 1.]) for x in offsets[1:]]
        record = dict(region=scene.region, spacing=SIDE)
        inputs = NS(src=src, settings=settings, scene=scene, query=emit.source_query(src, settings))
        parent = group, {}, dict(self.parent[2], candidates=CARD_LIMIT, probes=record)
        rows = np.arange(len(t), len(triangles))
        shown = rows[::3]
        plan = self.plan
        plan.accepted = [parent]
        plan.reports = {src.names[0]: parent[2]}
        plan.ownership = StandInOwnership(len(src.tri_v))
        plan.ownership.claim(np.arange(len(t)), 'original')
        plan.returned = np.zeros(len(src.tri_v), bool)
        plan.rest.points, plan.rest.visible_rows = src.p, rows
        plan.rest.shown = src.tri_v[shown], src.tri_m[shown], src.tri_o[shown], np.full(len(shown), EXACT)

        def claim(target, groups):
            for sub, shape, _ in groups:
                match = decide.replaced_triangles(src, [shape['rule']['match']])
                np.testing.assert_array_equal(np.flatnonzero(match), foliage.members(src, sub))
                target.ownership.claim(np.flatnonzero(match), 'new')

        self.assertEqual(len(list(foliage.partial(src, plan))), 1)
        foliage.recover(inputs, plan, [parent], claim)
        self.assertEqual(len(plan.rest.shown[0]), 0)
        self.assertTrue(plan.ownership.claimed[:-1].all())
        self.assertFalse(plan.ownership.claimed[-1])
        return plan, corners

@needs_llvm
class BodyTest(unittest.TestCase):
    """Plants without a card: a solid body inside loose leaves, of which thinning kept a few and enlarged them."""

    SIZE = 60.
    LEAF = 6.

    def recovered(self, body_size):
        from r3d.mesh_source import load_source
        from tests.test_cards import card_settings, leaf_import

        corners = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], float) / 2
        # Open at the bottom, where the plant stands on its pot.
        box = np.array([[2, 3, 7], [2, 7, 6], [0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 2, 6], [0, 6, 4],
                        [1, 5, 7], [1, 7, 3]])
        rng = np.random.default_rng(3)
        centres = rng.uniform(-.5, .5, (2000, 3))
        side = rng.integers(3, size=len(centres))
        centres[np.arange(len(centres)), side] = np.sign(centres[np.arange(len(centres)), side]) / 2
        leaf = np.array([[-1., -1., 0.], [1., -1., 0.], [0., 1., 1.]])
        leaves = centres[:, None] * self.SIZE + leaf * self.LEAF / 2
        points = np.vstack([corners * body_size, leaves.reshape(-1, 3)])
        tris = np.vstack([box, len(corners) + np.arange(3 * len(leaves)).reshape(-1, 3)])
        with tempfile.TemporaryDirectory() as directory:
            settings = card_settings(leaf_import(pathlib.Path(directory), points, tris, np.full((len(points), 2), .1)))
            src = load_source(settings)
        src.tri_o = np.r_[np.zeros(len(tris), int), 1]
        src.object_names = ['plant', 'wall']
        scene = NS(camera=NS(components={'camera': NS(near_z=.1)}), region=([-300.] * 3, [300.] * 3))
        rows = np.arange(len(tris))
        group = decide.CardGroup(0, .6, (decide.Instance('0', np.eye(3), np.zeros(3), False, 0.),), rows)
        kept = leaves[::400]
        grown = kept.mean(axis=1, keepdims=True) + 6 * (kept - kept.mean(axis=1, keepdims=True))
        shown = len(src.p) + np.arange(3 * len(kept)).reshape(-1, 3)
        same = np.zeros(len(kept), int)
        rest = NS(points=np.vstack([src.p, grown.reshape(-1, 3)]), shown=(shown, same, same, same + EXACT),
                  visible_rows=rows, drawn_elsewhere=np.array([], int))
        plan = NS(rest=rest, keep=np.ones(len(src.tri_v), bool), accepted=[], reports={})
        report = dict(probes=dict(region=scene.region), objects_kept=[0], object_coverage={0: 0.})
        inputs = NS(src=src, settings=settings, scene=scene, query=emit.source_query(src, settings))
        with patch.object(foliage, 'components', return_value=[group]), patch.object(foliage, 'training'), \
                patch.object(foliage, 'fits', return_value=[(group, None, report)]):
            changed = foliage.recover(inputs, plan, [None], self.fail)
        tris, materials, owners, hold = rest.shown
        self.assertEqual(changed, bool((hold == FREE).all()))
        return rest.points[tris], hold, src.p[src.tri_v[:len(box)]], grown

    def test_the_solid_body_replaces_a_few_huge_leaves(self):
        drawn, hold, body, _ = self.recovered(.9 * self.SIZE)
        self.assertEqual(len(drawn), len(body))
        self.assertTrue((hold == FREE).all())

    def test_a_body_deep_inside_the_leaves_grows_to_the_plants_size(self):
        drawn, _, body, _ = self.recovered(.75 * self.SIZE)
        self.assertEqual(len(drawn), len(body))
        self.assertGreater(np.ptp(drawn.reshape(-1, 3), axis=0).min(), .95 * self.SIZE)

    def test_a_largest_piece_that_hardly_shows_does_not_stand_for_the_plant(self):
        drawn, hold, _, leaves = self.recovered(.25 * self.SIZE)
        np.testing.assert_allclose(drawn, leaves)
        self.assertTrue((hold == EXACT).all())


class RingTest(unittest.TestCase):
    def test_a_view_that_shows_a_stray_pixel_has_no_say(self):
        side = probes.SELECT_SIZE
        shown = [(4 * probes.MIN_PIXELS, 0), (1, 1)]  # Pixels of the source and how far the card lies beside them, by view.

        def hits(which):
            view = iter(shown)

            def first_hits(origins, directions):
                count, shift = next(view)
                hit = np.zeros(side ** 2, bool)
                start = shift * count * which
                hit[start:start + count] = True
                return hit, np.ones(len(hit)), np.zeros(len(hit), int)
            return NS(first_hits=first_hits)

        def overlap(**options):
            return volume.score_views(NS(textures=[None]), NS(unit=None), None, hits(0), np.eye(2, 6) + np.eye(2, 6, 3), .5, 1.,
                                      targets=np.ones(1, bool), prediction=(NS(tri_m=np.ones(1, int)), hits(1)),
                                      **options)['iou']

        self.assertEqual(overlap(), .5)
        self.assertEqual(overlap(least=probes.MIN_PIXELS), 1.)

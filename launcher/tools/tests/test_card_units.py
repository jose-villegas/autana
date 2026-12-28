"""Unit contracts for card sampling, selection, page packing and camera filtering."""

from dataclasses import replace
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from asset.asset_pack import PackError, padded
from r3d import lcol_asset, mesh_asset, mesh_bundle, mesh_source, ray_query, reference_render
from r3d.cards import (CARD_COVERED_MIN, CARD_EPSILON, CARD_FLOOR_EPS2, CARD_MAX_SIDE, CARD_MASK_TEXELS, CARD_MIP_LEVELS,
                       CARD_RADIUS, CARD_SEE_THROUGH_MIN, CARD_SILHOUETTE_MIN, CARD_SLAB_DOUBLINGS, PROBE_WEIGHT_FLOOR,
                       choose, decide, emit)
from r3d.cards.choose import CANDIDATE_SEED_LIMIT, card_from, probe_weights, split_cards, VISIBILITY_MARGIN
from r3d.cards.pages import pack_pages, PAGE_SIDE
from r3d.objects.instances import Instance
from r3d.fit.copies import hidden_cards
from r3d.import_settings import load_geometry, SettingsError
from r3d.light import AlphaTest, triangle_alpha
from r3d.lit_mesh import bake_lit_mesh, build_lit_mesh, bundle_entries
from r3d.obj import Texture
from r3d.ray_query import RayQuery
from r3d.reference_render import camera_hidden, main
from r3d.texture import texture_asset as ltex, uv_transfer as luvs
from r3d.texture.texture_asset import mask_texture, MASK1_SIZE_LOG2_MIN, SIZE_LOG2_MAX
from r3d.views.probes import ProbeViews
from tests import r3d_env  # noqa: F401  (keeps Windows LLVM loaded until exit)
from tests.r3d_env import needs_llvm  # noqa: E402
from tests.test_cards import SEEDS, profitable_cards


# A probe 10 above the origin looking down -z, and a ray query in which nothing blocks.
PROBE_FACE = np.array([0., 0., 10., 0., 0., -1.])
CLEAR = NS(first_hits=lambda o, d: (np.zeros(len(o), bool), np.zeros(len(o)), np.zeros(len(o), int)))


def setUpModule():
    unittest.enterModuleContext(np.errstate(invalid='raise'))


def single_group(src):
    return decide.CardGroup(0, None, (Instance('0', np.eye(3), np.zeros(3), False, 0.),),
                            np.arange(len(src.tri_v)))


class SharedOwnerTests(unittest.TestCase):
    def setUp(self):
        self.source = NS(p=np.eye(3), tri_v=np.array([[0, 1, 2]]), tri_t=np.array([[0, 1, 2]]),
                         tri_m=np.array([0]), tri_o=np.array([0]), object_names=['leaf_object'],
                         names=['leaf'], textures=[None], materials={}, uv=np.zeros((3, 2)))

    @needs_llvm
    def test_rgba_samples_opaque_colour_too(self):
        texture = NS(levels=[np.tile([0.2, 0.3, 0.4, 1.0], (1, 1, 1))])
        source = self.source
        source.textures = [texture]
        alpha = AlphaTest(source, 0.5)
        np.testing.assert_allclose(alpha.rgba(np.array([0]), np.array([[1/3] * 3])), [[0.2, 0.3, 0.4, 1]])
        np.testing.assert_array_equal(alpha(np.array([0]), np.array([[1/3] * 3])), [True])

    def two_groups_made(self):
        """Card two groups of the source; returns the source query mock and the progress the stage guard saw."""
        source = self.source
        settings = NS(cards=NS(), alpha_keep=0.5, seed=0)
        views = NS(training=[], held_out=[], record={})
        def decide(src, options, rules, make, *, lost):
            return [make(single_group(src)), make(single_group(src))], {}
        with patch.object(emit, 'RayQuery') as query, patch.object(emit, 'material_views', return_value=(views, None)), \
                patch.object(emit, 'make_shape', return_value=(None, {})), \
                patch.object(emit, 'progressed') as progressed, \
                patch('r3d.cards.decide.carded', side_effect=decide):
            emit.carded(source, settings, None, {})
        return query, progressed

    def test_card_decision_builds_one_source_query(self):
        query, _ = self.two_groups_made()
        self.assertEqual(query.call_count, 1)

    def test_each_made_group_is_stage_progress(self):
        # A fitted scene makes card groups for hours; a bake stage's guard stops a stage that reports nothing.
        _, progressed = self.two_groups_made()
        self.assertEqual(progressed.call_count, 2)

    def test_material_views_use_the_scene_camera_region_and_near_plane(self):
        lens = NS(near_z=0.25)
        scene = NS(camera=NS(components={'camera': lens}), region=((-1., -1., -1.), (1., 1., 1.)))
        settings = NS(fit=NS(probes=None))
        with patch.object(emit.probes, 'select') as select:
            emit.material_views(self.source, 0, settings, scene, query=CLEAR)
        self.assertEqual(select.call_args.args[2:4], (scene.region, lens.near_z))

    @needs_llvm
    def test_camera_filter_combines_hidden_and_alpha(self):
        # Triangle 0 is hidden, triangle 1 is on a fully cut texel, triangle 2 is opaque.
        cut, opaque = (NS(levels=[np.full((1, 1, 4), alpha)]) for alpha in (0.0, 1.0))
        source = NS(p=np.eye(3), tri_v=np.zeros((3, 3), int) + [0, 1, 2], tri_t=np.zeros((3, 3), int) + [0, 1, 2],
                    tri_m=np.array([1, 0, 1]), names=['cut', 'opaque'], textures=[cut, opaque], uv=np.zeros((3, 2)),
                    camera_hidden=np.array([True, False, False]))
        source.alpha_test = AlphaTest(source, 0.5)
        keep = mesh_source.camera_filter(source)
        np.testing.assert_array_equal(keep(np.arange(3), np.zeros((3, 3))), [False, False, True])
        self.assertIsNone(mesh_source.camera_filter(NS()))


    def test_make_shape_reuses_samples_and_view_lens(self):
        source = self.source
        drawn = (np.eye(3), np.eye(3), np.ones(3), np.ones(3, bool), np.zeros(3, int))
        rng = np.random.default_rng(0)
        views = ProbeViews([], [], {'spacing': 40.}, face_lens=2.)
        with patch.object(emit, 'material_samples', return_value=(source, rng, drawn)) as sample, \
                patch.object(emit, 'card_batches', wraps=emit.card_batches) as choose, patch.object(emit, 'RayQuery'), \
                patch.object(emit, 'probe_weights', return_value=np.ones(3)) as weigh:
            emit.make_shape(source, single_group(source), NS(epsilon=1., area_cost=0.), 0, .5, views=views, query=None)
        sample.assert_called_once()
        for chosen, sampled in zip(choose.call_args.args[0], drawn):
            np.testing.assert_array_equal(chosen, sampled)
        self.assertIs(choose.call_args.args[1], rng, "the fit draws on from the samples' generator")
        self.assertEqual(weigh.call_args.args[3], views.face_lens)
        self.assertEqual(weigh.call_args.kwargs['near_floor'], PROBE_WEIGHT_FLOOR * views.record['spacing'])
        self.assertIs(choose.call_args.kwargs['weights'], weigh.return_value)

    def test_rejected_fit_prefers_objects_then_coverage(self):
        views = ProbeViews([], [], {'spacing': 1.})
        settings = NS(epsilon=CARD_EPSILON, area_cost=0.)
        first, best, last = ({'positions': np.eye(3), 'normals': np.eye(3)} for _ in range(3))
        for fits, best_step in (
                ([(first, .25), (best, .5), (last, .5), (last, .125)], 1),
                ([(None, .5), (first, .25), (best, .25), (last, .25)], 1)):
            reports = [(shape, dict(covered=covered, spill=0., object_coverage={0: float(shape is not None)},
                                    silhouette=None, ring_iou=None, cards=0,
                                    epsilon=settings.epsilon * 2 ** step))
                       for step, (shape, covered) in enumerate(fits)]
            with self.subTest(best_step=best_step), patch.object(emit, 'RayQuery'), \
                    patch.object(emit, 'bake_shape', side_effect=reports) as bake, \
                    patch.object(emit, 'crossed_cards', return_value=[]), \
                    patch.object(emit, 'score_views') as score:
                shape, report = emit.make_shape(self.source, single_group(self.source), settings, 0, .5, views=views, query=None)
                self.assertEqual(bake.call_count, CARD_SLAB_DOUBLINGS + 1)
                self.assertEqual(report['epsilon'], settings.epsilon * 2 ** best_step)
                self.assertIs(shape, fits[best_step][0])
                self.assertIs(report['probes'], views.record)
                self.assertIsNone(report['kind'])
                score.assert_not_called()
                self.assertNotIn('held_out', report)


    @needs_llvm
    def test_reference_sets_accept_materials_once(self):
        source = self.source
        job = NS(settings=NS(meshes=[], cards=NS(), alpha_keep=.5, simplify=None))
        inputs = NS(job=lambda: job, scene=lambda: NS(), samples=1, denoise=False)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(reference_render, 'load_source', return_value=source), \
                patch.object(reference_render, 'RayQuery'), patch.object(reference_render, 'path_light_for'), \
                patch.object(reference_render, 'read_poses', return_value=(1, 1, 1., .01, [[0.] * 6])), \
                patch.object(reference_render, 'render_poses', return_value=0) as render, \
                patch.object(emit, 'carded', return_value=([(0, dict(rule=dict(match=dict(material='leaf'))), {})], {})) as accepted:
            reference_render.render_sets(inputs, [('one', pathlib.Path(folder)/'one'),
                                                   ('two', pathlib.Path(folder)/'two')])
        accepted.assert_called_once()
        self.assertEqual(render.call_count, 2)
        self.assertIs(render.call_args_list[0].args[0], render.call_args_list[1].args[0])
        np.testing.assert_array_equal(source.camera_hidden, [True])


class CardContractTests(unittest.TestCase):
    def test_rects_align_even_for_odd_masks_and_keep_coarsest_mip(self):
        padding = 1 << (CARD_MIP_LEVELS - 1)
        masks = [np.ones((padding + k, 2 * padding + k), bool) for k in (1, 2, 3)]
        pages, rects = pack_pages(masks)
        for page, x, y, width, height in rects:
            self.assertEqual((x % padding, y % padding), (0, 0))
            mip = np.asarray(mask_texture(pages[page], CARD_MIP_LEVELS).levels[-1])
            row, col = y // padding, x // padding
            self.assertTrue(mip[row:row+height//padding, col:col+width//padding].all())
            bottom = row + padded(height, padding) // padding
            right = col + padded(width, padding) // padding
            self.assertFalse(mip[[row-1, bottom], col-1:right+1].any())
            self.assertFalse(mip[row:bottom, [col-1, right]].any())

    def test_page_refusals(self):
        for mask in (np.ones((0, 1), bool), np.ones((1, 0), bool), np.ones((PAGE_SIDE, 1), bool)):
            with self.subTest(shape=mask.shape), self.assertRaisesRegex(ValueError, 'does not fit'):
                pack_pages([mask])
        for levels in (0, SIZE_LOG2_MAX - MASK1_SIZE_LOG2_MIN + 2):
            with self.subTest(levels=levels), self.assertRaisesRegex(ValueError, 'mip count'):
                pack_pages([], levels)

    def test_second_mip_ranks_original_blocks_before_quantisation(self):
        block = 1 << (CARD_MIP_LEVELS - 1)
        side = block << MASK1_SIZE_LOG2_MIN
        bits = np.zeros((side, side), bool)
        # Both blocks win two places at level one. Only the second has more than half its area set.
        bits[:block//2, :block] = True
        bits[:block-1, block:2*block-1] = True
        last = np.asarray(mask_texture(bits, CARD_MIP_LEVELS).levels[-1])
        np.testing.assert_array_equal(np.argwhere(last), [[0, 1]])

    @needs_llvm
    def test_probe_weights_visibility_distance_lens_and_accumulation(self):
        points = np.array([[0., 0., 0.], [0., 0., -5.], [12., 0., 0.]])
        weights = probe_weights(points, [PROBE_FACE], CLEAR, 1.0, near_floor=0.)
        self.assertGreater(weights[0], 0)
        self.assertGreater(weights[0], weights[1])
        self.assertEqual(weights[2], 0)
        self.assertAlmostEqual(weights[weights > 0].mean(), 1)
        self.assertAlmostEqual(weights[0] / weights[1], (15/10)**2)
        self.assertGreater(probe_weights(points, [PROBE_FACE], CLEAR, 2.0, near_floor=0.)[2], 0)
        second = np.array([0., 0., -10., 0., 0., 1.])
        with patch.object(CLEAR, 'first_hits', wraps=CLEAR.first_hits) as trace:
            combined = probe_weights(points[:2], [PROBE_FACE, second], CLEAR, 1.0, near_floor=0.)
        trace.assert_called_once()
        self.assertLess(combined[0], combined[1])
        self.assertAlmostEqual(combined[0] / combined[1], (1/100 + 1/100) / (1/225 + 1/25))
        for z, visible in ((0.5, True), (2., False)):
            self.assertEqual(z < VISIBILITY_MARGIN, visible)
            wall = np.array([[-20., -20., z], [20., -20., z], [0., 20., z]])
            query = RayQuery(wall, np.array([[0, 1, 2]]), 'llvm_ad_rgb')
            weight = probe_weights(points[:1], [PROBE_FACE], query, 1.0, near_floor=0.)
            self.assertEqual(bool(weight[0]), visible)
        surface = RayQuery(np.array([[-20., -20., 0.], [20., -20., 0.], [0., 20., 0.]]),
                           np.array([[0, 1, 2]]), 'llvm_ad_rgb')
        self.assertGreater(probe_weights(points[:1], [PROBE_FACE], surface, 1.0, near_floor=0.)[0], 0)

    def test_probe_weight_floor_bounds_a_sample_close_to_the_probe(self):
        floor = 5.
        points = np.array([[0., 0., 9.9], [0., 0., 10. - floor], [0., 0., 10. - 2 * floor]])
        weights = probe_weights(points, [PROBE_FACE], CLEAR, 1.0, near_floor=floor)
        self.assertAlmostEqual(weights[0], weights[1], msg="nearer than the floor weighs as at the floor")
        self.assertAlmostEqual(weights[1] / weights[2], 4, msg="past the floor the weight still falls as 1/z^2")
        unbounded = probe_weights(points, [PROBE_FACE], CLEAR, 1.0, near_floor=0.)
        self.assertAlmostEqual(unbounded[0] / unbounded[1], (floor / .1) ** 2)

    def test_split_caps_a_huge_card_among_small_cards(self):
        sizes = [CARD_MAX_SIDE / 2, CARD_MASK_TEXELS / 16, CARD_MASK_TEXELS / 16]
        cards = [dict(lo=np.zeros(2), hi=np.array([side, side])) for side in sizes]
        pieces, splits = split_cards(cards)
        self.assertGreater(splits, 0)
        masks = [np.ones(tuple(np.maximum(2, np.rint((c['hi'] - c['lo']) / c['texel_size']).astype(int))), bool)
                 for c in pieces]
        pages, rects = pack_pages(masks)
        self.assertEqual(len(rects), len(pieces))
        self.assertTrue(pages)

    def test_split_leaves_cards_without_extent_whole_and_out_of_the_texel_size(self):
        point = dict(lo=np.zeros(2), hi=np.zeros(2))
        pieces, splits = split_cards([point, point])
        self.assertEqual((len(pieces), splits), (2, 0))
        self.assertIsNone(pieces[0]['texel_size'], "no card with extent measures no texel size")
        side = CARD_MASK_TEXELS / 4
        pieces, _ = split_cards([point, point, dict(lo=np.zeros(2), hi=np.array([side, side]))])
        self.assertTrue(all(piece['texel_size'] == side / CARD_MASK_TEXELS for piece in pieces))

    @needs_llvm
    def test_slab_doublings_keep_first_passing_half_depth(self):
        p = np.array([[-3., -3., -2.], [3., -3., -2.], [-3., 3., -2.], [3., 3., -2.]])
        t = np.array([[0, 1, 2], [2, 1, 3]])
        source = NS(p=p, tri_v=t, tri_t=t, tri_m=np.zeros(2, int), tri_o=np.zeros(2, int),
                    names=['leaf'], object_names=['leaf_object'], textures=[None], materials={}, uv=np.zeros((4, 2)))
        def plane(sampled, rng, *, epsilon, **kwargs):
            draws.append(rng.integers(CANDIDATE_SEED_LIMIT))
            yield [card_from(np.zeros(3), np.array([0., 0., 1.]), p * [1, 1, 0], epsilon)]
            sends.append(epsilon)
        views = ProbeViews([np.array([0, 0, 3, 0, 0, -1])], [], {'spacing': 1.})
        with patch.object(emit, 'card_batches', side_effect=plane) as choose, \
                patch.object(emit, 'silhouette_iou', return_value=CARD_SILHOUETTE_MIN), \
                patch.object(decide, 'CARD_SPILL_MAX', 1.), \
                patch.object(ray_query, 'VARIANT', 'llvm_ad_rgb'):
            query = emit.RayQuery(source.p, source.tri_v, hit_filter=AlphaTest(source, .5))
            for epsilon, passing_step in ((CARD_EPSILON, 0), (.5, 2), (1., 1)):
                choose.reset_mock()
                draws, sends = [], []
                shape, report = emit.make_shape(source, single_group(source), NS(epsilon=epsilon, area_cost=0.), 0, .5,
                                                views=views, query=query)
                self.assertIsNotNone(shape)
                self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
                self.assertEqual(report['epsilon'], epsilon * 2 ** passing_step)
                self.assertEqual(choose.call_count, passing_step + 1)
                self.assertEqual([call.kwargs['epsilon'] for call in choose.call_args_list],
                                 [epsilon * 2 ** step for step in range(passing_step + 1)])
                self.assertEqual([call.kwargs['radius'] for call in choose.call_args_list],
                                 [CARD_RADIUS * 2 ** step for step in range(passing_step + 1)])
                self.assertEqual(draws, [draws[0]] * (passing_step + 1))
                self.assertEqual(sends, [epsilon * 2 ** step for step in range(passing_step)])

    def test_card_batches_resume_with_new_samples_until_exhausted(self):
        sampled, planes = self.separated_planes()
        weights = np.ones(len(sampled[0]))
        with patch.object(choose, 'candidates', return_value=planes):
            batches = choose.card_batches(sampled, np.random.default_rng(0), weights=weights)
            expected_first = int(np.ceil(CARD_COVERED_MIN * len(planes)))
            cards = next(batches)
            self.assertEqual(len(cards), expected_first)
            for fraction_of_plane in (.5, .75):
                new = batches.send((expected_first + fraction_of_plane) / len(planes))
                self.assertEqual(len(new), 1)
                cards = cards + new
            with self.assertRaises(StopIteration):
                batches.send(1.)
        np.testing.assert_allclose([card['c'] for card in cards], [centre for centre, _ in planes])

    def leaf_planes(self):
        """separated_planes(), equal sample weights and a one-triangle leaf source to bake them from."""
        sampled, planes = self.separated_planes()
        source = NS(names=['leaf'], textures=[None], materials={}, tri_o=np.zeros(1, int),
                    tri_v=np.zeros((1, 3), int), object_names=['leaf_object'])
        return sampled, planes, np.ones(len(sampled[0])), source

    def test_bake_resumes_by_the_mask_shortfall_for_each_seed(self):
        sampled, planes, weights, source = self.leaf_planes()
        mask = np.ones((2, 2), bool)
        def bake_mask(card, query):
            return None if bake.call_count == 1 else (card, mask, np.ones((*mask.shape, 3)), mask)

        for seed in SEEDS:
            rng = np.random.default_rng(seed)
            candidates = [planes[i] for i in rng.permutation(len(planes))]
            batches = choose.card_batches(sampled, rng, weights=weights)
            tracked = MagicMock()
            tracked.__next__.side_effect = batches.__next__
            tracked.send.side_effect = batches.send
            with self.subTest(seed=seed), patch.object(choose, 'candidates', return_value=candidates), \
                    patch.object(emit, 'bake_card', side_effect=bake_mask) as bake:
                shape, report = emit.bake_shape(source, 0, np.array([0]), sampled, weights, tracked, None,
                                                CARD_EPSILON, owners=np.zeros(len(weights), int), measure_spill=lambda *_: 0.,
                                                measure_silhouettes=lambda _: (CARD_SILHOUETTE_MIN, None))
                self.assertIsNotNone(shape)
                self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
                self.assertGreater(report['candidates'], int(np.ceil(CARD_COVERED_MIN * len(planes))))
                tracked.send.assert_called_once()
                self.assertAlmostEqual(tracked.send.call_args.args[0], CARD_COVERED_MIN + 1 / len(planes))

    def test_a_capped_bake_stops_while_choosing_and_matches_the_whole_bake_below_its_cap(self):
        sampled, planes, weights, source = self.leaf_planes()
        # Masks that miss the silhouette keep the fit choosing until every plane is spent.
        # Each unit square splits into nine pieces.
        sampling = emit.CardSampling(.05, np.ones((1, 3)), max_side=.4)
        mask = np.ones((2, 2), bool)

        def bake_mask(card, *_args, **_options):
            return card, mask, np.ones((2, 2, 3)), mask

        def bake(cap):
            measured = MagicMock(return_value=(0., None))
            capped = None if cap is None else emit.CappedCards(None, sampling, cap)
            with patch.object(choose, 'candidates', return_value=planes), \
                    patch.object(emit, 'bake_card', side_effect=bake_mask):
                batches = choose.card_batches(sampled, np.random.default_rng(0), weights=weights,
                                              full=None if capped is None else capped.add)
                shape, report = emit.bake_shape(source, 0, np.array([0]), sampled, weights, batches, None, CARD_EPSILON,
                                                owners=np.zeros(len(weights), int), measure_silhouettes=measured,
                                                sampling=sampling, capped=capped)
            return shape, report, measured

        whole, whole_report, _ = bake(None)
        drawn = len(whole['tris'])
        shape, report, _ = bake(drawn)
        self.assertEqual(report, whole_report)
        for key in ('positions', 'tris', 'normals', 'albedo', 'vertex_uvs'):
            np.testing.assert_array_equal(shape[key], whole[key])
        self.assertEqual(shape['page_of_card'], whole['page_of_card'])
        step = len(emit.QUAD_TRIANGLES)
        for cap in (step, drawn - step):
            with self.subTest(cap=cap):
                shape, report, _ = bake(cap)
                self.assertIsNone(shape)
                self.assertEqual(report['triangles'], cap + step)
        _, report, measured = bake(step)
        measured.assert_not_called()
        self.assertLess(report['candidates'], whole_report['candidates'])

    def test_bake_resumes_when_material_passes_but_an_object_is_uncovered(self):
        sampled, planes = self.separated_planes()
        common, rare = 0, 1
        first = int(np.ceil(CARD_COVERED_MIN * len(planes)))
        owners = np.repeat([common] * first + [rare] * (len(planes) - first), len(emit.QUAD_CORNERS))
        source = NS(names=['leaf'], textures=[None], materials={}, tri_o=np.array([common, rare]),
                    tri_v=np.zeros((2, 3), int), object_names=['common', 'rare'])
        weights = np.ones(len(owners))
        mask = np.ones((2, 2), bool)
        with patch.object(choose, 'candidates', return_value=planes), \
                patch.object(emit, 'bake_card', side_effect=lambda card, _: (card, mask, np.ones((2, 2, 3)), mask)):
            batches = choose.card_batches(sampled, np.random.default_rng(0), weights=weights)
            _, report = emit.bake_shape(source, 0, np.arange(len(source.tri_o)), sampled, weights, batches, None,
                                        CARD_EPSILON, owners=owners, measure_spill=lambda *_: 0.,
                                        measure_silhouettes=lambda _: (CARD_SILHOUETTE_MIN, None))

        self.assertEqual(decide.covered_objects(report['object_coverage']), [common, rare])

    @needs_llvm
    def test_unit_card_bakes_an_edge_on_projection(self):
        x, y, z = np.eye(3)
        corners = (emit.QUAD_CORNERS - .5) * CARD_EPSILON
        edge_on = corners[:, :1] * x + corners[:, 1:] * y
        facing = corners[:, :1] * x + corners[:, 1:] * z
        positions = np.concatenate((edge_on, facing))
        faces = np.concatenate((emit.QUAD_TRIANGLES, emit.QUAD_TRIANGLES + len(edge_on)))
        owners = np.zeros(len(faces), int)
        source = NS(p=positions, tri_v=faces, tri_t=faces, tri_m=owners, tri_o=owners,
                    names=['slat'], textures=[None], materials={}, uv=np.zeros_like(positions[:, :2]))
        query = RayQuery(positions, faces, hit_filter=AlphaTest(source, .5))
        weights = np.ones(len(edge_on))
        texel_size = CARD_EPSILON / CARD_MASK_TEXELS
        for projection, points, span in (('line', edge_on, CARD_EPSILON), ('point', edge_on * y, texel_size)):
            with self.subTest(projection=projection):
                card = card_from(np.zeros(3), y, points, CARD_EPSILON)
                sampled = points, np.tile(z, (len(points), 1)), weights
                batches = (batch for batch in ([card],))

                shape, report = emit.bake_shape(source, 0, np.arange(len(faces)), sampled, weights, batches,
                                                query, CARD_EPSILON, owners=np.zeros(len(points), int),
                                                measure_spill=lambda *_: 0.,
                                                measure_silhouettes=lambda _: (CARD_SILHOUETTE_MIN, None),
                                                sampling=emit.CardSampling(texel_size, np.ones((len(faces), 3))))

                self.assertAlmostEqual(report['covered'], 1.)
                self.assertAlmostEqual(np.ptp(shape['positions'] @ x), span)
                self.assertAlmostEqual(np.ptp(shape['positions'] @ z), texel_size)

    def test_card_batches_stop_at_empty_weight_or_plane_limit(self):
        sampled, planes = self.separated_planes()
        with patch.object(choose, 'candidates', return_value=planes), patch.object(choose, 'CARD_LIMIT', 1):
            for surface, weights, count in (
                    (tuple(field[:0] for field in sampled), np.empty(0), 0),
                    (sampled, np.zeros(len(sampled[0])), 0),
                    (sampled, np.ones(len(sampled[0])), 1)):
                with self.subTest(samples=len(weights), count=count):
                    batches = choose.card_batches(surface, np.random.default_rng(0), weights=weights)
                    self.assertEqual(len(next(batches)), count)
                    with self.assertRaises(StopIteration):
                        batches.send(1.)

    def test_positive_scores_keep_selecting_through_the_target(self):
        sampled, planes = self.separated_planes()
        points, normals, area = sampled
        area *= CARD_FLOOR_EPS2 * CARD_EPSILON ** 2
        weights = np.ones(len(points))
        with patch.object(choose, 'candidates', return_value=planes):
            cards = next(choose.card_batches((points, normals, area), np.random.default_rng(0), weights=weights))
        self.assertEqual(len(cards), len(planes))

    @staticmethod
    def separated_planes():
        normal = np.array([0., 0., 1.])
        centres = np.outer(np.arange(6) * (2 * CARD_RADIUS), [0., 0., 1.])
        square = np.column_stack([emit.QUAD_CORNERS - .5, np.zeros(len(emit.QUAD_CORNERS))])
        points = (centres[:, None] + square).reshape(-1, 3)
        return (points, np.tile(normal, (len(points), 1)), np.ones(len(points))), [(c, normal) for c in centres]

    @needs_llvm
    def test_candidates_count_the_surface_alpha_cuts_not_mean_alpha_per_triangle(self):
        # A quad whose texture is cut in thin stripes: each triangle's mean alpha is at least keep_alpha,
        # so only the samples the alpha test cuts tell a tight-cut leaf from a hedge.
        p = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [1., 1., 0.]])
        t = np.array([[0, 1, 2], [2, 1, 3]])
        settings = NS(cards=NS(never=[], always=[]), meshes=[], thin=None, alpha_keep=.5, seed=1)
        for cut, candidate in ((.4, True), (.1, False)):
            rgba = np.ones((8, 64, 4))
            rgba[:, (np.arange(64) % 10) >= int(round(10 * (1 - cut))), 3] = 0.
            source = NS(p=p, tri_v=t, tri_t=t, tri_m=np.zeros(2, int), tri_o=np.zeros(2, int), names=['leaf'],
                        object_names=['leaf_object'], uv=p[:, :2], textures=[Texture.from_levels([rgba])])
            with self.subTest(cut=cut):
                means = triangle_alpha(source.uv, source.tri_t, source.textures[0])
                self.assertTrue((means >= settings.alpha_keep).all(), "every triangle is opaque on average")
                for rules in ({}, {0: dict(match=dict(material='leaf'))}):
                    found = decide.candidates(source, settings, rules)
                    self.assertEqual([group.material for group in found], [0] if candidate else [])
                    if candidate:
                        self.assertAlmostEqual(found[0].share, cut, delta=.1)

    @profitable_cards
    def test_candidate_exclusions_and_inclusive_thresholds(self):
        faces = np.array([[0, 1, 2]])
        source = NS(names=['leaf'], p=np.eye(3), uv=np.full((3, 2), 0.75), tri_v=faces, tri_t=faces,
                    tri_m=np.array([0]), tri_o=np.array([0]), object_names=['leaf_object'],
                    textures=[Texture.from_levels([np.array([[[1., 1., 1., 0.], [1., 1., 1., 1.]]])])])
        settings = NS(cards=NS(never=[], always=[]), meshes=[], thin=None, alpha_keep=.5, seed=1)
        with patch.object(decide, 'see_through_share', return_value=CARD_SEE_THROUGH_MIN):
            group, = decide.candidates(source, settings, {})
            self.assertEqual((group.material, group.share), (0, CARD_SEE_THROUGH_MIN))
            shape = dict(tris=emit.QUAD_TRIANGLES, labels=np.zeros(len(emit.QUAD_TRIANGLES), int),
                         rule=dict(match=dict(material='leaf')))
            report = dict(covered=CARD_COVERED_MIN, silhouette=CARD_SILHOUETTE_MIN, spill=0., objects_kept=[0])
            accepted, _ = decide.carded(source, settings, {}, lambda _: (shape, report))
            self.assertEqual(len(accepted), 1)
            settings.cards.never = ['leaf']
            self.assertEqual(decide.candidates(source, settings, {}), [])
            settings.cards.never = []
            settings.thin = NS(material='leaf', keep=.5)
            group, = decide.candidates(source, settings, {})
            self.assertEqual((group.material, group.share), (0, CARD_SEE_THROUGH_MIN))
        settings.thin = None
        settings.cards.always = ['leaf']
        accepted, report = decide.carded(source, settings, {}, lambda m: (None, {'covered': 1.}))
        self.assertEqual(accepted, [])
        self.assertFalse(report['leaf']['accepted'])
        with patch.object(emit, 'carded', return_value=(accepted, report)):
            self.assertFalse(camera_hidden(source, settings).any())

    def test_card_settings_refuse_invalid_types_but_allow_zero_cost(self):
        base = dict(alpha_keep=None)
        geometry = dict(alpha_mask=dict(keep_alpha=.5), cards=dict(area_cost=0))
        settings = NS(**base)
        load_geometry(geometry, settings)
        self.assertEqual(settings.cards.area_cost, 0)
        for values in (dict(epsilon='bad'), dict(never='leaf'), dict(always='leaf'),
                       dict(never=[0]), dict(always=[0])):
            with self.subTest(values=values), self.assertRaises(SettingsError):
                load_geometry(dict(geometry, cards=values), NS(**base))
        settings = NS(**base)
        load_geometry({}, settings)
        self.assertIsNone(settings.cards)

    def test_mitsuba_hide_cards_is_a_parser_error(self):
        with self.assertRaises(SystemExit) as error, patch('sys.stderr'):
            main(['missing.scene.toml', '--poses', 'poses.txt', '--out', 'out', '--hide-cards', '--backend', 'mitsuba'])
        self.assertEqual(error.exception.code, 2)

class CardFormatTests(unittest.TestCase):
    def setUp(self):
        self.ltex, self.luvs = ltex, luvs
        self.mesh = NS(pos=np.zeros((3, 3)), tris=np.array([[0, 1, 2]]), clusters=[(0, 3, 0, 1)])
        self.uvs = luvs.pack_luvs(luvs.card_luvs(self.mesh, np.zeros((3, 2)), [0]))
        self.texture = ltex.mask_texture(np.ones((4, 4), bool), 1)

    def test_partial_card_match_rejects_unknown_object(self):
        source = NS(names=['leaf'], object_names=['leaf_object'], tri_m=np.array([0]), tri_o=np.array([0]))
        match = dict(material='leaf', objects=['missing_leaf'])
        with self.assertRaisesRegex(ValueError, 'missing_leaf'):
            decide.replaced_triangles(source, [match])

    def test_bundle_requires_mesh_and_texture_siblings(self):
        entries = [(self.luvs.name_for_mesh('card'), self.luvs.TYPE, self.uvs)]
        with self.assertRaisesRegex(PackError, 'LUVS sibling has no LMSH'):
            mesh_bundle.decode(mesh_bundle.encode(entries, []))
        entries.append(('card', mesh_asset.TYPE, b''))
        with self.assertRaisesRegex(PackError, 'material has no LTEX'):
            mesh_bundle.decode(mesh_bundle.encode(entries, []))

    def test_rename_rest_carries_uvs_and_all_pages(self):
        entries = [('old', mesh_asset.TYPE, b'mesh'), (self.luvs.name_for_mesh('old'), self.luvs.TYPE, self.uvs)]
        entries += [(self.luvs.texture_name('old', page), self.ltex.TYPE, bytes([page])) for page in range(3)]
        renamed = mesh_bundle.rename_rest(entries, [], 'new')
        expected = ['new', self.luvs.name_for_mesh('new')] + [self.luvs.texture_name('new', page) for page in range(3)]
        self.assertEqual([row[0] for row in renamed], expected)
        self.assertEqual([row[2] for row in renamed], [row[2] for row in entries])

    def test_mask1_pack_refusals(self):
        cases = [replace(self.texture, format=-1), replace(self.texture, palette=[]),
                 replace(self.texture, levels=[])]
        cases.append(replace(self.texture, levels=self.texture.levels * 2))
        cases += [replace(self.texture, levels=[np.full((4, 4), 2)]),
                  replace(self.texture, levels=[np.ones((4, 3), int)])]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.ltex.pack_ltex(value)

    def test_mask1_decode_refusals(self):
        entry = self.ltex.pack_ltex(self.texture)
        fields = list(self.ltex.HEADER.unpack_from(entry))
        cases = []
        for field, value in ((0, self.ltex.VERSION+1), (1, -1 & 0xffff),
                             (2, self.ltex.MASK1_SIZE_LOG2_MIN-1), (3, 0), (3, 2),
                             (5, self.ltex.HEADER.size+1), (6, self.ltex.HEADER.size)):
            changed = fields.copy()
            changed[field] = value
            cases.append(self.ltex.HEADER.pack(*changed) + entry[self.ltex.HEADER.size:])
        zero = fields.copy()
        zero[3] = 0
        cases.append(self.ltex.HEADER.pack(*zero) + entry[self.ltex.HEADER.size:fields[6]])
        cases.extend([entry[:-1], entry+b'\0'])
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.ltex.decode(value)

    def test_card_uv_refusals(self):
        uv = np.zeros((3, 2))
        for coordinates, pages in ((uv[:-1], [0]), (uv, []), (uv, [-1]),
                                    (uv, [self.luvs.MATERIALS_MAX]),
                                    (uv + self.luvs.INT16.max + 1, [0]),
                                    (uv + self.luvs.INT16.min - 1, [0])):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                self.luvs.card_luvs(self.mesh, coordinates, pages)

    def test_card_triangle_cannot_span_pages(self):
        p = np.array([[0., 0., 0.], [2., 0., 0.], [0., 2., 0.]])
        with self.assertRaisesRegex(ValueError, 'a card triangle spans texture pages'):
            bake_lit_mesh(p, np.ones((3, 3)), np.array([[0, 1, 2]]), np.ones(1),
                          vertex_uvs=np.zeros((3, 2)), vertex_pages=np.array([0, 1, 0]))

    def test_fit_reads_hidden_cards_without_card_bake(self):
        entries = [('card', mesh_asset.TYPE, b''),
                   (self.luvs.name_for_mesh('card'), self.luvs.TYPE, self.uvs),
                   (self.luvs.texture_name('card', 0), self.ltex.TYPE, self.ltex.pack_ltex(self.texture))]
        row = dict(name='copy', mesh='card', colour_set=0, matrix=np.eye(3).tolist(), position=[0., 0., 0.],
                   owner='mesh', first='leaf_object', source='leaf_object', match=dict(material='leaf'))
        p = np.array([[0., 0., 0.], [2., 0., 0.], [0., 2., 0.]])
        mesh = build_lit_mesh(p, np.full((3, 3), 128), np.array([[0, 1, 2]]), np.ones(1), colourless=True)
        entries[0:1] = bundle_entries('card', mesh)
        entries += bundle_entries('rest', build_lit_mesh(p, np.full((3, 3), 128),
                                                       np.array([[0, 1, 2]]), np.ones(1)))
        entries.append((lcol_asset.name_for_mesh('card'), lcol_asset.TYPE,
                        lcol_asset.encode(lcol_asset.RGB888, len(mesh.pos), 0, [bytes(len(mesh.pos)*3)])))
        with tempfile.TemporaryDirectory() as folder:
            bundle = pathlib.Path(folder) / 'start.bundle'
            bundle.write_bytes(mesh_bundle.encode(entries, [row]))
            with patch.object(emit, 'carded', side_effect=AssertionError('unexpected bake')):
                matches = hidden_cards(*mesh_bundle.decode(bundle.read_bytes()))
                self.assertEqual(matches, (row['match'],))
                from r3d.appearance_simplify import start_mesh
                with patch.object(pathlib.Path, 'read_bytes', autospec=True,
                                  side_effect=pathlib.Path.read_bytes) as read:
                    fitted = start_mesh(bundle)
                read.assert_called_once_with(bundle)
                self.assertEqual(fitted.hidden_cards, matches)
                from r3d.fit import stage
                recipe = NS(steps=1, budget=1, batch=1, laplacian=0., normal_weight=0.,
                            surface_weight=1., surface_margin=0.)
                job = NS(asset_name='rest', object=NS(name='rest'),
                         settings=NS(fit=NS(probes=None, budget=None)),
                         renderer=NS(variant=NS(name='rest', triangles=1), fit=recipe))
                def fit_main(command):
                    at = command.index('--hidden-cards')
                    self.assertEqual(json.loads(command[at + 1]), list(matches))
                    rest = pathlib.Path(command[command.index('--start') + 1])
                    rest_entries, rest_rows = mesh_bundle.decode(rest.read_bytes())
                    # The start holds the rest alone: its copies stay in the bundle, its cards in --hidden-cards.
                    self.assertEqual((rest_rows, {name for name, _, _ in rest_entries} & {'card'}), ([], set()))
                    raise InterruptedError('checked stage inputs')
                with patch('r3d.appearance_simplify.main', side_effect=fit_main), \
                        self.assertRaisesRegex(InterruptedError, 'checked stage inputs'):
                    stage.fit('scene', None, job,
                              pathlib.Path(folder), start=bundle)
                source = NS(names=['leaf', 'wall'], tri_m=np.array([0, 1]))
                np.testing.assert_array_equal(camera_hidden(source, NS(), hidden_cards=matches), [True, False])

                row['match']['objects'] = ['second_leaf']
                bundle.write_bytes(mesh_bundle.encode(entries, [row]))
                self.assertEqual(start_mesh(bundle).hidden_cards, (row['match'],))
                source.tri_m = np.array([0, 0, 1])
                source.tri_o = np.array([0, 1, 1])
                source.object_names = ['first_leaf', 'second_leaf']
                partial = hidden_cards(*mesh_bundle.decode(bundle.read_bytes()))
                np.testing.assert_array_equal(camera_hidden(source, NS(), hidden_cards=partial), [False, True, False])

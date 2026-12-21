"""Synthetic billboard selection, alpha baking and MASK1/LUVS emission."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards import CARD_EPSILON, CANDIDATE_MIN_SAMPLES, SAMPLES_PER_TRIANGLE
from r3d.cards.choose import card_batches, card_from, probe_weights, samples, split_cards
from r3d.views.probes import FACE_LENS
from r3d.cards.bake import bake_card, corner_colours
from r3d import mesh_bundle, mesh_import, shade
from r3d.lit_mesh import read_bundle_mesh
from r3d.texture import texture_asset, uv_transfer
from r3d.cards import CARD_MASK_TEXELS
from r3d.obj import Texture
from r3d.mesh_source import with_triangles
from r3d.objects.allocate import SPLIT_RATE
from r3d.light import AlphaTest, light, to_srgb8
from r3d.ray_query import RayQuery
from tests import soup
from tests.r3d_env import needs_llvm  # noqa: E402

# Fit, placement and reporting fixtures can require a card even when their source is a single quad.
profitable_cards = patch('r3d.cards.decide.price_cards', new=lambda src, accepted, units, returned, fidelity: accepted)

SIDE = CARD_EPSILON * 12
SEEDS = range(3)
SUBDIVISIONS = int(np.ceil(np.sqrt(CANDIDATE_MIN_SAMPLES)))
NORMAL_TOLERANCE = 0.02
SILHOUETTE_IOU_MIN = 0.90
CHECKER_TEXELS = CARD_MASK_TEXELS
CHECKER_BLOCK = CHECKER_TEXELS // 2
MIN_REFERENCE_LIGHT = 0.9
# Minimum horizontal component of a dome card normal for a near-vertical plane.
DOME_VERTICAL_NORMAL = 0.9
# Minimum overlap in the eye-level validation view of the dome.
DOME_SIDE_IOU = 0.25
# Ring threshold that separates the dome fits from its crossed silhouettes.
DOME_RING_IOU_MIN = 0.55
# Dome radius in source units.
DOME_RADIUS = 16.
# Leaf width as a multiple of the half-equator spacing.
DOME_LEAF_WIDTH = 2.2
# Leaf count along the dome's equator.
DOME_LEAVES_AROUND = 24
# Number of latitude bands between equator and apex.
DOME_BANDS = 5


def unsimplified(p, rgb, t, m, *_args, allocation, **_options):
    """simplify that keeps every triangle and reports each object's count, as simplify does."""
    objects, counts = np.unique(allocation.tri_o, return_counts=True)
    allocation.report['object_triangles'] = dict(zip(objects.tolist(), counts.tolist()))
    return p, rgb, t, m


def quads(crossed=False):
    x, y = np.meshgrid(np.linspace(-SIDE / 2, SIDE / 2, SUBDIVISIONS + 1),
                       np.linspace(-SIDE / 2, SIDE / 2, SUBDIVISIONS + 1))
    p = np.column_stack([x.ravel(), y.ravel(), np.zeros(x.size)])
    ids = np.arange(len(p)).reshape(x.shape)
    low = ids[:-1, :-1].ravel()
    right, up = low + 1, low + SUBDIVISIONS + 1
    t = np.concatenate([np.column_stack([low, right, up]), np.column_stack([up, right, up + 1])])
    if crossed:
        t = np.concatenate([t, t + len(p)])
        p = np.concatenate([p, p[:, [2, 1, 0]]])
    return p, t


def first_batch(p, t, **options):
    from r3d.ray_query import RayQuery
    from r3d.views.probes import cube_poses
    views = options.pop('views', cube_poses([[0, 0, SIDE], [SIDE, 0, 0], [-SIDE, 0, 0]]))
    rng = np.random.default_rng(options.pop('seed', 0))
    sub = with_triangles(SimpleNamespace(p=p, textures=[options.pop('texture', None)]), t,
                         options.pop('tri_uv', t), np.zeros(len(t), int),
                         uv=options.pop('uv', p[:, :2] / SIDE + 0.5))
    sampled = samples(sub, rng, options.pop('keep_alpha', 0.5))
    weights = probe_weights(sampled[0], views, RayQuery(p, t), FACE_LENS, near_floor=0.)
    return split_cards(next(card_batches(sampled, rng, weights=weights, **options)))[0]


def card_settings(path):
    from r3d.import_settings import load_import_settings
    settings = load_import_settings(path)
    settings.fit.probes = SimpleNamespace(spacing=SIDE / 2, face=None)
    return settings


def leaf_import(root, p, t, uv=None):
    """A checkered leaf quad grid replaced by cards and one solid triangle above it, as an import in `root`."""
    from PIL import Image
    checker = np.zeros((CHECKER_TEXELS, CHECKER_TEXELS, 4), dtype=np.uint8)
    checker[..., :3] = [64, 128, 192]
    checker[..., 3] = ((np.indices(checker.shape[:2]) // CHECKER_BLOCK).sum(axis=0) % 2) * 255
    Image.fromarray(checker).save(root / 'leaf.png')
    (root / 'source.mtl').write_text('newmtl leaf\nKd 1 1 1\nmap_Kd leaf.png\nnewmtl solid\nKd 1 1 1\n')
    lines = ['mtllib source.mtl'] + ['v ' + ' '.join(map(str, row)) for row in p]
    lines += ['vt ' + ' '.join(map(str, row)) for row in (p[:, :2] / SIDE + 0.5 if uv is None else uv)]
    lines += ['o leaf_object', 'usemtl leaf']
    lines += ['f ' + ' '.join(f'{i + 1}/{i + 1}' for i in tri) for tri in t]
    lines += ['o solid_object', 'usemtl solid', f'v 0 0 {SIDE}', f'v {SIDE} 0 {SIDE}',
              f'v 0 {SIDE} {SIDE}', 'f ' + ' '.join(str(len(p) + i) for i in (1, 2, 3))]
    (root / 'source.obj').write_text('\n'.join(lines))
    settings_path = root / 'mesh.import.toml'
    settings_path.write_text('[source]\npath = "source.obj"\ncredit = "synthetic"\n'
        '[output]\nname = "mesh"\n[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n')
    return settings_path


def two_object_source():
    """Objects a and b, each with a leaf and a wall triangle."""
    return SimpleNamespace(names=['leaf', 'wall'], object_names=['a', 'b'],
                           tri_m=np.array([0, 1, 0, 1]), tri_o=np.array([0, 0, 1, 1]))


class CardTests(unittest.TestCase):
    def test_principal_frame_uses_area_weights(self):
        from r3d.geometry import principal_frame

        centres = SIDE * np.array([[0., 0., 0.], [2., 0., 0.], [0., 3., 0.], [0., 0., 1.]])
        areas = np.full(len(centres), SIDE ** 2)
        for weighted, unweighted in zip(principal_frame(centres, areas), principal_frame(centres)):
            np.testing.assert_array_equal(weighted, unweighted)

        areas[0] *= len(centres)
        centre, axes, local = principal_frame(centres, areas)
        np.testing.assert_allclose(centre, centres.sum(axis=0) / (2 * len(centres) - 1))
        np.testing.assert_allclose(local @ axes.T + centre, centres, atol=SIDE * NORMAL_TOLERANCE)

    def import_fixture(self, *geometry):
        from r3d.import_settings import load_import_settings
        from r3d.mesh_source import load_source
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = card_settings(leaf_import(pathlib.Path(directory.name), *(geometry or quads())))
        return settings, load_source(settings)

    def fit_fixture(self, settings, src, training=None, *, views=None, query=None):
        from r3d.cards import decide
        from r3d.cards.emit import make_shape

        if query is None:
            query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        if views is None:
            views = SimpleNamespace(training=training, held_out=[], face_lens=FACE_LENS,
                                    record={'spacing': SIDE / 2})

        def make(group):
            return make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                              views=views, query=query)
        return decide.carded(src, settings, {}, make)

    def fit_canopy(self, leaves_across, seed):
        from scipy.spatial.transform import Rotation
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES

        leaf_side = 3 * CARD_EPSILON
        leaf_count = 2 * leaves_across ** 2
        radius = leaf_side * leaves_across / 2
        corners = np.column_stack([(QUAD_CORNERS - 0.5) * leaf_side, np.zeros(len(QUAD_CORNERS))])
        uv = np.tile(QUAD_CORNERS, (leaf_count, 1))
        tris = (QUAD_TRIANGLES + (np.arange(leaf_count) * len(corners))[:, None, None]).reshape(-1, 3)
        horizontal = np.eye(3)[[0, 2]]
        directions = np.concatenate([horizontal, -horizontal])
        training = np.column_stack([directions * 2 * radius, -directions])
        rng = np.random.default_rng(seed)
        rotation = Rotation.random(leaf_count, random_state=rng).as_matrix()
        centres = rotation[:, :, 2] * (radius * np.cbrt(rng.random(leaf_count)))[:, None]
        orientation = Rotation.random(leaf_count, random_state=rng).as_matrix()
        points = corners @ orientation.transpose(0, 2, 1) + centres[:, None, :]
        settings, src = self.import_fixture(points.reshape(-1, 3), tris, uv)
        settings.seed = seed
        return self.fit_fixture(settings, src, training)

    @needs_llvm
    def test_volumetric_cutout_canopy_passes_coverage(self):
        from r3d.cards import CARD_COVERED_MIN, CARD_SILHOUETTE_MIN, decide

        passed = 0
        for seed in SEEDS:
            with self.subTest(seed=seed), patch.object(decide, 'CARD_SPILL_MAX', 1.):
                accepted, reports = self.fit_canopy(leaves_across=8, seed=seed)
                self.assertGreaterEqual(reports['leaf']['covered'], CARD_COVERED_MIN)
                self.assertEqual(bool(accepted), reports['leaf']['silhouette'] >= CARD_SILHOUETTE_MIN)
                passed += bool(accepted)
        self.assertGreater(passed, 0)

    def dome_fixture(self, *, ring=False):
        from r3d.cards import emit
        from r3d.views.probes import ProbeViews

        radius = DOME_RADIUS
        corners = (emit.QUAD_CORNERS - .5) * (DOME_LEAF_WIDTH * np.pi * radius / DOME_LEAVES_AROUND)
        points = []
        for band in range(DOME_BANDS):
            latitude = (band + .5) / DOME_BANDS * np.pi / 2
            for azimuth in np.linspace(0., 2 * np.pi, DOME_LEAVES_AROUND, endpoint=False):
                radial = np.array([np.cos(azimuth), 0., np.sin(azimuth)])
                up = np.array([0., 1., 0.])
                normal = np.cos(latitude) * radial + np.sin(latitude) * up
                tangent = np.cross(up, radial)
                points.append(radius * normal + corners @ np.stack([tangent, np.cross(normal, tangent)]))
        offsets = np.arange(len(points)) * len(emit.QUAD_CORNERS)
        tris = (emit.QUAD_TRIANGLES + offsets[:, None, None]).reshape(-1, 3)
        settings, src = self.import_fixture(np.concatenate(points), tris, np.tile(emit.QUAD_CORNERS, (len(points), 1)))
        query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        top = [0., 2 * radius, -radius / 2, 0., -1., .25]
        side = [5 * radius, radius / 2, 0., -1., 0., 0.]
        held_out = [5 * radius, radius / 2, radius / 4, -1., 0., -.05]
        views = ProbeViews([top] if ring else [top, side], [held_out], {'spacing': radius}, face_lens=FACE_LENS)
        if ring:
            views.record['camera_floor'] = 0.
        return settings, src, views, query

    @needs_llvm
    def test_dome_cards_retain_the_eye_level_silhouette(self):
        from r3d.cards import CARD_COVERED_MIN

        settings, src, views, query = self.dome_fixture()
        for seed in SEEDS:
            with self.subTest(seed=seed):
                settings.seed = seed
                accepted, reports = self.fit_fixture(settings, src, views=views, query=query)
                report = reports['leaf']
                self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
                self.assertTrue(accepted, report)
                normals = accepted[0][1]['normals']
                horizontal = np.linalg.norm(normals[:, [0, 2]], axis=1).max()
                side_iou = report['held_out']['iou']
                self.assertGreaterEqual(side_iou, DOME_SIDE_IOU, (horizontal, side_iou, report))
                self.assertGreaterEqual(horizontal, DOME_VERTICAL_NORMAL, report)

    @needs_llvm
    def test_camera_floor_ring_can_reject_a_fit_that_passes_training(self):
        from r3d.cards import CARD_COVERED_MIN, CARD_SILHOUETTE_MIN, decide

        settings, src, views, query = self.dome_fixture(ring=True)
        perfect_iou = 1.
        for seed in SEEDS:
            with self.subTest(seed=seed), patch.object(decide, 'CARD_RING_SILHOUETTE_MIN', perfect_iou):
                settings.seed = seed
                accepted, reports = self.fit_fixture(settings, src, views=views, query=query)
                report = reports['leaf']
                self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
                self.assertGreaterEqual(report['silhouette'], CARD_SILHOUETTE_MIN)
                self.assertLess(report['ring_iou'], perfect_iou)
                self.assertFalse(accepted, report)
                self.assertNotIn('held_out', report)

    def test_crossed_cards_follow_horizontal_spread_and_span_depth(self):
        from r3d.cards.volume import crossed_cards

        points = np.array([[6., 1., 0.], [-6., 1., 0.], [0., 8., 2.], [0., 0., -2.]])
        area = np.array([2., 2., 1., 1.])
        centre = np.average(points, axis=0, weights=area)
        cards = crossed_cards(points, area, points)
        normals = np.array([card['n'] for card in cards])
        vertical = normals[:-1]
        np.testing.assert_allclose(vertical[:, 1], 0.)
        np.testing.assert_allclose(np.abs(vertical[0]), [1., 0., 0.])
        np.testing.assert_allclose(np.abs(vertical @ vertical.T)[np.triu_indices(len(vertical), 1)],
                                   np.cos(np.pi / len(vertical)))
        np.testing.assert_allclose(normals[-1], [0., 1., 0.])
        for card in cards:
            self.assertAlmostEqual((centre - card['c']) @ card['n'], 0.)
            offset = points - card['c']
            depth = offset @ card['n']
            self.assertLessEqual(card['depth'][0], depth.min())
            self.assertGreaterEqual(card['depth'][1], depth.max())
            np.testing.assert_allclose(card['lo'], [min(offset @ card['a']), min(offset @ card['b'])])
            np.testing.assert_allclose(card['hi'], [max(offset @ card['a']), max(offset @ card['b'])])

    @needs_llvm
    def test_dome_uses_crossed_cards_when_fit_fails_the_ring(self):
        from r3d.cards import decide, emit

        settings, src, views, query = self.dome_fixture(ring=True)
        for seed in SEEDS:
            with self.subTest(seed=seed), patch.object(decide, 'CARD_RING_SILHOUETTE_MIN', DOME_RING_IOU_MIN):
                settings.seed = seed
                accepted, reports = self.fit_fixture(settings, src, views=views, query=query)
                report = reports['leaf']
                self.assertTrue(accepted, report)
                self.assertEqual(report['kind'], 'crossed')
                self.assertGreaterEqual(report['ring_iou'], DOME_RING_IOU_MIN)
                normals = accepted[0][1]['normals'][::len(emit.QUAD_CORNERS)]
                horizontal = np.linalg.norm(normals[:, [0, 2]], axis=1)
                self.assertEqual(np.count_nonzero(horizontal >= DOME_VERTICAL_NORMAL), 3)
                self.assertEqual(np.count_nonzero(horizontal < NORMAL_TOLERANCE), 1)

    @needs_llvm
    def test_small_cutout_bed_is_accepted(self):
        from r3d.cards import CARD_COVERED_MIN, CARD_FLOOR_EPS2

        points, tris = quads()
        uv = points[:, :2] / SIDE + 0.5
        # Even full projected area is only a quarter of the score floor.
        side = np.sqrt(CARD_FLOOR_EPS2) * CARD_EPSILON / 2
        training = [[0, 0, SIDE, 0, 0, -1]]
        settings, src = self.import_fixture(points * (side / SIDE), tris, uv)
        for seed in SEEDS:
            with self.subTest(seed=seed):
                settings.seed = seed
                accepted, reports = self.fit_fixture(settings, src, training)
                self.assertGreaterEqual(reports['leaf']['covered'], CARD_COVERED_MIN)
                self.assertTrue(accepted)

    @needs_llvm
    def test_disjoint_leaf_stays_in_rest(self):
        from r3d.cards import decide, emit
        from r3d.import_settings import albedo_jobs

        settings, src = self.import_fixture()
        leaf = src.tri_m == src.names.index('leaf')
        t, uv = src.tri_v[leaf] + len(src.p), src.tri_t[leaf] + len(src.uv)
        far = len(src.object_names)
        src.object_names = [*src.object_names, 'off_plane']
        src.tri_v = np.concatenate([src.tri_v, t])
        src.tri_t = np.concatenate([src.tri_t, uv])
        src.tri_m = np.concatenate([src.tri_m, src.tri_m[leaf]])
        src.tri_o = np.concatenate([src.tri_o, np.full(len(t), far)])
        original_materials, original_objects = src.tri_m, src.tri_o
        src.p = np.concatenate([src.p, src.p + [8 * SIDE, 0, 0]])
        src.uv = np.concatenate([src.uv, src.uv])
        views = SimpleNamespace(training=[[0, 0, SIDE, 0, 0, -1]], held_out=[], face_lens=FACE_LENS,
                                record={'spacing': SIDE / 2})
        with patch.object(mesh_import, 'load_source', return_value=src), \
                patch.object(emit, 'material_views', return_value=(views, None)):
            job = albedo_jobs(settings)[0]
            geometry = mesh_import.bake_geometry(job, None, carve=True)
        self.assertIn(far, geometry.src.tri_o, 'the off-plane leaf must retain rest geometry')
        self.assertIn(src.names.index('leaf'), geometry.tri_mat)
        self.assertEqual(len(geometry.shapes), 1)
        self.assertEqual(geometry.shapes[0]['name'], 'leaf')
        self.assertFalse(np.any(geometry.src.tri_o == src.object_names.index('leaf_object')))
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            mesh_import.write_baked(job, None, root, job.asset_name, geometry)
            _, copies = mesh_bundle.decode(mesh_bundle.start_file(job, root).read_bytes())
        self.assertEqual(copies[0]['match'], dict(material='leaf', objects=['leaf_object']))
        reordered = SimpleNamespace(names=src.names, tri_m=original_materials,
                                    object_names=src.object_names[::-1], tri_o=far - original_objects)
        expected = ((original_materials == src.names.index('leaf')) &
                    (original_objects == src.object_names.index('leaf_object')))
        np.testing.assert_array_equal(decide.replaced_triangles(reordered, [copies[0]['match']]), expected)

    @needs_llvm
    def test_sparse_canopy_rejects_spilling_depth(self):
        from r3d.cards import CARD_COVERED_MIN, CARD_SPILL_MAX, emit

        p, t = quads()
        gap = 3 * CARD_EPSILON
        uv = np.tile(p[:, :2] / SIDE + .5, (2, 1))
        settings, src = self.import_fixture(np.concatenate([p, p + [0, 0, gap]]),
                                            np.concatenate([t, t + len(p)]), uv)
        middle = np.array([0., 0., gap / 2])
        training = [[2 * SIDE, 0, middle[2], -1, 0, 0]]
        card = card_from(middle, np.array([0., 0., 1.]), p, CARD_EPSILON)

        def depth_batches(*args, epsilon, **kwargs):
            yield [dict(card, depth=(-epsilon, epsilon))]

        with patch.object(emit, 'card_batches', side_effect=depth_batches):
            accepted, reports = self.fit_fixture(settings, src, training)
        thick = 2 * CARD_EPSILON
        self.assertFalse(accepted and reports['leaf']['epsilon'] >= thick,
                         'a thick mask seen edge-on to its source must fail the spill gate')
        self.assertGreaterEqual(reports['leaf']['covered'], CARD_COVERED_MIN)
        self.assertGreater(reports['leaf']['spill'], CARD_SPILL_MAX)

    @needs_llvm
    def test_planar_leaf_preserves_positive_score_fit(self):
        from r3d.cards import CARD_SPILL_MAX, choose

        settings, src = self.import_fixture()
        training = [[0, 0, SIDE, 0, 0, -1]]
        score_of = choose.score_of

        def positive_scores(*args):
            score, has_weight = score_of(*args)
            return (score if score > 0 else -np.inf), has_weight

        for seed in SEEDS:
            with self.subTest(seed=seed):
                settings.seed = seed
                accepted, reports = self.fit_fixture(settings, src, training)
                with patch.object(choose, 'score_of', positive_scores):
                    reference, reference_reports = self.fit_fixture(settings, src, training)
                self.assertEqual(reports, reference_reports)
                self.assertEqual(len(accepted), 1)
                self.assertEqual(len(reference), 1)
                self.assertEqual(reports['leaf']['epsilon'], settings.cards.epsilon)
                self.assertIn('spill', reports['leaf'])
                self.assertLessEqual(reports['leaf']['spill'], CARD_SPILL_MAX)
                for key in ('positions', 'tris', 'normals', 'albedo', 'vertex_uvs'):
                    np.testing.assert_array_equal(accepted[0][1][key], reference[0][1][key])

    @needs_llvm
    def test_card_lighting_uses_material_sidedness(self):
        from r3d.cards.decide import candidates
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.import_settings import albedo_jobs, load_bake

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        points = np.column_stack([(QUAD_CORNERS - 0.5) * SIDE, np.zeros(len(QUAD_CORNERS))])
        settings = card_settings(leaf_import(pathlib.Path(directory.name), points, QUAD_TRIANGLES))
        settings.cards.always = ['leaf']
        group, = candidates(mesh_import.load_source(settings), settings, {})
        material = group.material
        normals = np.tile([0., 0., 1.], (len(points), 1))
        albedo = np.ones_like(points)
        scene = SimpleNamespace(lights=[soup.sun(direction=(0., 0., -1.))], tonemap_white=1.,
                                indirect=SimpleNamespace(intensity=1.))
        job = albedo_jobs(settings)[0]
        job.bake = load_bake(dict(ray_offset=0.001, colour_merge_step=1))

        for double_sided in (False, True):
            with self.subTest(double_sided=double_sided):
                settings.double_sided = ('leaf',) if double_sided else ()
                shape = dict(positions=points, normals=normals, albedo=albedo, tris=QUAD_TRIANGLES,
                             labels=np.full(len(QUAD_TRIANGLES), material), rule=dict(match=dict(material='leaf')))
                accepted = [(group, shape, dict(triangles=len(QUAD_TRIANGLES), drawn=len(QUAD_TRIANGLES)))]
                with patch.object(mesh_import.card_emit, 'carded', return_value=(accepted, {})):
                    geometry = mesh_import.bake_geometry(job, scene)
                _, colours, _, _ = geometry.shapes[0]['copies'][0][1]
                front, back = np.split(colours, 2, axis=1)

                if double_sided:
                    radiance = light(points, normals, np.ones(len(points), bool), geometry.intersector,
                                     scene.lights, job.bake.ray_offset)
                    reference = to_srgb8(albedo * radiance, scene.tonemap_white).max(axis=1)
                    self.assertGreater(reference.min(), 0)
                    self.assertGreaterEqual((front.max(axis=1) / reference).min(), MIN_REFERENCE_LIGHT)
                    np.testing.assert_array_equal(front, back)
                else:
                    self.assertTrue(np.all(front.max(axis=1) < back.max(axis=1)))

    @needs_llvm
    def test_alpha_mask_alone_cards_leaf(self):
        from r3d.import_settings import albedo_jobs
        settings, src = self.import_fixture()
        for seed in SEEDS:
            settings.seed = seed
            geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
            report = geometry.mesh_report['cards']
            self.assertEqual(set(report), {'leaf'})
            self.assertTrue(report['leaf']['accepted'])
            self.assertEqual([shape['name'] for shape in geometry.shapes], ['leaf'])
            self.assertNotIn(src.names.index('leaf'), geometry.tri_mat)
        leaf = src.tri_m == src.names.index('leaf')
        other = len(src.names)
        src.names.append('other_leaf')
        src.textures.append(src.textures[src.names.index('leaf')])
        src.tri_v = np.concatenate([src.tri_v, src.tri_v[leaf] + len(src.p)])
        src.tri_t = np.concatenate([src.tri_t, src.tri_t[leaf] + len(src.uv)])
        src.p = np.concatenate([src.p, src.p + [SIDE * 2, 0, 0]])
        src.uv = np.concatenate([src.uv, src.uv])
        src.tri_m = np.concatenate([src.tri_m, np.full(leaf.sum(), other)])
        src.tri_o = np.concatenate([src.tri_o, src.tri_o[leaf]])
        with patch.object(mesh_import, 'load_source', return_value=src):
            geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
        self.assertEqual(set(geometry.mesh_report['cards']), {'leaf', 'other_leaf'})
        self.assertEqual({shape['name'] for shape in geometry.shapes}, {'leaf', 'other_leaf'})
        self.assertEqual(geometry.mesh_report['scene_total'],
                         len(geometry.tris) + sum(report['triangles'] for report in geometry.mesh_report['cards'].values()))

    @needs_llvm
    def test_fringe_box_is_not_a_candidate(self):
        from r3d.cards.decide import candidates
        settings, src = self.import_fixture()
        box = soup.box([SIDE] * 3)
        src.p, src.tri_v = box.vertices, box.faces
        src.tri_t = np.tile(np.arange(3), (len(src.tri_v), 1))
        src.uv = np.array([[0.25, 0.25], [0.75, 0.25], [0.5, 0.75]])
        src.tri_m = np.full(len(src.tri_v), src.names.index('leaf'))
        src.tri_o = np.zeros(len(src.tri_v), int)
        texture = src.textures[src.names.index('leaf')]
        pixels = np.ones_like(texture.levels[0])
        pixels[[0, -1], :, 3] = 0
        pixels[:, [0, -1], 3] = 0
        texture.levels = [pixels]
        self.assertEqual(candidates(src, settings, {}), [])

    @needs_llvm
    def test_low_coverage_stays_geometry(self):
        from r3d.cards import CARD_COVERED_MIN, decide
        from r3d.import_settings import albedo_jobs
        settings, _ = self.import_fixture()
        with patch.object(decide, 'CARD_COVERED_MIN', 1 + CARD_COVERED_MIN):
            geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
        self.assertFalse(geometry.mesh_report['cards']['leaf']['accepted'])
        self.assertFalse(geometry.shapes)
        self.assertIn(geometry.src.names.index('leaf'), geometry.tri_mat)

    @needs_llvm
    def test_all_geometry_replaced_by_cards_with_simplification(self):
        from r3d.import_settings import albedo_jobs
        settings, src = self.import_fixture()
        leaf = src.tri_m == src.names.index('leaf')
        from r3d.mesh_source import with_triangles
        src = with_triangles(src, src.tri_v[leaf], src.tri_t[leaf], src.tri_m[leaf], tri_o=src.tri_o[leaf])
        settings.simplify = SimpleNamespace(dense_edge=SIDE,
                                           colour_deviation=1., seal_seams=False)
        job = albedo_jobs(settings)[0]
        job.renderer.variant.triangles = len(src.tri_v)
        with patch.object(mesh_import, 'load_source', return_value=src):
            geometry = mesh_import.bake_geometry(job, None, carve=True)
        self.assertEqual(geometry.tris.shape, (0, 3))
        self.assertTrue(geometry.shapes)
        self.assertTrue(geometry.mesh_report['cards']['leaf']['accepted'])

    @needs_llvm
    def test_a_fitted_start_pays_cards_and_reserves_room_for_splits(self):
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.import_settings import albedo_jobs

        settings, src = self.import_fixture()
        leaf = src.names.index('leaf')
        points = src.p[:4]
        cards = len(QUAD_TRIANGLES)
        from r3d.cards.decide import CardGroup
        from r3d.objects.instances import Instance

        shape = dict(positions=points, normals=np.tile([0., 0., 1.], (len(points), 1)), albedo=np.ones_like(points),
                     tris=QUAD_TRIANGLES, labels=np.full(cards, leaf), rule=dict(match=dict(material='leaf')))
        group = CardGroup(leaf, None, (Instance('0', np.eye(3), np.zeros(3), False, 0.),),
                          np.flatnonzero(src.tri_m == leaf))
        accepted = [(group, shape, dict(triangles=cards, drawn=cards))]
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        job = albedo_jobs(settings)[0]
        job.renderer.fit = SimpleNamespace()
        variant = job.renderer.variant
        variant.triangles = 12

        for spare in (1, cards + 1):
            with self.subTest(spare=spare):
                variant.ceiling = variant.triangles + spare
                with patch.object(mesh_import.card_emit, 'carded', return_value=(accepted, {})), \
                        patch.object(mesh_import, 'simplify', side_effect=unsimplified) as simplify:
                    mesh_import.bake_geometry(job, None, carve=True)
                budget = simplify.call_args.args[4]
                allocation = simplify.call_args.kwargs['allocation']
                # The cards are fixed in both totals, the fit's splits are reserved from the rest, and the shared
                # error spends what is left of each limit.
                self.assertEqual((budget, allocation.ceiling, allocation.fixed, allocation.split_rate),
                                 (variant.triangles, variant.ceiling, (cards, cards), SPLIT_RATE))

    @needs_llvm
    def test_replaced_source_still_counts_toward_the_thinning_ratio(self):
        from r3d.import_settings import albedo_jobs
        from r3d.mesh_source import alpha_kept_source

        settings, src = self.import_fixture()
        leaf = src.names.index('leaf')
        _, masked = alpha_kept_source(src, settings.alpha_keep)
        rest = np.ones(np.count_nonzero(masked & (src.tri_m != leaf)), bool)
        leaves = np.arange(np.count_nonzero(masked & (src.tri_m == leaf)))
        shown_leaves = leaves < len(leaves) // 2
        self.assertGreater(shown_leaves.sum(), 0)
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        job = albedo_jobs(settings)[0]
        budget = len(rest)
        job.renderer.variant.triangles = budget
        job.renderer.visibility = SimpleNamespace(rounds=1)
        fixed = []

        def allocated(*_args, allocation, **_options):
            fixed.append(allocation.fixed)
            raise InterruptedError('allocation reached')
        with patch.object(mesh_import.selection, 'visible_triangles', side_effect=(rest, shown_leaves)), \
                patch.object(mesh_import.selection, 'thin_keep', wraps=mesh_import.selection.thin_keep) as thin_keep, \
                patch.object(mesh_import, 'simplify', side_effect=allocated), \
                self.assertRaisesRegex(InterruptedError, 'allocation reached'):
            mesh_import.bake_geometry(job, None)

        # The accepted cards reach the allocation as fixed drawn and stored triangles.
        self.assertGreater(min(fixed[0]), 0)
        self.assertEqual(thin_keep.call_args.args[5], budget / (rest.sum() + shown_leaves.sum()))

    @needs_llvm
    def test_never_keeps_passing_leaf(self):
        from r3d.import_settings import albedo_jobs
        settings, _ = self.import_fixture()
        settings.cards.never = ['leaf']
        geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
        self.assertEqual(geometry.mesh_report['cards'], {})
        self.assertFalse(geometry.shapes)
        self.assertIn(geometry.src.names.index('leaf'), geometry.tri_mat)

    @needs_llvm
    def test_always_still_requires_coverage(self):
        from r3d.cards import CARD_COVERED_MIN, decide
        from r3d.import_settings import albedo_jobs
        settings, _ = self.import_fixture()
        settings.cards.always = ['leaf']
        with patch.object(decide, 'CARD_COVERED_MIN', 1 + CARD_COVERED_MIN):
            geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
        self.assertFalse(geometry.mesh_report['cards']['leaf']['accepted'])
        self.assertTrue(geometry.mesh_report['cards']['leaf']['forced'])

    def test_unknown_override_is_an_error(self):
        from r3d.cards.decide import candidates
        from r3d.import_settings import SettingsError
        settings, src = self.import_fixture()
        for key in ('never', 'always'):
            setattr(settings.cards, key, ['absent'])
            with self.assertRaisesRegex(SettingsError, 'source lacks'):
                candidates(src, settings, {})
            setattr(settings.cards, key, [])

    @needs_llvm
    def test_cards_override_the_thin_rule(self):
        """A thinned material is a card candidate: accepted, none of its faces reach the baked geometry; rejected,
        it bakes exactly as the thin rule alone bakes it, which differs from no rule at all."""
        from r3d.cards import CARD_COVERED_MIN, decide
        from r3d.import_settings import albedo_jobs
        settings, src = self.import_fixture()
        leaf = src.names.index('leaf')

        def leaf_corners(floor=CARD_COVERED_MIN, thin=True, never=()):
            settings.thin = SimpleNamespace(material='leaf', keep=.25) if thin else None
            settings.cards.never = list(never)
            with patch.object(decide, 'CARD_COVERED_MIN', floor):
                geometry = mesh_import.bake_geometry(albedo_jobs(settings)[0], None, carve=True)
            corners = geometry.positions[geometry.tris[geometry.tri_mat == leaf]].reshape(-1, 3)
            return geometry, np.round(corners[np.lexsort(corners.T)], 6)

        geometry, corners = leaf_corners()
        self.assertTrue(geometry.mesh_report['cards']['leaf']['accepted'])
        self.assertEqual([shape['name'] for shape in geometry.shapes], ['leaf'])
        self.assertEqual(len(corners), 0, "an accepted material leaves no face for the thin rule")
        geometry, rejected = leaf_corners(floor=1 + CARD_COVERED_MIN)
        self.assertFalse(geometry.mesh_report['cards']['leaf']['accepted'])
        self.assertFalse(geometry.shapes)
        np.testing.assert_array_equal(rejected, leaf_corners(never=['leaf'])[1])
        unthinned = leaf_corners(floor=1 + CARD_COVERED_MIN, thin=False)[1]
        self.assertFalse(rejected.shape == unthinned.shape and np.array_equal(rejected, unthinned),
                         "a rejected material is thinned")

    def repeated_card_fixture(self, *, mixed=False, distinct=False):
        from r3d.objects.instances import place

        settings, src = self.import_fixture()
        leaf = src.names.index('leaf')
        solid = src.names.index('solid')
        p = SIDE * np.array([[0, 0, 0], [2, 0, 0], [0, 3, 0], [0, 0, 1]], float)
        t = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
        transforms = [(np.eye(3), np.zeros(3)),
                      (np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]]), SIDE * np.array([5, 0, 0])),
                      (np.diag([-1, 1, 1]), SIDE * np.array([10, 0, 0]))]
        triangles = np.concatenate([t, t + len(p), t[:, ::-1] + 2 * len(p)])
        positions = np.concatenate([place(p, linear, offset) for linear, offset in transforms])
        objects = np.repeat(np.arange(len(transforms)), len(t))
        materials = np.full(len(triangles), leaf)
        uv_triangles = np.tile(t, (len(transforms), 1))
        uv_triangles[-len(t):] = t[:, ::-1]
        if mixed:
            triangles = np.concatenate([triangles, t[:1]])
            uv_triangles = np.concatenate([uv_triangles, t[:1]])
            materials = np.append(materials, solid)
            objects = np.append(objects, 0)
        src = with_triangles(src, triangles, uv_triangles, materials, p=positions, tri_o=objects,
                             object_names=[f'copy_{i}' for i in range(len(transforms))])
        if distinct:
            fallback = len(transforms)
            face = src.p[src.tri_v[0]] + [0., 0., -SIDE]
            src = with_triangles(src, np.vstack([src.tri_v, np.arange(len(face)) + len(src.p)]),
                                 np.concatenate([src.tri_t, src.tri_t[:1]]), np.append(src.tri_m, leaf),
                                 p=np.vstack([src.p, face]), tri_o=np.append(src.tri_o, fallback),
                                 object_names=[*src.object_names, 'different_shape'])
        settings.meshes = [dict(match=dict(material='leaf'), triangles=len(t), seam='free')]
        return settings, src, transforms

    def placed_leaf_fixture(self, *, blocked=False):
        from r3d.cards import emit
        from r3d.cards.decide import CardGroup
        from r3d.objects.instances import Instance, place

        p, t = quads()
        if blocked:
            p = np.column_stack([(emit.QUAD_CORNERS - .5) * SIDE, np.zeros(len(emit.QUAD_CORNERS))])
            t = emit.QUAD_TRIANGLES
        settings, src = self.import_fixture(p, t)
        leaf = src.names.index('leaf')
        copies = (
            Instance('0', np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]]), SIDE * np.array([2, 3, 4]), False, 0.),
            Instance('1', np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]]), SIDE * np.array([-6, 0, 0]), False, 0.),
            Instance('2', np.diag([-1, 1, 1]), SIDE * np.array([10, 0, 0]), True, 0.),
        )
        points = [place(p, instance.linear, instance.position) for instance in copies]
        faces = [t[:, ::-1] if instance.mirrored else t for instance in copies]
        eyes = [np.r_[instance.position + SIDE * instance.linear[:, 2], -instance.linear[:, 2]]
                for instance in copies]
        if blocked:
            points.append(points[0] + SIDE * copies[0].linear[:, 2] / 2)
            faces.append(t[:1])
            src.textures[leaf] = None
        src = with_triangles(src, np.concatenate([rows + i * len(p) for i, rows in enumerate(faces)]),
                             np.concatenate(faces), np.full(sum(map(len, faces)), leaf),
                             p=np.concatenate(points), uv=p[:, :2] / SIDE + .5,
                             tri_o=np.repeat(np.arange(len(faces)), list(map(len, faces))),
                             object_names=[f'plant_{i}' for i in range(len(faces))])
        group = CardGroup(leaf, None, copies, np.arange(len(t)))
        return settings, src, group, eyes, p

    @needs_llvm
    def test_make_shape_uses_the_local_frame_and_nonfirst_probe_weight(self):
        from dataclasses import replace
        from r3d.cards import CARD_COVERED_MIN, emit
        from r3d.objects.instances import place

        settings, src, group, eyes, _ = self.placed_leaf_fixture()
        query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        views = SimpleNamespace(training=[eyes[1]], held_out=eyes, face_lens=FACE_LENS,
                                record={'spacing': SIDE / 2})
        first = group.copies[0]
        for seed in SEEDS:
            with self.subTest(seed=seed):
                shape, report = emit.make_shape(src, group, settings.cards, seed, settings.alpha_keep,
                                                views=views, query=query)
                _, first_only = emit.make_shape(src, replace(group, copies=(first,)), settings.cards, seed,
                                                settings.alpha_keep, views=views, query=query)
                self.assertGreater(report['seen_area'], 0)
                self.assertEqual(first_only['seen_area'], 0)
                self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
                self.assertLess(first_only['covered'], CARD_COVERED_MIN)
                self.assertEqual(report['objects_kept'], [1])
                self.assertEqual(shape['rule']['match']['objects'],
                                 sorted(src.object_names[o] for o in report['objects_kept']))
                local = shape['positions']
                np.testing.assert_allclose(local[:, 2], 0., atol=SIDE * NORMAL_TOLERANCE)
                placed = place(local, first.linear, first.position)
                np.testing.assert_allclose(placed[:, 2], first.position[2], atol=SIDE * NORMAL_TOLERANCE)
                np.testing.assert_allclose(placed.mean(axis=0), first.position, atol=SIDE / 4)
                self.assertGreater(report['held_out']['iou'], SILHOUETTE_IOU_MIN)

    @needs_llvm
    @profitable_cards
    def test_crossed_fallback_bundle_hides_only_kept_objects(self):
        from r3d.cards import decide, emit
        from r3d.fit.copies import hidden_cards
        from r3d.import_settings import albedo_jobs
        from r3d.worker_pool import NULL_RECORDER

        settings, src, _, eyes, _ = self.placed_leaf_fixture()
        query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        views = SimpleNamespace(training=[eyes[1]], held_out=eyes, face_lens=FACE_LENS,
                                record={'spacing': SIDE / 2})
        job = albedo_jobs(settings)[0]
        geometry = SimpleNamespace(src=src, scale={})
        kept_object = 1
        expected = [src.object_names[kept_object]]
        rules = dict.fromkeys(range(len(src.object_names)))

        def make(candidate):
            return emit.make_shape(src, candidate, settings.cards, settings.seed, settings.alpha_keep,
                                   views=views, query=query)

        for seed in SEEDS:
            settings.seed = seed
            with self.subTest(seed=seed), patch.object(
                emit, 'card_batches', side_effect=lambda *_args, **_kwargs: (batch for batch in ([],))
            ):
                accepted, _ = decide.carded(src, settings, rules, make)
                (kept, shape, report), = accepted
                self.assertEqual(report['kind'], 'crossed')
                self.assertEqual(shape['rule']['match']['objects'], expected)
                mesh_import.shade_cards(src, job, None, kept, shape, None, None)
                entries, rows = mesh_import.write_shape(job, None, None, 'mesh', geometry, shape, NULL_RECORDER)
                matches = hidden_cards(*mesh_bundle.decode(mesh_bundle.encode(entries, rows)))
                self.assertEqual(matches, (dict(material='leaf', objects=expected),))
                np.testing.assert_array_equal(decide.replaced_triangles(src, matches), src.tri_o == kept_object)

    def masked_leaf_shape(self, src, group, points):
        from r3d.cards import emit
        from r3d.cards.pages import PAGE_SIDE

        match = dict(material='leaf', objects=[src.object_names[int(copy.object_name)] for copy in group.copies])
        mask = np.ones((PAGE_SIDE, PAGE_SIDE), bool)
        return dict(positions=points, tris=emit.QUAD_TRIANGLES, page_of_card=[0], rule=dict(match=match),
                    vertex_uvs=emit.QUAD_CORNERS * (PAGE_SIDE * emit.UV_SCALE - 1),
                    pages=[texture_asset.mask_texture(mask, 1)])

    @needs_llvm
    def test_score_views_scores_all_copies_and_keeps_same_material_occlusion(self):
        from dataclasses import replace
        from r3d.cards import volume

        settings, src, group, eyes, points = self.placed_leaf_fixture(blocked=True)
        shape = self.masked_leaf_shape(src, group, points)
        query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        with patch.object(volume, 'RayQuery', wraps=RayQuery) as traced:
            all_copies = volume.score_views(src, group, shape, query, eyes, settings.alpha_keep, FACE_LENS)
        first = replace(group, copies=group.copies[:1])
        one_shape = self.masked_leaf_shape(src, first, points)
        one_copy = volume.score_views(src, first, one_shape, query,
                                      eyes, settings.alpha_keep, FACE_LENS)
        self.assertGreater(one_copy['expected'], 0)
        self.assertGreater(all_copies['expected'], one_copy['expected'])
        self.assertEqual(all_copies['predicted'], all_copies['expected'])
        self.assertAlmostEqual(all_copies['iou'], 1., delta=NORMAL_TOLERANCE)
        self.assertAlmostEqual(one_copy['iou'], 1., delta=NORMAL_TOLERANCE)
        # RayQuery intersects both faces, so check the predicted mesh's signed normals as well.
        candidate_p, candidate_t = traced.call_args.args
        card_corners = candidate_p[candidate_t[1:]].reshape(len(group.copies), len(shape['tris']), 3, 3)
        normals = np.cross(card_corners[:, :, 1] - card_corners[:, :, 0],
                           card_corners[:, :, 2] - card_corners[:, :, 0])
        self.assertTrue(np.all(np.einsum('ijk,ik->ij', normals, [copy.linear[:, 2] for copy in group.copies]) > 0))

    @needs_llvm
    def test_silhouette_views_have_equal_weight(self):
        from r3d.cards import volume

        settings, src, group, eyes, points = self.placed_leaf_fixture(blocked=True)
        shape = self.masked_leaf_shape(src, group, points)
        # The near view agrees on every ray. The far view misses its one visible ray.
        near = np.ones(4, bool)
        far = np.arange(len(near)) == 0
        expected = SimpleNamespace(first_hits=lambda *_: next(source_hits))
        predicted = SimpleNamespace(first_hits=lambda *_: next(card_hits))
        source_ids = np.zeros(len(near), int)
        source_hits = iter(((near, None, source_ids), (far, None, source_ids)))
        card_ids = np.ones(len(near), int)
        card_hits = iter(((near, None, card_ids), (np.zeros_like(far), None, card_ids)))
        with patch.object(volume, 'RayQuery', return_value=predicted):
            iou = volume.silhouette_iou(src, group, shape, expected, eyes[:2], settings.alpha_keep, FACE_LENS)
        self.assertEqual(iou, .5)

    def test_lit_price_rejects_a_shadowed_card_that_wins_unlit(self):
        from r3d.cards import decide, emit, fidelity

        _, src, group, _, points = self.placed_leaf_fixture(blocked=True)
        group = group.keeping([0])
        shape = emit.masked_shape('leaf', group.material, [points], [np.ones_like(points)],
                                  [np.ones((2, 2), bool)], [dict(n=np.array([0., 0., 1.]))])
        cost = len(shape['tris'])
        reference = np.full_like(points, fidelity.stand_ins.RGB_MAX)

        def winner(target):
            with patch.object(fidelity, 'RayQuery'):
                card, _ = fidelity.card_arm(src, [(group, shape, None)])
            error = np.abs(card.rgb[:, :target.shape[1]].astype(float) - target).sum()
            return decide.card_wins(cost, (cost + 1, error, 0.), 1.)

        self.assertTrue(winner(reference))
        shadow = np.tile(np.zeros_like(reference), 2)
        shape['copies'] = [(group.copies[0], (points, shadow, shape['tris'], shape['labels']))]
        self.assertFalse(winner(reference))

    @needs_llvm
    def test_probe_price_lights_the_source_and_both_alternatives(self):
        from r3d.cards import decide, emit, fidelity
        from r3d.import_settings import albedo_jobs, load_bake
        from r3d.objects.instances import Instance

        p, t = quads()
        settings, src = self.import_fixture(p, t)
        rows = np.arange(len(t))
        src = with_triangles(src, t, src.tri_t[rows], src.tri_m[rows], p=p, tri_o=src.tri_o[rows])
        material = src.tri_m[0]
        src.textures[material] = None
        query = RayQuery(p, t)
        copy = Instance('0', np.eye(3), np.zeros(3), False, 0.)
        group = decide.CardGroup(material, None, (copy,), rows)
        eye = SIDE
        offset = SIDE / SUBDIVISIONS
        # The card and source cover the same pixels. Only the source faces the sun unobstructed.
        xy = (emit.QUAD_CORNERS - .5) * SIDE * (eye + offset) / eye
        points = np.column_stack([xy, np.full(len(xy), -offset)])
        shape = emit.masked_shape('leaf', material, [points], [np.ones_like(points)],
                                  [np.ones((2, 2), bool)], [dict(n=np.array([0., 0., 1.]))])
        pose = np.array([0., 0., eye, 0., 0., -1.])
        probes = SimpleNamespace(held_out=[pose], face_lens=FACE_LENS)
        job = albedo_jobs(settings)[0]
        scene = SimpleNamespace(lights=[soup.sun(direction=(0., 0., 1.))], tonemap_white=1.,
                                indirect=SimpleNamespace(intensity=1.))

        def score():
            pricing = fidelity.CardPricing(src, settings, scene, query, job, probes=probes)
            _, scores, _, _ = fidelity.score_groups(pricing, [(group, shape, {})], [rows], [True])
            return scores[0]

        cost = len(shape['tris'])
        self.assertTrue(decide.card_wins(cost, score(), 1.))
        job.bake = load_bake(dict(ray_offset=offset / SUBDIVISIONS, colour_merge_step=1))
        lit = score()
        self.assertGreater(lit[1], lit[2])
        self.assertFalse(decide.card_wins(cost, lit, 1.))

    def test_shade_cards_fits_opaque_interior_with_buried_corners(self):
        from r3d.cards.emit import masked_shape
        from r3d.import_settings import albedo_jobs, load_bake

        settings, src, group, _, points = self.placed_leaf_fixture(blocked=True)
        job = albedo_jobs(settings)[0]
        job.bake = load_bake(dict(ray_offset=.001, colour_merge_step=1))
        scene = SimpleNamespace(lights=[], tonemap_white=1., indirect=SimpleNamespace(intensity=1.))
        mask = np.zeros((SUBDIVISIONS, SUBDIVISIONS), bool)
        margin = SUBDIVISIONS // 4
        mask[margin:-margin, margin:-margin] = True
        shape = masked_shape('leaf', group.material, [points], [np.ones_like(points)], [mask],
                             [dict(n=np.array([0., 0., 1.]))])
        copy = group.copies[0]

        def wall(p, normals, double, *args, **kwargs):
            local = (p - copy.position) @ copy.linear
            clear = np.abs(local[:, :2]).max(axis=1) < SIDE * (.5 - margin / SUBDIVISIONS)
            return np.repeat((clear & (double | (normals[:, 2] > 0)))[:, None], points.shape[1], axis=1)

        bright = to_srgb8(np.ones_like(points), scene.tonemap_white)
        for double in (False, True):
            settings.double_sided = (src.names[group.material],) if double else ()
            with self.subTest(double=double), patch.object(shade, 'light', wall):
                mesh_import.shade_cards(src, job, scene, group.keeping([0]), shape, None, None)
                front, back = np.split(shape['copies'][0][1][1], 2, axis=1)
                np.testing.assert_array_equal(front, bright)
                np.testing.assert_array_equal(back, bright if double else np.zeros_like(bright))

    @needs_llvm
    def test_shade_cards_rotates_the_normal_per_copy(self):
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.import_settings import albedo_jobs, load_bake

        settings, src, group, _, points = self.placed_leaf_fixture(blocked=True)
        settings.double_sided = ()
        scene = SimpleNamespace(lights=[soup.sun(direction=(0., 0., -1.))], tonemap_white=1.,
                                indirect=SimpleNamespace(intensity=1.))
        job = albedo_jobs(settings)[0]
        job.bake = load_bake(dict(ray_offset=.001, colour_merge_step=1))
        shape = dict(positions=points, normals=np.tile([0., 0., 1.], (len(points), 1)),
                     albedo=np.ones_like(points), tris=QUAD_TRIANGLES,
                     labels=np.full(len(QUAD_TRIANGLES), group.material))
        query = RayQuery(src.p, src.tri_v[src.tri_m == group.material])
        mesh_import.shade_cards(src, job, scene, group, shape, query, None)
        rotated, perpendicular, mirrored = [colours for _, (_, colours, _, _) in shape['copies']]
        np.testing.assert_array_equal(rotated, mirrored)
        front, back = np.split(rotated, 2, axis=1)
        self.assertFalse(front.any())
        self.assertGreater(back.min(), perpendicular.max())

    def test_carved_copies_make_one_card_group(self):
        from r3d.cards import CARD_SEE_THROUGH_MIN, decide

        settings, src, transforms = self.repeated_card_fixture()
        with patch.object(decide, 'see_through_share', return_value=CARD_SEE_THROUGH_MIN):
            group, = decide.candidates(src, settings, dict.fromkeys(src.tri_o, settings.meshes[0]))
        self.assertEqual(len(group.copies), len(transforms))
        self.assertEqual(sum(copy.mirrored for copy in group.copies), 1)
        np.testing.assert_array_equal(group.triangles, np.flatnonzero(src.tri_o == 0))

    def test_carved_and_uncarved_copies_form_separate_card_groups(self):
        from r3d.cards.decide import candidates

        settings, src, transforms = self.repeated_card_fixture()
        settings.cards.always = ['leaf']
        carved = {0, 1}
        rules = dict.fromkeys(carved, settings.meshes[0])
        groups = candidates(src, settings, rules)
        self.assertEqual({frozenset(int(copy.object_name) for copy in group.copies) for group in groups},
                         {frozenset(carved), frozenset(set(range(len(transforms))) - carved)})

    def test_always_accepts_a_carved_candidate(self):
        from r3d.cards.decide import candidates

        settings, src, _ = self.repeated_card_fixture()
        settings.cards.always = ['leaf']
        group, = candidates(src, settings, dict.fromkeys(src.tri_o, settings.meshes[0]))
        self.assertIsNone(group.share)

    def bake_repeated_cards(self, settings, src, covered, *, reject_single=False, check_hidden=None, ceiling=None,
                            scene=None, groups=None):
        from r3d import mesh_source
        from r3d.cards import CARD_SEE_THROUGH_MIN, CARD_SILHOUETTE_MIN, decide, emit
        from r3d.cards.pages import PAGE_SIDE
        from r3d.import_settings import albedo_jobs

        def make(source, group, *_args, **_options):
            if groups is not None:
                groups.append((tuple(int(copy.object_name) for copy in group.copies), group.triangles.tolist()))
            triangle = source.p[source.tri_v[group.triangles[0]]]
            a, b, c = triangle
            corners = np.array([a, b, c, b + c - a])
            labels = np.full(len(emit.QUAD_TRIANGLES), group.material)
            objects = [int(copy.object_name) for copy in group.copies]
            if len(objects) == 1:
                objects = np.unique(source.tri_o[group.triangles]).tolist()
            match = dict(material='leaf', objects=sorted(source.object_names[obj] for obj in objects))
            shape = dict(positions=corners - group.copies[0].position, tris=emit.QUAD_TRIANGLES,
                         labels=labels, normals=np.tile([0, 0, 1], (len(corners), 1)), albedo=np.ones_like(corners),
                         name='leaf', rule=dict(match=match), vertex_uvs=emit.QUAD_CORNERS,
                         page_of_card=[0], pages=[texture_asset.mask_texture(np.ones((PAGE_SIDE, PAGE_SIDE), bool), 1)])
            share = 0.0 if reject_single and len(group.copies) == 1 else covered
            report = dict(covered=share, covered_area=share, seen_area=1., opaque_area=1., silhouette=CARD_SILHOUETTE_MIN,
                          triangles=len(labels), pages=len(shape['pages']), texture_bytes=1, epsilon=CARD_EPSILON,
                          spill=0., objects_kept=objects)
            return shape, report

        job = albedo_jobs(settings)[0]
        job.renderer.variant.triangles = len(src.tri_v)
        job.renderer.variant.ceiling = ceiling
        job.bake = getattr(scene, 'bake', None)
        with patch.object(mesh_import, 'load_source', return_value=src), patch.object(emit, 'RayQuery'), \
                patch.object(emit, 'material_views', return_value=(None, None)), patch.object(emit, 'make_shape', make), \
                patch('r3d.source.selection.probe_views'), \
                patch('r3d.cards.fidelity.score_groups', return_value=(0., {}, [], [])), \
                patch.object(decide, 'see_through_share', return_value=CARD_SEE_THROUGH_MIN), \
                patch.object(mesh_source, 'drop_masked', side_effect=lambda _p, _uv, v, t, m, *_:
                             (v, t, m, np.ones(len(v), bool))):
            if check_hidden is not None:
                check_hidden(src, settings)
            return mesh_import.bake_geometry(job, scene, carve=True), job

    def free_pair(self):
        settings, src, _ = self.repeated_card_fixture()
        settings.meshes = []
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        pair = src.tri_o < 2
        points = src.p[:8].copy()
        points[4:] += [4 * SIDE, 0, 0]
        return settings, with_triangles(src, src.tri_v[pair], src.tri_t[pair], src.tri_m[pair],
                                        tri_o=src.tri_o[pair], p=points, object_names=src.object_names[:2])

    @profitable_cards
    def test_free_pair_shares_card_and_page_but_lights_each_copy(self):
        from r3d.cards import CARD_COVERED_MIN, emit
        from r3d.import_settings import load_bake
        from r3d.worker_pool import NULL_RECORDER

        settings, src = self.free_pair()
        scene = SimpleNamespace(lights=[], tonemap_white=1., indirect=SimpleNamespace(intensity=1.),
                                bake=load_bake(dict(ray_offset=.001, colour_merge_step=1)))

        def light(points, *_args, **_kwargs):
            return np.broadcast_to((points[:, :1] > 4 * SIDE).astype(float), points.shape)

        with patch('r3d.source.selection.RayQuery'), patch.object(shade, 'light', light):
            geometry, job = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN, scene=scene)
        shape, = geometry.shapes
        self.assertEqual(len(shape['copies']), 2)
        dark, bright = [data[1] for _, data in shape['copies']]
        self.assertGreater(bright.min(), dark.max())
        entries, rows = mesh_import.write_shape(job, None, None, 'mesh', geometry, shape, NULL_RECORDER)
        self.assertEqual([row['source'] for row in rows], src.object_names)
        self.assertEqual(len({row['mesh'] for row in rows}), 1)
        self.assertEqual(sum(kind == texture_asset.TYPE for _, kind, _ in entries), 1)
        self.assertEqual(geometry.mesh_report['stored_total'], len(emit.QUAD_TRIANGLES))
        self.assertEqual(geometry.mesh_report['scene_total'], 2 * len(emit.QUAD_TRIANGLES))

    @profitable_cards
    def test_free_cards_charge_the_remaining_mesh_once_for_storage(self):
        from r3d.cards import CARD_COVERED_MIN, emit
        from r3d.objects.carve import FREE_REPEAT

        settings, src = self.free_pair()
        src.tri_m[::4] = src.names.index('solid')
        with patch.object(mesh_import, 'simplify', side_effect=unsimplified) as simplify, \
                patch.object(mesh_import, 'densify', side_effect=lambda p, t, labels, _edge: (p, t, labels)):
            self.bake_repeated_cards(settings, src, CARD_COVERED_MIN, scene=SimpleNamespace())
        allocation = simplify.call_args.kwargs['allocation']
        self.assertEqual(allocation.fixed, (2 * len(emit.QUAD_TRIANGLES), len(emit.QUAD_TRIANGLES)))
        self.assertEqual(allocation.selection, {0: FREE_REPEAT, 1: FREE_REPEAT})

    def rejected_pair(self, settings, src):
        from r3d.cards import emit

        groups = []
        with patch.object(mesh_import, 'simplify', side_effect=unsimplified) as simplify, \
                patch.object(mesh_import, 'densify', side_effect=lambda p, t, labels, _edge: (p, t, labels)), \
                patch.object(emit, 'carded', wraps=emit.carded) as carded:
            geometry, _ = self.bake_repeated_cards(settings, src, 0., scene=SimpleNamespace(), groups=groups)
        allocation = simplify.call_args.kwargs['allocation']
        np.testing.assert_array_equal(geometry.src.tri_m, src.tri_m)
        np.testing.assert_array_equal(geometry.src.tri_o, src.tri_o)
        self.assertEqual(allocation.fixed, (0, 0))
        self.assertFalse(geometry.shapes)
        return carded.call_args.args[3], allocation.selection, groups

    def test_rejected_free_cards_keep_the_prototype(self):
        from r3d.objects.carve import FREE_REPEAT

        settings, src = self.free_pair()
        selected, allocated, cards = self.rejected_pair(settings, src)
        self.assertEqual(selected, {0: FREE_REPEAT, 1: FREE_REPEAT})
        self.assertEqual(allocated, selected)
        self.assertEqual(cards, [((0, 1), [0, 1, 2, 3])])

    def test_free_pair_without_candidate_stays_unselected(self):
        settings, src = self.free_pair()
        settings.cards.never = ['leaf']
        self.assertEqual(self.rejected_pair(settings, src), ({}, {}, []))

    def test_unrelated_candidate_leaves_opaque_repeats_to_late_carving(self):
        from r3d.objects.carve import FREE_REPEAT

        settings, src, _ = self.repeated_card_fixture()
        settings.meshes = []
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        src.p[4:8] += [SIDE, 0, 0]
        src.tri_m[:8] = src.names.index('solid')
        selected, allocated, cards = self.rejected_pair(settings, src)
        self.assertEqual(selected, {})
        self.assertEqual(allocated, {0: FREE_REPEAT, 1: FREE_REPEAT})
        self.assertEqual(cards, [((2,), list(range(8, 12)))])

    def test_distinct_leaf_objects_keep_the_world_group(self):
        settings, src = self.free_pair()
        src.p[-1, 2] += SIDE
        selected, allocated, cards = self.rejected_pair(settings, src)
        self.assertEqual((selected, allocated), ({}, {}))
        self.assertEqual(cards, [((0,), list(range(8)))])

    def test_touching_leaf_objects_keep_the_world_group(self):
        settings, src = self.free_pair()
        src.p[4:] += src.p[1] - src.p[4]
        self.assertEqual(self.rejected_pair(settings, src), ({}, {}, [((0,), list(range(8)))]))

    def partly_touching_copies(self):
        settings, src = self.free_pair()
        settings.position_scale = 4
        src.tri_m[::4] = src.names.index('solid')
        points = np.vstack([src.p, src.p + [0, 0, 5 * SIDE]])
        points[4:8] += points[1] - points[6]
        return settings, with_triangles(src, np.vstack([src.tri_v, src.tri_v + len(src.p)]),
                                        np.tile(src.tri_t, (2, 1)), np.tile(src.tri_m, 2), p=points,
                                        tri_o=np.r_[src.tri_o, src.tri_o + 2],
                                        object_names=[f'copy_{i}' for i in range(4)])

    def test_only_untouched_peers_keep_the_free_rule_on_rejection(self):
        from r3d.objects.carve import FREE_REPEAT

        settings, src = self.partly_touching_copies()
        selected, allocated, _ = self.rejected_pair(settings, src)
        self.assertEqual(selected, {2: FREE_REPEAT, 3: FREE_REPEAT})
        self.assertEqual(allocated, selected)

    def test_late_carving_vetoes_the_whole_partly_touching_shape(self):
        from r3d.objects.carve import free_repeats

        settings, src = self.partly_touching_copies()
        solid = src.tri_m == src.names.index('solid')
        self.assertEqual(free_repeats(src.p, src.tri_v[solid], src.tri_m[solid], src.tri_o[solid],
                                      src.object_names, {}, settings.position_scale), {})

    def test_one_untouched_peer_does_not_make_a_repeat(self):
        settings, src = self.partly_touching_copies()
        src.tri_m[-1] = src.names.index('solid')
        selected, allocated, _ = self.rejected_pair(settings, src)
        self.assertEqual((selected, allocated), ({}, {}))

    @profitable_cards
    def test_touching_peers_share_a_card_in_the_uncarved_partition(self):
        from r3d.cards import CARD_COVERED_MIN
        from r3d.objects.carve import FREE_REPEAT

        settings, src = self.partly_touching_copies()
        with patch.object(mesh_import, 'simplify', side_effect=unsimplified) as simplify, \
                patch.object(mesh_import, 'densify', side_effect=lambda p, t, labels, _edge: (p, t, labels)):
            geometry, _ = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN, scene=SimpleNamespace())
        self.assertEqual([[int(copy.object_name) for copy, _ in shape['copies']] for shape in geometry.shapes],
                         [[2, 3], [0, 1]])
        self.assertEqual(simplify.call_args.kwargs['allocation'].selection, {2: FREE_REPEAT, 3: FREE_REPEAT})
        np.testing.assert_array_equal(geometry.src.tri_o, [0, 1, 2, 3])

    def test_asymmetric_materials_keep_the_world_group(self):
        settings, src = self.free_pair()
        src.tri_m[-1] = src.names.index('solid')
        selected, allocated, cards = self.rejected_pair(settings, src)
        self.assertEqual((selected, allocated), ({}, {}))
        self.assertEqual(cards, [((0,), list(range(7)))])

    def test_explicit_pair_keeps_its_authored_rule(self):
        settings, src = self.free_pair()
        rule = dict(match=dict(material='leaf'), triangles=4, seam='free')
        settings.meshes = [rule]
        selected, allocated, cards = self.rejected_pair(settings, src)
        self.assertEqual(selected, {0: rule, 1: rule})
        self.assertEqual(allocated, selected)
        self.assertEqual(cards, [((0, 1), [0, 1, 2, 3])])

    def test_accepted_carved_cards_are_placed_and_stored_per_handedness(self):
        from r3d.cards import CARD_COVERED_MIN
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.objects.instances import place
        from r3d.worker_pool import NULL_RECORDER

        settings, src, transforms = self.repeated_card_fixture()
        geometry, job = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN)
        shape, = geometry.shapes
        self.assertEqual(len(geometry.tris), 0)
        base = shape['copies'][0][1][0]
        for (instance, (positions, _, faces, _)), (linear, offset) in zip(shape['copies'], transforms, strict=True):
            np.testing.assert_allclose(positions, place(base, linear, offset), atol=1e-5)
            np.testing.assert_array_equal(faces, QUAD_TRIANGLES[:, ::-1] if instance.mirrored else QUAD_TRIANGLES)
        entries, rows = mesh_import.write_shape(job, None, None, 'mesh', geometry, shape, NULL_RECORDER)
        self.assertEqual(len(rows), len(transforms))
        meshes = {row['mesh'] for row in rows}
        self.assertEqual(len(meshes), 2)
        self.assertEqual({name for name, kind, _ in entries if kind == texture_asset.TYPE},
                         {uv_transfer.texture_name(mesh, 0) for mesh in meshes})
        report = geometry.mesh_report
        self.assertEqual(report['stored_total'], len(meshes) * len(QUAD_TRIANGLES))
        self.assertEqual(report['scene_total'], len(rows) * len(QUAD_TRIANGLES))
        self.assertEqual(report['cards']['leaf']['copies'], len(rows))
        self.assertEqual(report['cards']['leaf']['drawn'], report['scene_total'])

    @profitable_cards
    def test_two_accepted_groups_of_one_material_have_distinct_bundle_assets(self):
        from r3d.cards import CARD_COVERED_MIN, emit
        from r3d.worker_pool import NULL_RECORDER

        settings, src, _ = self.repeated_card_fixture(distinct=True)
        geometry, job = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN)
        prototypes = []
        entries, rows = [], []
        for shape in geometry.shapes:
            products, copies = mesh_import.write_shape(job, None, None, 'mesh', geometry, shape, NULL_RECORDER)
            expected = {mesh_bundle.shape_id('leaf', shape['rule'], row['first']) for row in copies}
            self.assertEqual({row['mesh'] for row in copies}, expected)
            prototypes.append(expected)
            entries.extend(products)
            rows.extend(copies)
        first, second = prototypes
        self.assertFalse(first & second)
        decoded, placed = mesh_bundle.decode(mesh_bundle.encode(entries, rows))
        self.assertEqual([(row['name'], row['mesh'], row['source']) for row in placed],
                         [(row['name'], row['mesh'], row['source']) for row in rows])
        self.assertEqual({name for name, kind, _ in decoded if kind == texture_asset.TYPE},
                         {uv_transfer.texture_name(mesh, 0) for mesh in first | second})
        report = geometry.mesh_report['cards']['leaf']
        self.assertEqual(report['copies'], len(rows))
        self.assertEqual(report['drawn'], len(rows) * len(emit.QUAD_TRIANGLES))
        self.assertEqual(report['triangles'], len(first | second) * len(emit.QUAD_TRIANGLES))
        self.assertEqual(geometry.mesh_report['scene_total'], report['drawn'])
        self.assertEqual(geometry.mesh_report['stored_total'], report['triangles'])

    def test_rejected_carved_group_keeps_its_rule(self):
        settings, src, _ = self.repeated_card_fixture()
        expected = src.tri_m.copy()
        geometry, _ = self.bake_repeated_cards(settings, src, covered=0.)
        self.assertFalse(geometry.mesh_report['cards']['leaf']['accepted'])
        np.testing.assert_array_equal(geometry.tri_mat, expected)
        self.assertEqual(len(geometry.shapes), 0)

    def test_carded_mixed_object_keeps_rule_for_opaque_geometry(self):
        from r3d.cards import CARD_COVERED_MIN

        settings, src, _ = self.repeated_card_fixture(mixed=True)
        solid_object = len(src.object_names)
        # The solid object repeats the last face beside it, not on it, where it would be a stacked copy.
        beside = src.p[src.tri_v[-1]] + [4 * SIDE, 0, 0]
        src = with_triangles(src, np.concatenate([src.tri_v, [len(src.p) + np.arange(3)]]),
                             np.concatenate([src.tri_t, src.tri_t[-1:]]), np.append(src.tri_m, src.tri_m[-1]),
                             p=np.concatenate([src.p, beside]),
                             tri_o=np.append(src.tri_o, solid_object), object_names=[*src.object_names, 'solid'])
        settings.meshes[0]['match'] = {'object': '*'}
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        rule = settings.meshes[0]
        with patch.object(mesh_import, 'densify', side_effect=lambda p, t, labels, _edge: (p, t, labels)), \
                patch.object(mesh_import, 'simplify', side_effect=unsimplified) as simplify:
            geometry, job = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN)
            budget = job.renderer.variant.triangles
            allocation = simplify.call_args.kwargs['allocation']
            # The carded object keeps its rule for its opaque face; its leaves leave the allocation as cards.
            self.assertEqual(allocation.selection, {0: rule, solid_object: rule})
            self.assertTrue(geometry.mesh_report['cards']['leaf']['accepted'])
            np.testing.assert_array_equal(geometry.src.tri_m, [src.names.index('solid')] * 2)
            cards = geometry.mesh_report['cards']['leaf']
            self.assertEqual((simplify.call_args.args[4], allocation.fixed), (budget, (cards['drawn'], cards['triangles'])))
            with self.subTest(case='ceiling'):
                ceiling = budget + 1 + cards['triangles']
                self.bake_repeated_cards(settings, src, CARD_COVERED_MIN, ceiling=ceiling)
                self.assertEqual(simplify.call_args.kwargs['allocation'].ceiling, ceiling)
            with self.subTest(case='no carded objects'):
                self.bake_repeated_cards(settings, src, covered=0.)
                self.assertEqual((simplify.call_args.args[4], simplify.call_args.kwargs['allocation'].fixed),
                                 (budget, (0, 0)))

    def test_import_and_reference_resolve_the_same_rules_on_alpha_kept_faces(self):
        from r3d import reference_render
        from r3d.cards import emit
        from r3d.import_settings import albedo_jobs
        from r3d.reference_set import reference_inputs

        settings, src, transforms = self.repeated_card_fixture(mixed=True)
        leaf = src.names.index('leaf')
        src.uv = np.array([[0.25, 0.5], [0.75, 0.5]])
        src.tri_t = np.broadcast_to((src.tri_o != 0)[:, None], src.tri_t.shape).astype(int)
        texture = np.ones((1, len(src.uv), 4))
        texture[0, 0, 3] = 0
        src.textures[leaf] = Texture.from_levels([texture])
        settings.simplify = SimpleNamespace(dense_edge=SIDE, colour_deviation=1., seal_seams=False)
        cards = settings.cards
        job = albedo_jobs(settings)[0]
        variant = job.renderer.variant
        variant.triangles = len(src.tri_v)
        rule = settings.meshes[0]
        expected = dict.fromkeys(range(1, len(transforms)), rule)
        job.renderer.fit = SimpleNamespace(samples=1, denoise=False)
        scene = SimpleNamespace(lights=[], indirect=None, tonemap_white=1., region=None,
                                camera=SimpleNamespace(components={"camera": SimpleNamespace()}))
        inputs = reference_inputs(job, scene)
        with patch.object(emit, 'carded', return_value=([], {})) as carded:
            for options in (None, cards):
                with self.subTest(cards=options is not None):
                    settings.cards = options
                    source = with_triangles(src, src.tri_v, src.tri_t, src.tri_m)
                    with patch.object(mesh_import, 'load_source', return_value=source), patch.object(
                        mesh_import, 'densify', side_effect=lambda p, t, labels, _edge: (p, t, labels)), patch.object(
                        mesh_import, 'simplify', side_effect=unsimplified
                    ) as simplify:
                        mesh_import.bake_geometry(job, None, carve=True)
                    self.assertEqual(simplify.call_args.kwargs['allocation'].selection, expected)
            with self.subTest(reference=True), patch.object(reference_render, 'load_source', return_value=src), \
                    patch.object(reference_render, 'RayQuery'), patch.object(reference_render, 'reference_variant'):
                carded.reset_mock()
                reference_render.reference_source(inputs.job(), inputs.scene())
                carded.assert_called_once()
                self.assertEqual(carded.call_args.args, (src, settings, inputs.scene(), expected))
                self.assertEqual(carded.call_args.kwargs['budget'], variant.triangles)
                self.assertTrue(callable(carded.call_args.kwargs.get('price')))

    def test_partial_card_acceptance_hides_only_carded_source_objects(self):
        from r3d.cards import CARD_COVERED_MIN
        from r3d.fit.copies import hidden_cards
        from r3d.import_settings import active_mesh_rules
        from r3d.worker_pool import NULL_RECORDER
        from r3d.reference_render import camera_hidden

        settings, src, transforms = self.repeated_card_fixture(distinct=True)
        fallback = len(transforms)
        original = with_triangles(src, src.tri_v, src.tri_t, src.tri_m)

        def default_hidden(source, settings):
            rules = active_mesh_rules(source, settings, carve=True)
            np.testing.assert_array_equal(camera_hidden(source, settings, rules=rules), source.tri_o != fallback)

        geometry, job = self.bake_repeated_cards(settings, src, CARD_COVERED_MIN, reject_single=True,
                                                 check_hidden=default_hidden)
        np.testing.assert_array_equal(geometry.src.tri_o, [fallback])
        report = geometry.mesh_report['cards']['leaf']
        self.assertEqual(report['copies'], len(transforms))
        self.assertEqual([row['accepted'] for row in report['groups']], [True, False])
        shape, = geometry.shapes
        entries, rows = mesh_import.write_shape(job, None, None, 'mesh', geometry, shape, NULL_RECORDER)
        hidden = hidden_cards(*mesh_bundle.decode(mesh_bundle.encode(entries, rows)))
        match = dict(material='leaf', objects=sorted(original.object_names[:-1]))
        self.assertEqual(hidden, (match,) * len(transforms))
        np.testing.assert_array_equal(camera_hidden(original, settings, hidden_cards=hidden), original.tri_o != fallback)

    def test_camera_hidden_rejects_duplicate_object_names(self):
        from r3d.reference_render import camera_hidden

        source = SimpleNamespace(names=['leaf'], object_names=['leaf_copy', 'leaf_copy'],
                                 tri_m=np.array([0, 0]), tri_o=np.array([0, 1]))
        with self.assertRaisesRegex(ValueError, "duplicate.*leaf_copy"):
            camera_hidden(source, None, hidden_cards=[dict(material='leaf', objects=['leaf_copy'])])

    def test_object_match_without_material_replaces_its_objects_in_every_material(self):
        from r3d.cards import decide

        src = two_object_source()
        np.testing.assert_array_equal(decide.replaced_triangles(src, [dict(objects=['a'])]),
                                      [True, True, False, False])

    def test_material_match_restricts_the_object_and_material_replacement(self):
        from r3d.cards import decide

        src = two_object_source()
        np.testing.assert_array_equal(decide.replaced_triangles(src, [dict(material='leaf', objects=['a'])]),
                                      [True, False, False, False])
        np.testing.assert_array_equal(decide.replaced_triangles(src, [dict(material='leaf')]),
                                      [True, False, True, False])

    def test_card_match_naming_an_unknown_object_is_refused(self):
        from r3d.cards import decide
        from r3d.import_settings import SettingsError

        src = two_object_source()
        for match in (dict(objects=['missing']), dict(material='leaf', objects=['missing'])):
            with self.subTest(match=match), self.assertRaisesRegex(SettingsError, 'object missing'):
                decide.replaced_triangles(src, [match])

    def test_sponza_leaf_cards_keep_the_thin_fallback(self):
        from r3d.import_settings import load_import_settings
        settings = load_import_settings(pathlib.Path(__file__).resolve().parents[2] / 'demo/sponza/sponza.import.toml')
        self.assertEqual((settings.thin.material, settings.thin.keep), ('leaf', .35))
        leaves = [rule for rule in settings.meshes if rule['match'].get('material') == 'leaf']
        self.assertEqual(leaves, [])

    @needs_llvm
    def test_camera_hidden_is_exactly_accepted_materials(self):
        from r3d.cards import CARD_COVERED_MIN, decide
        from r3d.import_settings import albedo_jobs
        from r3d.reference_render import camera_hidden
        settings, src = self.import_fixture()
        leaf = src.tri_m == src.names.index('leaf')
        np.testing.assert_array_equal(camera_hidden(src, settings), leaf)
        from r3d import reference_render
        with patch.object(reference_render, 'load_source', return_value=src) as load:
            source = reference_render.lit_source(albedo_jobs(settings)[0], None, lit=False, hide_cards=True)
        load.assert_called_once_with(settings, np.float64)
        np.testing.assert_array_equal(source.camera_hidden, leaf)
        with patch.object(decide, 'CARD_COVERED_MIN', 1 + CARD_COVERED_MIN):
            self.assertFalse(camera_hidden(src, settings).any())
        settings.cards.never = ['leaf']
        self.assertFalse(camera_hidden(src, settings).any())

    @needs_llvm
    def test_one_flat_quad_and_crossed_quads(self):
        for seed in SEEDS:
            for crossed in (False, True):
                with self.subTest(seed=seed, crossed=crossed):
                    p, t = quads(crossed)
                    cards = first_batch(p, t, seed=seed)
                    self.assertEqual(len(cards), 2 if crossed else 1)
                    normals = np.abs(np.array([c['n'] for c in cards]))
                    self.assertTrue(np.all(normals.max(axis=1) > 1 - NORMAL_TOLERANCE))
                    if crossed:
                        self.assertEqual(set(normals.argmax(axis=1)), {0, 2})

    @needs_llvm
    def test_samples_drop_transparent_uvs_and_keep_triangle_weights(self):
        from r3d.cards.choose import samples
        p, t = quads(True)
        uv = p[:, :2] / SIDE + 0.5
        # Opaque where u >= 0.5: the bilinear alpha crosses 0.5 exactly there.
        level = np.ones((CHECKER_TEXELS, CHECKER_TEXELS, 4))
        level[:, :CHECKER_TEXELS // 2, 3] = 0.0
        texture = SimpleNamespace(levels=[level])
        for seed in SEEDS:
            sub = with_triangles(SimpleNamespace(p=p, uv=uv, textures=[texture]), t, t, np.zeros(len(t), int))
            points, normals, area = samples(sub, np.random.default_rng(seed), 0.5)
            self.assertGreater(len(points), CANDIDATE_MIN_SAMPLES)
            self.assertLess(len(points), len(t) * SAMPLES_PER_TRIANGLE)
            self.assertTrue(np.all(points[:, 0] >= 0))
            np.testing.assert_allclose(np.linalg.norm(normals, axis=1), 1)
            triangle_area = (SIDE / SUBDIVISIONS) ** 2 / 2
            np.testing.assert_allclose(area, triangle_area / SAMPLES_PER_TRIANGLE)
            clear = SimpleNamespace(levels=[np.zeros_like(level)])
            self.assertEqual(first_batch(p, t, uv=uv, tri_uv=t, texture=clear, keep_alpha=0.5, seed=seed), [])

    @needs_llvm
    def test_area_cost_can_stop_selection_after_target(self):
        from r3d.cards import choose

        p, t = quads(True)
        high_cost = 100
        for seed in SEEDS:
            self.assertGreater(len(first_batch(p, t, area_cost=0, seed=seed)), 0)
            self.assertGreater(len(first_batch(p, t, area_cost=high_cost, seed=seed)), 0)
            with patch.object(choose, 'CARD_COVERED_MIN', 0):
                self.assertEqual(first_batch(p, t, area_cost=high_cost, seed=seed), [])

    @needs_llvm
    def test_probe_weights_unseen_quad_to_zero(self):
        p, t = quads()
        p = np.concatenate([p, p + [SIDE * 4, 0, 0]])
        t = np.concatenate([t, t + len(p) // 2])
        poses = [np.array([0, 0, SIDE, 0, 0, -1])]
        for seed in SEEDS:
            cards = first_batch(p, t, seed=seed, views=poses)
            self.assertEqual(len(cards), 1)
            self.assertLess(abs(cards[0]['c'][0]), SIDE)

    @needs_llvm
    def test_coverage_counts_what_the_probes_see(self):
        from r3d.cards import CARD_COVERED_MIN
        from r3d.cards.decide import candidates
        from r3d.cards.emit import make_shape
        from r3d.mesh_source import load_source
        from r3d.views.probes import FACE_LENS
        p, t = quads()
        # A second grid of the same leaf far beside the first, which no probe sees.
        p = np.concatenate([p, p + [SIDE * 4, 0, 0]])
        t = np.concatenate([t, t + len(p) // 2])
        with tempfile.TemporaryDirectory() as directory:
            settings = card_settings(leaf_import(pathlib.Path(directory), p, t))
            src = load_source(settings)
            group, = candidates(src, settings, {})
            views = SimpleNamespace(training=[np.array([0, 0, SIDE, 0, 0, -1])], held_out=[], face_lens=FACE_LENS,
                                    record={'spacing': 0.})
            query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
            _, report = make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep, views=views,
                                   query=query)
        self.assertGreaterEqual(report['covered'], CARD_COVERED_MIN)
        self.assertLess(report['covered_area'], CARD_COVERED_MIN)

    @needs_llvm
    def test_split_masks_keep_parent_texel_size(self):
        from unittest.mock import Mock
        from r3d.cards import CARD_MAX_SIDE
        from r3d.cards.bake import bake_pixels
        p, t = quads()
        card = first_batch(p, t)[0]
        card['lo'] = np.zeros(2)
        card['hi'] = np.array([CARD_MAX_SIDE * 4, CARD_MAX_SIDE * 2])
        pieces, _ = split_cards([card])
        query = Mock()
        query.hit_rounds.return_value = []
        card = dict(card, texel_size=pieces[0]["texel_size"])
        parent, _, _ = bake_pixels(card, query)
        masks = [bake_pixels(piece, query)[0] for piece in pieces]
        self.assertEqual(parent.shape, (CARD_MASK_TEXELS // 2, CARD_MASK_TEXELS))
        self.assertEqual(sum(mask.size for mask in masks), parent.size)
        self.assertTrue(all(mask.shape == (CARD_MASK_TEXELS // 4,) * 2 for mask in masks))
        for piece in pieces:
            trimmed = dict(piece, hi=piece['lo'] + (piece['hi'] - piece['lo']) / 2)
            mask = bake_pixels(trimmed, query)[0]
            self.assertEqual(mask.shape, (CARD_MASK_TEXELS // 8,) * 2)

    @needs_llvm
    def test_trimmed_mask_keeps_parent_texel_size(self):
        p, t = quads()
        uv = p[:, :2] / SIDE + 0.5
        card = dict(c=np.zeros(3), a=np.eye(3)[0], b=np.eye(3)[1], n=np.eye(3)[2],
                    lo=np.full(2, -SIDE / 2), hi=np.full(2, SIDE / 2), depth=(-CARD_EPSILON, CARD_EPSILON),
                    texel_size=SIDE / CARD_MASK_TEXELS)
        # Opaque where both texture coordinates lie in 0.25..0.75.
        side = CHECKER_TEXELS
        level = np.ones((side, side, 4))
        level[..., 3] = 0.0
        level[side // 4:3 * side // 4, side // 4:3 * side // 4, 3] = 1.0
        texture = SimpleNamespace(levels=[level])
        sub = with_triangles(SimpleNamespace(p=p, uv=uv, textures=[texture]), t, t, np.zeros(len(t), int))
        query = RayQuery(p, t, hit_filter=AlphaTest(sub, 0.5))
        trimmed, mask, _, _ = bake_card(card, query)
        self.assertEqual(mask.shape, (CARD_MASK_TEXELS // 2,) * 2)
        np.testing.assert_allclose(trimmed['hi'] - trimmed['lo'], SIDE / 2)
        self.assertTrue(mask.all())

    def test_samples_in_a_line_along_the_normal_still_give_a_card_plane(self):
        normal = np.eye(3)[0]
        points = np.outer(np.linspace(-CARD_EPSILON, CARD_EPSILON, SUBDIVISIONS), normal)
        card = card_from(np.zeros(3), normal, points, CARD_EPSILON)
        for axis in (card['a'], card['b']):
            self.assertTrue(np.all(np.isfinite(axis)))
            self.assertAlmostEqual(float(np.linalg.norm(axis)), 1.0)
            self.assertAlmostEqual(float(axis @ normal), 0.0)

    @needs_llvm
    def test_a_card_with_no_extent_bakes_to_nothing(self):
        p, t = quads()
        uv = p[:, :2] / SIDE + 0.5
        card = dict(first_batch(p, t)[0])
        card['hi'] = card['lo'].copy()
        with np.errstate(all='raise'):
            sub = with_triangles(SimpleNamespace(p=p, uv=uv, textures=[None]), t, t, np.zeros(len(t), int))
            query = RayQuery(p, t, hit_filter=AlphaTest(sub, 0.5))
            self.assertIsNone(bake_card(card, query))

    @needs_llvm
    def test_long_card_splits(self):
        from r3d.cards import CARD_MAX_SIDE
        p, t = quads()
        card = first_batch(p, t)[0]
        card['lo'] = np.zeros(2)
        card['hi'] = np.array([CARD_MAX_SIDE * 2.5, CARD_MAX_SIDE / 2])
        pieces, splits = split_cards([card])
        self.assertEqual(len(pieces), 3)
        self.assertEqual(splits, len(pieces) - 1)
        self.assertTrue(all(max(c['hi'] - c['lo']) <= CARD_MAX_SIDE for c in pieces))

    @needs_llvm
    def test_uniform_texture_and_mask_roundtrip(self):
        from PIL import Image
        p, t = quads()
        uv = p[:, :2] / SIDE + 0.5
        with tempfile.TemporaryDirectory() as directory:
            image = pathlib.Path(directory) / 'texture.png'
            colour = np.array([64, 128, 192], np.uint8)
            Image.new('RGBA', (8, 8), tuple(colour) + (255,)).save(image)
            texture = Texture(image)
            sub = with_triangles(SimpleNamespace(p=p, uv=uv, textures=[texture]), t, t, np.zeros(len(t), int))
            query = RayQuery(p, t, hit_filter=AlphaTest(sub, 0.5))
            baked = bake_card(first_batch(p, t)[0], query)
        self.assertIsNotNone(baked)
        card, mask, albedo, coverage = baked
        np.testing.assert_allclose(corner_colours(mask, albedo, coverage),
                                   np.tile((colour / 255) ** 2.2, (4, 1)))
        self.assertTrue(mask.any())


    @needs_llvm
    def test_alpha_rejected_front_surface_reveals_back_and_empty_drops(self):
        from PIL import Image
        p, t = quads()
        # The first layer is transparent; the rear layer is fully opaque.
        p = np.concatenate([p, p - [0, 0, CARD_EPSILON / 2]])
        t = np.concatenate([t, t + len(p) // 2])
        uv = np.concatenate([np.tile([0.25, 0.5], (len(p) // 2, 1)), np.tile([0.75, 0.5], (len(p) // 2, 1))])
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'alpha.png'
            image = Image.new('RGBA', (8, 8), (255, 255, 255, 0))
            for x in range(4, 8):
                for y in range(8):
                    image.putpixel((x, y), (255, 255, 255, 255))
            image.save(path)
            tex = Texture(path)
            card = first_batch(p, t)[0]
            sub = with_triangles(SimpleNamespace(p=p, uv=uv, textures=[tex]), t, t, np.zeros(len(t), int))
            query = RayQuery(p, t, hit_filter=AlphaTest(sub, 0.5))
            baked = bake_card(card, query)
            self.assertIsNotNone(baked)
            sub = with_triangles(sub, t, t, sub.tri_m, uv=np.tile([0.25, 0.5], (len(p), 1)))
            empty = bake_card(card, RayQuery(p, t, hit_filter=AlphaTest(sub, 0.5)))
            self.assertIsNone(empty)

    @needs_llvm
    def test_the_replaced_material_still_casts_light_but_not_visibility(self):
        from unittest import mock
        from r3d.import_settings import albedo_jobs
        from tests.bake_stubs import unlit_bake_geometry
        p, t = quads()
        bounced = []
        with tempfile.TemporaryDirectory() as directory:
            settings = card_settings(leaf_import(pathlib.Path(directory), p, t))
            geometry, built, shaded = unlit_bake_geometry(
                albedo_jobs(settings)[0], {"camera": None},
                lambda points, tris, *rest, **kw: mock.Mock(name=f"query of {len(tris)}"),
                path_light_for=lambda src, *rest: bounced.append(len(src.tri_v)), carve=True)
        from r3d.light import triangle_alpha
        from r3d.mesh_source import load_source
        with tempfile.TemporaryDirectory() as directory:
            source = load_source(card_settings(leaf_import(pathlib.Path(directory), p, t)))
        material = source.names.index('leaf')
        ids = source.tri_m == material
        opaque = triangle_alpha(source.uv, source.tri_t[ids], source.textures[material]) >= settings.alpha_keep
        solid = 1
        self.assertEqual(built[:2], [solid, solid + int(opaque.sum())])
        self.assertEqual(bounced, [built[1]])
        self.assertTrue(shaded)
        self.assertTrue(all(query is geometry.intersector for query in shaded))
        self.assertEqual(geometry.intersector._mock_name, f"query of {built[1]}")

    @needs_llvm
    def test_import_emits_masked_shape_and_atlas(self):
        from PIL import Image
        from r3d.cards.decide import candidates
        from r3d.cards.emit import make_shape
        from r3d.import_settings import albedo_jobs
        from r3d.mesh_source import load_source
        from r3d import lod_asset
        p, t = quads()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            settings_path = leaf_import(root, p, t)
            settings = card_settings(settings_path)
            src = load_source(settings)
            from r3d.cards.emit import material_views
            group, = candidates(src, settings, {})
            views, query = material_views(src, group.material, settings, None)
            shape, report = make_shape(src, group, settings.cards, settings.seed,
                                       settings.alpha_keep, views=views, query=query)
            job = albedo_jobs(settings)[0]
            geometry = mesh_import.bake_geometry(job, None, carve=True)
            leaf = geometry.mesh_report['cards'].get('leaf', {})
            self.assertTrue(leaf.get('accepted'), 'the import must accept leaf cards')
            self.assertEqual(report, {key: value for key, value in leaf.items() if key in report})
            # A bundle name as long as a shape id can carry: the cards' id is named after their material instead.
            name = 'm' * (mesh_bundle.NAME_BYTES - len(mesh_bundle.NAME_SUFFIX) - mesh_bundle.HASH_HEX_DIGITS - 1)
            mesh_import.write_baked(job, None, root, name, geometry)
            entries, copies = mesh_bundle.decode((root / f'{name}{mesh_bundle.SUFFIX}').read_bytes())
            self.assertEqual(len(copies), 1)
            self.assertTrue(copies[0]['mesh'].startswith('leaf.'))
            rest = read_bundle_mesh(entries, name)
            blobs = {name: blob for name, _, blob in entries}
            kinds = {name: kind for name, kind, _ in entries}
            self.assertNotIn(uv_transfer.name_for_mesh(name), blobs)
            mesh_id = copies[0]['mesh']
            self.assertEqual(kinds[uv_transfer.name_for_mesh(mesh_id)], uv_transfer.TYPE)
            for page in range(report['pages']):
                self.assertEqual(kinds[uv_transfer.texture_name(mesh_id, page)], texture_asset.TYPE)
            masked = read_bundle_mesh(entries, mesh_id)
            self.assertTrue(all(cluster[-1] for cluster in masked.clusters))
            self.assertIsNone(masked.lod)
            self.assertEqual(len(masked.pos), 4 * report['cards'])
            self.assertFalse(any(name == lod_asset.name_for_mesh(mesh_id) for name, _, _ in entries))
            luvs = uv_transfer.decode(blobs[uv_transfer.name_for_mesh(mesh_id)])
            np.testing.assert_array_equal(luvs.codes, 1)
            np.testing.assert_array_equal(luvs.materials[:, 1:], uv_transfer.NONE)
            self.assertEqual(set(map(tuple, luvs.uvs)), set(map(tuple, shape['vertex_uvs'])))
            self.assertEqual(luvs.material_count, report['pages'])
            for page, expected in enumerate(shape['pages']):
                texture = texture_asset.decode(blobs[uv_transfer.texture_name(mesh_id, page)])
                self.assertEqual(texture.format, texture_asset.MASK1)
                self.assertEqual(len(texture.levels), len(expected.levels))
                for actual, reference in zip(texture.levels, expected.levels):
                    np.testing.assert_array_equal(actual, reference)

            lines = (root / 'source.obj').read_text().splitlines()[:-4] + ['v ' + ' '.join(map(str, row)) for row in p + [0, 0, SIDE]]
            lines += ['f ' + ' '.join(str(i + len(p) + 1) for i in tri) for tri in t]
            (root / 'source.obj').write_text('\n'.join(lines))
            settings_path.write_text('[source]\npath = "source.obj"\ncredit = "synthetic"\n[output]\n'
                '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'
                f'simplify = {{ dense_edge = {SIDE}, seal_seams = false, colour_deviation = 1.0 }}\n'
                f'[[variants]]\nname = "mesh"\ntriangles = {len(t)}\nceiling = {len(t)}\n')
            limited = albedo_jobs(card_settings(settings_path))[0]
            geometry = mesh_import.bake_geometry(limited, None, carve=True)
            limited_report = geometry.mesh_report['cards']['leaf']
            self.assertEqual({key: value for key, value in report.items() if key not in ('probes', 'held_out')},
                             {key: limited_report[key] for key in report if key not in ('probes', 'held_out')})
            self.assertEqual(limited_report['probes']['triangles'], 2 * len(t))
            self.assertLessEqual(geometry.mesh_report['scene_total'], limited.renderer.variant.ceiling)
            self.assertGreater(len(geometry.tris), 0)



if __name__ == '__main__':
    unittest.main()

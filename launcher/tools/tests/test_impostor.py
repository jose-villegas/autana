"""Checks the impostor level: a carved prototype's crossed cards, their silhouette and depth errors, and their pages."""

import contextlib
import csv
import pathlib
import sys
import tempfile
import unittest
import weakref
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import BOX_FACES  # noqa: E402
from r3d.objects.instances import Instance  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

SIDE = 8.0
FAR_VIEW = 1024 * SIDE
SHARED_VIEW_REGION = ((SIDE / 2, SIDE / 2, SIDE), (2.5 * SIDE, SIDE / 2, FAR_VIEW))
BEYOND_LADDER_REGION = ((0, 0, FAR_VIEW), (SIDE, SIDE, FAR_VIEW + SIDE))
BOX = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
# Thin enough that its cards stay within a pixel at every swept height.
SLAB = BOX * [SIDE, SIDE, SIDE / 1024]
SWEEP_TOLERANCE = 2.0
SWEEP_LENS = 0.5
SWEEP_NEAR = 0.1
SWEEP_RENDER_SIZE = (128, 128)
SWEEP_TOLERANCE_PX = 2.0
SLAB_IOU_MIN = 0.85  # the nearest view sees the slab's front face ahead of the card through the lens
SLAB_RESOLVED_PX = 16  # smaller copies are a few pixels, where one pixel moves the IoU by a large step


def plate(width, height, z):
    """A double-sided upright plate of `width` by `height` at depth `z`, its lower edge on the floor."""
    p = np.array([[0, 0, z], [width, 0, z], [0, height, z], [width, height, z]], float)
    t = np.array([[0, 1, 2], [2, 1, 3], [0, 2, 1], [2, 3, 1]])
    return p, t


def open_frame():
    parts = (plate(SIDE, SIDE / 2, 0.), plate(SIDE, SIDE, SIDE), plate(SIDE / 8, SIDE / 2, SIDE / 2))
    positions = np.concatenate([p for p, _ in parts])
    triangles = np.concatenate([t + index * len(p) for index, (p, t) in enumerate(parts)])
    return positions, triangles


def source_of(root, objects):
    """An untextured OBJ import of `objects` (name -> (positions, triangles)) in `root`, loaded."""
    from r3d.import_settings import load_import_settings
    from r3d.mesh_source import load_source

    (root / 'source.mtl').write_text('newmtl solid\nKd 0.5 0.5 0.5\n')
    lines, base = ['mtllib source.mtl'], 1
    for name, (p, t) in objects.items():
        lines += [f'o {name}', 'usemtl solid'] + ['v ' + ' '.join(map(str, row)) for row in p]
        lines += ['f ' + ' '.join(str(base + i) for i in tri) for tri in t]
        base += len(p)
    (root / 'source.obj').write_text('\n'.join(lines))
    path = root / 'mesh.import.toml'
    path.write_text('[source]\npath = "source.obj"\ncredit = "synthetic"\n[output]\nname = "mesh"\n'
                    '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n')
    settings = load_import_settings(path)
    return settings, load_source(settings)


def carved_of(src, obj):
    """A carved shape with object `obj` as its one copy, placed where it stands."""
    return dict(copies=[(Instance(str(obj), np.eye(3), np.zeros(3), False, 0.0), None)])


class OctahedralCliTests(unittest.TestCase):
    def test_comparison_requires_a_camera_region(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from r3d.cards.octahedral import compare

        job = SimpleNamespace(object=SimpleNamespace(name="mesh", components={"mesh_renderer": None}))
        camera = SimpleNamespace(components={"camera": SimpleNamespace()})
        scene = SimpleNamespace(renderers=[job], camera=camera, region=None)
        with patch.object(compare, "load_scene", return_value=scene), redirect_stderr(StringIO()) as errors:
            with self.assertRaises(SystemExit) as raised:
                compare.main(["scene.scene.toml", "--object", "mesh", "--match", "prototype", "--csv", "views.csv"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("the scene camera needs a region", errors.getvalue())


@needs_llvm
class ImpostorTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory(prefix="impostor-")))

    def test_a_solid_box_makes_crossed_cards_whose_error_is_its_worst_measure(self):
        from r3d.cards.impostor import make_impostor

        settings, src = source_of(self.root, {'box': (BOX * SIDE, BOX_FACES)})
        impostor = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed)
        self.assertIsNotNone(impostor)
        self.assertEqual(len(impostor.shape['page_of_card']), 2, "one upright card along each side")
        self.assertEqual(len(impostor.shape['tris']), 4)
        self.assertEqual(impostor.error, max(impostor.silhouette, impostor.depth))
        self.assertLess(impostor.silhouette, SIDE / 8, "the box's outline is kept within a fraction of its side")
        self.assertLess(impostor.openness, 0.05, "a box has no holes")

    def test_a_thin_leaning_post_stays_one_piece_at_every_mask_level(self):
        from scipy.ndimage import label
        from r3d.cards.impostor import make_impostor

        post = BOX * [SIDE / 24, SIDE, SIDE / 24]
        post[:, [0, 2]] += post[:, 1:2] * 0.3
        settings, src = source_of(self.root, {'post': (post, BOX_FACES)})
        shape = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed).shape
        page, = shape['pages']
        for level in page.levels:
            self.assertEqual(label(np.array(level), np.ones((3, 3)))[1], len(shape['masks']))

    def test_a_part_drawn_on_its_own_card_is_left_out(self):
        from r3d.cards.impostor import make_impostor

        shelf = BOX * SIDE + [2 * SIDE, 0, 0]
        both = np.concatenate([BOX * SIDE, shelf]), np.concatenate([BOX_FACES, BOX_FACES + len(BOX)])
        settings, src = source_of(self.root, {'box': both})
        apart = np.arange(len(src.tri_v)) >= len(BOX_FACES)
        width = [np.ptp(make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed, apart=rows)
                        .shape['positions'][:, 0]) for rows in (None, apart)]
        np.testing.assert_allclose(width, [3 * SIDE, SIDE], rtol=.1)
        self.assertIsNone(make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed,
                                        apart=np.ones(len(src.tri_v), bool)))

    def test_each_side_of_a_card_is_lit_on_the_skin_it_shows(self):
        from r3d.cards.impostor import make_impostor

        settings, src = source_of(self.root, {'box': (BOX * SIDE, BOX_FACES)})
        shape = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed).shape
        self.assertEqual(len(shape['lit_at']), 2)
        for (_, views), normal in zip(shape['lit_at'], shape['normals'][::4]):
            for view, side in zip(views, (1, -1)):
                points, facing = view[:, 0], view[:, 1]
                skin = np.minimum(np.abs(points), np.abs(points - SIDE)).min(axis=1)
                np.testing.assert_allclose(skin, 0, atol=SIDE / 100)
                self.assertGreater(side * float((facing @ normal).min()), 0)

    def test_the_stored_mask_is_as_fine_as_its_switch_shows(self):
        from r3d.cards.impostor import stored_texels
        from r3d.cards.pages import PAIR_MASK_SIDES, pack_pages

        for pixels in (4, 12, 33, 100):
            side = stored_texels(pixels)
            self.assertGreaterEqual(side, pixels)
            self.assertTrue(all(other < pixels for other in PAIR_MASK_SIDES if other < side))
        self.assertEqual(stored_texels(500), PAIR_MASK_SIDES[-1])
        for side in PAIR_MASK_SIDES:
            (page,), _ = pack_pages([np.ones((side, side), bool)] * 2, side=None)
            self.assertEqual(len(page), 2 * side + 16)

    def test_an_open_deep_shape_has_more_depth_error_and_openness_than_a_solid_one_of_its_size(self):
        from r3d.cards.impostor import make_impostor

        frame = open_frame()
        settings, src = source_of(self.root, {'box': (BOX * SIDE, BOX_FACES), 'frame': frame})
        box = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed)
        frame_impostor = make_impostor(src, carved_of(src, 1), settings.alpha_keep, settings.seed)
        self.assertGreater(frame_impostor.depth, box.depth)
        self.assertGreater(frame_impostor.openness, box.openness)

    def test_the_impostor_lies_in_the_first_copys_frame(self):
        from r3d.cards.impostor import make_impostor

        shift = np.array([3 * SIDE, 0., 0.])
        settings, src = source_of(self.root, {'box': (BOX * SIDE + shift, BOX_FACES)})
        carved = dict(copies=[(Instance('0', np.eye(3), shift, False, 0.0), None)])
        impostor = make_impostor(src, carved, settings.alpha_keep, settings.seed)
        positions = impostor.shape['positions']
        self.assertLess(positions[:, 0].max(), 1.01 * SIDE)
        self.assertGreater(positions[:, 0].min(), -0.01 * SIDE)

    def sweep(self, objects, coarse=None, *, impostor=None, levels=None, apart=None):
        from r3d.cards.impostor import SwitchView, make_impostor, measured_switch
        from r3d.light import AlphaTest
        from r3d.ray_query import RayQuery

        settings, src = source_of(self.root, objects)
        carved = carved_of(src, 0)
        positions, triangles = next(iter(objects.values()))
        carved['positions'] = positions
        if impostor is None:
            impostor = make_impostor(src, carved, settings.alpha_keep, settings.seed, apart=apart)
        camera = SimpleNamespace(half_fov_short_tan=SWEEP_LENS, near_z=SWEEP_NEAR)
        region = ((SIDE / 2, SIDE / 2, SIDE), (SIDE / 2, SIDE / 2, 128 * SIDE))
        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": camera}), region=region)
        query = RayQuery(src.p, src.tri_v, hit_filter=AlphaTest(src, settings.alpha_keep))
        level = coarse or (positions, triangles)
        levels = levels or (lambda tolerance: level)
        view = SwitchView(query, SWEEP_RENDER_SIZE, 1.0, SWEEP_TOLERANCE_PX, 0.0)
        return measured_switch(src, carved, impostor, scene, {0: levels}, view, apart=apart)

    def test_enclosed_slab_never_switches(self):
        shell = (BOX - .5) * 2 * SIDE + SLAB.mean(axis=0)
        switch, rows = self.sweep({'slab': (SLAB, BOX_FACES), 'shell': (shell, BOX_FACES)})
        self.assertIsNone(switch)
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual((row.source_pixels, row.summed_source_pixels), (0, 0))
            self.assertFalse(row.switches())

    def test_visible_slab_switches_with_summed_source_pixels(self):
        switch, rows = self.sweep({'slab': (SLAB, BOX_FACES)})
        self.assertIsNotNone(switch)
        total = 0
        for row in reversed(rows):
            total += row.source_pixels
            self.assertEqual(row.summed_source_pixels, total)
        self.assertGreater(total, 0)

    def test_larger_empty_step_uses_smaller_visible_step(self):
        from r3d.cards.impostor import BACKGROUND_ID, switch_counts, sweep_pixels

        def exact(owner):
            picture = np.array([owner])
            counts, _ = switch_counts(picture, picture, 0)
            return (counts, counts), None

        steps = sweep_pixels(SWEEP_RENDER_SIZE[1])
        with patch('r3d.cards.impostor.sweep_view') as view:
            view.side_effect = [exact(BACKGROUND_ID)] * (len(steps) - 1) + [exact(0)]
            switch, rows = self.sweep({'slab': (SLAB, BOX_FACES)})
        self.assertEqual(switch, max(steps))
        self.assertEqual((rows[0].source_pixels, rows[0].summed_source_pixels), (0, 1))
        self.assertTrue(rows[0].measured())

    def test_summed_switch_can_recover_from_a_smallest_step_loss(self):
        from r3d.cards.impostor import sweep_pixels

        slab = {'slab': (SLAB, BOX_FACES)}
        # (intersection, union, wrong order, source) for the impostor and the level.
        tiny = ((0, 1, 0, 1), (1, 1, 0, 1))
        tie = ((1, 1, 0, 1), (1, 1, 0, 1))
        highest = sweep_pixels(SWEEP_RENDER_SIZE[1])[0]
        for largest, expected in ((((4, 4, 0, 4), (2, 4, 0, 4)), highest),
                                  (((2, 4, 0, 4), (4, 4, 0, 4)), None),
                                  (((3, 4, 1, 4), (1, 4, 0, 4)), highest)):
            with self.subTest(largest=largest), patch('r3d.cards.impostor.sweep_view') as view:
                counts = [largest, *([tie] * (len(sweep_pixels(SWEEP_RENDER_SIZE[1])) - 2)), tiny]
                view.side_effect = [(pair, None) for pair in counts]
                switch, rows = self.sweep(slab)
                self.assertEqual(switch, expected)
                self.assertFalse(rows[-1].passes())
                self.assertEqual(rows[0].summed_passes(), expected is not None)
                intersection = sum(pair[0][0] for pair in counts)
                union = sum(pair[0][1] for pair in counts)
                self.assertAlmostEqual(rows[0].summed_iou, intersection / union)

    def test_each_height_is_judged_against_the_level_drawn_there(self):
        slab = BOX * [SIDE, SIDE, SIDE / 8], BOX_FACES
        asked = []

        def drawn(tolerance):
            asked.append(tolerance)
            return slab

        _, rows = self.sweep({'slab': slab}, levels=drawn)
        # Larger heights ask for finer levels: the model-space tolerance shrinks as the copy grows on screen.
        heights = [row.pixels for row in rows][::-1]
        tolerances = sorted(set(asked), reverse=True)
        self.assertEqual(len(tolerances), len(heights))
        radius = np.linalg.norm(slab[0] - (slab[0].min(axis=0) + slab[0].max(axis=0)) / 2, axis=1).max()
        for pixels, tolerance in zip(heights, tolerances):
            self.assertAlmostEqual(tolerance, SWEEP_TOLERANCE_PX * 2 * radius / pixels)

    def test_a_level_leaves_memory_before_the_next_is_built(self):
        from r3d.cards import impostor as impostor_module

        alive, most, traced = weakref.WeakSet(), [], impostor_module.RayQuery

        def counted(*args, **kwargs):
            query = traced(*args, **kwargs)
            alive.add(query)
            most.append(len(alive))
            return query

        cuts = {}
        drawn = lambda tolerance: cuts.setdefault(tolerance, (SLAB, BOX_FACES.copy()))  # noqa: E731
        with patch.object(impostor_module, 'RayQuery', counted):
            _, rows = self.sweep({'slab': (SLAB, BOX_FACES)}, levels=drawn)
        self.assertGreater(len(cuts), 3)
        self.assertEqual(len(rows), len(cuts))
        # The query the cards are cut with, one level and the cards.
        self.assertLessEqual(max(most), 3)
    def test_card_deviation_is_the_farthest_vertex_from_its_nearest_card(self):
        from r3d.cards.impostor import card_deviation

        box = BOX * [SIDE, SIDE, SIDE / 8] - [SIDE / 2, SIDE / 2, SIDE / 16]
        triangles = BOX_FACES
        face = dict(c=np.zeros(3), n=np.array([0., 0., 1.]))
        side = dict(c=np.zeros(3), n=np.array([1., 0., 0.]))
        self.assertAlmostEqual(card_deviation(box, triangles, [face]), SIDE / 16)
        # A second card only helps the triangles nearer to it; the slab's faces stay nearest the face card.
        self.assertAlmostEqual(card_deviation(box, triangles, [face, side]), SIDE / 16)
        self.assertAlmostEqual(card_deviation(box, triangles, [side]), SIDE / 2)

    def test_card_deviation_bounds_a_triangle_whose_vertices_sit_on_different_cards(self):
        from r3d.cards.impostor import card_deviation

        # Each vertex lies on one of two crossed cards, but the edge between them crosses neither: its midpoint is
        # SIDE / 2 from both. The triangle is bounded by its best card's farthest vertex.
        corner = np.array([[0., 0., 0.], [SIDE, 0., 0.], [0., SIDE, 0.]])
        crossed = [dict(c=np.zeros(3), n=np.array([1., 0., 0.])), dict(c=np.zeros(3), n=np.array([0., 1., 0.]))]
        self.assertAlmostEqual(card_deviation(corner, np.array([[0, 1, 2]]), crossed), SIDE)

    def test_thin_legs_keep_overlap_at_the_smallest_height(self):
        from r3d.cards import CARD_MIP_LEVELS, IMPOSTOR_TEXELS
        from r3d.cards.emit import masked_shape
        from r3d.cards.impostor import Impostor, sweep_pixels
        from r3d.poses import focal_px

        focal = focal_px(*SWEEP_RENDER_SIZE, SWEEP_LENS)
        texel = SIDE / IMPOSTOR_TEXELS
        smallest = min(sweep_pixels(SWEEP_RENDER_SIZE[1]))
        radius = np.hypot(SIDE, SIDE) / 2
        leg_offset = radius * (1 / smallest + 1 / (2 * focal))
        legs = SIDE / 2 + np.array([-leg_offset, leg_offset])
        leg, faces = plate(texel, SIDE, 0)
        rail, _ = plate(SIDE, texel, 0)
        parts = [rail, rail + [0, SIDE - texel, 0],
                 *(leg + [x - texel / 2, 0, 0] for x in legs)]
        frame = np.concatenate(parts), np.concatenate([faces + i * len(leg) for i in range(len(parts))])

        # A one-texel displacement inside each coarsest texel models the bake's thin-leg misses.
        mask = np.zeros((IMPOSTOR_TEXELS, IMPOSTOR_TEXELS), bool)
        fine = (legs / texel).astype(int)
        mip_width = 1 << (CARD_MIP_LEVELS - 1)
        shifted = fine // mip_width * mip_width + (fine + 1) % mip_width
        mask[:, shifted] = True
        quad, _ = plate(SIDE, SIDE, 0)
        shape = masked_shape('frame', 0, [quad], [np.ones_like(quad)], [mask], [{'n': [0, 0, 1]}], side=None)
        _, rows = self.sweep({'frame': frame}, impostor=Impostor(shape, 0., 0., 0., 0.))
        self.assertEqual(rows[-1].pixels, smallest)
        self.assertGreater(rows[-1].iou, 0)

    def test_a_view_dependent_impostor_is_judged_by_the_view_toward_each_eye(self):
        from dataclasses import replace

        from r3d.cards.impostor import make_impostor

        slab = {'slab': (SLAB, BOX_FACES)}
        settings, src = source_of(self.root, slab)
        plain = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed)
        aside = dict(plain.shape, positions=plain.shape['positions'] + [0, 0, -SIDE])
        directions = []

        def toward_eye(direction):
            directions.append(direction)
            return 1

        viewed = replace(plain, views=(aside, plain.shape), view_of=toward_eye)
        self.assertEqual(self.sweep(slab, impostor=viewed), self.sweep(slab, impostor=plain))
        # The camera region sits above the slab along +z, so every eye's copy-local direction points that way.
        self.assertTrue(directions and all(direction[2] > 0 for direction in directions))
        np.testing.assert_allclose(np.linalg.norm(directions, axis=1), 1.0, err_msg="view_of gets unit directions")
        self.assertNotEqual(self.sweep(slab, impostor=replace(viewed, view_of=lambda direction: 0))[1],
                            self.sweep(slab, impostor=plain)[1])

    def test_slab_switches_at_the_largest_height_its_cards_match_the_level(self):
        from r3d.cards.impostor import sweep_pixels

        slab = BOX * [SIDE, SIDE, SIDE / 8], BOX_FACES
        coarse = plate(SIDE / 2, SIDE / 2, SIDE / 8)
        switch, rows = self.sweep({'slab': slab}, coarse)
        self.assertEqual([row.pixels for row in rows], list(sweep_pixels(SWEEP_RENDER_SIZE[1])))
        self.assertEqual(switch, rows[0].pixels)
        for row in rows:
            self.assertGreater(row.iou, row.level_iou)
            self.assertEqual(row.wrong_order, row.level_wrong_order)
            self.assertTrue(row.passes())

    def test_a_flat_slab_seen_face_on_keeps_its_outline_at_every_height(self):
        slab = BOX * [SIDE, SIDE, SIDE / 8]
        _, rows = self.sweep({'slab': (slab, BOX_FACES)})
        self.assertTrue(rows)
        resolved = [row for row in rows if row.pixels >= SLAB_RESOLVED_PX]
        worst = min(resolved, key=lambda row: row.iou)
        self.assertGreater(worst.iou, SLAB_IOU_MIN, f"face-on outline lost at {worst.pixels} px")

    def test_a_part_on_its_own_card_counts_for_neither_side(self):
        arm = SLAB + (SIDE * 1.5, 0, 0)
        both = np.concatenate([SLAB, arm]), np.concatenate([BOX_FACES, BOX_FACES + len(SLAB)])
        apart = np.arange(len(both[1])) >= len(BOX_FACES)
        _, rows = self.sweep({'slab': both}, (SLAB, BOX_FACES), apart=apart)
        self.assertTrue(any(row.measured() for row in rows))
        for row in rows:
            self.assertEqual(row.level_iou, 1)

    def test_interleaving_plate_breaks_depth_order_at_the_smallest_height(self):
        frame = open_frame()
        switch, rows = self.sweep({'frame': frame, 'neighbour': plate(SIDE, SIDE, SIDE * 0.75)})
        self.assertIsNone(switch)
        self.assertGreater(rows[-1].wrong_order, rows[-1].level_wrong_order)
        self.assertEqual(rows[-1].level_wrong_order, 0)

    def test_switch_raises_error_to_the_tolerance_at_its_projected_height(self):
        from r3d.cards.impostor import Impostor, shape_sphere, with_switch_error

        _, radius = shape_sphere(dict(positions=SLAB))
        switch, _ = self.sweep({'slab': (SLAB, BOX_FACES)}, plate(SIDE / 2, SIDE / 2, SIDE))
        impostor = Impostor({}, 0., 0., 0., 0.)
        raised = with_switch_error(impostor, dict(positions=SLAB), switch, SWEEP_TOLERANCE)
        self.assertAlmostEqual(raised.error * switch / (2 * radius), SWEEP_TOLERANCE)
        self.assertIs(with_switch_error(raised, dict(positions=SLAB), None, SWEEP_TOLERANCE), raised)
        retained = with_switch_error(raised, dict(positions=SLAB), switch, SWEEP_TOLERANCE / 2)
        self.assertEqual(raised.error, retained.error)
        self.assertEqual(with_switch_error(raised, dict(positions=SLAB), switch, SWEEP_TOLERANCE, .25).error, .25)

    def test_sweep_cli_writes_tables_and_crops(self):
        from r3d.cards.impostor_sweep import COPY, LABEL_GAP, PANELS, main
        from PIL import Image

        self.repeated_source()
        scene = self.root / 'sweep.scene.toml'
        scene.write_text('[[objects]]\nname = "view"\n[objects.camera]\n'
                         'half_fov_short_tan = 0.5\nnear_z = 0.1\n'
                         'region = { min = [4, 4, 9], max = [20, 4, 1024] }\n'
                         '[[objects]]\nname = "mesh"\n[objects.mesh_renderer]\n'
                         'mesh = "mesh.import.toml"\nvariant = "mesh"\n')
        out = self.root / 'output'
        self.assertEqual(main([str(scene), '--object', 'mesh', '--out', str(out), '--shape', 'first']), 0)
        self.assertIn('## first', (out / 'switch.md').read_text())
        with (out / 'switch.csv').open(newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(rows)
        self.assertEqual(tuple(rows[0]), ('shape', 'depth_error', 'switch_px', 'pixels', 'iou', 'level_iou',
                                          'wrong_order', 'level_wrong_order', 'pass', 'summed_iou', 'summed_level_iou',
                                          'summed_wrong_order', 'summed_level_wrong_order', 'summed_pass',
                                          'deviation_px', 'source_pixels', 'summed_source_pixels', 'holds', 'switches',
                                          'distance_min', 'distance_max'))
        self.assertIn('Summed impostor IoU', (out / 'switch.md').read_text())

        self.assertEqual(PANELS, ('Source', 'Drawn level', 'Impostor', 'Impostor wrong order'))
        with Image.open(out / 'crops.png') as crops:
            panel_stride = (crops.width - LABEL_GAP) // len(PANELS)
            for column in range(len(PANELS)):
                left = LABEL_GAP + column * panel_stride
                self.assertIn(COPY, list(crops.crop((left, 0, left + panel_stride, crops.height)).getdata()))

    def repeated_source(self, prototype=None, rest=None, first='first', impostor=None):
        positions, triangles = (SLAB, BOX_FACES) if prototype is None else prototype
        source_of(self.root, {first: (positions, triangles),
                              'second': (positions + [2 * SIDE, 0, 0], triangles),
                              'rest': plate(SIDE, SIDE, 3 * SIDE) if rest is None else rest})
        path = self.root / 'mesh.import.toml'
        rule = '' if impostor is None else f'[[objects.meshes]]\nmatch = {{ object = "[fs]*" }}\nimpostor = "{impostor}"\n'
        path.write_text(path.read_text().replace('name = "mesh"\n', '') +
                        '\nsimplify = { dense_edge = 8.0, seal_seams = false, colour_deviation = 1.0 }\n'
                        '[[variants]]\nname = "mesh"\ntriangles = 96\n' + rule)
        return path

    def test_an_authored_impostor_policy_overrides_the_measured_rule(self):
        from r3d import mesh_bundle, mesh_import

        # The open frame loses depth order against its levels, so the measured rule keeps its geometry.
        region = ((SIDE / 2, SIDE / 2, SIDE), (SIDE / 2, SIDE / 2, FAR_VIEW))
        source = dict(prototype=open_frame(), rest=plate(SIDE, SIDE, SIDE * 0.75))
        _, _, measured = self.bake_repeats(region, **source)
        auto, = measured.mesh_report['impostors']
        self.assertFalse(auto['cards_only'])
        for policy, cards_only, far in (('always', True, True), ('never', False, False)):
            with self.subTest(policy=policy):
                job, scene, geometry = self.bake_repeats(region, impostor=policy, **source)
                report, = geometry.mesh_report['impostors']
                self.assertEqual(report['impostor_policy'], policy)
                self.assertEqual(report['cards_only'], cards_only)
                self.assertEqual(bool(report['sweep']), far)
                mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
                entries, _ = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
                self.assertEqual(any(name.endswith(mesh_bundle.FAR_SUFFIX) for name, _, _ in entries), far)

    def test_an_unknown_impostor_policy_is_refused(self):
        from r3d.import_settings import SettingsError, load_object_meshes

        with self.assertRaisesRegex(SettingsError, 'impostor must be one of auto, always, never'):
            load_object_meshes({'meshes': [{'match': {'object': 'a'}, 'impostor': 'sometimes'}]})

    def bake_repeats(self, region, **source):
        from r3d import mesh_import
        from r3d.import_settings import albedo_jobs, load_import_settings

        path = self.repeated_source(**source)
        job, = albedo_jobs(load_import_settings(path))
        camera = SimpleNamespace(half_fov_short_tan=0.5, near_z=0.1)
        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": camera}), region=region)
        geometry = mesh_import.bake_geometry(job, scene, carve=True)
        return job, scene, geometry

    def test_depth_order_failure_writes_no_far_mesh_or_copy_fields(self):
        from r3d import mesh_bundle, mesh_import

        region = ((SIDE / 2, SIDE / 2, SIDE), (SIDE / 2, SIDE / 2, FAR_VIEW))
        job, scene, geometry = self.bake_repeats(region, prototype=open_frame(),
                                                rest=plate(SIDE, SIDE, SIDE * 0.75))
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        entries, rows = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
        report, = geometry.mesh_report['impostors']
        smallest = report['sweep'][-1]
        self.assertGreater(smallest['wrong_order'], smallest['level_wrong_order'])
        self.assertIsNone(report['switch_px'])
        _, written = mesh_import.write_shape(job, scene, self.root, job.asset_name, geometry, geometry.shapes[0],
                                             mesh_import.NULL_RECORDER)
        for row in written:
            self.assertNotIn('far', row)
            self.assertNotIn('far_error', row)
        self.assertFalse(any(name.endswith(mesh_bundle.FAR_SUFFIX) for name, _, _ in entries))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not row['far'] and not row['far_error'] for row in rows))

    def test_two_copies_share_the_far_mesh_and_its_pages(self):
        from r3d import lcol_asset, lod_asset, mesh_asset, mesh_bundle, mesh_import
        from r3d.cards.impostor import stored_texels
        from r3d.texture import texture_asset

        job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION)
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        entries, rows = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
        first, second = rows
        far, = [name for name, kind, _ in entries if kind == mesh_asset.TYPE and name.endswith('~far')]
        self.assertEqual([row['far'] for row in rows], [far, far])
        self.assertEqual(far, first['mesh'] + '~far')
        self.assertEqual([first['colour_set'], second['colour_set']], [0, 1])
        self.assertNotIn(lod_asset.name_for_mesh(far), {name for name, _, _ in entries})
        page, = [texture_asset.decode(blob) for name, kind, blob in entries
                 if kind == texture_asset.TYPE and name.startswith(far)]
        report, = geometry.mesh_report['impostors']
        self.assertLessEqual(len(page.levels[0]), 2 * stored_texels(report['switch_px']) + 16)
        colours, = [blob for name, _, blob in entries if name == lcol_asset.name_for_mesh(far)]
        self.assertEqual(len(lcol_asset.decode(colours)[3]), 2)
        self.assertTrue(report['qualified'])
        self.assertIn(report['switch_px'], [row['pixels'] for row in report['sweep']])
        self.assertAlmostEqual(first['far_error'], report['error'], places=5)
        self.assertEqual(second['far_error'], first['far_error'])
        rest = len(geometry.tris)
        self.assertEqual(geometry.mesh_report['scene_total'], rest + 2 * report['finest_triangles'])
        self.assertEqual(geometry.mesh_report['stored_total'], rest + report['finest_triangles'] + report['impostor_triangles'])

    def test_a_bake_killed_after_each_stage_ends_with_the_same_file(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.bake_stages import Stages

        class Killed(BaseException):
            pass

        class KilledAfterSaving(Stages):
            def kept(self, stage, make, part=""):
                def noted():
                    made.append(stage)
                    return make()

                before = self.saved()
                value = super().kept(stage, noted, part)
                if self.saved() != before:
                    raise Killed
                return value

            def saved(self):
                return {path.name for path in self.folder.glob("*.pickle")}

        job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION)
        file = self.root / (job.asset_name + mesh_bundle.SUFFIX)
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        unbroken = file.read_bytes()
        file.unlink()
        made, runs = [], []
        while not file.exists():
            self.assertLess(len(runs), 9)
            made.clear()
            with contextlib.suppress(Killed):
                mesh_import.write_baked(job, scene, self.root, job.asset_name,
                                        stages=KilledAfterSaving(self.root / "stages", str, 0.0))
            runs.append(list(made))
        self.assertEqual(runs, [["geometry", "simplified"], ["geometry", "far_level"], ["geometry"], []])
        self.assertEqual(file.read_bytes(), unbroken)
    def test_cards_costing_as_many_triangles_as_the_coarsest_cut_never_switch(self):
        from r3d import mesh_bundle, mesh_import

        _, _, geometry = self.bake_repeats(SHARED_VIEW_REGION)
        cheaper, = geometry.mesh_report['impostors']
        self.assertTrue(cheaper['qualified'])
        self.assertLess(cheaper['impostor_triangles'], cheaper['coarsest_triangles'])
        self.assertLessEqual(cheaper['coarsest_triangles'], cheaper['finest_triangles'])
        # Geometry whose coarsest cut draws as few triangles as the cards: the switch would save nothing.
        with patch('r3d.mesh_import.coarsest_triangles', return_value=cheaper['impostor_triangles']):
            job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION)
        report, = geometry.mesh_report['impostors']
        self.assertFalse(report['qualified'])
        self.assertIsNone(report['switch_px'])
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        entries, rows = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
        self.assertFalse(any(name.endswith(mesh_bundle.FAR_SUFFIX) for name, _, _ in entries))
        self.assertTrue(all(not row['far'] for row in rows))

    def test_a_flat_prototype_never_takes_its_own_plane_as_an_impostor(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.impostor import make_impostor, single_card

        source = dict(prototype=plate(SIDE, SIDE, 0.0))
        _, _, geometry = self.bake_repeats(SHARED_VIEW_REGION, **source)
        report, = geometry.mesh_report['impostors']
        self.assertTrue(report['single_card'])
        self.assertFalse(report['qualified'])
        self.assertEqual(report['impostor_triangles'], 0)
        # A shape with depth keeps more than one card, so the rule leaves it to the measured switch.
        job, _, deep = self.bake_repeats(SHARED_VIEW_REGION)
        self.assertFalse(deep.mesh_report['impostors'][0]['single_card'])
        self.assertFalse(single_card(make_impostor(deep.src, deep.shapes[0], job.settings.alpha_keep, job.settings.seed)))
        # An authored impostor is still made from the single card.
        job, scene, authored = self.bake_repeats(SHARED_VIEW_REGION, impostor='always', **source)
        report, = authored.mesh_report['impostors']
        self.assertTrue(report['single_card'] and report['qualified'])
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=authored)
        entries, _ = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
        self.assertTrue(any(name.endswith(mesh_bundle.FAR_SUFFIX) for name, _, _ in entries))

    def test_a_copy_passing_at_every_height_drops_its_mesh_levels(self):
        from r3d import mesh_asset, mesh_bundle, mesh_import
        from r3d.cards import impostor as impostor_module

        measured = impostor_module.measured_switch

        def every_height(*args, **kwargs):
            _, rows = measured(*args, **kwargs)
            rows = [impostor_module.SwitchRow(row.pixels, 1., 0., 0, 0, 1., 0., 0, 0, 0., 1, len(rows) - index)
                    for index, row in enumerate(rows)]
            return rows[0].pixels, rows

        # A source name longer than a pack name, as the dropped levels are counted under their stored mesh id.
        first = 'prototype_' * 8
        job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION, first=first)
        kept = geometry.mesh_report
        with patch('r3d.mesh_import.measured_switch', every_height):
            job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION, first=first)
        report, = geometry.mesh_report['impostors']
        self.assertTrue(report['cards_only'])
        self.assertGreater(report['dropped_triangles'], 0)
        self.assertGreater(report['dropped_bytes'], 0)
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        entries, rows = mesh_bundle.decode((self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
        far, = [name for name, kind, _ in entries if kind == mesh_asset.TYPE and name.endswith(mesh_bundle.FAR_SUFFIX)]
        self.assertEqual([row['mesh'] for row in rows], [far, far])
        self.assertTrue(all(not row['far'] and not row['far_error'] for row in rows))
        self.assertFalse(any(name.startswith(far.removesuffix(mesh_bundle.FAR_SUFFIX) + '.')
                             or name == far.removesuffix(mesh_bundle.FAR_SUFFIX)
                             for name, kind, _ in entries if kind == mesh_asset.TYPE))
        saved = report['finest_triangles'] - report['impostor_triangles']
        self.assertEqual(geometry.mesh_report['stored_total'], kept['stored_total'] - report['finest_triangles'])
        self.assertEqual(geometry.mesh_report['scene_total'], kept['scene_total'] - len(rows) * saved)

        # The fit draws no masked copy, so its references hide the copies' own source objects, whatever their rule.
        from r3d.cards.decide import replaced_triangles
        from r3d.fit.copies import drawn_copies, hidden_cards

        self.assertEqual(drawn_copies(entries, rows), [])
        hidden, = hidden_cards(entries, rows)
        src = geometry.src
        sources = {src.object_names.index(row['source']) for row in rows}
        np.testing.assert_array_equal(replaced_triangles(src, [hidden]), np.isin(src.tri_o, list(sources)))

    def test_levels_rebuild_preserves_far_products_and_copy_rows(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.lod.levels_stage import levels

        job, scene, geometry = self.bake_repeats(SHARED_VIEW_REGION)
        mesh_import.write_baked(job, scene, self.root, job.asset_name, geometry=geometry)
        start = (self.root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes()
        entries, rows = mesh_bundle.decode(start)
        far = rows[0]['far']
        self.assertTrue(far)
        rebuilt = levels(start, job.asset_name, job.settings.lod, job.settings.meshlet_triangles, start=start)
        after, placed = mesh_bundle.decode(rebuilt)
        self.assertEqual(placed, rows)
        self.assertEqual([entry for entry in after if entry[0].startswith(far)],
                         [entry for entry in entries if entry[0].startswith(far)])

    def test_a_region_without_measured_eyes_does_not_get_an_impostor(self):
        for region in (((SIDE, 0, 0), (2 * SIDE, SIDE, SIDE)), BEYOND_LADDER_REGION, None):
            with self.subTest(region=region):
                _, _, geometry = self.bake_repeats(region, prototype=(BOX * SIDE, BOX_FACES))
                shape, = geometry.shapes
                self.assertNotIn('impostor', shape)
                report, = geometry.mesh_report['impostors']
                self.assertFalse(report['qualified'])
                self.assertIsNone(report['switch_px'])
                self.assertEqual(report['sweep'], [])


class SwitchRowTests(unittest.TestCase):
    """The switch rules over measured rows: no renderer needed."""

    def test_empty_union_is_not_evidence(self):
        from r3d.cards.impostor import SwitchRow

        empty = SwitchRow(4, 1., 1., 0, 0, 1., 1., 0, 0, 0.)
        self.assertTrue(empty.passes() and empty.summed_passes())
        self.assertFalse(empty.switches())
        self.assertFalse(empty.measured())

    def test_a_card_that_shows_part_of_the_shape_beats_a_level_that_shows_none(self):
        from r3d.cards.impostor import SwitchRow

        self.assertTrue(SwitchRow(16, .24, 0., 522, 420, .22, 0., 679, 492, 1.5, 585, 704).switches())

    def test_always_card_needs_evidence(self):
        from dataclasses import replace
        from r3d.cards.impostor import SwitchRow, always_card

        empty = SwitchRow(4, 1., 1., 0, 0, 1., 1., 0, 0, 0.)
        self.assertFalse(always_card([empty]))
        visible = replace(empty, pixels=8, source_pixels=1, summed_source_pixels=1)
        self.assertTrue(always_card([visible, empty]))

    def test_visible_replacement_without_source_loses_overlap_and_order(self):
        from r3d.cards.impostor import BACKGROUND_ID, switch_counts, switch_metrics

        source = np.array([BACKGROUND_ID, 1])
        card, wrong = switch_counts(source, np.zeros_like(source), 0)
        level, _ = switch_counts(source, source, 0)
        self.assertEqual(switch_metrics(np.array([card, level])), (0., 1., 1, 0))
        self.assertEqual(wrong.tolist(), [False, True])
        self.assertEqual(card, (0, 2, 1, 0))

    def test_legacy_sweep_reports_no_evidence(self):
        from dataclasses import asdict
        from r3d.cards.impostor import SwitchRow
        from r3d.cards.impostor_sweep import report_tables

        entry = asdict(SwitchRow(4, 1., 1., 0, 0, 1., 1., 0, 0, 0.))
        for field in ('source_pixels', 'summed_source_pixels'):
            entry.pop(field, None)
        shape = dict(shape='copy', depth=0., switch_px=None, sweep=[entry])
        with tempfile.TemporaryDirectory() as root:
            out = pathlib.Path(root)
            report_tables(out, [shape], {'copy': {entry['pixels']: SimpleNamespace(distances=[SIDE])}})
            table = (out / 'switch.md').read_text(encoding='utf-8').splitlines()
            self.assertIn('no evidence', next(line for line in table if line.startswith(f"| {entry['pixels']} |")))
            with (out / 'switch.csv').open(newline='') as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual((row['source_pixels'], row['summed_source_pixels']), ('0', '0'))

    def test_cards_only_needs_every_row_to_pass(self):
        from r3d.cards.impostor import SwitchRow, always_card

        passing = SwitchRow(8, 1., 0., 0, 0, 1., 0., 0, 0, 1., 1, 1)
        failing = SwitchRow(4, 0., 1., 1, 0, 0., 1., 1, 0, 0., 1, 1)
        self.assertTrue(always_card([passing]))
        self.assertFalse(always_card([passing, failing]))
        self.assertFalse(always_card([]))

    def switch_row(self, deviation_px, *, summed_iou=1., summed_level_iou=0.):
        from r3d.cards.impostor import SwitchRow

        return SwitchRow(8, 1., 0., 0, 0, summed_iou, summed_level_iou, 0, 0, deviation_px, 1, 1)

    def test_the_pictures_decide_the_switch_whatever_the_cards_deviation(self):
        self.assertTrue(self.switch_row(20.).switches())

    def test_a_failing_summed_test_blocks_a_switch(self):
        row = self.switch_row(0., summed_iou=.5, summed_level_iou=1.)
        self.assertFalse(row.summed_passes())
        self.assertFalse(row.switches())

    def test_always_card_needs_rows_and_every_row_to_switch(self):
        from r3d.cards.impostor import always_card

        self.assertFalse(always_card([]))
        self.assertTrue(always_card([self.switch_row(0.), self.switch_row(0.)]))
        self.assertFalse(always_card([self.switch_row(0.), self.switch_row(0., summed_iou=0., summed_level_iou=1.)]))


class ReplacedLevelTests(unittest.TestCase):
    """Which mesh level an impostor takes the place of: no renderer needed."""

    def replaced(self, switch_px, *errors, failing=(), unseen=()):
        from r3d.cards.impostor import SwitchView, replaced_level

        passing = [pixels for pixels in (16, 8, 4, 2) if pixels <= (switch_px or 0) and pixels not in failing]
        # A copy one unit across: at a height of h pixels it still holds the levels of an error up to 2 / h.
        meshes = [SimpleNamespace(lod=[()] if own else None, position_scale=10,
                                  groups=[(0, 0, 0, 0, round(error * 10), 0) for error in own]) for own in errors]
        rows = [SimpleNamespace(pixels=pixels, measured=lambda pixels=pixels: pixels not in unseen, switches=lambda pixels=pixels: pixels in passing)
                for pixels in (16, 8, 4, 2)]
        return replaced_level(meshes, dict(positions=np.array([[-.5, 0, 0], [.5, 0, 0]])), switch_px, rows,
                              SwitchView(None, (), 1.0, 1.5, .5))

    def test_the_first_coarse_level_held_at_or_under_the_switch_is_replaced(self):
        # Only the finest level is drawn at 16 and 8 pixels, whatever the pictures say there.
        self.assertEqual(self.replaced(16, (.5, .9)), (4, .5))
        self.assertEqual(self.replaced(2, (.5, .9)), (2, .9))

    def test_a_level_the_impostor_does_not_beat_is_kept_for_the_next_coarser_one(self):
        self.assertEqual(self.replaced(16, (.5, .9), failing=(4,)), (2, .9))

    def test_a_level_better_at_a_larger_height_stays_and_the_impostor_follows_it(self):
        # The error a copy still holds at 2 pixels and no longer at 4, above the level's own.
        self.assertEqual(self.replaced(16, (.5,), failing=(4,)), (2, 1.0))
        self.assertEqual(self.replaced(16, (.5,), failing=(4,), unseen=(4,)), (2, .5), 'an unseen height says nothing')
        # A mirrored copy that has already moved on does not hide the level that won.
        self.assertEqual(self.replaced(16, (.5,), (.3, .9), failing=(4,)), (2, 1.0))
        # Better at every height it is drawn at: the impostor beat the finest level only.
        self.assertEqual(self.replaced(16, (.5, .9), failing=(4, 2)), (None, None))

    def test_a_card_with_holes_or_one_bad_side_does_not_hold(self):
        from r3d.cards.impostor import views_hold

        # (covered, union with the source, wrong order, source) of the card and the level in each view.
        swollen = (10, 20, 0, 10)
        self.assertTrue(views_hold([((10, 12, 0, 10), swollen)] * 2))
        self.assertFalse(views_hold([((6, 10, 0, 10), swollen)] * 2), "holes with a better overlap")
        # The good side makes up for the pixels of the bad one, not for its overlap.
        self.assertFalse(views_hold([((40, 40, 0, 40), (20, 40, 0, 40)), ((4, 10, 0, 10), swollen)]))
        self.assertTrue(views_hold([((0, 3, 0, 0), (0, 0, 0, 0))]), "a view without the source says nothing")

    def test_a_shape_without_coarse_levels_keeps_its_switch(self):
        self.assertEqual(self.replaced(8, ()), (8, None))
        self.assertEqual(self.replaced(8, (5.,)), (8, None))
        self.assertEqual(self.replaced(None, (.5,)), (None, None))

    def test_mirrored_copies_share_the_lower_error(self):
        self.assertEqual(self.replaced(4, (.5,), (.4,)), (4, .4))


class CoarsestCutTests(unittest.TestCase):
    def test_the_coarsest_cut_counts_the_triangles_its_last_mask_shows(self):
        from r3d.cards import impostor

        # Clusters of 8, 4 and 2 triangles: the finest cut shows the 8, the coarsest the 4 and the 2.
        mesh = SimpleNamespace(clusters=[(0, 0, 0, 8), (0, 0, 0, 4), (0, 0, 0, 2)])
        cuts = (np.array([True, False, False]), np.array([False, True, False]), np.array([False, True, True]))
        with patch.object(impostor, 'object_cuts', return_value=cuts):
            self.assertEqual(impostor.coarsest_triangles(mesh), 6)


class ImpostorPageTests(unittest.TestCase):
    def test_sized_page_can_stack_masks_beside_a_taller_mask(self):
        from r3d.cards.pages import pack_pages

        masks = [np.ones((16, 8), bool), np.ones((8, 8), bool), np.eye(8, dtype=bool)]
        pages, rects = pack_pages(masks, side=None)
        page, = pages
        self.assertEqual(page.shape, (32, 32))
        for mask, (index, x, y, width, height) in zip(masks, rects):
            self.assertEqual(index, 0)
            np.testing.assert_array_equal(page[y:y + height, x:x + width], mask)

    def test_a_sized_page_is_the_smallest_square_that_holds_the_masks(self):
        from r3d.cards.pages import pack_pages

        masks = [np.ones((32, 32), bool) for _ in range(4)]
        pages, rects = pack_pages(masks, side=None)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].shape, (128, 128))
        self.assertEqual(sorted(rect[0] for rect in rects), [0, 0, 0, 0])
        full, _ = pack_pages(masks)
        self.assertEqual(full[0].shape[0], 256)


if __name__ == '__main__':
    unittest.main()

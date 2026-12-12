"""Synthetic thin units from connected source parts through shared MASK1 pages."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d import mesh_import
from r3d.cards import CARD_MAX_SIDE, decide, emit
from r3d.import_settings import SettingsError, albedo_jobs
from r3d.light import triangle_mask
from r3d.mesh_source import load_source
from r3d.reference_render import camera_hidden
from r3d.texture import texture_asset
from r3d.views.probes import FACE_LENS, ProbeViews
from tests import soup
from tests.r3d_env import needs_llvm
from tests.test_cards import card_settings, leaf_import


BAR_COUNT = 12
BAR_PITCH = 6.
BAR_WIDTH = 2.4
BAR_HEIGHT = 30.
BAR_DEPTH = 0.15
RAIL_GAP = 0.2
STRIPE_TEXELS = 16
STRIPE_KEPT = 6
PROBE_DISTANCE = 112.
DITHER_TOLERANCE = 1 / 16


def railing(*, end_clearance=0.):
    parts = []
    for i in range(BAR_COUNT):
        part = soup.box((BAR_WIDTH, BAR_HEIGHT, BAR_DEPTH))
        part.apply_translation(((i + 0.5 - BAR_COUNT / 2) * BAR_PITCH - end_clearance / 2, 0, 0))
        parts.append(part)
    for sign in (-1, 1):
        rail = soup.box((BAR_COUNT * BAR_PITCH + end_clearance, BAR_WIDTH, BAR_DEPTH))
        rail.apply_translation((0, sign * (BAR_HEIGHT / 2 + BAR_WIDTH / 2 + RAIL_GAP), 0))
        parts.append(rail)
    return soup.concatenate(parts)


def find_parts(shape, *, dropped=False):
    from r3d.cards.units import find_units

    count = len(shape.faces)
    return find_units(shape.vertices, shape.faces, np.zeros(count, int), np.full(count, dropped))


class ThinUnitTests(unittest.TestCase):
    def test_finds_railing_with_both_rails(self):
        mesh = railing()
        groups = find_parts(mesh)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].bars, BAR_COUNT)
        np.testing.assert_array_equal(groups[0].triangles, np.arange(len(mesh.faces)))
        normal = groups[0].axes[:, 2]
        self.assertAlmostEqual(abs(normal[2]), 1.)
        np.testing.assert_allclose(groups[0].extents, np.ptp(mesh.vertices, axis=0) / 2, atol=1e-6)

    def test_splits_corner_into_two_units(self):
        clearance = BAR_PITCH / 2
        first, second = railing(end_clearance=clearance), railing(end_clearance=clearance)
        side = BAR_COUNT * BAR_PITCH + clearance
        first.apply_translation((-side / 2, 0, 0))
        second.vertices = second.vertices[:, [2, 1, 0]] * [1, 1, -1]
        second.apply_translation((0, 0, side / 2))
        groups = find_parts(soup.concatenate([first, second]))
        self.assertEqual([unit.bars for unit in groups], [BAR_COUNT, BAR_COUNT])
        self.assertEqual({tuple(unit.triangles) for unit in groups},
                         {tuple(range(len(first.faces))), tuple(range(len(first.faces), 2 * len(first.faces)))})

    def test_nonplanar_bars_do_not_make_a_unit(self):
        parts = []
        branch_groups = (0., BAR_HEIGHT / 2, 0.)
        for group, depth in enumerate(branch_groups):
            for i in range(len(branch_groups)):
                part = soup.box((BAR_WIDTH, BAR_HEIGHT, BAR_DEPTH))
                part.apply_translation(((group * (BAR_COUNT - 2) + i) * BAR_PITCH, 0, depth))
                parts.append(part)
        self.assertEqual(find_parts(soup.concatenate(parts)), [])

    def test_solid_slab_has_no_unit(self):
        self.assertEqual(find_parts(soup.box((BAR_COUNT * BAR_PITCH, BAR_HEIGHT, BAR_DEPTH))), [])

    def test_fully_masked_quad_is_a_unit_without_bars(self):
        shape = soup.Soup(np.column_stack([emit.QUAD_CORNERS, np.zeros(len(emit.QUAD_CORNERS))]), emit.QUAD_TRIANGLES)
        groups = find_parts(shape, dropped=True)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].bars, 0)
        np.testing.assert_array_equal(groups[0].triangles, np.arange(len(shape.faces)))

    def source_fixture(self, *, masked=False, wall=False, phase_shift=0., stripe_kept=STRIPE_KEPT, offsets=(0.,)):
        if masked:
            p = (emit.QUAD_CORNERS - 0.5) * [BAR_COUNT * BAR_PITCH, BAR_HEIGHT]
            shape = soup.concatenate([soup.Soup(np.column_stack([p + [x, 0.], np.zeros(len(p))]), emit.QUAD_TRIANGLES)
                                      for x in offsets])
        else:
            shape = railing()
        count = len(shape.faces)
        if wall:
            slab = soup.box((BAR_COUNT * BAR_PITCH, BAR_HEIGHT, BAR_DEPTH))
            slab.apply_translation((0, 0, -BAR_HEIGHT))
            shape = soup.concatenate([shape, slab])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = pathlib.Path(directory.name)
        uv = shape.vertices[:, :2] / [BAR_COUNT * BAR_PITCH, BAR_HEIGHT] + 0.5
        uv[:, 0] += phase_shift / BAR_COUNT
        if masked and wall:
            uv[len(offsets) * len(emit.QUAD_CORNERS):] = [0.5 / BAR_COUNT, 0.5]
        path = leaf_import(root, shape.vertices, shape.faces, uv)
        rgba = np.full((STRIPE_TEXELS, BAR_COUNT * STRIPE_TEXELS, 4), 255, np.uint8)
        if masked:
            stripe_start = (STRIPE_TEXELS - stripe_kept) // 2
            phase = (np.arange(rgba.shape[1]) - stripe_start) % STRIPE_TEXELS
            rgba[:, phase >= stripe_kept, 3] = 0
        Image.fromarray(rgba).save(root / 'leaf.png')
        return card_settings(path), count

    def bake_masks(self, *, masked):
        settings, count = self.source_fixture(masked=masked)
        source = load_source(settings)
        keep, _ = triangle_mask(source.p, source.uv, source.tri_v, source.tri_t, source.tri_m,
                                source.textures, settings.alpha_keep)
        self.assertEqual(int(keep[:count].sum()), 0 if masked else count)
        settings.variants[0].triangles = len(source.tri_v) - 1
        views = ProbeViews(np.array([[0., 0., PROBE_DISTANCE, 0., 0., -1.]]), [], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views):
            accepted, _ = emit.carded(source, settings, None, {})
        self.assertEqual(len(accepted), 1)
        _, shape, report = accepted[0]
        self.assertEqual(report['kind'], 'unit')
        fresh = load_source(settings)
        match = shape['rule']['match']
        np.testing.assert_array_equal(camera_hidden(fresh, settings, hidden_cards=[match]),
                                      np.arange(len(fresh.tri_v)) < count)
        self.assertEqual(len(shape['tris']), len(emit.QUAD_TRIANGLES))
        self.assertEqual(len(shape['pages']), 1)
        page, = shape['pages']
        uv = shape['vertex_uvs'] / emit.UV_SCALE
        lo, hi = np.floor(uv.min(axis=0)).astype(int), np.floor(uv.max(axis=0)).astype(int) + 1
        mask = np.asarray(page.levels[0], dtype=bool)
        x, y = (lo + hi) // 2
        for line in (mask[y, lo[0]:hi[0]], mask[lo[1]:hi[1], x]):
            runs = np.count_nonzero(np.diff(np.r_[False, line].astype(int)) == 1)
            if runs == BAR_COUNT:
                break
        self.assertEqual(runs, BAR_COUNT)
        shares = []
        for level, bits in enumerate(page.levels):
            a = lo >> level
            b = (hi + (1 << level) - 1) >> level
            # Use the middle half horizontally and vertically so rails and page padding cannot hide lost bars.
            inset = (b - a) // 4
            (x0, y0), (x1, y1) = a + inset, b - inset
            share = np.asarray(bits)[y0:y1, x0:x1].mean()
            self.assertTrue(0 < share < 1)
            shares.append(share)
        for previous, current in zip(shares, shares[1:]):
            self.assertAlmostEqual(current, previous, delta=DITHER_TOLERANCE)

    @needs_llvm
    def test_opaque_railing_bakes_twelve_runs_and_coverage_mips(self):
        self.bake_masks(masked=False)

    @needs_llvm
    def test_alpha_quad_bakes_twelve_runs_under_reduced_budget(self):
        self.bake_masks(masked=True)

    @needs_llvm
    def test_subpixel_railing_keeps_off_centre_hits(self):
        # A pitch spans one panel pixel. Its stripe hits a quarter-pixel ray but misses the centre.
        settings, _ = self.source_fixture(masked=True, phase_shift=0.25, stripe_kept=STRIPE_TEXELS // 4)
        source = load_source(settings)
        self.assertEqual(len(decide.source_units(source, settings.alpha_keep)), 1)
        panel, _, _ = emit.bake_inputs()
        distance = BAR_PITCH * emit.focal_px(*panel, FACE_LENS)
        poses = np.array([[x, 0., distance, 0., 0., -1.] for x in (-BAR_PITCH, BAR_PITCH)])
        views = ProbeViews(poses, poses[:1], {'spacing': distance})
        with patch.object(emit.probes, 'select', return_value=views):
            accepted, reports = emit.carded(source, settings, None, {})
        self.assertEqual(len(accepted), 1, reports)
        report = accepted[0][2]
        self.assertEqual(report['kind'], 'unit')
        self.assertEqual(report['covered'], report['held_out']['recall'])
        self.assertEqual(report['spill'], 1 - report['held_out']['precision'])

    def test_masked_part_of_mixed_object_requires_its_own_card(self):
        settings, count = self.source_fixture(masked=True, wall=True)
        source = load_source(settings)
        units = decide.source_units(source, settings.alpha_keep)
        self.assertEqual(len(units), 1)
        np.testing.assert_array_equal(units[0].triangles, np.arange(count))
        job, = albedo_jobs(settings)
        with patch.object(emit, 'carded', return_value=([], {})):
            with self.assertRaisesRegex(SettingsError, 'zero triangles: leaf_object'):
                mesh_import.bake_geometry(job, None)

    def test_masked_part_floor_covers_both_split_axes(self):
        side = CARD_MAX_SIDE + BAR_PITCH
        points = np.column_stack([emit.QUAD_CORNERS * side, np.zeros(len(emit.QUAD_CORNERS))])
        unit, = find_parts(soup.Soup(points, emit.QUAD_TRIANGLES), dropped=True)
        self.assertEqual(decide.unit_triangle_cap(unit, 1, len(unit.triangles)), 4 * len(emit.QUAD_TRIANGLES))

    @needs_llvm
    def test_matched_parts_bake_once_when_one_is_out_of_view(self):
        span = BAR_COUNT * BAR_PITCH
        settings, _ = self.source_fixture(masked=True, offsets=(-span - BAR_PITCH, 0., 4 * span))
        source = load_source(settings)
        views = ProbeViews([[0., 0., PROBE_DISTANCE, 0., 0., -1.]], [], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views), patch.object(emit, 'pack_pages',
                                                                                 wraps=emit.pack_pages) as pack:
            accepted, _ = emit.carded(source, settings, None, {})
        self.assertEqual(pack.call_count, 1)
        self.assertEqual(len(accepted), 1)
        group, shape, _ = accepted[0]
        self.assertEqual(len(group.copies), 2)
        self.assertEqual(shape['rule']['match']['unit'], [['leaf_object', 0], ['leaf_object', 1]])

    @needs_llvm
    def test_only_never_seen_masked_parts_can_stay_dropped(self):
        settings, _ = self.source_fixture(masked=True, wall=True)
        job, = albedo_jobs(settings)
        eye = np.array([0., 0., PROBE_DISTANCE])
        region = np.array([-eye - BAR_DEPTH, -eye + BAR_DEPTH])
        scene = SimpleNamespace(region=region, camera=SimpleNamespace(component=SimpleNamespace(near_z=BAR_DEPTH)))
        with patch.object(emit, 'carded', return_value=([], {})):
            mesh_import.bake_geometry(job, scene)
            scene.region = region + 2 * eye
            with self.assertRaisesRegex(SettingsError, 'zero triangles: leaf_object'):
                mesh_import.bake_geometry(job, scene)

    def test_unit_match_resolves_only_its_triangles_on_fresh_load(self):
        settings, count = self.source_fixture(wall=True)
        source = load_source(settings)
        unit, = [group for group in decide.candidates(source, settings, {}) if getattr(group, 'unit', None) is not None]
        fresh = load_source(settings)
        expected = np.arange(len(fresh.tri_v)) < count
        match = {'unit': [[source.object_names[int(source.tri_o[unit.triangles[0]])], 0]]}
        np.testing.assert_array_equal(decide.replaced_triangles(fresh, [match]), expected)
        np.testing.assert_array_equal(camera_hidden(fresh, settings, hidden_cards=[match]), expected)

    def test_bake_refuses_a_unit_and_material_card_claiming_one_triangle(self):
        settings, _ = self.source_fixture()
        source = load_source(settings)
        unit, = decide.unit_candidates(source, settings, {})
        owner = source.object_names[unit.owner(unit.copies[0])]
        unit_shape = dict(rule=dict(match={'unit': [[owner, 0]]}))
        material_shape = dict(rule=dict(match={'material': source.names[unit.material]}))
        report = dict(drawn=len(emit.QUAD_TRIANGLES), triangles=len(emit.QUAD_TRIANGLES))
        material = decide.CardGroup(unit.material, None, unit.copies, unit.triangles)
        accepted = [(material, material_shape, report), (unit, unit_shape, report)]
        job, = albedo_jobs(settings)
        with patch.object(emit, 'carded', return_value=(accepted, {})), patch.object(mesh_import, 'shade_cards'):
            with self.assertRaisesRegex(SettingsError, 'source triangle 0.*already owned.*material card.*unit card'):
                mesh_import.bake_geometry(job, None)

    def test_default_mask_texture_page_bytes(self):
        bits = np.zeros((16, 16), bool)
        bits[:4, :4] = np.eye(4, dtype=bool)
        bits[4:6, 2:4] = True
        bits[:, 6] = True
        expected = bytes.fromhex('010002000403ffffff000000140000001c000000000000008080800041004200440048004c004c'
                                 '004000400040004000400040004000400040004000090a0a08080808082322')
        self.assertEqual(texture_asset.pack_ltex(texture_asset.mask_texture(bits, 3)), expected)

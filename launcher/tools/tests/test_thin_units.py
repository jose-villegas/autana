"""Synthetic thin units from connected source parts through shared MASK1 pages."""

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from asset.asset_pack import PackError
from r3d import mesh_bundle, mesh_import, reference_render
from r3d.cards import (CARD_FALLBACK_SHARE, CARD_MATCH_EXCLUDE_UNITS, CARD_MAX_SIDE, CARD_SPILL_MAX,
                       decide, emit)
from r3d.cards.units import UNIT_BARS_MIN, find_units
from r3d.fit.held_parts import PINNED
from r3d.import_settings import SettingsError, albedo_jobs, lfs_pointer_oid
from r3d.light import triangle_mask
from r3d.mesh_source import load_source
from r3d.obj import alpha_tested
from r3d.reference_render import camera_hidden
from r3d.reference_set import reference_inputs
from r3d.texture import texture_asset
from r3d.thin import AGGREGATE_PIECES_MIN
from r3d.views.probes import FACE_LENS, ProbeViews
from tests import soup
from tests.r3d_env import have_llvm, needs_llvm
from tests.test_cards import profitable_cards, card_settings, leaf_import
from tests.test_thin_curves import cylinder


BAR_COUNT = 12
BAR_PITCH = 6.
BAR_WIDTH = 2.4
BAR_HEIGHT = 30.
BAR_DEPTH = 0.15
PICKET_COUNT = 8
PICKET_SIZE = (25.5, 124.7, 5.6)
ORNAMENT_SIZE = (15.8, 16.6, 3.5)
RAIL_GAP = 0.2
STRIPE_TEXELS = 16
STRIPE_KEPT = 6
PROBE_DISTANCE = 112.
DITHER_TOLERANCE = 1 / 16


def railing(*, end_clearance=0., count=BAR_COUNT, pitch=BAR_PITCH, size=(BAR_WIDTH, BAR_HEIGHT, BAR_DEPTH)):
    width, height, depth = size
    parts = []
    for i in range(count):
        part = soup.box(size)
        part.apply_translation(((i + 0.5 - count / 2) * pitch - end_clearance / 2, 0, 0))
        parts.append(part)
    for sign in (-1, 1):
        rail = soup.box((count * pitch + end_clearance, width, depth))
        rail.apply_translation((0, sign * (height / 2 + width / 2 + RAIL_GAP), 0))
        parts.append(rail)
    return soup.concatenate(parts)


def find_parts(shape, *, dropped=False):
    count = len(shape.faces)
    return find_units(shape.vertices, shape.faces, np.zeros(count, int), np.full(count, dropped))


BISTRO = pathlib.Path(__file__).resolve().parents[2] / "demo/bistro/source/bistro.obj"
BARRIER_COPIES = 5
BARRIER_PANEL_TRIANGLES = 472
BARRIER_MEMBERS = 16


def welded_frame(depth=BAR_DEPTH):
    parts = []
    for i in range(2 * BAR_COUNT - 1):
        width = BAR_WIDTH if i % 2 == 0 else BAR_PITCH
        x = i // 2 * (BAR_WIDTH + BAR_PITCH) + (BAR_WIDTH if i % 2 else 0)
        for y in (-1, 0, 1):
            if not y and i % 2:
                continue
            piece = soup.box((width, BAR_WIDTH if y else BAR_HEIGHT, depth))
            piece.apply_translation((x + width / 2, y * (BAR_HEIGHT + BAR_WIDTH) / 2, 0))
            parts.append(piece)
    return soup.concatenate(parts)


class StripTests(unittest.TestCase):
    def test_strip_breaks_stop_at_a_perfect_fit_or_picture_width(self):
        from r3d.cards.strip import breaks
        from r3d.cards.units import along_outline, arc_stations

        straight = np.array([[0., 0., 0.], [1., 0., 0.], [2., 0., 0.]])
        kink = np.vstack([straight, [2., 0., 1.], [2., 0., 2.], [2., 0., 3.]])
        for path, width, expected in ((straight, 5, [[0, 5]]), (kink, 5, [[0, 5], [0, 2, 5]]),
                                      (kink, 2, [[0, 2], [0, 1, 2]])):
            with self.subTest(path=path, width=width):
                pieces = list(breaks(path, 0., arc_stations(path)[-1], width))
                self.assertEqual([cuts.tolist() for cuts, _ in pieces], expected)
                if width == 5:
                    distance, residual = along_outline(path, pieces[-1][1])
                    np.testing.assert_allclose(residual, 0.)
                    np.testing.assert_allclose(distance, arc_stations(path))

    def test_uniform_split_beats_the_first_maximum_on_a_plateau(self):
        from r3d.cards.strip import breaks, outline_at
        from r3d.cards.units import along_outline, arc_stations

        path = np.array([[0., 0., 0.], [1., 0., 1.], [2., 0., 1.], [3., 0., 0.]])
        width = 12
        end = arc_stations(path)[-1]
        samples = outline_at(path, np.linspace(0., end, width + 1))
        first = along_outline(samples, path[[0, -1]])[1].argmax()
        cuts, knots = list(breaks(path, 0., end, width))[1]
        np.testing.assert_array_equal(cuts, [0, width // 2, width])
        self.assertLess(along_outline(samples, knots)[1].max(),
                        along_outline(samples, samples[[0, first, -1]])[1].max())

    def test_strip_rate_tie_and_mirrored_storage(self):
        from r3d.cards.strip import select_strip

        copies = tuple(SimpleNamespace(mirrored=mirror) for mirror in (False, True, False))
        group = decide.CardGroup(0, None, copies, np.arange(len(emit.QUAD_TRIANGLES)))
        side = 1 << texture_asset.MASK1_SIZE_LOG2_MIN
        page = texture_asset.mask_texture(np.ones((side, side), bool), 1)
        options = []
        for count, error in ((2, 0.), (1, 1.)):
            tris = np.tile(emit.QUAD_TRIANGLES, (count, 1))
            shape = dict(tris=tris, masks=[page] * count, pages=[page], rule=dict(match=count), shift_px=0.)
            options.append((len(tris) * len(copies), error, shape))
        fine, cheap = options
        tie = (cheap[1] - fine[1]) / (fine[0] - cheap[0])
        for rate, expected in ((0., fine), (tie, cheap), (2 * tie, cheap)):
            with self.subTest(rate=rate):
                shape, report = {}, {}
                self.assertEqual(select_strip(group, shape, report, options, rate), expected[:2])
                self.assertEqual(report['drawn'], expected[0])
                self.assertEqual(report['triangles'], len(expected[2]['tris']) * 2)
                self.assertEqual(report['texture_bytes'], len(texture_asset.pack_ltex(page)) * 2)


class LatticeTests(unittest.TestCase):
    def test_floor_refines_merged_openings_or_returns_the_whole_lattice(self):
        from dataclasses import replace
        from r3d.cards import fidelity

        mesh = welded_frame()
        unit, = find_parts(mesh)
        p, t = mesh.vertices, mesh.faces
        front = t[np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])[:, 2] > 0]
        centres = p[front].mean(axis=1)
        second = BAR_PITCH + BAR_WIDTH + BAR_WIDTH / 2
        merged = front[(abs(centres[:, 0] - second) > BAR_WIDTH / 2) | (abs(centres[:, 1]) > BAR_HEIGHT / 2)]
        self.assertLess(len(merged), len(front))
        transposed = replace(unit, axes=unit.axes[:, [1, 0, 2]], extents=unit.extents[[1, 0, 2]])
        for lattice in (unit, transposed):
            for finer, expected in ((front, front), (merged, t)):
                levels = [merged] + [finer] * fidelity.FLOOR_REFINE_STEPS
                with self.subTest(axes=lattice.axes, fine=len(finer)), patch.object(
                        fidelity, 'level', side_effect=levels) as level:
                    _, _, faces, _ = fidelity.member_floor(p, p, t, 0, lattice, fidelity.FLOOR_SHARE)
                    np.testing.assert_array_equal(faces, expected)
                    self.assertGreater(level.call_count, 1)
                    self.assertLess(level.call_args_list[1].args[2], level.call_args_list[0].args[2])

    def test_lattice_members_read_across_the_transposed_mask(self):
        from r3d.cards.units import lattice_members

        pitch = STRIPE_TEXELS
        across = pitch * BAR_COUNT
        along = across // 2
        mask = np.broadcast_to((np.arange(across) % pitch < STRIPE_KEPT)[:, None], (across, along))
        self.assertIsNone(lattice_members(mask, along, across))
        self.assertEqual(lattice_members(mask.T, across, along), (BAR_COUNT, STRIPE_KEPT))

    def test_a_long_member_cannot_absorb_a_one_quad_neighbour(self):
        from r3d.cards import fidelity

        long = soup.box((BAR_WIDTH, BAR_HEIGHT, BAR_DEPTH))
        short = np.column_stack([emit.QUAD_CORNERS + BAR_PITCH, np.zeros(len(emit.QUAD_CORNERS))])
        p = np.vstack([long.vertices, short])
        t = np.vstack([long.faces, emit.QUAD_TRIANGLES + len(long.vertices)])
        labels = np.zeros(len(t), int)
        src = SimpleNamespace(p=p, tri_v=t, tri_t=t, tri_m=labels, tri_o=labels)
        with patch.object(fidelity, 'level') as simplify:
            _, _, faces, _ = fidelity.member_floor(short, short, emit.QUAD_TRIANGLES, 0, None, fidelity.FLOOR_SHARE)
            simplify.assert_not_called()
            np.testing.assert_array_equal(faces, emit.QUAD_TRIANGLES)
        with patch.object(fidelity, 'albedo_at', return_value=np.ones_like(p)), patch.object(
                fidelity, 'member_floor', wraps=fidelity.member_floor) as floor:
            mesh, _ = fidelity.geometry_arm(src, SimpleNamespace(unit=None), np.arange(len(t)), fidelity.FLOOR_SHARE)
        self.assertEqual(sorted(len(call.args[2]) for call in floor.call_args_list),
                         [len(emit.QUAD_TRIANGLES), len(long.faces)])
        drawn = mesh.positions[mesh.tris]
        small = drawn[(drawn[:, :, 0] >= BAR_PITCH).all(axis=1)]
        np.testing.assert_array_equal(small, short[emit.QUAD_TRIANGLES])

    def test_welded_lattice_uses_its_plane(self):
        shape = welded_frame()
        unit, = find_parts(shape)
        self.assertTrue(unit.lattice)
        self.assertTrue(unit.is_row)
        np.testing.assert_array_equal(unit.triangles, np.arange(len(shape.faces)))
        self.assertAlmostEqual(2 * unit.extents[2], BAR_DEPTH)

    def test_solid_plate_deep_frame_and_box_stay_geometry(self):
        for shape in (soup.box((BAR_HEIGHT, BAR_HEIGHT, BAR_DEPTH)), welded_frame(BAR_HEIGHT),
                      soup.box((BAR_HEIGHT,) * 3)):
            self.assertEqual(find_parts(shape), [])

    def test_opening_owns_the_entire_welded_frame(self):
        frame = welded_frame()
        lo, hi = frame.vertices.min(axis=0), frame.vertices.max(axis=0)
        centre = (hi + lo) / 2
        walls = []
        for axis in (0, 1):
            for sign in (-1, 1):
                size = hi - lo
                size[axis] = BAR_PITCH
                wall = soup.box(size)
                offset = centre.copy()
                offset[axis] += sign * (hi[axis] - lo[axis] + BAR_PITCH) / 2
                wall.apply_translation(offset)
                walls.append(wall)
        window = soup.concatenate([frame, *walls])
        owners = np.arange(len(window.faces)) >= len(frame.faces)
        src = SimpleNamespace(p=window.vertices, tri_v=window.faces, tri_o=owners.astype(int),
                              tri_m=np.zeros(len(owners), int), textures=[None], object_names=['window', 'wall'])
        unit, = decide.source_units(src, None)
        self.assertTrue(unit.lattice)
        owned = np.zeros(len(owners), bool)
        owned[unit.triangles[0]] = True
        with contextlib.redirect_stderr(io.StringIO()) as capture:
            self.assertEqual(decide.source_units(src, None, owned=owned), [])
        self.assertIn("lattice: window part 0 left to opening capture, 1 rows", capture.getvalue())

    def test_bistro_lattices_and_shared_barrier_without_the_planter(self):
        from collections import Counter
        from r3d.import_settings import load_import_settings

        if not BISTRO.is_file() or lfs_pointer_oid(BISTRO) is not None:
            self.skipTest("Bistro source unavailable")
        settings = load_import_settings(BISTRO.parents[1] / "bistro.import.toml")
        src = load_source(settings, np.float32)
        lattices = [u for u in decide.source_units(src, settings.alpha_keep) if u.lattice]
        copies = list(decide.unit_copies(src, lattices))
        found = Counter(src.object_names[c.owner] for c in copies)
        barriers = [name for name in src.object_names if 'Paris_SidewalkBarrier_01A' in name]
        self.assertEqual(len(barriers), BARRIER_COPIES)
        expected = Counter(barriers)
        expected.update({'Bistro_Research_Exterior_Paris_MainBalcony_01_6103': 2,
                         'Bistro_Research_Exterior_paris_building_10_5471': 1,
                         'Bistro_Research_Exterior_paris_building_10_3__5535': 1})
        self.assertEqual(found, expected, (found - expected, expected - found))
        indexed = {i: c for i, c in enumerate(copies) if src.object_names[c.owner] in barriers}
        group, = decide.unit_candidates(src, indexed)
        self.assertEqual(len(group.prototypes()), 1)
        self.assertEqual(len(group.copies), BARRIER_COPIES)
        for copy in indexed.values():
            self.assertEqual(len(copy.unit.triangles), BARRIER_PANEL_TRIANGLES)
            self.assertEqual(copy.unit.bars, BARRIER_MEMBERS)
        if have_llvm():
            from r3d.geometry import compact
            from r3d.mesh_source import with_triangles

            rows = np.isin(src.tri_o, [c.owner for c in indexed.values()])
            p, t = compact(src.p, src.tri_v[rows])
            isolated = with_triangles(src, t, src.tri_t[rows], src.tri_m[rows], p=p, tri_o=src.tri_o[rows])
            centre, normal = group.unit.centre, group.unit.axes[:, 2]
            distance = np.linalg.norm(group.unit.extents) * 2
            eye = centre + distance * normal
            views = ProbeViews([np.r_[eye, -normal]], [np.r_[eye + group.unit.axes[:, 0] * BAR_HEIGHT, -normal]],
                               {'spacing': distance})
            job, = albedo_jobs(settings)
            with patch.object(emit.probes, 'select', return_value=views):
                plan = mesh_import.selection.select_source(job, None, isolated, alpha_tested(src.textures), carve=False)
            report = plan.reports[src.names[group.material]]
            self.assertEqual(report['candidate_triangles'], len(emit.QUAD_TRIANGLES))
            self.assertGreaterEqual(report['geometry_drawn'], group.unit.bars * BARRIER_COPIES)
            self.assertEqual(report['accepted'], report['card_de'] - report['geometry_de'] <
                             report['rate'] * (report['geometry_drawn'] - len(emit.QUAD_TRIANGLES) * BARRIER_COPIES))
            if not report['accepted']:
                rest = mesh_import.selection.rest_geometry(job, None, isolated, plan, carve=False,
                                                           recorder=mesh_import.NULL_RECORDER)
                self.assertEqual((rest.shown[-1] == PINNED).sum(), report['held_triangles'])



class ThinUnitTests(unittest.TestCase):
    def test_only_resolved_row_members_get_a_floor_including_two_face_bars(self):
        from dataclasses import replace
        from r3d.cards.bake import KEEP_ANY_COVERAGE
        from r3d.poses import focal_px
        from r3d.source.selection import bar_floors

        mesh = railing()
        unit, = find_parts(mesh)
        t = mesh.faces
        rows = np.arange(len(t))
        owners = np.zeros(len(t), int)
        side = emit.probes.PROBE_FACE
        distance = BAR_WIDTH * focal_px(side, side, FACE_LENS) / KEEP_ANY_COVERAGE
        for scale, row, expected in ((2, True, False), (.5, False, False), (.5, True, True)):
            pose = np.array([0., 0., distance * scale, 0., 0., -1.])
            views = ProbeViews([pose], [], {})
            short = unit.members[0][-len(emit.QUAD_TRIANGLES):]
            candidate = replace(unit, bars=unit.bars if row else 0, members=(short, *unit.members[1:]))
            held = np.zeros(len(t), bool)
            plan = SimpleNamespace(units=[candidate], returned=held.copy(), bar_views=lambda: (views, side))
            bars = list(bar_floors(plan, rows, mesh.vertices, t, owners, owners, held, ~held))
            self.assertEqual(bool(bars), expected)
            if expected:
                self.assertEqual(len(bars), len(candidate.members) - 1)
                for _, faces, *_ in bars:
                    self.assertEqual(len(faces), len(emit.QUAD_TRIANGLES))
            self.assertEqual(held[short].all(), expected)

    def test_bar_floor_uses_the_member_even_with_a_wall_at_the_midplane(self):
        from r3d.objects import stand_ins

        box = soup.box((BAR_WIDTH, BAR_HEIGHT, BAR_DEPTH))
        rectangle, faces = stand_ins.rectangle(np.zeros(3), np.eye(3)[[2, 0, 1]],
                                                box.vertices.min(axis=0)[[2, 0, 1]],
                                                box.vertices.max(axis=0)[[2, 0, 1]])
        faces = faces[:len(emit.QUAD_TRIANGLES)]
        p = np.vstack([box.vertices, rectangle])
        colours = np.zeros_like(p)
        colours[:len(box.vertices), 0] = 1.
        colours[len(box.vertices):, 1] = 1.
        t = np.vstack([box.faces, faces + len(box.vertices)])
        src = SimpleNamespace(p=p, tri_v=t, tri_m=np.zeros(len(t), int), tri_o=np.zeros(len(t), int),
                              uv=None, tri_t=None, textures=[None], names=['paint'], materials={}, colors=colours)
        wall = mesh_import.albedo_at(src, rectangle, np.zeros(len(rectangle)), 0)
        np.testing.assert_array_equal(wall, colours[len(box.vertices):])
        bars = [(rectangle, faces, np.arange(len(box.faces)))]
        (_, rgb, _, _), _ = mesh_import.shade_bars(src, bars, SimpleNamespace(bake=None), None, None, None)
        expected = np.tile([stand_ins.RGB_MAX, 0, 0], (len(rectangle), 2))
        np.testing.assert_array_equal(rgb, expected)

    @needs_llvm
    def test_bar_rectangle_budget_and_sidedness_survive_allocation(self):
        settings, count = self.source_fixture()
        settings.simplify = SimpleNamespace(dense_edge=BAR_HEIGHT, colour_deviation=1., seal_seams=False)
        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = count - 1
        job.renderer.fit = SimpleNamespace()
        pose = np.array([0., 0., PROBE_DISTANCE, 0., 0., -1.])
        views = ProbeViews([pose], [], {})
        with patch.object(emit, 'carded', return_value=([], {})), \
                patch.object(mesh_import.selection, 'probe_views', return_value=views):
            geometry = mesh_import.bake_geometry(job, None)
        expected = BAR_COUNT * len(emit.QUAD_TRIANGLES)
        self.assertEqual(geometry.mesh_report['bar_triangles'], expected)
        self.assertTrue(geometry.tri_double[-expected:].all())
        from r3d.appearance_simplify import start_mesh
        from r3d.fit import held_parts

        with tempfile.TemporaryDirectory() as folder:
            mesh_import.write_baked(job, None, folder, "bars", geometry)
            start = start_mesh(pathlib.Path(folder) / "bars.bundle")
        self.assertEqual(int((start.held[:, 0] >= 0).sum()), expected)
        held_parts.check(start, start)
        doubled = start._replace(tris=np.tile(start.tris, (2, 1)), double=np.tile(start.double, 2))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            held_parts.check(start, doubled)
        with self.assertRaisesRegex(ValueError, "held"):
            held_parts.check(start, start._replace(points=start.points * 1.2))
        held_parts.check(start, start._replace(rgb=start.rgb + .2))
        self.assertEqual(geometry.mesh_report['scene_total'], len(geometry.tris))
        self.assertGreaterEqual(geometry.mesh_report['object_triangles'][0]['triangles'], expected)

    @needs_llvm
    def test_coincident_grids_leave_one_card_and_no_rest_twin(self):
        settings, count = self.source_fixture()
        job, = albedo_jobs(settings)
        path = settings.source["path"]
        text = path.read_text()
        grid = text[text.index("o leaf_object"):text.index("o solid_object")]
        path.write_text(text + "\n" + grid.replace("leaf_object", "other"))
        src = load_source(settings)
        self.assertEqual(len(src.tri_v), 2 * count + 1)

        def winner(source, config, scene, rules, **options):
            group, = decide.unit_candidates(source, dict(enumerate(decide.unit_copies(source, options['units']))))
            shape, report = self.quad_fit(source, config, group)
            return [(group, shape, report)], {}

        with patch.object(emit, 'carded', winner):
            plan = mesh_import.selection.select_source(job, None, src, None, carve=False)
        self.assertEqual(plan.ownership.claimed.sum(), count)
        self.assertEqual(len(plan.accepted[0][0].copies), 1)
        rest = mesh_import.selection.rest_geometry(job, None, plan.source, plan, carve=False,
                                                   recorder=mesh_import.NULL_RECORDER)
        self.assertEqual(len(rest.shown[0]), 1)
        ref = reference_render.lit_source(job, None, lit=False, hide_cards=True,
                                          hidden_cards=[plan.accepted[0][1]['rule']['match']])
        self.assertEqual(len(ref.tri_v), count + 1)
        self.assertEqual(ref.camera_hidden.sum(), count)

    def test_partial_twin_drops_early_only_for_matching_surface_materials(self):
        from r3d.mesh_source import with_triangles

        settings, count = self.source_fixture()
        src = load_source(settings)
        faces = slice(0, len(emit.QUAD_TRIANGLES))
        for layered in (False, True):
            with self.subTest(layered=layered):
                material = src.tri_m[-1] if layered else src.tri_m[0]
                ids = np.full(len(src.tri_v[faces]), len(src.object_names))
                twin = with_triangles(src, np.vstack([src.tri_v, src.tri_v[faces]]),
                                      np.vstack([src.tri_t, src.tri_t[faces]]),
                                      np.r_[src.tri_m, np.full_like(ids, material)], tri_o=np.r_[src.tri_o, ids],
                                      object_names=[*src.object_names, 'partial'])
                unique, _ = mesh_import.selection.unique_source(twin, settings)
                self.assertEqual(len(unique.tri_v), count + 1 + (len(ids) if layered else 0))
                with patch.object(mesh_import, 'load_source', return_value=twin):
                    settings.cards = None
                    job, = albedo_jobs(settings)
                    self.assertEqual(len(mesh_import.bake_geometry(job, None).tris), count + 1)

    def test_irregular_stock_does_not_reserve_separate_floors(self):
        mesh = railing()
        unit, = find_parts(mesh)
        for member in unit.members[::2]:
            ids = np.unique(mesh.faces[member])
            x = mesh.vertices[ids, 0]
            mesh.vertices[ids, 0] = x.mean() + (x - x.mean()) / UNIT_BARS_MIN
        mixed, = find_parts(mesh)
        self.assertEqual(mixed.bars, BAR_COUNT)
        self.assertFalse(mixed.members)

    def test_planar_pickets_share_one_unit_with_both_rails(self):
        mesh = railing(count=PICKET_COUNT, pitch=2 * PICKET_SIZE[0], size=PICKET_SIZE)
        groups = find_parts(mesh)
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0].bars, groups[0].planar), (0, PICKET_COUNT))
        np.testing.assert_array_equal(groups[0].triangles, np.arange(len(mesh.faces)))
        source = SimpleNamespace(tri_m=np.zeros(len(mesh.faces), int))
        self.assertTrue(decide.barred_triangles(source, groups).all())

    def test_bars_and_pickets_share_the_row_minimum(self):
        parts = []
        for i in range(UNIT_BARS_MIN):
            part = soup.box(PICKET_SIZE if i else (BAR_WIDTH, PICKET_SIZE[1], BAR_DEPTH))
            part.apply_translation((i * 2 * PICKET_SIZE[0], 0, 0))
            parts.append(part)
        unit, = find_parts(soup.concatenate(parts))
        self.assertEqual((unit.bars, unit.planar), (1, UNIT_BARS_MIN - 1))
        # The pickets make it a row, so its one bar gets a floor.
        bar, = unit.members
        np.testing.assert_array_equal(np.sort(bar), np.arange(len(parts[0].faces)))

    def test_round_bars_keep_their_count(self):
        vertices, faces = cylinder()
        parts = [soup.Soup(vertices + [i * BAR_PITCH, 0, 0], faces) for i in range(BAR_COUNT)]
        unit, = find_parts(soup.concatenate(parts))
        self.assertEqual(unit.bars, BAR_COUNT)
        self.assertEqual(unit.planar, 0)

    def test_flat_ornaments_need_a_coplanar_row(self):
        parts = []
        for i in range(UNIT_BARS_MIN):
            part = soup.box(ORNAMENT_SIZE)
            part.apply_translation((i * (ORNAMENT_SIZE[0] + BAR_PITCH), 0, 0))
            parts.append(part)
        parts[-1].apply_translation((0, 0, ORNAMENT_SIZE[1]))
        self.assertEqual(find_parts(soup.concatenate(parts)), [])
        parts[-1].apply_translation((0, 0, -ORNAMENT_SIZE[1]))
        self.assertEqual(len(find_parts(soup.concatenate(parts))), 1)

    def test_parallel_pickets_in_separate_planes_do_not_make_a_row(self):
        parts = []
        for i in range(PICKET_COUNT):
            part = soup.box(PICKET_SIZE)
            part.apply_translation((0, 0, i * 2 * PICKET_SIZE[0]))
            parts.append(part)
        self.assertEqual(len(find_parts(soup.concatenate(parts))), 0)

    def test_cards_log_each_unit_once_before_matching(self):
        settings, _ = self.source_fixture(masked=True, offsets=(0., 2 * BAR_COUNT * BAR_PITCH))
        settings.cards.never = ['leaf']
        source = load_source(settings)
        with contextlib.redirect_stderr(io.StringIO()) as capture:
            decide.carded(source, settings, {}, lambda _: (None, dict(triangles=0)))
        for ordinal in range(2):
            self.assertEqual(capture.getvalue().count(f'unit leaf_object[{ordinal}]: bars=0 planar=0'), 1)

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

    def test_splits_pickets_at_a_corner_or_plane_offset(self):
        pitch = 2 * PICKET_SIZE[0]
        parts = []
        for i in range(PICKET_COUNT):
            part = soup.box(PICKET_SIZE)
            part.apply_translation(((i + 0.5) * pitch, 0, 0))
            parts.append(part)
        first = soup.concatenate(parts)
        for corner in (True, False):
            with self.subTest(corner=corner):
                second = soup.concatenate(parts)
                if corner:
                    second.vertices = second.vertices[:, [2, 1, 0]] * [1, 1, -1]
                else:
                    second.apply_translation(((PICKET_COUNT + 2) * pitch, 0, PICKET_SIZE[0]))
                groups = find_parts(soup.concatenate([first, second]))
                self.assertEqual([unit.planar for unit in groups], [PICKET_COUNT, PICKET_COUNT])
                for i, unit in enumerate(groups):
                    np.testing.assert_array_equal(unit.triangles, np.arange(len(first.faces)) + i * len(first.faces))

    @staticmethod
    def curved_fixture():
        from tests.test_thin_curves import sagging

        radius = BAR_PITCH * BAR_COUNT
        angles = np.linspace(-1., 1., BAR_COUNT)
        p, t = sagging(BAR_WIDTH / 2, 0.)
        angle = p[:, 0] / np.ptp(p[:, 0]) * 2 - 1
        rail = soup.Soup(np.column_stack([(radius + p[:, 2]) * np.sin(angle), p[:, 1] + BAR_PITCH,
                                          (radius + p[:, 2]) * np.cos(angle)]), t)

        def ornaments(path):
            parts = []
            for x, y, z in path:
                p, t = cylinder()
                p[:, 2] *= BAR_WIDTH / np.ptp(p[:, 2])
                parts.append(soup.Soup(p + [x, y, z], t))
            return parts

        path = [(radius * np.sin(a), 0., radius * np.cos(a)) for a in angles]
        return soup.concatenate([rail, *ornaments(path)]), rail, ornaments

    def test_round_repeats_follow_a_bent_rail_but_not_a_dome(self):
        mesh, rail, ornaments = self.curved_fixture()
        radius = BAR_PITCH * BAR_COUNT
        unit, = find_parts(mesh)
        self.assertEqual(len(unit.rail), len(rail.faces))
        self.assertEqual(unit.planar, BAR_COUNT)
        np.testing.assert_array_equal(unit.triangles, np.arange(len(mesh.faces)))
        path = [(radius * np.sin(a), -BAR_HEIGHT, radius * np.cos(a)) for a in np.linspace(-1., 1., BAR_COUNT)]
        combined, = find_parts(soup.concatenate([mesh, *ornaments(path)]))
        self.assertEqual(combined.repeats, 2)
        self.assertEqual(len(combined.rail), len(rail.faces))
        straight = [(i * BAR_PITCH, 0., 0.) for i in range(BAR_COUNT)]
        self.assertFalse(any(u.outline is not None for u in find_parts(soup.concatenate(ornaments(straight)))))
        ring = np.arange(BAR_COUNT) * (2 * np.pi / BAR_COUNT)
        dome = [(radius * np.cos(h) * np.sin(a), radius * np.sin(h), radius * np.cos(h) * np.cos(a))
                for h in (0., .5, 1.) for a in ring]
        self.assertFalse(any(u.outline is not None for u in find_parts(soup.concatenate(ornaments(dome)))))

    @needs_llvm
    def test_lit_strip_shares_one_picture_and_prices_its_rail(self):
        from r3d.cards import fidelity
        from r3d.import_settings import load_bake

        mesh, _, _ = self.curved_fixture()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = card_settings(leaf_import(pathlib.Path(directory.name), mesh.vertices, mesh.faces))
        settings.curves = True
        job, = albedo_jobs(settings)
        job.bake = load_bake(dict(ray_offset=.001, colour_merge_step=1))
        src = load_source(settings)
        src.textures = [None] * len(src.names)
        scene = SimpleNamespace(lights=[soup.sun(direction=(0., 0., 1.))], tonemap_white=1.,
                                indirect=SimpleNamespace(intensity=1.), camera=None)
        unit, = decide.source_units(src, settings.alpha_keep)
        group, = decide.unit_candidates(src, dict(enumerate(decide.unit_copies(src, [unit]))))
        pose = np.array([0., 0., BAR_COUNT * BAR_PITCH + PROBE_DISTANCE, 0., 0., -1.])
        views = ProbeViews([pose], [pose], dict(spacing=PROBE_DISTANCE))
        query = emit.RayQuery(src.p, src.tri_v, hit_filter=emit.AlphaTest(src, settings.alpha_keep))
        shape, report = emit.make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                                        views=views, query=query)
        self.assertEqual(len(shape['pages']), 1)
        self.assertGreater(len(shape['strips']), 1)
        for key in ('positions', 'vertex_uvs'):
            segments = shape[key].reshape(len(shape['masks']), len(emit.QUAD_CORNERS), -1)
            np.testing.assert_array_equal(segments[:-1, 1::2], segments[1:, ::2])
        report.update(match=shape['rule']['match'], drawn=len(shape['tris']))
        pricing = fidelity.CardPricing(src, settings, scene, query, job, probes=views)
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            _, scores, _, _ = fidelity.score_groups(pricing, [(group, shape, report)], [unit.triangles], [True])
        self.assertRegex(capture.getvalue(), r'rail [1-9]')
        self.assertTrue(report['equal_cost'], capture.getvalue())
        for drawn, errors in report['equal_cost'].items():
            self.assertEqual(set(errors), {'strip', 'mixed', 'geometry'})
            self.assertTrue(np.all(np.isfinite(list(errors.values()))))
            self.assertIn(f'geometry N {drawn} ', capture.getvalue())
        self.assertTrue(np.all(np.isfinite(scores[0])))
        self.assertTrue(decide.fit_passes(report), report)

        from r3d.cards import strip
        from r3d.curves import curve_format
        from r3d.lod.levels_stage import levels

        match, _ = emit.fit_match(src, group, list(group.units))
        mixed = next(strip.strips(src, group, settings.alpha_keep, emit.unit_pixel(unit, group.copies, views),
                                  match, ornaments=True))
        mixed['rails'] = strip.rail_curves(src, group, job, scene, query, None)
        report.update(match=mixed['rule']['match'], triangles=len(mixed['tris']),
                      drawn=len(mixed['tris']) + (len(mixed['rails'][0].knots) - 1) * curve_format.SEGMENT_TRIANGLES)
        mask = decide.replaced_triangles(src, [report['match']], units=[unit])
        np.testing.assert_array_equal(np.flatnonzero(mask), np.setdiff1d(unit.triangles, unit.rail))
        folder = pathlib.Path(directory.name)
        job.renderer.variant.triangles = len(src.tri_v)
        with patch.object(mesh_import, 'load_source', return_value=src), patch.object(
                emit, 'carded', return_value=([(group, mixed, report)], {})):
            baked = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertEqual(len(baked.tris), 1)
            mesh_import.write_baked(job, scene, folder, 'bars', baked)
        start = (folder / f'bars{mesh_bundle.SUFFIX}').read_bytes()
        entries, copies = mesh_bundle.decode(levels(start, 'bars', True, settings.meshlet_triangles, start=start))
        self.assertEqual(len(copies), 1)
        self.assertEqual(sum(kind == curve_format.TYPE for _, kind, _ in entries), 1)
        baked.ownership.check_bundle(entries, copies)
        damaged = [(key, kind, blob[:-1] + bytes([blob[-1] ^ 1]) if kind == curve_format.TYPE else blob)
                   for key, kind, blob in entries]
        with self.assertRaisesRegex(SettingsError, 'source claims'):
            baked.ownership.check_bundle(damaged, copies)
        for wrong in ([], copies + copies):
            with self.assertRaisesRegex(SettingsError, 'source claims'):
                baked.ownership.check_bundle(entries, wrong)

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
        if masked or phase_shift:
            stripe_start = (STRIPE_TEXELS - stripe_kept) // 2
            phase = (np.arange(rgba.shape[1]) - stripe_start) % STRIPE_TEXELS
            rgba[:, phase >= stripe_kept, 3] = 0
        Image.fromarray(rgba).save(root / 'leaf.png')
        return card_settings(path), count

    def bake_masks(self, *, masked):
        settings, count = self.source_fixture(masked=masked)
        settings.cards.never = ['leaf']
        source = load_source(settings)
        keep, _ = triangle_mask(source.p, source.uv, source.tri_v, source.tri_t, source.tri_m,
                                source.textures, settings.alpha_keep)
        self.assertEqual(int(keep[:count].sum()), 0 if masked else count)
        budget = len(source.tri_v) - 1
        views = ProbeViews(np.array([[0., 0., PROBE_DISTANCE, 0., 0., -1.]]), [], {'spacing': PROBE_DISTANCE})
        units = decide.source_units(source, settings.alpha_keep)
        group, = decide.unit_candidates(source, dict(enumerate(decide.unit_copies(source, units))))
        query = emit.RayQuery(source.p, source.tri_v, hit_filter=emit.AlphaTest(source, settings.alpha_keep))
        shape, report = emit.make_shape(source, group, settings.cards, settings.seed, settings.alpha_keep,
                                        views=views, query=query)
        self.assertTrue(decide.fit_passes(report))
        self.assertLessEqual(len(shape['tris']), decide.unit_triangle_cap(group.unit, budget, len(source.tri_v)))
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
    @profitable_cards
    def test_subpixel_railing_keeps_off_centre_hits(self):
        # A pitch spans one panel pixel. Its stripe hits a quarter-pixel ray but misses the centre.
        settings, _ = self.source_fixture(masked=True, phase_shift=0.25, stripe_kept=STRIPE_TEXELS // 4)
        settings.cards.never = ['leaf']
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

    @staticmethod
    def quad_fit(source, settings, group, *, seen_area=1.):
        objects = list(group.units) if group.unit else np.unique(source.tri_o[group.triangles]).tolist()
        match, _ = emit.fit_match(source, group, objects)
        faces = len(emit.QUAD_TRIANGLES)
        shape = dict(tris=emit.QUAD_TRIANGLES, labels=np.full(faces, group.material), rule=dict(match=match))
        report = dict(covered=1., covered_area=1., seen_area=seen_area, opaque_area=1., epsilon=settings.cards.epsilon,
                      silhouette=1., spill=0., objects_kept=objects, triangles=faces, group='leaf')
        return shape, report

    @profitable_cards
    def mixed_leaves(self, *, material_passes, unit_passes, barred=False):
        span = BAR_COUNT * BAR_PITCH
        settings, count = self.source_fixture(masked=not barred, wall=True, offsets=(0., 2 * span),
                                              phase_shift=0.5 if barred else 0.)
        settings.cards.always = ['leaf']
        source = load_source(settings)
        source.tri_m[count:] = source.names.index('solid')
        if barred:
            front = (source.p[source.tri_v, 2] > 0).all(axis=1)
            source.tri_m[front] = source.names.index('solid')
            unit, = decide.source_units(source, settings.alpha_keep)
            self.assertEqual(unit.bars, BAR_COUNT)
        cut = decide.alpha_dropped(source, settings.alpha_keep)
        self.assertTrue(cut.any())
        tried = []

        def make(group):
            unit = group.unit is not None
            tried.append('unit' if unit else 'material')
            shape, report = self.quad_fit(source, settings, group)
            passed = unit_passes if unit else material_passes
            return (shape if passed else None), report

        cards = decide.carded(source, settings, {}, make)
        job, = albedo_jobs(settings)
        with patch.object(mesh_import, 'load_source', return_value=source), patch.object(emit, 'carded', return_value=cards), \
                patch.object(mesh_import, 'shade_cards'), contextlib.redirect_stderr(io.StringIO()) as capture:
            mesh_import.bake_geometry(job, None)
        matches = [shape['rule']['match'] for _, shape, _ in cards[0]]
        claimed = decide.replaced_triangles(source, matches, keep_alpha=settings.alpha_keep)
        dropped = [line for line in capture.getvalue().splitlines() if 'dropped visible masked parts' in line]
        return tried, claimed[cut], dropped

    def test_mixed_leaves_stay_in_accepted_material(self):
        tried, claimed, dropped = self.mixed_leaves(material_passes=True, unit_passes=True)
        self.assertEqual(tried, ['material'])
        self.assertTrue(claimed.all())
        self.assertEqual(dropped, [])

    def test_rejected_mixed_leaves_are_logged_once(self):
        tried, claimed, dropped = self.mixed_leaves(material_passes=False, unit_passes=False)
        self.assertEqual(tried, ['material', 'unit'])
        self.assertFalse(claimed.any())
        self.assertEqual(dropped, [f'cards: leaf: dropped visible masked parts=2, triangles={len(claimed)}'])

    def test_masked_part_of_mixed_object_gets_fallback_card(self):
        tried, claimed, dropped = self.mixed_leaves(material_passes=False, unit_passes=True)
        self.assertEqual(tried, ['material', 'unit'])
        self.assertTrue(claimed.all())
        self.assertEqual(dropped, [])

    def foliage_and_bars(self):
        leaves = 2 * AGGREGATE_PIECES_MIN
        masked_leaves = bars = 2
        span = BAR_COUNT * BAR_PITCH
        offsets = np.r_[np.linspace(0, span / 2, leaves + masked_leaves), (2 + np.arange(bars) * 2) * span]
        settings, count = self.source_fixture(masked=True, offsets=offsets)
        settings.cards.never = ['leaf']
        settings.simplify = SimpleNamespace(dense_edge=2 * span, colour_deviation=1., seal_seams=False)
        source = load_source(settings)
        faces = len(emit.QUAD_TRIANGLES)
        kept = leaves * faces
        source.uv[np.unique(source.tri_t[:kept])] = [0.5 / BAR_COUNT, 0.5]
        source.uv[np.unique(source.tri_t[kept:count])] = [0., 0.5]
        source.tri_o[count - bars * faces:count] = source.tri_o[-1]
        for rows in np.split(source.tri_v[count - bars * faces:count], bars):
            ids = np.unique(rows)
            source.p[ids, 0] = offsets[-bars] + (source.p[ids, 0] - offsets[-bars]) * BAR_WIDTH / span
        np.testing.assert_array_equal(np.flatnonzero(decide.alpha_dropped(source, settings.alpha_keep)),
                                      np.arange(kept, count))
        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = round((masked_leaves + bars) * faces / CARD_FALLBACK_SHARE)
        return job, source, kept, masked_leaves, np.arange(count - bars * faces, count)

    def test_fallback_leaves_dense_aggregates_to_thinning_but_cards_sparse_bars(self):
        job, source, kept, masked_leaves, railing_rows = self.foliage_and_bars()
        fitted = []

        def make(src, group, *_args, **_kwargs):
            fitted.extend(copy.unit.triangles for copy in group.units.values())
            return self.quad_fit(src, job.settings, group)

        with contextlib.redirect_stderr(io.StringIO()) as capture, \
                patch.object(mesh_import, 'load_source', return_value=source), \
                patch.object(emit, 'RayQuery'), patch.object(emit, 'material_views', return_value=(None, None)), \
                patch.object(emit, 'make_shape', side_effect=make), \
                patch('r3d.source.selection.probe_views'), \
                patch('r3d.cards.fidelity.score_groups', return_value=(0., {0: (len(railing_rows), 1., 0.)}, [], [])), \
                patch.object(mesh_import.selection, 'thin', wraps=mesh_import.selection.thin) as thin, \
                patch.object(mesh_import, 'simplify', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            mesh_import.bake_geometry(job, None)
        np.testing.assert_array_equal(np.sort(np.concatenate(fitted)), railing_rows)
        skipped = masked_leaves * len(emit.QUAD_TRIANGLES)
        self.assertIn(f'cards: fallback skips {masked_leaves} units ({skipped} source triangles) '
                      'in thinned aggregates', capture.getvalue().splitlines())
        share = thin.call_args.args[3]
        np.testing.assert_array_equal(share[:kept], job.renderer.variant.triangles / len(share))
        self.assertEqual(share[-1], 1)

    @profitable_cards
    def test_reference_hides_fallback_cards_at_the_visible_thinning_ratio(self):
        job, source, kept, _, railing_rows = self.foliage_and_bars()
        job.renderer.visibility = SimpleNamespace(rounds=1)
        job.renderer.fit = SimpleNamespace(samples=1, denoise=False)
        scene = SimpleNamespace(lights=[], indirect=None, tonemap_white=1., region=None,
                                camera=SimpleNamespace(components={"camera": SimpleNamespace()}))
        inputs = reference_inputs(job, scene)
        seen = np.arange(kept + 1)
        for count in (len(seen), job.renderer.variant.triangles):
            with self.subTest(visible=count), patch.object(reference_render, 'load_source', return_value=source), \
                    patch.object(emit, 'RayQuery'), patch.object(emit, 'material_views', return_value=(None, None)), \
                    patch.object(emit, 'make_shape', side_effect=lambda src, group, *a, **kw:
                                 self.quad_fit(src, job.settings, group)), patch.object(mesh_import.selection, 'RayQuery'), \
                    patch.object(mesh_import.selection, 'visible_triangles', return_value=seen < count):
                result = reference_render.lit_source(inputs.job(), inputs.scene(), lit=False, hide_cards=True)
                expected = railing_rows if count > job.renderer.variant.triangles else np.arange(kept, railing_rows[-1] + 1)
                np.testing.assert_array_equal(np.flatnonzero(result.camera_hidden), expected)

    @profitable_cards
    def fallback_cards(self, share, *, wall=True):
        heights = (1., 1., 2., 3.)
        offsets = np.arange(len(heights)) * 2 * BAR_COUNT * BAR_PITCH
        settings, count = self.source_fixture(masked=True, wall=wall, offsets=offsets)
        settings.cards.never = ['leaf']
        source = load_source(settings)
        source.tri_m[count:] = source.names.index('solid')
        for rows, scale in zip(np.split(source.tri_v[:count], len(heights)), heights):
            source.p[np.unique(rows), 1] *= scale

        seen = {(0, 1): 12, (2,): 8, (3,): 10}

        def make(group):
            return self.quad_fit(source, settings, group, seen_area=seen[tuple(group.units)])

        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = round(share / CARD_FALLBACK_SHARE)
        with contextlib.redirect_stderr(io.StringIO()) as capture:
            cards = decide.carded(source, settings, {}, make, budget=job.renderer.variant.triangles)
            with patch.object(mesh_import, 'load_source', return_value=source), \
                    patch.object(emit, 'carded', return_value=cards), \
                    patch.object(mesh_import, 'shade_cards'):
                mesh_import.bake_geometry(job, None)
        accepted, reports = cards
        summary = [line for line in capture.getvalue().splitlines()
                   if 'fallback share=' in line or 'dropped visible masked parts' in line]
        return [tuple(group.units) for group, _, _ in accepted], reports['leaf'], summary

    def test_fallback_share_ranks_training_area_per_drawn_triangle(self):
        accepted, report, summary = self.fallback_cards(4)
        self.assertEqual(accepted, [(3,), (2,)])
        self.assertEqual((report['drawn'], report['triangles'], report['objects_kept']), (4, 4, [2, 3]))
        self.assertEqual(summary, ['cards: fallback share=4 spent=4 accepted=2 dropped=1 (4 source triangles)',
                                   'cards: leaf: dropped visible masked parts=2, triangles=4'])

    def test_fallback_share_fits_all_groups(self):
        accepted, report, summary = self.fallback_cards(8)
        self.assertCountEqual(accepted, [(0, 1), (2,), (3,)])
        self.assertEqual((report['drawn'], report['triangles'], report['copies']), (8, 6, 4))
        self.assertEqual(summary, ['cards: fallback share=8 spent=8 accepted=3 dropped=0 (0 source triangles)'])

    @profitable_cards
    def unit_scene(self, pairs, *, bad_position=False):
        offsets = np.arange(2 * pairs) * 2 * BAR_COUNT * BAR_PITCH
        settings, count = self.source_fixture(masked=True, offsets=offsets)
        settings.cards.never = ['leaf']
        source = load_source(settings)
        for index, pair in enumerate(np.split(source.tri_v[:count], pairs)):
            front, back = np.split(pair, 2)
            for faces in (front, back):
                vertices = np.unique(faces)
                source.p[vertices[-1], 0] -= BAR_PITCH
                source.p[vertices, 1] *= index + 1
            back[:] = back[:, ::-1]

        def fit(src, group, *_args, **_kwargs):
            shape, report = self.quad_fit(src, settings, group)
            first = group.copies[0]
            corners = src.p[np.unique(src.tri_v[group.triangles])] - first.position
            mask = np.ones((STRIPE_TEXELS, STRIPE_TEXELS), bool)
            card = emit.masked_shape(src.names[group.material], group.material, [corners], [np.ones_like(corners)],
                                     [mask], [dict(n=[0., 0., 1.])], side=None)
            if bad_position:
                first.position[0] = np.nan
            return card | shape, report

        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = round(count / CARD_FALLBACK_SHARE)
        with patch.object(mesh_import, 'load_source', return_value=source), patch.object(emit, 'RayQuery'), \
                patch.object(emit, 'material_views', return_value=(None, None)), patch.object(emit, 'make_shape', fit):
            return job, mesh_import.bake_geometry(job, None, carve=True)

    def test_many_mirrored_unit_pairs_write_stable_distinct_prototypes(self):
        pairs = 32
        job, geometry = self.unit_scene(pairs)
        self.assertEqual(len(geometry.shapes), pairs)
        for shape in geometry.shapes:
            self.assertEqual([copy.mirrored for copy, _ in shape['copies']], [False, True])
        orders = []
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                mesh_import.write_baked(job, None, directory, job.asset_name, geometry)
                _, rows = mesh_bundle.decode(mesh_bundle.start_file(job, directory).read_bytes())
                self.assertEqual({row['source'] for row in rows}, {'leaf_object'})
                self.assertEqual(len({row['name'] for row in rows}), 2 * pairs)
                self.assertEqual(len({row['mesh'] for row in rows}), 2 * pairs)
                orders.append({tuple(row['position']): (row['mesh'], row['name']) for row in rows})
                geometry.shapes.reverse()
        self.assertEqual(*orders)

    def test_card_stage_names_duplicate_across_groups(self):
        with patch.object(mesh_bundle, 'copy_name', side_effect=['collision', 'other', 'collision', 'last']), \
                self.assertRaisesRegex(PackError, 'duplicate.*collision.*leaf_object'):
            self.unit_scene(2)

    def test_card_stage_names_nonfinite_placement(self):
        with patch.object(mesh_bundle, 'copy_name', return_value='invalid'), \
                self.assertRaisesRegex(PackError, 'non-finite transform.*invalid.*leaf_object'):
            self.unit_scene(1, bad_position=True)

    def test_fallback_share_cannot_silently_erase_a_visible_object(self):
        with self.assertRaisesRegex(SettingsError, '^source objects emitted zero triangles: leaf_object$'):
            self.fallback_cards(1, wall=False)

    @needs_llvm
    @profitable_cards
    def test_subpixel_stripes_fit_without_spill_rejection(self):
        settings, _ = self.source_fixture(masked=True)
        settings.cards.never = ['leaf']
        source = load_source(settings)
        pitch_pixels = 2.25
        distance = BAR_PITCH * emit.focal_px(*emit.bake_inputs()[0], FACE_LENS) / pitch_pixels
        poses = np.array([[x, 0., distance, 0., 0., -1.] for x in (-BAR_PITCH, 0., BAR_PITCH)])
        views = ProbeViews(poses, [], {'spacing': distance})
        with patch.object(emit.probes, 'select', return_value=views):
            accepted, reports = emit.carded(source, settings, None, {})
        report = reports['leaf']
        minimum_coverage = 0.9
        self.assertGreater(report['covered'], minimum_coverage)
        self.assertLessEqual(report['spill'], CARD_SPILL_MAX)
        self.assertEqual(len(accepted), 1)

    @needs_llvm
    @profitable_cards
    def test_unit_scores_trace_faces_together_and_weight_them_separately(self):
        settings, _ = self.source_fixture(masked=True)
        settings.cards.never = ['leaf']
        source = load_source(settings)
        poses = np.array([[x, 0., PROBE_DISTANCE, 0., 0., -1.] for x in (0., BAR_HEIGHT, PROBE_DISTANCE)])
        views = ProbeViews(poses, [], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views):
            accepted, _ = emit.carded(source, settings, None, {})
        (group, shape, _), = accepted
        query = emit.RayQuery(source.p, source.tri_v, hit_filter=emit.AlphaTest(source, settings.alpha_keep))
        targets = decide.replaced_triangles(source, [shape['rule']['match']], keep_alpha=settings.alpha_keep)
        prediction = emit.card_prediction(source, group, shape, targets, settings.alpha_keep)

        def score(faces):
            return emit.score_views(source, group, shape, query, faces, settings.alpha_keep, FACE_LENS,
                                    targets=targets, prediction=prediction)

        singles = [score([pose]) for pose in poses]
        with patch.object(query, 'first_hits', wraps=query.first_hits) as trace:
            batch = score(poses)
        self.assertEqual(trace.call_count, 1)
        for key in ('expected', 'predicted', 'intersection', 'union'):
            self.assertEqual(batch[key], sum(row[key] for row in singles))
        self.assertEqual(batch['iou'], np.mean([row['iou'] for row in singles]))

    @needs_llvm
    def test_probe_comparison_scores_mask_holes_and_ignores_invisible_views(self):
        from r3d.cards.fidelity import CardPricing, score_groups

        settings, count = self.source_fixture(masked=True)
        src = load_source(settings)
        unit, = decide.source_units(src, settings.alpha_keep)
        group, = decide.unit_candidates(src, dict(enumerate(decide.unit_copies(src, [unit]))))
        pose = np.array([0., 0., PROBE_DISTANCE, 0., 0., -1.])
        hidden = pose.copy()
        hidden[-1] *= -1
        views = ProbeViews([pose], [hidden, pose], {'spacing': PROBE_DISTANCE})
        query = emit.RayQuery(src.p, src.tri_v, hit_filter=emit.AlphaTest(src, settings.alpha_keep))
        shape, report = emit.make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                                        views=views, query=query)
        side = emit.probes.PROBE_FACE
        with patch.object(emit.probes, 'select', return_value=views), \
                patch.object(query, 'hit_rounds', wraps=query.hit_rounds) as trace:
            pricing = CardPricing(src, settings, None, query)
            _, scores, _, _ = score_groups(pricing, [(group, shape, report)], [unit.triangles], np.array([True]))
        drawn, card, geometry = scores[0]
        self.assertEqual(drawn, count)
        self.assertLess(card, geometry)
        self.assertEqual(sum(len(call.args[0]) for call in trace.call_args_list), side ** 2)

    def slab_fits(self, outcome, *, pixel_share=.25):
        """Fit the railing with `outcome(scale)` -> (passes, triangles) standing in for the masks at each slab depth.
        Returns the shape, the report, the first fit's report and the scales tried."""
        settings, count = self.source_fixture()
        src = load_source(settings)
        units = decide.source_units(src, settings.alpha_keep)
        group, = decide.unit_candidates(src, dict(enumerate(decide.unit_copies(src, units))))
        views = ProbeViews(np.array([[0., 0., PROBE_DISTANCE, 0., 0., -1.]]), [], {'spacing': PROBE_DISTANCE})
        pixel = pixel_share * group.unit.extents[2]
        own = emit.unit_epsilon(group.unit, pixel)
        tried, reports = [], []

        def bake(*args, **_options):
            epsilon = args[7]
            scale = min((1., .25, .5, 2., 4.), key=lambda s: abs(emit.unit_epsilon(group.unit, pixel * s) - epsilon))
            tried.append(scale)
            passes, triangles = outcome(scale)
            shape = dict(tris=np.zeros((triangles, 3), int), positions=np.zeros((4, 3)), normals=np.eye(3)[[2] * 4])
            reports.append(dict(covered=1., spill=0. if passes else 1., silhouette=1., ring_iou=1., epsilon=epsilon,
                                cards=triangles // 2, triangles=triangles))
            return shape, reports[-1]

        query = SimpleNamespace(first_hits=None)
        weights = lambda _group, sampled, *_: (np.ones(len(sampled[0])), {}, None)
        with patch.object(emit, 'bake_shape', bake), patch.object(emit, 'unit_pixel', return_value=pixel), \
                patch.object(emit, 'sample_weights', weights), patch.object(emit, 'RayQuery'), \
                patch.object(emit, 'ring_views', return_value=[]), contextlib.redirect_stderr(io.StringIO()):
            shape, report = emit.make_shape(src, group, settings.cards, settings.seed, settings.alpha_keep,
                                            views=views, query=query)
        self.assertEqual(reports[0]['epsilon'], own)
        self.assertGreater(count, 8)
        return shape, report, reports[0], tried

    @needs_llvm
    def test_a_unit_that_fits_at_its_own_depth_tries_no_other(self):
        shape, report, first, tried = self.slab_fits(lambda scale: (True, 8))
        self.assertEqual(tried, [1.])
        self.assertIs(report, first)
        self.assertNotIn('slabs', shape)

    @needs_llvm
    def test_a_missed_gate_or_cap_keeps_the_passing_depth_with_the_fewest_triangles(self):
        for own in ((False, 2), (True, 10 ** 4)):
            with self.subTest(own=own):
                made = {1.: own, 2.: (True, 8), 4.: (True, 4)}
                shape, report, _, tried = self.slab_fits(made.__getitem__)
                self.assertEqual(tried, [1., 2., 4.])
                self.assertEqual((len(shape['tris']), report['triangles']), (4, 4))
                self.assertEqual([len(slab['tris']) for slab, _ in shape['slabs']], [8])

    @needs_llvm
    def test_thinner_slabs_are_tried_only_when_no_thicker_one_passes(self):
        made = {1.: (False, 2), 2.: (False, 2), 4.: (True, 10 ** 4), .5: (True, 6), .25: (True, 8)}
        shape, _, _, tried = self.slab_fits(made.__getitem__)
        self.assertEqual(tried, [1., 2., 4., .5, .25])
        self.assertEqual(len(shape['tris']), 6)
        self.assertEqual([len(slab['tris']) for slab, _ in shape['slabs']], [8])

    @needs_llvm
    def test_a_unit_no_depth_fits_reports_its_own_depth(self):
        shape, report, first, tried = self.slab_fits(lambda scale: (False, 8))
        self.assertEqual(tried, [1., 2., 4., .5, .25])
        self.assertIs(report, first)
        self.assertNotIn('slabs', shape)

    @needs_llvm
    def test_depths_past_the_units_own_are_tried_once(self):
        _, _, _, tried = self.slab_fits(lambda scale: (False, 8), pixel_share=1.)
        self.assertEqual(tried, [1., .5, .25])

    def test_the_cheapest_depth_that_pays_wins(self):
        from r3d.cards import fidelity

        geometry_error = 10.
        for errors, winner in (((9., 1., 1.), 2), ((11., 9., 1.), 4), ((11., 11., 11.), None)):
            with self.subTest(errors=errors):
                made = [(dict(tris=np.zeros((n, 3), int), error=error), dict(drawn=n, triangles=n))
                        for n, error in zip((2, 4, 6), errors)]
                (cheapest, report), *others = [(dict(shape), dict(row)) for shape, row in made]
                shape = cheapest | dict(slabs=others)
                accepted = [(SimpleNamespace(copies=[0]), shape, report)]
                pricing = SimpleNamespace(src=SimpleNamespace(tri_v=np.zeros((9, 3), int), p=None), scene=None, query=None,
                                          settings=SimpleNamespace(double_sided=[]), budget=None, job=None, bounce=None,
                                          probes=SimpleNamespace(held_out=[], face_lens=1.))
                mesh = SimpleNamespace(tris=np.zeros((9, 3), int))
                with patch.object(fidelity, 'probe_face', return_value=1), \
                        patch.object(fidelity, 'probe_source', return_value=[]), \
                        patch.object(fidelity, 'group_savings', return_value=(np.array([[9, 9]]), None)), \
                        patch.object(fidelity, 'geometry_arm', return_value=(mesh, None)), \
                        patch.object(fidelity, 'compare_group',
                                     side_effect=lambda src, group, slab, *_: (slab['error'], geometry_error)):
                    rate, scores, held, _ = fidelity.score_groups(pricing, accepted, [np.arange(9)], [True])
                self.assertEqual(len(shape['tris']), winner or 2)
                self.assertEqual(report['drawn'], winner or 2)
                self.assertNotIn('slabs', shape)
                self.assertEqual(decide.card_wins(report['drawn'], scores[0], rate), winner is not None)
                self.assertEqual(len(held), int(winner is None))

    @needs_llvm
    def test_rate_logs_the_sweep_step(self):
        from r3d.cards.fidelity import RATE_STEP_SHARE
        from tests.test_r3d_detail import sphere

        settings, count = self.source_fixture()
        settings.simplify = SimpleNamespace(dense_edge=BAR_HEIGHT, colour_deviation=1., seal_seams=False)
        src = load_source(settings)
        p, t = sphere(radius=BAR_HEIGHT)
        src.tri_v = np.vstack([src.tri_v[:count], t + len(src.p)])
        src.p = np.vstack([src.p, p + [0, 0, -BAR_HEIGHT * 2]])
        src.tri_t = np.vstack([src.tri_t[:count], np.zeros_like(t)])
        src.tri_o = src.tri_m = np.r_[np.zeros(count, int), np.ones(len(t), int)]
        job, = albedo_jobs(settings)
        budget = job.renderer.variant.triangles = len(t) // 2
        pose = np.array([0., 0., PROBE_DISTANCE, 0., 0., -1.])
        views = ProbeViews([pose], [pose], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views), contextlib.redirect_stderr(io.StringIO()) as log:
            plan = mesh_import.selection.select_source(job, None, src, alpha_tested(src.textures), carve=False)
        self.assertIn(f"budget {budget}, step {int(np.ceil(budget * RATE_STEP_SHARE))}", log.getvalue())
        self.assertIn("rate", plan.reports["leaf"])

    @needs_llvm
    def test_rd_rejection_returns_all_bars_and_masked_copies_without_scored_floors(self):
        for kind in ('barred', 'material', 'fallback'):
            masked = kind != 'barred'
            settings, count = self.source_fixture(masked=masked, offsets=(0., 2 * BAR_COUNT * BAR_PITCH))
            if kind == 'material':
                settings.cards.always = ['leaf']
            else:
                settings.cards.never = ['leaf']
            settings.thin = SimpleNamespace(material='leaf', keep=.5)
            settings.simplify = SimpleNamespace(dense_edge=BAR_HEIGHT, colour_deviation=1., seal_seams=False)
            source = load_source(settings)
            job, = albedo_jobs(settings)
            job.renderer.variant.triangles = round(count / CARD_FALLBACK_SHARE)

            def fit(src, group, *_args, **_kwargs):
                shape, report = self.quad_fit(src, settings, group)
                shape['tris'] = src.tri_v[group.triangles]
                report['triangles'] = len(shape['tris'])
                return shape, report

            with self.subTest(kind=kind), contextlib.redirect_stderr(io.StringIO()) as capture, \
                    patch.object(emit, 'RayQuery'), patch.object(emit, 'material_views', return_value=(None, None)), \
                    patch.object(emit, 'make_shape', side_effect=fit), \
                    patch('r3d.source.selection.probe_views'), \
                    patch('r3d.cards.fidelity.score_groups', return_value=(0., {0: (count, 1., 0.)}, [], [])):
                cut = alpha_tested(source.textures)
                plan = mesh_import.selection.select_source(job, None, source, cut, carve=False)
                self.assertEqual(len(plan.accepted), 0)
                self.assertFalse(plan.ownership.claimed.any())
                self.assertEqual(plan.reports['leaf']['drawn'], 0)
                self.assertIn(f'drawn card triangles={count} -> 0', capture.getvalue())
                rest = plan.rest or mesh_import.selection.rest_geometry(
                    job, None, source, plan, carve=False, recorder=mesh_import.NULL_RECORDER)
                np.testing.assert_array_equal(rest.shown[0], source.tri_v)
                self.assertFalse(rest.shown[-1].any())
                if masked:
                    self.assertIn(f'fallback share={count} spent=0 accepted=0', capture.getvalue())

    @needs_llvm
    def test_masked_geometry_draws_bars_and_leaves_openings_at_probe_distance(self):
        from r3d.cards.fidelity import card_arm

        settings, count = self.source_fixture(masked=True)
        settings.cards.never = ['leaf']
        settings.simplify = SimpleNamespace(dense_edge=BAR_COUNT * BAR_PITCH, colour_deviation=1., seal_seams=False)
        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = round(count / CARD_FALLBACK_SHARE)
        pose = np.array([0., 0., PROBE_DISTANCE, 0., 0., -1.])
        views = ProbeViews([pose], [], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views):
            geometry = mesh_import.bake_geometry(job, None)
        self.assertFalse(geometry.mesh_report['cards']['leaf']['accepted'])
        src = load_source(settings)
        unit, = decide.source_units(src, settings.alpha_keep)
        group, = decide.unit_candidates(src, dict(enumerate(decide.unit_copies(src, [unit]))))
        masks = [(group, shape, None) for shape in geometry.shapes or ()]
        geometry.shapes = []
        _, query = card_arm(src, masks, geometry)
        x = (np.arange(1, 2 * BAR_COUNT) - BAR_COUNT) * BAR_PITCH / 2
        rays = np.column_stack([x, np.full_like(x, -BAR_HEIGHT / 4), np.full_like(x, -PROBE_DISTANCE)])
        hits, _, _ = query.first_hits(np.tile(pose[:3], (len(x), 1)), rays)
        np.testing.assert_array_equal(hits, np.arange(len(x)) % 2 == 0)

    @needs_llvm
    def test_rejected_row_keeps_its_bars_through_the_shared_collapse(self):
        settings, count = self.source_fixture(wall=True)
        settings.simplify = SimpleNamespace(dense_edge=BAR_COUNT * BAR_PITCH, colour_deviation=1., seal_seams=False)
        job, = albedo_jobs(settings)
        job.renderer.variant.triangles = count // 2
        pose = np.array([0., 0., PROBE_DISTANCE, 0., 0., -1.])
        with patch.object(emit, 'carded', return_value=([], {})), \
                patch.object(mesh_import.selection, 'probe_views', return_value=ProbeViews([pose], [], {})):
            geometry = mesh_import.bake_geometry(job, None)
        points = geometry.positions[geometry.tris]
        bars = points[np.all(np.abs(points[:, :, 2]) <= BAR_DEPTH, axis=1)]
        centres = (np.arange(BAR_COUNT) + .5 - BAR_COUNT / 2) * BAR_PITCH
        for centre in centres:
            member = bars[np.all(abs(bars[:, :, 0] - centre) < BAR_PITCH / 2, axis=1)]
            self.assertTrue(len(member) and np.ptp(member[:, :, 1]) >= BAR_HEIGHT)

    @needs_llvm
    def test_visible_unclaimed_opaque_barred_unit_stays_geometry(self):
        settings, _ = self.source_fixture(wall=True)
        job, = albedo_jobs(settings)
        with patch.object(emit, 'carded', return_value=([], {})):
            geometry = mesh_import.bake_geometry(job, None)
        self.assertEqual(len(geometry.tris), len(load_source(settings).tri_v))

    def test_rejected_bars_return_to_material(self):
        tried, claimed, dropped = self.mixed_leaves(material_passes=True, unit_passes=False, barred=True)
        self.assertEqual(tried, ['unit', 'material'])
        self.assertTrue(claimed.all())
        self.assertEqual(dropped, [])

    def test_rejected_bars_log_only_unclaimed_alpha_losses(self):
        tried, claimed, dropped = self.mixed_leaves(material_passes=False, unit_passes=False, barred=True)
        self.assertEqual(tried, ['unit', 'material'])
        self.assertFalse(claimed.any())
        self.assertEqual(dropped, [f'cards: leaf: dropped visible masked parts=1, triangles={len(claimed)}'])

    def test_fully_masked_object_emitting_nothing_raises(self):
        settings, _ = self.source_fixture(masked=True)
        job, = albedo_jobs(settings)
        with patch.object(emit, 'carded', return_value=([], {})):
            with self.assertRaisesRegex(SettingsError, '^source objects emitted zero triangles: leaf_object$'):
                mesh_import.bake_geometry(job, None)

    def test_masked_part_floor_covers_both_split_axes(self):
        side = CARD_MAX_SIDE + BAR_PITCH
        points = np.column_stack([emit.QUAD_CORNERS * side, np.zeros(len(emit.QUAD_CORNERS))])
        unit, = find_parts(soup.Soup(points, emit.QUAD_TRIANGLES), dropped=True)
        self.assertEqual(decide.unit_triangle_cap(unit, 1, len(unit.triangles)), 4 * len(emit.QUAD_TRIANGLES))

    @needs_llvm
    @profitable_cards
    def test_matched_parts_place_both_when_second_is_out_of_view(self):
        span = BAR_COUNT * BAR_PITCH
        settings, _ = self.source_fixture(masked=True, offsets=(0., 4 * span))
        settings.cards.never = ['leaf']
        source = load_source(settings)
        views = ProbeViews([[0., 0., PROBE_DISTANCE, 0., 0., -1.]], [], {'spacing': PROBE_DISTANCE})
        with patch.object(emit.probes, 'select', return_value=views), patch.object(emit, 'pack_pages',
                                                                                 wraps=emit.pack_pages) as pack:
            accepted, _ = emit.carded(source, settings, None, {})
        self.assertEqual(pack.call_count, 1)
        self.assertEqual(len(accepted), 1)
        group, shape, report = accepted[0]
        self.assertEqual(len(group.copies), 2)
        self.assertEqual(report['objects_kept'], [0, 1])
        self.assertEqual(shape['rule']['match']['unit'], [['leaf_object', 0], ['leaf_object', 1]])

    @needs_llvm
    def test_only_visible_mixed_parts_are_logged(self):
        settings, _ = self.source_fixture(masked=True, wall=True)
        job, = albedo_jobs(settings)
        eye = np.array([0., 0., PROBE_DISTANCE])
        region = np.array([-eye - BAR_DEPTH, -eye + BAR_DEPTH])
        camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=BAR_DEPTH)})
        scene = SimpleNamespace(region=region, camera=camera)
        with patch.object(emit, 'carded', return_value=([], {})), contextlib.redirect_stderr(io.StringIO()) as capture:
            mesh_import.bake_geometry(job, scene)
            self.assertNotIn('dropped visible masked parts', capture.getvalue())
            scene.region = region + 2 * eye
            mesh_import.bake_geometry(job, scene)
            self.assertIn('dropped visible masked parts', capture.getvalue())

    def test_one_claim_is_enough_for_a_fully_masked_object(self):
        span = BAR_COUNT * BAR_PITCH
        settings, count = self.source_fixture(masked=True, offsets=(0., 2 * span))
        source = load_source(settings)
        faces = len(emit.QUAD_TRIANGLES)
        source.tri_m[faces:count] = len(source.names)
        source.names.append('other_leaf')
        source.textures.append(source.textures[source.names.index('leaf')])
        settings.cards.always = ['leaf']
        settings.cards.never = ['other_leaf']
        material, = decide.candidates(source, settings, {})
        shape = dict(rule=dict(match={'material': 'leaf'}))
        accepted = [(material, shape, dict(drawn=faces, triangles=faces))]
        job, = albedo_jobs(settings)
        with patch.object(mesh_import, 'load_source', return_value=source), \
                patch.object(emit, 'carded', return_value=(accepted, {})), patch.object(mesh_import, 'shade_cards'):
            mesh_import.bake_geometry(job, None)

    def test_material_match_excludes_only_the_accepted_row(self):
        first, second = railing(), railing(count=PICKET_COUNT)
        second.apply_translation((0, 0, BAR_HEIGHT))
        mesh = soup.concatenate([first, second])
        with tempfile.TemporaryDirectory() as directory:
            settings = card_settings(leaf_import(pathlib.Path(directory), mesh.vertices, mesh.faces))
            source = load_source(settings)
            settings.cards.always = ['leaf']
            _, accepted = decide.unit_copies(source, decide.source_units(source, None))
            material, = decide.candidates(source, settings, {}, reserved=[accepted])
            match, targets = emit.fit_match(source, material, [accepted.owner])
            self.assertEqual(match[CARD_MATCH_EXCLUDE_UNITS], [['leaf_object', 1]])
            selected = decide.replaced_triangles(load_source(settings), [match])
            np.testing.assert_array_equal(targets, selected)
            np.testing.assert_array_equal(material.triangles, np.flatnonzero(selected))
            np.testing.assert_array_equal(np.flatnonzero(selected), np.arange(len(first.faces)))

    def test_material_match_excludes_only_bars(self):
        settings, count = self.source_fixture(wall=True)
        source = load_source(settings)
        settings.cards.always = ['leaf']
        dropped = (np.arange(len(source.tri_v)) >= count) & (source.tri_m == source.names.index('leaf'))
        units = decide.find_units(source.p, source.tri_v, source.tri_o, dropped)
        barred, = [copy for copy in decide.unit_copies(source, units) if copy.unit.is_row]
        material, = decide.candidates(source, settings, {}, reserved=[barred])
        self.assertEqual(barred.unit.bars, BAR_COUNT)
        self.assertIsNone(material.unit)
        match, targets = emit.fit_match(source, material, [source.object_names.index('leaf_object')])
        np.testing.assert_array_equal(targets, dropped)
        np.testing.assert_array_equal(decide.replaced_triangles(source, [match], units=units), dropped)

    def test_unit_match_resolves_only_its_triangles_on_fresh_load(self):
        settings, count = self.source_fixture(wall=True)
        source = load_source(settings)
        unit, = decide.source_units(source, None)
        fresh = load_source(settings)
        expected = np.arange(len(fresh.tri_v)) < count
        match = {'unit': [[source.object_names[int(source.tri_o[unit.triangles[0]])], 0]]}
        np.testing.assert_array_equal(decide.replaced_triangles(fresh, [match]), expected)
        np.testing.assert_array_equal(camera_hidden(fresh, settings, hidden_cards=[match]), expected)

    @needs_llvm
    def test_bake_refuses_a_unit_and_material_card_claiming_one_triangle(self):
        settings, _ = self.source_fixture()
        source = load_source(settings)
        copies = decide.unit_copies(source, decide.source_units(source, None))
        unit, = decide.unit_candidates(source, dict(enumerate(copies)))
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
                                 '00400040004000400040004000400040004000400001080208000800082100')
        self.assertEqual(texture_asset.pack_ltex(texture_asset.mask_texture(bits, 3)), expected)

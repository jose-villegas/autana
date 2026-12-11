"""Geometric opening cards on synthetic walls and interiors."""

import os
import pathlib
import subprocess
import sys
import textwrap
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from build.c_header import read_define  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

UNIT = 1.0
STREET_EYES = np.array([[-.1, 0, 3], [0, .1, 3], [.1, 0, 3]])
WALL, SCREEN, INTERIOR, EXTRA = range(4)


def fixture(*, panel=False, extra=None):
    points, triangles, owners = [], [], []

    def quad(owner, corners):
        start = len(points)
        points.extend(corners)
        triangles.extend(np.array([[0, 1, 2], [2, 1, 3]]) + start)
        owners.extend([owner] * 2)

    def rectangle(owner, x0, y0, x1, y1, z):
        quad(owner, [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)])

    rectangle(WALL, -2, -2, -.5, 2, 0)
    rectangle(WALL, .5, -2, 2, 2, 0)
    rectangle(WALL, -.5, -2, .5, -.5, 0)
    rectangle(WALL, -.5, .5, .5, 2, 0)
    rectangle(SCREEN, -.5, -.5, -.25, .5, -.15)
    near, far, side = -.25, -1.5, .55
    rectangle(INTERIOR, -side, -side, side, side, far)
    if not panel:
        for x in (-side, side):
            quad(INTERIOR, [(x, -side, near), (x, -side, far), (x, side, near), (x, side, far)])
        for y in (-side, side):
            quad(INTERIOR, [(-side, y, near), (-side, y, far), (side, y, near), (side, y, far)])
    if extra == 'hidden':
        quad(EXTRA, [(-.1, -.1, -2), (.1, -.1, -2), (0, .1, -2), (0, .1, -2.2)])
    if extra == 'protruding':
        quad(EXTRA, [(0, -.1, -.4), (0, .1, -.4), (1.2, -.1, .2), (1.2, .1, .2)])
    return SimpleNamespace(p=np.array(points), tri_v=np.array(triangles), tri_o=np.array(owners),
                           tri_m=np.zeros(len(triangles), dtype=int), textures=[None])


class DetectionTests(unittest.TestCase):
    def test_street_eyes_on_a_wall_keep_their_side_across_blas_threads(self):
        check = textwrap.dedent("""
            import sys
            from types import SimpleNamespace
            from unittest.mock import patch
            import numpy as np
            from r3d.cards.openings.holes import Hole
            from r3d.cards.openings.street import PROBE_PASSES, street_eyes
            from r3d.cards.openings.walls import WallPlane
            from r3d.views import probes

            eye = np.array([0.4, 0., -0.3])
            points = np.tile(eye, (1024, 1))
            plane = WallPlane(np.array([0.6, 0., 0.8]), 0., np.array([-0.8, 0., 0.6]),
                              np.array([0., 1., 0.]), np.empty(0, dtype=int), 1.)
            hole = Hole(plane, (-1., -1., 1., 1.), np.ones((2, 2), dtype=bool), 1.)
            camera = SimpleNamespace(region=((-1., -1., -1.), (1., 1., 1.)), near_z=0.1)
            query = SimpleNamespace(blocked=lambda origins, directions: np.zeros(len(origins), dtype=bool))
            with (patch.object(probes, 'probe_points', return_value=(points, 1.)),
                  patch.object(probes, 'classify', return_value=(points, np.full(len(points), 'kept')))):
                eyes = street_eyes(query, np.empty((0, 3)), [hole], camera)
            np.testing.assert_array_equal(eyes, np.tile(points, (PROBE_PASSES, 1)))
            sys.stdout.buffer.write(eyes.tobytes())
        """)
        tools = pathlib.Path(__file__).resolve().parents[1]
        outputs = [subprocess.check_output([sys.executable, "-c", check], cwd=tools,
                                           env=os.environ | {"OPENBLAS_NUM_THREADS": count, "MKL_NUM_THREADS": count})
                   for count in ("1", "4")]
        self.assertEqual(*outputs)

    def test_street_rays_count_only_when_crossing_a_wall_plane(self):
        from r3d.cards.openings.holes import Hole
        from r3d.cards.openings.street import SAMPLES, street_views
        from r3d.cards.openings.walls import WallPlane

        source = SimpleNamespace(p=np.array([[0., 0., -1.], [0.1, 0., -1.], [0., 0.1, -1.]]),
                                 tri_v=np.array([[0, 1, 2]]), tri_o=np.array([0]))
        plane = WallPlane(np.array([0., 0., 1.]), 0., np.array([-1., 0., 0.]), np.array([0., 1., 0.]),
                          np.empty(0, dtype=int), UNIT)
        hole = Hole(plane, (-1., -1., 1., 1.), np.ones((2, 2), dtype=bool), UNIT)
        eyes = np.array([[0., 0., 1.], [0., 0., -2.]])
        query = SimpleNamespace(blocked=lambda origins, directions, reach: np.zeros(len(origins), dtype=bool))
        views = street_views(source, [hole, hole], eyes, query)
        self.assertEqual(views.seen[views.labels[0]], SAMPLES)
        self.assertEqual(views.through[views.labels[0]], SAMPLES)

    def detect(self, source, eyes=STREET_EYES):
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.pockets import pockets
        from r3d.cards.openings.street import street_views
        from r3d.cards.openings.walls import wall_planes
        from r3d.ray_query import RayQuery

        walls = wall_planes(source, UNIT)
        holes = [hole for wall in walls for hole in wall_holes(source, wall)]
        self.assertEqual(len(holes), 1)
        query = RayQuery(source.p, source.tri_v)
        views = street_views(source, holes, eyes, query)
        return pockets(source, holes, views, query), views

    @needs_llvm
    def test_room_drops(self):
        source = fixture()
        found, _ = self.detect(source)
        self.assertEqual(len(found), 1)
        np.testing.assert_array_equal(found[0].tris, np.flatnonzero(source.tri_o == INTERIOR))

    @needs_llvm
    def test_flat_panel_stays(self):
        found, _ = self.detect(fixture(panel=True))
        self.assertEqual(found, [])

    @needs_llvm
    def test_protruding_part_stays(self):
        source = fixture(extra='protruding')
        found, views = self.detect(source, np.vstack([STREET_EYES, [2.4, 0, 1]]))
        part = views.labels[source.tri_o == EXTRA][0]
        self.assertGreater(views.through[part], 0)
        self.assertEqual(views.seen[part], views.through[part])
        self.assertEqual(len(found), 1)
        self.assertNotIn(EXTRA, source.tri_o[found[0].tris])

    @needs_llvm
    def test_unseen_part_stays(self):
        source = fixture(extra='hidden')
        found, views = self.detect(source)
        part = views.labels[source.tri_o == EXTRA][0]
        self.assertEqual(views.seen[part], 0)
        self.assertEqual(len(found), 1)
        self.assertNotIn(EXTRA, source.tri_o[found[0].tris])


class CaptureTests(unittest.TestCase):
    def pocket(self):
        from r3d.cards.openings.holes import Hole
        from r3d.cards.openings.pockets import Pocket
        from r3d.cards.openings.walls import WallPlane

        plane = WallPlane(np.array([0., 0., 1.]), 0., np.array([-1., 0., 0.]), np.array([0., 1., 0.]),
                          np.empty(0, dtype=int), UNIT)
        mask = np.array([[True, True], [False, True]])
        hole = Hole(plane, (-1., -1., 1., 1.), mask, UNIT)
        return Pocket(hole, 0.25, (0,), np.array([0, 1]), np.array([0., 0., 3.]))

    @needs_llvm
    def test_capture_keeps_the_hole_and_shades_the_quad(self):
        from r3d.cards.openings.capture import capture
        from r3d.reference_render import shade_rays
        from tests.test_r3d_reference import plane_source, square, sun_scene

        pocket = self.pocket()
        source = plane_source(square(-1.))
        job, scene = sun_scene([0.8, 0., 0.6])
        mask, linear = capture(pocket, source, job, scene, .5)
        np.testing.assert_array_equal(mask, np.repeat(np.repeat(pocket.hole.mask, 2, axis=0), 2, axis=1))
        expected, covered, *_ = shade_rays(source, job, scene, np.array([[0., 0., -.25]]), np.array([[0., 0., -1.]]))
        self.assertEqual(covered[0], 1)
        np.testing.assert_allclose(linear[mask], np.broadcast_to(expected, linear[mask].shape), rtol=1e-6)
        np.testing.assert_array_equal(linear[~mask], 0.)

    def test_emit_uses_one_cut_palette_per_pocket_and_faces_the_street(self):
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.cards.openings.emit import ROOM_CORNERS, opening_shape
        from r3d.geometry import face_normals
        from r3d.lcol_asset import STORED_CHANNEL_MAX
        from r3d.texture import texture_asset, uv_transfer

        pocket = self.pocket()
        mask = pocket.hole.mask
        red = np.broadcast_to([1., 0., 0.], (*mask.shape, 3))
        blue = np.broadcast_to([0., 0., 1.], red.shape)
        points = np.array([[-1., -1., -1.], [1., 1., -.5]])
        captures = [(mask, red), (mask, blue)]
        shape, colours = opening_shape([pocket] * len(captures), captures, [points] * len(captures),
                                       tonemap_white=0.)
        furniture_points = len(captures) * len(QUAD_CORNERS)
        furniture_faces = len(captures) * len(QUAD_TRIANGLES)
        normals, _ = face_normals(shape['positions'], shape['tris'][:furniture_faces])
        np.testing.assert_array_equal(normals, np.broadcast_to(pocket.hole.plane.n, normals.shape))
        self.assertTrue(np.all(shape['positions'][:furniture_points, 2] == -pocket.card_depth))
        self.assertEqual(shape['page_of_card'], [0, 1] + [uv_transfer.NONE] * (len(captures) * len(ROOM_CORNERS)))
        room_colours = colours[furniture_points:].reshape(len(captures), -1, colours.shape[-1])
        for room, colour in zip(room_colours, (red, blue), strict=True):
            front = colour[0, 0] * STORED_CHANNEL_MAX
            np.testing.assert_array_equal(room, np.broadcast_to(np.tile(front, 2), room.shape))
        for page, rgb in zip(shape['pages'], (red, blue), strict=True):
            self.assertEqual(page.format, texture_asset.INDEX4_CUT)
            indices = np.asarray(page.levels[0])
            self.assertEqual(np.count_nonzero(indices != texture_asset.CUT), mask.sum())
            self.assertIn(tuple(np.rint(rgb[0, 0] * texture_asset.ONE).astype(int)), page.palette)


class PipelineTests(unittest.TestCase):
    @needs_llvm
    def test_facade_bakes_three_windows_and_leaves_the_exclusions_open(self):
        import tempfile

        from r3d import mesh_bundle, mesh_import
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.cards.openings.emit import ROOM_CORNERS
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.walls import wall_planes
        from r3d.texture import uv_transfer

        launcher = pathlib.Path(__file__).resolve().parents[2]
        preset_header = launcher / "main/apps/render_lab/stress/stress_preset.h"
        scene_key = read_define(preset_header, "STRESS_OPENINGS_SCENE")
        scene = mesh_import.load_scene(launcher / "demo" / scene_key / f"{scene_key}.scene.toml")
        job, = scene.renderers
        source = mesh_import.load_source(job.settings)
        holes = [hole for plane in wall_planes(source, UNIT) for hole in wall_holes(source, plane)]
        # W1–W3 and E1 are enclosed in the facade plane. E2 spans its border and the return's.
        self.assertEqual(len(holes), 4, "E2 must stay out of the enclosed-hole count")
        hole_centres = sorted((hole.box[0] + hole.box[2]) / 2 * hole.plane.u[0] for hole in holes)
        np.testing.assert_allclose(hole_centres, [-6, -2, 2, 6], atol=max(hole.res for hole in holes))

        geometry = mesh_import.bake_geometry(job, scene, carve=True)
        self.assertEqual(len(geometry.shapes or ()), 3, "E1 has no room to replace")
        cards = sorted(geometry.shapes, key=lambda shape: shape["positions"][:, 0].mean())
        for window, shape in enumerate(cards, start=1):
            with self.subTest(window=window):
                furniture_faces = len(QUAD_TRIANGLES)
                self.assertEqual(len(shape["tris"]), (1 + len(ROOM_CORNERS)) * furniture_faces)
                pocket = source.p[source.tri_v[shape["source_triangles"]]].reshape(-1, 3)
                room = shape["positions"][len(QUAD_CORNERS):]
                np.testing.assert_allclose(room.min(axis=0), pocket.min(axis=0), atol=1e-6)
                np.testing.assert_allclose(room.max(axis=0), pocket.max(axis=0), atol=1e-6)
                self.assertEqual(len(shape["pages"]), 1)
                owners = [source.object_names[i] for i in shape["stand_in_objects"]]
                self.assertIn(f"W{window}_room", owners)
                self.assertTrue(all(name.startswith(f"W{window}_") for name in owners))
                self.assertTrue(set(owners).isdisjoint(
                    geometry.src.object_names[i] for i in np.unique(geometry.src.tri_o)))

        with tempfile.TemporaryDirectory() as directory:
            mesh_import.write_baked(job, scene, directory, job.asset_name, geometry)
            bundle = pathlib.Path(directory) / (job.asset_name + mesh_bundle.SUFFIX)
            entries, copies = mesh_bundle.decode(bundle.read_bytes())
            self.assertEqual(len(copies), len(cards))
            charts = {name: uv_transfer.decode(blob) for name, kind, blob in entries if kind == uv_transfer.TYPE}
            for copy in copies:
                codes = charts[uv_transfer.name_for_mesh(copy["mesh"])].codes
                self.assertEqual(np.count_nonzero(codes != uv_transfer.PLAIN), len(QUAD_TRIANGLES))
                self.assertEqual(np.count_nonzero(codes == uv_transfer.PLAIN), len(ROOM_CORNERS) * len(QUAD_TRIANGLES))

    def test_setting_enables_with_positive_metres_and_defaults_off(self):
        from r3d.import_settings import SettingsError, load_geometry

        geometry = {'alpha_mask': {'keep_alpha': .5}}
        steps = SimpleNamespace(simplify=None)
        load_geometry(dict(geometry, cards={}), steps)
        self.assertIsNone(steps.openings)
        self.assertFalse(hasattr(steps.cards, "openings"))
        steps = SimpleNamespace(alpha_keep=None, simplify=None)
        load_geometry({'openings': {'metre': UNIT}}, steps)
        self.assertEqual(steps.openings.metre, UNIT)
        self.assertIsNone(steps.cards)
        for openings in ({'metre': 0}, {'metre': -UNIT}, {'metre': True}, {'metre': UNIT, 'extra': 1}, {}):
            with self.subTest(openings=openings), self.assertRaises(SettingsError):
                load_geometry({'openings': openings}, steps)
        with self.assertRaisesRegex(SettingsError, r"geometry\.cards\.openings"):
            load_geometry(dict(geometry, cards={'openings': {'metre': UNIT}}), steps)

    @needs_llvm
    def test_import_removes_pocket_faces_from_mesh_and_keeps_light_and_reference(self):
        import pathlib
        import tempfile
        from unittest.mock import patch

        from r3d import mesh_bundle, mesh_import, reference_render
        from r3d.fit.copies import hidden_cards
        from r3d.import_settings import load_geometry
        from r3d.texture import texture_asset, uv_transfer
        from tests.test_r3d_reference import sun_scene

        source = fixture()
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.colors = None
        source.far_skin = None
        source.two_sided = False
        source.names = ['surface']
        source.materials = {'surface': {'Kd': (1., 1., 1.)}}
        source.object_names = list(map(str, range(EXTRA)))
        job, scene = sun_scene([0., 0., 1.])
        scene.tonemap_white = 0.
        scene.indirect = SimpleNamespace(intensity=1.)
        scene.camera = SimpleNamespace(component=SimpleNamespace(region=((-1., -1., 2.), (1., 1., 4.)),
                                                                  near_z=.1, half_fov_short_tan=.5))
        job.bake.indirect = None
        job.bake.colour_merge_step = 1
        job.object = None
        job.settings = SimpleNamespace(seed=1, position_scale=None, alpha_keep=None, simplify=None, thin=None,
                                       meshes=[], double_sided=set())
        job.renderer = SimpleNamespace(visibility=None, face_samples=None, variant=SimpleNamespace(triangles=None))
        job.asset_name = 'fixture'
        for cards in ({}, {'alpha_mask': {'keep_alpha': .5}, 'cards': {}}):
            with (self.subTest(cards=cards),
                  patch.object(mesh_import, 'load_source', return_value=source),
                  patch.object(reference_render, 'load_source', return_value=source),
                  patch('r3d.cards.openings.street.street_eyes', return_value=STREET_EYES),
                  patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.)),
                  tempfile.TemporaryDirectory() as directory):
                load_geometry(dict(cards, openings={'metre': UNIT}), job.settings)
                geometry = mesh_import.bake_geometry(job, scene)
                root = pathlib.Path(directory)
                mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
                bundle = (root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes()
                entries, copies = mesh_bundle.decode(bundle)
                reference = reference_render.lit_source(job, scene, lit=False, hide_cards=True,
                                                         hidden_cards=hidden_cards(entries, copies))
                self.assertNotIn(INTERIOR, geometry.src.tri_o)
                self.assertEqual(len(geometry.intersector.tris), len(source.tri_v))
                self.assertFalse(reference.camera_hidden.any())
                copy, = copies
                np.testing.assert_array_equal(copy['source_triangles'], np.flatnonzero(source.tri_o == INTERIOR))
                self.assertEqual(copy['stand_in_objects'], [INTERIOR])
                textures = {name: blob for name, kind, blob in entries if kind == texture_asset.TYPE}
                texture = texture_asset.decode(textures[uv_transfer.texture_name(copy['mesh'], 0)])
                self.assertEqual(texture.format, texture_asset.INDEX4_CUT)

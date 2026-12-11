"""Geometric opening cards on synthetic walls and interiors."""

import os
import pathlib
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from build.c_header import read_define  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

UNIT = 1.0
STREET_EYES = np.array([[-.1, 0, 3], [0, .1, 3], [.1, 0, 3]])
WALL, SCREEN, INTERIOR, EXTRA = range(4)
REGISTRATION_DEGREES = 2.
REGISTRATION_PIXELS = 1.
OUTLINE_SAMPLES_PER_PIXEL = 16
SMOKE_STEPS = 8
FIT_DRIFT_MIN = 1e-4
RIM_TEST_TRIANGLE_BUDGET = 620


def outline_samples(segments):
    """Sample pixel-space segments closely enough to compare the two boundaries."""
    length = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    return np.concatenate([np.linspace(a, b, max(2, int(np.ceil(span * OUTLINE_SAMPLES_PER_PIXEL))))
                           for (a, b), span in zip(segments, length, strict=True)])


def mask_edges(mask):
    """The exposed sides of a card's pixels in row-column order."""
    padded = np.pad(mask, 1)
    y, x = np.nonzero(padded[1:, 1:-1] != padded[:-1, 1:-1])
    horizontal = np.column_stack((x, y))
    y, x = np.nonzero(padded[1:-1, 1:] != padded[1:-1, :-1])
    vertical = np.column_stack((x, y))
    return np.concatenate((np.stack((horizontal, horizontal + (1, 0)), axis=1),
                           np.stack((vertical, vertical + (0, 1)), axis=1)))


def registration(test, pocket, shape, mask, source, pixel):
    """Compare one emitted plane and its rasterised footprint with the wall's triangles and rim."""
    from scipy.spatial import cKDTree
    from r3d.geometry import face_normals

    plane = pocket.hole.plane
    wall, _ = face_normals(source.p, source.tri_v[plane.tris])
    card, _ = face_normals(shape["positions"], shape["tris"])
    degrees = np.degrees(np.arccos(np.clip(card @ wall.T, -1, 1))).max()
    test.assertLessEqual(degrees, REGISTRATION_DEGREES, f"card normal error {degrees:.2f} degrees")
    lo, hi = pocket.box.reshape(2, 2)
    raster = outline_samples((lo + mask_edges(mask) * (hi - lo) / mask.shape[::-1]) / pixel)
    rim = np.concatenate([outline_samples(np.stack((uv, np.roll(uv, 1, axis=0)), axis=1) / pixel)
                          for uv in pocket.rim.polygons])
    error = max(cKDTree(rim).query(raster)[0].max(), cKDTree(raster).query(rim)[0].max())
    test.assertLessEqual(error, REGISTRATION_PIXELS, f"card outline error {error:.2f} px")
    return degrees, error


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
        from r3d.cards.openings.rims import Rim
        from r3d.cards.openings.walls import WallPlane

        plane = WallPlane(np.array([0., 0., 1.]), 0., np.array([-1., 0., 0.]), np.array([0., 1., 0.]),
                          np.empty(0, dtype=int), UNIT)
        mask = np.array([[True, True], [False, True]])
        hole = Hole(plane, (-1., -1., 1., 1.), mask, UNIT)
        uv = np.array([[-1., -1.], [1., -1.], [1., 1.], [0., 1.], [0., 0.], [-1., 0.]])
        rim = uv[:, :1] * plane.u + uv[:, 1:] * plane.v
        return Pocket(hole, 0.25, (0,), np.array([0, 1]), np.array([0., 0., 3.]), Rim((uv,), plane.depth(rim), rim), False)

    @needs_llvm
    def test_capture_keeps_the_hole_and_shades_the_quad(self):
        from r3d.cards.openings.capture import capture
        from r3d.reference_render import shade_rays
        from tests.test_r3d_reference import plane_source, square, sun_scene

        pocket = self.pocket()
        source = plane_source(square(-1.))
        job, scene = sun_scene([0.8, 0., 0.6])
        bounds = np.array([[-2., -2., .25], [2., 2., 2.]])
        mask, linear, _ = capture(pocket, source, job, scene, .5, bounds)
        np.testing.assert_array_equal(mask, np.repeat(np.repeat(pocket.hole.mask, 2, axis=0), 2, axis=1))
        expected, covered, *_ = shade_rays(source, job, scene, np.array([[0., 0., -.25]]), np.array([[0., 0., -1.]]))
        self.assertEqual(covered[0], 1)
        np.testing.assert_allclose(linear[mask], np.broadcast_to(expected, linear[mask].shape), rtol=1e-6)

    def test_emit_uses_one_cut_palette_per_pocket_and_faces_the_street(self):
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.cards.openings.emit import ROOM_CORNERS, opening_shape, room_bounds
        from r3d.geometry import face_normals
        from r3d.lcol_asset import STORED_CHANNEL_MAX
        from r3d.texture import texture_asset, uv_transfer

        pocket = self.pocket()
        mask = pocket.hole.mask
        red = np.broadcast_to([1., 0., 0.], (*mask.shape, 3))
        blue = np.broadcast_to([0., 0., 1.], red.shape)
        points = np.array([[-1., -1., -1.], [1., 1., -.5]])
        captures = [(mask, rgb, np.tile(rgb[0, 0], (len(ROOM_CORNERS), 1))) for rgb in (red, blue)]
        shape, colours = opening_shape([pocket] * len(captures), captures, [room_bounds(pocket, points)] * len(captures),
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
    @staticmethod
    def scene():
        from r3d import mesh_import

        launcher = pathlib.Path(__file__).resolve().parents[2]
        preset = launcher / "main/apps/render_lab/stress/stress_preset.h"
        key = read_define(preset, "STRESS_OPENINGS_SCENE")
        return mesh_import.load_scene(launcher / "demo" / key / f"{key}.scene.toml")

    @needs_llvm
    def test_facade_bakes_three_windows_and_leaves_the_exclusions_open(self):
        import tempfile

        from r3d import mesh_bundle, mesh_import
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.cards.openings.emit import ROOM_CORNERS
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.walls import wall_planes
        from r3d.texture import uv_transfer

        scene = self.scene()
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
                quads = len(shape["page_of_card"]) - len(ROOM_CORNERS)
                self.assertGreater(quads, 0)
                self.assertEqual(len(shape["tris"]), (quads + len(ROOM_CORNERS)) * len(QUAD_TRIANGLES))
                pocket = source.p[source.tri_v[shape["source_triangles"]]].reshape(-1, 3)
                room = shape["positions"][quads * len(QUAD_CORNERS):]
                np.testing.assert_allclose(room.min(axis=0), pocket.min(axis=0), atol=1e-6)
                np.testing.assert_allclose(room.max(axis=0), pocket.max(axis=0), atol=1e-6)
                self.assertGreater(len(shape["pages"]), 0)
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
                self.assertGreater(np.count_nonzero(codes != uv_transfer.PLAIN), 0)
                self.assertEqual(np.count_nonzero(codes == uv_transfer.PLAIN), len(ROOM_CORNERS) * len(QUAD_TRIANGLES))
                self.assertTrue(copy[mesh_bundle.OPENING_RIM])

    @needs_llvm
    def test_registration_head_on(self):
        from scipy.spatial.transform import Rotation
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
        from r3d.cards.openings import capture as opening_capture
        from r3d.cards.openings.emit import ROOM_CORNERS

        scene = self.scene()
        job, = scene.renderers
        source = mesh_import.load_source(job.settings)
        captured = []
        sample = opening_capture.capture

        def record(pocket, source, job, scene, pixel, bounds):
            result = sample(pocket, source, job, scene, pixel, bounds)
            captured.append((pocket, pixel, result[0].shape[::-1]))
            return result

        with patch.object(opening_capture, "capture", side_effect=record):
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
        camera_outputs = [obj for obj in scene.objects if obj.kind == "camera" and obj.name.startswith("pocket_")]
        cards = sorted(zip(captured, geometry.shapes, strict=True), key=lambda row: row[1]["positions"][:, 0].mean())
        for ((pocket, pixel, size), shape), camera in zip(cards, camera_outputs, strict=True):
            plane = pocket.hole.plane
            u, v = pocket.box.reshape(2, 2).mean(axis=0)
            wall_centre = u * plane.u + v * plane.v + plane.d0 * plane.n
            distance = -plane.depth(np.asarray(scene.camera.position))
            np.testing.assert_allclose(camera.position, wall_centre + distance * plane.n, atol=1e-6)
            np.testing.assert_allclose(np.asarray(camera.matrix) @ [0., 0., -1.], -plane.n, atol=1e-6)
            mask = opening_capture.rim_mask(pocket, *size)
            stored = shape[mesh_bundle.OPENING_RIM]
            self.assertEqual(stored["polygons"], [loop.tolist() for loop in pocket.rim.polygons])
            self.assertEqual(stored["points"], pocket.rim.points.tolist())
            tiles = len(shape["page_of_card"]) - len(ROOM_CORNERS)
            card = dict(positions=shape["positions"][:tiles * len(QUAD_CORNERS)],
                        tris=shape["tris"][:tiles * len(QUAD_TRIANGLES)])
            degrees, error = registration(self, pocket, card, mask, source, pixel)
            print(f"{camera.name}: normal error {degrees:.2f} degrees, outline error {error:.2f} px")
            self.assertTrue(all(page.palette == shape["pages"][0].palette for page in shape["pages"]))
            quad = card["positions"]
            centre = quad.mean(axis=0)
            tilted = centre + Rotation.from_rotvec(pocket.hole.plane.v * (2 * REGISTRATION_DEGREES),
                                                  degrees=True).apply(quad - centre)
            with self.assertRaisesRegex(AssertionError, "card normal error") as red:
                registration(self, pocket, card | {"positions": tilted}, mask, source, pixel)
            print(f"tilted card rejected: {red.exception}")
            if not mask.all():
                with self.assertRaisesRegex(AssertionError, "card outline error") as red:
                    registration(self, pocket, card, np.ones_like(mask), source, pixel)
                print(f"raster box rejected: {red.exception}")

    @needs_llvm
    def test_frontal_coverage_gives_both_the_mask_and_locks(self):
        from dataclasses import replace
        from r3d.cards.openings.capture import rim_mask, texel_grid
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.pockets import Pocket
        from r3d.cards.openings.rims import hole_rim, wall_rims
        from r3d.cards.openings.walls import wall_planes
        from r3d.ray_query import RayQuery

        base = fixture()
        plane, = wall_planes(base, UNIT)
        # A setback wall tab overlaps the jamb in projection.
        tab = np.array([[-.8, -.2, -.08], [-.2, -.2, -.08], [-.8, .2, -.08], [-.2, .2, -.08]])
        faces = np.array([[0, 1, 2], [2, 1, 3]]) + len(base.p)
        source = SimpleNamespace(p=np.concatenate((base.p, tab)), tri_v=np.concatenate((base.tri_v, faces)))
        plane = replace(plane, tris=np.r_[plane.tris, np.arange(len(base.tri_v), len(source.tri_v))])
        hole, = wall_holes(source, plane)
        rim = hole_rim(hole, wall_rims(source, plane))
        self.assertIsNotNone(rim)
        pocket = Pocket(hole, 0., (), np.empty(0, dtype=int), STREET_EYES[1], rim, False)
        source_points = source.p[np.unique(source.tri_v[plane.tris])]
        self.assertTrue(all(np.any(np.all(source_points == point, axis=1)) for point in rim.points))
        np.testing.assert_array_equal(np.isin(tab[:, 0], rim.points[:, 0]), True)
        size = (101, 101)
        lo, hi = pocket.box.reshape(2, 2)
        uv = lo + texel_grid(*size) * (hi - lo)
        origins = uv[:, :1] * plane.u + uv[:, 1:] * plane.v + plane.n
        query = RayQuery(source.p, source.tri_v[plane.tris])
        covered, _, _ = query.first_hits(origins, np.broadcast_to(-plane.n, origins.shape))
        expected = ~covered.reshape(size)
        np.testing.assert_array_equal(rim_mask(pocket, *size), expected)

        # Projecting along a ray with a tangential component shifts the tab's edge.
        oblique = replace(plane, u=plane.u + plane.n)
        wrong = hole_rim(hole, wall_rims(source, oblique))
        self.assertIsNotNone(wrong)
        with self.assertRaises(AssertionError) as red:
            np.testing.assert_array_equal(rim_mask(replace(pocket, rim=wrong), *size), expected)
        errors = np.count_nonzero(rim_mask(replace(pocket, rim=wrong), *size) != expected)
        self.assertIn("Arrays are not equal", str(red.exception))
        print(f"oblique rim rejected: {errors} texels disagree with frontal coverage")

    def test_room_colour_ignores_furniture_at_the_capture_edges(self):
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.cards.openings.capture import capture
        from r3d.cards.openings.emit import opening_shape
        from r3d.light import encode_srgb8
        from r3d.lit_mesh import RGB_CHANNELS

        pocket = CaptureTests().pocket()
        bounds = np.array([[-2., -2., .25], [2., 2., 1.]])
        room_colour = np.array([.36, .12, .62])
        edge_colour = np.array([.04, .06, .08])

        def hits(_source, _double, origins, directions):
            edge = np.abs(origins[:, 0]) > .5
            depths = np.where(edge, .15, .75)
            return SimpleNamespace(where=origins + depths[:, None] * directions, rays=np.arange(len(depths)))

        def shade(source, job, scene, origins, directions):
            edge = np.abs(origins[:, 0]) > .5
            return np.where(edge[:, None], edge_colour, room_colour), np.ones(len(edge))

        source = SimpleNamespace(names=[])
        job = SimpleNamespace(settings=SimpleNamespace(double_sided=()))
        with (patch("r3d.cards.openings.capture.shade_rays", side_effect=shade),
              patch("r3d.cards.openings.capture.drawn_hit_rows", side_effect=hits)):
            sampled = capture(pocket, source, job, None, .25, bounds)
        mask, _, _ = sampled
        self.assertTrue(mask[:, 0].any())
        self.assertFalse(mask[:, mask.shape[1] // 2].any())
        shape, rgb = opening_shape([pocket], [sampled], [bounds], tonemap_white=0.)
        room = rgb[np.unique(shape["tris"][len(QUAD_TRIANGLES):])][:, :RGB_CHANNELS]
        expected = np.broadcast_to(encode_srgb8(room_colour), room.shape)
        np.testing.assert_allclose(room, expected, atol=1.)

    def test_room_fallback_uses_the_retained_texels(self):
        from r3d.cards.openings.capture import ROOM_CORNERS, capture

        pocket = CaptureTests().pocket()
        bounds = np.array([[-2., -2., .25], [2., 2., 1.]])
        colour = np.array([.36, .12, .62])

        def hits(_source, _double, origins, directions):
            rays = np.flatnonzero(origins[:, 0] > 0.)
            return SimpleNamespace(where=origins[rays] + .15 * directions[rays], rays=rays)

        def shade(_source, _job, _scene, origins, _directions):
            covered = origins[:, 0] > 0.
            return covered[:, None] * colour, covered

        source = SimpleNamespace(names=[])
        job = SimpleNamespace(settings=SimpleNamespace(double_sided=()))
        with (patch("r3d.cards.openings.capture.shade_rays", side_effect=shade),
              patch("r3d.cards.openings.capture.drawn_hit_rows", side_effect=hits)):
            mask, _, room = capture(pocket, source, job, None, .25, bounds)
        self.assertTrue(mask.any())
        self.assertFalse(mask.all())
        np.testing.assert_allclose(room, np.tile(colour, (len(ROOM_CORNERS), 1)))

    def simplified_fixture(self, directory, *, locked):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.openings import rims
        from r3d.import_settings import load_geometry
        from r3d.lit_mesh import POSITION_SCALE

        scene = self.scene()
        job, = scene.renderers
        load_geometry({"openings": {"metre": UNIT}, "alpha_mask": {"keep_alpha": .5},
                       "simplify": {"dense_edge": .35, "seal_seams": True, "colour_deviation": 1.},
                       "meshlet_triangles": 32, "lod": False, "morph": False}, job.settings)
        job.renderer.variant.triangles = RIM_TEST_TRIANGLE_BUDGET
        job.settings.position_scale = POSITION_SCALE
        with patch.object(rims, "rim_locks", wraps=rims.rim_locks if locked else
                          lambda ticks, rim: np.zeros(len(ticks), dtype=bool)):
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
        mesh_import.write_baked(job, scene, directory, job.asset_name, geometry)
        path = mesh_bundle.start_file(job, directory)
        _, copies = mesh_bundle.decode(path.read_bytes())
        return path, job.settings.meshlet_triangles, rims.rim_ticks(copies, POSITION_SCALE)

    @needs_llvm
    def test_rim_lock_through_import_and_lod(self):
        import tempfile

        from scipy.spatial import cKDTree
        from r3d import lit_mesh, mesh_bundle
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as directory:
            directory = pathlib.Path(directory)
            path, cluster_size, rim = self.simplified_fixture(directory, locked=False)
            entries, copies = mesh_bundle.decode(path.read_bytes())
            unlocked = lit_mesh.read_rest_mesh(entries, copies)
            drift = cKDTree(unlocked.pos).query(rim)[0].max()
            with self.assertRaises(AssertionError) as red:
                self.assertEqual(drift, 0., f"unlocked simplification displaced the rim by {drift:.2f} ticks")
            print(f"unlocked rim rejected: {red.exception}")

            path, cluster_size, rim = self.simplified_fixture(directory, locked=True)
            data = path.read_bytes()
            entries, copies = mesh_bundle.decode(data)
            mesh = lit_mesh.read_rest_mesh(entries, copies)
            np.testing.assert_array_equal(cKDTree(mesh.pos).query(rim)[0], 0.)
            rebaked, rows = mesh_bundle.decode(levels(data, path.stem, True, cluster_size))
            self.assertEqual(copies, rows)
            mesh = lit_mesh.read_rest_mesh(rebaked, rows)
            cuts = lit_mesh.object_cuts(mesh)
            self.assertGreater(len(cuts), 1)
            for index, cut in enumerate(cuts):
                points = mesh.pos[mesh.tris[np.repeat(cut, [c[3] for c in mesh.clusters])]].reshape(-1, 3)
                distance, nearest = cKDTree(points).query(rim)
                off_plane = np.abs(points[nearest, 2] - rim[:, 2]).max() / mesh.position_scale
                print(f"LOD cut {index}: rim max distance from plane {off_plane:.6f} m")
                np.testing.assert_array_equal(distance, 0., err_msg=f"LOD cut {index} moved the rim")

    @needs_llvm
    def test_fit_rasteriser_keeps_the_frontal_mask(self):
        import tempfile

        from tests.test_r3d_appearance import GPU, cuda
        if not GPU:
            self.skipTest("the fit rasteriser requires CUDA and nvdiffrast")
        from scipy.ndimage import binary_dilation
        from r3d import mesh_bundle, mesh_import
        from r3d.appearance_simplify import Renderer, projection
        from r3d.cards.openings import capture as opening_capture
        from r3d.cards.openings.rims import polygon
        from r3d.fit.copies import drawn_mesh
        from r3d.lit_mesh import RGB_CHANNELS
        from r3d.poses import camera_rays

        scene = self.scene()
        job, = scene.renderers
        camera = next(obj for obj in scene.objects if obj.name == "pocket_3")
        open_mask = []

        def silhouette(pocket, _source, _job, _scene, texel, _bounds):
            lo, hi = pocket.box.reshape(2, 2)
            width, height = np.ceil((hi - lo) / texel).astype(int)
            mask = opening_capture.rim_mask(pocket, width, height)
            if not mask.all():
                open_mask.append(pocket)
            return mask, np.ones((*mask.shape, RGB_CHANNELS)), np.ones((len(opening_capture.ROOM_CORNERS), RGB_CHANNELS))

        with tempfile.TemporaryDirectory() as work, patch.object(opening_capture, "capture", side_effect=silhouette):
            folder = pathlib.Path(work)
            mesh_import.write_baked(job, scene, folder, job.asset_name)
            mesh = drawn_mesh(mesh_bundle.start_file(job, folder))
        pocket, = open_mask
        plane = pocket.hole.plane
        cut_faces = np.sort(np.concatenate([page.faces for page in mesh.cut_pages]))
        pages = tuple(page._replace(faces=np.searchsorted(cut_faces, page.faces)) for page in mesh.cut_pages)
        size = (176, 144)
        lens, near = camera.component.half_fov_short_tan, camera.component.near_z
        matrix = projection(camera.position, -plane.n, *size, lens, near)
        renderer = Renderer(mesh.tris[cut_faces], mesh.double[cut_faces], mesh.vertex_point, size, "cuda",
                            cut_pages=pages)
        drawn = (renderer.visible_ids(cuda(mesh.points), cuda(matrix)).flip(0) >= 0).cpu().numpy()
        origins, directions = camera_rays(*size, lens, camera.position, -plane.n, 1)
        distance = (plane.d0 - pocket.card_depth - origins @ plane.n) / (directions @ plane.n)
        uv = plane.uv(origins + distance[:, None] * directions)
        expected = polygon(pocket.rim.polygons[0]).contains_points(uv).reshape(size[::-1])
        self.assertTrue(drawn.any())
        self.assertFalse((drawn & ~binary_dilation(expected)).any())
        self.assertFalse((expected & ~binary_dilation(drawn)).any())

    @needs_llvm
    def test_fit_pins_rim_at_its_start_positions(self):
        import tempfile

        from tests.test_r3d_appearance import GPU, draw
        if not GPU:
            self.skipTest("the fit rasteriser requires CUDA and nvdiffrast")
        from r3d.appearance_simplify import Renderer, optimise, projection, start_mesh
        from r3d.cards.openings.rims import rim_locks

        with tempfile.TemporaryDirectory() as directory:
            path, _, rim = self.simplified_fixture(pathlib.Path(directory), locked=True)
            mesh = start_mesh(path)
        pinned = np.flatnonzero(rim_locks(np.rint(mesh.points * mesh.scale), rim))
        self.assertGreater(len(pinned), 0)
        size = (128, 128)
        eye = np.array([2., 1.85, 3.2])
        lens, near = .47, .05
        matrix = projection(eye, np.array([0., 0., -1.]), *size, lens, near)
        renderer = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, "cuda")
        target = mesh.points.copy()
        target[pinned, 2] += .35
        views = [(matrix, draw(renderer, target, mesh.rgb, matrix))]
        for lock in ((), pinned):
            points, *_ = optimise(mesh, views, size, steps=SMOKE_STEPS, batch=1, lr_position=.01,
                                  lr_colour=0., laplacian=0., seam_margin=0., pinned=lock)
            drift = np.linalg.norm(points[pinned] - mesh.points[pinned], axis=1).max()
            if len(lock):
                np.testing.assert_array_equal(points[pinned], mesh.points[pinned])
            else:
                self.assertGreater(drift, FIT_DRIFT_MIN, "unlocked fit must move the rim")
            print(f"fit with {len(lock)} pins: rim drift {drift:.6f} m")

    @needs_llvm
    def test_glass_keeps_the_frame_and_replaces_the_curtain(self):
        from r3d import mesh_import

        scene = self.scene()
        job, = scene.renderers
        geometry = mesh_import.bake_geometry(job, scene, carve=True)
        kept = {geometry.src.object_names[index] for index in geometry.src.tri_o}
        self.assertIn("W1_frame", kept)
        self.assertNotIn("W1_curtain", kept)
        first = min(geometry.shapes, key=lambda shape: shape["positions"][:, 0].mean())
        source = mesh_import.load_source(job.settings)
        owner = source.object_names.index("W1_glass")
        glass = source.p[source.tri_v[source.tri_o == owner], 2]
        np.testing.assert_allclose(first["positions"][:4, 2], np.median(glass))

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

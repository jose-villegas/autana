"""Geometric opening cards on synthetic walls and interiors."""

import hashlib
import os
import pathlib
import runpy
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import contextmanager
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
RIM_TEST_TRIANGLE_BUDGET = 1520


@contextmanager
def record_captures():
    from r3d.cards.openings import capture, emit

    captured = []
    pitches = []
    sizing, shape = capture.texel_size, emit.opening_shape

    def size_card(*args, **kwargs):
        pitch = sizing(*args, **kwargs)
        pitches.append(pitch)
        return pitch

    def record(pockets, images, meshes, **settings):
        captured.extend(zip(pockets, pitches, images, strict=True))
        pitches.clear()
        return shape(pockets, images, meshes, **settings)

    with (patch.object(capture, "texel_size", side_effect=size_card),
          patch.object(emit, "opening_shape", side_effect=record)):
        yield captured


def outline_samples(segments):
    """Sample pixel-space segments closely enough to compare the two boundaries."""
    length = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    return np.concatenate([np.linspace(a, b, max(2, int(np.ceil(span * OUTLINE_SAMPLES_PER_PIXEL))))
                           for (a, b), span in zip(segments, length, strict=True)])


def registration(test, pocket, shape, source, pixel):
    """Compare one emitted plane and its rasterised footprint with the wall's triangles and rim."""
    from scipy.spatial import cKDTree
    from r3d.geometry import corner_edges, face_normals

    plane = pocket.hole.plane
    wall, _ = face_normals(source.p, source.tri_v[plane.tris])
    card, _ = face_normals(shape["positions"], shape["tris"])
    degrees = np.degrees(np.arccos(np.clip(card @ wall.T, -1, 1))).max()
    test.assertLessEqual(degrees, REGISTRATION_DEGREES, f"card normal error {degrees:.2f} degrees")
    edges = np.sort(corner_edges(shape["tris"]), axis=1)
    edges, shares = np.unique(edges, axis=0, return_counts=True)
    raster = outline_samples(plane.uv(shape["positions"][edges[shares == 1]]) / pixel)
    uv = pocket.outline
    rim = outline_samples(np.stack((uv, np.roll(uv, 1, axis=0)), axis=1) / pixel)
    error = max(cKDTree(rim).query(raster)[0].max(), cKDTree(raster).query(rim)[0].max())
    test.assertLessEqual(error, REGISTRATION_PIXELS, f"card outline error {error:.2f} px")
    return degrees, error


def fixture(*, panel=False, extra=None, window=None):
    points, triangles, owners = [], [], []

    def quad(owner, corners):
        start = len(points)
        points.extend(corners)
        triangles.extend(np.array([[0, 1, 2], [2, 1, 3]]) + start)
        owners.extend([owner] * 2)

    def rectangle(owner, x0, y0, x1, y1, z):
        quad(owner, [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)])

    if isinstance(window, tuple):
        depth, panels, width = window
        rectangle(WALL, -3., -3., -1., 3., 0.)
        rectangle(WALL, 1., -3., 3., 3., 0.)
        rectangle(WALL, -1., -3., 1., -1., 0.)
        rectangle(WALL, -1., 1., 1., 3., 0.)
        for x in np.linspace(-1., 1., 17)[:-1]:
            rectangle(INTERIOR, x, -1., x + .125, 1., -.6)
            rectangle(SCREEN, x, -.5, x + .06, .5, -.5)

        def low(j):
            return -1.5 - .25 * (j % 2)

        for i in range(panels):
            left, right = -1. + 2 * i / panels, -1. + 2 * (i + 1) / panels
            left, right = left * width, right * width
            quad(EXTRA, [(left, low(i), depth), (right, low(i + 1), depth),
                         (left, -.95, depth), (right, -.95, depth)])
    elif window in ("paired", "single"):
        walls = ((0., 0.), (.06, -.1)) if window == "paired" else ((0., 0.),)
        for shift, z in walls:
            left, right = shift - 1., shift + 1.
            rectangle(WALL, -2., -2., left, 2., z)
            rectangle(WALL, right, -2., 2., 2., z)
            rectangle(WALL, left, -2., right, -1., z)
            rectangle(WALL, left, 1., right, 2., z)
        rectangle(SCREEN, -1., -1., 0., 1., -.6)
        rectangle(SCREEN, 0., -1., 1., 1., -.6)
        rectangle(SCREEN, 1., -1., 1.12, 1., -.6)
        rectangle(EXTRA, -.05, -.9, .05, .9, .15 if window == "single" else .05)
    elif window:
        # A facade around a separate flush sash or a second wall set back behind it.
        flush = window in ("sash", "moulding")
        extent = 1. if flush else 1.2
        rectangle(WALL, -2, -2, -extent, 2, 0)
        rectangle(WALL, extent, -2, 2, 2, 0)
        rectangle(WALL, -extent, -2, extent, -extent, 0)
        rectangle(WALL, -extent, extent, extent, 2, 0)
        edge, z = (extent, -.01) if flush else (3., -.2)
        xs = [-edge, -.8, -.1, .1, .8, edge]
        ys = xs if flush else [-edge, -.8, .8, edge]
        for i, (left, right) in enumerate(zip(xs, xs[1:])):
            for j, (low, high) in enumerate(zip(ys, ys[1:])):
                if i % 2 == 0 or j % 2 == 0:
                    rectangle(SCREEN, left, low, right, high, z)
                elif not flush:
                    for bottom, top in ((low, 0.), (0., high)):
                        rectangle(INTERIOR, left, bottom, right, top, -1.)
        if flush:
            rectangle(INTERIOR, -extent, -extent, extent, extent, -1.)
        if window == "moulding":
            # A proud ring overlaps the sash, with a relief returning to the wall.
            cuts = [-1.1, -.9, .9, 1.1]
            for i, (left, right) in enumerate(zip(cuts, cuts[1:])):
                for j, (low, high) in enumerate(zip(cuts, cuts[1:])):
                    if i != 1 or j != 1:
                        rectangle(EXTRA, left, low, right, high, .1)
            quad(EXTRA, [(-.9, -.9, .1), (.9, -.9, .1), (-.9, -.9, 0.), (.9, -.9, 0.)])
    else:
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


def frontal_pocket(loops, mask_size, points):
    from r3d.cards.openings.holes import Hole
    from r3d.cards.openings.pockets import Pocket
    from r3d.cards.openings.rims import Rim
    from r3d.cards.openings.walls import WallPlane

    plane = WallPlane(np.array([0., 0., 1.]), 0., np.array([-1., 0., 0.]), np.array([0., 1., 0.]),
                      np.empty(0, dtype=int), UNIT)
    outer = loops[0]
    bounds = (*outer.min(axis=0), *outer.max(axis=0))
    hole = Hole(plane, bounds, np.ones((mask_size, mask_size), dtype=bool), UNIT)
    rim = Rim(loops, np.zeros(sum(map(len, loops))), points)
    return Pocket(hole, 0., np.empty(0, dtype=int), rim, False)


class DetectionTests(unittest.TestCase):
    def test_duplicate_and_adjacent_rims(self):
        from r3d.cards.openings.pockets import merge_pockets

        square = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        pockets = [frontal_pocket((square + [shift, 0],), 4, square) for shift in (0, 0, 1)]
        merged = merge_pockets(pockets)
        self.assertEqual(len(merged), 2)
        np.testing.assert_array_equal([p.outline for p in merged], [square, square + [1, 0]])

    def test_same_rectangle_with_different_rim_samples(self):
        from r3d.cards.openings.pockets import merge_pockets

        elbow = np.array([[0., 0.], [2., 0.], [2., 1.], [1., 1.], [1., 2.], [0., 2.]])
        pockets = [frontal_pocket((loop,), 4, np.empty((0, 3))) for loop in (elbow, 2 - elbow)]
        self.assertEqual(len(merge_pockets(pockets)), 1)

    def test_same_rim_on_reversed_wall(self):
        from dataclasses import replace
        from r3d.cards.openings.pockets import merge_pockets

        square = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        pocket = frontal_pocket((square,), 4, np.empty((0, 3)))
        plane = pocket.hole.plane
        reverse = replace(plane, u=-plane.u, n=-plane.n)
        other = replace(pocket, hole=replace(pocket.hole, plane=reverse))
        self.assertEqual(len(merge_pockets([pocket, other])), 1)

    def test_shifted_layers(self):
        from dataclasses import replace
        from r3d.cards.openings.pockets import merge_pockets

        square = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        a, b = [frontal_pocket((square + [shift, 0],), 4, square) for shift in (0., .03)]
        plane = replace(b.hole.plane, d0=.04)
        b = replace(b, hole=replace(b.hole, plane=plane))
        self.assertEqual(len(merge_pockets([a, b])), 1)

    def test_band_and_unit_have_no_owner(self):
        from r3d.cards.openings.ornaments import off_wall_parts, owned_parts

        square = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        pockets = [frontal_pocket((square + [shift, 0],), 4, square) for shift in (0, 2)]
        plane = pockets[0].hole.plane
        uv = np.array([[.2, .5], [2.8, .5], [.2, .7], [.1, .1], [.2, .1], [.1, .2]])
        src = SimpleNamespace(p=uv @ np.array([plane.u, plane.v]) + .1 * plane.n,
                              tri_v=np.arange(len(uv)).reshape(-1, 3))
        parts = off_wall_parts(src, plane)
        self.assertEqual(len(parts), 2)
        owners = owned_parts(parts, pockets, plane, src.p[src.tri_v], [np.array([1])])
        self.assertFalse(any(len(rows) for rows in owners.values()))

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
                eyes = street_eyes(query, np.empty((0, 3)), [hole], camera.region, camera.near_z)
            np.testing.assert_array_equal(eyes, np.tile(points, (PROBE_PASSES, 1)))
            sys.stdout.buffer.write(eyes.tobytes())
        """)
        tools = pathlib.Path(__file__).resolve().parents[1]
        outputs = [subprocess.check_output([sys.executable, "-c", check], cwd=tools,
                                           env=os.environ | {"OPENBLAS_NUM_THREADS": count, "MKL_NUM_THREADS": count})
                   for count in ("1", "4")]
        self.assertEqual(*outputs)

class PipelineTests(unittest.TestCase):
    @staticmethod
    def scene():
        from r3d import mesh_import

        launcher = pathlib.Path(__file__).resolve().parents[2]
        preset = launcher / "main/apps/render_lab/stress/stress_preset.h"
        key = read_define(preset, "STRESS_OPENINGS_SCENE")
        return mesh_import.load_scene(launcher / "demo" / key / f"{key}.scene.toml")

    @contextmanager
    def regression_fixture(self):
        scene = self.scene()
        job, = scene.renderers
        generator = runpy.run_path(str(job.settings.source["path"].with_name("wall_fixture.py")))
        rear_eye = np.array([generator["THIN_BLOCK_X"], 1.85, -1.9])
        extent = (1., .4, .4)
        scene.region = (rear_eye - extent, rear_eye + extent)

        with tempfile.TemporaryDirectory() as directory:
            job.settings.source["path"] = pathlib.Path(directory) / "facade.obj"
            generator["generate"](job.settings.source["path"], regressions=True)
            yield scene, job, rear_eye

    @needs_llvm
    def test_seen_from_the_back(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.openings.rims import rim_ticks
        from r3d.leaks import probe_depth, see_through_count
        from r3d.poses import camera_rays
        from r3d.ray_query import RayQuery

        with self.regression_fixture() as (scene, job, eye):
            source = mesh_import.load_source(job.settings)
            geometry = mesh_import.bake_geometry(job, scene)
        points, triangles = geometry.positions, geometry.tris
        freed = []
        for shape in geometry.shapes:
            triangles = np.concatenate((triangles, shape["tris"] + len(points)))
            points = np.concatenate((points, shape["positions"]))
            freed.extend(index for record in mesh_bundle.opening_records(shape) for index in record.get("source_triangles", ()))
        panel = (112, 92)
        rays = camera_rays(*panel, scene.camera.components["camera"].half_fov_short_tan, eye, np.array([0., 0., 1.]), 1)
        before = probe_depth(RayQuery(source.p, source.tri_v), *rays).reshape(panel[::-1])
        after = probe_depth(RayQuery(points, triangles), *rays).reshape(panel[::-1])
        leaks = see_through_count(before, after)
        cards = sum("source_triangles" in record for shape in geometry.shapes for record in mesh_bundle.opening_records(shape))
        pins = len(rim_ticks(geometry.shapes, job.settings.position_scale))
        print(f"expanded fixture: {cards} cards, {len(freed)} freed, "
              f"{len(triangles) - len(geometry.tris)} card triangles, {pins} rim points, {leaks} see-through pixels")
        rear = np.flatnonzero(source.tri_o == source.object_names.index("thin_back_tiles"))
        with self.subTest("source faces"):
            self.assertFalse(np.intersect1d(rear, freed).size, "visible back-face triangles were freed")
        with self.subTest("rear view"):
            self.assertEqual(leaks, 0, "back view shows see-through pixels")

    @needs_llvm
    def test_empty_recess_does_not_pay(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.openings.rims import rim_ticks

        with self.regression_fixture() as (scene, job, _):
            source = mesh_import.load_source(job.settings)
            geometry = mesh_import.bake_geometry(job, scene)
        rim = source.p[source.tri_v[source.tri_o == source.object_names.index("empty_recess_rim")]]
        low, high = rim[..., 0].min(), rim[..., 0].max()
        records = [record for shape in geometry.shapes for record in mesh_bundle.opening_records(shape)]
        pins = rim_ticks(geometry.shapes, job.settings.position_scale)
        recess = [source.object_names.index(name) for name in ("empty_recess_rim", "empty_recess_shell")]
        with self.subTest("records"):
            recess_records = [record for record in records if any(
                low <= point[0] <= high for point in record[mesh_bundle.OPENING_RIM]["points"])]
            self.assertEqual(len(recess_records), 1)
            self.assertNotIn("source_triangles", recess_records[0])
        with self.subTest("pins"):
            self.assertFalse(((pins[:, 0] >= low * job.settings.position_scale)
                              & (pins[:, 0] <= high * job.settings.position_scale)).any(),
                             "empty recess locked its rim")
        np.testing.assert_array_equal(geometry.src.tri_v[np.isin(geometry.src.tri_o, recess)],
                                      source.tri_v[np.isin(source.tri_o, recess)])

    @needs_llvm
    def test_import_keeps_uncovered_prism_faces(self):
        from r3d import mesh_bundle, mesh_import

        with self.regression_fixture() as (scene, job, eye):
            source = mesh_import.load_source(job.settings)
            with patch("r3d.cards.openings.street.street_eyes", return_value=eye[None]):
                geometry = mesh_import.bake_geometry(job, scene)
        rear = np.flatnonzero(source.tri_o == source.object_names.index("thin_back_tiles"))
        freed = [row for shape in geometry.shapes for record in mesh_bundle.opening_records(shape)
                 for row in record.get("source_triangles", ())]
        self.assertFalse(np.intersect1d(rear, freed).size, "visible back-face triangles were freed")

    def test_levels_budget_failure_exits_cleanly(self):
        from r3d import mesh_import
        from r3d.cards import cards_report
        from r3d.import_settings import SettingsError

        message = "floors exceed the triangle budget"
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(cards_report, "load_scene"),
              patch.object(cards_report, "scene_mesh_renderer"),
              patch.object(mesh_import, "write_baked", side_effect=SettingsError(message)),
              self.assertRaises(SystemExit) as failure):
            cards_report.main(["fixture", "--object", "wall", "--levels", directory, "--keep-every-opening"])
        self.assertEqual(failure.exception.code, message)

    def test_content_prices_across_rounds_and_runs(self):
        from bake.bake import CACHE_VARIABLE
        from r3d.cards.openings.choice import chosen_cards
        from r3d.objects import allocate
        from test_card_floor_saving import plate

        points, faces = plate(cells=2)
        rounds = 3

        def coverage(active):
            # A different group owns the same geometry after each drop.
            piece = allocate.Piece(str(len(active)), points.copy(), faces.copy(), 1)
            rows = [(i, None, np.array([i]), len(faces) if i and i == active[-1] else 0,
                     0., [(piece, None)], []) for i in active]
            return rows, None

        def run():
            result = chosen_cards(coverage, rounds, len(faces), "card", allocate.FLOOR_SHARE)
            self.assertEqual(result.indices, (0,))
            self.assertIn("dependent", result.prices[1].reason)
            return result.prices

        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {CACHE_VARIABLE: directory}),
              patch("r3d.cards.openings.choice.log") as report,
              patch.object(allocate, "_floor_price", wraps=allocate._floor_price) as price):
            cold = run()
            self.assertEqual(price.call_count, 1)
            self.assertTrue(any(pathlib.Path(directory).iterdir()))
            price.reset_mock()
            self.assertEqual(run(), cold)
            self.assertEqual(price.call_count, 0)
            timings = [call.args[0] for call in report.call_args_list if "pieces priced=" in call.args[0]]
            for counts in ("memory=0 disk=0 measured=1", "memory=1 disk=0 measured=0", "memory=0 disk=1 measured=0"):
                self.assertTrue(any(counts in line for line in timings), timings)
            points[0, 1] += UNIT
            run()
            self.assertEqual(price.call_count, 1)

    @needs_llvm
    def test_cached_facade_choices(self):
        import profile_opening_prices as profile
        from bake.bake import CACHE_VARIABLE
        from r3d.objects import allocate

        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {CACHE_VARIABLE: directory}),
              patch.object(profile, "STORES", 2)):
            cold = profile.facade()(profile.FLOOR_SHARE)
            with patch.object(allocate, "_floor_price", wraps=allocate._floor_price) as price:
                warm = profile.facade()(profile.FLOOR_SHARE)
            self.assertEqual(warm.prices, cold.prices)
            self.assertEqual(warm.variants, cold.variants)
            np.testing.assert_array_equal(warm.owned, cold.owned)
            self.assertEqual(price.call_count, 0)

    def test_shared_rest_measured_once_across_drops_and_repricing(self):
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.cards.openings.choice import chosen_cards
        from r3d.objects import allocate
        from test_card_floor_saving import plate

        points, faces = plate(cells=2)
        cost = len(QUAD_TRIANGLES)
        left, keep, drop = np.split(np.arange(len(faces)), [cost, len(faces) - cost])
        rest, first, second, whole = (allocate.Piece("wall", points, faces[rows], 1, constant=True)
                                      for rows in (left, np.r_[left, keep], np.r_[left, drop], np.arange(len(faces))))

        def coverage(active):
            if active == (0,):
                return [(0, None, keep, cost, 0., [(whole, second)], [])], None
            return [(0, None, keep, cost, 0., [(first, rest)], []),
                    (1, None, drop, cost, 0., [(second, rest)], [])], None

        with patch.object(allocate, "_measure", wraps=allocate._measure) as measure:
            for share in (*allocate.FLOOR_SHARES[:2], allocate.FLOOR_SHARE):
                result = chosen_cards(coverage, 2, len(faces), "card", share)
                self.assertEqual(result.indices, (0,))
                self.assertEqual([p.floor_saved for p in result.prices], [len(keep), len(drop)])
        batches = [[id(piece) for piece in call.args[0]] for call in measure.call_args_list]
        self.assertEqual(batches, [[id(first), id(rest), id(second)], [id(whole)]])

    @needs_llvm
    def test_openings_ignore_camera_path(self):
        from r3d import import_settings, mesh_bundle, mesh_import

        scene = self.scene()
        job, = scene.renderers
        camera = scene.camera.components["camera"]
        self.assertIsNotNone(import_settings.flight_camera(scene))
        panel = (112, 92)
        bundles = []
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(mesh_import, "switch_inputs", return_value=(panel, 1., 1.)),
              patch.object(import_settings, "flight_camera", wraps=import_settings.flight_camera) as flight,
              patch("r3d.poses.path_poses") as sample):
            folder = pathlib.Path(directory)
            for eye in (scene.camera.position, np.mean(scene.region, axis=0)):
                sample.return_value = (*panel, camera.half_fov_short_tan, camera.near_z, [np.r_[eye, 0., 0., -1.]])
                geometry = mesh_import.bake_geometry(job, scene, carve=True)
                mesh_import.write_baked(job, scene, folder, job.asset_name, geometry)
                bundles.append(mesh_bundle.start_file(job, folder).read_bytes())
        with self.subTest("path reads"):
            self.assertEqual((flight.call_count, sample.call_count), (0, 0))
        with self.subTest("moving the path"):
            self.assertTrue(bundles[0] == bundles[1], "the camera path changed the opening bundle")
        self.assertEqual(hashlib.sha256(bundles[0]).hexdigest(),
                         "2cb870258fbe1e933218eb914c1a4a75e696636577daa9e318834bc95db9c9de")
        prices = [record["choice"] for shape in geometry.shapes for record in mesh_bundle.opening_records(shape)]
        self.assertEqual([(p["card"], p["floor_saved"], p["cost"]) for p in prices],
                         [(True, 5, 8), (False, 1, 9), (True, 25, -3)])

    @needs_llvm
    def test_opaque_opening_pipeline(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.texture import texture_asset

        scene = self.scene()
        job, = scene.renderers
        job.settings.openings.choice = "card"
        source = mesh_import.load_source(job.settings)
        panel = (112, 92)

        with (record_captures() as captured,
              patch.object(mesh_import, "switch_inputs", return_value=(panel, 1., 1.))):
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
        ratios = np.concatenate([np.ptp(p.loops[0] @ p.axes.T, axis=0) / np.ptp(p.aperture @ p.axes.T, axis=0)
                                 for p, _, _ in captured])
        from r3d.cards.openings.rims import rim_locks, rim_ticks
        from r3d.objects import allocate

        scale = job.settings.position_scale
        locks = rim_locks(np.rint(geometry.positions * scale), rim_ticks(geometry.shapes, scale))
        rest = allocate.Piece("rest", geometry.positions, geometry.tris, 1, vertex_lock=locks)
        print("stress floors", [(share, allocate.drawn_floor(rest, share)) for share in allocate.FLOOR_SHARES])
        print("stress spans", np.percentile(ratios, [0, 50, 90, 100]), "rest", len(geometry.tris))
        records = mesh_bundle.opening_records(geometry.shapes[0])
        self.assertEqual(len(captured), sum(r["choice"]["card"] for r in records))
        self.assertEqual(len(geometry.shapes[0]["tris"]), sum(r["choice"]["triangles"]
                                                               for r in records if r["choice"]["card"]))
        from r3d import lit_mesh
        from r3d.worker_pool import NULL_RECORDER

        shape, = geometry.shapes
        limit = max(r["choice"]["vertices"] for r in records if r["choice"]["card"])
        with patch.object(lit_mesh, "MAX_VERTICES", limit):
            parts, draws = mesh_import.write_shape(job, scene, None, job.asset_name, geometry, shape, NULL_RECORDER)
        self.assertGreater(len(draws), 1)
        self.assertEqual([r for draw in draws for r in mesh_bundle.opening_records(draw)], records)
        self.assertEqual(sum(len(lit_mesh.read_bundle_mesh(parts, d["mesh"]).tris) for d in draws),
                         len(shape["tris"]))
        # A single lid can also exceed a part. Its triangles must survive across the child draws.
        with patch.object(lit_mesh, "MAX_VERTICES", limit // 2):
            pieces, children = mesh_import.write_shape(job, scene, None, job.asset_name, geometry, shape, NULL_RECORDER)
        meshes = [lit_mesh.read_bundle_mesh(pieces, d["mesh"]) for d in children]
        self.assertTrue(all(len(m.pos) <= limit // 2 for m in meshes))
        self.assertEqual(len({d["mesh"] for d in children}), len(children))
        self.assertEqual(sum(len(m.tris) for m in meshes), len(shape["tris"]))
        pocket, _, _ = next(row for row in captured if row[0].has_glass)
        plane = pocket.hole.plane
        self.assertGreater(pocket.card_depth, 0.)
        self.assertEqual(pocket.plane_name, "front")
        kept = {geometry.src.object_names[index] for index in geometry.src.tri_o}
        self.assertNotIn("W1_panel", kept, "a flat panel behind the glass survived")
        self.assertIn("W1_frame", kept)
        self.assertIn("W1_room", kept, "room triangles crossing the rim must stay")
        with tempfile.TemporaryDirectory() as work:
            folder = pathlib.Path(work)
            mesh_import.write_baked(job, scene, folder, job.asset_name, geometry)
            from r3d.fit.copies import placed_copy_cuts

            bundle = mesh_bundle.start_file(job, folder)
            entries, copies = mesh_bundle.decode(bundle.read_bytes())
            import json

            from r3d.cards.openings import REPORT_SUFFIX

            table = json.loads(bundle.with_suffix(REPORT_SUFFIX).read_text())
            self.assertEqual(len(table), len(captured))
            for row in table:
                for key in ("in_front", "depth_mismatch", "through", "over_wall", "front_triangles"):
                    self.assertEqual(row[key], 0, row)
            from r3d.fit import stage

            def copy_rest(args):
                import shutil

                out = pathlib.Path(args[args.index("--out") + 1])
                out.mkdir()
                shutil.copy(args[args.index("--start") + 1], out)

            job.renderer.fit = SimpleNamespace(steps=1, batch=1, laplacian=0, normal_weight=0,
                                               surface_weight=0, surface_margin=0)
            target = folder / ("checked" + mesh_bundle.SUFFIX)
            with patch("r3d.appearance_simplify.main", side_effect=copy_rest):
                stage.fit(scene.path, scene, job, folder, start=bundle, target=target)
            self.assertEqual(json.loads(target.with_suffix(REPORT_SUFFIX).read_text()), table)
            placed = placed_copy_cuts(bundle, flat=False)
            self.assertTrue(set(map(tuple, placed.cards.points)) <= set(map(tuple, placed.occluders.points)))
        copy, = copies
        records = [r for r in mesh_bundle.opening_records(copy) if r["choice"]["card"]]
        self.assertEqual(len(records), len(captured))
        self.assertEqual(sorted(len(record["source_triangles"]) for record in records),
                         sorted(len(pocket.tris) for pocket, _, _ in captured))
        from r3d.mesh_source import alpha_kept_source
        _, keep = alpha_kept_source(source, job.settings.alpha_keep)
        rows = np.arange(len(source.tri_v))[keep]
        for (pocket, _, _), record in zip(captured, records, strict=True):
            np.testing.assert_array_equal(record["source_triangles"], rows[pocket.tris])
            np.testing.assert_array_equal(record["front_triangles"], rows[pocket.front])
        pages = [blob for _, kind, blob in entries if kind == texture_asset.TYPE]
        self.assertEqual(len(pages), 1, "the openings must share a texture page")
        self.assertEqual(texture_asset.decode(pages[0]).format, texture_asset.INDEX4)

    @needs_llvm
    def test_opening_texel_size_follows_visible_probes(self):
        from r3d import mesh_import
        from r3d.poses import focal_px

        scene = self.scene()
        job, = scene.renderers
        job.settings.openings.choice = "card"
        camera = scene.camera.components["camera"]
        panel = (112, 92)
        eye = np.asarray(scene.camera.position)
        probes = np.array([eye + [0., 0., 1.], eye])
        closer = eye * [1., 1., .5]
        path = (*panel, camera.half_fov_short_tan, camera.near_z, [np.r_[closer, 0., 0., -1.]])
        with (patch("r3d.poses.path_poses", return_value=path),
              patch("r3d.cards.openings.street.street_eyes", return_value=probes),
              record_captures() as captured,
              patch.object(mesh_import, "switch_inputs", return_value=(panel, 1., 1.))):
            mesh_import.bake_geometry(job, scene, carve=True)
        self.assertTrue(captured)
        for pocket, pixel, image in captured:
            span = np.ptp(pocket.loops[0], axis=0)
            distances = np.linalg.norm(probes[pocket.visible_eyes] - pocket.centre, axis=1)
            expected = np.median(distances) / focal_px(*panel, camera.half_fov_short_tan)
            np.testing.assert_array_equal(pocket.nearest_eye, eye)
            self.assertAlmostEqual(pixel, expected)
            np.testing.assert_array_equal(image.shape[:2][::-1], np.ceil(span / expected))

    @needs_llvm
    def test_registration_head_on(self):
        from scipy.spatial.transform import Rotation

        from r3d import mesh_bundle, mesh_import
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.leaks import probe_depth, see_through_count
        from r3d.poses import camera_rays
        from r3d.ray_query import RayQuery

        scene = self.scene()
        job, = scene.renderers
        job.settings.openings.choice = "card"
        source = mesh_import.load_source(job.settings)
        with record_captures() as captured:
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
        shape, = geometry.shapes
        vertices = 0
        records = [r for r in mesh_bundle.opening_records(shape) if r["choice"]["card"]]
        for (pocket, pixel, image), stored in zip(captured, records, strict=True):
            plane = pocket.hole.plane
            from r3d.geometry import weld_keeping

            size = stored["choice"]["vertices"]
            within = ((shape["tris"] >= vertices) & (shape["tris"] < vertices + size)).all(axis=1)
            points, faces = weld_keeping(shape["positions"][vertices:vertices + size], shape["tris"][within] - vertices)
            # Registration measures the picture plane. Reveal normals point into the aperture.
            depth = plane.depth(points)
            picture = np.isclose(depth[faces], pocket.card_depth, atol=1 / job.settings.position_scale).all(axis=1)
            card = dict(positions=points, tris=faces[picture])
            self.assertTrue(picture.any())
            vertices += size
            np.testing.assert_allclose(plane.uv(np.asarray(stored["corners"])),
                                       stored[mesh_bundle.OPENING_RIM]["polygons"][0])
            self.assertTrue((pocket.lip > 0.).all())
            degrees, error = registration(self, pocket, card, source, pixel)
            print(f"opening normal error {degrees:.2f} degrees, outline error {error:.2f} px")
            lo, hi = pocket.outline.min(axis=0), pocket.outline.max(axis=0)
            axes = np.array([plane.u, plane.v])
            offset = (plane.d0 - pocket.card_depth) * plane.n
            centre = (lo + hi) / 2 @ axes + offset
            positions = card["positions"]
            tilted = centre + Rotation.from_rotvec(plane.v * (2 * REGISTRATION_DEGREES),
                                                  degrees=True).apply(positions - centre)
            with self.assertRaisesRegex(AssertionError, "card normal error") as red:
                registration(self, pocket, card | {"positions": tilted}, source, pixel)
            print(f"tilted card rejected: {red.exception}")
            if len(pocket.rim.polygons[0]) > 4:
                box = np.array([[hi[0], lo[1]], lo, hi, [lo[0], hi[1]]]) @ axes + offset + plane.u * pixel * 2
                with self.assertRaisesRegex(AssertionError, "card outline error") as red:
                    registration(self, pocket, dict(positions=box, tris=QUAD_TRIANGLES), source, pixel)
                print(f"shifted quad rejected: {red.exception}")

            panel = (896, 736)
            lens = scene.camera.components["camera"].half_fov_short_tan
            # Keep the whole rim in frame so a one-texel inset is visible even for a nearby probe.
            half_span = (hi - lo).max() / 2
            eye = centre + (half_span + pixel) / lens * plane.n
            origins, directions = camera_rays(*panel, lens, eye, -plane.n, 1)
            from r3d.cards.openings.rims import polygon

            distance = (offset @ plane.n - origins @ plane.n) / (directions @ plane.n)
            uv = plane.uv(origins + directions * distance[:, None])
            covered = polygon(np.asarray(stored[mesh_bundle.OPENING_RIM]["polygons"][0])).contains_points(uv)
            reference = np.where(covered, distance, np.inf).reshape(panel[::-1])
            depth = probe_depth(RayQuery(positions, card["tris"]), origins, directions)
            self.assertEqual(see_through_count(reference, depth.reshape(panel[::-1])), 0)
            if len(pocket.rim.polygons[0]) > 4:
                span = hi - lo
                pitch = span / image.shape[:2][::-1]
                inset = centre + ((plane.uv(positions) - (lo + hi) / 2) * (1 - 2 * pitch / span)) @ axes
                depth = probe_depth(RayQuery(inset, card["tris"]), origins, directions)
                leaks = see_through_count(reference, depth.reshape(panel[::-1]))
                self.assertGreater(leaks, 0)
                print(f"one-texel inset rejected: {leaks} see-through pixels")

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
        pocket = Pocket(hole, 0., np.empty(0, dtype=int), rim, False, STREET_EYES[1])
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
        np.testing.assert_array_equal(rim_mask(pocket.rim.polygons, *size), expected)

        # Projecting along a ray with a tangential component shifts the tab's edge.
        oblique = replace(plane, u=plane.u + plane.n)
        wrong = hole_rim(hole, wall_rims(source, oblique))
        self.assertIsNotNone(wrong)
        shifted = rim_mask(wrong.polygons, *size)
        with self.assertRaises(AssertionError) as red:
            np.testing.assert_array_equal(shifted, expected)
        errors = np.count_nonzero(shifted != expected)
        self.assertIn("Arrays are not equal", str(red.exception))
        print(f"oblique rim rejected: {errors} texels disagree with frontal coverage")

    def test_quad_card_captures_islands(self):
        from r3d.cards.openings.capture import rim_mask
        from r3d.cards.openings.emit import rim_mesh
        from r3d.geometry import face_normals

        outer = np.array([[-2., -2.], [2., -2.], [2., 2.], [-2., 2.]])
        island = np.array([[-1., -1.], [-1., 1.], [1., 1.], [1., -1.]])
        elbow = np.array([[-2., -2.], [2., -2.], [2., 0.], [0., 0.], [0., 2.], [-2., 2.]])
        for loops in ((elbow,), (elbow, island)):
            with self.subTest(rings=len(loops)):
                card = frontal_pocket(loops, 4, np.empty((0, 3)))
                self.assertEqual(len(rim_mesh(card)[2]), 2)
        diamond = np.array([[0., -2.], [2., 0.], [0., 2.], [-2., 0.]])
        rotated = frontal_pocket((diamond,), 4, np.empty((0, 3)))
        self.assertEqual(set(map(tuple, rotated.outline)), set(map(tuple, diamond)))
        pocket = frontal_pocket((outer, island), 4, np.empty((0, 3)))
        plane = pocket.hole.plane
        points, _, triangles = rim_mesh(pocket)

        print(f"island card {len(triangles)} triangles")
        self.assertEqual(len(triangles), 2)
        self.assertTrue(rim_mask(pocket.loops, 4, 4).all())
        np.testing.assert_array_equal(plane.uv(points), outer)
        self.assertEqual(len(np.unique(triangles)), len(points))
        normals, areas = face_normals(points, triangles)
        np.testing.assert_array_equal(normals, np.broadcast_to(plane.n, normals.shape))
        self.assertEqual(areas.sum(), 16.)

    def test_arch_pitch(self):
        from dataclasses import replace
        from r3d.cards.openings.capture import texel_size

        arch = np.array([[-1., -1.], [1., -1.], [1., 0.], [0., 1.], [-1., 0.]])
        pocket = frontal_pocket((arch,), 4, arch)
        eye = np.array([0., 0., 2.])
        resolution = 100
        for lip, envelope in ((0., None), (1., None), (0., 2 * arch)):
            with self.subTest(lip=lip, extended=envelope is not None):
                card = replace(pocket, nearest_eye=eye, lip=lip, envelope=envelope)
                pitch = texel_size(card, (resolution,) * 2, .5)
                self.assertAlmostEqual(pitch, eye[-1] / resolution)

    def test_median_visible_pitch(self):
        from dataclasses import replace
        from r3d.cards.openings.capture import texel_size

        rim = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        pocket = frontal_pocket((rim,), 2, rim)
        eyes = np.array([[0., 0., z] for z in (.01, .02, 2., 4.)])
        card = replace(pocket, nearest_eye=eyes[0], visible_eyes=np.array([0, 2, 3]))
        fields = {}
        pitch = texel_size(card, (100, 100), .5, eyes=eyes, choice=fields)
        self.assertAlmostEqual(pitch, .02)
        self.assertAlmostEqual(fields["nearest_probe_pixel"], .0001)
        self.assertEqual(fields["pitch_bound"], "none")
        unseen = replace(card, visible_eyes=np.empty(0, dtype=int))
        with patch("r3d.cards.openings.capture.log") as logged:
            fallback = texel_size(unseen, (100, 100), .5, slot=0, eyes=eyes)
        self.assertEqual(fallback, fields["nearest_probe_pixel"])
        self.assertIn("fallback", logged.call_args.args[0])

    def test_split_picture_mips(self):
        from r3d.cards import CARD_MIP_LEVELS
        from r3d.cards.emit import UV_SCALE
        from r3d.cards.openings.capture import capture_opaque, texel_grid
        from r3d.cards.openings.emit import opening_mesh, opening_shape, rim_mesh
        from r3d.cards.pages import PAGE_CONTENT_SIDE, PAGE_PADDING
        from r3d.light import to_srgb8
        from r3d.texture import texture_asset

        block = PAGE_PADDING
        side = PAGE_CONTENT_SIDE + 2 * block
        rim = np.array([[0., 0.], [side, 0.], [side, side], [0., side]])
        pocket = frontal_pocket((rim,), 2, rim)
        plane = pocket.hole.plane
        args = plane, pocket.loops, (0., np.inf), 1., None, None, None
        with self.assertRaisesRegex(ValueError, "exceeds one page at pitch"):
            capture_opaque(*args)

        def shade(source, job, scene, origins, directions):
            checker = (plane.uv(origins) // block).sum(axis=1) % 2
            return np.repeat((.2 + checker[:, None] * .2), 3, axis=1), np.ones(len(origins), bool)

        with patch("r3d.cards.openings.capture.shade_rays", side_effect=shade):
            image = capture_opaque(*args, tiled=True)
        meshes = rim_mesh(pocket, (side, side))
        self.assertEqual(len(meshes), 4)
        shape, _ = opening_shape([pocket], [image], meshes, shape=opening_mesh(meshes), tonemap_white=0.)
        points = plane.uv(shape["positions"]).reshape(len(meshes), -1, 2)
        coords = shape["vertex_uvs"].reshape(points.shape) / UV_SCALE
        original = to_srgb8(image, 0.)
        light = texture_asset.display_luma(np.rint(original.mean(axis=(0, 1))))
        for level in range(CARD_MIP_LEVELS):
            step = 1 << level
            rendered = np.zeros_like(original[::step, ::step], dtype=float)
            coverage = np.zeros(rendered.shape[:2], dtype=int)
            for quad, uv, page in zip(points, coords, shape["page_of_card"], strict=True):
                texture = shape["pages"][page]
                x, y = quad[0].astype(int) // step
                w, h = (quad[2] - quad[0]).astype(int) // step
                centres = texel_grid(w, h).reshape(h, w, 2)
                samples = (uv[0] + centres * (uv[2] - uv[0])) / step
                u, v = np.moveaxis(samples.astype(int), -1, 0)
                data = np.asarray(texture.levels[level])
                palette = np.asarray(texture.palette) * light / texture_asset.ONE
                rendered[y:y + h, x:x + w] = palette[data[v, u]]
                coverage[y:y + h, x:x + w] += 1
                if x:
                    gutter = palette[data[v[:, 0], u[:, 0] - 1]]
                    np.testing.assert_allclose(gutter, original[::step, ::step][y:y + h, x - 1], atol=1.)
            np.testing.assert_array_equal(coverage, 1)
            np.testing.assert_allclose(rendered, original[::step, ::step], atol=1.)

    @needs_llvm
    def test_common_texture_budget(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.texture.texture_asset import pack_ltex

        def packed(budget=None):
            scene = self.scene()
            job, = scene.renderers
            job.settings.openings.texture_bytes = budget
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
            shape, = geometry.shapes
            choices = [record["choice"] for record in mesh_bundle.opening_records(shape)]
            sizes = [len(pack_ltex(page)) for page in shape["pages"]]
            return choices, sizes

        references, sizes = packed()
        budget = min(sizes)
        self.assertGreater(sum(sizes), budget)
        cards, sizes = packed(budget)
        self.assertLessEqual(sum(sizes), budget)
        scale = next(card["scale"] for card in cards if card["card"])
        self.assertGreater(scale, 1.)
        for card, reference in zip(cards, references, strict=True):
            if not card["card"]:
                self.assertNotIn("pitch", card)
                continue
            self.assertEqual(card["pitch_bound"], "budget")
            self.assertAlmostEqual(card["pitch"], card["probe_pixel"] * scale)
            if reference["card"]:
                self.assertAlmostEqual(card["probe_pixel"], reference["pitch"])
            self.assertEqual(card["scale"], scale)
        with self.assertRaisesRegex(ValueError, "texture budget"):
            packed(budget - 1)

    @needs_llvm
    def test_grazing_lip_capture(self):
        from r3d import mesh_import

        scene = self.scene()
        job, = scene.renderers
        job.settings.openings.choice = "card"
        # A coarse output tick pushes the card deep behind the grazing cut.
        job.settings.position_scale = 4
        with (patch("r3d.cards.openings.street.street_eyes", return_value=np.array([[8., 1., .5]])),
              record_captures() as captures):
            mesh_import.bake_geometry(job, scene, carve=True)
        self.assertTrue(captures)

    @needs_llvm
    def test_proud_frame_fill(self):
        from r3d.cards.openings.capture import capture, capture_opaque
        from tests.test_r3d_reference import plane_source, square, sun_scene

        pocket, _ = self.cut_fixture()
        jamb = np.asarray(square(z=.5)) * [.125, 1., 1.]
        source = plane_source(jamb, square())
        job, scene = sun_scene([1., 0., 1.])
        args = pocket.hole.plane, pocket.loops, (-1., np.inf), .125, source, job, scene
        rgb, hits = capture(*args)
        self.assertTrue(hits.all())
        self.assertTrue((~rgb.any(axis=-1)).any())
        image = capture_opaque(*args)
        self.assertEqual(np.count_nonzero(~image.any(axis=-1)), 0)

    @needs_llvm
    def test_wall_cut_at_piece_floor(self):
        from r3d import mesh_bundle, simplify
        from r3d.cards.openings.emit import rim_mesh
        from r3d.cards.openings.report import opening_leaks
        from r3d.cards.openings.rims import rim_ticks
        from r3d.lit_mesh import POSITION_SCALE
        from r3d.objects import allocate
        from r3d.ray_query import STEP, RayQuery

        def floor(pieces, *args):
            piece, = pieces
            share = allocate.FLOOR_SHARES[-2]
            error = allocate.cap(piece, share)
            print("floor", error)
            return allocate.SharedError(error, {piece.name: allocate.piece_count(piece, error, share)}, share)

        pocket, source = self.cut_fixture()
        from dataclasses import replace
        from r3d.cards.openings.ornaments import cut_wall
        from shapely import Polygon, constrained_delaunay_triangles
        from r3d.cards.openings.walls import LAYER

        arch = np.array([[-2., -1.], [2., -1.], [2., 0.], [0., 1.], [-2., 0.]])
        pocket = replace(pocket, rim=pocket.rim._replace(polygons=(arch,)))
        facade = Polygon(source.p[:, :2], [arch])
        pieces = constrained_delaunay_triangles(facade)
        xy = np.concatenate([np.asarray(t.exterior.coords)[:-1] for t in pieces.geoms])
        source.p = np.column_stack((xy, np.full(len(xy), LAYER)))
        source.tri_v = np.arange(len(xy)).reshape(-1, 3)
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        source.p, source.tri_v, _ = simplify.densify(source.p, source.tri_v, source.tri_m, 1.)
        source.tri_o = np.arange(len(source.tri_v))
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        source.uv = source.p[:, :2]
        source.colors = source.p
        source.tri_t = source.tri_v
        plane = replace(pocket.hole.plane, tris=source.tri_o)
        pocket = replace(pocket, hole=replace(pocket.hole, plane=plane), card_depth=.55)
        eyes = np.array([[3., 0., 2.], [-3., 0., 2.], [2.1, 0., 2 * LAYER]])
        grazing = [16., 0., LAYER + 2 * STEP]
        probes = np.vstack((eyes, grazing))
        placed = pocket.behind_wall(probes, source.p)
        with self.subTest("grazing extent"):
            self.assertTrue((placed.lip <= np.ptp(arch, axis=0) + STEP).all(), placed.lip)
        points, _, triangles = rim_mesh(placed)
        rim = dict(points=rim_mesh(replace(pocket, card_depth=0.))[0].tolist())
        record = {mesh_bundle.OPENING_RIM: rim, "source_triangles": [], "choice": {"wall": 0}}
        cut, _ = cut_wall(source, [(pocket, rim)], np.zeros(len(source.tri_v), dtype=bool))
        with patch.object(allocate, "allocate", floor):
            pos, _, faces, _ = simplify.simplify(
                cut.p, cut.colors, cut.tri_v, cut.tri_m.astype(int), len(cut.tri_v), colour_deviation=1.,
                locked_ticks=rim_ticks([record], POSITION_SCALE), allocation=simplify.Allocation())
        after = RayQuery(np.vstack((pos, points)), np.vstack((faces, triangles + len(pos))))
        from r3d.poses import camera_rays
        from r3d.cards.openings.report import LEAK_SIDE
        before = RayQuery(source.p, source.tri_v)
        leaks = opening_leaks(before, after, probes, [record], 1.)
        over = 0
        for eye in probes:
            origins, directions = camera_rays(LEAK_SIDE, LEAK_SIDE, 1., eye, -eye, 1)
            from r3d.cards.openings.rims import polygon

            wall_hit, distance, _ = before.first_hits(origins, directions)
            where = origins[wall_hit] + directions[wall_hit] * distance[wall_hit, None]
            wall_hit[wall_hit] = ~polygon(pocket.outline).contains_points(plane.uv(where))
            hit, _, ids = after.first_hits(origins, directions)
            over += np.count_nonzero(wall_hit & hit & (ids >= len(faces)))
        print("card over wall", over, "lip", placed.lip.max())
        with self.subTest("card over wall"):
            self.assertEqual(over, 0)
        targets = arch @ np.array([plane.u, plane.v]) + LAYER * plane.n
        origins = np.broadcast_to(eyes[-1], targets.shape)
        rays = targets - origins
        card = RayQuery(points, triangles)
        with self.subTest("oblique rim"):
            self.assertTrue(card.first_hits(origins, rays)[0].all())
        print("floor wall", len(faces), "card", len(triangles), "leaks", leaks)
        self.assertEqual(leaks, {0: 0})

    @needs_llvm
    def test_facade_volume_at_floor(self):
        from dataclasses import replace
        from shapely import Polygon, box, constrained_delaunay_triangles, contains_xy, union_all
        from r3d.cards.openings.choice import opening_candidates
        from r3d.cards.openings import capture, report
        from r3d.cards.openings.emit import opening_mesh, rim_mesh
        from tests.test_r3d_reference import sun_scene, soup, corner_normals, coincident_faces
        from r3d import mesh_bundle
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.cards.openings.rims import rim_locks
        from r3d.geometry import compact
        from r3d.mesh_source import with_triangles
        from r3d.objects import allocate
        from r3d.ray_query import RayQuery

        arch = Polygon([(-1., -1.), (1., -1.), (1., .5), (0., 1.), (-1., .5)])
        leaf = box(1.4, -1., 3., .5)
        door = box(1.2, -1., 3.2, 1.).difference(box(1.4, -2., 3., .5))
        openings = [arch, door, box(3.4, -1., 5.4, 1.), box(5.6, -1., 7.6, 1.)]
        scale = 400
        eyes = np.array([[x, .1, 3.] for x in (-19., -3., 3., 19.)])
        pocket, source = self.cut_fixture()
        plane = pocket.hole.plane
        pier, sill, frame = range(EXTRA, EXTRA + 3)
        faces, owners = [], []

        def surface(shape, depth, owner, *, side=False):
            for triangle in constrained_delaunay_triangles(shape).geoms:
                uv = np.asarray(triangle.exterior.coords)[:-1]
                points = np.column_stack((uv, np.full(len(uv), depth)))
                if side:
                    points = points[:, [2, 1, 0]]
                faces.append(points * [-1., 1., -1.])
                owners.append(owner)

        skin = .02
        surface(box(-2., -2., 9., 2.).difference(union_all([*openings, leaf])), skin, WALL)
        first = len(faces)
        surface(leaf, skin, WALL)
        leaf_rows = np.arange(first, len(faces))
        surface(box(3.4, 1., 7.6, 1.1), -skin, WALL)
        surface(box(10., -2., 12., 2.), .15, WALL)
        plane = replace(plane, tris=np.arange(len(faces)))
        surface(box(-.36, -.7, .31, .7), -.85, pier, side=True)
        surface(box(3., -.9, 5.8, -.7), -.12, sill)
        pockets = []
        for shape in openings:
            first = len(faces)
            lo = shape.bounds[0]
            for x in np.linspace(lo + .1, lo + 1.8, 24):
                surface(box(x, .2, x + .05, .3), -.36, frame)
            front = np.arange(first, len(faces))
            pockets.append(replace(pocket, hole=replace(pocket.hole, plane=plane),
                                   footprint=np.asarray(shape.exterior.coords)[:-1], front=front))
        source.p = np.reshape(faces, (-1, 3))
        source.tri_t = source.tri_v = np.arange(len(source.p)).reshape(-1, 3)
        source.tri_o = np.array(owners)
        source.tri_m = np.zeros(len(faces), dtype=int)
        source.uv, source.colors = source.p[:, :2], None
        source.object_names = list(map(str, range(frame + 1)))
        before = RayQuery(source.p, source.tri_v)
        job, scene = sun_scene([0., 0., 1.])
        source.names, source.textures = ["frame", "leaf"], [None, None]
        source.materials = {"leaf": {"Kd": (1., 0., 0.)}, "frame": {"Kd": (0., 0., 1.)}}
        source.tri_m[leaf_rows] = source.names.index("leaf")
        source.corner_normals = corner_normals(source.p, source.tri_v)
        source.twin = coincident_faces(source.p, source.tri_v)[0]
        source.bounce = None
        source.intersector = soup.rays(soup.Soup(source.p, source.tri_v))
        price = opening_candidates(source, pockets, before, eyes, 1, 24., "card", tick=1 / scale)
        plain = allocate.Piece("plain", *compact(source.p, source.tri_v[plane.tris]), 1)
        pitch = .01

        def pixels(shape):
            if shape.is_empty:
                return 0
            x, y, right, top = shape.bounds
            grid = np.mgrid[x + pitch / 2:right:pitch, y + pitch / 2:top:pitch]
            return int(contains_xy(shape, *grid).sum())

        for share in (allocate.FLOOR_SHARE, *allocate.FLOOR_SHARES[-2:]):
            choice = price(share)
            self.assertEqual(len(choice.kept), len(openings))
            cuts = [(p, dict(points=[])) for _, p in choice.kept]
            keep = ~choice.owned
            rest = with_triangles(source, source.tri_v[keep], source.tri_t[keep], source.tri_m[keep],
                                  tri_o=source.tri_o[keep])
            cut, _ = cut_wall(rest, cuts, choice.owned)
            rings = np.concatenate([r["points"] for _, r in cuts])
            points, triangles = compact(cut.p, cut.tri_v[cut.tri_o == WALL])
            locked = rim_locks(np.rint(points * scale), np.rint(rings * scale))
            wall = allocate.Piece("wall", points, triangles, 1, vertex_lock=locked)
            lips = np.concatenate([p.lip.ravel() for p, _ in cuts])
            ratios = [Polygon(p.aperture).area / Polygon(p.outline).area for p, _ in cuts]
            errors = {}
            for name, (p, _) in zip(("arch", "door", "left", "right"), cuts, strict=True):
                errors[name] = pixels(Polygon(p.outline).difference(Polygon(p.aperture)))
            bay, _ = cuts[openings.index(door)]
            errors["leaf_rest"] = pixels(leaf.intersection(union_all(
                [Polygon(plane.uv(t)) for t in cut.p[cut.tri_v[cut.tri_o == WALL]]])))
            rows = np.union1d(bay.front, bay.tris)
            image = capture.capture_opaque(plane, bay.loops, (bay.near, bay.card_depth), pitch, source, job, scene,
                                           triangles=np.union1d(rows, bay.fragments), tiled=True, footprint=bay.outline)
            quad, = bay.loops
            uv = quad[0] + capture.texel_grid(*image.shape[1::-1]) @ (quad[[1, -1]] - quad[0])
            threshold = contains_xy(leaf, *uv.T) & (uv[:, 1] < leaf.bounds[1] + pitch)
            self.assertTrue(threshold.any())
            errors["threshold"] = int((image.reshape(-1, 3)[threshold, 0] < .5).sum())
            with self.subTest(share=share, mechanism="leaf extent"):
                self.assertTrue(Polygon(bay.aperture).covers(leaf))
                self.assertTrue(choice.owned[leaf_rows].all())
            quads = [Polygon(p.loops[0]) for p, _ in cuts]
            errors["lip"] = sum(pixels(a.intersection(b)) for a, b in zip(quads, quads[1:]))
            errors["plane"] = sum(pixels(Polygon(p.outline).symmetric_difference(
                Polygon(p.outline + (p.card_depth - skin - 1 / scale) * np.array([1., 0.])))) for p, _ in cuts)
            reduced = []
            for owner, name in ((pier, "pier"), (sill, "sill")):
                pos, tris = compact(cut.p, cut.tri_v[cut.tri_o == owner])
                locks = rim_locks(np.rint(pos * scale), np.rint(rings * scale))
                piece = allocate.Piece(name, pos, tris, 1, vertex_lock=locks)
                pos, tris, _ = piece._candidate(allocate.cap(piece, share))
                reduced.append(pos[tris])
                axes = [2, 1] if owner == pier else [0, 1]
                projected = union_all([Polygon(t[:, axes]) for t in pos[tris]])
                target = box(-.02, -.7, .36, .7) if owner == pier else box(-5.4, -.9, -3.4, -.7)
                errors[name] = pixels(projected.intersection(target))
                if owner == sill:
                    required = np.column_stack((np.asarray(target.exterior.coords)[:-1], np.full(4, .12)))
                    errors["border"] = (~rim_locks(np.rint(required * scale), np.rint(rings * scale))).sum()
            records = []
            for p, rim in cuts:
                corners = p.outline @ np.array([plane.u, plane.v]) - p.card_depth * plane.n
                rim["polygons"] = [p.aperture.tolist()]
                records.append({mesh_bundle.OPENING_RIM: rim, "corners": corners,
                                "source_triangles": np.union1d(p.front, p.tris),
                                "choice": {"wall": 0, "quad": p.loops[0]}})
            cards = opening_mesh([rim_mesh(p) for p, _ in cuts])
            with self.subTest(share=share, mechanism="joint ring price"):
                def floors(mesh, pins=None):
                    from r3d.geometry import weld_keeping
                    from r3d.simplify import rest_piece

                    total = 0
                    for owner in np.unique(mesh.tri_o):
                        xyz, faces = compact(mesh.p, mesh.tri_v[mesh.tri_o == owner])
                        xyz, faces = weld_keeping(xyz, faces)
                        ticks = np.rint(xyz * scale)
                        locks = np.zeros(len(xyz), dtype=bool) if pins is None else rim_locks(ticks, np.rint(pins * scale))
                        xyz[locks] = ticks[locks] / scale
                        labels = np.full(len(faces), owner)
                        piece, _, _ = rest_piece(owner, xyz, np.zeros_like(xyz), faces, labels, labels, locks)
                        total += allocate.drawn_floor(piece, share)
                    return total

                delta = floors(source) - floors(cut, rings) - len(cards["tris"])
                charged = sum(row.floor_saved for row in choice.prices) - len(cards["tris"])
                print("floor delta", delta, charged)
                self.assertEqual(charged, delta)
            pos, tris, _ = wall._candidate(allocate.cap(wall, share))
            pos = np.vstack([pos[tris], *reduced]).reshape(-1, 3)
            tris = np.arange(len(pos)).reshape(-1, 3)
            drawn = np.vstack((tris, cards["tris"] + len(pos)))
            after = RayQuery(np.vstack((pos, cards["positions"])), drawn)
            inspection = SimpleNamespace(planes=[plane], src=source, source_rows=np.arange(len(faces)), scale=scale,
                                         walls=np.where(source.tri_o == WALL, 0, -1), cards=np.arange(len(drawn)) >= len(tris),
                                         rest=RayQuery(pos, tris))
            with patch.object(report, "opening_rays", wraps=report.opening_rays) as probe:
                audit = report.opening_leaks(before, after, eyes, records, 1., inspection=inspection)
            for key in report.DEFECTS:
                errors[key] = sum(row[key] for row in audit)
            actual = probe.call_args.args[0]
            errors["projection"] = sum(pixels(Polygon(plane.uv(actual) + plane.depth(actual)[:, None] * slope)
                                              .symmetric_difference(Polygon(p.outline + p.card_depth * slope)))
                                       for slope in (np.array([1., 0.]), np.array([-1., 0.])))
            print("facade", share, ratios, np.percentile(lips, [0, 50, 90, 100]),
                  allocate.drawn_floor(plain, share), allocate.drawn_floor(wall, share), errors)
            for key, count in errors.items():
                with self.subTest(share=share, mechanism=key):
                    self.assertEqual(count, 0)

    @contextmanager
    def railing_fixture(self, bars, panel, window="paired"):
        from r3d import mesh_import, reference_render
        from r3d.import_settings import load_geometry
        from test_card_floor_saving import plate

        source, job, scene = self.panel_fixture(window)
        load_geometry({"openings": {"metre": UNIT, "choice": "card"}, "curves": True}, job.settings)
        job.renderer.variant.triangles = 900
        points, faces = plate(cells=4)
        width = .02
        groups = []
        for left, right, y, z in bars:
            groups.append(len(source.tri_v) + np.arange(len(faces)))
            vertices = points[:, [0, 2, 1]] * [right - left, width, 1.] + [left, y, z]
            source.tri_v = np.vstack((source.tri_v, faces + len(source.p)))
            source.p = np.vstack((source.p, vertices))
            source.tri_o = np.r_[source.tri_o, np.full(len(faces), len(source.object_names))]
            source.object_names.append(str(len(source.object_names)))
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        for rows, colour in zip(groups, np.eye(3)[:len(groups)], strict=True):
            material = str(len(source.names))
            source.tri_m[rows] = len(source.names)
            source.names.append(material)
            source.textures.append(None)
            source.materials[material] = {"Kd": colour}
        with (record_captures() as captured,
              patch.object(reference_render, "load_source", return_value=source),
              patch.object(mesh_import, "load_source", return_value=source),
              patch.object(mesh_import, "log", wraps=mesh_import.log) as log,
              patch("r3d.mesh_source.load_source", return_value=source),
              patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
              patch.object(mesh_import, "switch_inputs", return_value=(panel, 1., 1.))):
            yield source, job, scene, groups, captured, log

    @needs_llvm
    def test_thin_part_parallax(self):
        import json
        from dataclasses import replace
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.cards.openings import pockets, REPORT_SUFFIX
        from r3d.cards.openings.emit import PAGE_BYTES
        from r3d.cards.openings.choice import flat_parallax, PARALLAX_LIMIT
        from r3d.cards.openings.report import DEFECTS
        from r3d.poses import focal_px
        from r3d.ray_query import RayQuery, STEP

        length = 1.6
        bars = [(-length / 2, length / 2, y, z) for y, z in ((-.5, .034), (.5, .036))]
        panel = (560, 560)
        # A planar wall clears the card by one ray step.
        glass_z = -STEP
        pane = np.array([[x, y, glass_z] for y in (-1., 1.) for x in (-1., 1.)])
        detect = pockets.pockets
        glass = pane[QUAD_TRIANGLES]
        with (self.railing_fixture(bars, panel, "single") as fixture, tempfile.TemporaryDirectory() as work,
              patch("r3d.cards.openings.report.LEAK_SIDE", panel[0]),
              patch.object(pockets, "pockets",
                           side_effect=lambda src, holes, query, _, missing: detect(src, holes, query, glass, missing))):
            source, job, scene, groups, captured, log = fixture
            job.settings.openings.texture_bytes = PAGE_BYTES
            job.settings.position_scale = 200
            geometry = mesh_import.bake_geometry(job, scene)
            for card in (0, "total"):
                log.assert_any_call(f"openings thin parts: card={card} painted=1 shift=1 crossing=0")
            (pocket, _, image), = captured
            query = RayQuery(source.p, source.tri_v)
            focal = focal_px(*panel, scene.camera.components["camera"].half_fov_short_tan)
            shifts = [flat_parallax(pocket, rows, STREET_EYES[pocket.visible_eyes], query, focal) for rows in groups]
            lengths = [np.ptp(curve.knots[:, 0]) for curve in geometry.curves]
            print("bar shifts", shifts, "lengths", lengths)
            self.assertTrue(pocket.has_glass)
            self.assertAlmostEqual(pocket.centre[2], glass_z)
            np.testing.assert_allclose(shifts, PARALLAX_LIMIT, atol=.1)
            self.assertLess(shifts[0], PARALLAX_LIMIT)
            self.assertGreater(shifts[1], PARALLAX_LIMIT)
            np.testing.assert_allclose(lengths, [length])
            curve, = geometry.curves
            np.testing.assert_allclose(curve.knots[:, 2], bars[1][-1])
            record, = mesh_bundle.opening_records(geometry.shapes[0])
            for rows, expected in zip(groups, (True, False), strict=True):
                np.testing.assert_array_equal(np.isin(rows, record["front_triangles"]), expected)
            red, green, blue = np.moveaxis(image, -1, 0)
            self.assertTrue((red > blue).any())
            np.testing.assert_array_equal(green, blue)
            folder = pathlib.Path(work)
            mesh_import.write_baked(job, scene, folder, job.asset_name, geometry)
            bundle = mesh_bundle.start_file(job, folder)
            audit, = json.loads(bundle.with_suffix(REPORT_SUFFIX).read_text())
            self.assertFalse(any(audit[key] for key in DEFECTS))
            self.assertGreater(audit["foreground"], 0)
            # Even in the same asset slot, a tube on the painted bar is a defect.
            delta = np.subtract(bars[0][-2:], bars[1][-2:])
            geometry.curves[0] = replace(curve, knots=curve.knots + np.r_[0., delta])
            with self.assertRaisesRegex(ValueError, r"[1-9]\d* pixels in front"):
                mesh_import.write_baked(job, scene, folder, job.asset_name, geometry)

    @needs_llvm
    def test_whole_railing_curves(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.openings import capture

        bars = ((-.8, .8, -.5, -.04), (.3, 1.7, 0., -.04), (-.6, .6, .5, .35))
        with (self.railing_fixture(bars, (64, 64)) as fixture,
              patch.object(capture, "capture_opaque", wraps=capture.capture_opaque) as picture):
            _, job, scene, groups, captured, log = fixture
            job.settings.openings.choice = None  # Exercise capture even when the lid outweighs the railing.
            geometry = mesh_import.bake_geometry(job, scene)
        for card in (0, "total"):
            log.assert_any_call(f"openings thin parts: card={card} painted=1 shift=0 crossing=1")
        record, = mesh_bundle.opening_records(geometry.shapes[0])
        owned = np.union1d(record["front_triangles"], record["source_triangles"])
        painted = picture.call_args.kwargs["triangles"]
        lengths = sorted(np.ptp(curve.knots[:, 0]) for curve in geometry.curves)
        print("railing", lengths, [np.isin(rows, painted).sum() for rows in groups])
        for name, rows in zip(("inside", "crossing", "foreground"), groups, strict=True):
            with self.subTest(bar=name):
                np.testing.assert_array_equal(np.isin(rows, owned), name == "inside")
                np.testing.assert_array_equal(np.isin(rows, painted), name == "inside")
        (_, _, image), = captured
        red, green, blue = np.moveaxis(image, -1, 0)
        self.assertTrue((red > green).any())
        np.testing.assert_array_equal(green, blue)
        np.testing.assert_allclose(lengths, sorted(right - left for left, right, _, _ in bars[1:]))

    @needs_llvm
    @patch("r3d.cards.openings.choice.ring_cost", return_value=0)
    def test_cut_does_not_create_a_curve(self, _ring_cost):
        from r3d import mesh_bundle, mesh_import, reference_render
        from r3d.curves.thin_parts import thin_parts_at
        from r3d.import_settings import load_geometry
        from test_card_floor_saving import plate

        source, job, scene = self.panel_fixture("paired")
        load_geometry({"openings": {"metre": UNIT, "choice": "card"}, "curves": True}, job.settings)
        job.renderer.variant.triangles = 900
        points, faces = plate(cells=4)
        shelf = points * [1.4, 1., -.14] + [-.7, .75, -.01]
        owner = len(source.object_names)
        source.object_names.append(str(owner))
        source.tri_v = np.vstack((source.tri_v, faces + len(source.p)))
        source.p = np.vstack((source.p, shelf))
        source.tri_o = np.r_[source.tri_o, np.full(len(faces), owner)]
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        budget = job.renderer.variant.triangles
        self.assertFalse(thin_parts_at(source.p, source.tri_v, budget))
        with (patch.object(reference_render, "load_source", return_value=source),
              patch.object(mesh_import, "load_source", return_value=source),
              patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
              patch.object(mesh_import, "switch_inputs", return_value=((64, 64), 1., 1.))):
            geometry = mesh_import.bake_geometry(job, scene)
        record, = mesh_bundle.opening_records(geometry.shapes[0])
        rest = geometry.src
        self.assertIn(np.count_nonzero(rest.tri_o == owner), (0, len(faces)))
        self.assertFalse(thin_parts_at(rest.p, rest.tri_v, budget))
        self.assertFalse(geometry.curves)

    @needs_llvm
    def test_tessellated_wall_ring_floor(self):
        from dataclasses import replace
        from r3d import mesh_bundle
        from r3d.cards.openings.emit import opening_mesh, rim_mesh
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.cards.openings.rims import rim_locks, rim_ticks
        from r3d.lit_mesh import POSITION_SCALE
        from r3d.objects import allocate

        from test_card_floor_saving import plate

        rectangles, allowance = 6, 10
        scale = POSITION_SCALE * 100
        pocket, source = self.cut_fixture()
        points, source.tri_v = plate(cells=37)
        source.p = (points[:, [0, 2, 1]] - [.5, .5, 0.]) * [16., 4., 1.]
        count = len(source.tri_v)
        self.assertGreaterEqual(count, 2000)
        source.tri_m = source.tri_o = np.zeros(count, dtype=int)
        source.uv, source.colors, source.tri_t = source.p[:, :2], source.p, source.tri_v
        plane = replace(pocket.hole.plane, tris=np.arange(count))
        eyes = np.array([[x, 0., 4.] for x in (-7., 0., 7.)])
        records, cuts, meshes = [], [], []
        shares = (allocate.FLOOR_SHARE, *allocate.FLOOR_SHARES[-2:])
        plain = allocate.Piece("plain", source.p, source.tri_v, 1)
        baseline = np.array([allocate.drawn_floor(plain, share) for share in shares])
        floors = [baseline]
        for index in range(rectangles + 1):
            loop = [[-.75, -.875], [.75, -.875]]
            loop += ([[.75, .375], [.5, .75], [0., .875], [-.5, .75], [-.75, .375]]
                     if index == rectangles else [[.75, .875], [-.75, .875]])
            aperture = np.asarray(loop) + [2 * index - rectangles, 0.]
            placed = replace(pocket, hole=replace(pocket.hole, plane=plane), footprint=aperture)
            placed = placed.behind_wall(eyes, source.p, 1 / scale)
            meshes.append(rim_mesh(placed))
            rim = dict(points=[], polygons=[aperture.tolist()])
            cuts.append((placed, rim))
            records.append({mesh_bundle.OPENING_RIM: rim, "corners": meshes[-1][0].tolist(),
                            "source_triangles": (count + index * len(meshes[-1][2])
                                                 + np.arange(len(meshes[-1][2]))).tolist(),
                            "choice": {"wall": 0, "quad": placed.loops[0].tolist()}})
            cut, _ = cut_wall(source, cuts, np.zeros(count, dtype=bool))
            locks = rim_locks(np.rint(cut.p * scale), rim_ticks(records, scale))
            piece = allocate.Piece("wall", cut.p, cut.tri_v, 1, vertex_lock=locks)
            floors.append([allocate.drawn_floor(piece, share) for share in shares])

        for slot, share in enumerate(shares):
            with self.subTest(share=share):
                self.check_floor(cut, opening_mesh(meshes), count, plane, scale, eyes, records, piece, share)
                self.assertLessEqual(floors[-1][slot], baseline[slot] + rectangles * allowance)

    def check_floor(self, cut, cards, count, plane, scale, eyes, records, piece, share):
        from r3d.cards.openings.report import DEFECTS, opening_leaks
        from r3d.objects import allocate
        from r3d.ray_query import RayQuery

        original = SimpleNamespace(object_names=("wall",), p=np.vstack((cut.p, cards["positions"])),
                                   tri_v=np.vstack((cut.tri_v, cards["tris"] + len(cut.p))))
        original.tri_o = np.zeros(len(original.tri_v), dtype=int)
        before = RayQuery(original.p, original.tri_v)
        inspection = SimpleNamespace(planes=[plane], scale=scale, src=original,
                                     source_rows=np.r_[np.arange(len(cut.tri_v)) - len(cut.tri_v),
                                                       count + np.arange(len(cards["tris"]))],
                                     walls=np.where(np.arange(len(original.tri_v)) < len(cut.tri_v), 0, -1))
        pos, faces, _ = piece._candidate(allocate.cap(piece, share))
        inspection.rest = RayQuery(pos, faces)
        drawn = np.vstack((faces, cards["tris"] + len(pos)))
        inspection.cards = np.arange(len(drawn)) >= len(faces)
        after = RayQuery(np.vstack((pos, cards["positions"])), drawn)
        errors = opening_leaks(before, after, eyes, records, 1., inspection=inspection)
        self.assertEqual(len(errors), len(records))
        for row in errors:
            for key in (*DEFECTS, "behind"):
                self.assertEqual(row[key], 0, row)

    @needs_llvm
    def test_aperture_corners_at_floor(self):
        from dataclasses import replace
        from r3d import mesh_bundle
        from r3d.cards.openings.emit import opening_mesh, rim_mesh
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.cards.openings.rims import rim_locks, rim_ticks
        from r3d.geometry import WELD_TOLERANCE
        from r3d.objects import allocate
        from test_mesh_bundle import bundle_fixture

        for case in ("adjacent", "freed", "quad"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                pocket, source = self.cut_fixture()
                plane = pocket.hole.plane
                half_width = np.ptp(pocket.aperture[:, 0]) / 2
                offsets = (-half_width, half_width) if case == "adjacent" else (0.,)
                pockets = [replace(pocket, footprint=pocket.aperture + [x, 0.]) for x in offsets]
                # The shared strip is entirely inside the two apertures. Keep a separate wall for the floor.
                wall = source.p.copy()
                if case == "adjacent":
                    source.p[:, :2] = np.sign(wall[:, :2]) * np.ptp(pocket.aperture, axis=0) / 4
                elif case == "quad":
                    # The supporting skin sits off the nominal plane.
                    source.p[:, 2] = -2 * WELD_TOLERANCE
                source.tri_v = np.vstack((source.tri_v, source.tri_v + len(wall)))
                source.p = np.vstack((source.p, wall + [0., 2 * np.ptp(wall[:, 1]), 0.]))
                count = len(source.tri_v)
                replaced = np.zeros(count, dtype=bool)
                replaced[plane.tris] = case == "freed"
                source.tri_t = source.tri_v = source.tri_v[~replaced]
                source.tri_m = source.tri_o = np.zeros(len(source.tri_v), dtype=int)
                source.uv, source.colors = source.p[:, :2], source.p
                meshes = [rim_mesh(p) for p in pockets]
                cards = opening_mesh(meshes)
                cuts, records = [], []
                for i, (p, mesh) in enumerate(zip(pockets, meshes, strict=True)):
                    rim = dict(points=p.rim.points.tolist(), polygons=[p.aperture.tolist()])
                    cuts.append((p, rim))
                    records.append({mesh_bundle.OPENING_RIM: rim, "corners": mesh[0].tolist(),
                                    "source_triangles": (count + i * len(mesh[2]) + np.arange(len(mesh[2]))).tolist(),
                                    "stand_in_objects": [0],
                                    "choice": {"wall": 0, "card": True, "quad": p.loops[0].tolist()}})
                cut, _ = cut_wall(source, cuts, replaced)
                data, *_ = bundle_fixture(work, positions=cards["positions"], triangles=cards["tris"])
                entries, copies = mesh_bundle.decode(data)
                copies[0][mesh_bundle.OPENINGS] = records
                _, decoded = mesh_bundle.decode(mesh_bundle.encode(entries, copies))
                records = mesh_bundle.opening_records(decoded[0])
                layers = 2 if case == "quad" else 1
                for p, record in zip(pockets, records, strict=True):
                    points = record[mesh_bundle.OPENING_RIM]["points"]
                    self.assertEqual(len(points), layers * len(p.aperture))
                scale = 1 / WELD_TOLERANCE
                ticks = rim_ticks(decoded, scale)
                self.assertTrue(rim_locks(np.rint(cards["positions"] * scale), ticks).all())
                locks = rim_locks(np.rint(cut.p * scale), ticks)
                piece = allocate.Piece("wall", cut.p, cut.tri_v, 1, vertex_lock=locks)
                self.check_floor(cut, cards, count, plane, scale, STREET_EYES, records, piece, allocate.FLOOR_SHARE)

    @needs_llvm
    def test_invalid_rim_before_allocation(self):
        from asset.asset_pack import PackError
        from r3d import mesh_import
        from r3d.cards.openings import ornaments
        from r3d.objects import allocate

        scene = self.scene()
        job, = scene.renderers
        job.settings.openings.choice = "card"
        cut = ornaments.cut_wall

        def corrupt(source, cuts, replaced, **options):
            result = cut(source, cuts, replaced, **options)
            if replaced.any():
                cuts[0][1]["points"] = []
            return result

        with (patch.object(ornaments, "cut_wall", side_effect=corrupt),
              patch.object(allocate, "allocate", side_effect=AssertionError("allocated invalid rim")),
              self.assertRaisesRegex(PackError, "opening [0-9]+.*rim")):
            mesh_import.bake_geometry(job, scene, carve=True)

    def test_lip_ignores_distant_wall_relief(self):
        from r3d.lit_mesh import POSITION_SCALE

        pocket, source = self.cut_fixture()
        tick = 1 / POSITION_SCALE
        distant = source.p + [np.ptp(source.p[:, 0]), 0., tick]
        eyes = np.array([[8., 0., 1.]])
        local = source.p[source.tri_v]
        wall = np.vstack((local, distant[source.tri_v]))
        placed = pocket.behind_wall(eyes, wall, tick)
        np.testing.assert_allclose(placed.lip, pocket.behind_wall(eyes, local, tick).lip)

    def test_rim_lock_releases_split_edges(self):
        from r3d import mesh_bundle
        from r3d.cards.openings.emit import rim_mesh
        from r3d.cards.openings.rims import rim_locks, rim_ticks
        from r3d.lit_mesh import POSITION_SCALE

        pocket, _ = self.cut_fixture()
        points, _, _ = rim_mesh(pocket)
        rim = dict(points=points.tolist(), polygons=[pocket.aperture.tolist()])
        record = {mesh_bundle.OPENING_RIM: rim, "corners": points.tolist(), "source_triangles": [],
                  "choice": {"quad": pocket.loops[0].tolist()}}
        midpoints = (points + np.roll(points, 1, axis=0)) / 2
        ticks = np.vstack((points, midpoints, points.mean(axis=0))) * POSITION_SCALE
        held = rim_locks(ticks, rim_ticks([record], POSITION_SCALE))
        self.assertTrue(held[:len(points)].all())
        self.assertFalse(held[len(points):-1].any())
        self.assertFalse(held[-1])

    def test_pocket_volume_crossing_faces(self):
        from dataclasses import replace
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.geometry import face_normals

        pocket, source = self.cut_fixture()
        pocket = replace(pocket, card_depth=.04)
        # One sheet crosses the right jamb. A perpendicular fin crosses both depth limits.
        extra = np.array([[1., 0., -.02], [3., 0., -.02], [1., .5, -.02],
                          [0., 0., .04], [0., .5, -.04], [0., 0., -.08]])
        source.tri_v = np.vstack((source.tri_v, len(source.p) + np.arange(len(extra)).reshape(-1, 3)))
        source.p = np.vstack((source.p, extra))
        source.colors, source.uv, source.tri_t = source.p, source.p[:, :2], source.tri_v
        source.tri_o = np.arange(len(source.tri_v))
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        cut, _ = cut_wall(source, [(pocket, dict(points=[]))], np.zeros(len(source.tri_v), dtype=bool))
        normal, area = face_normals(cut.p, cut.tri_v)
        original, _ = face_normals(source.p, source.tri_v)
        np.testing.assert_allclose(normal, original[cut.tri_o])
        np.testing.assert_allclose(cut.uv[cut.tri_t], cut.p[cut.tri_v, :2])
        sheet, fin = source.tri_o[-2:]
        self.assertAlmostEqual(area[cut.tri_o == sheet].sum(), .125)
        depths = pocket.hole.plane.depth(cut.p[cut.tri_v[cut.tri_o == fin]])
        epsilon = np.finfo(float).eps
        self.assertTrue(((depths.max(axis=1) <= epsilon) |
                         (depths.min(axis=1) >= pocket.card_depth - epsilon)).all(), depths)
        self.assertTrue((depths < 0.).any() and (depths > pocket.card_depth).any())

    @needs_llvm
    def test_pocket_volume_capture(self):
        from dataclasses import replace
        from r3d.cards.openings.choice import opening_candidates
        from r3d.objects.allocate import FLOOR_SHARE
        from r3d.ray_query import RayQuery, STEP

        pocket, source = self.cut_fixture()
        source.p[:, 2] = -.04
        source.tri_o = np.full(len(source.tri_v), WALL)
        sheet = source.p * [.25, .25, .5]
        for owner, points in ((SCREEN, sheet * [1., 1., .5]), (EXTRA, sheet), (INTERIOR, sheet - [0., 0., 1.])):
            source.tri_v = np.vstack((source.tri_v, source.tri_v[:2] + len(source.p)))
            source.p = np.vstack((source.p, points))
            source.tri_o = np.r_[source.tri_o, owner, owner]
        screen = np.flatnonzero(source.tri_o == SCREEN)
        hidden = np.flatnonzero(source.tri_o == EXTRA)
        pocket = replace(pocket, front=screen, tris=np.flatnonzero(source.tri_o == INTERIOR))
        query = RayQuery(source.p, source.tri_v)
        price = opening_candidates(source, [pocket], query, STREET_EYES, 1, 24., "card", tick=STEP)
        choice = price(FLOOR_SHARE)
        result, = choice.prices
        self.assertGreater(result.cost, result.saved)
        self.assertEqual(result.floor_saved, 0)
        self.assertFalse(result.card)
        # Inspect cross-object ownership independently of this small card's price.
        with patch("r3d.cards.openings.choice.ring_cost", return_value=0):
            choice = price(FLOOR_SHARE)
        (_, kept), = choice.kept
        self.assertTrue(choice.owned[hidden].all())
        self.assertTrue(np.isin(hidden, kept.front).all())

    @needs_llvm
    def test_pocket_volume(self):
        from dataclasses import replace
        from shapely import Polygon, constrained_delaunay_triangles, linestrings, polygons, union_all
        from r3d import mesh_bundle, simplify
        from r3d.cards.openings.emit import rim_mesh
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.cards.openings.report import opening_leaks
        from r3d.cards.openings.rims import rim_ticks
        from r3d.lit_mesh import POSITION_SCALE
        from r3d.objects import allocate
        from r3d.ray_query import RayQuery

        scale = 100 * POSITION_SCALE
        pocket, source = self.cut_fixture()
        # The neighbouring skin carries a shallow scallop between the original corner pins.
        x = np.linspace(-2., 2., 17)
        top = np.column_stack((x, 1. + .06 * np.resize([0., 1., 0., -1.], len(x))))
        arch = np.vstack((top, [2., -1.], [-2., -1.]))
        wall = Polygon(source.p[:, :2], [arch])
        pieces = constrained_delaunay_triangles(wall)
        xy = np.concatenate([np.asarray(t.exterior.coords)[:-1] for t in pieces.geoms])
        points = np.column_stack((xy, np.zeros(len(xy))))
        faces = np.arange(len(points)).reshape(-1, 3)
        points, faces, _ = simplify.densify(points, faces, np.zeros(len(faces), dtype=int), 1.)
        eyes = np.array([[0., y, 2.25] for y in np.linspace(-1., 1., 7)])
        plane = replace(pocket.hole.plane, tris=np.flatnonzero(points[faces, 1].max(axis=1) <= -1.))
        pocket = replace(pocket, hole=replace(pocket.hole, plane=plane), footprint=plane.uv(
            np.column_stack((arch, np.zeros(len(arch))))), card_depth=.04, lip=.2)
        card, _, quad = rim_mesh(pocket)
        front = card.copy()
        front[:, 2] = -.01
        for share in (None, *allocate.FLOOR_SHARES):
            hidden = share is None
            with self.subTest(hidden=hidden, share=share):
                sheet = front * [.5, .5, 1.] - [0., 0., .02]
                source.p = np.vstack((points, sheet)) if hidden else points
                source.tri_v = np.vstack((faces, quad + len(points))) if hidden else faces
                source.tri_m = np.zeros(len(source.tri_v), dtype=int)
                source.tri_o = (np.arange(len(source.tri_v)) >= len(faces)).astype(int)
                source.object_names = ("wall", "sheet")
                source.uv, source.colors, source.tri_t = source.p[:, :2], source.p, source.tri_v
                corners = np.column_stack((pocket.rim.polygons[0], np.zeros(len(pocket.rim.polygons[0]))))
                rim = dict(points=corners.tolist(), polygons=[pocket.aperture.tolist()])
                cut, _ = cut_wall(source, [(pocket, rim)], np.zeros(len(source.tri_v), dtype=bool))
                record = {mesh_bundle.OPENING_RIM: rim, "corners": card.tolist(),
                          "source_triangles": list(range(len(source.tri_v), len(source.tri_v) + len(quad))),
                          "choice": {"wall": 0, "quad": pocket.loops[0].tolist()}}

                def floor(pieces, *args):
                    error = max(piece.outline_limit for piece in pieces)
                    return allocate.SharedError(error, {p.name: allocate.piece_count(p, error, share)
                                                         for p in pieces}, share)

                if hidden:
                    # Inspect the source cut before simplification can discard the independent sheet.
                    pos, rest = cut.p, cut.tri_v
                else:
                    with patch.object(allocate, "allocate", floor):
                        pos, _, rest, _ = simplify.simplify(
                            cut.p, cut.colors, cut.tri_v, cut.tri_m, len(cut.tri_v), colour_deviation=1.,
                            locked_ticks=rim_ticks([record], scale), position_scale=scale,
                            allocation=simplify.Allocation())
                original = SimpleNamespace(p=np.vstack((source.p, front)),
                                           tri_v=np.vstack((source.tri_v, quad + len(source.p))),
                                           tri_o=np.r_[source.tri_o, np.zeros(len(quad), dtype=int)],
                                           object_names=source.object_names)
                before = RayQuery(original.p, original.tri_v)
                after = RayQuery(np.vstack((pos, card)), np.vstack((rest, quad + len(pos))))
                inspection = SimpleNamespace(planes=[plane], scale=scale, src=original,
                                             source_rows=np.arange(len(original.tri_v)),
                                             walls=np.where(np.arange(len(original.tri_v)) < len(faces), 0, -1),
                                             cards=np.arange(len(rest) + len(quad)) >= len(rest),
                                             rest=RayQuery(pos, rest))
                row, = opening_leaks(before, after, eyes, [record], 1., inspection=inspection)
                print("pocket floor", hidden, share, len(faces), len(cut.tri_v), len(rest), row)
                with self.subTest("in front"):
                    self.assertEqual(row["in_front"], 0)
                with self.subTest("over wall"):
                    self.assertEqual(row["over_wall"], 0)
                with self.subTest("rim edges"):
                    edges = np.stack((pos[rest], pos[np.roll(rest, 1, axis=1)]), axis=2)
                    border = union_all(linestrings(edges[..., :2].reshape(-1, 2, 2)))
                    opening = Polygon(pocket.outline)
                    self.assertAlmostEqual(opening.boundary.difference(border).length, 0.)
                    self.assertAlmostEqual(opening.intersection(union_all(polygons(pos[rest, :2]))).area, 0.)

    @staticmethod
    def cut_fixture():
        from dataclasses import replace

        wall = np.array([[-3., -3., 0.], [3., -3., 0.], [3., 3., 0.], [-3., 3., 0.]])
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        source = SimpleNamespace(p=wall, tri_v=faces, tri_o=np.arange(len(faces)), tri_m=np.zeros(len(faces)),
                                 uv=wall[:, :2], tri_t=faces, colors=wall)
        outline = np.array([[-2., -1.], [2., -1.], [2., 1.], [-2., 1.]])
        pocket = frontal_pocket((outline,), 4, wall)
        plane = replace(pocket.hole.plane, tris=source.tri_o)
        pocket = replace(pocket, hole=replace(pocket.hole, plane=plane))
        return pocket, source

    def test_wall_cut_shares_one_ring(self):
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.geometry import open_edges
        from scipy.spatial import cKDTree

        pocket, source = self.cut_fixture()
        wall, faces = source.p, source.tri_v
        rim = dict(points=[])
        cut, _ = cut_wall(source, [(pocket, rim)], np.zeros(len(faces), dtype=bool))
        edges, _ = open_edges(cut.tri_v)
        ring = edges[np.abs(cut.p[edges]).max(axis=(1, 2)) < np.abs(wall).max()]
        ids, degree = np.unique(ring, return_counts=True)
        expected = np.array([[-2, -1], [-1, -1], [2, -1], [2, 1], [1, 1], [-2, 1]])
        print(f"cut border {len(ids)} vertices, {len(ring)} edges")
        self.assertEqual(len(ids), len(expected))
        self.assertEqual(len(rim["points"]), len(pocket.aperture))
        np.testing.assert_array_equal(degree, 2)
        distance, order = cKDTree(cut.p[ids, :2]).query(expected)
        np.testing.assert_allclose(distance, 0., atol=np.finfo(float).eps * len(ids))
        self.assertEqual({frozenset(edge) for edge in ring},
                         {frozenset(edge) for edge in zip(ids[order], np.roll(ids[order], 1))})
        np.testing.assert_allclose(cut.uv[cut.tri_t], cut.p[cut.tri_v, :2])
        np.testing.assert_allclose(cut.colors, cut.p)

    def test_capture_averages_back_wall_furniture_and_misses(self):
        from dataclasses import replace

        from r3d.cards.openings.capture import capture, capture_opaque, texel_size

        uv = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        pocket = frontal_pocket((uv,), 2, np.zeros((4, 3)))
        plane = pocket.hole.plane
        wall, furniture = np.eye(3)[:2]

        def shade(_source, _job, _scene, origins, _directions):
            rgb = np.where(origins[:, :1] > 0, wall, furniture)
            return rgb, np.abs(origins[:, 1]) > .5

        with patch("r3d.cards.openings.capture.shade_rays", side_effect=shade):
            image = capture_opaque(plane, (uv,), (0., np.inf), .25, None, None, None)
            for distance, bound in ((1., 200), (400., 1)):
                aimed = replace(pocket, nearest_eye=pocket.centre + distance * plane.n)
                pitch = texel_size(aimed, (100, 100), .5)
                rgb, _ = capture(plane, (uv,), (0., np.inf), pitch, None, None, None)
                self.assertEqual(rgb.shape[:2], (bound, bound))
        np.testing.assert_array_equal(image[0, 0], wall)
        np.testing.assert_array_equal(image[0, -1], furniture)
        np.testing.assert_array_equal(image[4, 0], (wall + furniture) / 2)

    @needs_llvm
    def test_held_lid(self):
        from dataclasses import replace
        from test_card_floor_saving import plate
        from r3d import lit_mesh, simplify
        from r3d.cards.openings.emit import rim_mesh
        from r3d.geometry import open_edges, weld_keeping
        from r3d.lod.bake_levels import bake_lit_mesh
        from r3d.ray_query import RayQuery

        cells, cluster, resolution = 32, 32, 128
        half, recess = .25, .20
        scale = cells * 10  # grid and recess both land on whole ticks
        points, faces = plate(cells)
        points = points[:, [0, 2, 1]]
        points[:, :2] -= .5
        square = half * np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        faces = faces[(np.abs(points[faces]) > half).any(axis=(1, 2))]
        corners = np.pad(square, ((0, 0), (0, 1)))
        points, _, faces, _ = simplify.simplify(
            points, np.ones_like(points), faces, np.zeros(len(faces), dtype=int),
            RIM_TEST_TRIANGLE_BUDGET, colour_deviation=1., allocation=simplify.Allocation(),
            position_scale=scale, locked_ticks=corners * scale)
        ticks, faces = weld_keeping(np.rint(points * scale), faces)
        edges, _ = open_edges(faces)
        inner = edges[(np.abs(ticks[edges]) <= half * scale).all(axis=(1, 2))]
        rim = ticks[np.unique(inner)]
        from scipy.spatial import cKDTree
        from r3d.cards.openings.emit import held_rim

        print("held lid rim vertices", len(rim))
        pocket = frontal_pocket((square,), cells, rim / scale)
        held = held_rim(pocket, cKDTree(ticks[np.unique(edges)] / scale), scale)
        np.testing.assert_array_equal(held * scale, rim)
        axis = np.linspace(-half, half, resolution)
        samples = np.stack(np.meshgrid(axis, axis), axis=-1).reshape(-1, 2)
        targets = np.column_stack((samples, np.zeros(len(samples))))
        for depth in (0., recess, -recess):
            with self.subTest(depth=depth):
                card, uv, tris = rim_mesh(replace(pocket, card_depth=depth), border=held, scale=scale)
                card = np.rint(card * scale)
                self.assertLessEqual(card[:, 2].max(), 0.)
                self.assertEqual(card[:, 2].min(), -round(max(depth, 0.) * scale))
                self.assertTrue(((uv >= 0.) & (uv <= 1.)).all())
                border, _ = open_edges(tris)
                self.assertEqual(set(map(tuple, card[np.unique(border)])), set(map(tuple, rim)))
                joined, drawn = weld_keeping(np.vstack((ticks, card)), np.vstack((faces, tris + len(ticks))))
                loose, _ = open_edges(drawn)
                self.assertFalse((np.abs(joined[loose]) <= half * scale).all(axis=(1, 2)).any())
                query = RayQuery(joined / scale, drawn)
                for x, y in ((0, 0), *square):
                    origins = np.broadcast_to([x, y, UNIT], targets.shape)
                    hit, _, _ = query.first_hits(origins, targets - origins)
                    self.assertEqual(np.count_nonzero(~hit), 0, (depth, x, y))

        totals = []
        for locks in (None, rim):
            mesh = bake_lit_mesh(ticks / scale, np.ones_like(ticks, dtype=int), faces,
                                 np.zeros(len(faces), dtype=int), position_scale=scale,
                                 meshlet_triangles=cluster, locked_ticks=locks)
            cuts = lit_mesh.object_cuts(mesh)
            totals.append([lit_mesh.cut_count(mesh, cut) for cut in cuts])
            print("held lid triangle counts", locks is not None, totals[-1])
            for cut in cuts:
                rows = mesh.tris[np.repeat(cut, [c[3] for c in mesh.clusters])]
                self.assertGreater(len(rows), 0)
                if locks is not None:
                    vertices, triangles = weld_keeping(mesh.pos, rows)
                    boundary, _ = open_edges(triangles)
                    local = boundary[(np.abs(vertices[boundary]) <= half * scale).all(axis=(1, 2))]
                    self.assertEqual(set(map(tuple, vertices[np.unique(local)])), set(map(tuple, rim)))
        self.assertGreater(len(totals[1]), 1)
        # A boundary loop with n edges needs at least n triangles surrounding it.
        self.assertGreaterEqual(len(totals[1]), sum(count >= len(rim) for count in totals[0]))

    @needs_llvm
    def test_keep_every_opening(self):
        from r3d.cards import cards_report

        scene = self.scene()
        job, = scene.renderers
        with patch.object(cards_report, "report_choice") as report:
            cards_report.main([str(scene.path), "--object", job.object.name, "--choice", "--keep-every-opening"])
        measured, scene = report.call_args.args
        choice, _ = cards_report.bake_geometry(measured, scene, carve=True, choice_only=True)
        self.assertTrue(choice.kept)
        self.assertTrue(all(p.card for p in choice.prices if p.saved))

    def simplified_fixture(self, directory, *, locked):
        from r3d import mesh_bundle, mesh_import
        from r3d.cards.openings import rims
        from r3d.import_settings import load_geometry
        from r3d.lit_mesh import POSITION_SCALE

        scene = self.scene()
        job, = scene.renderers
        load_geometry({"openings": {"metre": UNIT, "choice": "card", "surround": False}, "alpha_mask": {"keep_alpha": .5},
                       "simplify": {"dense_edge": .35, "seal_seams": True, "colour_deviation": 1.},
                       "meshlet_triangles": 32, "lod": False, "morph": False}, job.settings)
        job.renderer.variant.triangles = RIM_TEST_TRIANGLE_BUDGET
        job.settings.position_scale = POSITION_SCALE
        with patch.object(rims, "rim_locks", wraps=rims.rim_locks if locked else
                          lambda ticks, rim: np.zeros(len(ticks), dtype=bool)):
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
        if locked:
            mesh_import.write_baked(job, scene, directory, job.asset_name, geometry)
        else:
            with patch("r3d.cards.openings.report.report_opening_leaks"):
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
            self.assertTrue(copies)
            from shapely import Polygon, intersects_xy

            # This fixture faces +Z, so wall U points along -X.
            centres = [Polygon(r[mesh_bundle.OPENING_RIM]["polygons"][0]).centroid
                       for row in rows for r in mesh_bundle.opening_records(row) if r["choice"]["card"]]
            mesh = lit_mesh.read_rest_mesh(rebaked, rows)
            cuts = lit_mesh.object_cuts(mesh)
            self.assertGreater(len(cuts), 1)
            for index, cut in enumerate(cuts):
                points = mesh.pos[mesh.tris[np.repeat(cut, [c[3] for c in mesh.clusters])]].reshape(-1, 3)
                faces = points.reshape(-1, 3, 3)
                wall = faces[(faces[:, :, 2] == 0).all(axis=1), :, :2] / mesh.position_scale
                for centre in centres:
                    self.assertFalse(any(intersects_xy(Polygon(tri), -centre.x, centre.y) for tri in wall),
                                     f"LOD cut {index} spans the opening")
                distance, nearest = cKDTree(points).query(rim)
                off_plane = np.abs(points[nearest, 2] - rim[:, 2]).max() / mesh.position_scale
                print(f"LOD cut {index}: rim max distance from plane {off_plane:.6f} m")
                np.testing.assert_array_equal(distance, 0., err_msg=f"LOD cut {index} moved the rim")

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
        lens, near = .47, .05
        # Frame the retained rim even when the other openings stay geometry.
        points = mesh.points[pinned]
        eye = (points.min(axis=0) + points.max(axis=0)) / 2
        eye[2] = points[:, 2].max() + np.ptp(points[:, :2], axis=0).max() / lens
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

    def test_fixed_card_in_fit_views(self):
        from tests.test_r3d_appearance import GPU, draw, grid_mesh
        if not GPU:
            self.skipTest("the fit rasteriser requires CUDA and nvdiffrast")
        from r3d.appearance_simplify import FitMesh, Renderer, delta_e_total, optimise, projection
        from r3d.fit.copies import CutPage, PlacedCopies, joined
        from r3d.fit.seal import split_t_junctions
        from r3d.geometry import compact, edge_uses, face_normals
        from r3d.lit_mesh import POSITION_SCALE

        # A square aperture four cells across, with room for three edge hops on each side.
        cells, half, opening = 16, 1., .25
        wall, faces = grid_mesh(cells, half)
        wall, faces = compact(wall, faces[np.abs(wall[faces].mean(axis=1)).max(axis=1) > opening])
        mesh = FitMesh(wall, np.full_like(wall, .5), faces, np.zeros(len(faces), bool),
                       POSITION_SCALE, np.arange(len(wall)))
        quad, tris = grid_mesh(1, opening)
        palette = np.array([[1., 0., 0.], [0., 1., 0.]], dtype=np.float32)
        indices = np.array([[0, 1], [1, 0]], dtype=np.uint8)
        uv = (quad[:, :2] / opening + 1.) * len(indices) / 2
        page = CutPage(np.arange(len(tris)), uv[tris], indices, palette, False)
        card = FitMesh(quad, np.ones_like(quad), tris, np.zeros(len(tris), bool), POSITION_SCALE,
                       np.arange(len(quad)), cut_pages=(page,))
        copies = PlacedCopies(None, (), occluders=card)
        scene = joined(mesh, card)
        size = (128, 128)
        matrix = projection(np.array([0., 0., 2.]), np.array([0., 0., -1.]), *size, .55, .05)
        render = Renderer(scene.tris, scene.double, scene.vertex_point, size, "cuda", cut_pages=scene.cut_pages)
        views = [(matrix, draw(render, scene.points, scene.rgb, matrix))]

        edges, slots, uses = edge_uses(faces)
        slots = slots.reshape(-1, len(faces)).T
        near = (uses == 1) & (np.abs(wall[edges]).max(axis=(1, 2)) == opening)
        hops = 3
        for _ in range(hops):
            rings = near[slots].any(axis=1)
            near[slots[rings]] = True
        _, area = face_normals(wall, faces)
        pinned = np.flatnonzero((np.abs(wall[:, :2]) == opening).all(axis=1))
        # A visible colour error (one dE) detects a missing or untinted capture.
        visible_error = 1.
        for fixed in (None, copies):
            points, rgb, history, _ = optimise(mesh, views, size, steps=SMOKE_STEPS, batch=1, lr_position=.01,
                                              lr_colour=0., laplacian=0., seam_margin=0., copies=fixed, pinned=pinned)
            # Flat labels follow both children through the fit's seam splits.
            fitted = mesh._replace(points=points, rgb=rgb)
            split, _ = split_t_junctions(fitted._replace(flat=True, rgb=rings[:, None]))
            added = [(np.count_nonzero(split.rgb == group) - mask.sum()) / area[mask].sum()
                     for group, mask in ((True, rings), (False, ~rings))]
            print(f"fixed card {fixed is not None}: initial dE {history[0]:.4f}, added/m2 {added}")
            if fixed is None:
                self.assertGreater(history[0], visible_error)
                continue
            self.assertLess(history[0], visible_error)
            other = projection(np.array([.2, 0., 2.]), np.array([0., 0., -1.]), *size, .55, .05)
            held = [(other, draw(render, scene.points, scene.rgb, other))]
            total, pixels = delta_e_total(joined(fitted, card), held, size, (0., 0., 0.))
            self.assertLess(total / pixels, visible_error)
            # Allow one extra split across the three rings.
            self.assertLessEqual(added[0], added[1] + 1 / area[rings].sum())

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
        self.assertFalse(steps.openings.ornaments)
        for key, value in (("choice", "bad"), ("surround", 1), ("ornaments", 1), ("texture_bytes", 0)):
            with self.subTest(key=key), self.assertRaises(SettingsError):
                load_geometry({"openings": {"metre": UNIT, key: value}}, steps)
        load_geometry({"openings": {"metre": UNIT, "choice": "fit", "surround": False}}, steps)
        self.assertEqual(steps.openings.choice, "fit")
        self.assertFalse(steps.openings.surround)
        self.assertIsNone(steps.cards)
        for openings in ({'metre': 0}, {'metre': -UNIT}, {'metre': True}, {'metre': UNIT, 'extra': 1}, {}):
            with self.subTest(openings=openings), self.assertRaises(SettingsError):
                load_geometry({'openings': openings}, steps)
        with self.assertRaisesRegex(SettingsError, r"geometry\.cards\.openings"):
            load_geometry(dict(geometry, cards={'openings': {'metre': UNIT}}), steps)

    @needs_llvm
    def test_store_growth(self):
        from bake.bake import CACHE_VARIABLE
        from r3d.cards.openings import choice
        from r3d.mesh_import import detect_openings
        from r3d.objects import allocate

        cases = ((.8, 24, 1., 64, 36, .27197000930072573, 441),
                 (.05, 24, 1., 112, 63, 1.7850264409877994, 560),
                 (.05, 1, 1., 66, 38, 1.8664841491145485, 560),
                 (.05, 1, 1.5, 66, 38, 1.8664841491145485, 840))
        for depth, panels, width, saved, floor, shift, texels in cases:
            with self.subTest(depth=depth, panels=panels, width=width):
                src, job, scene = self.panel_fixture((depth, panels, width))
                job.settings.openings = SimpleNamespace(choice="auto", ornaments=True)
                with (patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
                      patch("r3d.mesh_import.switch_inputs", return_value=((30, 30), 1., 1.))):
                    price, _ = detect_openings(src, job, scene, UNIT, np.arange(len(src.tri_v)), (), ())
                    with (tempfile.TemporaryDirectory() as directory,
                          patch.dict(os.environ, {CACHE_VARIABLE: directory}),
                          patch.object(choice, "measure_floors", wraps=choice.measure_floors) as batches,
                          patch.object(allocate, "_measure", wraps=allocate._measure) as samples):
                        result = price(allocate.FLOOR_SHARE)
                self.assertEqual(samples.call_count, 0)
                expected = choice.Choice(saved, floor, 2, shift, True, 0, 2, texels, "saving")
                self.assertEqual(result.prices, [expected])
                grow = saved > np.count_nonzero(np.isin(src.tri_o, [SCREEN, INTERIOR]))
                self.assertEqual(batches.call_count, 1)
                self.assertEqual(len(result.kept), 1)
                _, pocket = result.kept[0]
                self.assertEqual(pocket.box[1], -1.75 if grow else -1.)
                self.assertTrue((result.owned[src.tri_o == EXTRA] == grow).all())

    @needs_llvm
    def test_facade_prices_only_endpoints_together(self):
        from bake.bake import CACHE_VARIABLE
        import profile_opening_prices as profile
        from r3d.cards.openings import choice

        stores = 2
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {CACHE_VARIABLE: directory}),
              patch.object(profile, "STORES", stores),
              patch.object(choice, "measure_floors", wraps=choice.measure_floors) as batches,
              patch.object(choice, "price_offer", wraps=choice.price_offer) as prices):
            result = profile.facade()(profile.FLOOR_SHARE)
        self.assertEqual(len(result.kept), stores)
        self.assertEqual(batches.call_count, 1)
        for i, pocket in result.kept:
            offers = [call.args[0] for call in prices.call_args_list if call.args[0][0] == i]
            rim, grown = offers
            self.assertEqual(len(grown[2]) - len(rim[2]), profile.PANELS * len(profile.QUAD_TRIANGLES))
            self.assertIs(pocket, grown[1])

    @needs_llvm
    def test_drop_preserves_affordable_tiles(self):
        from functools import partial
        import profile_opening_prices as profile
        from r3d.cards.openings import capture, choice, emit

        # Both stores fit at a coarse pitch. A single store can consume all the pages.
        tiles_across = 5
        budget = tiles_across ** 2 * emit.PAGE_BYTES
        pitch = UNIT / (tiles_across * emit.PAGE_CONTENT_SIDE)
        with (patch.object(profile, "STORES", 2),
              patch.object(capture, "probe_pixels", return_value=(pitch, pitch)),
              patch.object(choice, "opening_candidates", partial(choice.opening_candidates, budget=budget))):
            price = profile.facade()
            both = price(profile.FLOOR_SHARE)
            self.assertEqual(both.indices, (0, 1))
            rejected = both.prices[1]._replace(card=False, reason="joint")
            single = price(profile.FLOOR_SHARE, rejected={1: (both.evaluated[1], rejected)})
        self.assertEqual(single.indices, (0,), single.prices)
        self.assertEqual(single.prices[0].triangles, both.prices[0].triangles)

    @needs_llvm
    def test_store_growth_split_loss(self):
        from r3d.mesh_import import detect_openings
        from r3d.objects.allocate import FLOOR_SHARE
        from r3d.cards.pages import PAGE_CONTENT_SIDE

        src, job, scene = self.panel_fixture((.05, 1, 1.5))
        job.settings.openings = SimpleNamespace(choice="auto", ornaments=True)
        eyes = STREET_EYES + [0., 0., 100.]
        side = int(PAGE_CONTENT_SIDE * eyes[0, 2] / 2.5)
        with (patch("r3d.cards.openings.street.street_eyes", return_value=eyes),
              patch("r3d.mesh_import.switch_inputs", return_value=((side, side), 1., 1.))):
            price, _ = detect_openings(src, job, scene, UNIT, np.arange(len(src.tri_v)), (), ())
            choice = price(FLOOR_SHARE)
        print("split", choice.prices)
        self.assertEqual(len(choice.kept), 1)
        self.assertFalse(choice.owned[src.tri_o == EXTRA].any())
        pocket = choice.kept[0][1]
        rim = pocket.rim.polygons[0]
        np.testing.assert_array_equal(pocket.box, np.r_[rim.min(axis=0), rim.max(axis=0)])

    @needs_llvm
    def test_choice_report(self):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from r3d.cards import cards_report
        from r3d.cards.openings.choice import Choice
        from r3d.mesh_import import bake_geometry

        scene = self.scene()
        job, = scene.renderers
        output = StringIO()
        table = []

        def record(*args, **kwargs):
            result, flats = bake_geometry(*args, **kwargs)
            table.extend(result.prices)
            return result, flats

        with (redirect_stdout(output), redirect_stderr(output), patch.object(cards_report, "bake_geometry", record),
              patch("r3d.cards.openings.capture.capture_opaque", side_effect=AssertionError)):
            self.assertEqual(cards_report.main([str(scene.path), "--object", job.object.name, "--choice"]), 0)
        self.assertEqual(table, [
            Choice(14, 4, 21, 69.55475644809793, False, 7, 14, 100440, "saving too low"),
            Choice(8, 1, 27, 57.42052149747621, False, 7, 20, 76368, "saving too low"),
            Choice(20, 24, 10, 46.19210857257469, True, -4, 14, 55428, "saving"),
        ])
        lines = output.getvalue().splitlines()
        first = output.getvalue().index
        self.assertGreater(first("openings store:"), first("openings round:"))
        for stage in ("detection", "coverage", "growth trials=", "pieces priced=", "total"):
            self.assertIn(f"openings timing: {stage}", output.getvalue())
        self.assertIn("bytes=", lines[-1])

    @needs_llvm
    def test_shallow_windows(self):
        from r3d.mesh_import import detect_openings
        from r3d.objects.allocate import FLOOR_SHARE

        recess = .05 * UNIT
        for window, count in (("moulding", 4), ((recess, 3, 1.), 2)):
            with self.subTest(window=window):
                src, job, scene = self.panel_fixture(window)
                for owner, depth in ((INTERIOR, recess), (SCREEN, recess / 2)):
                    if owner == INTERIOR or isinstance(window, tuple):
                        src.p[np.unique(src.tri_v[src.tri_o == owner]), 2] = -depth
                original = src.tri_v.copy()
                lines = []
                price, _ = detect_openings(src, job, scene, UNIT, np.arange(len(original)), (), (),
                                           preview=True, skipped=lines.append)
                choice = price(FLOOR_SHARE, report=lines.append)
                np.testing.assert_array_equal(src.tri_v, original)
                self.assertEqual(len(lines), count)
                self.assertEqual(len(lines), len(set(line.split()[2] for line in lines)))
                for pocket, offer in zip(choice.evaluated, choice.prices, strict=True):
                    index = pocket.opening_id
                    line, = [line for line in lines if line.startswith(f"openings store: {index} ")]
                    net = int(line.split("net=")[1].split()[0])
                    self.assertEqual(offer.card, net < 0)
                    self.assertEqual(any(p is pocket for _, p in choice.kept), offer.card)
                if isinstance(window, tuple):
                    self.assertTrue(choice.kept)

    @needs_llvm
    def test_occluded_clearance(self):
        from r3d import mesh_bundle
        from r3d.cards.openings.report import opening_leaks
        from r3d.ray_query import RayQuery

        pocket, src = self.cut_fixture()
        plane = pocket.hole.plane
        scale = 400
        rim = dict(points=src.p.tolist(), polygons=[pocket.outline.tolist()])
        record = {mesh_bundle.OPENING_RIM: rim, "corners": pocket.outline @ np.array([plane.u, plane.v]),
                  "source_triangles": [0], "choice": {"wall": 0, "quad": pocket.outline}}
        front = src.p + plane.n
        points = np.vstack((front, src.p, src.p + plane.n / scale))
        triangles = np.vstack([src.tri_v + len(src.p) * i for i in range(3)])
        src.object_names = ["surface"]
        src.tri_o[:] = 0
        src.p = front
        rest = RayQuery(points, triangles)
        before = RayQuery(front, src.tri_v)
        inspection = SimpleNamespace(planes=[plane], src=src, source_rows=np.arange(len(src.tri_v)) + len(triangles),
                                     walls=np.full(len(src.tri_v), -1), cards=np.zeros(len(triangles), dtype=bool),
                                     scale=scale, rest=rest)
        row, = opening_leaks(before, rest, STREET_EYES, [record], 1., inspection=inspection)
        self.assertEqual(row["front_triangles"], len(triangles) - len(src.tri_v))

    def test_quantised_skin_and_lip(self):
        from dataclasses import replace
        from shapely import Polygon, box, contains_xy, union_all
        from r3d.cards.openings.ornaments import cut_wall
        from r3d.cards.openings.rims import rim_locks
        from r3d.objects import allocate

        pocket, src = self.cut_fixture()
        scale = 400
        tick = 1 / scale
        wall = src.p.copy()
        wall[:, 2] = -.04
        strip = np.array([[2., -.5, -.02], [2.05, -.5, -.02], [2.05, .5, -.02], [2., .5, -.02]])
        skin = wall * [.5, .25, 1.]
        skin[:, 2] -= tick / 4
        src.p = np.vstack((wall, strip, skin))
        src.tri_v = src.tri_t = np.vstack([src.tri_v + len(wall) * i for i in range(3)])
        src.tri_m = src.tri_o = np.repeat([WALL, SCREEN, INTERIOR], 2)
        src.uv, src.colors = src.p[:, :2], None
        from r3d.cards.openings.pockets import CLEARANCE_STEPS
        pocket = replace(pocket, card_depth=.04, near=0., lip=.1, clearance=tick * CLEARANCE_STEPS)
        rim = dict(points=[])
        cut, _ = cut_wall(src, [(pocket, rim)], np.zeros(len(src.tri_v), dtype=bool))
        ticks = np.rint(cut.p * scale)
        locks = rim_locks(ticks, np.rint(np.asarray(rim["points"]) * scale))
        piece = allocate.Piece("skin", cut.p, cut.tri_v, 1, vertex_lock=locks)
        _, triangles, _ = piece._candidate(allocate.cap(piece, allocate.FLOOR_SHARE))
        final = ticks[triangles] / scale
        for name, target, z in (("clearance", box(-1., -.5, 1., .5), -.04),
                                ("lip", box(2., -.5, 2.05, .5), -.02)):
            actual = union_all([Polygon(t[:, :2]) for t in final if (t[:, 2] == z).all()])
            defect = target.intersection(actual) if name == "clearance" else target.difference(actual)
            x, y, right, top = target.bounds
            grid = np.mgrid[x + tick / 2:right:tick, y + tick / 2:top:tick]
            with self.subTest(name=name):
                self.assertEqual(int(contains_xy(defect, *grid).sum()), 0)

    @staticmethod
    def panel_fixture(window=None):
        from tests.test_r3d_reference import sun_scene

        source = fixture(panel=True, window=window)
        if not window:
            vertices = np.array([[-.3, -.3, -.8], [.3, -.3, -.8], [0., .3, -.8]])
            source.tri_v = np.vstack((source.tri_v, np.arange(len(source.p), len(source.p) + len(vertices))))
            source.p = np.vstack((source.p, vertices))
            source.tri_o = np.append(source.tri_o, EXTRA)
            source.tri_m = np.append(source.tri_m, 0)
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.colors = None
        source.far_skin = None
        source.two_sided = False
        source.names = ['surface']
        source.materials = {'surface': {'Kd': (1., 1., 1.)}}
        source.object_names = list(map(str, range(EXTRA + 1)))
        job, scene = sun_scene([0., 0., 1.])
        scene.tonemap_white = 0.
        scene.indirect = SimpleNamespace(intensity=1.)
        scene.region = ((-1., -1., 2.), (1., 1., 4.))
        scene.camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=.1, half_fov_short_tan=.5)})
        job.bake.indirect = None
        job.bake.colour_merge_step = 1
        job.object = None
        job.settings = SimpleNamespace(seed=1, position_scale=None, alpha_keep=None, simplify=None, thin=None,
                                       meshes=[], double_sided=set())
        job.renderer = SimpleNamespace(visibility=None, face_samples=None, variant=SimpleNamespace(triangles=None))
        job.asset_name = 'fixture'
        return source, job, scene

    @staticmethod
    def capture_openings(*args, **kwargs):
        from r3d.mesh_import import detect_openings
        from r3d.objects.allocate import FLOOR_SHARE

        price, place = detect_openings(*args, **kwargs)
        choice = price(FLOOR_SHARE)
        shapes, capture = place(choice)
        if capture:
            capture()
        return shapes, choice.owned

    def settled_panel(self, drop, *, keep_every=False):
        from r3d import mesh_import, reference_render
        from r3d.cards.openings import capture, choice, emit
        from r3d.import_settings import load_geometry
        from r3d.objects import allocate
        from test_r3d_detail import sphere

        source, job, scene = self.panel_fixture("paired")
        # A separate curved object pushes the allocation past the starting share.
        points, faces = sphere()
        source.tri_v = np.vstack((source.tri_v, faces + len(source.p)))
        source.p = np.vstack((source.p, points + [4., 0., 0.]))
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        sphere_id = len(source.object_names)
        source.tri_o = np.r_[source.tri_o, np.full(len(faces), sphere_id)]
        source.object_names.append("sphere")
        source.tri_m = np.r_[source.tri_m, np.zeros(len(faces), dtype=int)]
        from r3d.cards.openings.emit import PAGE_BYTES

        load_geometry({"openings": {"metre": UNIT, "choice": "card", "texture_bytes": PAGE_BYTES},
                       "simplify": {"dense_edge": 1., "seal_seams": False, "colour_deviation": 1.}}, job.settings)
        if keep_every:
            job.settings.openings.choice = None
        # Reserve enough for the wall and sphere at the second floor share.
        panel_budget = 900
        job.renderer.variant.triangles = panel_budget
        shares, allocations, curved = [], [], []
        budget = allocate.allocate

        def price(whole, rest, share):
            shares.append(share)
            if drop and share > allocate.FLOOR_SHARE:
                return 0
            return len(whole.triangles) - (len(rest.triangles) if rest else 0)

        def measure(pieces, drawn, stored, fixed, costs, splits):
            result = budget(pieces, drawn, stored, fixed, costs, splits)
            if costs is None:  # Measured overrun retries belong to the same preparation.
                allocations.append(result.floor_share)
                curved.append(next(piece for piece in pieces if piece.name == str(sphere_id)))
            return result

        with (patch.object(reference_render, "load_source", return_value=source),
              patch.object(mesh_import, "load_source", return_value=source),
              patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
              patch.object(choice, "floor_saving", side_effect=price),
              patch.object(choice, "ring_cost", return_value=0),
              patch.object(choice, "verify_coverage", wraps=choice.verify_coverage) as coverage,
              patch.object(capture, "capture_opaque", wraps=capture.capture_opaque) as captures,
              patch.object(emit, "pack_pages", wraps=emit.pack_pages) as pages,
              patch.object(allocate, "allocate", side_effect=measure)):
            geometry = mesh_import.bake_geometry(job, scene)
        self.assertGreater(allocations[0], allocate.FLOOR_SHARE)
        self.assertIn(allocations[0], shares)
        # The paired panel saves four faces. Its recessed lid alone needs ten.
        self.assertEqual(len(allocations), 1 if keep_every else 2)
        self.assertGreater(coverage.call_count, 0)
        self.assertIs(curved[0], curved[-1])
        self.assertEqual(captures.call_count, int(keep_every))
        self.assertEqual(pages.call_count, int(keep_every))
        shape, = geometry.shapes
        self.assertEqual(bool(len(shape["tris"])), keep_every)

    @needs_llvm
    def test_settled_share_drops_opening(self):
        self.settled_panel(True)

    @needs_llvm
    def test_settled_share_charges_the_recess_before_capture(self):
        self.settled_panel(False)
        self.settled_panel(False, keep_every=True)

    @needs_llvm
    def test_card_must_lower_the_drawn_floor(self):
        from dataclasses import replace
        from r3d.cards.openings.choice import opening_candidates
        from r3d.objects.allocate import FLOOR_SHARE
        from r3d.ray_query import RayQuery
        from test_card_floor_saving import plate
        from test_r3d_detail import sphere

        square = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        for shape, pays in ((plate, False), (sphere, True)):
            with self.subTest(shape=shape.__name__):
                points, faces = shape()
                front = np.flatnonzero(points[faces].mean(axis=1)[:, 0] < points[:, 0].mean())
                source = SimpleNamespace(p=points, tri_v=faces, tri_o=np.zeros(len(faces), dtype=int))
                pocket = replace(frontal_pocket((square,), len(square), points), front=front)
                price = opening_candidates(source, [pocket], RayQuery(points, faces), STREET_EYES, 1, 100., "card")
                choice = price(FLOOR_SHARE)
                kept = choice.kept
                result, = choice.prices
                np.testing.assert_array_equal(np.flatnonzero(choice.owned), front if pays else [])
                self.assertEqual(result.saved, len(front))
                self.assertGreater(result.saved, result.cost)
                self.assertEqual(bool(kept), pays)
                if pays:
                    self.assertGreater(result.floor_saved, result.cost)
                else:
                    self.assertEqual(result.floor_saved, 0)

    @needs_llvm
    def test_protruding_panel_shift_at_card_depth(self):
        from dataclasses import replace
        from r3d.cards.openings.choice import opening_candidates
        from r3d.objects.allocate import FLOOR_SHARE
        from r3d.ray_query import RayQuery

        square = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        depth = -.15
        points = np.column_stack((np.vstack((square, [0., 0.])), np.full(len(square) + 1, -depth)))
        edges = np.arange(len(square))
        source = SimpleNamespace(p=points, tri_o=np.zeros_like(edges),
                                 tri_v=np.column_stack((edges, np.roll(edges, -1), np.full_like(edges, len(square)))))
        pocket = replace(frontal_pocket((square,), 4, points), front=edges)
        query = RayQuery(source.p, source.tri_v)
        choice = opening_candidates(source, [pocket], query, STREET_EYES, 1, 100., "card")(FLOOR_SHARE)
        self.assertAlmostEqual(choice.kept[0][1].card_depth, pocket.card_depth)
        self.assertGreater(choice.prices[0].parallax_px, 0.)

    @needs_llvm
    # Exercise the audit even when the small shutter assembly cannot pay for its cut.
    @patch("r3d.cards.openings.choice.ring_cost", return_value=0)
    @patch("r3d.cards.floor_saving.drawn_floor", side_effect=lambda piece, share: len(piece.triangles))
    def test_shutter_across_wall(self, _saving, _ring_cost):
        import json
        from bake import produce
        from r3d import mesh_bundle, mesh_import, reference_render
        from r3d.cards import cards_report
        from r3d.fit.copies import FAILED
        from r3d.cards.openings import REPORT_SUFFIX
        from r3d.cards.openings.ornaments import REACH
        from r3d.cards.openings.report import report_opening_leaks
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture("paired")
        shutter = np.unique(source.tri_v[source.tri_o == EXTRA])
        from r3d.cards.openings.emit import PAGE_BYTES

        load_geometry({"openings": {"metre": UNIT, "choice": "card", "texture_bytes": PAGE_BYTES}}, job.settings)
        job.settings.openings.choice = None  # The leak audit needs the recessed card.
        with (patch.object(reference_render, "load_source", return_value=source),
              patch.object(mesh_import, "load_source", return_value=source),
              patch("r3d.mesh_source.load_source", return_value=source),
              patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES)):
            # Keep both edges of the narrow post distinct on the packed vertex grid.
            post_scale = 2 / np.ptp(source.p[shutter, 0])
            with tempfile.TemporaryDirectory() as work, patch.object(job.settings, "position_scale", int(post_scale)):
                source.p[shutter, 2] = (REACH + .5) * UNIT
                folder = pathlib.Path(work)
                mesh_import.write_baked(job, scene, folder, job.asset_name)
                bundle = mesh_bundle.start_file(job, folder)
                report = bundle.with_suffix(REPORT_SUFFIX)
                row, = json.loads(report.read_text())
                self.assertEqual((row["in_front"], row["front_triangles"]), (0, 0))
                self.assertGreater(row["foreground"], 0)
                self.assertEqual((row["behind"], row["behind_triangles"]), (0, 0))
                self.assertEqual(row["foreground_objects"], 1)
                # A wider packed silhouette hides extra rays without entering the pocket.
                narrow = source.p.copy()
                narrow[shutter, 0] *= .5
                with self.subTest("foreground drift"), patch.object(source, "p", narrow):
                    drift, = report_opening_leaks(job, scene, bundle)
                    self.assertGreater(drift["foreground_drift"], 0)
                    self.assertEqual(drift["foreground"] + drift["foreground_drift"], row["foreground"])
                # Cover the packed post from every eye so depth alone fails the audit.
                recessed = source.p.copy()
                recessed[shutter, 2] = .25
                rays = source.p[shutter] - STREET_EYES[:, None]
                scale = (recessed[shutter, 2] - STREET_EYES[:, None, 2]) / rays[:, :, 2]
                projected = STREET_EYES[:, None, :2] + rays[:, :, :2] * scale[:, :, None]
                recessed[shutter, :2] = np.sign(source.p[shutter, :2]) * np.abs(projected).max(axis=(0, 1))
                with patch.object(source, "p", recessed), self.assertRaisesRegex(ValueError, "depth mismatch"):
                    report_opening_leaks(job, scene, bundle)
                row, = json.loads(report.read_text())
                self.assertEqual(row["in_front"], 0)
                self.assertGreater(row["depth_mismatch"], 0)
            source.p[shutter, 0] = np.where(source.p[shutter, 0] < 0, -1.5, 0.)
            source.p[shutter, 2] = .25
            with (patch("r3d.cards.openings.ornaments.off_wall_parts", return_value=[]),
                  self.subTest("unclaimed shutter"), tempfile.TemporaryDirectory() as work):
                folder = pathlib.Path(work)
                mesh_import.write_baked(job, scene, folder, job.asset_name)
                row, = json.loads(mesh_bundle.start_file(job, folder).with_suffix(REPORT_SUFFIX).read_text())
                self.assertGreater(row["foreground"], 0)
                self.assertEqual(row["foreground_objects"], 1)
                self.assertEqual((row["in_front"], row["front_triangles"]), (0, 0))
            with patch("r3d.cards.openings.choice.flat_parallax", return_value=0.):
                geometry = mesh_import.bake_geometry(job, scene)
            # Keep the captured shutter's ownership but leave its faces in the packed rest.
            with patch("r3d.cards.openings.ornaments.off_wall_parts", return_value=[]):
                retained = mesh_import.bake_geometry(job, scene)
            retained.shapes = geometry.shapes
            with (self.subTest("retained shutter"), tempfile.TemporaryDirectory() as work,
                  patch.object(mesh_import, "bake_geometry", return_value=retained)):
                cache = pathlib.Path(work)
                bake = SimpleNamespace(job=job, scene=scene, key=job.asset_name, kind="mesh")
                with patch.object(produce.keys, "is_blend", return_value=False), self.assertRaisesRegex(
                        ValueError, "opening 0.*pixels.*3"):
                    produce.produce_mesh(bake, cache, {})
                saved, = (cache / FAILED).glob(f"{bake.key}-*")
                bundle = mesh_bundle.start_file(job, saved)
                report = bundle.with_suffix(REPORT_SUFFIX)
                expected = report.read_bytes()
                row, = json.loads(expected)
                self.assertGreater(row["in_front"], 0)
                self.assertGreater(row["front_triangles"], 0)
                report.unlink()
                with (patch.object(cards_report, "load_scene", return_value=scene),
                      patch.object(cards_report, "scene_mesh_renderer", return_value=job)):
                    self.assertEqual(cards_report.main([job.asset_name, "--object", job.asset_name,
                                                        "--audit", str(bundle)]), 1)
                self.assertEqual(report.read_bytes(), expected)
        record, = mesh_bundle.opening_records(geometry.shapes[0])
        self.assertTrue(record["choice"]["card"])
        self.assertNotIn(EXTRA, geometry.src.tri_o)

    @needs_llvm
    def test_fitted_joint_can_outcost_the_pocket(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from r3d import mesh_import, reference_render
        from r3d.cards.openings import emit
        from r3d.import_settings import load_geometry
        from r3d.mesh_bundle import opening_records

        # A subdivided border makes a flush lid fan out to every surviving wall edge.
        segments = 16

        def border(pocket, boundary, scale):
            corners = emit_border(pocket, boundary, scale)
            plane = pocket.hole.plane
            edge = pocket.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
            samples = np.linspace(edge, np.roll(edge, -1, axis=0), segments, endpoint=False)
            return np.unique(np.vstack((corners, samples.reshape(-1, 3))), axis=0)

        emit_border = emit.held_rim
        for keep in (False, True):
            source, job, scene = self.panel_fixture((.05, 3, 1.))
            load_geometry({"openings": {"metre": UNIT}}, job.settings)
            if keep:
                job.settings.openings.choice = None
            output = StringIO()
            with (redirect_stderr(output), patch.object(reference_render, "load_source", return_value=source),
                  patch.object(mesh_import, "load_source", return_value=source),
                  patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
                  patch.object(mesh_import, "switch_inputs", return_value=((30, 30), 1., 1.)),
                  patch.object(emit, "held_rim", side_effect=border)):
                result = mesh_import.bake_geometry(job, scene)
            record, = opening_records(result.shapes[-1])
            self.assertEqual(record["choice"]["card"], keep)
            self.assertEqual("source_triangles" in record, keep)
            lines = output.getvalue().splitlines()
            preview = next(line for line in lines if "openings preview:" in line)
            self.assertLess(lines.index(preview), next(i for i, line in enumerate(lines) if "openings settlement:" in line))
            line, = [line for line in lines if "openings store:" in line]
            for field in ("position=", "size=", "depth=", "shift_px=", "card=", "lid=", "joint=", "replaced=",
                          "net=", "kept measurement" if keep else "dropped joint"):
                self.assertIn(field, line)
            values = {key: int(line.split(key + "=")[1].split()[0])
                      for key in ("card", "lid", "joint", "replaced", "net")}
            self.assertGreater(values["net"], 0)
            self.assertEqual(values["net"], values["card"] + values["lid"] + values["joint"] - values["replaced"])

    @needs_llvm
    def test_split_cost_must_beat_savings(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.import_settings import load_geometry
        from r3d.objects.allocate import FLOOR_SHARE

        source, job, scene = self.panel_fixture("paired")
        load_geometry({"openings": {"metre": UNIT, "choice": "card"}}, job.settings)
        with patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES):
            price, place = mesh_import.detect_openings(source, job, scene, UNIT, np.arange(len(source.tri_v)), (), ())
            shapes, capture = place(price(FLOOR_SHARE))
        record, = mesh_bundle.opening_records(shapes[0])
        choice = record["choice"]
        from r3d.cards.emit import QUAD_TRIANGLES
        self.assertGreater(choice["triangles"], len(QUAD_TRIANGLES))
        self.assertGreaterEqual(choice["triangles"], choice["floor_saved"])
        self.assertFalse(choice["card"])
        self.assertIsNone(capture)

        joint = len(source.tri_v) + len(QUAD_TRIANGLES)
        lines = []
        with patch("r3d.cards.openings.choice.ring_cost", return_value=joint):
            result = price(FLOOR_SHARE, report=lines.append)
        self.assertFalse(result.kept)
        line, = lines
        self.assertIn(f"joint={joint} ", line)
        self.assertGreater(joint, int(line.split("replaced=")[1].split()[0]))
        self.assertIn("dropped joint", line)

    @needs_llvm
    def test_two_sashes_at_break_even_stay_geometry(self):
        from r3d import mesh_import, reference_render
        from r3d.cards.openings import capture, pockets
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture("paired")
        from r3d.cards.openings.emit import PAGE_BYTES

        load_geometry({"openings": {"metre": UNIT, "choice": "card", "texture_bytes": PAGE_BYTES}}, job.settings)
        members = []

        def detect(*args):
            members.extend(detection(*args))
            return members.copy()

        detection = pockets.pockets
        with (patch.object(reference_render, "load_source", return_value=source),
              patch.object(mesh_import, "load_source", return_value=source),
              patch.object(pockets, "pockets", side_effect=detect),
              patch.object(capture, "capture_opaque", wraps=capture.capture_opaque) as picture,
              patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
              record_captures() as captured):
            geometry = mesh_import.bake_geometry(job, scene)
        self.assertEqual(len({id(member.hole.plane) for member in members}), 2)
        from r3d.mesh_bundle import opening_records

        record, = opening_records(geometry.shapes[0])
        self.assertFalse(record["choice"]["card"])
        self.assertEqual(record["choice"]["floor_saved"], record["choice"]["triangles"])
        picture.assert_not_called()
        self.assertFalse(captured)
        np.testing.assert_array_equal(geometry.src.tri_v, source.tri_v)

    @needs_llvm
    def test_distinct_store_rims_do_not_engulf_the_frame(self):
        from r3d import mesh_bundle, mesh_import, reference_render

        for window, extent, ornaments in (("nested", 1.2, False), ("sash", 1., False),
                                          ("moulding", 1.1, False), ("moulding", 1.1, True)):
            with self.subTest(window=window, ornaments=ornaments):
                source, job, scene = self.panel_fixture(window)
                job.settings.openings = SimpleNamespace(choice="card", ornaments=ornaments)
                rows = np.arange(len(source.tri_v))
                with (patch.object(reference_render, "load_source", return_value=source),
                      patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
                      record_captures() as captured):
                    skipped = []
                    shapes, freed = self.capture_openings(source, job, scene, UNIT, rows, (), (), skipped=skipped.append)
                shape, = shapes
                records = mesh_bundle.opening_records(shape)
                print(window, len(records), len(captured), len(shape["tris"]), freed.sum(),
                      sum(np.prod(image.shape[:2]) for _, _, image in captured))
                if window == "nested":
                    self.assertEqual(sum("dropped merged" in line for line in skipped), 2)
                    self.assertEqual(len(records), 1)
                else:
                    self.assertEqual(len(records), 4)
                self.assertFalse(freed[source.tri_o == EXTRA].any())
                self.assertEqual(len(captured), sum(record["choice"]["card"] for record in records))
                for pocket, _, _ in captured:
                    self.assertLess(np.ptp(pocket.outline[:, 0]), 2 * extent)

    @needs_llvm
    # Isolate the parallax threshold and wall cut from the ring price.
    @patch("r3d.cards.openings.choice.ring_cost", return_value=0)
    def test_framed_choice_and_cut(self, _ring_cost):
        from r3d import mesh_import, mesh_bundle, reference_render
        from r3d.import_settings import load_geometry
        from r3d.fit.copies import fixed_occluders
        from shapely import Polygon, box
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.report import opening_leaks
        from r3d.ray_query import RayQuery

        for mode, depth, expected in (("auto", .02, True), ("auto", .9, False),
                                      ("fit", .02, False), ("card", .9, False), (None, .9, True)):
            with self.subTest(mode=mode, depth=depth):
                source, job, scene = self.panel_fixture()
                # Isolate flattening from the detector's wall thickness bin.
                planes = wall_planes(source, UNIT)
                source.p[source.tri_v[np.isin(source.tri_o, [SCREEN, EXTRA])], 2] = -depth
                # A narrow proud jamb with a return to the wall.
                jamb = np.array([[-.6, -.6, .05], [-.4, -.6, .05], [-.6, .6, .05], [-.4, .6, .05],
                                 [-.6, -.6, .035], [-.6, .6, .035]])
                faces = np.array([[0, 1, 2], [2, 1, 3], [0, 2, 4], [4, 2, 5]])
                first = len(source.tri_v)
                source.tri_v = np.vstack((source.tri_v, faces + len(source.p)))
                source.p = np.vstack((source.p, jamb))
                source.tri_t = source.tri_v.copy()
                source.uv = np.zeros((len(source.p), 2))
                source.tri_o = np.r_[source.tri_o, np.full(len(faces), EXTRA)]
                source.names.append("jamb")
                source.materials["jamb"] = {"Kd": (1., 0., 0.)}
                source.textures.append(None)
                source.tri_m = np.r_[source.tri_m, np.full(len(faces), source.names.index("jamb"))]
                load_geometry({"openings": {"metre": UNIT, "choice": mode or "auto", "ornaments": True}}, job.settings)
                job.settings.openings.choice = mode
                with (patch.object(mesh_import, "load_source", return_value=source),
                      patch("r3d.cards.openings.walls.wall_planes", return_value=planes),
                      patch.object(reference_render, "load_source", return_value=source),
                      patch("r3d.cards.openings.street.street_eyes", return_value=STREET_EYES),
                      patch.object(mesh_import, "switch_inputs", return_value=((64, 64), 1., 1.)),
                      record_captures() as captured):
                    geometry = mesh_import.bake_geometry(job, scene)
                shape, = geometry.shapes
                record, = mesh_bundle.opening_records(shape)
                self.assertEqual(record["choice"]["card"], expected)
                self.assertEqual(bool(captured), expected)
                if expected and depth == .9:
                    self.assertFalse(record["front_triangles"])
                    self.assertEqual(np.count_nonzero(geometry.src.tri_m == source.names.index("jamb")), len(faces))
                elif expected:
                    self.assertEqual(record["front_triangles"], list(range(first, first + len(faces))))
                    self.assertEqual(fixed_occluders([], [shape]), [shape])
                    (_, _, picture), = captured
                    self.assertTrue((picture[..., 0] > picture[..., 1]).any())
                    before = RayQuery(source.p, source.tri_v)
                    after = RayQuery(np.vstack((geometry.positions, shape["positions"])),
                                     np.vstack((geometry.tris, shape["tris"] + len(geometry.positions))))
                    lens = scene.camera.components["camera"].half_fov_short_tan
                    self.assertEqual(opening_leaks(before, after, STREET_EYES, [record], lens), {0: 0})
                    bare = RayQuery(geometry.positions, geometry.tris)
                    self.assertGreater(opening_leaks(before, bare, STREET_EYES, [record], lens)[0], 0)
                    outline = box(-.6, -.6, -.4, .6).union(box(-.5, -.5, .5, .5))
                    for tri in geometry.positions[geometry.tris[geometry.tri_mat == WALL]]:
                        if np.allclose(tri[:, 2], 0):
                            self.assertAlmostEqual(Polygon(tri[:, :2]).intersection(outline).area, 0.)
                else:
                    self.assertNotIn("source_triangles", record)
                    self.assertEqual(fixed_occluders([], [shape]), [])
                    self.assertIsNone(geometry.rim)

    @needs_llvm
    def test_triangle_seen_past_wall_edge_stays(self):
        from r3d import mesh_import, reference_render
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        eyes = np.vstack((STREET_EYES, [12., 0., 3.]))
        load_geometry({'openings': {'metre': UNIT}}, job.settings)
        with (patch.object(mesh_import, 'load_source', return_value=source),
              patch.object(reference_render, 'load_source', return_value=source),
              patch('r3d.cards.openings.street.street_eyes', return_value=eyes),
              patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.))):
            geometry = mesh_import.bake_geometry(job, scene)
        self.assertIn(EXTRA, geometry.src.tri_o)

    @needs_llvm
    def test_slab_captures_only_the_grid_rows_within_depth(self):
        from r3d.cards.openings.capture import capture
        from tests.test_r3d_reference import plane_source, square, sun_scene

        rim = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
        plane = frontal_pocket([rim], 2, np.empty((0, 3))).hole.plane
        bar = np.asarray(square(z=-.25)) * [.125, .5, 1.]
        source = plane_source(bar - [.75, 0., 0.], bar + [.75, 0., 0.], square(z=-.75))
        job, scene = sun_scene([0., 0., 1.])
        rows = np.arange(len(source.tri_v) - 2)
        red, blue = np.eye(3)[[0, 2]]
        source.names = ["bars", "wall"]
        source.textures = [None, None]
        source.materials = {"bars": {"Kd": red}, "wall": {"Kd": blue}}
        source.tri_m[len(rows):] = 1
        rgb, mask = capture(plane, [rim], (0., 1.), .5, source, job, scene, triangles=rows)
        expected = np.tile([True, False, False, True], (4, 1))
        with self.subTest("triangle rows"):
            np.testing.assert_array_equal(mask, expected, err_msg="the wall shows between the bars")
            np.testing.assert_allclose(rgb[mask], np.broadcast_to(red, rgb[mask].shape))
            np.testing.assert_array_equal(rgb[~mask], 0.)
        close_rgb, close_mask = capture(plane, [rim], (0., .5), .5, source, job, scene)
        with self.subTest("far depth"):
            np.testing.assert_array_equal(close_mask, expected, err_msg="a hit beyond the slab was captured")
            np.testing.assert_array_equal(close_rgb, rgb)

    @needs_llvm
    def test_opening_respects_stand_in_units(self):
        from r3d import mesh_import, reference_render

        source, job, scene = self.panel_fixture()
        front = np.array([[.7, -.1, .15], [.9, -.1, .15], [.8, .1, .15]])
        rear = np.array([[.1, .3, -.4], [.4, .3, -.4], [.25, .45, -.4]])
        new_faces = len(source.p) + np.arange(front.shape[0] + rear.shape[0]).reshape(2, 3)
        source.p = np.vstack((source.p, front, rear))
        source.tri_v = source.tri_t = np.vstack((source.tri_v, new_faces))
        source.uv = np.zeros((len(source.p), 2))
        source.tri_o = np.r_[source.tri_o, EXTRA, SCREEN]
        source.tri_m = np.r_[source.tri_m, 0, 0]
        crossing = np.flatnonzero(source.tri_o == EXTRA)
        behind = np.flatnonzero(source.tri_o == SCREEN)
        source.names += ['red', 'green']
        source.textures += [None, None]
        source.materials.update(red={'Kd': (1., 0., 0.)}, green={'Kd': (0., 1., 0.)})
        source.tri_m[crossing] = source.names.index('red')
        source.tri_m[behind] = source.names.index('green')
        rows = np.arange(len(source.tri_v))
        with (patch.object(reference_render, 'load_source', return_value=source),
              patch.object(mesh_import, 'load_source', return_value=source),
              patch('r3d.cards.openings.street.street_eyes', return_value=STREET_EYES),
              patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.)),
              record_captures() as captured):
            _, freed = self.capture_openings(source, job, scene, UNIT, rows, (), (), units=[crossing, behind])
        with self.subTest("crossing geometry"):
            self.assertFalse(freed[crossing].any(), "the crossing unit lost its back triangle")
        with self.subTest("interior geometry"):
            self.assertTrue(freed[behind].all(), "the opening did not take the interior unit")
        with self.subTest("picture"):
            (_, _, rgb), = captured
            self.assertFalse((rgb[..., 0] > rgb[..., 1]).any(), "the picture contains the crossing unit")
            self.assertTrue((rgb[..., 1] > rgb[..., 0]).any(), "the picture lacks the interior unit")

    @needs_llvm
    def test_import_removes_pocket_faces_from_mesh_and_keeps_light_and_reference(self):
        from r3d import mesh_bundle, mesh_import, reference_render
        from r3d.fit.copies import hidden_cards
        from r3d.import_settings import load_geometry
        from r3d.texture import texture_asset, uv_transfer

        source, job, scene = self.panel_fixture()
        for cards in ({}, {'alpha_mask': {'keep_alpha': .5}, 'cards': {}}):
            with (self.subTest(cards=cards),
                  patch.object(mesh_import, 'load_source', return_value=source),
                  patch('r3d.mesh_source.load_source', return_value=source),
                  patch.object(reference_render, 'load_source', return_value=source),
                  patch('r3d.cards.openings.street.street_eyes', return_value=STREET_EYES),
                  patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.)),
                  tempfile.TemporaryDirectory() as directory):
                load_geometry(dict(cards, openings={'metre': UNIT}), job.settings)
                fitted = mesh_import.bake_geometry(job, scene)
                self.assertIn(EXTRA, fitted.src.tri_o)
                # Measure the same losing opening to exercise removal, light and reference.
                job.settings.openings.choice = None
                geometry = mesh_import.bake_geometry(job, scene)
                root = pathlib.Path(directory)
                mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
                bundle = (root / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes()
                entries, copies = mesh_bundle.decode(bundle)
                reference = reference_render.lit_source(job, scene, lit=False, hide_cards=True,
                                                         hidden_cards=hidden_cards(entries, copies))
                self.assertNotIn(EXTRA, geometry.src.tri_o)
                self.assertEqual(len(geometry.intersector.tris), len(source.tri_v))
                self.assertFalse(reference.camera_hidden.any())
                copy, = copies
                record, = mesh_bundle.opening_records(copy)
                self.assertIn(int(np.flatnonzero(source.tri_o == EXTRA)[0]), record['source_triangles'])
                self.assertIn(EXTRA, record['stand_in_objects'])
                textures = {name: blob for name, kind, blob in entries if kind == texture_asset.TYPE}
                texture = texture_asset.decode(textures[uv_transfer.texture_name(copy['mesh'], 0)])
                self.assertEqual(texture.format, texture_asset.INDEX4)

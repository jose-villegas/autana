"""Checks the visibility rules on small scenes. The camera-path rule:
coincident faces, the view's frustum and margin, the import step that calls
it, and that what it keeps covers poses between the sampled ones. The region
rule: a large face seen only through a window is kept, and one behind a solid
wall or facing away is not. Needs the pinned r3d environment
(tools/r3d/requirements.txt)."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

try:
    import numpy as np
    from tests import soup
    from tests.test_r3d_ray_query import all_hits

    from r3d import mesh_import, mesh_source, reference_set
    from r3d.import_settings import SettingsError
    from r3d.light import coincident_faces, visible_from_path, visible_from_region
    from r3d.poses import camera_rays
    from r3d.reference_set import PROBE_SEED
    from r3d.views import probes
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402
from anim_probe import has_compiler, write_camera_clip  # noqa: E402

EYE = [0.0, 0.0, 5.0, 0.0, 0.0, -1.0]


def card(centre, half=1.0, away=False):
    """A square card facing +z (or -z) as four corners and two triangles."""
    x, y, z = centre
    corners = [[x - half, y - half, z], [x + half, y - half, z], [x + half, y + half, z], [x - half, y + half, z]]
    faces = [[0, 2, 1], [0, 3, 2]] if away else [[0, 1, 2], [0, 2, 3]]
    return corners, faces


def scene(*cards):
    positions, tris = [], []
    for corners, faces in cards:
        tris += [[len(positions) + i for i in face] for face in faces]
        positions += corners
    positions, tris = np.array(positions, dtype=float), np.array(tris)
    return positions, tris, soup.rays(soup.Soup(positions, tris))


def visible(positions, tris, intersector, poses=(EYE,), size=(16, 12), lens=0.62, near=0.5, samples=2, margin=0, **options):
    poses = [np.array(pose, dtype=float) for pose in poses]
    return visible_from_path(positions, tris, np.zeros(len(tris), dtype=bool), intersector, poses, *size, lens, near, samples,
                             margin, **options)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class CoincidentFaceTests(unittest.TestCase):
    def test_twins_need_the_other_winding_and_duplicates_share_a_group(self):
        positions, tris, _ = scene(card([0, 0, 0]), card([0, 0, 0], away=True), card([0, 0, 0]))
        twin, group = coincident_faces(positions, tris)
        self.assertEqual(twin[[0, 1, 4, 5]].tolist(), [2, 3, 2, 3])
        self.assertEqual(twin[[2, 3]].tolist(), [0, 1])
        self.assertEqual(group.tolist(), [0, 1, 2, 3, 0, 1])

    def test_a_same_winding_duplicate_seen_from_behind_is_dropped(self):
        positions, tris, intersector = scene(card([0, 0, 0], away=True), card([0, 0, 0], away=True), card([0, 0, -1]))
        self.assertEqual(visible(positions, tris, intersector).tolist(), [False] * 4 + [True] * 2)

    def test_a_coincident_triple_keeps_both_front_faces_and_drops_the_back(self):
        positions, tris, intersector = scene(card([0, 0, 0]), card([0, 0, 0], away=True), card([0, 0, 0]), card([0, 0, -1]))
        self.assertEqual(visible(positions, tris, intersector).tolist(), [True, True, False, False, True, True, False, False])

    def test_faces_within_the_tie_are_kept_and_beyond_it_hidden(self):
        positions, tris, intersector = scene(card([0, 0, 0]), card([0, 0, -0.05]))
        self.assertEqual(visible(positions, tris, intersector, tie=0.1).tolist(), [True] * 4)
        self.assertEqual(visible(positions, tris, intersector, tie=0.01).tolist(), [True, True, False, False])

    def reference(self, positions, tris, double, intersector, poses, tie):
        normal = np.cross(positions[tris[:, 1]] - positions[tris[:, 0]],
                          positions[tris[:, 2]] - positions[tris[:, 0]])
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
        twin, group = coincident_faces(positions, tris)
        seen = np.zeros(len(tris), dtype=bool)
        for pose in poses:
            origin, direction = camera_rays(16, 12, 0.62, pose[:3], pose[3:], 2, 0)
            ahead = pose[3:] / np.linalg.norm(pose[3:])
            origin += direction * (0.5 / (direction @ ahead))[:, None]
            hit, ray, where = all_hits(intersector, origin, direction)
            distance = ((where - origin[ray]) * direction[ray]).sum(axis=1)
            drawn = double[hit] | ((normal[hit] * direction[ray]).sum(axis=1) < 0)
            shown = np.where(drawn, hit, twin[hit])
            nearest = np.full(len(origin), np.inf)
            np.minimum.at(nearest, ray[shown >= 0], distance[shown >= 0])
            seen[shown[(shown >= 0) & (distance <= nearest[ray] + tie)]] = True
        reached = np.zeros(len(tris), dtype=bool)
        reached[group[seen]] = True
        return reached[group]

    def test_round_visibility_matches_all_hits_with_ties_twins_and_culling(self):
        positions, tris, intersector = scene(
            card([-2, 0, 1], half=0.8, away=True),
            card([-2, 0, 0], half=0.8), card([-2, 0, 0], half=0.8),
            card([-2, 0, -0.005], half=0.8), card([-2, 0, -1], half=0.8),
            card([0, 0, 1], half=0.8, away=True), card([0, 0, 1], half=0.8),
            card([0, 0, 0], half=0.8),
            card([2, 0, 1], half=0.8, away=True), card([2, 0, 0], half=0.8))
        double = np.zeros(len(tris), dtype=bool)
        double[16:18] = True
        poses = [np.array([x, 0, 5, 0, 0, -1], dtype=float) for x in (-0.2, 0, 0.2)]
        for path in [[pose] for pose in poses] + [poses]:
            for tie in (0.02, 0.1):
                with self.subTest(path=path, tie=tie):
                    reference = self.reference(positions, tris, double, intersector, path, tie)
                    self.assertTrue(reference[2:8].all())
                    self.assertTrue(reference[12:14].all())
                    self.assertTrue(reference[16:18].all())
                    self.assertFalse(reference[:2].any())
                    self.assertFalse(reference[10:12].any())
                    self.assertFalse(reference[14:16].any())
                    actual = visible_from_path(positions, tris, double, intersector, path,
                                               16, 12, 0.62, 0.5, 2, 0, tie)
                    np.testing.assert_array_equal(actual, reference)

    def test_visibility_traces_far_fewer_rays_than_all_hits(self):
        layers = 40
        positions, tris, intersector = scene(*(card([0, 0, -z], half=100) for z in range(layers)))
        origin, direction = camera_rays(16, 12, 0.62, EYE[:3], EYE[3:], 2, 0)
        counted = []
        first_hits = intersector.first_hits

        def counting(origins, directions):
            counted.append(len(origins))
            return first_hits(origins, directions)

        with mock.patch.object(intersector, "first_hits", side_effect=counting):
            all_hits(intersector, origin, direction)
            all_rays = sum(counted)
            counted.clear()
            kept = visible(positions, tris, intersector)
        np.testing.assert_array_equal(kept, [True] * 2 + [False] * (len(tris) - 2))
        self.assertGreaterEqual(all_rays, layers * len(origin))
        self.assertLess(sum(counted), all_rays / 10)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class FrustumTests(unittest.TestCase):
    @needs_llvm
    def test_a_card_beside_the_view_is_dropped_and_one_inside_kept(self):
        positions, tris, intersector = scene(card([0, 0, 0], half=0.5), card([9.0, 0, 0], half=0.5))
        self.assertEqual(visible(positions, tris, intersector).tolist(), [True, True, False, False])

    @needs_llvm
    def test_the_margin_reaches_a_card_just_outside_the_edge(self):
        # The view's right edge at depth 5 is x = 5 * lens * width / height; a card a little past it.
        width, height, lens = 16, 12, 0.62
        edge = 5.0 * lens * width / height
        pixel = 2 * edge / width
        positions, tris, intersector = scene(card([edge + 0.5 * pixel + 0.3 * pixel, 0, 0], half=0.3 * pixel))
        self.assertFalse(visible(positions, tris, intersector, samples=3, margin=0).any())
        self.assertTrue(visible(positions, tris, intersector, samples=3, margin=1).all())

    def test_the_margin_widens_the_rays_by_exactly_that_many_pixels(self):
        width, height, lens, samples = 16, 12, 0.62, 2
        for margin in (0, 3):
            origin, direction = camera_rays(width, height, lens, [0, 0, 0], [0, 0, -1], samples, margin)
            self.assertEqual(len(direction), (width + 2 * margin) * (height + 2 * margin) * samples * samples)
            x = direction[:, 0] / -direction[:, 2]
            step = 2 * lens * width / height / width
            self.assertAlmostEqual(x.max(), lens * width / height + (margin - 0.25) * step, places=9)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class ImportWiringTests(unittest.TestCase):
    def test_the_import_step_calls_the_source_its_settings_name(self):
        camera = SimpleNamespace(half_fov_short_tan=0.62, near_z=6.0, path=SimpleNamespace(animation=pathlib.Path("out") / "fly.anim.toml", clip="fly", node="camera"))
        scene_ = SimpleNamespace(camera=SimpleNamespace(component=camera), region=([0, 0, 0], [1, 1, 1]), path=pathlib.Path("out") / "hall.scene.toml")
        path = SimpleNamespace(source="camera_path", every_ms=100, size=(184, 224), samples=3, margin=8)
        region = SimpleNamespace(source="camera_region", rounds=4)
        poses = (184, 224, 0.62, 6.0, ["pose"])
        p, tris = np.eye(3), np.array([[0, 1, 2]])
        source = SimpleNamespace(p=p, tri_v=tris)
        eyes = np.array([[0.5, 0.5, 0.5]])
        spacing = 0.5
        alpha_keep = 0.75
        intersector = mock.Mock()
        with mock.patch.object(mesh_source, "sample_camera_path", return_value=poses) as sampled, \
                mock.patch.object(mesh_import, "visible_from_path", return_value="path") as by_path, \
                mock.patch.object(mesh_import, "visible_from_region", return_value="region") as by_region, \
                mock.patch.object(probes, "source_query") as query, \
                mock.patch.object(probes, "free_space", return_value=(eyes, ["kept"])) as space:
            self.assertEqual(mesh_import.visible_triangles(path, scene_, source, tris, "d", intersector, "rng",
                                                          alpha_keep=alpha_keep), "path")
            self.assertEqual(mesh_import.visible_triangles(region, scene_, source, tris, "d", intersector, "rng",
                                                          spacing, alpha_keep=alpha_keep), "region")
        sampled.assert_called_once_with(pathlib.Path("out") / "fly.anim.toml", "camera", 100, 184, 224, 0.62, 6.0)
        # A square view as wide as the long side covers the panel either way up.
        by_path.assert_called_once_with(p, tris, "d", intersector, ["pose"], 224, 224, 0.62 * 224 / 184, 6.0, 3, 8)
        query.assert_called_once_with(source, alpha_keep)
        traced, normals, *placement = space.call_args.args
        self.assertIs(traced, query.return_value)
        np.testing.assert_allclose(normals, [[1 / np.sqrt(3)] * 3])
        self.assertEqual(placement, [[0, 0, 0], [1, 1, 1], 0.5, 6.0, PROBE_SEED])
        by_region.assert_called_once_with(p, tris, "d", intersector, 4, "rng", eyes)

    @unittest.skipUnless(has_compiler(), "needs sh and a C compiler")
    def test_the_camera_path_is_the_scene_clip_sampled_at_the_step_s_size_and_lens(self):
        with tempfile.TemporaryDirectory() as directory:
            clip = write_camera_clip(directory, reach=2.0)
            camera = SimpleNamespace(half_fov_short_tan=0.62, near_z=6.0,
                                     path=SimpleNamespace(animation=clip, clip="fly", node="camera"))
            scene_ = SimpleNamespace(camera=SimpleNamespace(component=camera))
            path = SimpleNamespace(every_ms=250, size=(184, 224))
            width, height, lens, near, poses = mesh_import.camera_path_poses(scene_, path, either_way_up=False)
        self.assertEqual((width, height, lens, near), (184, 224, 0.62, 6.0))
        self.assertEqual(len(poses), 4)
        for pose, x in zip(poses, (0.0, 0.5, 1.0, 1.5)):
            np.testing.assert_allclose(pose, [x, 0, 0, 0, 0, -1], atol=1e-6)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class BetweenPoseTests(unittest.TestCase):
    def test_what_is_kept_covers_the_poses_between_the_samples(self):
        # A corridor of pillars walked down its middle: every face a ray from a pose halfway between two samples
        # draws first must be among those the samples kept.
        cards = [card([x, 0, -z], half=0.4) for z in (2, 4, 6, 8) for x in (-1.5, 0.0, 1.5)]
        cards += [card([0, 0, -12], half=3.0)]
        positions, tris, intersector = scene(*cards)
        samples = [[x, 0.0, 6.0, 0.15 * x, 0.0, -1.0] for x in np.linspace(-1.0, 1.0, 9)]
        kept = visible(positions, tris, intersector, poses=samples, size=(24, 18), samples=3, margin=2)
        self.assertFalse(kept.all(), "the corridor hides nothing: the test proves nothing")
        normal = np.cross(positions[tris[:, 1]] - positions[tris[:, 0]], positions[tris[:, 2]] - positions[tris[:, 0]])
        for a, b in zip(samples, samples[1:]):
            pose = (np.array(a) + np.array(b)) / 2
            origin, direction = camera_rays(24, 18, 0.62, pose[:3], pose[3:], 1, 0)
            found, _, tri = intersector.first_hits(origin, direction)
            hit = np.where(found, tri, -1)
            drawn = hit[(hit >= 0)]
            drawn = drawn[(normal[drawn] * direction[hit >= 0]).sum(axis=1) < 0]
            self.assertTrue(kept[drawn].all(), f"a face drawn from {pose[:3]} was culled")


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class RegionTests(unittest.TestCase):
    EYES = ((-0.5, -0.5, 5.0), (0.0, 0.0, 5.5), (0.5, 0.5, 6.0))

    def kept(self, positions, tris, intersector, seed, double=None, rounds=4):
        double = np.zeros(len(tris), dtype=bool) if double is None else double
        return visible_from_region(positions, tris, double, intersector, rounds, np.random.default_rng(seed),
                                   np.array(self.EYES))

    @staticmethod
    def room_and_hull():
        room = soup.box((20.0,) * 3)
        hull = soup.box((22.0,) * 3)
        room.faces, hull.faces = room.faces[:, ::-1], hull.faces[:, ::-1]
        return soup.concatenate([room, hull]), len(room.faces)

    def test_region_reports_rejected_probe_counts_and_accepts_one_kept_probe(self):
        box = soup.box((20.0,) * 3)
        camera = SimpleNamespace(component=SimpleNamespace(near_z=1.0))
        visibility = SimpleNamespace(source="camera_region", rounds=1)
        cases = (
            ("inside", box.vertices, box.faces, soup.rays(box), ([-1.0] * 3, [1.0] * 3), 1, 0),
            ("near", *scene(card([0, 0, 0], half=10.0)), ([-1.0, -1.0, 0.1], [1.0, 1.0, 0.5]), 0, 1),
            ("kept", *scene(card([0, 0, 0], half=10.0)), ([-1.0, -1.0, 4.0], [1.0, 1.0, 5.0]), 0, 0),
        )
        for name, p, tris, query, bounds, inside, near in cases:
            with self.subTest(state=name), mock.patch.object(mesh_import, "visible_from_region") as trace:
                path = pathlib.Path(f"{name}.scene.toml")
                scene_ = SimpleNamespace(camera=camera, region=bounds, path=path)
                source = SimpleNamespace(p=p, tri_v=tris)
                args = (visibility, scene_, source, tris, np.zeros(len(tris), dtype=bool), query,
                        np.random.default_rng(0))
                if inside or near:
                    with self.assertRaises(SettingsError) as error:
                        mesh_import.visible_triangles(*args, alpha_keep=None)
                    self.assertIn(str(path), str(error.exception))
                    self.assertIn(f"(probes=1, inside={inside}, near={near})", str(error.exception))
                    trace.assert_not_called()
                else:
                    mesh_import.visible_triangles(*args, alpha_keep=None)
                    self.assertEqual(trace.call_args.args[-1].shape, (1, 3))

    def test_region_visibility_with_no_triangles_returns_an_empty_mask(self):
        visibility = SimpleNamespace(source="camera_region", rounds=1)
        camera = SimpleNamespace(component=SimpleNamespace(near_z=1.0))
        scene_ = SimpleNamespace(camera=camera, region=([-1.0] * 3, [1.0] * 3))
        tris = np.empty((0, 3), dtype=int)
        source = SimpleNamespace(p=np.empty((0, 3)), tri_v=tris)
        mask = mesh_import.visible_triangles(visibility, scene_, source, tris, np.empty(0, dtype=bool), None,
                                             np.random.default_rng(0), alpha_keep=None)
        np.testing.assert_array_equal(mask, np.empty(0, dtype=bool))
        self.assertEqual(mask.dtype, np.dtype(bool))

    def test_masked_source_gives_visibility_the_fit_training_probe_points(self):
        from copy import copy
        from tests.test_r3d_alpha_cutout import CARD_Z, checker_source

        with tempfile.TemporaryDirectory() as directory:
            source = checker_source(directory)
            source.names, source.materials, source.colors = ["card", "plane"], {}, None
            source.tri_o, source.object_names = source.tri_m.copy(), ["card", "plane"]
            bounds = ([-0.65, -0.65, CARD_Z + 0.07], [0.65, 0.65, CARD_Z + 0.25])
            camera = SimpleNamespace(region=bounds, near_z=0.2)
            scene_ = SimpleNamespace(camera=SimpleNamespace(component=camera), region=bounds,
                                     path=pathlib.Path("checker.scene.toml"))
            options = SimpleNamespace(spacing=None, face=8)
            settings = SimpleNamespace(alpha_keep=0.75, fit=SimpleNamespace(probes=options), cards=None,
                                       seed=0, position_scale=None, thin=None, simplify=None, double_sided=set())
            renderer = SimpleNamespace(visibility=SimpleNamespace(source="camera_region", rounds=1),
                                       variant=SimpleNamespace(triangles=None))
            job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
            inputs = SimpleNamespace(job=lambda: job, scene=lambda: scene_, probes=options)
            eye_sets, training_sets = [], []
            free_space = probes.free_space

            for spacing in (0.7, 0.45):
                options.spacing = spacing
                with mock.patch.object(mesh_import, "load_source", return_value=copy(source)), \
                        mock.patch.object(mesh_import, "visible_from_region", return_value=np.ones(2, dtype=bool)) as trace:
                    mesh_import.bake_geometry(job, scene_)
                np.testing.assert_array_equal(trace.call_args.args[1], source.tri_v[source.tri_m == 1])
                eye_sets.append(set(map(tuple, trace.call_args.args[-1])))

                training_points = []

                def place(query, normals, lo, hi, spacing, near, seed):
                    points, state = free_space(query, normals, lo, hi, spacing, near, seed)
                    if seed == PROBE_SEED:
                        training_points.extend(map(tuple, points))
                    return points, state

                with mock.patch.object(mesh_source, "load_source", return_value=source), \
                        mock.patch.object(probes, "free_space", side_effect=place):
                    reference_set.probe_poses(inputs, pathlib.Path(directory), None)
                training_sets.append(set(training_points))

        self.assertTrue(all(training_sets))
        self.assertEqual(eye_sets, training_sets, "visibility eyes differ from training probe points")
        self.assertNotEqual(eye_sets[0], eye_sets[1])

    def test_region_eyes_keep_the_room_and_drop_the_outer_hull(self):
        mesh, room_faces = self.room_and_hull()
        query = soup.rays(mesh)
        double = np.zeros(len(mesh.faces), dtype=bool)
        bounds = ([-10.75] * 3, [10.75] * 3)
        camera = SimpleNamespace(near_z=1.0)
        region = SimpleNamespace(camera=SimpleNamespace(component=camera), region=bounds,
                                 path=pathlib.Path("room.scene.toml"))
        visibility = SimpleNamespace(source="camera_region", rounds=16)
        spacing = 4.0
        source = SimpleNamespace(p=mesh.vertices, tri_v=mesh.faces)
        for seed in range(4):
            kept = mesh_import.visible_triangles(visibility, region, source, mesh.faces, double, query,
                                                 np.random.default_rng(seed), spacing, alpha_keep=None)
            self.assertTrue(kept[:room_faces].all(), f"seed {seed}: a room triangle was dropped")
            self.assertFalse(kept[room_faces:].any(), f"seed {seed}: a hull triangle was visible")

    def test_region_visibility_without_a_region_keeps_the_room_and_hull(self):
        mesh, _ = self.room_and_hull()
        scene_ = SimpleNamespace(camera=None, region=None)
        visibility = SimpleNamespace(source="camera_region", rounds=16)
        double = np.zeros(len(mesh.faces), dtype=bool)
        source = SimpleNamespace(p=mesh.vertices, tri_v=mesh.faces)
        kept = mesh_import.visible_triangles(visibility, scene_, source, mesh.faces, double, None,
                                             np.random.default_rng(0), alpha_keep=None)
        np.testing.assert_array_equal(kept, np.ones(len(mesh.faces), dtype=bool))

    def test_a_large_face_seen_only_through_a_window_is_kept_every_time(self):
        # A wall of small cards with one missing in the middle, and a backdrop card behind it as large as the wall:
        # from the box in front, the backdrop shows only through the window, a few percent of its area. card()
        # emits two triangles, so the backdrop is the last two.
        wall = [card([x, y, 0], half=0.5) for x in range(-10, 11) for y in range(-10, 11) if (x, y) != (0, 0)]
        positions, tris, intersector = scene(*wall, card([0, 0, -10], half=10.5))
        for seed in range(8):
            self.assertTrue(self.kept(positions, tris, intersector, seed)[-2:].all(),
                            f"seed {seed}: the backdrop behind the window was dropped")

    def test_a_large_face_behind_a_solid_wall_or_facing_away_is_dropped(self):
        # The same wall with no window: the backdrop behind it, and a second large card off to the side in open view
        # that faces away from the box, get many points each, and none may count.
        wall = [card([x, y, 0], half=0.5) for x in range(-10, 11) for y in range(-10, 11)]
        positions, tris, intersector = scene(*wall, card([0, 0, -10], half=10.5), card([0, 30, 2], half=10.5, away=True))
        for seed in range(8):
            kept = self.kept(positions, tris, intersector, seed)
            self.assertFalse(kept[-4:].any(), f"seed {seed}: a face the box cannot see was kept")
            self.assertTrue(kept[:-4].all(), f"seed {seed}: a wall face the box faces was dropped")

    def test_a_large_double_sided_face_seen_from_behind_is_kept(self):
        positions, tris, intersector = scene(card([0, 30, 2], half=10.5, away=True))
        for seed in range(8):
            self.assertTrue(self.kept(positions, tris, intersector, seed, double=np.ones(2, dtype=bool)).all())

    def test_a_round_casts_at_most_twice_as_many_rays_as_triangles(self):
        # Many small cards and one huge one: the huge one's share of the rays is bounded by the mean, not by its
        # area over the smallest or the median card.
        cards = [card([x, y, 0], half=0.1) for x in range(-5, 5) for y in range(-5, 5)]
        positions, tris, intersector = scene(*cards, card([0, 0, -50], half=200.0))
        counted = []

        class Counting:
            def first_hit(self, origin, direction):
                counted.append(len(origin))
                return intersector.first_hit(origin, direction)

        visible_from_region(positions, tris, np.ones(len(tris), dtype=bool), Counting(), 1, np.random.default_rng(0),
                            np.array(self.EYES))
        self.assertGreater(sum(counted), len(tris), "the huge card got no extra points: the test proves nothing")
        self.assertLessEqual(sum(counted), 2 * len(tris))



@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class ExactRegionTests(unittest.TestCase):
    REGION_DIGEST = "683abe6d79ebc69a8c79e8367cad83d8cdf7a43f10e3ca782800311da17bcc48"

    def test_region_preserves_mask_and_rng_with_unseen_faces(self):
        from tests.test_r3d_bake import exact_output_digest

        wall = [card([x, y, 0], half=0.5) for x in range(-3, 4) for y in range(-3, 4) if (x, y) != (0, 0)]
        p, tris, query = scene(*wall, card([0, 0, -5], half=3.5), card([0, 12, 0], away=True),
                              card([0, 16, 0], away=True))
        double = np.zeros(len(tris), dtype=bool)
        double[-2:] = True
        eyes = np.array(RegionTests.EYES)
        outputs = []
        for seed in range(4):
            for rounds in (0, 1, 4, 16):
                rng = np.random.default_rng(seed)
                seen = visible_from_region(p, tris, double, query, rounds, rng, eyes)
                outputs.extend((seen, rng.bit_generator.state))
                self.assertFalse(seen[-4:-2].any())
                if rounds:
                    self.assertTrue(seen[-2:].all())
        self.assertEqual(exact_output_digest(*outputs), self.REGION_DIGEST)


if __name__ == "__main__":
    unittest.main()

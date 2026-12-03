"""Checks region visibility and coincident source triangles."""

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

    from r3d import mesh_import, mesh_source, reference_set
    from r3d.reference_set import PROBE_SEED
    from r3d.views import probes
    from r3d import simplify as simplifier
    from r3d.light import coincident_faces, visible_from_region
    from r3d.import_settings import SettingsError
    from r3d.obj import Texture
    from r3d.objects import stand_ins
    from r3d.objects.allocate import Piece
    from r3d.objects.stand_ins import box_minimum, oriented_box, shape_at_floor
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402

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


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class CoincidentFaceTests(unittest.TestCase):
    def test_twins_need_the_other_winding_and_duplicates_share_a_group(self):
        positions, tris, _ = scene(card([0, 0, 0]), card([0, 0, 0], away=True), card([0, 0, 0]))
        twin, group = coincident_faces(positions, tris)
        self.assertEqual(twin[[0, 1, 4, 5]].tolist(), [2, 3, 2, 3])
        self.assertEqual(twin[[2, 3]].tolist(), [0, 1])
        self.assertEqual(group.tolist(), [0, 1, 2, 3, 0, 1])

@unittest.skipIf(np is None, "the r3d environment is not installed")
class ImportWiringTests(unittest.TestCase):
    def emit_unseen_floor(self, triangle_count):
        first = soup.box((2, 3, 4))
        second = soup.box((2, 3, 4))
        second.apply_translation([3, 0, 0])
        mesh = soup.concatenate([first, second])
        # Start with faces in two planes so even the two-triangle source has a 3D box.
        mesh.faces[:len(first.faces)] = np.roll(first.faces, 1, axis=0)
        faces = mesh.faces[:triangle_count]
        owners = np.zeros(len(faces), dtype=int)
        source = SimpleNamespace(p=mesh.vertices, tri_v=faces, tri_o=owners, tri_m=np.zeros_like(owners),
                                 object_names=["hidden"], two_sided=False, names=["m"], materials={},
                                 textures=[None], colors=None, uv=None, tri_t=None)
        job = SimpleNamespace(bake=None, settings=SimpleNamespace(double_sided=set()))
        boxes = []
        emitted = mesh_import._missing_stand_ins(source, np.array([0]), {0}, boxes, job, None, None, None)
        return source, emitted[0], boxes

    def test_unseen_object_emits_its_source_or_smaller_box(self):
        for count in (2, stand_ins.BOX_TRIANGLES - 1, 19):
            with self.subTest(source_triangles=count):
                source, (points, _, faces, _), boxes = self.emit_unseen_floor(count)
                if count < stand_ins.BOX_TRIANGLES:
                    self.assertEqual(len(faces), count)
                    np.testing.assert_array_equal(points[faces], source.p[source.tri_v])
                    self.assertEqual(boxes, [])
                else:
                    corners, box_faces = oriented_box(source.p[np.unique(source.tri_v)])
                    self.assertEqual(len(faces), stand_ins.BOX_TRIANGLES)
                    np.testing.assert_array_equal(points[faces], corners[box_faces])
                    self.assertEqual(boxes, source.object_names)

    def test_unseen_allocation_floor_matches_emitted_triangle_count(self):
        for count in (2, stand_ins.BOX_TRIANGLES - 1, stand_ins.BOX_TRIANGLES, 19):
            with self.subTest(source_triangles=count):
                source, (_, _, faces, _), _ = self.emit_unseen_floor(count)
                piece = Piece(source.object_names[0], source.p, source.tri_v, copies=1)
                self.assertEqual(piece.minimum, len(faces))
                self.assertEqual(piece.minimum, min(count, stand_ins.BOX_TRIANGLES))

    def test_floor_count_on_disconnected_triangles(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        points = np.concatenate([points + [2 * x, 0, 0] for x in range(6)])
        faces = np.arange(len(points)).reshape(-1, 3)
        material = np.zeros(len(faces), dtype=int)
        rgb = np.ones_like(points)
        stalled = stand_ins.StandIn('regular', points, rgb, faces, material, np.arange(len(points)))
        with mock.patch.object(stand_ins, 'regular', return_value=stalled):
            shape = shape_at_floor(points, rgb, faces, material, 0.0, 0)
        self.assertEqual(len(shape.tris), box_minimum(points, faces))
        self.assertTrue(all(np.any(np.all(points[faces] == corners, axis=(1, 2)))
                            for corners in shape.positions[shape.tris]))

    def import_cards(self, cards, owners, *, alpha=None, seen=None, budget=None):
        points = np.concatenate([p for p, _ in cards]).astype(float)
        starts = np.cumsum([0] + [len(p) for p, _ in cards[:-1]])
        tris = np.concatenate([np.asarray(t) + start for (_, t), start in zip(cards, starts)])
        tri_o = np.repeat(owners, [len(t) for _, t in cards])
        names = [str(obj) for obj in range(max(owners) + 1)]
        materials, textures, uv, tri_t = np.zeros(len(tris), dtype=int), [None], None, None
        if alpha is not None:
            pixels = np.ones((2, 2, 4))
            pixels[:, 0, 3] = 0
            textures = [Texture.from_levels([pixels])]
            uv = np.array([[0.25, 0.25], [0.75, 0.25]])
            tri_t = np.repeat(np.asarray(alpha)[:, None], tris.shape[1], axis=1)
        source = SimpleNamespace(p=points, colors=None, uv=uv, tri_v=tris, tri_t=tri_t, tri_o=tri_o,
                                 tri_m=materials, names=["m"], textures=textures, object_names=names, two_sided=False)
        settings = SimpleNamespace(cards=None, seed=1, position_scale=None, alpha_keep=0.5 if alpha is not None else None,
                                   thin=None, curves=False, simplify=SimpleNamespace(dense_edge=32.0, colour_deviation=1.0,
                                                                       seal_seams=False), double_sided=set(), meshes=[])
        renderer = SimpleNamespace(visibility=None if seen is None else SimpleNamespace(rounds=1),
                                   variant=SimpleNamespace(triangles=budget or len(tris)))
        job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
        with mock.patch.object(mesh_import, "load_source", return_value=source), \
                mock.patch.object(mesh_import, "RayQuery"), \
                mock.patch.object(mesh_import, "place_visibility_eyes"), \
                mock.patch.object(mesh_import, "visible_from_region", return_value=seen), \
                mock.patch.object(mesh_import, "shade_unlit", side_effect=lambda src, m, p, t, d: (p, np.ones_like(p), t)):
            return mesh_import.bake_geometry(job, None)

    def test_fully_masked_object_emits_zero_and_partial_mask_keeps_its_floor(self):
        geometry = self.import_cards([card([0, 0, 0]), card([3, 0, 0])], [0, 1], alpha=[0, 0, 1, 0])
        totals = {row["name"]: row["triangles"] for row in geometry.mesh_report["object_triangles"]}
        self.assertEqual(totals, {"0": 0, "1": 1})
        self.assertEqual(geometry.mesh_report["masked_objects"], ["0"])
        self.assertEqual(len(geometry.tris), 1)

    def test_zero_check_rejects_a_seen_unmasked_object(self):
        simplify = mesh_import.simplify

        def drop_seen(*args, allocation, **kwargs):
            positions, colours, triangles, labels = simplify(*args, allocation=allocation, **kwargs)
            allocation.report['object_triangles'].pop(0)
            return positions, colours, triangles[:0], labels[:0]

        with mock.patch.object(mesh_import, "simplify", side_effect=drop_seen):
            with self.assertRaisesRegex(SettingsError, 'zero triangles: 0'):
                self.import_cards([card([0, 0, 0])], [0], seen=np.ones(2, dtype=bool))

    def test_seen_object_keeps_its_own_floor_shape_and_hidden_object_uses_a_box(self):
        grid = [[x, y, 0] for y in range(3) for x in range(3)]
        faces = [[i + a, i + b, i + c] for i in (0, 1, 3, 4) for a, b, c in ((0, 1, 4), (0, 4, 3))]
        hidden = (np.asarray(grid) + [0, 0, -2], faces)
        anchor = card([0, 0, 5], half=100)
        collapse = simplifier.simplify_with_update
        minimum = box_minimum(np.asarray(grid, dtype=float), np.asarray(faces))

        def under_floor(p, c, t, target, *args, **kwargs):
            p, c, t, kept = collapse(p, c, t, target, *args, **kwargs)
            if target != minimum:
                t = t[~np.all(p[t, 2] == 0, axis=1)]
            return p, c, t, kept

        with mock.patch.object(simplifier, "simplify_with_update", side_effect=under_floor):
            geometry = self.import_cards([(grid, faces), hidden, anchor], [0, 1, 2],
                                         seen=np.repeat([True, False, True], [len(faces), len(faces), len(anchor[1])]),
                                         budget=64)
        corners = geometry.positions[geometry.tris]
        normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        self.assertEqual(np.sign(normals[corners[:, 0, 2] == 0, 2]).tolist(), [1] * minimum)
        self.assertEqual(sorted(np.sign(normals[corners[:, 0, 2] == -2, 2])), [-1, -1, 1, 1])
        self.assertEqual(geometry.mesh_report['box_objects'], ['1'])
        self.assertEqual(sum(row['triangles'] for row in geometry.mesh_report['object_triangles']), len(geometry.tris))

    def test_seen_floor_count_matches_each_emitted_piece(self):
        left, right = card([0, 0, 0]), card([5, 0, 0])
        copies = 4
        source = [(points, faces * copies) for points, faces in (left, right)]
        floor = box_minimum(np.asarray(left[0], dtype=float), np.asarray(source[0][1]))
        limit = 3 * floor
        measure = simplifier.allocate._measure
        trials = []

        def collapse(points, colours, faces, target, *args, **kwargs):
            if not target:
                faces = faces[:len(left[1])]
            else:
                faces = faces[points[faces[:, 0], 0] > max(x for x, _, _ in left[0])][:target]
            return points.copy(), colours.copy(), faces, np.arange(len(points))

        def stalled(points, colours, faces, materials, target, *args):
            self.assertGreater(len(faces), target)
            return stand_ins.StandIn('regular', points, colours, faces, materials, np.arange(len(points)))

        rest = simplifier._rest_pass

        def record(*args, **kwargs):
            passes = rest(*args, **kwargs)
            budget = args[9]
            actual = {str(obj): count for run in passes for obj, count in run.row['object_triangles'].items()}
            trials.append((budget.counts, actual))
            return passes

        with mock.patch.object(simplifier, 'simplify_with_update', side_effect=collapse), \
                mock.patch.object(stand_ins, 'regular', side_effect=stalled), \
                mock.patch.object(simplifier.allocate, '_measure', side_effect=lambda p, limits, pool=None: measure(p, limits)), \
                mock.patch.object(simplifier, '_rest_pass', side_effect=record):
            geometry = self.import_cards(source, [0, 1], budget=limit)

        for counts, emitted in trials:
            self.assertEqual(counts, emitted)
        self.assertEqual(geometry.mesh_report['allocation_trials'], 1)

    @needs_llvm
    def test_the_import_step_uses_the_camera_region(self):
        points, tris, _ = scene(card([0, 0, 5]))
        source = SimpleNamespace(p=points, tri_v=tris)
        bounds = ((-1, -1, -1), (1, 1, 1))
        camera = SimpleNamespace(component=SimpleNamespace(near_z=0.1))
        scene_ = SimpleNamespace(region=bounds, camera=camera)
        settings = SimpleNamespace(alpha_keep=None)
        with mock.patch.object(mesh_import, "load_source", return_value=source), \
                mock.patch.object(probes, "free_space", wraps=probes.free_space) as place:
            mesh_import.place_visibility_eyes(settings, scene_)
        self.assertEqual(place.call_args.args[2:4], bounds)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class RegionTests(unittest.TestCase):
    EYES = ((-0.5, -0.5, 5.0), (0.0, 0.0, 5.5), (0.5, 0.5, 6.0))

    @staticmethod
    def room_and_hull():
        room = soup.box((20.0,) * 3)
        hull = soup.box((22.0,) * 3)
        room.faces, hull.faces = room.faces[:, ::-1], hull.faces[:, ::-1]
        return soup.concatenate([room, hull]), len(room.faces)

    def test_region_reports_rejected_probe_counts_and_accepts_one_kept_probe(self):
        box = soup.box((20.0,) * 3)
        p, tris, _ = scene(card([0, 0, 0], half=10.0))
        camera = SimpleNamespace(component=SimpleNamespace(near_z=1.0))
        settings = SimpleNamespace(alpha_keep=None)
        cases = (
            ("inside", box.vertices, box.faces, ([-1.0] * 3, [1.0] * 3), 1, 0),
            ("near", p, tris, ([-1.0, -1.0, 0.1], [1.0, 1.0, 0.5]), 0, 1),
            ("kept", p, tris, ([-1.0, -1.0, 4.0], [1.0, 1.0, 5.0]), 0, 0),
        )
        for name, p, tris, bounds, inside, near in cases:
            source = SimpleNamespace(p=p, tri_v=tris)
            scene_ = SimpleNamespace(camera=camera, region=bounds, path=pathlib.Path(f"{name}.scene.toml"))
            with self.subTest(state=name), mock.patch.object(mesh_import, "load_source", return_value=source):
                if inside or near:
                    with self.assertRaises(SettingsError) as error:
                        mesh_import.place_visibility_eyes(settings, scene_)
                    self.assertIn(str(scene_.path), str(error.exception))
                    self.assertIn(f"(probes=1, inside={inside}, near={near})", str(error.exception))
                else:
                    self.assertEqual(mesh_import.place_visibility_eyes(settings, scene_).shape, (1, 3))

    def test_region_visibility_with_no_triangles_returns_an_empty_mask(self):
        tris = np.empty((0, 3), dtype=int)
        mask = visible_from_region(np.empty((0, 3)), tris, np.empty(0, dtype=bool), None, 1, 0,
                                   np.empty((0, 3)))
        np.testing.assert_array_equal(mask, np.empty(0, dtype=bool))
        self.assertEqual(mask.dtype, np.dtype(bool))

    def test_masked_source_gives_visibility_the_fit_training_probe_points(self):
        from copy import copy
        from tests.test_r3d_alpha_cutout import CARD_Z, checker_source

        with tempfile.TemporaryDirectory() as directory:
            source = checker_source(directory)
            source.names, source.materials, source.colors = ["card", "plane"], {}, None
            source.tri_o, source.object_names = source.tri_m.copy(), ["card", "plane"]
            source.two_sided = False
            bounds = ([-0.65, -0.65, CARD_Z + 0.07], [0.65, 0.65, CARD_Z + 0.25])
            camera = SimpleNamespace(region=bounds, near_z=0.2)
            scene_ = SimpleNamespace(camera=SimpleNamespace(component=camera), region=bounds,
                                     path=pathlib.Path("checker.scene.toml"))
            options = SimpleNamespace(spacing=None, face=8)
            settings = SimpleNamespace(alpha_keep=0.75, fit=SimpleNamespace(probes=options), cards=None, curves=False, meshes=[],
                                       seed=0, position_scale=None, thin=None, simplify=None, double_sided=set())
            renderer = SimpleNamespace(visibility=SimpleNamespace(source="camera_region", rounds=1),
                                       variant=SimpleNamespace(triangles=None))
            job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
            eye_sets, training_sets = [], []
            free_space = probes.free_space

            for spacing in (0.7, 0.45):
                options.spacing = spacing
                with mock.patch.object(mesh_import, "load_source", side_effect=lambda *args: copy(source)), \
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
                    reference_set.probe_views(settings, camera)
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
        rounds = 16
        spacing = 4.0
        source = SimpleNamespace(p=mesh.vertices, tri_v=mesh.faces)
        settings = SimpleNamespace(alpha_keep=None, fit=SimpleNamespace(probes=SimpleNamespace(spacing=spacing)))
        with mock.patch.object(mesh_import, "load_source", return_value=source):
            eyes = mesh_import.place_visibility_eyes(settings, region)
        for seed in range(4):
            kept = visible_from_region(mesh.vertices, mesh.faces, double, query, rounds, seed, eyes)
            self.assertTrue(kept[:room_faces].all(), f"seed {seed}: a room triangle was dropped")
            self.assertFalse(kept[room_faces:].any(), f"seed {seed}: a hull triangle was visible")

    def import_nested_boxes(self):
        outer, faces = oriented_box(np.array(list(np.ndindex(2, 2, 2)), dtype=float) * 16 - 8)
        points, tris = np.concatenate([outer, outer / 2]), np.concatenate([faces, faces + len(outer)])
        owners = np.repeat([0, 1], len(faces))
        source = SimpleNamespace(p=points, colors=None, uv=None, tri_v=tris, tri_t=None, tri_o=owners,
                                 tri_m=np.zeros(len(tris), dtype=int), names=["m"], textures=[None],
                                 object_names=["outer", "inner"], two_sided=False)
        steps = SimpleNamespace(dense_edge=32.0, colour_deviation=1.0, seal_seams=False)
        settings = SimpleNamespace(cards=None, seed=1, position_scale=None, alpha_keep=None, thin=None, curves=False,
                                   simplify=steps, double_sided=set(), meshes=[])
        renderer = SimpleNamespace(visibility=SimpleNamespace(rounds=4),
                                   variant=SimpleNamespace(triangles=len(tris)))
        job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
        query = soup.rays(soup.Soup(points, tris))
        region = ([-0.5, -0.5, 20.0], [0.5, 0.5, 21.0])
        seen = visible_from_region(points, tris, np.zeros(len(tris), dtype=bool), query,
                                   renderer.visibility.rounds, settings.seed, np.array(region))
        self.assertFalse(seen[owners == 1].any())
        with mock.patch.object(mesh_import, "load_source", return_value=source), \
                mock.patch.object(mesh_import, "shade_unlit", side_effect=lambda src, m, p, t, d: (p, np.ones_like(p), t)):
            camera = SimpleNamespace(component=SimpleNamespace(near_z=0.1))
            geometry = mesh_import.bake_geometry(job, SimpleNamespace(region=region, camera=camera), carve=True)
        return geometry, box_minimum(points, tris[owners == 1])

    def test_import_emits_the_floor_for_a_fully_hidden_object(self):
        geometry, minimum = self.import_nested_boxes()
        totals = {row["name"]: row["triangles"] for row in geometry.mesh_report["object_triangles"]}
        self.assertEqual(totals.get("inner", 0), minimum)
        self.assertEqual(geometry.mesh_report["visibility_floors"], {"inner": minimum})
        inner, = [row for row in geometry.mesh_report["passes"] if row["objects"] == ["inner"]]
        self.assertEqual(inner["budget"], inner["output_triangles"])
        self.assertEqual(sum(totals.values()), len(geometry.tris))

    def test_import_rejects_a_dropped_hidden_object(self):
        simplify = mesh_import.simplify

        def without_floor(*args, allocation, **kwargs):
            allocation.stand_ins = {}
            return simplify(*args, allocation=allocation, **kwargs)

        with mock.patch.object(mesh_import, "simplify", side_effect=without_floor):
            with self.assertRaisesRegex(SettingsError, "zero triangles.*inner"):
                self.import_nested_boxes()

    def kept(self, positions, tris, intersector, seed, double=None, rounds=4):
        double = np.zeros(len(tris), dtype=bool) if double is None else double
        return visible_from_region(positions, tris, double, intersector, rounds, seed, np.array(self.EYES))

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

        visible_from_region(positions, tris, np.ones(len(tris), dtype=bool), Counting(), 1, 0, np.array(self.EYES))
        self.assertGreater(sum(counted), len(tris), "the huge card got no extra points: the test proves nothing")
        self.assertLessEqual(sum(counted), 2 * len(tris))

    def test_a_face_keeps_its_verdict_when_other_faces_leave_the_test(self):
        # Small cards behind a wall with a window are each seen by some tries and not others, so one round decides
        # them by chance. Cards off to the side that face away occlude nothing; testing them or not must not move
        # any backdrop card's verdict, as cards replacing a material must not move faces they do not occlude.
        wall = [card([x, y, 0], half=0.5) for x in range(-4, 5) for y in range(-4, 5) if (x, y) != (0, 0)]
        backdrop = [card([x * 0.5, y * 0.5, -6], half=0.25) for x in range(-6, 7) for y in range(-6, 7)]
        aside = [card([40 + x, 0, 0], half=0.4, away=True) for x in range(20)]
        positions, tris, intersector = scene(*aside, *wall, *backdrop)
        double = np.zeros(len(tris), dtype=bool)
        unit = 0.5 * np.linalg.norm(np.cross(*(positions[tris[:, 1:]] - positions[tris[:, :1]]).transpose(1, 0, 2)),
                                    axis=1).mean()
        tested = slice(2 * len(aside), None)
        full = visible_from_region(positions, tris, double, intersector, 1, 3, np.array(self.EYES), unit=unit)
        part = visible_from_region(positions, tris[tested], double[tested], intersector, 1, 3, np.array(self.EYES), unit=unit)
        behind = slice(-2 * len(backdrop), None)
        self.assertTrue(full[behind].any() and not full[behind].all(), "no backdrop card is decided by chance")
        np.testing.assert_array_equal(part, full[tested])



@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class ExactRegionTests(unittest.TestCase):
    # Output digest of the keyed tries (triangle_keys).
    REGION_DIGEST = "cf7ea923f97b6ed4570b45a9924600ee1b9870262399bbd41bf87832ca9ac1ee"

    def test_region_preserves_mask_with_unseen_faces(self):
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
                seen = visible_from_region(p, tris, double, query, rounds, seed, eyes)
                outputs.append(seen)
                self.assertFalse(seen[-4:-2].any())
                if rounds:
                    self.assertTrue(seen[-2:].all())
        self.assertEqual(exact_output_digest(*outputs), self.REGION_DIGEST)


if __name__ == "__main__":
    unittest.main()

"""Checks the probes that look for sky through a simplified mesh's walls (r3d/leaks.py) and the simplify passes
that lock a vertex per hole: an arch covered by a separate sheet behind it stays covered at the same budget."""

import pathlib
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d import leaks
    from r3d import simplify as simplify_module
    from r3d.import_settings import seal_camera
    from r3d.meshopt import PERMISSIVE, REGULARIZE_LIGHT
    from r3d.repair import repair, seal_tolerance
    from r3d.simplify import Allocation, simplify
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402

# A wall with a half-round opening and, a little behind it, a half disc slightly wider than the opening: two
# pieces that cover the wall only by overlapping, as an arch ring in front of a vault's end does.
OPENING_RADIUS = 100.0
SHEET_BEHIND = 7.6
OVERLAP = 1.0
ARC_SEGMENTS = 64
RINGS = 6
WALL_HALF_WIDTH, WALL_HEIGHT = 200.0, 300.0
# Too few triangles to keep the half disc round: its chords pull inside the opening.
BUDGET = 24
# Too few triangles for the half disc alone to stay round: its locks stop at the budget with holes left.
SHEET_ALONE_BUDGET = 24
# Probe geometry for the targeted re-probe test.
TARGETED_FACE, TARGETED_LENS, TARGETED_OFFSET = 192, 0.25, 150.0
ARCH_ERROR_SHARE = 0.01
SMALL_BATCH = 50000
# Quantisation steps per source unit, which sets the join step's tolerance.
POSITION_SCALE = 8
# Where the camera can be, in front of the wall, and its near plane.
CAMERA = ((np.array([60.0, 10.0, -90.0]), np.array([260.0, 110.0, 90.0])), 2.0) if np is not None else None


def strip(inner, outer):
    """Triangles between two rows of points, RINGS quads deep."""
    rows = [inner + (outer - inner) * k / RINGS for k in range(RINGS + 1)]
    n = len(inner)
    tris = [tri for k in range(RINGS) for i in range(n - 1)
            for tri in ((k * n + i, k * n + i + 1, (k + 1) * n + i + 1), (k * n + i, (k + 1) * n + i + 1, (k + 1) * n + i))]
    return np.concatenate(rows), np.array(tris)


def arch():
    """(positions, triangles): the wall at x = 0, then the half disc, facing +x."""
    angle = np.linspace(0.0, np.pi, ARC_SEGMENTS + 1)
    unit = np.stack([np.zeros_like(angle), np.sin(angle), np.cos(angle)], axis=1)
    reach = np.minimum(WALL_HALF_WIDTH / np.maximum(np.abs(unit[:, 2]), 1e-9), WALL_HEIGHT / np.maximum(unit[:, 1], 1e-9))
    wall, wall_tris = strip(unit * OPENING_RADIUS, unit * reach[:, None])
    behind = np.array([-SHEET_BEHIND, 0.0, 0.0])
    disc, disc_tris = strip(unit * 1e-3 + behind, unit * (OPENING_RADIUS + OVERLAP) + behind)
    pos, tris = np.concatenate([wall, disc]), np.concatenate([wall_tris, disc_tris + len(wall)])
    backward = np.cross(pos[tris[:, 1]] - pos[tris[:, 0]], pos[tris[:, 2]] - pos[tris[:, 0]])[:, 0] < 0
    tris[backward] = tris[backward][:, ::-1]
    return pos, tris


@contextmanager
def opening_camera():
    # Isolate the arch from the outer silhouette with a probe face aimed head-on.
    half_height = OPENING_RADIUS / 2
    eye_x = OPENING_RADIUS
    pose = (eye_x, half_height, 0, -1, 0, 0)
    lens = half_height / (eye_x + SHEET_BEHIND)
    with mock.patch.object(leaks.probes, "region_poses", return_value=([pose], None)), \
         mock.patch.object(leaks.probes, "FACE_LENS", lens):
        yield CAMERA


@unittest.skipIf(np is None, "the r3d environment is not installed")
class PinTests(unittest.TestCase):
    def setUp(self):
        self.pos = np.array([(0, 0, 0), (4, 0, 0), (0, 4, 0), (4, 4, 3), (0, 0, 9)], dtype=float)
        self.tris = np.array([(0, 1, 2), (1, 3, 2), (0, 2, 4)])
        self.result = np.array([(0, 0, 0), (4, 0, 0), (0, 4, 0)], dtype=float), np.array([(0, 1, 2)])

    def test_a_hole_is_answered_by_its_vertex_farthest_from_the_result(self):
        free = np.ones(len(self.pos), dtype=bool)
        np.testing.assert_array_equal(leaks.pins(self.pos, self.tris, [np.array([1])], *self.result, free), [3])
        # The farthest first: vertex 4 stands 9 off the result, vertex 3 only 3.
        np.testing.assert_array_equal(leaks.pins(self.pos, self.tris, [np.array([1]), np.array([2])], *self.result, free),
                                      [4, 3])

    def test_holes_that_choose_one_vertex_lock_it_once(self):
        free = np.ones(len(self.pos), dtype=bool)
        picked = leaks.pins(self.pos, self.tris, [np.array([1]), np.array([1]), np.array([2])], *self.result, free)
        np.testing.assert_array_equal(picked, [4, 3])

    def test_a_locked_vertex_is_passed_over_and_a_hole_with_none_free_gets_none(self):
        free = np.ones(len(self.pos), dtype=bool)
        free[3] = False
        picked = leaks.pins(self.pos, self.tris, [np.array([1])], *self.result, free)
        self.assertEqual(len(picked), 1)
        self.assertIn(picked[0], (1, 2))
        free[:] = False
        self.assertEqual(len(leaks.pins(self.pos, self.tris, [np.array([1])], *self.result, free)), 0)

    def test_a_pass_simplified_to_nothing_still_pins_each_hole_a_free_vertex(self):
        free = np.ones(len(self.pos), dtype=bool)
        nothing = np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
        # No result surface to measure from: every free vertex is as far as any, so the lowest stands.
        picked = leaks.pins(self.pos, self.tris, [np.array([1]), np.array([2])], *nothing, free)
        np.testing.assert_array_equal(picked, [0, 1])


@unittest.skipIf(np is None, "the r3d environment is not installed")
class ViewHoleTests(unittest.TestCase):
    def test_joined_sky_is_a_hole_only_past_the_reach(self):
        first_hole = leaks.REACH + 1
        source_sky = np.zeros((first_hole + 2, first_hole + 2), dtype=bool)
        source_sky[0, 0] = True
        sky = source_sky.copy()
        np.fill_diagonal(sky, True)
        expected = np.zeros_like(sky)
        np.fill_diagonal(expected[first_hole:, first_hole:], True)

        holes = leaks.view_holes(sky, source_sky)
        self.assertEqual(len(holes), 1)
        np.testing.assert_array_equal(holes[0], expected)

    def test_no_reach_counts_only_sky_separate_from_the_source_sky(self):
        first_hole = leaks.REACH + 1
        source_sky = np.zeros((first_hole + 2, first_hole + 2), dtype=bool)
        source_sky[0, 0] = True
        sky = source_sky.copy()
        np.fill_diagonal(sky, True)
        enclosed = np.zeros_like(sky)
        enclosed[-1, 0] = True
        sky |= enclosed

        holes = leaks.view_holes(sky, source_sky, reach=None)
        self.assertEqual(len(holes), 1)
        np.testing.assert_array_equal(holes[0], enclosed)

    def test_outline_movement_at_or_below_the_reach_is_allowed(self):
        source_sky = np.zeros((leaks.REACH + 1, 2), dtype=bool)
        source_sky[0] = True
        sky = source_sky.copy()
        sky[1:, 0] = True

        for reach in (leaks.REACH, leaks.REACH + 1):
            with self.subTest(reach=reach):
                self.assertEqual(leaks.view_holes(sky, source_sky, reach=reach), [])

    def test_outline_shrinking_inward_past_the_reach_leaves_a_hole(self):
        first_hole = leaks.REACH + 1
        source_sky = np.zeros((first_hole + 2, 2), dtype=bool)
        source_sky[0] = True
        sky = source_sky.copy()
        sky[:first_hole + 1] = True
        expected = np.zeros_like(sky)
        expected[first_hole] = True

        holes = leaks.view_holes(sky, source_sky)
        self.assertEqual(len(holes), 1)
        np.testing.assert_array_equal(holes[0], expected)

    def test_enclosed_pixel_is_a_hole_at_any_reach(self):
        source_sky = np.zeros((3, 3), dtype=bool)
        source_sky[0, 0] = True
        expected = np.zeros_like(source_sky)
        expected[-1, -1] = True
        sky = source_sky | expected

        for reach in (0, leaks.REACH):
            with self.subTest(reach=reach):
                holes = leaks.view_holes(sky, source_sky, reach=reach)
                self.assertEqual(len(holes), 1)
                np.testing.assert_array_equal(holes[0], expected)

    def test_sky_enclosed_by_wall_is_a_hole_and_sky_that_reaches_the_sources_sky_is_not(self):
        source_sky = np.zeros((6, 8), dtype=bool)
        source_sky[0] = True  # the source's own sky along the top
        sky = source_sky.copy()
        sky[1:3, 5] = True  # the outline moved: joined to the source's sky
        sky[4, 1:3] = True  # a hole in the wall
        holes = leaks.view_holes(sky, source_sky)
        self.assertEqual(len(holes), 1)
        self.assertEqual(sorted(zip(*np.nonzero(holes[0]))), [(4, 1), (4, 2)])

    def test_pixels_touching_at_a_corner_are_one_hole_and_apart_are_two(self):
        none = np.zeros((5, 5), dtype=bool)
        sky = none.copy()
        sky[1, 1] = sky[2, 2] = True
        self.assertEqual(len(leaks.view_holes(sky, none)), 1)
        sky[2, 2], sky[3, 3] = False, True
        self.assertEqual(len(leaks.view_holes(sky, none)), 2)

    def test_probe_holes_and_restore_views_use_the_requested_reach(self):
        narrow_reach = leaks.REACH - 1
        width, height = 3, leaks.REACH + 1
        source_sky = np.zeros((height, width), dtype=bool)
        source_sky[0] = True
        sky = source_sky.copy()
        sky[:, 1] = True
        source_row, rim_row = 0, 1
        source_seen = np.full(sky.size, source_row)
        fitted_seen = np.full(sky.size, rim_row)
        probes = leaks.LeakProbes.__new__(leaks.LeakProbes)
        probes.source_sky = [source_sky.ravel()]
        reference_depth = np.arange(sky.size)
        probes.reference_depth = [reference_depth]
        probes.query = mock.Mock()

        probes.views = [(width, height, 1.0, np.arange(1.0, 7.0))]
        source_hit = ~source_sky.ravel()
        probes.query.first_hits.side_effect = [
            (source_hit[found], None, source_seen[found])
            for found in ([(height - 1) * width + 1], slice(None))
        ]
        with mock.patch.object(leaks, "RayQuery") as ray_query:
            result = ray_query.return_value
            result.blocked.return_value = ~sky.ravel()
            result.first_hits.return_value = (~sky.ravel(), None, fitted_seen)
            self.assertEqual(probes.holes(None, None), [])
            found = probes.holes(None, None, reach=narrow_reach)
            self.assertEqual([rows.tolist() for rows in found], [[source_row]])
            self.assertEqual(list(probes.restore_views(result, 1, leaks.REACH)), [])
            (eye, _, _, depth, [(rim, seen)]), = probes.restore_views(result, 1, narrow_reach)
            np.testing.assert_array_equal(eye, probes.views[0][3][:3])
            np.testing.assert_array_equal(depth, reference_depth.reshape(height, width))
            np.testing.assert_array_equal(rim, [rim_row])
            np.testing.assert_array_equal(seen, [source_row])


@unittest.skipIf(np is None, "the r3d environment is not installed")
class SeeThroughCountTests(unittest.TestCase):
    def test_counts_farther_and_missing_hits_in_a_full_region(self):
        side = leaks.OPENING
        source = np.ones((side, side))
        fit = np.full_like(source, np.nextafter(leaks.BEHIND, np.inf))
        fit[0, 0] = np.inf
        self.assertEqual(leaks.see_through_count(source, fit), source.size)
        fit[:] = np.nextafter(leaks.BEHIND, 0)
        self.assertEqual(leaks.see_through_count(source, fit), 0)
        source[:] = np.inf
        fit[:] = np.inf
        self.assertEqual(leaks.see_through_count(source, fit), 0)

    def test_discards_a_one_pixel_sliver(self):
        side = leaks.OPENING
        source = np.ones((side, side))
        fit = source.copy()
        fit[:, 0] = np.inf
        self.assertEqual(leaks.see_through_count(source, fit), 0)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class LeakProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pos, cls.tris = arch()
        cls.probes = leaks.LeakProbes(cls.pos, cls.tris, *CAMERA)
        # What simplify() hands its passes: the fixture after the join step, and the probes over that.
        rgb = np.full((len(cls.pos), 3), 128.0)
        cls.joined = repair(cls.pos, rgb, cls.tris, np.zeros(len(cls.tris), dtype=int), seal_tolerance(POSITION_SCALE))

    def simplified(self, allocation, budget=BUDGET):
        rgb = np.full((len(self.pos), 3), 128.0)
        p, _, t, _ = simplify(self.pos, rgb, self.tris, np.zeros(len(self.tris), dtype=int), budget, colour_deviation=1.0,
                              seal_seams=True, position_scale=POSITION_SCALE, allocation=allocation)
        return p, t

    def test_the_source_shows_no_hole_and_a_missing_triangle_inside_the_wall_is_one(self):
        self.assertEqual(self.probes.holes(self.pos, self.tris), [])
        # The wall's strips run from the opening outwards; a triangle of the second ring has wall all round it.
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        holes = self.probes.holes(self.pos, np.delete(self.tris, inside, axis=0))
        self.assertGreater(len(holes), 0)
        self.assertTrue(all(set(seen) == {inside} for seen in holes))

    def test_rest_simplification_uses_probes_to_close_holes_within_the_budget(self):
        from r3d.geometry import bounds_diagonal

        owner = simplify_module.allocate
        cap = ARCH_ERROR_SHARE * bounds_diagonal(self.pos)
        allocation = owner.SharedError(cap, {"0": BUDGET})
        report = {}
        with mock.patch.object(owner, "allocate", return_value=allocation):
            plain = self.simplified(Allocation())
            p, t = self.simplified(Allocation(camera=CAMERA, report=report))
        unsealed = len(self.probes.holes(*plain))
        self.assertGreater(unsealed, 0, "the fixture does not leak without the probes")
        self.assertLess(len(self.probes.holes(p, t)), unsealed)
        self.assertGreater(report["passes"][0]["leak_locks"], 0)
        self.assertLessEqual(len(t), BUDGET)
        self.assertLessEqual(simplify_module.detail.surface_error(self.pos, self.tris, p, t), cap)

    def test_several_passes_share_one_query_per_leak_round(self):
        from r3d.geometry import bounds_diagonal

        owner = simplify_module.allocate
        extra = np.array([[0., 0, 0], [1, 0, 0], [0, 1, 0]])
        points = np.concatenate([self.pos, extra + [-500, 0, 0], extra + [-600, 0, 0]])
        tris = np.concatenate([self.tris, np.arange(len(self.pos), len(points)).reshape(-1, 3)])
        owners = np.repeat([0, 1, 2], [len(self.tris), 1, 1])
        cap = owner.FLOOR_SHARE * bounds_diagonal(self.pos)
        wall_budget = len(self.tris)
        budget = owner.SharedError(cap, {"0": wall_budget, "1": 1, "2": 1})
        report = {}
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        locked = []

        def collapse(piece, error, held, accepts=None, count=None):
            faces = piece.triangles
            labels = piece.labels
            if len(faces) == wall_budget:
                locked.extend(np.flatnonzero(held))
                if not np.any(held[faces[inside]]):
                    faces, labels = np.delete(faces, inside, axis=0), np.delete(labels, inside)
            return piece.points, faces, (piece.colours, labels)

        def run(camera):
            return simplify(points, np.full_like(points, 128), tris, owners, len(tris), colour_deviation=1.0,
                            seal_seams=True, position_scale=POSITION_SCALE,
                            allocation=Allocation(tri_o=owners, camera=camera, report=report))

        with (mock.patch.object(owner, "allocate", return_value=budget),
              mock.patch.object(owner, "sample_error", side_effect=lambda piece, error: error),
              mock.patch.object(simplify_module._Collapse, "run", autospec=True, side_effect=collapse)):
            plain, _, plain_tris, _ = run(None)
            rounds = 1
            with (mock.patch.object(leaks, "ROUNDS", rounds),
                  mock.patch.object(leaks, "RayQuery", wraps=leaks.RayQuery) as query):
                sealed, _, sealed_tris, _ = run(CAMERA)
        self.assertLessEqual(query.call_count - 1, 1 + rounds, "result query builds must be bounded by the round cap")
        self.assertGreater(len(self.probes.holes(plain, plain_tris)), 0)
        self.assertEqual(self.probes.holes(sealed, sealed_tris), [])
        self.assertGreater(report["passes"][0]["leak_locks"], 0)
        self.assertEqual([row["leak_locks"] for row in report["passes"][1:]], [0, 0])
        self.assertTrue(locked)

    def one_pass(self, budget, rows=None, *, camera=CAMERA):
        """(result triangles, the pass's leak record) of the fixture's triangles `rows`, all of them without any,
        as one probed pass."""
        pos, rgb, tris, labels = self.joined
        rows = np.arange(len(tris)) if rows is None else rows
        probes = leaks.LeakProbes(pos, tris, *camera)
        locks = np.zeros(len(pos), dtype=bool)

        def run(pins):
            mesh = simplify_module._run_pass(pos, rgb, tris[rows], labels[rows], budget, 1.0,
                                             REGULARIZE_LIGHT | PERMISSIVE, locks, pins=pins)
            return mesh, dict(output_triangles=len(mesh[2])), [mesh]

        selected = simplify_module._Pass(rows, locks, run, budget)
        passes = [selected]
        other = np.setdiff1d(np.arange(len(tris)), rows)
        if len(other):
            mesh = pos, rgb, tris[other], labels[other]
            passes.append(simplify_module._Pass(
                other, ~locks, lambda _: (mesh, dict(output_triangles=len(other)), [mesh]), len(other)))
        simplify_module._seal_passes(probes, passes)
        return selected.result[2], selected.row

    def test_changed_passes_reprobe_fewer_rays_with_full_round_results(self):
        pos, tris = self.pos, self.tris
        rgb = np.full_like(pos, 128.)
        labels = np.zeros(len(tris), dtype=int)
        wall = len(tris) // 2
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        missing = np.array([inside, inside + ARC_SEGMENTS // 8])
        offset = np.array([TARGETED_OFFSET, 0., 0.])
        eyes = pos[tris[missing]].mean(axis=1) + offset
        poses = [*[np.r_[eye, -offset] for eye in eyes], np.r_[eyes[0], offset]]
        with (mock.patch.object(leaks.probes, "region_poses", return_value=(poses, None)),
              mock.patch.object(leaks.probes, "PROBE_FACE", TARGETED_FACE),
              mock.patch.object(leaks.probes, "FACE_LENS", TARGETED_LENS)):
            probes = leaks.LeakProbes(pos, tris, *CAMERA)

        def seal(full):
            def run_wall(pins):
                faces = np.delete(tris[:wall], missing[len(pins):len(pins) + 1], axis=0)
                mesh = pos, rgb, faces, labels[:len(faces)]
                return mesh, dict(output_triangles=len(faces)), [mesh]

            locks = np.zeros(len(pos), dtype=bool)
            passes = [simplify_module._Pass(np.arange(wall), locks, run_wall, wall)]
            for rows in np.array_split(np.arange(wall, len(tris)), 2):
                mesh = pos, rgb, tris[rows], labels[rows]
                result = mesh, dict(output_triangles=len(rows)), [mesh]
                passes.append(simplify_module._Pass(rows, ~locks, lambda _, result=result: result, len(rows)))

            hole_rounds, traced = [], []
            holes = probes.holes
            blocked = leaks.RayQuery.blocked

            def record_blocked(query, origins, directions):
                traced[-1] += len(origins)
                return blocked(query, origins, directions)

            def record_holes(positions, faces, **kwargs):
                traced.append(0)
                found = holes(positions, faces, **({} if full else kwargs))
                hole_rounds.append([seen.tolist() for seen in found])
                return found

            with (mock.patch.object(probes, "holes", side_effect=record_holes),
                  mock.patch.object(leaks.RayQuery, "blocked", autospec=True, side_effect=record_blocked)):
                simplify_module._seal_passes(probes, passes)
            return passes, hole_rounds, traced

        full, full_holes, full_rays = seal(True)
        targeted, holes, rays = seal(False)
        self.assertEqual(full[0].rounds, 2, full_holes)
        self.assertEqual(holes, full_holes)
        for actual, expected in zip(targeted, full):
            self.assertEqual(actual.row, expected.row)
            np.testing.assert_array_equal(actual.pins, expected.pins)
            for array, reference in zip(actual.result, expected.result):
                np.testing.assert_array_equal(array, reference)
        self.assertEqual(rays[0], full_rays[0])
        self.assertTrue(all(used < total for used, total in zip(rays[1:], full_rays[1:])))

    def test_locks_stop_at_the_budget_and_the_holes_left_are_recorded(self):
        sheet = np.arange(len(self.tris) // 2, len(self.tris))
        t, record = self.one_pass(SHEET_ALONE_BUDGET, sheet)
        self.assertLessEqual(len(t), SHEET_ALONE_BUDGET)
        self.assertGreater(record["leak_holes"], 0, "the budget never stopped the locks: the fixture proves nothing")
        self.assertLess(record["leak_rounds"], leaks.ROUNDS)
        self.assertGreater(record["leak_locks"], 0, "locks that fit the budget were not taken")
        with mock.patch.object(leaks, "ROUNDS", 0):
            self.assertGreater(self.one_pass(SHEET_ALONE_BUDGET, sheet)[1]["leak_holes"], record["leak_holes"])

    def test_a_sealed_pass_records_its_rounds_and_locks(self):
        with opening_camera() as camera:
            _, record = self.one_pass(BUDGET, camera=camera)
        self.assertEqual(record["leak_holes"], 0)
        self.assertGreater(record["leak_rounds"], 0)
        self.assertGreater(record["leak_locks"], 0)

    def test_with_no_round_left_the_first_run_stands_and_its_holes_are_recorded(self):
        plain = self.simplified(Allocation())
        report = {}
        with mock.patch.object(leaks, "ROUNDS", 0):
            points, tris = self.simplified(Allocation(camera=CAMERA, report=report))
        record = report["passes"][0]
        np.testing.assert_array_equal(points, plain[0])
        np.testing.assert_array_equal(tris, plain[1])
        self.assertEqual((record["leak_rounds"], record["leak_locks"]), (0, 0))
        self.assertEqual(record["leak_holes"], len(leaks.LeakProbes(self.joined[0], self.joined[2], *CAMERA).holes(*plain)))


    def test_a_carved_mesh_stands_as_its_stand_in_for_the_rest(self):
        """The probes must use the carved sheet's stand-in while simplifying the wall."""
        owners = (np.arange(len(self.tris)) >= len(self.tris) // 2).astype(int)
        rgb = np.full((len(self.pos), 3), 128.0)
        rule = dict(seam="free", match=dict(object="sheet"))
        allocation = Allocation(tri_o=owners, object_names=("wall", "sheet"), material_names=("stone",), shapes=[],
                                meshes=(rule,), selection={1: rule}, camera=CAMERA)
        with mock.patch.object(leaks.LeakProbes, "holes", autospec=True, return_value=[]) as holes:
            rest_p, _, rest_t, _ = simplify(
                self.pos, rgb, self.tris, np.zeros(len(self.tris), dtype=int), len(self.tris), colour_deviation=1.0,
                seal_seams=True, position_scale=POSITION_SCALE, allocation=allocation)
        holes.assert_called_once()
        _, assembled_p, assembled_t = holes.call_args.args
        _, (sheet_p, _, sheet_t, _) = allocation.shapes[0]["copies"][0]
        self.assertEqual(len(assembled_t), len(rest_t) + len(sheet_t))
        np.testing.assert_array_equal(assembled_p[assembled_t[:len(sheet_t)]], sheet_p[sheet_t])
        np.testing.assert_array_equal(assembled_p[assembled_t[len(sheet_t):]], rest_p[rest_t])
        self.assertEqual(len(allocation.shapes), 1)

    def test_the_same_input_seals_to_the_same_mesh(self):
        first, second = self.simplified(Allocation(camera=CAMERA)), self.simplified(Allocation(camera=CAMERA))
        np.testing.assert_array_equal(first[0], second[0])
        np.testing.assert_array_equal(first[1], second[1])

    def test_an_unsealed_import_builds_no_probes_even_with_a_camera(self):
        rgb = np.full((len(self.pos), 3), 128.0)
        with mock.patch.object(leaks, "LeakProbes", side_effect=AssertionError("probes built")):
            simplify(self.pos, rgb, self.tris, np.zeros(len(self.tris), dtype=int), BUDGET, colour_deviation=1.0,
                     position_scale=POSITION_SCALE, allocation=Allocation(camera=CAMERA))
            self.simplified(Allocation())

    def test_a_face_turned_away_covers_nothing_unless_its_material_is_double_sided(self):
        materials = np.zeros(len(self.tris), dtype=int)
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        turned = self.tris.copy()
        turned[[inside, inside + 1]] = turned[[inside, inside + 1], ::-1]
        self.assertEqual(self.probes.holes(self.pos, turned), [], "both sides cover without fronts")
        faces = self.pos[self.tris[[inside, inside + 1]]]
        # Three times as large and a unit behind, so no slit shows beside it at a shallow angle.
        behind = faces * 3 - faces.mean(axis=(0, 1)) * 2 - [1.0, 0.0, 0.0]
        away = behind[:, ::-1]
        for double, cover, both, holed in (((), None, False, True), ((0,), None, False, False), ((), behind, False, False),
                                           ((), away, False, True), ((), away, True, False)):
            with self.subTest(double=double, cover=cover is not None, both=both, holed=holed):
                fronts = leaks.FrontFaces(double, cover, both)
                probes = leaks.LeakProbes(self.pos, self.tris, *CAMERA, fronts=fronts, materials=materials)
                self.assertEqual(probes.openings(self.pos, self.tris, 1.0, materials=materials), [])
                holes = probes.openings(self.pos, turned, 1.0, materials=materials)
                self.assertEqual(bool(holes), holed)
                self.assertLessEqual({row for seen in holes for row in seen}, {inside, inside + 1})

    def test_closing_openings_adds_triangles_and_takes_none_from_a_part(self):
        from r3d.geometry import bounds_diagonal

        owner = simplify_module.allocate
        budget = owner.SharedError(ARCH_ERROR_SHARE * bounds_diagonal(self.pos), {"0": BUDGET})
        rgb = np.full((len(self.pos), 3), 128.0)
        materials = np.zeros(len(self.tris), dtype=int)
        results = []
        with (mock.patch.object(owner, "allocate", return_value=budget), mock.patch.object(owner, "within", return_value=True),
              mock.patch.object(owner, "check"), mock.patch.object(leaks, "OPENING_PIXELS", 1)):
            for openings in (None, leaks.FrontFaces(())):
                report = {}
                p, _, t, m = simplify(self.pos, rgb, self.tris, materials, len(self.tris), colour_deviation=1.0,
                                      position_scale=POSITION_SCALE,
                                      allocation=Allocation(camera=CAMERA, openings=openings, report=report))
                results.append((len(leaks.LeakProbes(self.pos, self.tris, *CAMERA, fronts=leaks.FrontFaces(()),
                                                     materials=materials).openings(p, t, budget.error, materials=m)), len(t)))
        (open_before, count_before), (open_after, count_after) = results
        self.assertGreater(open_before, 0, "the fixture shows no opening without the repair")
        self.assertEqual(open_after, 0)
        self.assertGreater(count_after, count_before)
        self.assertGreater(report["passes"][0]["leak_locks"], 0)

    def test_a_sealed_import_looks_between_its_probes_only_at_what_the_device_draws(self):
        looked = []
        nearer = leaks.LeakProbes.nearer

        def record(probes, *mesh):
            looked.append(probes.fronts)
            return nearer(probes, *mesh)

        fronts = leaks.FrontFaces(())
        with mock.patch.object(leaks.LeakProbes, "nearer", record):
            self.simplified(Allocation(camera=CAMERA, openings=fronts), budget=2 * len(self.tris))
        self.assertEqual(looked, [fronts])

    # A region deep enough for a probe to see two missing triangles as a few pixels.
    DEEP = ((np.array([10.0, 5.0, -150.0]), np.array([1200.0, 250.0, 150.0])), CAMERA[1]) if np is not None else None

    def far_view(self, distance=650.0, floor=0.0, double=()):
        """(probes with one view, at two missing triangles from `distance`, the triangles without them, their rows). Eyes
        stand over a floor at that height."""
        corners = np.array([[0.0, floor, -400.0], [0.0, floor, 400.0], [1300.0, floor, 400.0], [1300.0, floor, -400.0]])
        self.tris = np.vstack([self.tris, np.array([[0, 1, 2], [0, 2, 3]]) + len(self.pos)])
        self.pos = np.vstack([self.pos, corners])
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        rows = [inside, inside + 1]
        eye = self.pos[self.tris[rows]].mean(axis=(0, 1)) + [distance, 0.0, 0.0]
        view = (leaks.probes.PROBE_FACE, leaks.probes.PROBE_FACE, leaks.probes.FACE_LENS, np.r_[eye, -1.0, 0.0, 0.0])
        probes = leaks.LeakProbes(self.pos, self.tris, *self.DEEP, fronts=leaks.FrontFaces(double),
                                  materials=np.zeros(len(self.tris), dtype=int), views=[view])
        return probes, np.delete(self.tris, rows, axis=0), rows

    def test_an_opening_the_probes_miss_is_judged_from_eyes_between_them(self):
        probes, holed, rows = self.far_view()
        materials = np.zeros(len(holed), dtype=int)
        self.assertEqual(probes.openings(self.pos, holed, 1.0, materials=materials), [])
        near = probes.nearer(self.pos, holed, materials)
        found = near.openings(self.pos, holed, 1.0, materials=materials)
        self.assertLessEqual(set(rows), {row for region in found for row in region})
        (lo, hi), _ = self.DEEP
        eyes = np.array([pose[:3] for *_, pose in near.views])
        self.assertTrue(np.all(eyes >= lo) and np.all(eyes <= hi))
        again = probes.nearer(self.pos, holed, materials)
        np.testing.assert_array_equal([pose for *_, pose in near.views], [pose for *_, pose in again.views])

    def test_a_result_without_openings_adds_no_views(self):
        probes, _, _ = self.far_view()
        self.assertIsNone(probes.nearer(self.pos, self.tris, np.zeros(len(self.tris), dtype=int)))

    def test_openings_in_leaves_or_far_above_every_floor_add_no_views(self):
        for scene in (dict(double=(0,)), dict(floor=-200.0)):
            with self.subTest(**scene):
                pos, tris = self.pos, self.tris
                probes, holed, _ = self.far_view(**scene)
                self.assertIsNone(probes.nearer(self.pos, holed, np.zeros(len(holed), dtype=int)))
                self.pos, self.tris = pos, tris

    def test_openings_that_show_sky_upwards_come_first(self):
        probes, holed, _ = self.far_view()
        rows = np.array([0] * 9 + [1] * 5 + [2] * 3 + [3] * 2)
        spots = np.repeat([[1.0, 1.0, 1.0], [1.0, 200.0, 1.0], [1.0, 200.0, 1.0], [1.0, 100.0, 1.0]], (9, 5, 3, 2), axis=0)
        probes.glancing = np.array([[100.0 + 10 * k, 20.0, 0.0] for k in range(4)])
        with mock.patch.object(probes, "_glimpses", return_value=(rows, spots, spots[:, 1] > 20.0)):
            views = probes.nearer(self.pos, holed, np.zeros(len(holed), dtype=int)).views
        np.testing.assert_allclose([(pose[0], (pose[:3] + pose[3:])[1]) for *_, pose in views],
                                   [(110.0, 200.0), (130.0, 100.0), (100.0, 1.0)])

    def test_the_views_added_for_openings_are_bounded(self):
        probes, holed, _ = self.far_view()
        with mock.patch.object(leaks, "NEAR_VIEWS", 2):
            self.assertEqual(len(probes.nearer(self.pos, holed, np.zeros(len(holed), dtype=int)).views), 2)

    def test_an_opening_the_probes_miss_is_closed_when_there_is_room_for_its_triangles(self):
        probes, holed, _ = self.far_view()
        labels, rgb = np.zeros(len(self.tris), dtype=int), np.full_like(self.pos, 128.0)

        def run(pins, added=0):
            faces = self.tris if len(pins) else holed
            mesh = self.pos, rgb, faces, labels[:len(faces)]
            return mesh, dict(output_triangles=len(faces)), [mesh]

        for room, fits, closed in ((1, True, False), (2, True, True), (2, False, False)):
            with self.subTest(room=room, fits=fits):
                locks = np.zeros(len(self.pos), dtype=bool)
                only = simplify_module._Pass(np.arange(len(self.tris)), locks, run, len(holed), grow=True)
                simplify_module._seal_passes(probes, [only], 1.0)
                self.assertEqual(len(only.result[2]), len(holed), "the probes see it themselves")
                simplify_module._seal_between(probes, [only], 1.0, np.array([room, room]), lambda: fits)
                self.assertEqual(len(only.result[2]), len(self.tris if closed else holed))

    def test_region_probes_find_the_same_holes_across_small_batches(self):
        inside = 2 * (ARC_SEGMENTS + ARC_SEGMENTS // 2)
        holed = self.pos, np.delete(self.tris, inside, axis=0)
        whole_batches = len(self.probes.holes(*holed))
        with mock.patch.object(leaks, "LAUNCH", SMALL_BATCH):
            probes = leaks.LeakProbes(self.pos, self.tris, *CAMERA)
            self.assertEqual(len(probes.holes(*holed)), whole_batches, "a batch edge lost a view")

    def test_a_region_left_out_falls_back_to_the_sources_bounds(self):
        probes = leaks.LeakProbes(self.pos, self.tris, None, CAMERA[1])
        self.assertGreater(len(probes.views), 0)
        eyes = np.array([pose[:3] for _, _, _, pose in probes.views])
        self.assertTrue(np.all(eyes >= self.pos.min(axis=0) - 1e-6) and np.all(eyes <= self.pos.max(axis=0) + 1e-6))


@unittest.skipIf(np is None, "the r3d environment is not installed")
class SealCameraTests(unittest.TestCase):
    def scene(self, camera=True):
        component = SimpleNamespace(near_z=CAMERA[1])
        return SimpleNamespace(region=CAMERA[0], camera=SimpleNamespace(components={"camera": component}) if camera else None)

    def test_no_scene_or_no_camera_gives_none(self):
        self.assertIsNone(seal_camera(None))
        self.assertIsNone(seal_camera(self.scene(camera=False)))

    def test_the_seal_uses_the_scenes_region_and_near_plane(self):
        self.assertEqual(seal_camera(self.scene()), CAMERA)


if __name__ == "__main__":
    unittest.main()

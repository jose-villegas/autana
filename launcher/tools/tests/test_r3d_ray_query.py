"""Checks the Mitsuba ray queries against a brute-force ray-triangle test on a random triangle soup, on the LLVM
variant the bake runs on, plus the edges: launch sizes, far coordinates, multi-hit stepping, hit filters, the variant
guard and the missing-runtime errors."""

import io
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d import mitsuba_reference, ray_query
    from r3d.ray_query import RayQuery
    from tests import soup
except ImportError:
    np = None

from tests.r3d_env import HAVE_MITSUBA, needs_llvm  # noqa: E402


def brute_force(positions, tris, origin, direction):
    """Every (distance, triangle) a ray crosses, nearest first, by the Moller-Trumbore test."""
    a, b, c = positions[tris[:, 0]], positions[tris[:, 1]], positions[tris[:, 2]]
    edge1, edge2 = b - a, c - a
    p = np.cross(direction, edge2)
    det = np.einsum("ij,ij->i", edge1, p)
    with np.errstate(divide="ignore", invalid="ignore"):
        inverse = 1.0 / det
        offset = origin - a
        u = np.einsum("ij,ij->i", offset, p) * inverse
        q = np.cross(offset, edge1)
        v = np.einsum("ij,j->i", q, direction) * inverse
        t = np.einsum("ij,ij->i", edge2, q) * inverse
    hit = (np.abs(det) > 1e-12) & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)
    order = np.argsort(t[hit])
    return list(zip(t[hit][order], np.flatnonzero(hit)[order]))


def all_hits(query, origins, directions):
    rounds = list(query.hit_rounds(origins, directions))
    if not rounds:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 3))
    return tuple(np.concatenate(values) for values in zip(*rounds))


def stack(count, gap, z0=0.0):
    """`count` parallel unit triangles `gap` apart along z, and the ray down their common axis."""
    corners = np.array([[-1.0, -1.0, 0.0], [2.0, -1.0, 0.0], [-1.0, 2.0, 0.0]])
    positions = np.concatenate([corners + [0.0, 0.0, z0 + index * gap] for index in range(count)])
    tris = np.arange(count * 3).reshape(count, 3)
    return positions, tris, np.array([[0.2, 0.2, z0 - 1.0]]), np.array([[0.0, 0.0, 1.0]])


class SoupFixture:
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(7)
        cls.positions = rng.uniform(-1.0, 1.0, (60, 3))
        tris = rng.integers(0, 60, (40, 3))
        distinct = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
        cls.tris = tris[distinct]
        cls.origins = rng.uniform(-1.5, 1.5, (200, 3))
        directions = rng.normal(size=(200, 3))
        cls.directions = directions / np.linalg.norm(directions, axis=1, keepdims=True)
        cls.crossings = [brute_force(cls.positions, cls.tris, o, d) for o, d in zip(cls.origins, cls.directions)]

    def setUp(self):
        self.query = RayQuery(self.positions, self.tris, variant=self.VARIANT)


class QueryChecks(SoupFixture):
    def test_first_hits_are_the_nearest_crossings(self):
        locations, rays, tris = self.query.first_hit(self.origins, self.directions)
        expected = [index for index, found in enumerate(self.crossings) if found]
        self.assertGreater(len(expected), 20)
        self.assertEqual(rays.tolist(), expected)
        self.assertEqual(tris.tolist(), [self.crossings[index][0][1] for index in expected])
        distance = np.linalg.norm(locations - self.origins[rays], axis=1)
        np.testing.assert_allclose(distance, [self.crossings[index][0][0] for index in expected], atol=1e-4)

    def test_blocked_rays_are_the_ones_that_cross_anything(self):
        np.testing.assert_array_equal(self.query.blocked(self.origins, self.directions),
                                      [bool(found) for found in self.crossings])

    def test_every_crossing_along_a_ray_is_reported_nearest_first(self):
        tris, rays, locations = all_hits(self.query, self.origins, self.directions)
        for ray, found in enumerate(self.crossings):
            self.assertEqual(tris[rays == ray].tolist(), [int(tri) for _, tri in found], f"ray {ray}")
            along = np.linalg.norm(locations[rays == ray] - self.origins[ray], axis=1)
            self.assertTrue((np.diff(along) > 0).all(), f"ray {ray} lists its hits out of order")

    def test_each_location_is_at_the_distance_of_its_triangle(self):
        tris, rays, locations = all_hits(self.query, self.origins, self.directions)
        for tri, ray, where in zip(tris, rays, locations):
            distance = dict((int(t), d) for d, t in self.crossings[ray])[int(tri)]
            self.assertAlmostEqual(np.linalg.norm(where - self.origins[ray]), distance, delta=2e-4)

    def test_batches_give_the_unbatched_answers(self):
        whole = (self.query.first_hits(self.origins, self.directions), self.query.blocked(self.origins, self.directions))
        for size in (7, 64, 200):
            with mock.patch.object(ray_query, "LAUNCH", size):
                hit, distance, tri = self.query.first_hits(self.origins, self.directions)
                blocked = self.query.blocked(self.origins, self.directions)
            np.testing.assert_array_equal(hit, whole[0][0])
            np.testing.assert_allclose(distance[hit], whole[0][1][hit], atol=1e-6)
            np.testing.assert_array_equal(tri[hit], whole[0][2][hit])
            np.testing.assert_array_equal(blocked, whole[1])

    def test_a_scaled_direction_reports_the_same_point(self):
        unit = self.query.first_hit(self.origins, self.directions)
        scaled = self.query.first_hit(self.origins, self.directions * 3.0)
        self.assertEqual(unit[1].tolist(), scaled[1].tolist())
        np.testing.assert_allclose(unit[0], scaled[0], atol=1e-4)

    def test_a_ray_that_misses_everything_returns_nothing(self):
        away, up = np.array([[0.0, 0.0, 10.0]]), np.array([[0.0, 0.0, 1.0]])
        locations, rays, tris = self.query.first_hit(away, up)
        self.assertEqual((len(locations), len(rays), len(tris)), (0, 0, 0))
        self.assertEqual(len(all_hits(self.query, away, up)[0]), 0)
        self.assertEqual(self.query.first_hits(away, up)[0].tolist(), [False])

    def test_no_rays_give_empty_answers(self):
        none = np.zeros((0, 3))
        self.assertEqual(len(self.query.first_hit(none, none)[1]), 0)
        self.assertEqual(len(self.query.blocked(none, none)), 0)
        self.assertEqual(len(all_hits(self.query, none, none)[0]), 0)

    def test_both_sides_of_a_triangle_are_hit(self):
        query = RayQuery(np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]), np.array([[0, 1, 2]]),
                         variant=self.VARIANT)
        for z, dz in ((1.0, -1.0), (-1.0, 1.0)):
            origin, direction = np.array([[0.2, 0.2, z]]), np.array([[0.0, 0.0, dz]])
            self.assertTrue(query.blocked(origin, direction)[0])
            locations, _, tris = query.first_hit(origin, direction)
            self.assertEqual((tris.tolist(), round(float(locations[0][2]), 6)), ([0], 0.0))

    def test_close_surfaces_are_both_reported_where_the_step_is_small(self):
        positions, tris, origin, direction = stack(3, 3e-3)
        found = all_hits(RayQuery(positions, tris, variant=self.VARIANT), origin, direction)[0]
        self.assertEqual(found.tolist(), [0, 1, 2])

    def test_close_surfaces_far_from_the_origin_are_reported_once_each(self):
        positions, tris, origin, direction = stack(3, 3e-3, z0=1400.0)
        found = all_hits(RayQuery(positions, tris, variant=self.VARIANT), origin, direction)[0]
        self.assertEqual(found.tolist(), [0, 1, 2])

    def test_a_ray_is_cut_off_after_the_most_hits_and_says_so(self):
        positions, tris, origin, direction = stack(ray_query.MAX_HITS + 5, 0.01)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as report:
            found = all_hits(RayQuery(positions, tris, variant=self.VARIANT), origin, direction)[0]
        self.assertEqual(found.tolist(), list(range(ray_query.MAX_HITS)))
        self.assertIn("cut off", report.getvalue())


    def test_hit_rounds_retire_rays_and_drop_misses_in_nearest_order(self):
        layers = 4
        positions, tris, origin, direction = stack(layers, 0.01)
        origins, directions = np.repeat(origin, 3, axis=0), np.repeat(direction, 3, axis=0)
        origins[2, 0] = 10.0
        active = np.ones(len(origins), bool)
        query = RayQuery(positions, tris, variant=self.VARIANT)
        with mock.patch.object(query, "first_hits", wraps=query.first_hits) as traced:
            rounds = query.hit_rounds(origins, directions, active)
            first = next(rounds)
            self.assertEqual(first[0].tolist(), [0, 0])
            self.assertEqual(first[1].tolist(), [0, 1])
            active[0] = False
            remaining = list(rounds)
        self.assertEqual([len(call.args[0]) for call in traced.call_args_list], [3] + [1] * layers)
        hits = [row for row in remaining if len(row[0])]
        self.assertEqual([tri.tolist() for tri, _, _ in hits], [[index] for index in range(1, layers)])
        self.assertEqual([ray.tolist() for _, ray, _ in hits], [[1]] * (layers - 1))
        locations = np.concatenate([first[2][1:], *(where for _, _, where in hits)])
        np.testing.assert_allclose(locations[:, 2], positions[tris[:, 0], 2], atol=1e-6)
        self.assertTrue((np.diff(locations[:, 2]) > 0).all())

    def test_hit_rounds_default_mask_equals_all_true(self):
        default = list(self.query.hit_rounds(self.origins, self.directions))
        explicit = list(self.query.hit_rounds(self.origins, self.directions, np.ones(len(self.origins), bool)))
        self.assertEqual(len(default), len(explicit))
        for actual, expected in zip(default, explicit):
            for values, want in zip(actual, expected):
                np.testing.assert_array_equal(values, want)

    def test_hit_rounds_cutoff_counts_only_rays_active_after_retirement(self):
        positions, tris, origin, direction = stack(ray_query.MAX_HITS + 5, 0.01)
        origins, directions = np.repeat(origin, 3, axis=0), np.repeat(direction, 3, axis=0)
        query = RayQuery(positions, tris, variant=self.VARIANT)
        active = np.ones(len(origins), bool)
        hit_counts = np.zeros(len(origins), np.int64)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as report:
            for index, (hit, ray, _) in enumerate(query.hit_rounds(origins, directions, active)):
                np.testing.assert_array_equal(hit, np.full(len(ray), index))
                hit_counts[ray] += 1
                active[0] = False
                if index + 1 == ray_query.MAX_HITS:
                    active[1] = False
        np.testing.assert_array_equal(hit_counts, [1, ray_query.MAX_HITS, ray_query.MAX_HITS])
        self.assertEqual(report.getvalue(),
                         f"ray query: 1 rays still crossing triangles after {ray_query.MAX_HITS} hits were cut off\n")


@needs_llvm
class LlvmQueryTests(QueryChecks, unittest.TestCase):
    VARIANT = "llvm_ad_rgb"

    def test_partial_overlap_clips_the_higher_face_without_opening_a_seam(self):
        x = np.float32(1)
        across = [np.nextafter(x, np.float32(0)), x, np.nextafter(x, np.float32(2))]
        for tilt in (0, 0.375):
            with self.subTest(tilt=tilt):
                xy = np.array([[-2, 0], [1, -3], [1, 3], [0, -1], [3, 0], [0, 1]])
                positions = np.column_stack((xy, 1 + tilt * xy[:, 1]))
                query = RayQuery(positions, [[0, 1, 2], [3, 4, 5]], variant=self.VARIANT)
                self.assertGreater(query.scene.shapes()[0].face_count(), 2)
                origins = [[u, v, 0] for v in np.linspace(-0.6, 0.6, 101) for u in across]
                hit, _, prim = query.first_hits(origins, [[0, 0, 1]] * len(origins))
                np.testing.assert_array_equal(hit, True)
                np.testing.assert_array_equal(prim[::3], 0)
                np.testing.assert_array_equal(prim[2::3], 1)

    def test_identical_twins_store_one_face(self):
        positions, tris, _, _ = stack(2, 0.0, z0=1.0)
        for twins in (tris, tris[[0, 0]]):
            with self.subTest(twins=twins.tolist()):
                query = RayQuery(positions, twins, variant=self.VARIANT)
                self.assertEqual(query.scene.shapes()[0].face_count(), 1)

    def test_two_lower_faces_cover_the_higher_face(self):
        positions = [[0, 0, 1], [2, 0, 1], [2, 2, 1], [0, 2, 1],
                     [0.25, 0.25, 1], [1.75, 0.5, 1], [0.5, 1.75, 1]]
        query = RayQuery(positions, [[0, 1, 2], [0, 2, 3], [4, 5, 6]], variant=self.VARIANT)
        self.assertEqual(query.scene.shapes()[0].face_count(), 2)
        hit, _, prim = query.first_hits([[1, 0.75, 0], [0.75, 1, 0]], [[0, 0, 1]] * 2)
        np.testing.assert_array_equal(hit, True)
        np.testing.assert_array_equal(prim, [0, 1])

    def test_coincident_hits_choose_the_lowest_id_and_its_plane(self):
        nearer = np.nextafter(np.float32(1), np.float32(0))
        positions, tris, origin, direction = stack(2, 0.0, z0=1.0)
        positions[tris[1], 0] += 0.25
        tris[1] = tris[1, ::-1]
        origin[0, 2], direction[0, 2] = 0.0, 1.5
        origins = np.vstack((origin, [-0.9, 0.2, 0], [1.0, 0.2, 0]))
        directions = np.repeat(direction, len(origins), axis=0)
        for order in (tris, tris[::-1]):
            for z in (np.float32(1), nearer):
                with self.subTest(order=order.tolist(), z=z):
                    positions[order[1], 2] = z
                    positions[order[0], 2] = 1.0
                    query = RayQuery(positions, order, variant=self.VARIANT)
                    hit, distance, tri = query.first_hits(origins, directions)
                    unshifted = int(order[0, 0] != 0)
                    expected = [0, unshifted, 1 - unshifted]
                    np.testing.assert_array_equal(hit, True)
                    np.testing.assert_array_equal(tri, expected)
                    reference = positions[order[expected, 0], 2] / directions[:, 2]
                    np.testing.assert_array_equal(distance, reference.astype(np.float32))

    def test_edge_adjacent_triangles_are_not_partners(self):
        positions = [[0, 0, 1], [1, 0, 1], [0, 1, 1], [1, 1, 1]]
        query = RayQuery(positions, [[0, 1, 2], [2, 1, 3]], variant=self.VARIANT)
        hit, _, tri = query.first_hits([[0.25, 0.25, 0], [0.75, 0.75, 0]], [[0, 0, 1]] * 2)
        np.testing.assert_array_equal(hit, True)
        np.testing.assert_array_equal(tri, [0, 1])
        self.assertIsNone(query.source_ids)

    def test_opaque_partner_blocks_when_the_nearer_triangle_is_transparent(self):
        from r3d.light import AlphaTest

        nearer = np.nextafter(np.float32(1), np.float32(0))
        positions, tris, origin, direction = stack(2, 0.0, z0=1.0)
        positions[tris[1], 2] = nearer
        texture = SimpleNamespace(levels=[np.zeros((1, 1, 4))])
        source = SimpleNamespace(uv=np.zeros((len(positions), 2)), textures=[None, texture])
        for order in (tris, tris[::-1]):
            opaque = int(order[0, 0] != 0)
            source.tri_v = source.tri_t = order
            source.tri_m = np.array([opaque, 1 - opaque])
            query = RayQuery(positions, order, variant=self.VARIANT, hit_filter=AlphaTest(source, 0.5))
            hit, distance, tri = query.first_hits(origin, direction)
            self.assertTrue(hit[0])
            self.assertTrue(query.blocked(origin, direction)[0])
            self.assertEqual((tri[0], distance[0]), (opaque, 1.0))

            query = RayQuery(positions, order, variant=self.VARIANT)
            found = query.device_hits(query.rays(origin, direction),
                                      passes=lambda prim, where, d, active: prim != opaque)
            self.assertTrue(found.valid[0])
            self.assertEqual((found.prim[0], found.t[0]), (opaque, 1.0))

    def test_canonical_hits_ignore_preliminary_distance_ulps(self):
        positions, tris, origin, direction = stack(2, 0.0, z0=1.0)
        query = RayQuery(positions, tris, variant=self.VARIANT)
        origins = np.vstack((origin, origin + [0.25, 0, 0.5]))
        directions = np.repeat(direction, len(origins), axis=0)
        reference = (1 - origins[:, 2]).astype(np.float32)
        for target in (-np.inf, np.inf):
            preliminary = mock.Mock(prim_index=query.mi.UInt32([0] * len(origins)),
                                    t=query.mi.Float(np.nextafter(reference, np.float32(target))))
            preliminary.is_valid.return_value = query.mi.Bool(True)
            with mock.patch.object(query, "scene") as scene:
                scene.ray_intersect_preliminary.return_value = preliminary
                hit, distance, tri = query.first_hits(origins, directions)
            np.testing.assert_array_equal(hit, True)
            np.testing.assert_array_equal(tri, 0)
            np.testing.assert_array_equal(distance, reference)

    def test_the_crossings_survive_far_from_the_origin(self):
        shift = np.array([1400.0, 0.0, 1400.0])
        positions, origins = [(a + shift).astype(np.float32).astype(np.float64) for a in (self.positions, self.origins)]
        far = RayQuery(positions, self.tris, variant=self.VARIANT)
        tris, rays, _ = all_hits(far, origins, self.directions)
        want = sorted((index, int(tri)) for index, (o, d) in enumerate(zip(origins, self.directions))
                      for _, tri in brute_force(positions, self.tris, o, d))
        got = set(zip(rays.tolist(), tris.tolist()))
        self.assertEqual(len(rays), len(got), "a triangle was reported twice")
        # float32 at 1400 resolves 1e-4: a hit on a triangle's very edge may fall either way.
        self.assertLessEqual(len(got ^ set(want)), 0.03 * len(want))

    def test_a_filter_is_stepped_past_on_the_device(self):
        """first_hits, blocked and hit_rounds look through the hits a filter rejects, however many lie in front of
        the solid one, and each filter keeps its own mask."""
        from r3d.light import AlphaTest

        positions, tris, origin, direction = stack(4, 1.0)
        source = SimpleNamespace(p=positions, tri_v=tris, uv=np.zeros((len(positions), 2)), tri_t=tris,
                                 tri_m=np.zeros(len(tris), np.int64), textures=[None])
        for hidden, first in (([True, False, False, False], 1), ([True, True, True, False], 3),
                              ([False, True, False, False], 0), ([True, True, True, True], None)):
            with self.subTest(hidden=hidden):
                query = RayQuery(positions, tris, variant=self.VARIANT, hit_filter=AlphaTest(source, None, hidden))
                hit, distance, tri = query.first_hits(origin, direction)
                self.assertEqual(bool(hit[0]), first is not None)
                self.assertEqual(bool(query.blocked(origin, direction)[0]), first is not None)
                if first is not None:
                    self.assertEqual((int(tri[0]), round(float(distance[0]), 4)), (first, first + 1.0))
                rounds = [int(found) for tris_found, _, _ in query.hit_rounds(origin, direction) for found in tris_found]
                self.assertEqual(rounds, [index for index, hide in enumerate(hidden) if not hide])


@needs_llvm
class RuntimeGuardTests(unittest.TestCase):
    def test_a_query_refuses_to_trace_after_the_variant_changed(self):
        mi = mitsuba_reference.import_mitsuba()
        positions, tris, origin, direction = stack(1, 1.0)
        query = RayQuery(positions, tris, variant="llvm_ad_rgb")
        try:
            mi.set_variant("llvm_ad_mono")
            for call in (query.blocked, query.first_hits, query.first_hit, lambda o, d: all_hits(query, o, d)):
                with self.assertRaisesRegex(RuntimeError, "llvm_ad_rgb"):
                    call(origin, direction)
        finally:
            mi.set_variant("llvm_ad_rgb")
        self.assertTrue(query.blocked(origin, direction)[0])

    def test_a_scalar_variant_is_refused(self):
        positions, tris, _, _ = stack(1, 1.0)
        with self.assertRaisesRegex(RuntimeError, "JIT variant"):
            RayQuery(positions, tris, variant="scalar_rgb")

    def test_the_llvm_variant_without_libllvm_names_what_is_missing(self):
        import drjit as dr

        positions, tris, _, _ = stack(1, 1.0)
        with mock.patch.object(dr, "has_backend", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "libLLVM"):
                RayQuery(positions, tris, variant="llvm_ad_rgb")

    def test_without_mitsuba_the_error_names_the_requirements(self):
        positions, tris, _, _ = stack(1, 1.0)
        with mock.patch.object(ray_query, "import_mitsuba", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "requirements.txt"):
                RayQuery(positions, tris)


@unittest.skipIf(not HAVE_MITSUBA, "needs Mitsuba")
class UntracedLlvmTests(unittest.TestCase):
    """Where LLVM does not trace (Windows, autana-dz1nq), nothing picks it: the ray query refuses it by name and the
    default variant passes over it."""

    def test_the_llvm_variant_is_refused_where_llvm_does_not_trace(self):
        positions, tris, _, _ = stack(1, 1.0)
        with mock.patch.object(ray_query, "LLVM_TRACES", False):
            with self.assertRaisesRegex(RuntimeError, "autana-dz1nq"):
                RayQuery(positions, tris, variant="llvm_ad_rgb")

    def test_the_default_variant_passes_over_llvm_where_it_does_not_trace(self):
        import drjit as dr

        mi = mitsuba_reference.import_mitsuba()
        tried = []
        with mock.patch.object(mitsuba_reference, "LLVM_TRACES", False),                 mock.patch.object(dr, "has_backend", return_value=True),                 mock.patch.object(mitsuba_reference, "traces_rays", side_effect=lambda m, v: tried.append(v)):
            self.assertEqual(mitsuba_reference.default_variant(mi), "scalar_rgb")
        self.assertNotIn("llvm_ad_rgb", tried)


@unittest.skipIf(np is None, "needs NumPy")
class BoxTests(unittest.TestCase):
    def test_every_face_of_a_box_points_away_from_its_centre_and_all_six_are_covered(self):
        box = soup.box((2.0, 4.0, 6.0))
        a, b, c = (box.vertices[box.faces[:, index]] for index in range(3))
        normal = np.cross(b - a, c - a)
        outward = (normal * (a - box.vertices.mean(axis=0))).sum(axis=1)
        self.assertTrue((outward > 0).all())
        axes = {(int(np.abs(n).argmax()), int(np.sign(n[np.abs(n).argmax()]))) for n in normal}
        self.assertEqual(len(axes), 6)
        self.assertEqual(len(box.faces), 12)


if __name__ == "__main__":
    unittest.main()

"""Checks the bounced light of the bake (r3d/path_bake.py) against a wall whose answer is known, and its settings: the
albedo boost, colour, the sky, one- and two-sided surfaces, chunks of points, groups of points and determinism, and
that the scene's indirect intensity scales the bounce where `light()` sums it."""

import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d import mitsuba_reference, ray_query
    from r3d.geometry import corner_normals
    from r3d.light import bounced_light, light, rows, tangent_frame, vectors
    from r3d.mitsuba_reference import ALBEDO_CEILING, boosted_albedo
    from r3d.path_bake import PathLight
    from r3d.import_settings import LIGHT_MODES, LIGHT_MODE_BAKED
    from tests import soup
    from tests.soup import SUN, Open, corridor, path_light
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402

SKY = {"type": "sky", "mode": LIGHT_MODE_BAKED, "color": [1.0, 1.0, 1.0], "intensity": 1.5, "rays": 16}


def floor_only():
    source = corridor()
    keep = source.tri_m == 0
    source.tri_v, source.tri_t, source.tri_m = source.tri_v[keep], source.tri_t[keep], source.tri_m[keep]
    source.corner_normals = corner_normals(source.p, source.tri_v)
    return source


def bounce_at(path, xs, ray_offset=0.01):
    return path.bounce(*soup.floor_points(xs), ray_offset)


def bounce_at_the_wall_foot(**kwargs):
    return bounce_at(path_light(**kwargs), [0.5])[0]


@needs_llvm
class BounceTests(unittest.TestCase):
    def test_llvm_sampling_frame_uses_precise_math(self):
        import drjit as dr

        mi = llvm()
        rng = np.random.default_rng(42)
        normals = vectors(mi.Vector3f, rng.normal(size=(1024, 3)))
        with dr.scoped_set_flag(dr.JitFlag.FastMath, False):
            expected = tangent_frame(normals)
        with dr.scoped_set_flag(dr.JitFlag.FastMath, True):
            actual = tangent_frame(normals)
        for a, b in zip(actual, expected):
            np.testing.assert_array_equal(np.array(a), np.array(b))

    def test_llvm_bounced_light_selects_hits_through_ray_query(self):
        path = path_light()

        def native_sample(*args):
            self.fail("the native path sampler selected the geometry")

        path.integrator = SimpleNamespace(sample=native_sample)
        self.assertGreater(bounce_at(path, [0.5])[0, 0], 0.1)

    def test_llvm_bounce_samples_with_precise_math(self):
        import drjit as dr

        path = path_light(rays=4)
        sampled = []

        def sample(ray, sampler):
            sampled.append(dr.flag(dr.JitFlag.FastMath))
            return path.mi.Color3f(0)

        path._trace_llvm = sample
        with dr.scoped_set_flag(dr.JitFlag.FastMath, True):
            bounce_at(path, [0.5])
            path._radiance(np.array([[0.5, 0.1, 0.0]]), np.array([[0.0, 1.0, 0.0]]), 0)
        self.assertEqual(sampled, [False, False])

    def test_the_same_scene_gives_the_same_bytes(self):
        self.assertEqual(bounce_at_the_wall_foot(bounces=2).tobytes(), bounce_at_the_wall_foot(bounces=2).tobytes())

    def test_a_floor_beside_a_sunlit_wall_gets_half_the_walls_radiance(self):
        # The wall covers half of the floor point's cosine-weighted hemisphere, and sends back its albedo times the
        # sun's irradiance over pi: intensity * cos(angle to the wall normal) = 2 * 0.6 / |(0.6, 1, 0)|.
        cos_wall = 0.6 / np.linalg.norm([0.6, 1.0, 0.0])
        np.testing.assert_allclose(bounce_at_the_wall_foot(), [0.5 * 0.5 * 2.0 * cos_wall] * 3, rtol=0.08)

    def test_surface_bounce_omits_realtime_and_preserves_baked_bytes(self):
        baseline = bounce_at_the_wall_foot()
        for mode in LIGHT_MODES:
            got = bounce_at_the_wall_foot(lights=[dict(SUN, mode=mode)])
            expected = baseline if mode == LIGHT_MODE_BAKED else np.zeros_like(baseline)
            self.assertEqual(got.tobytes(), expected.tobytes())

    def test_a_plane_alone_bounces_nothing(self):
        np.testing.assert_array_equal(bounce_at_the_wall_foot(source=floor_only()), [0.0, 0.0, 0.0])

    def test_a_coloured_wall_tints_the_bounce_per_channel(self):
        kd = (0.9, 0.5, 0.15)
        got = bounce_at_the_wall_foot(source=corridor(wall_kd=kd))
        wall_albedo = np.array(kd) ** 2.2
        np.testing.assert_allclose(got / got.sum(), wall_albedo / wall_albedo.sum(), rtol=0.08)
        self.assertGreater(got[0], got[1])
        self.assertGreater(got[1], got[2])

    def test_the_albedo_boost_multiplies_the_reflectance_and_holds_it_below_one(self):
        low, high = bounce_at_the_wall_foot(source=corridor(0.2)), bounce_at_the_wall_foot(source=corridor(0.2), boost=2.0)
        np.testing.assert_allclose(high, low * 2.0, rtol=1e-5)
        capped = bounce_at_the_wall_foot(source=corridor(0.8), boost=2.0)
        np.testing.assert_allclose(capped, bounce_at_the_wall_foot(source=corridor(0.8)) * ALBEDO_CEILING / 0.8, rtol=1e-5)
        self.assertLess(ALBEDO_CEILING, 1.0)
        self.assertEqual(boosted_albedo(np.array([0.5, 0.2, 0.995]), 3.0).tolist(), [ALBEDO_CEILING, 0.6000000000000001, 0.995])

    def test_a_boost_of_one_changes_no_byte(self):
        albedo = np.array([[0.0, 0.3, 0.995], [0.5, 1.0, 0.02]])
        self.assertEqual(boosted_albedo(albedo, 1.0).tobytes(), albedo.tobytes())

    def test_a_wall_seen_from_behind_gives_no_light_unless_it_is_double_sided(self):
        np.testing.assert_array_equal(bounce_at_the_wall_foot(source=corridor(wall_faces_floor=False)), [0.0, 0.0, 0.0])

    def test_a_double_sided_wall_bounces_as_much_from_behind_as_from_the_front(self):
        front = bounce_at_the_wall_foot(source=corridor(), double={"wall"})
        behind = bounce_at_the_wall_foot(source=corridor(wall_faces_floor=False), double={"wall"})
        np.testing.assert_allclose(behind, front, rtol=0.05)
        self.assertGreater(front[0], 0.0)

    def test_the_sky_adds_to_the_bounce_through_the_walls_own_view_of_it_and_a_plane_alone_still_bounces_nothing(self):
        np.testing.assert_array_equal(bounce_at_the_wall_foot(source=floor_only(), lights=[SKY]), [0.0, 0.0, 0.0])
        got = bounce_at_the_wall_foot(lights=[SKY])
        # The wall sends back at most its albedo times the sky's radiance over half the floor point's hemisphere.
        self.assertGreater(got[0], 0.0)
        self.assertLess(got[0], 0.5 * 0.5 * 1.5)

    def test_more_bounces_add_light(self):
        one, two = bounce_at_the_wall_foot(bounces=1), bounce_at_the_wall_foot(bounces=2)
        self.assertGreater(two[0], one[0])

    def test_ambient_is_left_to_the_bake(self):
        ambient = {"type": "ambient", "mode": LIGHT_MODE_BAKED, "color": [1.0, 1.0, 1.0], "intensity": 1.0}
        np.testing.assert_array_equal(bounce_at_the_wall_foot(lights=[ambient]), [0.0, 0.0, 0.0])

    def test_points_split_over_many_chunks_each_get_their_own_answer(self):
        xs = [0.5, 2.0, 8.0, 30.0, 90.0]
        path = path_light(rays=32)
        alone = np.array([bounce_at(path, [x])[0] for x in xs])
        self.assertGreater(alone[0, 0], alone[-1, 0] * 1.1, "the points must differ for the test to mean anything")
        original = ray_query.LAUNCH
        ray_query.LAUNCH = 2 * 32
        try:
            split = bounce_at(path, xs)
        finally:
            ray_query.LAUNCH = original
        np.testing.assert_allclose(split, alone, rtol=1e-6)

    def test_copies_at_one_position_share_one_gather(self):
        path = path_light(rays=32)
        points = np.array([[0.5, 0.0, 0.0], [0.5, 0.0, 0.0], [100.0, 0.0, 0.0]])
        normals = np.array([[0.0, 1.0, 0.0], [-0.6, 0.8, 0.0], [0.0, 1.0, 0.0]])
        got = device_bounced(path, points, normals, np.array([0, 0, 1]))
        self.assertEqual(got[0].tolist(), got[1].tolist())
        mean = np.array([[-0.3, 0.9, 0.0]]) / np.linalg.norm([-0.3, 0.9, 0.0])
        np.testing.assert_allclose(got[0], path.bounce(points[:1], mean, 0.01)[0], rtol=1e-12)


def device_bounced(bounce, points, normals, groups):
    """bounced_light on NumPy points and normals, as NumPy rows."""
    mi = bounce.mi
    got = bounced_light(bounce, vectors(mi.Point3f, points), vectors(mi.Vector3f, normals), 0.01, groups)
    return rows(got, len(points))


def llvm():
    mi = mitsuba_reference.import_mitsuba()
    mi.set_variant("llvm_ad_rgb")
    return mi


class RoofOverhead:
    """Ray queries without a mesh: a roof over the points blocks every ray that heads up."""

    def __init__(self):
        self.mi = llvm()

    def device_blocked(self, ray, active=True):
        return ray.d.y > 0


class SideBounce:
    """Bounced light that depends on the side asked for: `up` for normals facing +y, `down` for -y."""

    def __init__(self, up=(0.0, 0.0, 0.0), down=(0.0, 0.0, 0.0)):
        self.up, self.down, self.calls, self.mi = np.array(up), np.array(down), [], llvm()

    def device_bounce(self, points, normals, ray_offset, side, frame):
        import drjit as dr

        normals = rows(normals, dr.width(normals))
        self.calls.append(normals)
        return vectors(self.mi.Color3f, np.where(normals[:, 1:2] > 0, self.up, self.down))


SUN_UP = soup.sun([0.0, 1.0, 0.0], [1.0, 1.0, 1.0], 1.0)


def lit(points, normals, double, intersector, lights, **kwargs):
    return light(np.array(points, float), np.array(normals, float), np.array(double), intersector, lights, 0.01, **kwargs)


@needs_llvm
class LightPlumbingTests(unittest.TestCase):
    """What `light()` hands to the bounce and which side it keeps, with fake rays and bounce."""

    UP, DOWN = [0.0, 1.0, 0.0], [0.0, -1.0, 0.0]

    def test_the_indirect_intensity_scales_the_bounce_and_nothing_else(self):
        for intensity in (0.0, 0.5, 3.0):
            got = lit([[0, 0, 0]], [self.UP], [False], Open(), [SUN_UP], bounce=SideBounce(up=(1, 1, 1)),
                      bounce_intensity=intensity)
            np.testing.assert_allclose(got, [[1.0 + intensity] * 3])

    def test_a_double_sided_point_in_shade_takes_the_side_with_more_light_and_a_one_sided_one_keeps_its_own(self):
        both = lit([[0, 0, 0]], [self.UP], [True], RoofOverhead(), [SUN_UP], bounce=SideBounce(down=(0.5, 0.5, 0.5)))
        np.testing.assert_allclose(both, [[0.5] * 3])
        one = lit([[0, 0, 0]], [self.UP], [False], RoofOverhead(), [SUN_UP], bounce=SideBounce(down=(0.5, 0.5, 0.5)))
        np.testing.assert_allclose(one, [[0.0] * 3])

    def test_a_double_sided_card_in_the_sun_keeps_its_sunlit_side(self):
        got = lit([[0, 0, 0]], [self.DOWN], [True], Open(), [SUN_UP], bounce=SideBounce(down=(0.25, 0.25, 0.25)))
        np.testing.assert_allclose(got, [[1.0] * 3])

    def test_in_a_mixed_batch_each_row_keeps_its_own_rule(self):
        got = lit([[0, 0, 0]] * 3, [self.UP] * 3, [False, True, False], RoofOverhead(), [SUN_UP],
                  bounce=SideBounce(down=(0.5, 0.5, 0.5)))
        np.testing.assert_allclose(got, [[0.0] * 3, [0.5] * 3, [0.0] * 3])

    def test_a_mixed_batch_with_groups_does_not_trip_over_the_subset(self):
        got = lit([[0, 0, 0]] * 4, [self.UP] * 4, [True, True, True, False], RoofOverhead(), [SUN_UP],
                  bounce=SideBounce(down=(0.5, 0.5, 0.5)), bounce_groups=np.array([0, 1, 1, 2]))
        np.testing.assert_allclose(got, [[0.5] * 3, [0.5] * 3, [0.5] * 3, [0.0] * 3])

    def test_groups_with_gaps_in_their_ids_gather_once_each(self):
        bounce = SideBounce(up=(1, 1, 1))
        got = device_bounced(bounce, np.zeros((4, 3)), np.tile(self.UP, (4, 1)), np.array([7, 7, 3, 9]))
        self.assertEqual(len(bounce.calls[0]), 3)
        np.testing.assert_allclose(got, np.ones((4, 3)))

    def test_a_tie_keeps_the_sun_facing_side_and_a_brighter_side_is_kept_whole(self):
        tie = lit([[0, 0, 0]], [self.UP], [True], Open(), [], bounce=SideBounce(up=(0.5, 0, 0), down=(0, 0.25, 0.25)))
        np.testing.assert_allclose(tie, [[0.5, 0.0, 0.0]])
        brighter = lit([[0, 0, 0]], [self.UP], [True], Open(), [], bounce=SideBounce(up=(0.5, 0, 0), down=(0.1, 0.5, 0.5)))
        np.testing.assert_allclose(brighter, [[0.1, 0.5, 0.5]])

    def test_only_double_sided_points_cost_a_second_gather_on_the_opposite_normal(self):
        single = SideBounce(up=(1, 1, 1))
        lit([[0, 0, 0]], [self.UP], [False], Open(), [SUN_UP], bounce=single)
        self.assertEqual(len(single.calls), 1)
        double = SideBounce(up=(1, 1, 1))
        lit([[0, 0, 0]], [self.UP], [True], Open(), [SUN_UP], bounce=double)
        self.assertEqual(len(double.calls), 2)
        np.testing.assert_allclose(double.calls[1], -double.calls[0])

    def test_a_double_sided_point_facing_away_from_the_sun_is_first_gathered_on_its_sun_facing_side(self):
        for double, want in ((True, self.UP), (False, self.DOWN)):
            recorder = SideBounce()
            lit([[0, 0, 0]], [self.DOWN], [double], Open(), [SUN_UP], bounce=recorder)
            self.assertEqual(recorder.calls[0].tolist(), [want])


@needs_llvm
class VariantTests(unittest.TestCase):
    def test_a_path_light_traces_on_the_variant_it_is_given_whatever_the_bake_variant(self):
        source = corridor()
        path = PathLight(source, [SUN], set(), SimpleNamespace(bounces=1, rays=256), 1.0, "llvm_ad_rgb")
        self.assertEqual(path.mi.variant(), "llvm_ad_rgb")
        np.testing.assert_allclose(bounce_at(path, [0.5])[0], bounce_at_the_wall_foot(), rtol=1e-4)

    def test_colour_and_point_order_survive_the_device_output(self):
        kd = (0.9, 0.5, 0.15)
        path = path_light(source=corridor(wall_kd=kd), rays=32)
        xs = [0.5, 8.0, 90.0]
        alone = np.array([bounce_at(path, [x])[0] for x in xs])
        wall_albedo = np.array(kd) ** 2.2
        np.testing.assert_allclose(alone[0] / alone[0].sum(), wall_albedo / wall_albedo.sum(), rtol=0.08)


if __name__ == "__main__":
    unittest.main()

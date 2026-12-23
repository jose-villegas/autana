"""Which flat faces are pictures, what they show and the outline they leave the mesh as."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import face_normals  # noqa: E402
from r3d.obj import Texture  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.source import pictures  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

FOCAL = 100.0
DEPTH = 100.0  # a drawn pixel is one unit
SIDE = 256
FULL = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


def picture_texture(alpha=1.0, low=0.05, high=0.8):
    """Dark, with a bright top left quarter."""
    rgba = np.full((SIDE, SIDE, 4), low)
    rgba[:SIDE // 2, :SIDE // 2, :3] = high
    rgba[..., 3] = 1.0
    rgba[SIDE // 4:SIDE * 3 // 4, SIDE // 4:SIDE * 3 // 4, 3] = alpha
    levels = [rgba]
    while len(levels[-1]) > 1:
        half = len(levels[-1]) // 2
        levels.append(levels[-1].reshape(half, 2, half, 2, 4).mean(axis=(1, 3)))
    return Texture.from_levels(levels)


class Scene:
    """Polygons gathered into a source; material 0 is plain, 1 the picture."""

    def __init__(self, texture=None):
        self.p, self.uv, self.v, self.t, self.m, self.o = [], [], [], [], [], []
        self.texture = texture or picture_texture()

    def fan(self, points, uv, owner, material):
        base = len(self.p)
        self.p += [tuple(q) for q in points]
        self.uv += [tuple(q) for q in uv]
        for k in range(1, len(points) - 1):
            self.v.append((base, base + k, base + k + 1))
            self.m.append(material)
            self.o.append(owner)
        return self

    def sign(self, width=60.0, height=40.0, *, depth=6.0, owner=0, material=1, at=(0.0, 0.0, 0.0), uv=FULL):
        """A box whose +z side shows the texture, 0,0 at its lower left."""
        x, y, z = at
        lo, hi = np.array([x, y, z - depth]), np.array([x + width, y + height, z])
        corner = [np.where([i & 1, i >> 1 & 1, i >> 2 & 1], hi, lo) for i in range(8)]
        self.fan([corner[i] for i in (4, 5, 7, 6)], uv, owner, material)
        for side in ((1, 0, 2, 3), (0, 4, 6, 2), (5, 1, 3, 7), (6, 7, 3, 2), (0, 1, 5, 4)):
            self.fan([corner[i] for i in side], FULL, owner, 0)
        return self

    def source(self):
        v = np.array(self.v)
        return SimpleNamespace(p=np.array(self.p), uv=np.array(self.uv), tri_v=v, tri_t=v, tri_m=np.array(self.m),
                               tri_o=np.array(self.o), names=["plain", "print"], materials={},
                               textures=[None, self.texture], colors=None,
                               object_names=[f"object_{i}" for i in range(max(self.o) + 1)])

    def found(self, depth=DEPTH):
        return pictures.find_pictures(self.source(), lambda points, normals: np.full(len(points), depth), FOCAL)


def reasons(report):
    return [(row["status"], row["reason"]) for row in report]


class PictureRuleTests(unittest.TestCase):
    def test_a_sign_face_becomes_its_rectangle_and_the_box_stays(self):
        scene = Scene().sign()
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "")])
        self.assertEqual(picture.rows.tolist(), [0, 1])
        self.assertEqual(len(picture.faces), 2)
        np.testing.assert_allclose(sorted(picture.points.tolist()), [[0, 0, 0], [0, 40, 0], [60, 0, 0], [60, 40, 0]],
                                   atol=1e-9)
        normal, area = face_normals(picture.points, picture.faces)
        np.testing.assert_allclose(normal, [[0, 0, 1]] * 2, atol=1e-9)
        self.assertAlmostEqual(area.sum(), 2400)

    def test_the_tile_shows_the_face_upright(self):
        (picture,), _ = Scene().sign().found()
        height, width = picture.tile.shape[:2]
        self.assertGreater(width, height)
        # The texture wraps at its own edge, so the outermost texels hold some of the other side.
        np.testing.assert_allclose(picture.tile[2:height // 2 - 1, 2:width // 2 - 1], 0.8, atol=1e-6)
        np.testing.assert_allclose(picture.tile[height // 2 + 1:-2], 0.05, atol=1e-6)
        np.testing.assert_allclose(picture.corner, [0, 40, 0], atol=1e-9)
        across = {tuple(np.rint(p)): tuple(np.round(a, 9)) for p, a in zip(picture.points, picture.across())}
        self.assertEqual(across, {(0, 0, 0): (0, 1), (60, 0, 0): (1, 1), (60, 40, 0): (1, 0), (0, 40, 0): (0, 0)})

    def test_an_object_under_a_pixel_deep_goes_onto_its_picture_whole(self):
        scene = Scene().sign(depth=0.8)
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "whole object")])
        self.assertEqual(len(picture.rows), len(scene.v))
        self.assertEqual(len(picture.faces), 2)

    def test_a_flat_object_in_two_parts_gives_only_the_face(self):
        scene = Scene().sign(depth=0.8)
        scene.fan([(100, 0, 0), (110, 0, 0), (110, 10, 0), (100, 10, 0)], FULL, 0, 0)
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "")])
        self.assertEqual(picture.rows.tolist(), [0, 1])

    @needs_llvm
    def test_the_nearest_view_is_the_nearest_that_sees_the_front(self):
        source = Scene().sign(at=(-30, -20, 0)).sign(200, 200, depth=1, owner=1, at=(-100, -100, 50)).source()
        views = [np.array([0, 0, z, 0, 0, np.sign(-z)], dtype=float) for z in (40, 45, 20 + 50, -30)]
        nearest = pictures.nearest_seen(RayQuery(source.p, source.tri_v), views, 1.0)
        points, normals = np.array([[0.0, 0, 0]] * 2), np.array([[0.0, 0, 1], [0, 1, 0]])
        np.testing.assert_allclose(nearest(points, normals), [40, np.inf], atol=1e-4)
        np.testing.assert_allclose(pictures.nearest_seen(RayQuery(source.p, source.tri_v), views[2:], 1.0)(
            points, normals), np.inf)

    def test_what_keeps_a_face_out(self):
        wall = Scene().sign(400.0, 300.0, material=0).sign(60.0, 40.0, at=(0, 0, 0.0))
        wall.o = [0] * len(wall.o)
        bent = Scene().fan([(0, 0, 0), (30, 0, 2), (30, 40, 2), (0, 40, 0)], FULL, 0, 1)
        bent.fan([(30, 0, 2), (60, 0, 0), (60, 40, 0), (30, 40, 2)], FULL, 0, 1)
        window = Scene().sign(30.0, 60.0)
        window.fan([(170, 0, 0), (170, 60, 0), (170, 60, -6), (170, 0, -6)], FULL, 0, 0)
        window.fan([(0, 200, 0), (6, 200, 0), (6, 200, -6), (0, 200, -6)], FULL, 0, 0)
        cases = {
            "repeats": Scene().sign(uv=((0, 0), (3, 0), (3, 1), (0, 1))).found(),
            "cut out": Scene(picture_texture(alpha=0.0)).sign().found(),
            "contrast": Scene(picture_texture(low=0.5, high=0.55)).sign().found(),
            "unseen": Scene().sign().found(depth=np.inf),
            "small": Scene().sign().found(depth=20 * DEPTH),
            "not flat": bent.found(),
            "no board": Scene().sign(20.0, 90.0, depth=14.0).found(),
            "a part": window.found(),
        }
        for reason, (found, report) in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(found, [])
                self.assertEqual(reasons(report), [("kept", reason)])
        self.assertEqual(wall.found(), ([], []), "a small part of its object is no picture of it")

    def test_both_sides_of_a_sign_are_pictures_of_their_own_triangles(self):
        scene = Scene().sign(depth=0.8)
        scene.m[2:4] = [1, 1]
        found, report = scene.found()
        self.assertEqual(sorted(reasons(report)), [("picture", ""), ("picture", "whole object")])
        rows = np.concatenate([picture.rows for picture in found])
        self.assertEqual(len(rows), len(np.unique(rows)))
        self.assertEqual(len(rows), len(scene.v))
        front, back = (picture.axes[2] for picture in found)
        np.testing.assert_allclose(front, -back, atol=1e-9)


class SharedTileTests(unittest.TestCase):
    def tiles(self, second):
        """The tiles of a sign seen near and one seen from three times as far, the second made by `second`."""
        scene = second(Scene().sign(), dict(owner=1, at=(500.0, 0.0, 0.0)))
        found, _ = pictures.find_pictures(
            scene.source(), lambda points, normals: np.where(points[:, 0] < 400, DEPTH, 3 * DEPTH), FOCAL)
        self.assertEqual(len(found), 2)
        return [picture.tile for picture in found]

    def test_a_far_copy_shows_the_near_ones_tile(self):
        near, far = self.tiles(lambda scene, at: scene.sign(**at))
        np.testing.assert_array_equal(near, far)
        np.testing.assert_array_equal(near, Scene().sign().found()[0][0].tile)

    def test_other_pictures_keep_their_own(self):
        others = {"another part": dict(uv=((0, 0), (0.9, 0), (0.9, 1), (0, 1))),
                  "mirrored": dict(uv=((1, 0), (0, 0), (0, 1), (1, 1))),
                  "another shape": dict(width=90.0)}
        for label, options in others.items():
            with self.subTest(label):
                near, far = self.tiles(lambda scene, at: scene.sign(**at, **options))
                self.assertNotEqual(near.shape, far.shape)


class OutlineTests(unittest.TestCase):
    def polygon(self, points):
        points = np.array(points, dtype=float)
        uv = points / 64
        scene = Scene(picture_texture()).fan([(*q, 0.0) for q in points], uv, 0, 1)
        (picture,), _ = scene.found()
        return points, picture

    def assert_covers(self, points, picture, spare):
        normal, area = face_normals(picture.points, picture.faces)
        self.assertTrue((normal[:, 2] > 0).all())
        self.assertTrue((area > 0).all())
        x, y = points.T
        want = 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
        self.assertAlmostEqual(area.sum(), want, delta=spare)

    def test_a_triangle_keeps_its_own_corners(self):
        points, picture = self.polygon([(0, 0), (60, 0), (20, 50)])
        self.assertEqual(len(picture.faces), 1)
        np.testing.assert_allclose(sorted(map(tuple, picture.points[:, :2])), sorted(map(tuple, points)), atol=1e-6)

    def test_a_disc_takes_few_triangles_within_half_a_pixel(self):
        turn = np.linspace(0, 2 * np.pi, 64, endpoint=False)
        points, picture = self.polygon(np.column_stack([32 + 30 * np.cos(turn), 32 + 30 * np.sin(turn)]))
        self.assertLessEqual(len(picture.faces), 20)
        off = np.abs(np.linalg.norm(picture.points[:, :2] - 32, axis=1) - 30)
        self.assertLess(off.max(), 0.5)
        self.assert_covers(points, picture, spare=2 * np.pi * 30 * 0.5)

    def test_a_notched_outline_is_filled_without_overlap(self):
        corner = np.array([(0, 0), (60, 0), (60, 20), (30, 20), (30, 50), (0, 50)], dtype=float)
        scene = Scene().fan([(*q, 0.0) for q in corner[[0, 1, 2, 3]]], corner[[0, 1, 2, 3]] / 64, 0, 1)
        scene.fan([(*q, 0.0) for q in corner[[0, 3, 4, 5]]], corner[[0, 3, 4, 5]] / 64, 0, 1)
        (picture,), _ = scene.found()
        self.assertEqual(len(picture.faces), 4)
        self.assert_covers(corner, picture, spare=1e-6)

    def test_no_triangle_spans_a_gap(self):
        corner = np.array([(0, 0), (60, 0), (60, 50), (40, 50), (40, 10), (20, 10), (20, 50), (0, 50)], dtype=float)
        scene = Scene()
        for quad in ((0, 1, 4, 5), (0, 5, 6, 7), (1, 2, 3, 4)):
            scene.fan([(*q, 0.0) for q in corner[list(quad)]], corner[list(quad)] / 64, 0, 1)
        (picture,), _ = scene.found()
        self.assert_covers(corner, picture, spare=1e-6)

    def test_a_hole_is_refused(self):
        ring = Scene()
        inner, outer = np.array(FULL) * 20 + 20, np.array(FULL) * 60
        for k in range(4):
            quad = np.array([outer[k], outer[(k + 1) % 4], inner[(k + 1) % 4], inner[k]])
            ring.fan([(*q, 0.0) for q in quad], quad / 64, 0, 1)
        found, report = ring.found()
        self.assertEqual((found, reasons(report)), ([], [("kept", "has a hole")]))


if __name__ == "__main__":
    unittest.main()

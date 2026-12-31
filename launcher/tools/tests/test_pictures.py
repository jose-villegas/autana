"""Which flat faces are pictures, what they show and the outline they leave the mesh as."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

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

    def frame(self, inner, outer, *, front=1.0, back=-6.0, sides=4, flare=0.0):
        """A frame around a face: its front between the rectangles `inner` and `outer` (left, bottom, right, top) at
        height `front`, `sides` of the four, then the walls inside and outside it, down almost to the face and to
        `back`, there `flare` wider."""
        def ring(box, z):
            left, bottom, right, top = box
            return [(left, bottom, z), (right, bottom, z), (right, top, z), (left, top, z)]
        near, far, face, rear = ring(inner, front), ring(outer, front), ring(inner, 0.2), ring(
            np.add(outer, (-flare, -flare, flare, flare)), back)
        turns = [(k, (k + 1) % 4) for k in range(sides)]
        for a, b in turns:
            self.fan([far[a], far[b], near[b], near[a]], FULL, 0, 0)
        for a, b in turns:
            self.fan([near[a], near[b], face[b], face[a]], FULL, 0, 0)
        for a, b in turns:
            self.fan([rear[a], rear[b], far[b], far[a]], FULL, 0, 0)
        return self

    def source(self):
        v = np.array(self.v)
        return SimpleNamespace(p=np.array(self.p), uv=np.array(self.uv), tri_v=v, tri_t=v, tri_m=np.array(self.m),
                               tri_o=np.array(self.o), names=["plain", "print"], materials={},
                               textures=[None, self.texture], colors=None, double_sided=(),
                               object_names=[f"object_{i}" for i in range(max(self.o) + 1)])

    def found(self, depth=DEPTH, *, behind=False, held=None, tolerance=np.inf):
        """The finder's answer to views in front of the signs, and `behind` them too. They see no edge by default."""
        return pictures.find_pictures(self.source(), lambda points, normals: np.where(
            behind | (normals[:, 2] > -0.5), depth, np.inf), FOCAL, tolerance, held)


def reasons(report):
    return [(row["status"], row["reason"]) for row in report]


class PictureRuleTests(unittest.TestCase):
    def test_a_sign_becomes_its_front_rectangle_box_and_all(self):
        scene = Scene().sign()
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "flat board")])
        self.assertEqual((picture.rows.tolist(), report[0]["thickness"]), (list(range(12)), 6.0))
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

    def test_a_flat_object_in_two_parts_gives_only_the_board(self):
        scene = Scene().sign(depth=0.8)
        scene.fan([(100, 0, 0), (110, 0, 0), (110, 10, 0), (100, 10, 0)], FULL, 0, 0)
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "flat board")])
        self.assertEqual(picture.rows.tolist(), list(range(12)))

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
            "one colour": Scene(picture_texture(low=0.5, high=0.55)).sign().found(),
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
        found, report = scene.found(behind=True)
        self.assertEqual(reasons(report), [("picture", "flat board")] * 2)
        rows = np.concatenate([picture.rows for picture in found])
        self.assertEqual(len(rows), len(np.unique(rows)))
        self.assertEqual(len(rows), len(scene.v))
        front, back = (picture.axes[2] for picture in found)
        np.testing.assert_allclose(front, -back, atol=1e-9)


class BoardTests(unittest.TestCase):
    """The signs here are 60 x 40 x 6 with 12 triangles; a frame adds 8 for its front, its inner and its outer walls."""
    INNER, OUTER = (0, 0, 60, 40), (-4, -4, 64, 44)

    def framed(self, back=False, **frame):
        """A sign whose back, when `back`, is a picture in a frame too."""
        scene = Scene().sign().frame(self.INNER, self.OUTER, **frame)
        if back:
            scene.m[2:4] = [1, 1]
            mirror = Scene().frame(self.INNER, self.OUTER, **frame)
            half = len(mirror.p) // 3
            base = len(scene.p)
            scene.p += [(x, y, -6.0 - z) for x, y, z in mirror.p[:2 * half]]
            scene.uv += mirror.uv[:2 * half]
            scene.v += [tuple(base + k for k in row[::-1]) for row in mirror.v[:len(mirror.v) * 2 // 3]]
            scene.m += [0] * (len(mirror.v) * 2 // 3)
            scene.o += [0] * (len(mirror.v) * 2 // 3)
        return scene

    def test_a_framed_plate_leaves_whole_on_its_front(self):
        scene = self.framed()
        # An arm off its side stays.
        scene.fan([(64, 10, -2), (90, 10, -2), (90, 14, -2), (64, 14, -2)], FULL, 0, 0)
        (picture,), report = scene.found()
        self.assertEqual(reasons(report), [("picture", "flat board")])
        self.assertEqual(report[0]["thickness"], 7.0)
        self.assertEqual(sorted(picture.rows.tolist()), list(range(12 + 24)))
        np.testing.assert_allclose(sorted(picture.points.tolist()),
                                   [[-4, -4, 1], [-4, 44, 1], [64, -4, 1], [64, 44, 1]], atol=1e-9)
        np.testing.assert_allclose(picture.corner, [-4, 44, 1], atol=1e-9)
        self.assertEqual(picture.lift, 0)
        # The frame is plain white, the face dark below its bright quarter.
        np.testing.assert_allclose(picture.tile[:, 0], 1.0, atol=1e-6)
        height, width = picture.tile.shape[:2]
        np.testing.assert_allclose(picture.tile[height * 3 // 4, width // 2], 0.05, atol=1e-6)

    def test_a_board_with_two_faces_is_one_plane_half_way_through(self):
        scene = self.framed(back=True)
        found, report = scene.found(behind=True)
        self.assertEqual(reasons(report), [("picture", "flat board")] * 2)
        rows = np.concatenate([picture.rows for picture in found])
        self.assertEqual(sorted(rows.tolist()), list(range(len(scene.v))))
        for picture in found:
            np.testing.assert_allclose(picture.points[:, 2], -3, atol=1e-9)
            self.assertAlmostEqual(picture.lift, 4)
            normal, area = face_normals(picture.points, picture.faces)
            np.testing.assert_allclose(normal, np.tile(picture.axes[2], (len(normal), 1)), atol=1e-9)
            self.assertAlmostEqual(area.sum(), 68 * 48)
            np.testing.assert_allclose(sorted({*np.round(picture.across().ravel(), 9)}), [0, 1], atol=1e-9)
        np.testing.assert_allclose(found[0].axes[2], -found[1].axes[2], atol=1e-9)

    def test_a_lone_sides_seen_back_is_printed_as_it_looks(self):
        scene = self.framed()
        found, report = scene.found(behind=True)
        self.assertEqual(reasons(report), [("picture", "flat board"), ("picture", "back of a flat board")])
        front, back = found
        np.testing.assert_allclose(front.points[:, 2], -2.5, atol=1e-9)
        np.testing.assert_allclose(back.points[:, 2], -2.5, atol=1e-9)
        self.assertEqual((front.lift, back.lift), (3.5, 3.5))
        np.testing.assert_allclose(back.tile, 1.0, atol=1e-6, err_msg="the plain back")
        rows = np.concatenate([front.rows, back.rows])
        self.assertEqual(sorted(rows.tolist()), list(range(len(scene.v))))

    def test_a_slit_around_the_face_is_closed(self):
        (picture,), report = Scene().sign().frame((-3, -3, 63, 43), (-10, -10, 70, 50)).found()
        self.assertEqual(reasons(report), [("picture", "flat board")])
        self.assertEqual(len(picture.faces), 2)
        self.assertTrue((picture.tile.min(axis=2) > 0.04).all(), "no black slit")

    def test_what_does_not_close_around_the_face_stays(self):
        (picture,), report = self.framed(sides=3).found()
        self.assertEqual(reasons(report), [("picture", "flat board")])
        np.testing.assert_allclose(picture.size, [60, 40])

    def test_a_flared_rim_leaves_whole(self):
        (picture,), _ = self.framed(flare=3.0).found()
        self.assertEqual(sorted(picture.rows.tolist()), list(range(36)))
        np.testing.assert_allclose(picture.size, [74, 54])

    def test_an_arm_over_the_edge_stays_whole(self):
        scene = self.framed()
        for x in (40, 62):  # one part of two rectangles, the first within the outline
            scene.fan([(x, 10, -2), (x + 22, 10, -2), (x + 22, 14, -2), (x, 14, -2)], FULL, 0, 0)
        scene.fan([(20, 10, -2), (30, 10, -2), (30, 14, -2), (20, 14, -2)], FULL, 0, 0)
        (picture,), _ = scene.found()
        self.assertEqual(sorted(picture.rows.tolist()), [*range(36), 40, 41])
        np.testing.assert_allclose(picture.size, [68, 48])

    def arm(self, left, *, depth=(-2, -2)):
        """The board with a strip from x = `left` to 90, at `depth` there and at its far end."""
        near, far = depth
        return self.framed().fan([(left, 10, near), (90, 10, far), (90, 14, far), (left, 14, near)], FULL, 0, 0)

    def test_an_arm_is_carried_to_the_board(self):
        for label, left, shift in (("behind the plane", 62, (0, 0, 2.75)), ("short of the outline", 64.2, (-0.2, 0, 2.75))):
            with self.subTest(label):
                scene = self.arm(left)
                (picture,), _ = scene.found()
                (end,) = picture.ends
                self.assertEqual(end.rows.tolist(), [36, 37])
                self.assertEqual({scene.p[v][0] for v in end.vertices}, {left})
                np.testing.assert_allclose(end.shift, shift, atol=0.05)

    def test_an_arm_through_the_plane_stays_where_it_is(self):
        scene = self.arm(62)
        scene.fan([(62, 10, -2), (62, 14, -2), (62, 14, 3), (62, 10, 3)], FULL, 0, 0)
        (picture,), _ = scene.found()
        np.testing.assert_allclose([end.shift for end in picture.ends], [(0, 0, 0)], atol=1e-9)

    def test_a_small_arm_is_held_whole(self):
        for label, pieces, held in (("small", 2, [36, 37, 38, 39, 40, 41]), ("large", pictures.ARM_TRIANGLES, [36, 37])):
            with self.subTest(label):
                scene = self.arm(62)
                for k in range(pieces):  # the arm goes on past its first strip
                    x = 90 + 5 * k
                    scene.fan([(x, 10, -2), (x + 5, 10, -2), (x + 5, 14, -2), (x, 14, -2)], FULL, 0, 0)
                (picture,), _ = scene.found()
                (end,) = picture.ends
                self.assertEqual(end.rows.tolist(), held)
                self.assertEqual({scene.p[v][0] for v in end.vertices}, {62})

    def test_what_does_not_touch_the_board_is_free(self):
        (picture,), _ = self.arm(70).found()
        self.assertEqual(picture.ends, ())

    def test_a_seen_edge_keeps_the_sides_on_their_own_planes(self):
        for tolerance, kind in ((7.1, "flat board"), (6.9, "solid board")):
            (front, back), report = self.framed().found(behind=True, tolerance=tolerance)
            self.assertEqual(reasons(report), [("picture", kind), ("picture", f"back of a {kind}")])
        self.assertEqual((front.points[:, 2].tolist(), back.points[:, 2].tolist()), ([1] * 4, [-6] * 4))
        self.assertEqual((front.printed, back.printed, len(front.rim), front.lift), (True, True, 4, 0))
        self.assertEqual([row["outline"] for row in report], [10, 2])
        np.testing.assert_allclose(sorted({*np.round(front.across().ravel(), 9)}), [0, 1], atol=1e-9)
        corners = np.concatenate([part.points[part.faces] for picture in (front, back) for part in picture.parts()])
        volume = np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum() / 6
        self.assertAlmostEqual(volume, np.prod(np.ptp(corners.reshape(-1, 3), axis=0)), places=6, msg="closed, outwards")
        for part in front.rim:
            self.assertFalse(part.printed)
            np.testing.assert_allclose(part.tile.ravel(), 1.0)
            np.testing.assert_allclose(face_normals(part.points, part.faces)[0], [part.axes[2]] * 2, atol=1e-9)

    def test_an_arm_stops_short_of_the_side_it_stands_on(self):
        for z, shift in ((-2, 0), (1.3, -0.05), (-6.3, 0.05)):
            with self.subTest(z):
                found, _ = self.arm(64, depth=(z, z)).found(behind=True, tolerance=1)
                (end,) = found[0].ends
                self.assertAlmostEqual(end.shift[2], shift)

    def test_a_board_a_unit_holds_keeps_its_form(self):
        (picture,), report = self.framed().found(held=np.arange(36) == 12)
        self.assertEqual(reasons(report), [("picture", "no flat board: in a unit")])
        self.assertEqual(picture.rows.tolist(), [0, 1])
        np.testing.assert_allclose(picture.size, [60, 40])

    def prints(self, width=60, gap=20, turn=0.0, back=False):
        """A plain box 40 high and 2 deep with two prints `width` wide and `gap` apart off its front, the right one
        leaning by `turn`, and one off its back when `back`."""
        scene = Scene().sign(2.0 * width + gap, 40.0, depth=2.0, material=0)
        for left, lean in ((0, 0.0), (width + gap, turn)):
            right, off = left + width, 0.2 + width * np.sin(np.radians(lean))
            scene.fan([(left, 0, 0.2), (right, 0, off), (right, 40, off), (left, 40, 0.2)], FULL, 0, 1)
        if back:
            scene.fan([(width, 0, -2.2), (0, 0, -2.2), (0, 40, -2.2), (width, 40, -2.2)], FULL, 0, 1)
        return scene

    def assert_owned_once(self, found, count):
        rows = np.concatenate([picture.rows for picture in found])
        self.assertEqual(sorted(rows.tolist()), list(range(count)))

    def test_two_prints_on_one_board_are_one_picture(self):
        scene = self.prints()
        found, report = scene.found()
        self.assert_owned_once(found, len(scene.v))
        self.assertEqual(reasons(report), [("picture", "flat board"), ("picture", "on another's board")])
        self.assertEqual(sum(row["triangles"] for row in report), len(scene.v))
        (picture,) = found
        np.testing.assert_allclose(picture.size, [140, 40])
        height, width = picture.tile.shape[:2]
        for left in (0, 80):  # each print's bright quarter, then its dark one
            row, column = height // 4, int((left + 15) / 140 * width)
            np.testing.assert_allclose(picture.tile[row, column], 0.8, atol=1e-6)
            np.testing.assert_allclose(picture.tile[row, column + int(30 / 140 * width)], 0.05, atol=1e-6)

    def test_two_prints_and_a_back_are_two_pictures(self):
        scene = self.prints(back=True)
        found, report = scene.found(behind=True)
        self.assertEqual(len(found), 2)
        self.assert_owned_once(found, len(scene.v))
        self.assertEqual(sorted(row["reason"] for row in report), ["flat board"] * 2 + ["on another's board"])

    def test_two_prints_that_face_apart_keep_their_faces(self):
        scene = self.prints(width=40, gap=8, turn=11.0)
        found, report = scene.found()
        self.assertEqual(reasons(report), [("picture", "no flat board: faces apart")] * 2)
        self.assertEqual(sorted(picture.rows.tolist() for picture in found), [[12, 13], [14, 15]])

    def test_two_boards_of_one_object_each_keep_their_back(self):
        scene = Scene()
        for left in (0.0, 80.0):
            scene.sign(at=(left, 0, 0))
            scene.m[-10:-8] = [1, 1]
        found, report = scene.found(behind=True)
        self.assertEqual(len(found), 4)
        self.assert_owned_once(found, len(scene.v))
        self.assertEqual(reasons(report), [("picture", "flat board")] * 4)

    def test_a_plain_back_takes_a_coarser_tile(self):
        front, back = self.framed().found(behind=True)[0]
        self.assertLess(back.tile.size, front.tile.size / 2)

    def test_a_board_is_a_picture_where_one_colour_would_lose_its_border(self):
        for wall, count in (((1.0, 1.0, 1.0), 1), ((0.25, 0.25, 0.25), 0)):
            with self.subTest(wall):
                scene = Scene(picture_texture(low=0.05, high=0.06)).sign().frame(self.INNER, self.OUTER)
                source = scene.source()
                source.materials = {name: dict(values, Kd=wall) if name == "plain" else values
                                    for name, values in {"plain": {}, "print": {}, **source.materials}.items()}
                found, report = pictures.find_pictures(source, lambda points, normals: np.where(
                    normals[:, 2] > -0.5, DEPTH, np.inf), FOCAL, np.inf)
                self.assertEqual((len(found), report[0]["reason"]), (count, "flat board" if count else "one colour"))

    def test_a_seam_does_not_raise_what_the_mesh_would_take(self):
        source = self.framed().source()
        rows = np.arange(len(source.tri_v))
        first, weld = np.unique(source.p, axis=0, return_index=True, return_inverse=True)[1:]
        whole = SimpleNamespace(p=source.p[first], tri_v=weld.reshape(-1)[source.tri_v])
        counts = [pictures._simplified_count(src, rows) for src in (source, whole)]
        self.assertEqual(*counts)
        self.assertLess(counts[0], len(rows))

    def test_a_board_with_an_edge_of_two_materials_stays_geometry(self):
        for walls, expected in ((1, ("kept", "mixed edge")), (0, ("picture", "solid board"))):
            with self.subTest(walls):
                scene = self.framed()
                source = scene.source()
                normals = face_normals(source.p, source.tri_v)[0]
                source.names, source.textures = [*source.names, "wall"], [*source.textures, None]
                source.tri_m[np.flatnonzero(normals[:, 0] > 0.5)[:walls]] = 2
                _, report = pictures.find_pictures(source, lambda points, normals: np.where(
                    normals[:, 2] > -0.5, DEPTH, np.inf), FOCAL, 1.0)
                self.assertEqual(reasons(report), [expected])
    def test_a_board_dearer_than_its_mesh_stays_geometry(self):
        for mesh, count, reason in ((10, 1, ("picture", "solid board")), (9, 1, ("picture", "flat board")),
                                    (1, 0, ("kept", "more triangles"))):
            with self.subTest(mesh), mock.patch.object(pictures, "_simplified_count", return_value=mesh):
                found, report = self.framed().found(tolerance=1.0)
                self.assertEqual((len(found), reasons(report)), (count, [reason]))


class SharedTileTests(unittest.TestCase):
    def tiles(self, second):
        """The tiles of a sign seen near and one seen from three times as far, the second made by `second`."""
        scene = second(Scene().sign(), dict(owner=1, at=(500.0, 0.0, 0.0)))
        found, _ = pictures.find_pictures(
            scene.source(), lambda points, normals: np.where(
                normals[:, 2] < -0.5, np.inf, np.where(points[:, 0] < 400, DEPTH, 3 * DEPTH)), FOCAL, np.inf)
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

"""Which plain boards leave the mesh as their own shape, and what that shape is."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import face_normals  # noqa: E402
from r3d.source import boards, pictures  # noqa: E402
from tests.test_pictures import DEPTH, FOCAL, Scene, picture_texture  # noqa: E402

CROSS = [(20, 0), (40, 0), (40, 20), (60, 20), (60, 40), (40, 40), (40, 60), (20, 60), (20, 40), (0, 40), (0, 20), (20, 20)]


def board(outline, depth=6.0, steps=4):
    """A plain extruded `outline`, its edge cut into `steps` strips so that there is something to save."""
    scene = Scene(picture_texture(low=0.5, high=0.55))
    corners = np.array(outline, dtype=float)
    uv = corners / corners.max()
    faces = pictures.ear_clipped(corners)
    for z, turn in ((0.0, 1), (-depth, -1)):
        for face in faces[:, ::turn]:
            scene.fan([(*corners[k], z) for k in face], uv[face], 0, 1)
    for a, b in zip(corners, np.roll(corners, -1, axis=0)):
        for z in np.linspace(0, -depth, steps + 1)[:-1]:
            low = z - depth / steps
            scene.fan([(*a, z), (*a, low), (*b, low), (*b, z)], ((0, 0),) * 4, 0, 0)
    return scene


def found(scene, depth=DEPTH, *, behind=True, taken=(), walled=(), tolerance=2.0, spent=len):
    source, plain = scene.source(), []

    def nearest(points, normals):
        return np.where(behind | (normals[:, 2] > -0.5), depth, np.inf)

    signs, report = pictures.find_pictures(source, nearest, FOCAL, None, plain)
    held, wall = (np.isin(np.arange(len(source.tri_v)), rows) for rows in (taken, walled))
    return signs, boards.find_boards(source, plain, nearest, FOCAL, tolerance, held, wall, spent), report


def reasons(report):
    return [(row["status"], row["reason"]) for row in report]


class BoardTests(unittest.TestCase):
    def test_a_plain_cross_keeps_its_exact_shape(self):
        scene = board(CROSS)
        signs, (cross,), report = found(scene)
        self.assertEqual(signs, [])
        self.assertEqual(reasons(report), [("picture", "plain board"), ("picture", "on another's board")])
        self.assertEqual((len(cross.faces), report[0]["outline"], report[0]["thickness"]), (44, 44, 6.0))
        self.assertEqual(cross.rows.tolist(), list(range(len(scene.v))))
        corners = {tuple(np.round(p, 6)) for p in cross.points}
        self.assertEqual(corners, {(x, y, z) for x, y in CROSS for z in (0, -6)})
        normals, area = face_normals(cross.points, cross.faces)
        # A closed shape, turned outwards: its volume by the divergence theorem.
        volume = (np.einsum("ij,ij->i", cross.points[cross.faces[:, 0]], normals) * area).sum() / 3
        self.assertAlmostEqual(volume, 2000 * 6, places=6)
        self.assertEqual(set(cross.materials[:20].tolist()), {1})
        self.assertEqual(set(cross.materials[20:].tolist()), {0})
        np.testing.assert_allclose(cross.albedo[20:], 1.0)
        self.assertTrue((cross.albedo[:20] < 0.6).all())

    def test_light_falls_on_the_edge_from_outside(self):
        _, (cross,), _ = found(board(CROSS))
        normals, _ = face_normals(cross.points, cross.faces)
        off = np.einsum("tij,tj->ti", (cross.front - cross.points)[cross.faces], normals)
        np.testing.assert_allclose(off[:20], 0, atol=1e-9)
        np.testing.assert_allclose(off[20:], 2, atol=1e-9)

    def test_an_edge_no_view_sees_leaves_a_flat_cross(self):
        for label, behind, plane, count in (("both sides seen", True, -3, 20), ("one side seen", False, 0, 10)):
            with self.subTest(label):
                _, (cross,), report = found(board(CROSS), 6 * DEPTH, behind=behind, tolerance=1.0)
                self.assertEqual(report[0]["reason"], "plain flat board")
                self.assertEqual(len(cross.faces), count)
                np.testing.assert_allclose(cross.points[:, 2], plane, atol=1e-9)
                np.testing.assert_allclose(np.unique(cross.front[:, 2]), [-6, 0] if behind else [0], atol=1e-9)

    def test_an_unseen_back_is_left_open(self):
        _, (cross,), _ = found(board(CROSS), behind=False)
        self.assertEqual(len(cross.faces), 10 + 24)

    def test_a_plain_rectangle_stays_geometry(self):
        _, boards_, report = found(board([(0, 0), (60, 0), (60, 40), (0, 40)]))
        self.assertEqual((boards_, set(reasons(report))), ([], {("kept", "contrast")}))

    def test_a_board_that_costs_more_than_simplified_stays_geometry(self):
        for count, taken in ((44, 1), (43, 0)):
            _, boards_, report = found(board(CROSS), spent=lambda rows, count=count: count)
            self.assertEqual(len(boards_), taken)
        self.assertEqual(set(reasons(report)), {("kept", "contrast")})

    def test_its_colour_is_the_one_that_covers_most_of_it(self):
        dark, light = np.full(3, 0.01), np.full(3, 0.6)
        colours = np.array([light, dark, dark, light])
        np.testing.assert_allclose(boards._main_colour(colours, np.array([1.0, 2.0, 2.0, 1.0])), dark)
        np.testing.assert_allclose(boards._main_colour(colours, np.array([3.0, 1.0, 1.0, 3.0])), light)

    def test_what_something_else_has_stays_with_it(self):
        self.assertEqual(found(board(CROSS), taken=[25])[1], [])

    def test_a_board_takes_its_edge_from_a_wall_but_no_face(self):
        scene = board(CROSS)
        for label, walled, count in (("a strip of its edge", [25], 1), ("a face", [3], 0)):
            with self.subTest(label):
                boards_ = found(scene, walled=walled)[1]
                self.assertEqual([len(cross.rows) for cross in boards_], [len(scene.v)] * count)

    def test_a_board_with_a_hole_stays_geometry(self):
        scene = Scene(picture_texture(low=0.5, high=0.55)).frame((15, 15, 45, 45), (0, 0, 60, 60), front=0.0)
        scene.m = [1] * len(scene.m)
        self.assertEqual(found(scene)[1], [])

    def test_an_arm_meets_the_board(self):
        scene = board(CROSS)
        count = len(scene.v)
        for label, z, shift in (("within its depth", -3, 0), ("on its front", 0.2, 0.05), ("on its back", -6.2, -0.05)):
            with self.subTest(label):
                scene = board(CROSS)
                scene.fan([(58, 28, z), (90, 28, z), (90, 32, z), (58, 32, z)], ((0, 0),) * 4, 0, 0)
                _, (cross,), _ = found(scene)
                self.assertEqual(cross.rows.tolist(), list(range(count)))
                (end,) = cross.ends
                self.assertEqual(end.rows.tolist(), [count, count + 1])
                np.testing.assert_allclose(end.shift, [0, 0, shift], atol=1e-6)

    def test_a_textured_side_keeps_the_sign_rule(self):
        scene = Scene().sign()
        alone, report = scene.found(behind=True)
        signs, boards_, again = found(Scene().sign())
        self.assertEqual((len(signs), boards_, reasons(again)), (len(alone), [], reasons(report)))


if __name__ == "__main__":
    unittest.main()
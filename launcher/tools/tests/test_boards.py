"""Which plain boards leave the mesh as their own shape, and what that shape is."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import face_normals  # noqa: E402
from r3d.source import pictures  # noqa: E402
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


def found(scene, depth=DEPTH, *, behind=True, taken=(), walled=(), tolerance=1.0, spent=len):
    """(the printed Pictures, the plain ones, the report)"""
    source = scene.source()

    def nearest(points, normals):
        return np.where(behind | (normals[:, 2] > -0.5), depth, np.inf)

    signs, report, plain = pictures.find_pictures(source, nearest, FOCAL, tolerance)
    held, wall = (np.isin(np.arange(len(source.tri_v)), rows) for rows in (taken, walled))
    return signs, pictures.plain_pictures(report, source, plain, nearest, FOCAL, tolerance, held, wall, spent), report


def reasons(report):
    return [(row["status"], row["reason"]) for row in report]


def drawn(boards):
    """(corners, faces' normals, areas, colours) of every triangle of `boards`."""
    parts = [part for picture in boards for part in picture.parts()]
    corners = np.concatenate([part.points[part.faces] for part in parts])
    normals, area = face_normals(corners.reshape(-1, 3), np.arange(3 * len(corners)).reshape(-1, 3))
    return corners, normals, area, np.concatenate([np.repeat(part.tile[0], len(part.faces), axis=0) for part in parts])


class BoardTests(unittest.TestCase):
    def test_a_plain_cross_keeps_its_exact_shape(self):
        scene = board(CROSS)
        signs, cross, report = found(scene)
        self.assertEqual(signs, [])
        self.assertEqual(reasons(report), [("picture", "solid board")] * 2)
        self.assertEqual((sum(row["outline"] for row in report), report[0]["thickness"]), (44, 6.0))
        self.assertEqual(sorted(np.concatenate([picture.rows for picture in cross]).tolist()), list(range(len(scene.v))))
        corners, normals, area, colours = drawn(cross)
        self.assertEqual(len(corners), 44)
        self.assertEqual({tuple(p) for p in np.round(corners.reshape(-1, 3), 6)}, {(x, y, z) for x, y in CROSS for z in (0, -6)})
        # A closed shape, turned outwards: its volume by the divergence theorem.
        self.assertAlmostEqual((np.einsum("ij,ij->i", corners[:, 0], normals) * area).sum() / 3, 2000 * 6, places=6)
        edge = np.abs(normals[:, 2]) < 0.5
        self.assertEqual(edge.sum(), 24)
        np.testing.assert_allclose(colours[edge], 1.0)
        self.assertTrue((colours[~edge] < 0.6).all())
        self.assertFalse(any(part.printed for picture in cross for part in picture.parts()))

    def test_light_falls_on_the_edge_from_outside(self):
        front, _ = found(board(CROSS))[1]
        self.assertEqual(front.lift, 0)
        for part in front.rim:
            normals, _ = face_normals(part.points, part.faces)
            np.testing.assert_allclose(normals, [part.axes[2]] * 2, atol=1e-9)
            self.assertEqual(part.lift, 1)

    def test_an_edge_no_view_sees_leaves_a_flat_cross(self):
        for label, behind, plane, count in (("both sides seen", True, -3, 20), ("one side seen", False, 0, 10)):
            with self.subTest(label):
                _, cross, report = found(board(CROSS), 7 * DEPTH, behind=behind)
                self.assertEqual(report[0]["reason"], "flat board")
                corners = drawn(cross)[0]
                self.assertEqual(len(corners), count)
                np.testing.assert_allclose(corners[..., 2], plane, atol=1e-9)

    def test_an_unseen_back_is_left_open(self):
        self.assertEqual(len(drawn(found(board(CROSS), behind=False)[1])[0]), 10 + 24)

    def test_a_board_that_costs_more_than_simplified_stays_geometry(self):
        for count, taken in ((44, 2), (43, 0)):
            _, cross, report = found(board(CROSS), spent=lambda rows, count=count: count)
            self.assertEqual(len(cross), taken)
        self.assertEqual(set(reasons(report)), {("kept", "plain: more triangles")})

    def test_a_board_with_relief_past_a_pixel_stays_geometry(self):
        for height, count in ((0.9, 2), (1.1, 0)):
            with self.subTest(height):
                scene = board(CROSS)
                scene.fan([(25, 25, height), (35, 25, height), (35, 35, height), (25, 35, height)], ((0, 0),) * 4, 0, 0)
                _, cross, report = found(scene)
                self.assertEqual(len(cross), count)
        self.assertEqual(set(reasons(report)), {("kept", "plain: another shape")})

    def test_the_edge_has_the_colour_that_covers_most_of_it(self):
        scene = board(CROSS)
        scene.texture = picture_texture(low=0.5, high=0.5)
        edge = range(20, len(scene.v))
        for share, colour in ((3, 0.5), (1, 1.0)):
            for k in edge:
                scene.m[k] = int(k % 8 < 2 * share)
            front = next(picture for picture in found(scene)[1] if picture.rim)
            np.testing.assert_allclose(front.rim[0].tile, colour, atol=1e-6)

    def test_what_something_else_has_stays_with_it(self):
        self.assertEqual(found(board(CROSS), taken=[25])[1], [])

    def test_a_board_takes_its_edge_from_a_wall_but_no_face(self):
        for label, walled, count in (("a strip of its edge", [25], 2), ("a face", [3], 0)):
            with self.subTest(label):
                self.assertEqual(len(found(board(CROSS), walled=walled)[1]), count)

    def test_a_board_with_a_hole_stays_geometry(self):
        scene = Scene(picture_texture(low=0.5, high=0.55)).frame((15, 15, 45, 45), (0, 0, 60, 60), front=0.0)
        scene.m = [1] * len(scene.m)
        self.assertEqual(found(scene)[1], [])

    def test_an_arm_meets_the_board(self):
        for label, z, shift in (("within its depth", -3, 0), ("on its front", 0.3, -0.05), ("on its back", -6.3, 0.05)):
            with self.subTest(label):
                scene = board(CROSS)
                count = len(scene.v)
                scene.fan([(58, 28, z), (90, 28, z), (90, 32, z), (58, 32, z)], ((0, 0),) * 4, 0, 0)
                (end,) = [end for picture in found(scene)[1] for end in picture.ends]
                self.assertEqual(end.rows.tolist(), [count, count + 1])
                np.testing.assert_allclose(end.shift, [0, 0, shift], atol=1e-6)


if __name__ == "__main__":
    unittest.main()
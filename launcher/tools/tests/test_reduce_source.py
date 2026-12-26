"""reduce_source keeps rigid copies exact, so the import finds them again."""

import pathlib
import sys
import tempfile
import unittest

import numpy as np
from scipy.spatial.transform import Rotation

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.obj import load_obj
from r3d.objects.instances import match_instances, source_objects
from r3d.source.edge_corners import edge_corners
from r3d.source.reduce_source import reduce, simplify
from soup import sphere


def write_source(directory, objects):
    """NAME.obj with one `o` group per (name, positions, faces), one material, and its .mtl."""
    lines, base = ["mtllib copies.mtl", "vt 0 0"], 1
    for _, positions, _ in objects:
        lines += [f"v {x:.6f} {y:.6f} {z:.6f}" for x, y, z in positions]
    for name, positions, faces in objects:
        lines += [f"o {name}", "usemtl stone"] + [f"f {a}/1 {b}/1 {c}/1" for a, b, c in faces + base]
        base += len(positions)
    (directory / "copies.obj").write_text("\n".join(lines) + "\n")
    (directory / "copies.mtl").write_text("newmtl stone\nKd 0.5 0.5 0.5\n")


def ball():
    """A unit sphere whose triangles face out."""
    points, faces = sphere(3)
    corners = points[faces]
    outward = np.einsum("ij,ij->i", np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]),
                        corners.sum(axis=1)) > 0
    return points, np.where(outward[:, None], faces, faces[:, ::-1])


def reduced(objects):
    """(triangles before, after, each result triangle's object, the shapes that repeat) of `objects` reduced at 0.8."""
    with tempfile.TemporaryDirectory() as directory:
        source, out = pathlib.Path(directory) / "in", pathlib.Path(directory) / "out"
        source.mkdir()
        write_source(source, objects)
        before, after = reduce(source, "copies", out, 0.8)
        p, _, tri_v, _, tri_m, _, tri_o, names = load_obj(str(out / "copies.obj"))
    return before, after, tri_o, match_instances(source_objects(p, tri_v, tri_m, tri_o, names))


class OpenEdgeTests(unittest.TestCase):
    def test_the_corners_of_an_open_edge_are_held_and_its_straight_points_are_not(self):
        # A 4 by 2 sheet cut in unit squares, one side bulging by 0.3.
        points = np.array([[x, y, 0] for y in range(3) for x in range(5)], dtype=float)
        points[2, 1] = -0.3
        faces = np.array([[a, a + 1, a + 6, a, a + 6, a + 5] for a in (0, 1, 2, 3, 5, 6, 7, 8)]).reshape(-1, 3)
        self.assertEqual(np.flatnonzero(edge_corners(points, faces, 0.5)).tolist(), [0, 4, 10, 14])
        self.assertEqual(np.flatnonzero(edge_corners(points, faces, 0.2)).tolist(), [0, 2, 4, 10, 14])

    def test_a_texture_seam_and_a_closed_surface_hold_nothing(self):
        points, faces = ball()
        self.assertFalse(edge_corners(points, faces, 0.0).any())
        apart = points[faces].reshape(-1, 3)
        self.assertFalse(edge_corners(apart, np.arange(len(apart)).reshape(-1, 3), 0.0).any())

    def test_a_surface_keeps_the_open_edge_it_rests_on(self):
        # The foot of a moulding, 250 long and 3.5 high: its error alone lets the foot's corner go.
        points = np.array([[0, 0, 0], [250, 0, 0], [0, 1, 0], [250, 1, 0], [0, 3.5, 0], [250, 3.5, 0]], dtype=float)
        faces = np.array([[1, 0, 2], [3, 1, 2], [5, 3, 4]])
        self.assertIn(0, simplify(points, faces, 5.0, 0.5))


class ReduceCopiesTests(unittest.TestCase):
    def test_only_the_copy_has_a_texture_seam(self):
        def textured_faces(path):
            p, uv, tri_v, tri_t, *_ = load_obj(str(path))
            return sorted(sorted((tuple(p[v]), tuple(uv[t])) for v, t in zip(face, coords))
                          for face, coords in zip(tri_v, tri_t))

        lines = ["mtllib m.mtl", "vt 0 0", "vt 1 0", "vt 1 1", "vt 0 1", "vt 0.5 0", "vt 0.5 1",
                 "v 0 0 0", "v 4 0 0", "v 4 2 0", "v 0 2 0", "v 8 0 0", "v 12 0 0", "v 12 2 0", "v 8 2 0",
                 "o first", "usemtl stone", "f 1/1 2/2 3/3", "f 1/1 3/3 4/4"]
        for whole in (True, False):
            with self.subTest(whole=whole), tempfile.TemporaryDirectory() as directory:
                source = pathlib.Path(directory)
                second = (["o second", "usemtl stone"] if whole else []) + ["f 5/1 6/2 7/3", "f 5/5 7/6 8/4"]
                (source / "m.obj").write_text("\n".join(lines + second) + "\n")
                (source / "m.mtl").write_text("newmtl stone\nKd 0.5 0.5 0.5\n")
                reduce(source, "m", source / "out", 0.1)
                self.assertEqual(textured_faces(source / "out/m.obj"), textured_faces(source / "m.obj"))

    def test_copies_are_reduced_once_and_placed_exactly(self):
        points, faces = ball()
        lump = points * [3.0, 2.0, 1.0]
        turn = Rotation.from_euler("xyz", [20, 70, -35], degrees=True).as_matrix()
        mirror = np.diag([-1.0, 1.0, 1.0])
        objects = [("first", lump + 10, faces), ("turned", lump @ turn.T - [5, 0, 2], faces),
                   ("mirrored", lump @ mirror.T + [0, 8, 0], faces[:, ::-1])]
        before, after, tri_o, shapes = reduced(objects)
        self.assertEqual(before, 3 * len(faces))
        counts = np.bincount(tri_o)
        self.assertEqual(len(set(counts)), 1)
        self.assertLess(counts[0], len(faces))
        self.assertEqual(after, 3 * counts[0])
        self.assertEqual([[i.object_name for i in s.instances] for s in shapes], [["first", "turned", "mirrored"]])
        self.assertEqual([i.mirrored for i in shapes[0].instances], [False, False, True])

    def test_an_object_of_symmetric_parts_stays_the_copy_of_another(self):
        # Three balls, each a quarter turn from the last: a ball fits another turned any of many ways.
        one, own = ball()
        turn = Rotation.from_euler("xyz", [20, 70, -35], degrees=True).as_matrix()
        quarter = Rotation.from_euler("z", 90, degrees=True).as_matrix()
        away = np.array([[0, 0, 0], [12, 0, 0], [0, 15, 0]], dtype=float)
        points = np.concatenate([3 * one @ np.linalg.matrix_power(quarter, k).T + at for k, at in enumerate(away)])
        faces = np.concatenate([own + k * len(one) for k in range(len(away))])
        # The second lists its vertices and triangles in another order, as a file may.
        rng = np.random.default_rng(1)
        order = rng.permutation(len(points))
        listed = np.argsort(order)[faces][rng.permutation(len(faces))]
        objects = [("first", points, faces), ("turned", (points @ turn.T + [30, 0, 0])[order], listed)]
        before, after, _, shapes = reduced(objects)
        self.assertLess(after, before)
        self.assertEqual([[i.object_name for i in s.instances] for s in shapes], [["first", "turned"]])

    def test_a_part_the_gate_fails_is_refined_with_its_copies_until_it_is_the_original(self):
        points, faces = ball()
        objects = [("first", 3 * points, faces), ("second", 3 * points + [9, 0, 0], faces),
                   ("other", points * [3, 2, 4] + [0, 9, 0], faces)]
        counts = []

        def fails(_positions, _uvs, triangles, _materials):
            counts.append(len(triangles))
            return np.array([1])

        with tempfile.TemporaryDirectory() as directory:
            source, out = pathlib.Path(directory) / "in", pathlib.Path(directory) / "out"
            source.mkdir()
            write_source(source, objects)
            reduce(source, "copies", out, 0.8)
            alone = np.bincount(load_obj(str(out / "copies.obj"))[6])
            reduce(source, "copies", out, 0.8, failing=fails)
            refined = np.bincount(load_obj(str(out / "copies.obj"))[6])
        self.assertEqual(refined.tolist(), [len(faces), len(faces), alone[2]])
        self.assertEqual((counts[0], counts[-1]), (alone.sum(), refined.sum()))
        self.assertGreater(len(set(counts)), 2)

    def test_a_copy_keeps_its_own_texture_coordinates(self):
        corners = np.array([[0, 0, 0], [4, 0, 0], [4, 2, 0], [0, 2, 0]], dtype=float)
        turn = Rotation.from_euler("xyz", [20, 70, -35], degrees=True).as_matrix()
        sides = {"first": np.array([[0, 0], [1, 0], [1, 1], [0, 1]]),
                 "second": np.array([[.2, .5], [.6, .5], [.6, .9], [.2, .9]])}
        lines = ["mtllib m.mtl"]
        for k, (name, uv) in enumerate(sides.items()):
            placed = corners if k == 0 else corners @ turn.T + [9, 0, 0]
            # The second lists its triangles the other way round, so a copy must pair them.
            faces = ("0 1 2", "0 2 3") if k == 0 else ("2 3 0", "1 2 0")
            lines += [f"v {x} {y} {z}" for x, y, z in placed] + [f"vt {u} {v}" for u, v in uv]
            lines += [f"o {name}", "usemtl stone"]
            lines += ["f " + " ".join(f"{4 * k + int(i) + 1}/{4 * k + int(i) + 1}" for i in face.split())
                      for face in faces]
        with tempfile.TemporaryDirectory() as directory:
            source, out = pathlib.Path(directory) / "in", pathlib.Path(directory) / "out"
            source.mkdir()
            (source / "m.obj").write_text("\n".join(lines) + "\n")
            (source / "m.mtl").write_text("newmtl stone\nKd 0.5 0.5 0.5\n")
            reduce(source, "m", out, 0.1)
            p, uv, tri_v, tri_t, _, _, tri_o, _ = load_obj(str(out / "m.obj"))
        own = tri_o == 1
        for v, t in zip(tri_v[own].ravel(), tri_t[own].ravel()):
            corner = np.linalg.norm(corners @ turn.T + [9, 0, 0] - p[v], axis=1).argmin()
            np.testing.assert_allclose(uv[t], sides["second"][corner], atol=1e-4)


if __name__ == "__main__":
    unittest.main()

"""The gate counts the pixels a reduced source loses, and not those where an edge moved within a pixel."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.poses import camera_rays
from r3d.source.source_gate import Gate, Surface, failing, rays
from tests.r3d_env import needs_llvm

SIDE = 32
NEAR, FAR, ERROR = 10.0, 20.0, 1.0
DOOR, WALL = 0, 1
# The door covers half the view each way and a little more, so every pixel it is seen in lies whole within it.
HALF = 5.05


def quad(half, z):
    """Two triangles facing +z, towards a camera on that side looking down -z; a little taller than wide, so no
    pixel's ray runs along the edge they share."""
    tall = half * 1.01
    return (np.array([[-half, -tall, z], [half, -tall, z], [half, tall, z], [-half, tall, z]], dtype=float),
            np.array([[0, 1, 2], [0, 2, 3]]))


def scene(*quads, reverse=()):
    """The quads as one source, one material each; those in `reverse` face away from the camera."""
    points, faces, materials = [], [], []
    for k, (p, tris) in enumerate(quads):
        faces.append((tris[:, ::-1] if k in reverse else tris) + 4 * k)
        points.append(p)
        materials.append(np.full(len(tris), k))
    p, tris = np.concatenate(points), np.concatenate(faces)
    names = [f"m{k}" for k in range(len(quads))]
    return SimpleNamespace(p=p, uv=np.zeros((len(p), 2)), tri_v=tris, tri_t=tris, tri_m=np.concatenate(materials),
                           names=names, textures=[None] * len(names), materials=[(1, 1, 1)] * len(names), colors=None,
                           double_sided=())


def view():
    return SIDE, SIDE, 1.0, np.array([0, 0, 0, 0, 0, -1], dtype=float)


class ProjectionTests(unittest.TestCase):
    def test_explicit_offsets_land_on_the_same_subpixels_as_the_camera_grid(self):
        width, height, lens, pose = SIDE, SIDE // 2, 0.62, np.array([1., 2., 3., 1., 1., -1.])
        camera = width, height, lens, pose[:3], pose[3:]
        grid = camera_rays(*camera, 2)
        offsets = [(x, y) for y in (0.25, 0.75) for x in (0.25, 0.75)]
        for i, offset in enumerate(offsets):
            gate = rays((width, height, lens, pose), offset)
            for samples, projected, explicit in zip(grid, gate, camera_rays(*camera, 1, offset=offset)):
                np.testing.assert_array_equal(projected, samples[i::len(offsets)])
                np.testing.assert_array_equal(explicit, projected)


@needs_llvm
class GateTests(unittest.TestCase):
    def setUp(self):
        self.original = scene(quad(HALF, -NEAR), quad(40.0, -FAR))
        self.labels = self.original.tri_m
        self.gate = Gate(Surface(self.original, {}), [view()], ERROR)

    def counts(self, copy, double_sided=()):
        copy.double_sided = double_sided
        return self.gate.counts(self.gate.lost(Surface(copy, {})), self.labels, 2)

    def test_the_original_loses_nothing_to_itself(self):
        seen, lost = self.counts(self.original)
        self.assertEqual(seen.tolist(), [(SIDE // 2) ** 2, SIDE ** 2 - (SIDE // 2) ** 2])
        self.assertEqual(lost.tolist(), [0, 0])

    def test_a_missing_object_loses_every_pixel_it_had_and_no_other(self):
        seen, lost = self.counts(scene(quad(0.0, -NEAR), quad(40.0, -FAR)))
        self.assertEqual(lost.tolist(), [seen[DOOR], 0])

    def test_sky_is_a_loss(self):
        seen, lost = self.counts(scene(quad(HALF, -NEAR)))
        self.assertEqual(lost.tolist(), [0, seen[WALL]])

    def test_a_back_face_does_not_hide_a_nearby_front_face(self):
        gap = 0.01
        sheets = scene(quad(HALF, -NEAR), quad(HALF, -NEAR - gap), reverse=(DOOR,))
        distance, face = Surface(sheets, {}).first(np.zeros((1, 3)), np.array([[0., 0., -1.]]))
        self.assertAlmostEqual(distance[0], NEAR + gap, places=5)
        self.assertEqual(sheets.tri_m[face[0]], WALL)

    def test_a_surface_turned_away_is_a_loss_unless_its_material_is_drawn_from_both_sides(self):
        turned = scene(quad(HALF, -NEAR), quad(40.0, -FAR), reverse=(DOOR,))
        seen, lost = self.counts(turned)
        self.assertEqual(lost.tolist(), [seen[DOOR], 0])
        self.assertEqual(self.counts(turned, double_sided=("m0",))[1].tolist(), [0, 0])

    def test_a_surface_may_move_back_by_the_error(self):
        self.assertEqual(self.counts(scene(quad(6.0, -NEAR - 0.9 * ERROR), quad(40.0, -FAR)))[1].tolist(), [0, 0])
        seen, lost = self.counts(scene(quad(7.0, -NEAR - 2 * ERROR), quad(40.0, -FAR)))
        self.assertEqual(lost.tolist(), [seen[DOOR], 0])

    def test_an_edge_that_moves_within_its_pixel_loses_nothing(self):
        # The door's edge lies a tenth of a pixel past a column's centre; a copy's lies a tenth short of it, or a
        # pixel further.
        pixel = 2 * NEAR / SIDE
        original = scene(quad(5.0 + 0.6 * pixel, -NEAR), quad(40.0, -FAR))
        gate = Gate(Surface(original, {}), [view()], ERROR)
        for less, some in ((0.2, False), (1.2, True)):
            copy = Surface(scene(quad(5.0 + (0.6 - less) * pixel, -NEAR), quad(40.0, -FAR)), {})
            self.assertEqual(gate.counts(gate.lost(copy), self.labels, 2)[1][DOOR] > 0, some)


class FailingTests(unittest.TestCase):
    def test_a_label_fails_past_its_share_and_its_noise(self):
        seen, lost, noise = np.array([100, 100, 100, 0]), np.array([11, 10, 40, 0]), np.array([0, 0, 40, 0])
        self.assertEqual(failing(seen, lost, noise).tolist(), [0])


if __name__ == "__main__":
    unittest.main()

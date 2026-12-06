"""Measure simplification error on carved shapes."""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d import geometry, meshopt
    from r3d.lod.levels import build_levels
    from r3d.objects import detail
    from test_r3d_lod import wavy_grid
except ImportError:
    np = None

RINGS = 24  # latitude and longitude steps of the test sphere


def sphere(radius=1.0, rings=RINGS):
    """A UV sphere: curved everywhere, so every coarser error keeps fewer triangles."""
    theta = np.linspace(0, np.pi, rings + 1)[1:-1]
    phi = np.linspace(0, 2 * np.pi, rings, endpoint=False)
    t, f = np.meshgrid(theta, phi, indexing="ij")
    body = np.stack([np.sin(t) * np.cos(f), np.cos(t), np.sin(t) * np.sin(f)], axis=-1).reshape(-1, 3)
    positions = np.concatenate([[[0, 1, 0]], body, [[0, -1, 0]]]) * radius
    rows, last = len(theta), len(positions) - 1
    tris = []
    for j in range(rings):
        k = (j + 1) % rings
        tris.append([0, 1 + k, 1 + j])
        tris.append([last, 1 + (rows - 1) * rings + j, 1 + (rows - 1) * rings + k])
        for i in range(rows - 1):
            a, b = 1 + i * rings + j, 1 + i * rings + k
            tris += [[a, b, b + rings], [a, b + rings, a + rings]]
    return positions, np.array(tris)


@unittest.skipIf(np is None, "needs the r3d environment")
class LevelTest(unittest.TestCase):

    def test_curved_sheet_simplifies_with_both_flaps_intact(self):
        size = 12
        positions, tris = wavy_grid(n=size)
        tips = np.arange(len(positions), len(positions) + 2)
        bases = np.array([[size // 2, size // 2 + 1], [size * (size + 1) + 2, size * (size + 1) + 3]])
        flap_height = 4.0
        tip_points = positions[bases].mean(axis=1) + [0.0, 0.0, flap_height]
        flaps = np.column_stack((bases, tips))
        positions = np.concatenate((positions, tip_points))
        tris = np.concatenate((tris, flaps, flaps[:, ::-1]))

        measured_error = 0.8
        kept = detail.level(positions, tris, measured_error)
        self.assertLess(len(kept), len(tris) // 2)
        for tip in tips:
            self.assertIn(tip, kept)
        self.assertEqual(len(kept[np.isin(kept, tips).any(axis=1)]), 2 * len(tips))

        cluster_size = 32
        lod = build_levels(positions, tris, cluster_size)
        terminal = np.concatenate([
            lod.indices[start:start + 3 * count]
            for start, count, error in zip(lod.cluster_first, lod.cluster_triangles, lod.parent_error, strict=True)
            if np.isinf(error)
        ])
        self.assertLess(terminal.size // 3, len(tris) // 2)
        np.testing.assert_array_equal(np.unique(terminal[np.isin(terminal, tips)], return_counts=True)[1], [2, 2])

    def test_detector_matches_split_corners_and_requires_opposite_winding(self):
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], dtype=float)
        positions = np.concatenate((points, points[:3]))
        same = [[0, 1, 2], [1, 3, 2], [5, 6, 4]]
        np.testing.assert_array_equal(geometry.flap_vertices(positions, np.array(same)), False)
        opposite = np.array(same + [[5, 4, 6]])
        expected = np.arange(len(positions)) != 3
        np.testing.assert_array_equal(geometry.flap_vertices(positions, opposite), expected)

    def test_flap_survives_simplification_with_pruning_or_clustering(self):
        positions = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 1.]])
        flap = np.array([[0, 1, 2], [1, 0, 2]])
        error = 2.0
        with self.subTest(path="error with pruning"):
            faces = meshopt.simplify_to_error(positions, flap, error, meshopt.ERROR_ABSOLUTE | meshopt.PRUNE)
            np.testing.assert_array_equal(faces, flap)
        with self.subTest(path="update with pruning"):
            points, _, faces, kept = meshopt.simplify_with_update(positions, positions, flap, 0, 1 / 255, meshopt.PRUNE)
            np.testing.assert_array_equal(points, positions[kept])
            np.testing.assert_array_equal(kept[faces], flap)
        with self.subTest(path="clustering"):
            faces = meshopt.simplify_sloppy(positions, flap, 1)
            np.testing.assert_array_equal(np.sort(faces), np.sort(flap))
            self.assertFalse(np.array_equal(faces[0], faces[1]))
        with self.subTest(path="component pruning"):
            np.testing.assert_array_equal(meshopt.prune_components(positions, flap, error), True)

    def test_no_flap_keeps_the_same_triangle_indices(self):
        positions, tris = wavy_grid(n=4)
        faces = meshopt.simplify_to_error(positions, tris, 0.4)
        np.testing.assert_array_equal(faces, [[20, 4, 24], [0, 4, 20]])

        _, _, faces, _ = meshopt.simplify_with_update(positions, positions, tris, len(tris) // 4, 1 / 255)
        np.testing.assert_array_equal(faces, [[0, 1, 2], [0, 2, 3], [2, 1, 6], [0, 3, 4],
                                             [3, 2, 6], [0, 4, 5], [3, 6, 4], [4, 6, 5]])

    def test_sloppy_simplification_returns_source_indices_within_the_target(self):
        positions, tris = sphere(rings=8)
        target = len(tris) // 4
        faces = meshopt.simplify_sloppy(positions, tris, target)
        self.assertGreater(len(faces), 0)
        self.assertLessEqual(len(faces), target)
        self.assertEqual(faces.shape[1], tris.shape[1])
        self.assertTrue(np.all((faces >= 0) & (faces < len(positions))))

    def test_a_part_dropped_at_any_error_keeps_the_shape_whole(self):
        # A flat grid, and apart from it a zero-area sliver meshoptimizer drops even at error 0.
        grid = [[x, y, 0.0] for y in range(3) for x in range(3)]
        cells = [(0, 1, 4, 3), (1, 2, 5, 4), (3, 4, 7, 6), (4, 5, 8, 7)]
        positions = np.array(grid + [[5.0, 0, 0], [6.0, 0, 0], [7.0, 0, 0]])
        tris = np.array([t for a, b, c, d in cells for t in ((a, b, c), (a, c, d))] + [(9, 10, 11)])
        kept = detail.level(positions, tris, 1e-3)
        self.assertEqual(detail.surface_error(positions, tris, positions, kept), 0.0)
        self.assertEqual(len(kept), len(tris))


@unittest.skipIf(np is None, "needs the r3d environment")
class SurfaceErrorTest(unittest.TestCase):

    def test_a_surface_moved_by_a_distance_errs_by_that_distance(self):
        positions, tris = sphere()
        self.assertAlmostEqual(detail.surface_error(positions, tris, positions * 1.1, tris), 0.1, places=6)


if __name__ == "__main__":
    unittest.main()

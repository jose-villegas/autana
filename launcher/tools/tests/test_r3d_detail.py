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

    def test_split_flaps_weld_at_native_precision(self):
        sheet, tris = wavy_grid(n=12)
        bases = np.array([[6, 7], [158, 159]])
        tips = np.arange(len(sheet), len(sheet) + len(bases))
        front = np.column_stack((bases, tips))
        points = np.vstack((sheet, sheet[bases].mean(axis=1) + [0.0, 0.0, 4.0]))
        back_points = np.nextafter(points[front[:, ::-1]].reshape(-1, 3), np.inf)
        back = np.arange(len(points), len(points) + len(back_points)).reshape(front.shape)
        np.testing.assert_array_equal(back_points.astype(np.float32), points[front[:, ::-1]].reshape(-1, 3).astype(np.float32))
        positions = np.vstack((points, back_points))
        triangles = np.vstack((tris, front, back))

        locks = meshopt.vertex_locks(positions, triangles)
        kept = meshopt.simplify_to_error(positions, triangles, 0.8, vertex_lock=locks)
        for flap in np.vstack((front, back)):
            self.assertTrue(any(np.array_equal(np.roll(face, offset), flap)
                                for face in kept for offset in range(len(flap))), flap)

    def test_sloppy_zero_target_keeps_nested_list_flap(self):
        positions = [[0., 0., 0.], [1., 0., 0.], [0., 1., 1.]]
        flap = [[0, 1, 2], [1, 0, 2]]
        locks = meshopt.vertex_locks(positions, flap)
        kept = meshopt.simplify_sloppy(positions, flap, 0, locks)
        self.assertEqual(len(kept), len(flap))
        self.assertTrue(np.all(geometry.face_normals(np.asarray(positions), kept)[0].sum(axis=0) == 0))

    def test_detector_matches_split_corners_and_requires_opposite_winding(self):
        points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], dtype=float)
        positions = np.concatenate((points, points[:3]))
        same = [[0, 1, 2], [1, 3, 2], [5, 6, 4]]
        np.testing.assert_array_equal(geometry.flap_vertices(positions, np.array(same)), False)
        opposite = np.array(same + [[5, 4, 6]])
        expected = np.arange(len(positions)) != 3
        np.testing.assert_array_equal(geometry.flap_vertices(positions, opposite), expected)

    def test_detector_leaves_double_sided_strip_free(self):
        points, front = wavy_grid(n=2, height=0.0)
        back = points[front[:, ::-1]].reshape(-1, 3)
        positions = np.vstack((points, back))
        triangles = np.vstack((front, len(points) + np.arange(back.shape[0]).reshape(front.shape)))
        np.testing.assert_array_equal(geometry.flap_vertices(positions, triangles), False)

    def test_detector_marks_lone_flap_off_a_sheet(self):
        sheet, triangles = wavy_grid(n=2, height=0.0)
        flap_height = 4.0
        edge = triangles[0, :2]
        tip = sheet[edge].mean(axis=0) + [0.0, 0.0, flap_height]
        positions = np.vstack((sheet, tip))
        flap = np.append(edge, len(sheet))
        expected = np.isin(np.arange(len(positions)), flap)
        np.testing.assert_array_equal(
            geometry.flap_vertices(positions, np.vstack((triangles, flap, flap[::-1]))), expected)

    def test_detector_leaves_embedded_lone_pair_free(self):
        size = 3
        sheet, front = wavy_grid(n=size, height=0.0)
        inner = ((sheet[:, :2] > 0) & (sheet[:, :2] < size)).all(axis=1)
        middle = front[inner[front].all(axis=1)][0]
        positions = np.vstack((sheet, sheet[middle[::-1]]))
        back = len(sheet) + np.arange(len(middle))
        triangles = np.vstack((front, back))
        np.testing.assert_array_equal(geometry.flap_vertices(positions, triangles), False)

    def test_detector_marks_lone_flap_beside_double_sided_patch(self):
        patch, front = wavy_grid(n=2, height=0.0)
        positions = np.vstack((patch, [[-1.0, 0.0, 1.0], [0.0, -1.0, 0.0]]))
        flap = np.array([0, len(patch), len(patch) + 1])
        triangles = np.vstack((front, front[:, ::-1], flap, flap[::-1]))
        expected = np.isin(np.arange(len(positions)), flap)
        np.testing.assert_array_equal(geometry.flap_vertices(positions, triangles), expected)

    def test_sheet_with_double_sided_patch_simplifies_and_keeps_lone_flap(self):
        size = 8
        sheet, front = wavy_grid(n=size, height=0.0)
        patch_start = 1.0
        patch = front[(sheet[front, 0] >= patch_start).all(axis=1)]
        back_points, back = geometry.compact(sheet, patch[:, ::-1])
        edge = front[0, :2]
        tip = len(sheet)
        flap_height = 4.0
        positions = np.vstack((sheet, sheet[edge].mean(axis=0) + [0.0, 0.0, flap_height], back_points))
        flap = np.append(edge, tip)
        back_start = tip + 1
        triangles = np.vstack((front, back + back_start, flap, flap[::-1]))

        measured_error = 0.1
        kept = detail.level(positions, triangles, measured_error)
        self.assertIn(tip, kept)
        minimum_reduction = len(triangles) // 8
        self.assertLessEqual(len(kept), len(triangles) - minimum_reduction)
        self.assertLess(np.count_nonzero((kept >= back_start).all(axis=1)), len(back))

    def test_sheet_with_embedded_lone_pairs_simplifies(self):
        size = 8
        sheet, front = wavy_grid(n=size, height=0.0)
        inner = ((sheet[:, :2] > 0) & (sheet[:, :2] < size)).all(axis=1)
        one_per_cell = front[:len(front) // 2]
        back = one_per_cell[inner[one_per_cell].all(axis=1), ::-1]
        triangles = np.vstack((front, back))

        measured_error = 0.1
        kept = detail.level(sheet, triangles, measured_error)
        self.assertLess(len(kept), len(triangles) // 2)

    def test_flap_survives_clustering(self):
        positions = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 1.]])
        flap = np.array([[0, 1, 2], [1, 0, 2]])
        faces = meshopt.simplify_sloppy(positions, flap, 1, meshopt.vertex_locks(positions, flap))
        np.testing.assert_array_equal(np.sort(faces), np.sort(flap))
        self.assertFalse(np.array_equal(faces[0], faces[1]))

    def test_pruning_removes_small_components_with_or_without_flaps(self):
        size = 12
        sheet, tris = wavy_grid(n=size)
        tip = len(sheet)
        flap_height = 4.0
        tip_point = sheet[:2].mean(axis=0) + [0.0, 0.0, flap_height]
        sheet_flap = [[0, 1, tip], [1, 0, tip]]

        small_size = 0.125
        small_sheet = small_size * np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]])
        small_with_flap = np.vstack((small_sheet, small_size * np.array([0, 0, 1])))
        plain_start = tip + 1
        flapped_start = plain_start + len(small_sheet)
        small_faces = np.array([[0, 1, 2], [0, 1, 3], [1, 0, 3]])
        positions = np.vstack((sheet, tip_point, small_sheet + [2 * size, 0, 0],
                               small_with_flap + [3 * size, 0, 0]))
        triangles = np.vstack((tris, sheet_flap, small_faces[:1] + plain_start, small_faces + flapped_start))

        error = 0.5
        options = meshopt.ERROR_ABSOLUTE | meshopt.PRUNE
        # Lock the plain triangle so an edge collapse cannot satisfy the pruning assertion.
        locks = np.zeros(len(positions), dtype=np.uint8)
        locks[plain_start:flapped_start] = meshopt.SIMPLIFY_VERTEX_LOCK
        locks = meshopt.vertex_locks(positions, triangles, locks)
        error_faces = meshopt.simplify_to_error(positions, triangles, error, options, locks)
        _, _, faces, kept = meshopt.simplify_with_update(
            positions, positions, triangles, 0, 1 / 255, options, locks, target_error=error)
        mask = meshopt.prune_components(positions, triangles, error)
        for path, output in (("error", error_faces), ("update", kept[faces]), ("components", triangles[mask])):
            with self.subTest(path=path, component="large sheet with flap"):
                self.assertEqual(np.count_nonzero(output == tip), len(sheet_flap))
            with self.subTest(path=path, component="small plain sheet"):
                self.assertFalse(np.any((output >= plain_start) & (output < flapped_start)))
            with self.subTest(path=path, component="small sheet with flap"):
                self.assertFalse(np.any(output >= flapped_start))

    def test_no_flap_mask_matches_simplification_without_locks(self):
        positions, tris = wavy_grid(n=4)
        locks = meshopt.vertex_locks(positions, tris, np.zeros(len(positions), dtype=np.uint8))
        np.testing.assert_array_equal(locks, 0)
        error = 0.4
        np.testing.assert_array_equal(meshopt.simplify_to_error(positions, tris, error, vertex_lock=locks),
                                      meshopt.simplify_to_error(positions, tris, error))

        target, weight = len(tris) // 4, 1 / 255
        with_locks = meshopt.simplify_with_update(positions, positions, tris, target, weight, vertex_lock=locks)
        without_locks = meshopt.simplify_with_update(positions, positions, tris, target, weight)
        for actual, expected in zip(with_locks, without_locks, strict=True):
            np.testing.assert_array_equal(actual, expected)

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

    def test_edge_excludes_opposite_vertex(self):
        # The nearest point on BC has a non-binary fraction along the edge.
        corners = np.array([[[-1., 0., 0.], [0., 0., 0.], [0., 1., 0.]]])
        point = np.array([[0., 0.1, 0.]])
        self.assertEqual(detail._distance(point, detail.triangle_search(corners)), 0.)

    def test_native_distance_matches_both_directions(self):
        from unittest.mock import patch

        points, faces = sphere()
        source = detail.SourceSurface(points, faces)
        for scale in (0.9, 1.1):
            moved = points * scale
            kept = faces[::2]
            forward = geometry.nearest_triangles(source.samples, geometry.triangle_search(moved[kept]))[2]
            back = geometry.nearest_triangles(moved[np.unique(kept)], geometry.triangle_search(points[faces]))[2]
            with patch.object(detail, "surface_limit", wraps=detail.surface_limit) as native:
                self.assertEqual(source.error(moved, kept), max(forward.max(), back.max()))
                native.assert_called()

    def test_index_only_limit_returns_exact_overrun_for_retries(self):
        points, faces = sphere()
        source = detail.SourceSurface(points, faces)
        for kept in (faces[::2], faces[:len(faces) // 2]):
            moved = source.error(points, kept)
            for limit in (0., moved / 2, moved, moved * 2):
                self.assertEqual(source.index_limit(kept, limit), max(limit, moved))

    def test_a_surface_moved_by_a_distance_errs_by_that_distance(self):
        positions, tris = sphere()
        self.assertAlmostEqual(detail.surface_error(positions, tris, positions * 1.1, tris), 0.1, places=6)


if __name__ == "__main__":
    unittest.main()

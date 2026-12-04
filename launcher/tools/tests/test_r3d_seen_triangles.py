"""Rest triangle visibility from free-space probes and the levels rebuild."""

import hashlib
import pathlib
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import mesh_bundle
from r3d.lit_mesh import MESHLET_TRIANGLES, finest_triangles, read_rest_mesh, rest_bundle_entries
from r3d.lod.levels_stage import levels
from tests.r3d_env import needs_llvm
from test_mesh_bundle import bundle_fixture
from test_r3d_views_probes import closed_box

NAME = "room"
NEAR = 0.1
CAMERA = (((-0.2, -0.2, -0.2), (0.2, 0.2, 0.2)), NEAR)


def bundle(positions, tris, double=None):
    if double is None:
        double = np.zeros(len(tris), dtype=int)
    colours = np.full((len(tris), 3), 80)
    entries, _ = rest_bundle_entries(NAME, positions, None, tris, double, face_rgb=colours)
    return mesh_bundle.encode(entries, [])


def finest(data):
    mesh = read_rest_mesh(*mesh_bundle.decode(data))
    positions, _, tris, _, _ = finest_triangles(mesh)
    return positions[tris] / mesh.position_scale


def enclosed_room():
    room, walls = closed_box(4)
    room_box, shell = closed_box(1)
    room_box += (-2, 0, 0)
    inside, inner = closed_box(0.5)
    inside += (-2, 0, 0)
    points = np.vstack((room, room_box, inside, [[6, 0, 0]]))
    bridge = [[len(room), len(room) + len(room_box), len(room) + len(room_box) + 1]]
    behind = [[4, 5, len(points) - 1]]
    tris = np.vstack((walls[:, ::-1], shell + len(room), inner[:, ::-1] + len(room) + len(room_box), bridge, behind))
    return bundle(points, tris)


@needs_llvm
class SeenTrianglesTests(unittest.TestCase):
    def test_visible_walls_survive_but_inner_box_and_behind_wall_go(self):
        from r3d.lod.seen_triangles import seen_triangles

        data = enclosed_room()
        corners = finest(data)
        walls = (np.abs(corners) == 4).all(axis=2).all(axis=1)
        outer = (np.abs(corners - [-2, 0, 0]) == 1).all(axis=2).all(axis=1)
        front = outer & (corners[:, :, 0] == -1).all(axis=1)
        seen = seen_triangles(data, CAMERA)
        np.testing.assert_array_equal(seen, walls | front)

    def test_a_back_face_only_blocks_the_target_when_double_sided(self):
        from r3d.lod.seen_triangles import seen_triangles

        points = np.array([[-1, -1, 2], [1, -1, 2], [0, 1, 2],
                           [-0.5, -0.5, 3], [0, 0.5, 3], [0.5, -0.5, 3],
                           [0, 2, 3]])
        tris = np.array([[0, 1, 2], [3, 4, 5], [5, 4, 6]])
        for two_sided in (False, True):
            with self.subTest(two_sided=two_sided):
                data = bundle(points, tris, [two_sided, False, False])
                corners = finest(data)
                target = (corners[:, :, 2] == 3).all(axis=1) & (corners[:, :, 1].max(axis=1) == 0.5)
                fallback = corners[:, :, 1].max(axis=1) == 2
                seen = seen_triangles(data, CAMERA)
                self.assertEqual(seen[target].tolist(), [not two_sided])
                self.assertEqual(seen[fallback].tolist(), [True])

    def test_a_hidden_piece_keeps_its_largest_triangle(self):
        from r3d.lod.seen_triangles import seen_triangles

        room, walls = closed_box(4)
        points = np.vstack((room, [[5, 0, 0], [5, 1, 0], [5, 0, 1], [5, -2, 0]]))
        tris = np.vstack((walls[:, ::-1], np.array([[0, 1, 2], [0, 2, 3]]) + len(room)))
        data = bundle(points, tris)
        corners = finest(data)
        behind = (corners[:, :, 0] == 5).all(axis=1)
        np.testing.assert_array_equal(seen_triangles(data, CAMERA)[behind], corners[behind, :, 1].min(axis=1) == -2)

    def test_levels_without_camera_keep_the_baseline_bytes_and_copies(self):
        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(pathlib.Path(folder))
        parts, copies = mesh_bundle.decode(start)
        # The fixture's copy colours are per vertex, so use the smooth version of the same rest.
        positions = finest(enclosed_room()).reshape(-1, 3)
        tris = np.arange(len(positions)).reshape(-1, 3)
        rest, _ = rest_bundle_entries(NAME, positions, np.full(positions.shape, 80), tris, np.zeros(len(tris), int))
        copies_assets = [row for row in parts if row[0] != job.asset_name]
        start = mesh_bundle.encode(copies_assets + rest, copies)
        data = mesh_bundle.encode(rest, [])
        baseline = levels(data, NAME, True, MESHLET_TRIANGLES, start=start)
        self.assertEqual(hashlib.sha256(baseline).hexdigest(), "2e2e98bbd648832711efc818bba79722b682fa8cd8a31b687d059a794e958581")
        culled = levels(data, NAME, True, MESHLET_TRIANGLES, start=start, camera=CAMERA)
        self.assertLess(len(finest(culled)), len(finest(baseline)))
        output, output_copies = mesh_bundle.decode(culled)
        self.assertEqual(output_copies, copies)
        self.assertEqual([row for row in output if row[0] in {key for key, _, _ in copies_assets}], copies_assets)

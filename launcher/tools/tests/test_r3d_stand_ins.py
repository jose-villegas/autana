"""Synthetic carved shapes for candidate choice, seam locks and isolated-view scoring."""

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from scipy.spatial import ConvexHull

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import gltf_preview, ray_query
from r3d.meshopt import PERMISSIVE, REGULARIZE_LIGHT, simplify_with_update
from r3d.objects import stand_ins
from r3d.simplify import Allocation, simplify
from tests.soup import box, concatenate
from tests.test_r3d_bake import grid
from tests.r3d_env import needs_llvm  # noqa: E402

BUDGET = 24
SHEET_QUADS = 24
SHEET_SIZE = 100.0
SHEET_WAVE_HEIGHT = 5.0
SHEET_WAVES = 4
HEM_WIDTH_FRACTION = 1 / 8
HEM_HEIGHT = 3.0
HEM_STRIPES = 12
OUTLINE_BUDGET = 32
OUTLINE_PIXELS = 128
OUTLINE_FRAME_FILL = 0.9
# Minimum overlap of the original and simplified silhouettes from the front.
OUTLINE_IOU_MIN = 0.95


def table():
    # Planks as thick as a real table's: thickness 0.17 of the width, legs square.
    boxes = [(np.array([i * 0.121, 0., 1.]), np.array([0.12, 0.8, 0.02])) for i in range(12)]
    boxes += [(np.array([x, y, 0.]), np.array([0.05, 0.05, 1.]))
              for x in (0.025, 1.376) for y in (0.025, 0.725)]
    parts = []
    for start, size in boxes:
        part = box(size)
        part.apply_translation(start + size / 2)
        parts.append(part)
    mesh = concatenate(parts)
    return mesh.vertices, np.full_like(mesh.vertices, 180.), mesh.faces, np.zeros(len(mesh.faces), dtype=int)


def choose(data, budget=BUDGET, lock=None):
    return stand_ins.best_stand_in(*data, budget, PERMISSIVE, lock)


class StandInTests(unittest.TestCase):
    def test_floor_keeps_sheet_when_detached_flaps_exceed_budget(self):
        positions, sheet = grid(8)
        positions[:, 2] = np.sin(positions[:, 0]) * np.cos(positions[:, 1])
        flap_count = 7
        flap_extent = 8.0
        flap = np.array([[0., 0., 0.], [flap_extent, 0., 0.], [0., 0., flap_extent]])
        offsets = 2 * flap_extent * np.arange(1, flap_count + 1)
        flap_points = (flap + offsets[:, None, None] * [1., 0., 0.]).reshape(-1, 3)
        front = len(positions) + np.arange(len(flap_points)).reshape(-1, len(flap))
        positions = np.vstack((positions, flap_points))
        tris = np.vstack((sheet, front, front[:, ::-1]))
        rgb = np.full_like(positions, 180.)
        sheet_material, flap_material = 0, 1
        materials = np.repeat([sheet_material, flap_material], [len(sheet), 2 * flap_count])

        result = stand_ins.shape_at_floor(positions, rgb, tris, materials, PERMISSIVE)
        self.assertEqual(len(result.tris), stand_ins.BOX_TRIANGLES)
        np.testing.assert_array_equal(result.materials, sheet_material)

    def test_coloured_hem_keeps_the_front_outline(self):
        positions, tris = grid(SHEET_QUADS)
        u, v = positions[:, :2].T / SHEET_QUADS
        hem = np.clip(1 - v / HEM_WIDTH_FRACTION, 0, 1)
        positions[:, :2] = (positions[:, :2] / SHEET_QUADS - 0.5) * SHEET_SIZE
        positions[:, 2] = SHEET_WAVE_HEIGHT * np.sin(2 * np.pi * SHEET_WAVES * u) + HEM_HEIGHT * hem**2
        grey = stand_ins.RGB_MAX / 2 * (1 + hem * np.cos(2 * np.pi * HEM_STRIPES * u))
        rgb = np.broadcast_to(grey[:, None], positions.shape)
        materials = np.zeros(len(tris), dtype=int)
        result, _ = stand_ins.best_stand_in(positions, rgb, tris, materials, OUTLINE_BUDGET,
                                            REGULARIZE_LIGHT | PERMISSIVE, None)
        self.assertLessEqual(len(result.tris), OUTLINE_BUDGET)

        frame = OUTLINE_PIXELS / 2
        scale = OUTLINE_FRAME_FILL * OUTLINE_PIXELS / SHEET_SIZE
        camera = SimpleNamespace(project=lambda p: (frame + scale * p[0], frame - scale * p[1], -p[2]))
        masks = []
        for points, faces in ((positions, tris), (result.positions, result.tris)):
            image = Image.new('1', (OUTLINE_PIXELS, OUTLINE_PIXELS))
            gltf_preview.rasterize(image, camera, points, faces, lambda *_: (1, 1, 1))
            masks.append(np.asarray(image))
        source, simplified = masks
        iou = np.count_nonzero(source & simplified) / np.count_nonzero(source | simplified)
        self.assertGreaterEqual(iou, OUTLINE_IOU_MIN, f'front outline IoU {iou:.6f}')

    @needs_llvm
    def test_a_ray_sees_the_side_of_a_two_sided_face_it_meets(self):
        """With back colours beside the front ones, a ray from behind draws the back."""
        positions = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        rgb = np.tile([[255., 0., 0., 0., 0., 255.]], (4, 1))
        mesh = stand_ins.StandIn('source', positions, rgb, tris, np.zeros(2, dtype=int), None)
        query = ray_query.RayQuery(positions, tris)
        origins = np.array([[0.4, 0.6, 1.], [0.4, 0.6, -1.]])
        directions = np.array([[0., 0., -1.], [0., 0., 1.]])
        colours, covered = stand_ins._draw(mesh, query, origins, directions)
        assert covered.all()
        np.testing.assert_allclose(colours, [[1., 0., 0.], [0., 0., 1.]], atol=1e-6)

    @needs_llvm
    def test_plank_table(self):
        with patch.object(ray_query, 'VARIANT', 'llvm_ad_rgb'):
            candidate, rows = choose(table())
        assert candidate.kind == 'plane'
        assert rows[1]['error'] < rows[0]['error']
        assert len(candidate.tris) <= BUDGET
        top = candidate.positions[candidate.positions[:, 2] > 1.]
        assert np.ptp(top[:, 0]) >= 1.451 - 1e-6
        assert np.ptp(top[:, 1]) >= 0.8


    def test_plank_table_with_leg_flap_offers_plane(self):
        points, _, tris, materials = table()
        leg_corner = 0.025
        edge = np.flatnonzero(np.isclose(points[:, :2], leg_corner).all(axis=1))
        assert len(edge) == 2
        tip = points[edge].mean(axis=0)
        tip[0] -= leg_corner
        flap = np.r_[edge, len(points)]
        points = np.vstack((points, tip))
        tris = np.vstack((tris, flap, flap[::-1]))
        flap_material = materials.max() + 1
        materials = np.r_[materials, flap_material, flap_material]
        data = points, np.full_like(points, 180.), tris, materials

        with patch.object(stand_ins, 'view_error', return_value=0.) as score:
            _, rows = choose(data)

        assert [row['kind'] for row in rows] == ['regular', 'plane']
        plane = score.call_args.args[1]
        assert np.count_nonzero(plane.materials == flap_material) == 2


    def test_organic_regular_is_identical_and_unscored(self):
        from itertools import product

        points = np.array(list(product((-1., 0., 1.), repeat=3)))
        points = points[np.any(points, axis=1)]
        points /= np.linalg.norm(points, axis=1, keepdims=True)
        tris = ConvexHull(points).simplices
        rgb, materials = np.full_like(points, 180.), np.zeros(len(tris), dtype=int)
        budget = 40
        expected = simplify_with_update(points, rgb, tris, budget, stand_ins.COLOUR_WEIGHT, PERMISSIVE, vertex_lock=None)
        with patch.object(stand_ins, 'view_error', side_effect=AssertionError('unexpected scoring')):
            result, rows = choose((points, rgb, tris, materials), budget)
        assert result.kind == 'regular'
        for actual, wanted in zip((result.positions, result.rgb, result.tris, result.kept), expected):
            assert actual.tobytes() == wanted.tobytes()
        assert rows == [dict(kind='regular', triangles=len(result.tris), error=None, chosen=True)]


    def test_lock_disallows_plane(self):
        data = table()
        lock = np.zeros(len(data[0]), dtype=bool)
        lock[0] = True
        assert stand_ins.plane(*data, BUDGET, PERMISSIVE, lock) is None
        with patch.object(stand_ins, 'view_error', side_effect=AssertionError('unexpected scoring')):
            assert choose(data, lock=lock)[0].kind == 'regular'


    def test_rectangles_over_budget(self):
        assert stand_ins.plane(*table(), 2, PERMISSIVE, None) is None


    def test_plate_edge_can_join_without_nearby_corners(self):
        wide, narrow = box([1., 1., 0.01]), box([0.2, 1., 0.01])
        narrow.apply_translation([0., 1.001, 0.])
        mesh = concatenate([wide, narrow])
        candidate = stand_ins.plane(mesh.vertices, np.full_like(mesh.vertices, 180.), mesh.faces,
            np.zeros(len(mesh.faces), dtype=int), len(stand_ins.RECTANGLE_TRIS), PERMISSIVE, None)
        assert candidate is not None


    @needs_llvm
    def test_self_and_hole_error(self):
        p, c, t, m = table()
        source = stand_ins.StandIn('source', p, c, t, m, None)
        hole = stand_ins.StandIn('hole', p, c, t[12:], m[12:], None)
        with patch.object(ray_query, 'VARIANT', 'llvm_ad_rgb'):
            assert stand_ins.view_error(source, source) == 0.
            assert stand_ins.view_error(source, hole) > 0.


    @needs_llvm
    def test_shared_copies(self):
        p, c, t, m = table()
        offset = np.array([4., 0., 0.])
        pos, rgb = np.concatenate([p, p + offset]), np.concatenate([c, c])
        tris, labels = np.concatenate([t, t + len(p)]), np.concatenate([m, m])
        owners = np.repeat([0, 1], len(t))
        shapes = []
        report = {}
        rule = {"match": {"object": "*"}, "seam": "free"}
        allocation = Allocation(tri_o=owners, object_names=("table_a", "table_b"), meshes=(rule,),
                                shapes=shapes, report=report)
        with patch.object(ray_query, 'VARIANT', 'llvm_ad_rgb'):
            _, _, rest, _ = simplify(pos, rgb, tris, labels, len(tris), colour_deviation=1, allocation=allocation)
        assert not len(rest)
        assert len(shapes) == 1
        [row] = report['meshes']
        [chosen] = [candidate for candidate in row['stand_ins'] if candidate['chosen']]
        copies = shapes[0]['copies']
        np.testing.assert_allclose(copies[1][1][0] - copies[0][1][0], np.broadcast_to(offset, copies[0][1][0].shape), atol=1e-6)
        assert all(len(lit[2]) == chosen['triangles'] for _, lit in copies)

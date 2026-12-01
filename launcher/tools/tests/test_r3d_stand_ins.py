"""Synthetic carved shapes for candidate choice, seam locks and isolated-view scoring."""

import pathlib
import sys
import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial import ConvexHull

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import ray_query
from r3d.meshopt import PERMISSIVE, simplify_with_update
from r3d.objects import stand_ins
from r3d.simplify import Allocation, simplify
from tests.soup import box, concatenate
from tests.r3d_env import needs_llvm  # noqa: E402

BUDGET = 24
WEIGHT = 0.01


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
    return stand_ins.best_stand_in(*data, budget, WEIGHT, PERMISSIVE, lock)


class StandInTests(unittest.TestCase):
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


    def test_organic_regular_is_identical_and_unscored(self):
        from itertools import product

        points = np.array(list(product((-1., 0., 1.), repeat=3)))
        points = points[np.any(points, axis=1)]
        points /= np.linalg.norm(points, axis=1, keepdims=True)
        tris = ConvexHull(points).simplices
        rgb, materials = np.full_like(points, 180.), np.zeros(len(tris), dtype=int)
        budget = 40
        expected = simplify_with_update(points, rgb, tris, budget, WEIGHT, PERMISSIVE, vertex_lock=None)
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
        assert stand_ins.plane(*data, BUDGET, WEIGHT, PERMISSIVE, lock) is None
        with patch.object(stand_ins, 'view_error', side_effect=AssertionError('unexpected scoring')):
            assert choose(data, lock=lock)[0].kind == 'regular'


    def test_rectangles_over_budget(self):
        assert stand_ins.plane(*table(), 2, WEIGHT, PERMISSIVE, None) is None


    def test_plate_edge_can_join_without_nearby_corners(self):
        wide, narrow = box([1., 1., 0.01]), box([0.2, 1., 0.01])
        narrow.apply_translation([0., 1.001, 0.])
        mesh = concatenate([wide, narrow])
        candidate = stand_ins.plane(mesh.vertices, np.full_like(mesh.vertices, 180.), mesh.faces,
            np.zeros(len(mesh.faces), dtype=int), len(stand_ins.RECTANGLE_TRIS), WEIGHT, PERMISSIVE, None)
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

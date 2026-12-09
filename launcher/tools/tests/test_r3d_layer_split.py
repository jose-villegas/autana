"""Partial layers subtract only the area a nearer face draws."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from test_r3d_stacked_copies import SIDE, TOLERANCE, squares
from r3d import mesh_import
from r3d.depth_code import inverse_depth_step
from r3d.geometry import triangle_areas
from r3d.import_settings import albedo_jobs, load_import_settings
from r3d.process_budget import StepRecorder

FRONT = TOLERANCE / 2
HALF = SIDE / 2
GROUND = Path(__file__).resolve().parents[2] / "demo/bistro/ground.import.toml"


def shifted(shift, height=FRONT):
    points, faces, objects = squares(0, height)
    points[faces[objects == 1].min():, 0] += shift
    return points, faces, objects


def split(scene):
    from r3d.objects.layer_split import split_layers

    return split_layers(*scene, TOLERANCE)


class LayerSplitTests(unittest.TestCase):
    def test_partial_overlap_preserves_exact_uncovered_area(self):
        points, faces, objects = shifted(HALF)
        result = split((points, faces, objects))
        self.assertEqual(result.replaced.tolist(), [0, 1])
        pieces = result.barycentrics @ points[faces[result.parents]]
        indices = np.arange(pieces.size // 3).reshape(-1, 3)
        self.assertAlmostEqual(triangle_areas(pieces.reshape(-1, 3), indices).sum(), SIDE * HALF)
        self.assertAlmostEqual(result.coverage[0].area, SIDE * HALF)
        self.assertEqual(result.coverage[0].cover, 1)

    def test_whole_object_keeps_all_faces(self):
        result = split(squares(0, FRONT))
        self.assertEqual(len(result.replaced), 0)
        self.assertEqual(result.kept_whole[0].cover, 1)
        self.assertAlmostEqual(result.kept_whole[0].area, SIDE ** 2)
        self.assertFalse(result.kept_whole[0].coincident)

    def test_coincident_whole_object_is_marked(self):
        result = split(squares(0, 0))
        self.assertEqual(len(result.replaced), 0)
        self.assertTrue(result.kept_whole[1].coincident)

    def test_layer_beyond_gap_is_untouched(self):
        self.assertEqual(len(split(shifted(HALF, 2 * TOLERANCE)).replaced), 0)

    def test_derived_gap_cuts_layers_that_tie_at_the_far_corner(self):
        from r3d.objects.layer_split import layer_gap, split_layers

        near = 1.0
        closest, farthest = SIDE, 15 * SIDE
        points, faces, objects = shifted(HALF)
        region = (0, 0, closest), (HALF, HALF, farthest)
        self.assertLess(inverse_depth_step(closest, near), FRONT)
        self.assertLess(FRONT, inverse_depth_step(farthest, near))
        gap = layer_gap(points[faces], region, near)
        self.assertEqual(split_layers(points, faces, objects, gap).replaced.tolist(), [0, 1])
        clamped = layer_gap(points[faces], region, near, far=closest)
        self.assertEqual(len(split_layers(points, faces, objects, clamped).replaced), 0)

    def test_opposite_winding_is_untouched(self):
        points, faces, objects = shifted(HALF)
        faces[objects == 1] = faces[objects == 1, ::-1]
        self.assertEqual(len(split((points, faces, objects)).replaced), 0)

    def test_uncovered_sliver_does_not_become_a_triangle(self):
        from r3d.objects.layer_split import MIN_PIECE_AREA

        result = split(shifted(MIN_PIECE_AREA / (2 * SIDE)))
        self.assertEqual(len(result.barycentrics), 0)

    def test_piece_attributes_interpolate_from_parent(self):
        from r3d.mesh_source import with_layer_pieces

        points, faces, objects = shifted(HALF)
        uv = points[:, :2] / SIDE
        colours = np.column_stack((uv, np.full(len(uv), 0.5)))
        normals = np.broadcast_to(np.eye(3), (len(faces), 3, 3))
        src = SimpleNamespace(p=points, tri_v=faces, tri_o=objects, tri_m=objects, tri_t=faces,
                              uv=uv, colors=colours, corner_normals=normals)
        result = split((points, faces, objects))
        updated = with_layer_pieces(src, result)
        piece_rows = slice(-len(result.parents), None)
        vertex_rows = updated.tri_v[piece_rows]
        uv_rows = updated.tri_t[piece_rows]
        np.testing.assert_allclose(updated.uv[uv_rows], updated.p[vertex_rows, :2] / SIDE)
        np.testing.assert_allclose(updated.colors[vertex_rows, :2], updated.uv[uv_rows])
        np.testing.assert_allclose(updated.corner_normals[piece_rows], result.barycentrics @ normals[result.parents])
        np.testing.assert_array_equal(updated.tri_o[piece_rows], objects[result.parents])

    def test_importer_records_split_after_stacked_copies(self):
        job, = albedo_jobs(load_import_settings(GROUND))
        recorder = StepRecorder(probe=lambda _: (None, None))
        with patch.object(mesh_import, "log"):
            mesh_import.bake_geometry(job, None, recorder)
        steps = [row["step"] for row in recorder.rows]
        self.assertEqual(steps[steps.index("stacked copies") + 1], "layer split")

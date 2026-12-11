"""Partial layers subtract only the area a nearer face draws."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from test_r3d_stacked_copies import SIDE, TOLERANCE, squares
from r3d import mesh_import
from r3d.geometry import BOX_FACES, triangle_areas
from r3d.import_settings import albedo_jobs, load_import_settings
from r3d.process_budget import StepRecorder
from tests.r3d_env import needs_llvm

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

    def test_gap_grows_with_distance_from_the_camera_region_above_its_floor(self):
        from r3d.objects.layer_split import LAYER_GAP_FLOOR, LAYER_GAP_SHARE, layer_gap

        points, faces, _ = squares(0, 0)
        corners = points[faces]
        inside = (corners.min(axis=(0, 1)), corners.max(axis=(0, 1)))
        np.testing.assert_allclose(layer_gap(corners, inside), LAYER_GAP_FLOOR)
        far = 1000 * LAYER_GAP_FLOOR / LAYER_GAP_SHARE
        top = corners[..., 2].max()
        region = ((-1e9, -1e9, top + far), (1e9, 1e9, top + 2 * far))
        np.testing.assert_allclose(layer_gap(corners, region), LAYER_GAP_SHARE * far)

    def test_opposite_winding_is_untouched(self):
        points, faces, objects = shifted(HALF)
        faces[objects == 1] = faces[objects == 1, ::-1]
        self.assertEqual(len(split((points, faces, objects)).replaced), 0)

    def test_uncovered_sliver_does_not_become_a_triangle(self):
        from r3d.objects.layer_split import MIN_PIECE_AREA

        result = split(shifted(MIN_PIECE_AREA / (2 * SIDE)))
        self.assertEqual(len(result.barycentrics), 0)

    def test_a_sliver_beside_a_full_piece_is_dropped_and_the_face_still_cut(self):
        from r3d.objects.layer_split import MIN_PIECE_AREA, split_layers

        # The cover's corner sits a hair inside the face's edge, so triangulating the rest leaves a sliver there.
        points = np.array([[0, 0, 0], [SIDE, 0, 0], [0, SIDE, 0],
                           [HALF, MIN_PIECE_AREA / SIDE ** 2, FRONT], [SIDE, SIDE, FRONT], [-SIDE, SIDE, FRONT]])
        result = split_layers(points, np.array([[0, 1, 2], [3, 4, 5]]), np.array([0, 1]), TOLERANCE)
        self.assertEqual(result.replaced.tolist(), [0])
        pieces = result.barycentrics @ points[[[0, 1, 2]]][0]
        areas = triangle_areas(pieces.reshape(-1, 3), np.arange(pieces.size // 3).reshape(-1, 3))
        self.assertTrue((areas >= MIN_PIECE_AREA).all())
        self.assertAlmostEqual(areas.sum(), SIDE * SIDE / 2 - result.coverage[0].area, delta=MIN_PIECE_AREA)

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

    @needs_llvm
    def test_importer_never_cuts_a_copy_it_shares_and_cuts_a_lone_object_beside_it(self):
        from test_impostor import BOX, BEYOND_LADDER_REGION, plate

        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="layer-split-")))
        slab = BOX * [SIDE, SIDE, SIDE / 1024]
        cover, cover_faces = plate(4.5 * SIDE, SIDE, 2 * SIDE)
        lone, lone_faces = plate(SIDE, SIDE, SIDE / 1024)
        lines, base = ["mtllib source.mtl"], 1
        for name, (p, t) in {"first": (slab, BOX_FACES), "second": (slab + [2 * SIDE, 0, 0], BOX_FACES),
                             "lone": (lone + [4 * SIDE, 0, 0], lone_faces),
                             "cover": (cover, cover_faces)}.items():
            lines += [f"o {name}", "usemtl solid"] + ["v " + " ".join(map(str, row)) for row in p]
            lines += ["f " + " ".join(str(base + i) for i in tri) for tri in t]
            base += len(p)
        (root / "source.mtl").write_text("newmtl solid\nKd 0.5 0.5 0.5\n")
        (root / "source.obj").write_text("\n".join(lines))
        (root / "mesh.import.toml").write_text(
            '[source]\npath = "source.obj"\ncredit = "synthetic"\n[output]\n'
            '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'
            'simplify = { dense_edge = 8.0, seal_seams = false, colour_deviation = 1.0 }\n'
            '[[variants]]\nname = "mesh"\ntriangles = 96\n')
        job, = albedo_jobs(load_import_settings(root / "mesh.import.toml"))
        camera = SimpleNamespace(half_fov_short_tan=0.5, near_z=0.1, region=BEYOND_LADDER_REGION)
        scene = SimpleNamespace(camera=SimpleNamespace(component=camera), region=BEYOND_LADDER_REGION)
        recorder = StepRecorder(probe=lambda _: (None, None))
        with patch.object(mesh_import, "log"):
            geometry = mesh_import.bake_geometry(job, scene, recorder, carve=True)
        split_row, = [row for row in recorder.rows if row["step"] == "layer split"]
        shape, = geometry.shapes
        self.assertEqual(len(shape["copies"]), 2)
        self.assertGreater(split_row["faces_cut"], 0)

    def test_importer_records_split_after_stacked_copies(self):
        job, = albedo_jobs(load_import_settings(GROUND))
        recorder = StepRecorder(probe=lambda _: (None, None))
        with patch.object(mesh_import, "log"):
            mesh_import.bake_geometry(job, None, recorder)
        steps = [row["step"] for row in recorder.rows]
        self.assertEqual(steps[steps.index("stacked copies") + 1], "layer split")

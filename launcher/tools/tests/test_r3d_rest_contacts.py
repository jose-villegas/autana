"""Rest contact geometry through the real simplifier and allocator."""

import pathlib
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import mesh_import
from r3d.import_settings import albedo_jobs, load_import_settings
from r3d.lit_mesh import write_lit_mesh
from r3d.geometry import bounds_diagonal, edge_uses, weld_map
from r3d.repair import seal_tolerance
from r3d.objects.contact import classify_contacts, contact_graph
from r3d.objects.skirts import TRIANGLES_PER_QUAD, append_skirts, skirt_edges
from r3d.ray_query import RayQuery
from r3d.simplify import Allocation, simplify
from soup import box, concatenate, subdivided
from test_r3d_import import write_import
from tests.r3d_env import needs_llvm


NAMES = ("left", "right")
GAP = seal_tolerance() / 2
FLOOR_SHIFT = 3 * seal_tolerance()
LEFT_RGB = (60, 100, 140)
RIGHT_RGB = (150, 100, 50)


def open_box(extents, centre, axis, opening):
    part = box(extents)
    part.apply_translation(centre)
    part.faces = part.faces[~np.all(part.vertices[part.faces, axis] == opening, axis=1)]
    return part


def seam_boxes():
    return (open_box((2, 2, 2), (-1, 0, 0), 0, 0),
            open_box((2, 2, 2), (1 + GAP, 0, 0), 0, (1 + GAP) - 1))


def partial_contact_boxes():
    support = box((4, 6, 2))
    support.apply_translation((-2, 0, -1))
    return support, open_box((2, 2, 2), (1, 0, 1), 2, 0)


def simplify_boxes(parts, colours, *, extra_faces=0, budget=None):
    mesh = concatenate(parts)
    owners = np.repeat(np.arange(len(parts)), [len(part.faces) for part in parts])
    rgb = np.repeat(colours, [len(part.vertices) for part in parts], axis=0).astype(float)
    report = {}
    budget = len(mesh.faces) + extra_faces if budget is None else budget
    p, c, t, m = simplify(mesh.vertices, rgb, mesh.faces, owners, budget,
                          colour_deviation=1, allocation=Allocation(tri_o=owners, object_names=NAMES, report=report))
    return p, c, t, m, report


class RestContactTests(unittest.TestCase):
    def test_open_boxes_share_one_unlocked_pass(self):
        p, _, t, materials, report = simplify_boxes(seam_boxes(), (LEFT_RGB, LEFT_RGB))
        self.assertEqual([row["objects"] for row in report["passes"]], [list(NAMES)])
        self.assertEqual(report["passes"][0]["locked_vertices"], 0)
        sides = [p[np.unique(t[materials == i])] for i in range(len(NAMES))]
        self.assertEqual(len(set(map(tuple, sides[0])) & set(map(tuple, sides[1]))), 4)
        self.assertFalse(np.any(p[:, 0] == GAP))

        dense = seam_boxes()
        for part in dense:
            part.vertices, part.faces = subdivided(part.vertices, part.faces)
        limit = sum(len(part.faces) for part in dense) // 2
        p, _, t, _, report = simplify_boxes(dense, (LEFT_RGB, LEFT_RGB), budget=limit)
        self.assertEqual([row["objects"] for row in report["passes"]], [list(NAMES)])
        self.assertEqual(report["passes"][0]["locked_vertices"], 0)
        self.assertLessEqual(len(t), limit)
        _, welded = weld_map(p, tolerance=None)
        self.assertTrue(np.all(edge_uses(welded[t])[2] == 2))

    def test_snap_keeps_distinct_colours(self):
        p, c, _, _, _ = simplify_boxes(seam_boxes(), (LEFT_RGB, RIGHT_RGB))
        at_seam = p[:, 0] == 0
        for corner in np.unique(p[at_seam], axis=0):
            self.assertCountEqual(map(tuple, c[np.all(p == corner, axis=1)]), (LEFT_RGB, RIGHT_RGB))
        self.assertEqual(at_seam.sum(), 8)

    def test_partial_contact_adds_only_the_inward_skirt(self):
        support, upright = partial_contact_boxes()
        p, c, t, m, report = simplify_boxes((support, upright), (LEFT_RGB, RIGHT_RGB), extra_faces=TRIANGLES_PER_QUAD)
        source_count = len(upright.faces)
        self.assertEqual(report["object_triangles"][1], source_count)
        self.assertEqual(report["rest_contacts"]["skirt_triangles"], TRIANGLES_PER_QUAD)
        self.assertEqual(sum(row["output_triangles"] for row in report["passes"]), len(t) - TRIANGLES_PER_QUAD)
        self.assertEqual(sum(row["budget"] for row in report["passes"]), report["rest_budget"])
        faces = t[m == 1]
        skirts = faces[np.any(p[faces, 2] < 0, axis=1)]
        self.assertEqual(len(skirts), TRIANGLES_PER_QUAD)
        np.testing.assert_array_equal(np.unique(p[skirts, 0]), (0,))
        np.testing.assert_array_equal(np.unique(p[skirts, 2]), (-seal_tolerance(), 0))
        np.testing.assert_array_equal(np.unique(c[skirts].reshape(-1, 3), axis=0), [RIGHT_RGB])
        a, b, d = p[skirts].transpose(1, 0, 2)
        self.assertTrue(np.all(np.cross(b - a, d - a)[:, 0] < 0))

    def test_bake_geometry_writes_partial_contact_skirt(self):
        parts = partial_contact_boxes()
        mesh = concatenate(parts)
        budget = len(mesh.faces) + TRIANGLES_PER_QUAD
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path = write_import(root, output="[output]\n",
                                body=f"[geometry]\nsimplify = {{ dense_edge = {bounds_diagonal(mesh.vertices)}, "
                                     f"seal_seams = true, colour_deviation = 1.0 }}\n[[variants]]\nname = 'rest'\ntriangles = {budget}\n")
            rows = ["mtllib m.mtl", *("v %s %s %s" % tuple(point) for point in mesh.vertices)]
            offset = 0
            for name, part in zip(NAMES, parts):
                rows.extend((f"o {name}", "usemtl m"))
                rows.extend("f %s %s %s" % tuple(face) for face in mesh.faces[offset:offset + len(part.faces)] + 1)
                offset += len(part.faces)
            (root / "m.obj").write_text("\n".join(rows) + "\n")
            job, = albedo_jobs(load_import_settings(path))
            geometry = mesh_import.bake_geometry(job, None)
            written = write_lit_mesh(root, job.asset_name, geometry.positions, geometry.rgb, geometry.tris,
                                     geometry.tri_double, **geometry.scale)
            self.assertEqual(geometry.mesh_report["rest_contacts"]["skirt_triangles"], TRIANGLES_PER_QUAD)
            self.assertEqual(len(written.tris), budget)

    @needs_llvm
    def test_skirt_closes_floor_slit_from_the_front(self):
        points = np.array([[-1, 0, 0], [1, 0, 0], [0, 0, 1],
                           [-2, -2, 0], [2, -2, 0], [0, 2, 0]], dtype=float)
        faces = np.array([[0, 1, 2], [3, 4, 5]])
        owners = np.arange(len(faces))
        colours = np.zeros_like(points)
        target = np.array([0.25, 0, -FLOOR_SHIFT / 2])
        directions = np.array([[0, 1, 0], [0.5, 1, 0]])
        origins = target - directions
        opened = points.copy()
        opened[faces[1], 2] -= FLOOR_SHIFT
        transforms = (np.eye(3), np.diag([-1, 1, 1]), np.roll(np.eye(3), 1, axis=1))
        for transform in transforms:
            with self.subTest(transform=transform.tolist()):
                source, simplified = points @ transform, opened @ transform
                wound = faces if np.linalg.det(transform) > 0 else faces[:, ::-1]
                links = contact_graph(source, wound, owners)
                _, partners = classify_contacts(source, wound, owners, links, seal_tolerance())
                borders = skirt_edges(simplified, wound, owners, partners)
                p, _, t, _ = append_skirts(simplified, colours, wound, owners, borders)
                eyes, rays = origins @ transform, directions @ transform
                self.assertFalse(RayQuery(simplified, wound).first_hits(eyes, rays)[0].any())
                hit, _, ids = RayQuery(p, t).first_hits(eyes, rays)
                self.assertTrue(hit.all(), "rays passed through the slit")
                self.assertTrue(np.all(ids >= len(faces)))
                a, b, c = p[t[ids]].transpose(1, 0, 2)
                self.assertTrue(np.all(np.sum(np.cross(b - a, c - a) * rays, axis=1) < 0))

    def test_folded_snap_is_rejected_and_locked(self):
        left, right = seam_boxes()
        corner, = np.flatnonzero(np.all(right.vertices == [GAP, -1, -1], axis=1))
        end = len(right.vertices)
        right.vertices = np.vstack((right.vertices, [[GAP / 2, -2, -1], [GAP / 2, -1, -1]]))
        right.faces = np.vstack((right.faces, [corner, end, end + 1]))
        # Leave room for the contact edges around the extra triangle.
        p, _, _, _, report = simplify_boxes((left, right), (LEFT_RGB, RIGHT_RGB), extra_faces=2 * TRIANGLES_PER_QUAD)
        self.assertTrue(np.any(np.all(p == [GAP, -1, -1], axis=1)))
        self.assertGreaterEqual(sum(row["locked_vertices"] for row in report["passes"]), 2)

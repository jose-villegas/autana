"""Rest contact geometry through the real simplifier and allocator."""

import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.geometry import edge_uses, weld_map
from r3d.repair import seal_tolerance
from r3d.objects.skirts import TRIANGLES_PER_QUAD
from r3d.simplify import Allocation, simplify
from soup import box, concatenate, subdivided


NAMES = ("left", "right")
GAP = seal_tolerance() / 2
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
        support = box((4, 6, 2))
        support.apply_translation((-2, 0, -1))
        upright = open_box((2, 2, 2), (1, 0, 1), 2, 0)
        p, c, t, m, report = simplify_boxes((support, upright), (LEFT_RGB, RIGHT_RGB), extra_faces=2)
        source_count = len(upright.faces)
        self.assertEqual(report["object_triangles"][1], source_count + 2)
        self.assertEqual(sum(row["budget"] for row in report["passes"]), len(t))
        faces = t[m == 1]
        skirts = faces[np.any(p[faces, 0] == seal_tolerance(), axis=1)]
        self.assertEqual(len(skirts), 2)
        np.testing.assert_array_equal(np.unique(p[skirts, 0]), (0, seal_tolerance()))
        np.testing.assert_array_equal(np.unique(p[skirts, 2]), (0,))
        np.testing.assert_array_equal(np.unique(c[skirts].reshape(-1, 3), axis=0), [RIGHT_RGB])
        a, b, d = p[skirts].transpose(1, 0, 2)
        self.assertTrue(np.all(np.cross(b - a, d - a)[:, 2] < 0))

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

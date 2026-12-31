"""A colour per side of a coarse cluster's folded corners (r3d/lod/side_colours.py)."""
import pathlib
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import lit_mesh, morph_asset
from r3d.lod import seen_triangles as cull
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import read_targets
from r3d.lod.side_colours import corner_sides, finest_colours, split_sides
from r3d.mesh_asset import LOD_NONE

SIDE = 16
LIT, DARK = np.array([200.0, 60.0, 50.0]), np.array([60.0, 18.0, 15.0])


def sheet(under=DARK):
    """A thin closed sheet with a baked hierarchy: a LIT top and an `under` coloured underside on one rim."""
    y, x = np.mgrid[:SIDE + 1, :SIDE + 1].reshape(2, -1)
    rim = (x == 0) | (y == 0) | (x == SIDE) | (y == SIDE)
    top = np.stack([x * 4.0, y * 4.0, np.where(rim, 0.0, 0.5)], axis=1)
    at = np.arange(SIDE * (SIDE + 1)).reshape(SIDE, SIDE + 1)[:, :-1].reshape(-1)
    faces = np.concatenate([np.stack([at, at + 1, at + SIDE + 2], 1), np.stack([at, at + SIDE + 2, at + SIDE + 1], 1)])
    points = np.concatenate([top, top * [1, 1, -1]])
    colours = np.concatenate([np.tile(LIT, (len(top), 1)), np.tile(under, (len(top), 1))])
    tris = np.concatenate([faces, faces[:, ::-1] + len(top)])
    return bake_lit_mesh(points, colours, tris, np.zeros(len(tris), dtype=int), lod=True)


def coarse_faces(mesh):
    """(corner positions, corner colours, whether it faces up) of the coarse triangles that have an area."""
    rows = ~np.repeat(lit_mesh.finest(mesh), [cluster[3] for cluster in mesh.clusters])
    tris = np.asarray(mesh.tris)[rows]
    p = np.asarray(mesh.pos, dtype=float)[tris]
    normals = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    drawn = normals.any(axis=1)
    return p[drawn], np.asarray(mesh.rgb, dtype=float)[tris[drawn]], normals[drawn, 2] > 0


def worst_error(mesh):
    _, colours, up = coarse_faces(mesh)
    return np.abs(colours - np.where(up[:, None, None], LIT, DARK)).max()


class SideColoursTest(unittest.TestCase):
    def test_each_side_of_a_fold_shows_its_own_colour(self):
        mesh = sheet()
        self.assertGreater(worst_error(mesh), 40)
        split_sides(mesh, finest_colours(mesh))
        self.assertLess(worst_error(mesh), 4)

    def test_only_vertices_are_added(self):
        mesh = sheet()
        before, lod, clusters = coarse_faces(mesh)[0], list(mesh.lod), [c[2:4] for c in mesh.clusters]
        split_sides(mesh, finest_colours(mesh))
        np.testing.assert_array_equal(coarse_faces(mesh)[0], before)
        self.assertEqual((list(mesh.lod), [c[2:4] for c in mesh.clusters]), (lod, clusters))

    def test_a_rim_row_blends_toward_its_own_sides_colour(self):
        mesh = sheet()
        split_sides(mesh, finest_colours(mesh))
        _, landing = read_targets(mesh)
        rgb, rim, wrong = np.asarray(mesh.rgb, dtype=float), np.asarray(mesh.pos)[:, 2] == 0, []
        for (first, count, *_), (_, parent) in zip(mesh.clusters, mesh.lod):
            for row in np.arange(first, first + count)[rim[first:first + count]] if parent != LOD_NONE else ():
                triangle, one, two = landing[row]
                weights = np.array([one, two, morph_asset.WEIGHT_WHOLE - one - two]) / morph_asset.WEIGHT_WHOLE
                wrong.append(np.abs(weights @ rgb[mesh.tris[triangle]] - rgb[row]).max())
        self.assertGreater(len(wrong), 100)
        self.assertLess(max(wrong), 6)

    def test_a_face_without_area_is_no_side(self):
        up, down, none = [0.0, 0.0, 1.0], [0.0, 0.0, -1.0], [0.0, 0.0, 0.0]
        tris = np.array([[0, 1, 1], [0, 1, 2], [0, 2, 1]])
        sided, source = corner_sides(tris, np.array([none, up, down]))
        np.testing.assert_array_equal(sided[:2], tris[:2])
        np.testing.assert_array_equal(source[sided[2]], tris[2])
        self.assertEqual(source.tolist(), [0, 1, 2, 0, 1, 2])
        flat, source = corner_sides(tris[:2], np.array([none, up]))
        np.testing.assert_array_equal(flat, tris[:2])
        self.assertEqual(len(source), 3)

    def test_no_more_corners_split_than_the_format_has_room_for(self):
        for room in (0, 3):
            mesh = sheet()
            count = len(mesh.pos)
            with self.subTest(room=room), mock.patch.object(lit_mesh, "MAX_VERTICES", count + room):
                split_sides(mesh, finest_colours(mesh))
            self.assertEqual(len(mesh.pos), count + room)

    def test_sides_of_one_colour_leave_the_mesh_as_it_was(self):
        mesh = sheet(under=LIT)
        pos, rgb, tris = mesh.pos.copy(), mesh.rgb.copy(), mesh.tris.copy()
        split_sides(mesh, finest_colours(mesh))
        for now, was in ((mesh.pos, pos), (mesh.rgb, rgb), (mesh.tris, tris)):
            np.testing.assert_array_equal(now, was)

    def test_the_cut_of_unseen_triangles_splits_the_rests_sides(self):
        def plan(meshes, *_):
            return cull.Cut([(mesh, np.ones(len(mesh.tris), dtype=bool)) for mesh in meshes], [], np.zeros((0, 3, 3)),
                            np.ones(sum(lit_mesh.finest_count(mesh) for mesh in meshes), dtype=bool))

        with mock.patch.object(cull, "plan_cut", side_effect=plan):
            rest, _ = cull.cull_scene(lit_mesh.bundle_entries("sheet", sheet(), None), [], [], None, None)
        self.assertLess(worst_error(lit_mesh.read_bundle_mesh(rest, "sheet")), 4)


if __name__ == "__main__":
    unittest.main()
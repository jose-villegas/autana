"""Triangle visibility from free-space probes and the levels rebuild's cut of the rest and copy shapes."""

import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import lcol_asset, lit_mesh, mesh_bundle, morph_asset
from r3d.geometry import face_normals
from r3d.lit_mesh import MESHLET_TRIANGLES, finest_triangles, read_rest_mesh, rest_bundle_entries
from r3d.lod import seen_triangles as cull
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.levels_stage import levels
from r3d.lod.morph import morph_blob
from tests.r3d_env import needs_llvm
from test_mesh_bundle import bundle_fixture
from test_r3d_lod_bake import wavy_grid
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


def seen_mask(mask):
    """Seen counts whose kept() is `mask`."""
    return cull.Seen(np.asarray(mask, dtype=float), np.ones(len(mask)))


def finest(data):
    mesh = read_rest_mesh(*mesh_bundle.decode(data))
    q, _, tris, double, _ = finest_triangles(mesh)
    return q / mesh.position_scale, tris, double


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
    def test_no_free_space_probes_reports_the_region(self):
        points, tris = closed_box(4)
        with self.assertRaises(ValueError) as raised:
            cull.seen_rays(points, tris, np.zeros(len(tris), dtype=bool), CAMERA)
        self.assertIn(str(CAMERA[0]), str(raised.exception))

    def test_visible_walls_survive_but_inner_box_and_behind_wall_go(self):
        positions, tris, double = finest(enclosed_room())
        corners = positions[tris]
        walls = (np.abs(corners) == 4).all(axis=2).all(axis=1)
        outer = (np.abs(corners - [-2, 0, 0]) == 1).all(axis=2).all(axis=1)
        front = outer & (corners[:, :, 0] == -1).all(axis=1)
        seen = cull.seen_rays(positions, tris, double, CAMERA).kept()
        np.testing.assert_array_equal(seen, walls | front)

    def test_convex_edges_hide_the_inner_box(self):
        room, walls = closed_box(4)
        outer, shell = closed_box(1)
        inside, inner = closed_box(0.5)
        center = (-2, -2, -2)
        points = np.vstack((room, outer + center, inside + center))
        tris = np.vstack((walls[:, ::-1], shell + len(room), inner[:, ::-1] + len(room) + len(outer)))
        seen = cull.seen_rays(points, tris, np.zeros(len(tris), dtype=bool), CAMERA).kept()
        self.assertEqual(np.count_nonzero(seen[-len(inner):]), 0)

    def test_a_back_face_only_blocks_the_target_when_double_sided(self):
        points = np.array([[-1, -1, 2], [1, -1, 2], [0, 1, 2],
                           [-0.5, -0.5, 3], [0, 0.5, 3], [0.5, -0.5, 3],
                           [0, 2, 3]])
        tris = np.array([[0, 1, 2], [3, 4, 5], [5, 4, 6]])
        for two_sided in (False, True):
            with self.subTest(two_sided=two_sided):
                corners = points[tris]
                target = (corners[:, :, 2] == 3).all(axis=1) & (corners[:, :, 1].max(axis=1) == 0.5)
                seen = cull.seen_rays(points, tris, [two_sided, False, False], CAMERA).kept()
                self.assertEqual(seen[target].tolist(), [not two_sided])

    def test_coincident_sheet_keeps_the_face_toward_probes_in_either_order(self):
        room, walls = closed_box(4)
        corners = [[-1, -1, 2], [0, 1, 2], [1, -1, 2]]
        points = np.vstack((room, corners))
        front = len(room) + np.arange(len(corners))
        sheet = np.array([front, front[::-1]])
        for order in ([0, 1], [1, 0]):
            with self.subTest(order=order):
                tris = np.vstack((walls[:, ::-1], sheet[order]))
                seen = cull.seen_rays(points, tris, np.zeros(len(tris), dtype=bool), CAMERA).kept()
                self.assertEqual(seen[len(walls):].tolist(), [face == 0 for face in order])

    def test_a_plate_seen_only_through_a_crack_is_cut_and_a_strip_in_the_open_kept(self):
        room, walls = closed_box(4)
        gap = 0.0025
        floor = [[-4, -1, -4], [-gap, -1, -4], [-gap, -1, 4], [-4, -1, 4],
                 [gap, -1, -4], [4, -1, -4], [4, -1, 4], [gap, -1, 4]]
        plate = [[-4, -2, -4], [4, -2, -4], [4, -2, 4], [-4, -2, 4]]
        strip = [[-1, 0, 3.9], [1, 0, 3.9], [0, 0.1, 3.9]]
        points = np.vstack((room, floor, plate, strip))
        up = [[0, 2, 1], [0, 3, 2]]
        floor_tris = np.vstack((np.array(up) + len(room), np.array(up) + len(room) + 4))
        plate_tris = np.array(up) + len(room) + 8
        strip_tri = np.array([[2, 1, 0]]) + len(room) + 12
        tris = np.vstack((walls[:, ::-1], floor_tris, plate_tris, strip_tri))
        seen = cull.seen_rays(points, tris, np.zeros(len(tris), dtype=bool), CAMERA)
        plate_rows = len(walls) + len(floor_tris) + np.arange(len(plate_tris))
        self.assertTrue(np.all(seen.first[plate_rows] > 0), "the plate shows through the crack")
        self.assertEqual(seen.kept()[plate_rows].tolist(), [False, False])
        self.assertTrue(seen.kept()[len(walls):len(walls) + len(floor_tris)].all())
        self.assertTrue(seen.kept()[-1])

    def test_levels_cull_the_rest_and_preserve_copies(self):
        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(pathlib.Path(folder))
        parts, copies = mesh_bundle.decode(start)
        # The fixture's copy colours are per vertex, so use the smooth version of the same rest.
        positions, tris, _ = finest(enclosed_room())
        rest, _ = rest_bundle_entries(NAME, positions, np.full(positions.shape, 80), tris, np.zeros(len(tris), int))
        copies_assets = [row for row in parts if row[0] != job.asset_name]
        start = mesh_bundle.encode(copies_assets + rest, copies)
        data = start
        baseline = levels(data, NAME, True, MESHLET_TRIANGLES, start=start)
        culled = levels(data, NAME, True, MESHLET_TRIANGLES, start=start, camera=CAMERA)
        self.assertLess(len(finest(culled)[1]), len(finest(baseline)[1]))
        output, output_copies = mesh_bundle.decode(culled)
        self.assertEqual(output_copies, copies)
        self.assertEqual([row for row in output if row[0] in {key for key, _, _ in copies_assets}], copies_assets)


class CutClustersTests(unittest.TestCase):
    def test_levels_match_without_camera_when_all_triangles_are_seen(self):
        source = bake_lit_mesh(*wavy_grid())
        data = mesh_bundle.encode(lit_mesh.bundle_entries(NAME, source, morph_blob), [])
        options = dict(leaf_triangles=MESHLET_TRIANGLES)
        baseline = levels(data, NAME, True, MESHLET_TRIANGLES, **options)
        with (patch.object(cull, "seen_rays", side_effect=lambda p, t, d, c: seen_mask(np.ones(len(t), dtype=bool))),
              patch("r3d.lod.levels_stage.morph_blob", wraps=morph_blob) as build_morph):
            culled = levels(data, NAME, True, MESHLET_TRIANGLES, camera=CAMERA, **options)
        self.assertEqual(culled, baseline)
        self.assertEqual(build_morph.call_count, 1)

    def test_levels_keep_cluster_order_tree_and_group_pairs(self):
        source = bake_lit_mesh(*wavy_grid())
        data = mesh_bundle.encode(lit_mesh.bundle_entries(NAME, source, morph_blob), [])
        options = dict(leaf_triangles=MESHLET_TRIANGLES)
        baseline = read_rest_mesh(*mesh_bundle.decode(levels(data, NAME, True, MESHLET_TRIANGLES, **options)))
        with patch.object(cull, "seen_rays", side_effect=lambda p, t, d, c: seen_mask(np.arange(len(t)) % 2 == 0)):
            entries, copies = mesh_bundle.decode(levels(data, NAME, True, MESHLET_TRIANGLES, camera=CAMERA, **options))
        cut = read_rest_mesh(entries, copies)
        self.assertIn(morph_asset.name_for_mesh(NAME), {key for key, _, _ in entries})
        self.assertGreater(len(baseline.groups), 0)
        self.assertEqual(cut.lod, baseline.lod)
        np.testing.assert_array_equal(cut.groups[:, :-1], baseline.groups[:, :-1])
        self.assertEqual(len(cut.clusters), len(baseline.clusters))
        self.assertGreater(len(baseline.nodes), 1)
        self.assertEqual([(n["first"], n["count"], n["leaf"]) for n in cut.nodes],
                         [(n["first"], n["count"], n["leaf"]) for n in baseline.nodes])
        self.assertLess(lit_mesh.finest_count(cut), lit_mesh.finest_count(baseline))
        for fine, before, after in zip(lit_mesh.finest(baseline), baseline.clusters, cut.clusters):
            _, _, first, count, _, _, double = before
            _, _, cut_first, cut_count, _, _, cut_double = after
            self.assertEqual(cut_double, double)
            original = [tuple(row) for row in baseline.pos[baseline.tris[first:first + count]].reshape(count, -1)]
            kept = [tuple(row) for row in cut.pos[cut.tris[cut_first:cut_first + cut_count]].reshape(cut_count, -1)]
            self.assertTrue(kept)
            self.assertEqual(kept, [row for row in original if row in kept] if fine else original)

    def test_split_rest_keeps_hidden_clusters_largest_triangle_and_colours(self):
        part = np.array([[0., 0, 0], [2, 0, 0], [0, 2, 0], [0, -4, 0]])
        separation = 8
        points = np.concatenate([part, part + [separation, 0, 0]])
        tris = np.array([[0, 1, 2], [1, 0, 3], [4, 5, 6], [5, 4, 7]])
        double = np.array([False, False, True, True])
        for colour_kind, size in (("rgb", len(points)), ("face_colors", len(tris))):
            with self.subTest(colour_kind=colour_kind):
                front = np.arange(size * lit_mesh.RGB_CHANNELS).reshape(size, -1)
                back = 255 - front
                if colour_kind == "rgb":
                    source = lit_mesh.bake_lit_mesh(points, front, tris, double, back_rgb=back)
                else:
                    source = lit_mesh.bake_lit_mesh(points, None, tris, double, face_rgb=front, back_face_rgb=back)
                data = mesh_bundle.encode(lit_mesh.bundle_entries(NAME, source), [])

                def seen(pos, faces, sides, camera):
                    return seen_mask(~sides & (pos[faces, 1].max(axis=1) == part[:, 1].max()))

                with patch.object(lit_mesh, "MAX_VERTICES", len(part)):
                    reference, copies = mesh_bundle.decode(levels(data, NAME, False, MESHLET_TRIANGLES))
                    with patch.object(cull, "seen_rays", side_effect=seen) as query:
                        result, result_copies = mesh_bundle.decode(levels(data, NAME, False, MESHLET_TRIANGLES,
                                                                         camera=CAMERA))
                query.assert_called_once()
                self.assertEqual(len(query.call_args.args[1]), len(tris))
                parts = mesh_bundle.rest_parts(reference, copies)
                self.assertEqual(len(parts), 2)
                self.assertEqual(mesh_bundle.rest_parts(result, result_copies), parts)
                for name in parts:
                    before = lit_mesh.read_bundle_mesh(reference, name)
                    after = lit_mesh.read_bundle_mesh(result, name)
                    self.assertEqual(len(before.clusters), 1)
                    self.assertEqual(len(after.clusters), 1)
                    self.assertEqual(len(after.tris), 1)
                    _, areas = face_normals(before.pos, before.tris)
                    hidden = before.clusters[0][-1]
                    row = np.argmax(areas) if hidden else np.argmin(areas)
                    corners = before.tris[row]
                    used, _ = lit_mesh.local_vertices(before.tris[[row]])
                    np.testing.assert_array_equal(after.pos, before.pos[used])
                    np.testing.assert_array_equal(after.pos[after.tris[0]], before.pos[corners])
                    np.testing.assert_array_equal(after.clusters[0][4], after.pos.min(axis=0))
                    np.testing.assert_array_equal(after.clusters[0][5], after.pos.max(axis=0))
                    self.assertEqual(after.clusters[0][-1], hidden)
                    rows = used if colour_kind == "rgb" else [row]
                    np.testing.assert_array_equal(getattr(after, colour_kind), getattr(before, colour_kind)[rows])
                    back_attr = "back_" + colour_kind
                    if hidden:
                        np.testing.assert_array_equal(getattr(after, back_attr), getattr(before, back_attr)[rows])
                    else:
                        self.assertIsNone(getattr(after, back_attr))

    def test_an_emptied_cluster_keeps_its_best_seen_triangle_and_the_largest_on_a_tie(self):
        points = np.array([[0., 0, 0], [4, 0, 0], [0, 4, 0], [5, 0, 0], [5.5, 0, 0], [5, 0.5, 0]])
        tris = np.array([[0, 1, 2], [3, 4, 5]])
        for small_score, keeps_small in ((0.0, False), (0.002, True)):
            with self.subTest(small_score=small_score):
                mesh = lit_mesh.bake_lit_mesh(points, np.full(points.shape, 80), tris, np.zeros(len(tris), dtype=bool))
                _, areas = face_normals(mesh.pos, mesh.tris)
                small = areas < areas.max()
                corners = mesh.pos[mesh.tris[np.flatnonzero(small == keeps_small)[0]]].copy()
                cull.cut_clusters(mesh, cull.kept_rows(mesh, np.zeros(len(mesh.tris), dtype=bool),
                                                       np.where(small, small_score, 0.001)))
                self.assertEqual(len(mesh.tris), 1)
                np.testing.assert_array_equal(mesh.pos[mesh.tris[0]], corners)

    def test_a_copy_shape_keeps_what_any_copy_sees_and_cuts_what_every_copy_hides(self):
        quad = np.array([[0., 0, 0], [4, 0, 0], [0, 4, 0], [4, 4, 0]])
        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(pathlib.Path(folder), positions=quad, triangles=[[0, 1, 2], [2, 1, 3]])
        entries, copies = mesh_bundle.decode(start)
        shape = copies[0]["mesh"]
        self.assertEqual(copies[1]["mesh"], shape)
        before = lit_mesh.read_bundle_mesh(entries, shape)
        self.assertEqual(lit_mesh.finest_count(before), 2)

        def seen(points, faces, double, camera):
            first = np.ones(len(faces))
            # copies follow the rest, grouped by shape, each its shape's finest rows in order; the first shape's
            # row 0 shows in its second copy only
            first[-2 * len(copies):] = [0, 0, 1, 0, 0, 0]
            return cull.Seen(first, np.ones(len(faces)))

        with patch.object(cull, "seen_rays", side_effect=seen):
            result, result_copies = mesh_bundle.decode(levels(start, job.asset_name, False, MESHLET_TRIANGLES,
                                                              start=start, camera=CAMERA))
        self.assertEqual(result_copies, copies)
        after = lit_mesh.read_bundle_mesh(result, shape)
        self.assertEqual(len(after.tris), 1)
        np.testing.assert_array_equal(after.pos[after.tris[0]], before.pos[before.tris[0]])
        kept_vertices, _ = lit_mesh.local_vertices(before.tris[[0]])
        colours = lcol_asset.name_for_mesh(shape)
        old, new = (lcol_asset.decode(dict((k, b) for k, _, b in bundle)[colours]) for bundle in (entries, result))
        self.assertEqual(new[:3], (old[0], len(kept_vertices), old[2]))
        stride = lcol_asset.STRIDES[old[0]]
        for old_set, new_set in zip(old[3], new[3], strict=True):
            rows = np.frombuffer(old_set, "u1").reshape(-1, stride)
            self.assertEqual(new_set, rows[kept_vertices].tobytes())


@needs_llvm
class OverlayTests(unittest.TestCase):
    def test_cut_triangles_show_through_and_kept_ones_weigh_by_share(self):
        from r3d.lod import seen_overlay

        def square(z, half):
            corners = np.array([[-half, -half, z], [half, -half, z], [half, half, z], [-half, half, z]])
            return corners[[[0, 1, 2], [0, 2, 3]]]

        front, behind = square(2.0, 4.0), square(3.0, 0.5)
        share = cull.SEEN_SHARE * 4
        cut = cull.Cut(rest=[], shapes=[], corners=np.concatenate((front, behind)),
                       seen=cull.Seen(np.array([share, share, 0, 0]), np.ones(4)), kept=np.array([True, True, False, False]))
        size = (32, 32)
        mask, = seen_overlay.masks(cut, [[0, 0, 0, 0, 0, 1]], size, 1.0)
        self.assertEqual(mask.shape, size[::-1])
        self.assertEqual(mask[16, 16], 1.0)
        self.assertAlmostEqual(mask[2, 2], seen_overlay.KEPT_WEIGHT / 4)

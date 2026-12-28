"""Picture pages held in a mesh bundle: they follow their triangles through a rebuild and texture them."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import lit_mesh, mesh_bundle  # noqa: E402
from r3d.geometry import face_normals  # noqa: E402
from r3d.lit_mesh import bundle_entries, build_lit_mesh, read_bundle_mesh  # noqa: E402
from r3d.lod.bake_levels import bake_lit_mesh  # noqa: E402
from r3d.lod.levels_stage import levels  # noqa: E402
from r3d.texture import held_pages, scaled_texture, source_charts, texture_asset as ltex, uv_transfer  # noqa: E402

SCALE = 4
SIDE = 32
QUAD = np.array([[0, 0, 0], [10, 0, 0], [10, 20, 0], [0, 20, 0]], dtype=float)
FACES = np.array([[0, 1, 2], [0, 2, 3]])
TEXELS = np.array([[8, 24], [16, 24], [16, 8], [8, 8]], dtype=float)


def page(colour):
    levels = [np.full((SIDE >> k,) * 2, colour).tolist() for k in range(4)]
    return scaled_texture.pack(scaled_texture.Scaled(ltex.Indexed((255,) * 3, [(i, i, i) for i in range(16)], levels), 1))


def held(pages=(0, 0)):
    return held_pages.hold(QUAD, FACES, TEXELS[FACES], np.array(pages), [page(1), page(2)], SCALE)


def wall():
    """The quad beside plain triangles that share its lower corners."""
    points = np.vstack([QUAD, [[0, -9, 0], [10, -9, 0]]])
    return points, np.vstack([FACES, [[4, 5, 1], [4, 1, 0]]])


def textured(hold, points, tris):
    mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int), position_scale=SCALE)
    entries = bundle_entries("m", mesh)
    stored = read_bundle_mesh(entries, "m")
    rows = source_charts.source_entries(stored, "m", None, None, [], pages=hold)
    return stored, {name: (kind, blob) for name, kind, blob in rows}


WALL = 24  # cells a side of paged_wall()
CELL = 10
WALL_CLUSTER = 16


def paged_wall():
    """(points, triangles, hold): a flat wall of cells whose middle columns lie on three pages, one above the other."""
    across, up = np.meshgrid(np.arange(WALL + 1), np.arange(WALL + 1))
    points = np.column_stack([across.ravel(), up.ravel(), np.zeros(across.size)]) * CELL
    corner = (np.arange(WALL)[:, None] * (WALL + 1) + np.arange(WALL)).ravel()
    quads = np.column_stack([corner, corner + 1, corner + WALL + 2, corner + WALL + 1])
    tris = quads[:, FACES].reshape(-1, 3)
    column, row = (np.repeat(part, 2) for part in (corner % (WALL + 1), corner // (WALL + 1)))
    paged = np.flatnonzero((column >= WALL // 3) & (column < 2 * WALL // 3))
    hold = held_pages.hold(points, tris[paged], points[tris[paged]][..., :2] / CELL, row[paged] // (WALL // 3),
                           [page(1), page(2), page(3)], SCALE)
    return points, tris, hold

class HeldPageTests(unittest.TestCase):
    def test_an_entry_reads_back(self):
        hold = held((0, 1))
        name, kind, blob = held_pages.entry("m", hold)
        self.assertEqual(kind, mesh_bundle.PAGES_TYPE)
        read = held_pages.read([("other", b"NONE", b""), (name, kind, blob)])
        self.assertEqual(read.pages, hold.pages)
        np.testing.assert_array_equal(read.rows, hold.rows)
        self.assertIsNone(held_pages.read([("other", b"NONE", b"")]))

    def test_triangles_match_whatever_their_order_and_first_corner(self):
        ticks = np.rint(QUAD * SCALE).astype(int)
        tris = np.array([[3, 0, 2], [1, 2, 0], [1, 2, 3]])
        pages, uv = held_pages.match(held(), ticks, tris)
        self.assertEqual(pages.tolist(), [0, 0, -1])
        np.testing.assert_array_equal(uv[:2], TEXELS[tris[:2]] * 16)

    def test_a_turned_over_triangle_is_no_match(self):
        pages, _ = held_pages.match(held(), np.rint(QUAD * SCALE).astype(int), FACES[:, ::-1])
        self.assertEqual(pages.tolist(), [-1, -1])

    def test_the_mesh_draws_its_page_and_the_rest_plain(self):
        stored, rows = textured(held((1, 1)), *wall())
        luvs = uv_transfer.decode(rows[uv_transfer.name_for_mesh("m")][1])
        self.assertEqual(luvs.material_count, 1, "a page no triangle of the part draws is left out")
        self.assertEqual(rows[uv_transfer.texture_name("m", 0)][1], page(2))
        picture = (stored.pos[stored.tris][:, :, 1] >= 0).all(axis=1)
        self.assertEqual((luvs.codes != uv_transfer.PLAIN).tolist(), picture.tolist())
        shown = np.asarray(stored.tris)[picture]
        at = {tuple(p): tuple(t) for p, t in zip(np.rint(QUAD * SCALE).astype(int), TEXELS * 16)}
        for corner in shown.ravel():
            self.assertEqual(tuple(luvs.uvs[corner]), at[tuple(stored.pos[corner])])

    def test_a_page_takes_its_chart_before_larger_materials(self):
        tris = np.arange(9).reshape(3, 3)
        uv = np.tile(np.array([[0, 0], [16, 0], [0, 16]]), (3, 1, 1))
        codes, charts = source_charts.cluster_charts(tris, uv, np.array([0, 1, 2]), np.array([9.0, 8.0, 1.0]), 9, 512,
                                                     page_sides=[512], first_page=2)
        self.assertEqual([material for material, _ in charts], [2, 0])
        self.assertEqual(codes.tolist(), [2, uv_transfer.PLAIN, 1])

    def test_a_page_stays_in_one_part_when_the_rest_splits(self):
        count = 40
        points = np.concatenate([QUAD + [12 * i, 0, 0] for i in range(count)])
        tris = np.concatenate([FACES + 4 * i for i in range(count)])
        signs = (1, 22, 38)
        rows = np.concatenate([[2 * i, 2 * i + 1] for i in signs])
        hold = held_pages.hold(points, tris[rows], np.tile(TEXELS[FACES], (3, 1, 1)), np.zeros(6, int), [page(1)], SCALE)
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE, meshlet_triangles=4)
        entries = bundle_entries("m", mesh)

        def pictures(entries):
            with mock.patch.object(lit_mesh, "MAX_VERTICES", len(mesh.pos) * 3 // 5):
                done, copies = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", False, 4))
            parts = [read_bundle_mesh(done, part) for part in mesh_bundle.rest_parts(done, copies)]
            self.assertEqual(sum(len(part.tris) for part in parts), len(tris))
            return [int((held_pages.match(hold, part.pos, part.tris)[0] >= 0).sum()) for part in parts]

        self.assertNotIn(0, pictures(entries), "without its page the split parts them")
        self.assertEqual(sorted(pictures([*entries, held_pages.entry("m", hold)])), [0, 6])

    def test_every_page_stays_in_one_part_when_clusters_hold_two(self):
        """Each page lies at both ends of the row, beside another one."""
        count = 40
        points = np.concatenate([QUAD + [12 * i, 0, 0] for i in range(count)])
        tris = np.concatenate([FACES + 4 * i for i in range(count)])
        signs = (0, 1, 12, 13, 26, 27, 38, 39)
        rows = np.concatenate([[2 * i, 2 * i + 1] for i in signs])
        hold = held_pages.hold(points, tris[rows], np.tile(TEXELS[FACES], (len(signs), 1, 1)),
                               np.repeat([0, 1, 1, 2, 2, 3, 3, 0], 2), [page(k) for k in range(1, 5)], SCALE)
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE, meshlet_triangles=8)
        entries = [*bundle_entries("m", mesh), held_pages.entry("m", hold)]
        with mock.patch.object(lit_mesh, "MAX_VERTICES", len(mesh.pos) * 3 // 5):
            done, copies = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", False, 8))
        parts = [read_bundle_mesh(done, part) for part in mesh_bundle.rest_parts(done, copies)]
        pages = [set(held_pages.match(hold, part.pos, part.tris)[0].tolist()) - {-1} for part in parts]
        self.assertGreater(len(parts), 1)
        self.assertEqual(sorted(sum(map(list, pages), [])), [0, 1, 2, 3])

    def test_a_part_that_draws_no_page_is_left_plain(self):
        points, tris = wall()
        _, rows = textured(held(), points + 50, tris)
        self.assertEqual(rows, {})

    def test_two_pages_in_one_cluster_take_a_chart_each(self):
        apart = np.vstack([QUAD, QUAD + [12, 0, 0]])
        tris = np.vstack([FACES, FACES + 4])
        hold = held_pages.hold(apart, tris, np.tile(TEXELS[FACES], (2, 1, 1)), np.array([0, 0, 1, 1]),
                               [page(1), page(2)], SCALE)
        stored, rows = textured(hold, apart, tris)
        luvs = uv_transfer.decode(rows[uv_transfer.name_for_mesh("m")][1])
        self.assertEqual(luvs.material_count, 2)
        self.assertTrue((luvs.codes != uv_transfer.PLAIN).all())
        self.assertEqual(sorted(luvs.materials[0]), [0, 1])

    def test_no_cluster_holds_more_pages_than_it_draws(self):
        """Beside a plain face, so its cluster would hold three."""
        for lod in (False, True):
            # The far faces give the level builder room for one cluster more.
            apart = np.vstack([QUAD + [12 * i + 900 * (i > 3), 0, 0] for i in range(68)])
            tris = np.vstack([FACES + 4 * i for i in range(68)])
            hold = held_pages.hold(apart, tris[:6], np.tile(TEXELS[FACES], (3, 1, 1)), np.repeat([0, 1, 2], 2),
                                   [page(1), page(2), page(3)], SCALE)
            mesh = build_lit_mesh(apart, np.full((len(apart), 3), 90), tris, np.zeros(len(tris), int),
                                  position_scale=SCALE)
            entries = [*bundle_entries("m", mesh), held_pages.entry("m", hold)]
            done, _ = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", lod, 64))
            stored = read_bundle_mesh(done, "m")
            rows = source_charts.source_entries(stored, "m", None, None, [], pages=held_pages.read(done))
            luvs = uv_transfer.decode({name: blob for name, _, blob in rows}[uv_transfer.name_for_mesh("m")])
            finest = np.repeat(lit_mesh.finest(stored), [cluster[3] for cluster in stored.clusters])
            self.assertEqual(((luvs.codes != uv_transfer.PLAIN) & finest).sum(), 6)

    def test_every_level_draws_every_picture_triangle_as_it_is(self):
        """On a flat wall with three pages in its middle, which the levels would otherwise join and simplify."""
        points, tris, hold = paged_wall()
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE, meshlet_triangles=WALL_CLUSTER)
        entries = [*bundle_entries("m", mesh), held_pages.entry("m", hold)]
        done, _ = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", True, WALL_CLUSTER))
        stored = read_bundle_mesh(done, "m")
        rows = source_charts.source_entries(stored, "m", None, None, [], pages=held_pages.read(done))
        luvs = uv_transfer.decode({name: blob for name, _, blob in rows}[uv_transfer.name_for_mesh("m")])
        self.assertGreater(len(stored.groups), 1)
        counts = [cluster[3] for cluster in stored.clusters]
        area = face_normals(stored.pos, stored.tris)[1]
        cuts = lit_mesh.object_cuts(stored)
        self.assertLess(lit_mesh.cut_count(stored, cuts[-1]), len(tris) * 3 // 4, "the wall around them simplifies")
        for shown, error in zip(cuts, [0, *np.sort(stored.groups[:, 4])]):
            drawn = np.repeat(shown, counts)
            page, _ = held_pages.match(hold, stored.pos, stored.tris[drawn])
            np.testing.assert_array_equal(np.bincount(page[page >= 0], minlength=3), np.bincount(hold.rows[:, 9]))
            np.testing.assert_array_equal(luvs.codes[drawn] != uv_transfer.PLAIN, page >= 0)
            if error <= 1:  # a level that drops a piece is charged for it
                self.assertEqual(area[drawn].sum(), (WALL * CELL * SCALE) ** 2, "no crack beside them, nothing twice")

    def test_a_page_placed_twice_at_one_corner_takes_two_charts(self):
        """Three placements on one page around the middle vertex, so one cluster would need three charts."""
        points = np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [-10, 0, 0], [0, -10, 0]], dtype=float)
        tris = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4]])
        texels = np.stack([TEXELS[:3] + [40 * k, 0] for k in range(3)])
        hold = held_pages.hold(points, tris, texels, np.zeros(3, int), [page(1)], SCALE)
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE)
        entries = [*bundle_entries("m", mesh), held_pages.entry("m", hold)]
        done, _ = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", False, 64))
        rows = source_charts.source_entries(read_bundle_mesh(done, "m"), "m", None, None, [], pages=hold)
        luvs = uv_transfer.decode({name: blob for name, _, blob in rows}[uv_transfer.name_for_mesh("m")])
        self.assertTrue((luvs.codes != uv_transfer.PLAIN).all())

    def test_a_page_repeating_across_a_cluster_takes_one_chart(self):
        """One picture over three triangles, each stored whole sides from the next."""
        points = np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [-10, 0, 0], [0, -10, 0]], dtype=float)
        tris = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4]])
        texels = points[tris][..., :2] + SIDE * np.arange(3)[:, None, None]
        hold = held_pages.hold(points, tris, texels, np.ones(3, int), [page(1), page(2)], SCALE)
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE)
        entries = [*bundle_entries("m", mesh), held_pages.entry("m", hold)]
        with np.errstate(all="raise"):
            done, _ = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", False, 64))
        self.assertEqual(len(read_bundle_mesh(done, "m").clusters), 1)

    def test_the_levels_refuse_more_textures_than_a_mesh_draws(self):
        """A textures file may change after the start that holds the pages."""
        points, tris = wall()
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int), position_scale=SCALE)
        data = mesh_bundle.encode([*bundle_entries("m", mesh), held_pages.entry("m", held())], [])
        source = SimpleNamespace(names=["brick", "stone"], textures=[1, 1])
        with mock.patch("r3d.mesh_source.load_source", return_value=source), \
                mock.patch.object(uv_transfer, "MATERIALS_MAX", 3), \
                self.assertRaisesRegex(ValueError, "2 picture pages and 2 textured materials"):
            levels(data, "m", False, 64, textures=SimpleNamespace(materials=["*"], size=64, fill=16.0), settings=None)

    def test_a_picture_that_would_draw_plain_stops_the_bake(self):
        apart = np.vstack([QUAD + [12 * i, 0, 0] for i in range(3)])
        tris = np.vstack([FACES + 4 * i for i in range(3)])
        hold = held_pages.hold(apart, tris, np.tile(TEXELS[FACES], (3, 1, 1)), np.repeat([0, 1, 2], 2),
                               [page(1), page(2), page(3)], SCALE)
        with self.assertRaisesRegex(ValueError, "m: 2 picture triangles draw plain"):
            textured(hold, apart, tris)

    def test_a_picture_a_level_replaces_stops_the_bake(self):
        points, tris, hold = paged_wall()
        mesh = bake_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int), position_scale=SCALE,
                             meshlet_triangles=WALL_CLUSTER)
        with self.assertRaisesRegex(ValueError, "m: [0-9]+ picture triangles give way to a coarser level"):
            source_charts.source_entries(mesh, "m", None, None, [], pages=hold)


if __name__ == "__main__":
    unittest.main()

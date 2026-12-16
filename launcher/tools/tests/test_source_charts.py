"""Source charts: a baked surface of any shape reads the texels its source reads, across UV seams, folds and repeats,
and a triangle whose texture would stretch too far stays plain."""
import pathlib
import sys
import types
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from r3d.texture import source_charts, texture_asset as ltex, uv_transfer as luvs  # noqa: E402
from test_texture_asset import assert_opener_accepts, fake_scene, three_cluster_scene  # noqa: E402

SIZE = 64
SCALE = 1000
SIDES, SOURCE_SIDES = 8, 64
# Texels a drawn corner may lie from the source's: a source facet's plane carried across a coarse side.
NEAR_TEXELS = 1.0


def textured(p, tri_v, uv, tri_t, tri_m=None, names=("Cloth",)):
    texture = types.SimpleNamespace(levels=[np.full((16, 16, 3), 0.5)])
    return types.SimpleNamespace(p=np.asarray(p, float), tri_v=np.asarray(tri_v), uv=np.asarray(uv, float),
                                 tri_t=np.asarray(tri_t), names=list(names), textures=[texture] * len(names),
                                 tri_m=np.zeros(len(tri_v), int) if tri_m is None else np.asarray(tri_m))


def baked(p, tris):
    return types.SimpleNamespace(pos=np.asarray(p, float) * SCALE, position_scale=SCALE, tris=np.asarray(tris),
                                 clusters=[(0, len(p), 0, len(tris), 0, 0, 0, 0, 0, 0)], rgb=np.full((len(p), 3), 90.0))


def grid_tris(columns, wrap=False):
    """Two triangles a column between a lower row of vertices and an upper one after it."""
    row = columns if wrap else columns + 1
    at = np.arange(columns)
    after = (at + 1) % row
    return np.concatenate([np.stack([at, after, after + row], 1), np.stack([at, after + row, at + row], 1)])


def cylinder(sides, turns=1.0):
    """A cylinder of radius 1 and height 1 whose u runs `turns` times round it: points welded, UVs cut at the seam."""
    angle = 2 * np.pi * np.arange(sides) / sides
    ring = np.stack([np.cos(angle), np.sin(angle)], 1)
    p = np.concatenate([np.column_stack([ring, np.full(sides, z)]) for z in (0.0, 1.0)])
    u = turns * np.arange(sides + 1) / sides
    uv = np.concatenate([np.column_stack([u, np.full(sides + 1, v)]) for v in (0.0, 1.0)])
    return p, grid_tris(sides, wrap=True), uv, grid_tris(sides)


def drawn_uv(charts, mesh):
    """(triangles, 3, 2) texels each textured triangle's corners read; NaN where plain."""
    codes = charts.codes
    cluster = np.repeat(np.arange(len(mesh.clusters)), [row[3] for row in mesh.clusters])
    shift = np.where(codes > 1, charts.shifts[cluster], 0)
    out = charts.uvs[mesh.tris + shift[:, None]] / (1 << luvs.UV_SHIFT)
    return np.where((codes == luvs.PLAIN)[:, None, None], np.nan, out)


def tile_distance(a, b):
    """Texels between UVs of a repeating texture."""
    d = np.asarray(a) - np.asarray(b)
    return np.abs(d - np.rint(d / SIZE) * SIZE).max()


def assert_whole_sides_agree(test, uv, expected):
    """Every triangle is off its expected UVs by whole sides, the same at its three corners."""
    test.assertLess(tile_distance(uv, expected), NEAR_TEXELS)
    moved = np.rint((uv - expected) / SIZE)
    np.testing.assert_array_equal(moved, np.repeat(moved[:, :1], 3, axis=1))


class SourceChartsTests(unittest.TestCase):
    def luvs_of(self, mesh, source, materials=(0,)):
        charts = source_charts.source_luvs(mesh, source_charts.source_layout(source, SIZE), list(materials))
        decoded = luvs.decode(luvs.pack_luvs(charts))
        assert_opener_accepts(self, decoded, mesh)
        return decoded

    def test_a_coarse_cylinder_reads_its_source_all_round_the_seam(self):
        source = textured(*cylinder(SOURCE_SIDES))
        p, tris, uv, tri_t = cylinder(SIDES)
        mesh = baked(p, tris)
        charts = self.luvs_of(mesh, source)
        self.assertTrue((charts.codes != luvs.PLAIN).all())
        # Only the columns at the seam need the second set of UVs.
        self.assertLessEqual(int((charts.codes == 2).sum()), 2)
        assert_whole_sides_agree(self, drawn_uv(charts, mesh), luvs.texel_uvs(textured(p, tris, uv, tri_t), SIZE))

    def test_a_texture_repeated_round_a_cylinder_needs_one_whole_sides_apart(self):
        # Two and a half turns end the seam half a side from where it starts.
        for turns in (3.0, 2.5):
            with self.subTest(turns=turns):
                source = textured(*cylinder(SOURCE_SIDES, turns))
                p, tris, uv, tri_t = cylinder(SIDES, turns)
                mesh = baked(p, tris)
                charts = self.luvs_of(mesh, source)
                self.assertTrue((charts.codes != luvs.PLAIN).all())
                assert_whole_sides_agree(self, drawn_uv(charts, mesh),
                                         luvs.texel_uvs(textured(p, tris, uv, tri_t), SIZE))

    def test_touching_pieces_keep_their_own_uvs_at_the_edge_they_share(self):
        # Two sheets meeting at x = 1, the second's texture 0.4 of a side along from the first's.
        p = np.array([[x, y, 0.0] for x in (0.0, 1.0, 2.0) for y in (0.0, 1.0)])
        tris = np.array([[0, 2, 3], [0, 3, 1], [2, 4, 5], [2, 5, 3]])
        uv = np.concatenate([p[:4, :2], p[2:, :2] + [0.4, 0.0]])
        tri_t = np.concatenate([tris[:2], tris[2:] + 2])
        source, mesh = textured(p, tris, uv, tri_t), baked(p, tris)
        charts = self.luvs_of(mesh, source)
        self.assertEqual(sorted(charts.codes.tolist()), [1, 1, 2, 2])
        assert_whole_sides_agree(self, drawn_uv(charts, mesh), luvs.texel_uvs(source, SIZE))

    def test_a_source_triangle_without_area_leaves_its_neighbours_textured(self):
        for order in ([0, 1, 2], [2, 0, 1]):
            with self.subTest(order=order):
                mesh, source = fake_scene()
                source.tri_v = source.tri_t = np.array([[0, 1, 2], [0, 2, 3], [0, 2, 2]])[order]
                source.tri_m = np.zeros(3, int)
                self.assertEqual(self.luvs_of(mesh, source).codes.tolist(), [1, 1])

    def test_a_material_too_large_to_store_leaves_the_charts_to_the_others(self):
        tris, side = np.array([[0, 1, 2], [0, 2, 3]]), SIZE << luvs.UV_SHIFT
        uv = np.array([[[0, 0], [70, 0], [70, 1]], [[0, 0], [1, 1], [0, 1]]]) * side
        codes, charts = source_charts.cluster_charts(tris, uv, np.array([0, 1]), np.array([2.0, 1.0]), 4, side)
        self.assertEqual((codes.tolist(), [material for material, _ in charts]), ([luvs.PLAIN, 1], [1]))

    def test_a_chart_grows_along_the_surface_before_its_next_largest_triangle(self):
        # A strip whose far end's UVs start a whole side along: reached through its neighbours, it moves back beside.
        tris, side = np.array([[0, 1, 2], [1, 2, 3], [2, 3, 4], [3, 4, 5]]), SIZE << luvs.UV_SHIFT
        uv = np.stack([np.arange(6), np.arange(6) % 2], axis=1)[tris] * side // 8
        uv[3] += [side, 0]
        codes, _charts = source_charts.cluster_charts(tris, uv, np.zeros(4, int), np.array([4.0, 1.0, 1.0, 3.0]), 6, side)
        self.assertEqual(codes.tolist(), [1, 1, 1, 1])

    def test_a_folded_sheet_takes_one_chart(self):
        # A right-angled fold along x = 1, cut in the source at a quarter of each side, baked as its two sides.
        x = np.array([0.0, 0.25, 0.5, 0.75, 1.0, 1.0, 1.0, 1.0, 1.0])
        z = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.25, 0.5, 0.75, 1.0])
        along = np.arange(9) / 8
        p = np.concatenate([np.column_stack([x, np.full(9, y), z]) for y in (0.0, 1.0)])
        uv = np.concatenate([np.column_stack([along, np.full(9, v)]) for v in (0.0, 1.0)])
        tris = grid_tris(8)
        source = textured(p, tris, uv, tris)
        ends = [0, 4, 8, 9, 13, 17]
        mesh = baked(p[ends], grid_tris(2))
        charts = self.luvs_of(mesh, source)
        self.assertEqual(charts.codes.tolist(), [1, 1, 1, 1])
        assert_whole_sides_agree(self, drawn_uv(charts, mesh),
                                 luvs.texel_uvs(textured(p[ends], mesh.tris, uv[ends], mesh.tris), SIZE))

    def test_a_triangle_facing_away_from_its_source_is_textured(self):
        mesh, source = fake_scene()
        mesh.tris = mesh.tris[:, ::-1]
        self.assertEqual(self.luvs_of(mesh, source).codes.tolist(), [1, 1])

    def test_a_triangle_past_the_stretch_limit_stays_plain(self):
        # A sheet folded to a zigzag, baked flat: the more the fold climbs, the more of the source's
        # texture each step of the flat one passes.
        for climb, code in ((0.2, 1), (2.0, luvs.PLAIN)):
            with self.subTest(climb=climb):
                folds = 8
                x = np.arange(folds + 1) / folds
                z = climb / folds * (np.arange(folds + 1) % 2)
                p = np.concatenate([np.column_stack([x, np.full(folds + 1, y), z]) for y in (0.0, 1.0)])
                uv = np.concatenate([np.column_stack([x * np.hypot(1.0, climb), np.full(folds + 1, v)])
                                     for v in (0.0, 1.0)])
                tris = grid_tris(folds)
                ends = [0, folds, folds + 1, 2 * folds + 1]
                flat = p[ends] * [1.0, 1.0, 0.0]
                layout = source_charts.source_layout(textured(p, tris, uv, tris), SIZE)
                corners = source_charts.corner_uvs(flat, grid_tris(1), layout, limit=1.5)
                self.assertEqual((corners.material != source_charts.UNMAPPED).tolist(), [code != luvs.PLAIN] * 2)

    def test_a_texture_ends_where_its_material_does(self):
        mesh, source = fake_scene(textured=(True, True), materials=(0, 1))
        charts = self.luvs_of(mesh, source)
        self.assertEqual(charts.codes.tolist(), [1, luvs.PLAIN])
        both = self.luvs_of(mesh, source, (0, 1))
        self.assertEqual(sorted(both.codes.tolist()), [1, 2])
        self.assertEqual(sorted(both.materials[0].tolist()), [0, 1])

    def test_each_cluster_points_at_its_own_second_uvs(self):
        mesh, source = three_cluster_scene()
        # The first and last clusters hold two materials; the middle one's fold alone keeps one chart.
        source.tri_m = np.array([0, 1, 1, 1, 0, 1])
        charts = self.luvs_of(mesh, source, (0, 1))
        self.assertEqual((charts.materials[:, 1] != luvs.NONE).tolist(), [True, False, True])
        self.assertEqual(len(charts.uvs), len(mesh.pos) + 2 * 4)
        assert_whole_sides_agree(self, drawn_uv(charts, mesh), luvs.texel_uvs(source, SIZE))

    def test_a_zero_area_triangle_stays_plain(self):
        mesh, source = fake_scene()
        mesh.tris = np.array([[0, 1, 2], [0, 2, 2]])
        self.assertEqual(self.luvs_of(mesh, source).codes.tolist(), [1, luvs.PLAIN])

    def test_a_source_whose_uvs_lie_on_a_line_draws_plain(self):
        # Rounding leaves some of these lines a sliver of area: every slope must come out plain, none may raise.
        mesh, source = fake_scene()
        for slope in np.linspace(0.01, 3.0, 300):
            u = source.p[:, 0] * 0.7 + source.p[:, 1] * 0.3
            source.uv = np.column_stack([u, slope * u])
            layout = source_charts.source_layout(source, SIZE)
            corners = source_charts.corner_uvs(source.p, mesh.tris, layout)
            self.assertEqual(corners.material.tolist(), [source_charts.UNMAPPED] * 2)

    def test_a_wall_of_many_repeats_stays_in_int16(self):
        mesh, source = fake_scene()
        source.uv = source.uv * 20 + 500
        charts = self.luvs_of(mesh, source)
        self.assertEqual(charts.codes.tolist(), [1, 1])
        assert_whole_sides_agree(self, drawn_uv(charts, mesh), luvs.texel_uvs(source, SIZE))
        source.uv = source.uv * 1000
        self.assertIn(luvs.PLAIN, self.luvs_of(mesh, source).codes.tolist())


class SourceEntriesTests(unittest.TestCase):
    def test_a_pattern_without_a_textured_material_is_named(self):
        mesh, source = fake_scene()
        for patterns in (["Brick_*", "Missing"], ["Glass"]):
            with self.subTest(patterns=patterns), self.assertRaisesRegex(ValueError, patterns[-1]):
                source_charts.source_entries(mesh, "m", source, source_charts.source_layout(source, SIZE), patterns)

    def test_rows_for_matched_materials(self):
        mesh, source = fake_scene()
        rows = source_charts.source_entries(mesh, "m", source, source_charts.source_layout(source, SIZE), ["Brick_*"])
        self.assertEqual([(name, kind) for name, kind, _ in rows],
                         [(luvs.texture_name("m", 0), ltex.TYPE), (luvs.name_for_mesh("m"), luvs.TYPE)])
        texture = ltex.decode(rows[0][2])
        self.assertEqual((len(texture.levels[0]), texture.tint), (SIZE, (90, 90, 90)))


if __name__ == "__main__":
    unittest.main()

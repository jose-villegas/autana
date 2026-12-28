"""Dense plants leave the mesh as raised footprints that repeat one picture of their leaves."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
import shapely
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from asset.asset_pack import parse_pack  # noqa: E402
from r3d import mesh_bundle  # noqa: E402
from r3d.geometry import BOX_FACES, face_normals  # noqa: E402
from r3d.import_settings import SettingsError, load_import_settings  # noqa: E402
from r3d.lit_mesh import build_lit_mesh, bundle_entries, read_bundle_mesh  # noqa: E402
from r3d.lod.levels_stage import levels  # noqa: E402
from r3d.mesh_source import load_source  # noqa: E402
from r3d.source import bodies  # noqa: E402
from r3d.texture import (held_pages, scaled_texture, source_charts, texture_asset, texture_stage,  # noqa: E402
                         uv_transfer)
from r3d.views.probes import ProbeViews  # noqa: E402
from tests.r3d_env import baked_start, import_job, needs_llvm  # noqa: E402

CELL, TEXEL = 2.0, 2.0
LEAF = 9.0
COLOURS = (60, 140)
IMPORT = """[source]
path = "source.obj"
credit = "synthetic"
[output]
position_scale = 8
[geometry]
alpha_mask = { keep_alpha = 0.5 }
bodies = true
simplify = { dense_edge = 1000.0, seal_seams = false, colour_deviation = 1.0 }
probes = {}
[[variants]]
name = "plant"
triangles = 400
"""


def leaves(on, seed=1, size=LEAF):
    """A triangle of random turn at each point of `on`."""
    rng = np.random.default_rng(seed)
    corners = rng.normal(size=(len(on), 3, 3))
    corners -= corners.mean(axis=1, keepdims=True)
    corners *= size / np.linalg.norm(corners, axis=2, keepdims=True)
    return on[:, None] + corners


def box(size, count=6000, seed=0):
    """Points on the sides and top of a box that stands on the ground."""
    rng = np.random.default_rng(seed)
    size = np.asarray(size, float)
    on = rng.uniform(-0.5, 0.5, (count, 3))
    area = np.array([size[1] * size[2], size[0] * size[2] / 2, size[0] * size[1]])
    axis = rng.choice(3, count, p=area / area.sum())
    on[np.arange(count), axis] = np.where(axis == 1, 0.5, rng.choice([-0.5, 0.5], count))
    return (on + [0, 0.5, 0]) * size


def ball(radius, count=5000):
    on = np.random.default_rng(0).normal(size=(count, 3))
    return radius * on / np.linalg.norm(on, axis=1, keepdims=True) + [0, radius, 0]


def query(corners):
    from r3d.ray_query import RayQuery

    return RayQuery(corners.reshape(-1, 3), np.arange(corners.size // 3).reshape(-1, 3))


def fitted(corners, floor=None):
    at = corners.reshape(-1, 3)
    return bodies.fit_body(query(corners), at.min(axis=0), at.max(axis=0), CELL, TEXEL, None if floor is None else lambda: floor)


@needs_llvm
class ShapeTests(unittest.TestCase):
    def assert_closed_but_below(self, points, faces):
        """Each edge has its other side, but at the bottom, which no face covers."""
        weld = np.unique(np.round(points, 6), axis=0, return_inverse=True)[1].reshape(-1)[faces]
        edges = [(a, b) for face in weld for a, b in zip(face, np.roll(face, -1))]
        open_edges = [edge for edge in edges if edge[::-1] not in set(edges)]
        at = np.unique(np.round(points, 6), axis=0)
        self.assertTrue(open_edges)
        self.assertTrue(all(at[a, 1] == at[b, 1] == at[:, 1].min() for a, b in open_edges))
        self.assertGreaterEqual(face_normals(points, faces)[0][:, 1].min(), -0.99)
        volume = np.einsum("ij,ij->i", points[faces][:, 0], np.cross(points[faces][:, 1], points[faces][:, 2])).sum()
        self.assertGreater(volume, 0)

    def test_a_clipped_hedge_is_a_box_without_an_underside(self):
        fit = fitted(leaves(box((300, 110, 60), 40000), size=LEAF / 3))
        points, faces, _ = fit.shape
        self.assertGreaterEqual(fit.overlap, bodies.OVERLAP)
        self.assertLessEqual(len(faces), 20)
        self.assert_closed_but_below(points, faces)
        np.testing.assert_allclose(np.ptp(points, axis=0), [300, 110, 60], atol=2 * LEAF)

    def test_a_potted_ball_takes_as_few_triangles_as_its_outline_allows(self):
        fit = fitted(leaves(ball(50)), 25)
        points, faces, _ = fit.shape
        self.assertGreaterEqual(fit.overlap, bodies.OVERLAP)
        self.assertTrue(16 <= len(faces) <= 40, len(faces))
        self.assertLessEqual(fit.off, fit.best + bodies.SPARE)
        self.assert_closed_but_below(points, faces)

    def test_a_round_side_takes_two_bends_that_lie_across_it(self):
        heights = np.linspace(-1, 1, 81) * 40
        inset = 50 - np.sqrt(50.0 ** 2 - heights ** 2)
        profiles = [np.array(each) for each in bodies._profiles(heights, inset, CELL) if len(each) == 4]
        off = [inset - np.interp(heights, *each.T) for each in profiles]
        self.assertLess(min(np.abs(each).mean() for each in off), 1.0)
        self.assertLess(min(abs(each.mean()) for each in off), 0.1, "as much outside as inside")

    def test_a_square_hedge_keeps_its_yard(self):
        corners = leaves(np.concatenate([box((240, 80, 40), 2500, k) @ turn + shift for k, (turn, shift) in enumerate(
            (turn, shift * out) for turn, shift in ((np.eye(3), np.array([0, 0, 100.0])),
                                                    (np.eye(3)[[2, 1, 0]], np.array([100.0, 0, 0]))) for out in (-1, 1))]))
        fit = fitted(corners)
        points, faces, _ = fit.shape
        down = np.array([[0.0, 500.0, 0.0], [0.0, 500.0, 100.0]])
        hit, _, _ = query(points[faces]).first_hits(down, np.tile([0.0, -1.0, 0.0], (2, 1)))
        self.assertEqual(hit.tolist(), [False, True])
        self.assert_closed_but_below(points, faces)

    def test_what_shows_through_is_no_shape(self):
        thin = leaves(box((300, 110, 60), 260))
        at = thin.reshape(-1, 3)

        def floor():
            self.fail("the slow search is for dense plants")

        self.assertIsNone(bodies.fit_body(query(thin), at.min(axis=0), at.max(axis=0), CELL, TEXEL, floor))

    def test_a_shape_ends_where_its_pot_hides_it(self):
        plant = leaves(ball(50))
        walls = np.array([[x, y, z] for x in (-65, 65) for y in (-20, 30) for z in (-65, 65)], float)
        tris = np.delete(BOX_FACES, slice(4, 8), axis=0)  # open below and above
        both = np.concatenate([plant, walls[tris]])
        at = plant.reshape(-1, 3)
        low, high = at.min(axis=0), at.max(axis=0)
        floor = bodies._hidden_below(query(both), query(plant), np.arange(len(plant)), low, high, CELL)
        self.assertAlmostEqual(floor, 30, delta=2 * CELL)
        points = fitted(plant, floor).shape[0]
        self.assertAlmostEqual(points[:, 1].min(), floor, delta=2 * CELL)
        self.assertAlmostEqual(points[:, 1].max(), high[1], delta=LEAF)

    def test_leaves_run_on_around_a_corner_and_the_loop_closes_on_whole_pictures(self):
        points, faces, uv = fitted(leaves(ball(50))).shape
        steep = np.abs(face_normals(points, faces)[0][:, 1]) < np.sqrt(0.5)
        seen = {}
        for corner, at in zip(points[faces[steep]].reshape(-1, 3).round(6), uv[steep].reshape(-1, 2)):
            off = at - seen.setdefault(tuple(corner), at)
            np.testing.assert_allclose(off, np.rint(off / bodies.PAGE) * bodies.PAGE, atol=1e-6)
        # A texel is about TEXEL long: the loop stretches to whole pictures and narrows with the shape.
        edges = points[faces] - np.roll(points[faces], 1, axis=1)
        spans = uv - np.roll(uv, 1, axis=1)
        ratio = np.linalg.norm(edges, axis=2) / np.linalg.norm(spans, axis=2) / TEXEL
        self.assertTrue(((ratio > 0.4) & (ratio < 1.6)).all(), (ratio.min(), ratio.max()))


class ViewTests(unittest.TestCase):
    def test_the_rays_counted_are_the_rays_made(self):
        for size in ((50, 50, 50), (301, 90, 17), (0, 40, 333)):
            low = np.array([-7.0, 3.0, 11.0])
            high = low + size
            self.assertEqual(bodies.view_rays(low, high, CELL), len(bodies._views(low, high, CELL).origins))


class PageTests(unittest.TestCase):
    def test_a_picture_that_repeats_around_a_shape_draws_on_all_of_it(self):
        side = [np.full((bodies.PAGE >> k,) * 2, 1).tolist() for k in range(4)]
        page = scaled_texture.pack(scaled_texture.Scaled(texture_asset.Indexed(
            (255,) * 3, [(i, i, i) for i in range(16)], side), 1))
        for sides, radius, profile in ((6, 40, ((0.0, 0.0), (120.0, 0.0))), (8, 40, ((0.0, 0.0), (120.0, 0.0))),
                                       (12, 80, ((0.0, 10.0), (30.0, 0.0), (60.0, 20.0)))):
            turn = np.arange(sides) * 2 * np.pi / sides
            footprint = shapely.Polygon(radius * np.column_stack([np.cos(turn), np.sin(turn)]))
            points, faces, uv = bodies._raised(footprint, profile, TEXEL)
            none = np.zeros(len(faces), int)
            entries = [*bundle_entries("m", build_lit_mesh(points, np.full((len(points), 3), 90), faces, none, position_scale=4)),
                       held_pages.entry("m", held_pages.hold(points, faces, uv, none, [page], 4))]
            done = mesh_bundle.decode(levels(mesh_bundle.encode(entries, []), "m", True, 64))[0]
            rows = source_charts.source_entries(read_bundle_mesh(done, "m"), "m", None, None, [], pages=held_pages.read(done))
            luvs = uv_transfer.decode({name: blob for name, _, blob in rows}[uv_transfer.name_for_mesh("m")])
            self.assertTrue((luvs.codes != uv_transfer.PLAIN).all())


class LightTests(unittest.TestCase):
    def picture(self, dark):
        """leaf_picture() of a square whose leaves are the dark ones where dark(points)."""
        def seen(points, normals, reach):
            return np.ones(len(points), bool), np.where(dark(points), *COLOURS)[:, None].repeat(3, axis=1)

        plant = NS(query=NS(first_hits=lambda at, ways: (np.ones(len(at), bool), np.zeros(len(at)), None)), seen=seen)
        square = np.array([[0, 0, 0], [400, 0, 0], [400, 400, 0], [0, 400, 0]], float)
        return bodies.leaf_picture(plant, [NS(points=square, faces=np.array([[0, 1, 2], [0, 2, 3]]), texel=TEXEL)], 1)

    def test_the_picture_has_no_darker_hole_and_no_brighter_leaf_than_the_plant(self):
        tile = self.picture(lambda at: np.floor(at / (3 * TEXEL)).astype(int) @ [7, 13, 29] % 5 < 2)
        low, high = (np.array(COLOURS) / 255) ** 2.2
        self.assertLess(tile.max() / tile.min(), 1.3 * high / low)
        self.assertGreater(tile.std(), 0.3, "the leaves still show")

    def test_no_dark_clump_shows_at_every_repeat(self):
        tile = self.picture(lambda at: np.floor(at[:, 0] / (bodies.PATCH * TEXEL)).astype(int) % 2 == 0)
        blocks = tile.reshape(4, bodies.PATCH, 4, bodies.PATCH, 3).mean(axis=(1, 3))
        # Bright and dark stripes a block wide differ by 0.86 as they are.
        self.assertLess(np.ptp(blocks), 0.65)

    def test_a_corner_takes_the_mean_of_the_leaves_around_it_but_not_over_an_edge(self):
        # Two sides in line, the lit and the dark leaf of each at random, and a bright top.
        x, y, back = np.eye(3) * [1, 1, -1]
        points = np.concatenate([[at, at + along, at + along + up, at + up] for at, along, up in
                                 ((0 * x, x, y), (x, x, y), (y, 2 * x, back))])
        faces = np.concatenate([np.array([[0, 1, 2], [0, 2, 3]]) + first for first in (0, 4, 8)])
        rng = np.random.default_rng(0)
        face = np.repeat(np.arange(len(faces)), 16)
        colours = np.where(face < 4, rng.choice([0.0, 100.0], len(face)), 200.0)[:, None].repeat(3, axis=1)
        got = bodies.corner_means(points, faces, face, rng.dirichlet([1, 1, 1], len(face)), np.ones(len(face)), colours)
        np.testing.assert_allclose(got[8:], 200)
        self.assertTrue(((got[:8] > 20) & (got[:8] < 80)).all(), got[:8, 0])
        np.testing.assert_allclose(got[[1, 2]], got[[4, 7]])


class ImportTests(unittest.TestCase):
    """A square hedge and its mirrored twin before a wall."""

    SIZE = (150.0, 90.0, 60.0)

    def job(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        rng = np.random.default_rng(4)
        texture = np.zeros((64, 64, 4), np.uint8)
        texture[..., 1] = rng.choice(COLOURS, (16, 16)).repeat(4, 0).repeat(4, 1)
        texture[..., 0] = texture[..., 1] // 2
        texture[..., 3] = 255
        texture[0, 0, 3] = 0
        Image.fromarray(texture).save(root / "leaf.png")
        (root / "source.mtl").write_text("newmtl leaf\nKd 1 1 1\nmap_Kd leaf.png\nnewmtl wall\nKd 0.5 0.5 0.5\n")
        plant = leaves(box(self.SIZE))
        plant[:, :, 1] = np.maximum(plant[:, :, 1], 0)
        uv = rng.uniform(0.1, 0.9, (len(plant), 1, 2)) + np.array([[0, 0], [0.09, 0], [0, 0.09]])
        lines, at = ["mtllib source.mtl"], 1
        for name, corners in (("a", plant + [-100, 0, 0]), ("b", plant * [1, 1, 1] + [100, 0, 0])):
            lines += [f"o {name}", "usemtl leaf"]
            for triangle, texel in zip(corners, uv):
                lines += ["v %r %r %r" % tuple(map(float, p)) for p in triangle]
                lines += ["vt %r %r" % tuple(map(float, t)) for t in texel]
                lines.append(f"f {at}/{at} {at + 1}/{at + 1} {at + 2}/{at + 2}")
                at += 3
        lines += ["o wall", "usemtl wall"]
        lines += ["v %d %d -120\nvt 0 0" % p for p in ((-300, 0), (300, 0), (300, 300), (-300, 300))]
        lines += [f"f {at}/{at} {at + 1}/{at + 1} {at + 2}/{at + 2}", f"f {at}/{at} {at + 2}/{at + 2} {at + 3}/{at + 3}"]
        return import_job(root, "plant.import.toml", lines, IMPORT)

    def baked(self, job):
        lens, near = 0.5, 6.0
        with patch("r3d.source.selection.drawn_focal", return_value=near * bodies.WALK / bodies.CELLS / CELL):
            scene = NS(camera=NS(components={"camera": NS(near_z=near, half_fov_short_tan=lens)}),
                       region=([-300.0, 0.0, 100.0], [300.0, 200.0, 500.0]))
            view = ProbeViews([np.array([0.0, 60.0, 400.0, 0.0, 0.0, -1.0])], [], {"spacing": 100.0, "region": scene.region})
            return baked_start(job, scene, view)

    @needs_llvm
    def test_two_hedges_draw_as_one_shape_and_one_repeating_page(self):
        job = self.job()
        geometry, data = self.baked(job)
        row, = geometry.mesh_report["bodies"]
        self.assertEqual((row["kept"], row["copies"], row["material"]), (True, 2, "leaf"))
        leaf = geometry.src.names.index("leaf")
        self.assertEqual(np.count_nonzero(geometry.tri_mat == leaf), 2 * row["triangles"], "no leaf is left over")
        self.assertEqual(geometry.mesh_report["scene_total"], len(geometry.tris))
        hold = held_pages.read(mesh_bundle.decode(data)[0])
        self.assertEqual((len(hold.pages), len(hold.rows)), (1, 2 * row["triangles"]))

        bundle = levels(data, job.asset_name, True, job.settings.meshlet_triangles)
        pack = parse_pack(texture_stage.texture(bundle, job, NS(materials=[], size=64, fill=None)))
        mesh = read_bundle_mesh(mesh_bundle.decode(bundle)[0], job.asset_name)
        luvs = uv_transfer.decode(pack[uv_transfer.name_for_mesh(job.asset_name)][1])
        first = np.asarray(mesh.tris)
        paged = held_pages.match(hold, mesh.pos, first)[0] >= 0
        self.assertGreaterEqual(paged.sum(), 2 * row["triangles"])
        self.assertTrue((luvs.codes[paged] != uv_transfer.PLAIN).all(), "a seam between two pictures draws plain")

        # Drawn, the page over its vertices has the mean of the leaves, at every level alike.
        own = geometry.tri_mat == leaf
        vertex = geometry.rgb[geometry.tris[own]].reshape(-1, geometry.rgb.shape[1])[:, :3].mean(axis=0) / 255
        page = scaled_texture.unpack(hold.pages[0])
        palette = np.array(page.indexed.palette) / (128 >> page.scale)
        want = np.mean([(np.array([c // 2, c]) / 255) ** 2.2 for c in COLOURS], axis=0)
        for level in page.indexed.levels:
            got = ((vertex * palette[np.array(level)]) ** 2.2).mean(axis=(0, 1))
            np.testing.assert_allclose(got[:2], want, rtol=0.12)

    @needs_llvm
    def test_a_plant_too_large_to_judge_stays_as_it_is_and_is_reported(self):
        job = self.job()
        src = load_source(job.settings)
        cell = min(self.SIZE) / 1500
        with patch.object(bodies, "_views", side_effect=AssertionError("the rays are counted first")):
            found, report = bodies.find_bodies(src, 0.5, None, 1.0, cell * bodies.CELLS / bodies.WALK,
                                               np.ones(len(src.tri_v), bool))
        self.assertEqual(found, [])
        row, = report
        self.assertEqual((row["kept"], row["triangles"], row["copies"]), (False, 0, 2))
        self.assertGreater(row["rays"], bodies.VIEW_RAYS)

    def test_the_setting_needs_an_alpha_mask_and_probes(self):
        path = self.job().settings.path
        for line in ("alpha_mask = { keep_alpha = 0.5 }\n", "probes = {}\n"):
            path.write_text(IMPORT.replace(line, ""))
            with self.assertRaisesRegex(SettingsError, "geometry.bodies"):
                load_import_settings(path)


if __name__ == "__main__":
    unittest.main()
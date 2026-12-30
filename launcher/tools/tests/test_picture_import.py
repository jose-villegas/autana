"""A sign through the importer: its face leaves the simplifier as a textured outline that every later stage keeps."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import mesh_bundle, mesh_import  # noqa: E402
from r3d.import_settings import SettingsError, load_import_settings  # noqa: E402
from r3d.lod.levels_stage import levels  # noqa: E402
from r3d.lit_mesh import read_bundle_mesh  # noqa: E402
from r3d.mesh_source import load_source  # noqa: E402
from r3d.obj import alpha_tested  # noqa: E402
from r3d.source.pictures import Picture  # noqa: E402
from r3d.texture import held_pages, texture_stage, uv_transfer  # noqa: E402
from r3d.views.probes import ProbeViews  # noqa: E402
from tests.r3d_env import baked_start, import_job, needs_llvm  # noqa: E402
from tests.test_pictures import FULL, picture_texture, Scene  # noqa: E402

VIEW = ProbeViews([np.array([30.0, 20.0, 120.0, 0.0, 0.0, -1.0])], [], {"spacing": 100.0})
IMPORT = """[source]
path = "source.obj"
credit = "synthetic"
[output]
position_scale = 8
[geometry]
{pictures}
simplify = {{ dense_edge = 1000.0, seal_seams = false, colour_deviation = 1.0 }}
probes = {{}}
[[variants]]
name = "sign"
triangles = {budget}
"""


class PictureImportTests(unittest.TestCase):
    def job(self, *, on=True, budget=400, arm=(), wall=15, scene=None):
        """A sign, or `scene`, before a bumpy wall, `wall` quads a side, that the budget makes the simplifier thin."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        scene = scene or Scene().sign()
        for quad in arm:
            scene.fan(quad, ((0, 0),) * 4, 0, 0)
        rng = np.random.default_rng(2)
        grid = np.stack(np.meshgrid(np.linspace(-60, 120, 16), np.linspace(-60, 120, 16)), axis=-1)
        bumps = np.dstack([grid, -20 + rng.uniform(-0.3, 0.3, grid.shape[:2])])
        for y in range(wall):
            for x in range(wall):
                scene.fan([bumps[y, x], bumps[y, x + 1], bumps[y + 1, x + 1], bumps[y + 1, x]], ((0, 0),) * 4, 1, 0)
        shown = 255 * picture_texture().levels[0][..., :3] ** (1 / 2.2)
        Image.fromarray(np.rint(shown).astype(np.uint8)).save(root / "print.png")
        (root / "source.mtl").write_text("newmtl plain\nKd 0.5 0.5 0.5\nnewmtl print\nKd 1 1 1\nmap_Kd print.png\n")
        lines = ["mtllib source.mtl", *("v %r %r %r" % tuple(map(float, p)) for p in scene.p),
                 *("vt %r %r" % tuple(map(float, uv)) for uv in scene.uv)]
        for number, (owner, material) in enumerate(zip(scene.o, scene.m)):
            lines += [f"o object_{owner}"] if number == 0 or owner != scene.o[number - 1] else []
            lines += [f"usemtl {('plain', 'print')[material]}",
                      "f " + " ".join(f"{i + 1}/{i + 1}" for i in scene.v[number])]
        return import_job(root, "sign.import.toml", lines,
                          IMPORT.format(pictures="pictures = true" if on else "", budget=budget))

    def baked(self, job, view=VIEW):
        return baked_start(job, None, view)

    @needs_llvm
    def test_the_face_is_two_held_triangles_inside_the_budget(self):
        job = self.job(budget=300)
        geometry, data = self.baked(job)
        self.assertEqual(geometry.mesh_report["picture_triangles"], 2)
        self.assertEqual([(row["status"], row["reason"]) for row in geometry.mesh_report["pictures"]],
                         [("picture", "flat board")])
        self.assertLessEqual(geometry.mesh_report["scene_total"], 300)
        self.assertEqual(geometry.mesh_report["scene_total"], len(geometry.tris))
        self.assertFalse(geometry.tri_double[-2:].any())
        front = geometry.positions[geometry.tris][:, :, 2] == 0
        self.assertEqual(int(front.all(axis=1).sum()), 2, "the source face itself is gone")
        pages = held_pages.read(mesh_bundle.decode(data)[0])
        self.assertEqual((len(pages.pages), len(pages.rows)), (1, 2))

    @needs_llvm
    def test_a_mesh_of_pictures_alone_keeps_them(self):
        job = self.job(wall=0)
        geometry, data = self.baked(job)
        self.assertEqual((len(geometry.tris), geometry.fixed_count, geometry.mesh_report["scene_total"]), (2, 2, 2))
        self.assertEqual(geometry.mesh_report["object_triangles"], [dict(name="object_0", triangles=2)])
        np.testing.assert_array_equal(geometry.positions[geometry.tris][:, :, 2], 0)
        pages = held_pages.read(mesh_bundle.decode(data)[0])
        self.assertEqual((len(pages.pages), len(pages.rows)), (1, 2))
        bundle = levels(data, job.asset_name, True, job.settings.meshlet_triangles)
        self.assertTrue(texture_stage.texture(bundle, job, SimpleNamespace(materials=[], size=64, fill=None)))

    def test_two_prints_on_one_board_leave_as_one_picture(self):
        board = Scene().sign(140.0, 40.0, depth=2.0, material=0)
        for left in (0, 80):
            board.fan([(left, 0, 0.2), (left + 60, 0, 0.2), (left + 60, 40, 0.2), (left, 40, 0.2)], FULL, 0, 1)
        job = self.job(wall=0, scene=board)
        source = load_source(job.settings)

        def nearest(points, normals):
            return np.where(normals[:, 2] > -0.5, 100.0, np.inf)

        with patch.object(mesh_import.selection, "probe_views", return_value=VIEW), \
                patch.object(mesh_import.selection.card_emit, "source_query"), \
                patch.object(mesh_import.selection, "nearest_seen", return_value=nearest):
            plan = mesh_import.selection.select_source(job, None, source, alpha_tested(source.textures), carve=False)
        (picture,) = plan.pictures
        self.assertEqual(picture.rows.tolist(), list(range(len(source.tri_v))))
        self.assertEqual([row["reason"] for row in plan.picture_report], ["solid board", "on another's board"])

    def test_only_an_object_with_a_picture_is_sized_with_it(self):
        p = np.array([(0, 0, 0), (3, 0, 0), (3, 4, 0), (0, 1, 0)], dtype=float)
        source = SimpleNamespace(p=p, tri_v=np.array([(0, 1, 2), (0, 1, 3), (0, 1, 2)]), tri_o=np.array([0, 0, 1]),
                                 object_names=["sign", "wall", "gone"])
        diagonals = mesh_import.whole_diagonals(source, np.array([1, 2]), [SimpleNamespace(owner=0, rows=np.array([0]))])
        self.assertEqual(diagonals.tolist(), [5.0, 0.0, 0.0])

    @needs_llvm
    def test_pictures_alone_stay_inside_the_budget(self):
        with self.assertRaisesRegex(SettingsError, "budget 1"):
            self.baked(self.job(wall=0, budget=1))

    @needs_llvm
    def test_an_arm_reaches_the_flat_board_whole(self):
        ring = [(10, -4), (14, -4), (14, -1), (10, -1)]
        arm = [[(58, *ring[k]), (90, *ring[k]), (90, *ring[(k + 1) % 4]), (58, *ring[(k + 1) % 4])] for k in range(4)]
        geometry, _ = self.baked(self.job(budget=60, arm=arm))
        corners = geometry.positions[geometry.tris]
        own = corners[(corners[..., 1].min(axis=1) >= 10) & (corners[..., 1].max(axis=1) <= 14)
                      & (corners[..., 0].min(axis=1) >= 57)]
        self.assertEqual(len(own), 8)
        near = own[own[..., 0] < 60]
        self.assertAlmostEqual(near[:, 2].max(), 0, delta=0.5)
        self.assertEqual(sorted({*np.round(own[own[..., 0] > 60][:, 2], 3)}), [-4, -1])

    @needs_llvm
    def test_a_seen_edge_is_held_and_draws_no_page(self):
        aside = ProbeViews([np.array([150.0, 20.0, 60.0, -0.8, 0.0, -0.6])], [], {"spacing": 100.0})
        job = self.job(budget=300, scene=Scene().sign().frame((0, 0, 60, 40), (-4, -4, 64, 44)))
        geometry, data = self.baked(job, aside)
        self.assertEqual([row["reason"] for row in geometry.mesh_report["pictures"]], ["solid board"])
        self.assertEqual(geometry.fixed_count, 10)
        self.assertEqual(geometry.mesh_report["scene_total"], len(geometry.tris))
        corners = geometry.positions[geometry.tris[-10:]].reshape(-1, 3)
        self.assertEqual({tuple(p) for p in corners.round(6).tolist()},
                         {(x, y, z) for x in (-4.0, 64.0) for y in (-4.0, 44.0) for z in (-6.0, 1.0)})
        pages = held_pages.read(mesh_bundle.decode(data)[0])
        self.assertEqual((len(pages.pages), len(pages.rows)), (1, 2), "only the print has a page")
        bundle = levels(data, job.asset_name, True, job.settings.meshlet_triangles)
        self.assertTrue(texture_stage.texture(bundle, job, SimpleNamespace(materials=[], size=64, fill=None)))

    @needs_llvm
    def test_levels_and_texture_draw_the_picture(self):
        job = self.job()
        _, start = self.baked(job)
        bundle = levels(start, job.asset_name, True, job.settings.meshlet_triangles)
        rows = dict((name, (kind, blob)) for name, kind, blob in mesh_bundle.decode(bundle)[0])
        from asset.asset_pack import parse_pack

        pack = parse_pack(texture_stage.texture(bundle, job, SimpleNamespace(materials=[], size=64, fill=None)))
        mesh = read_bundle_mesh([(name, *row) for name, row in rows.items()], job.asset_name)
        luvs = uv_transfer.decode(pack[uv_transfer.name_for_mesh(job.asset_name)][1])
        drawn = np.asarray(mesh.tris)[luvs.codes != uv_transfer.PLAIN]
        self.assertGreaterEqual(len(drawn), 2)
        self.assertEqual(luvs.material_count, 1)
        at = np.asarray(mesh.pos)[drawn] / mesh.position_scale
        np.testing.assert_array_equal(at[..., 2], 0)
        uv = luvs.uvs[drawn] / 16
        np.testing.assert_allclose(uv[..., 0] / uv[..., 0].max(), at[..., 0] / 60, atol=0.02)
        np.testing.assert_allclose(uv[..., 1] / uv[..., 1].max(), 1 - at[..., 1] / 40, atol=0.02)

    @needs_llvm
    def test_off_by_default(self):
        geometry, data = self.baked(self.job(on=False))
        self.assertNotIn("pictures", geometry.mesh_report)
        self.assertIsNone(held_pages.read(mesh_bundle.decode(data)[0]))

    @needs_llvm
    def test_a_wall_leaves_with_its_light_in_its_page(self):
        job = self.job(on=False, budget=300)
        job.settings.walls = SimpleNamespace(texel=1.0)
        geometry, data = self.baked(job)
        wall = geometry.positions[geometry.tris][:, :, 2]
        self.assertLess(geometry.mesh_report["scene_total"], 100, "the wall had 450")
        self.assertLess(np.ptp(wall[wall.max(axis=1) < -10]), 0.5)
        pages = held_pages.read(mesh_bundle.decode(data)[0])
        self.assertEqual(len(pages.rows), geometry.mesh_report["picture_triangles"])

    @needs_llvm
    def test_a_mesh_whose_walls_show_nothing_holds_no_page(self):
        job = self.job(on=False, budget=300)
        job.settings.walls = SimpleNamespace(texel=1.0)
        with patch.object(mesh_import, "wall_pictures", return_value=[]):
            geometry, data = self.baked(job)
        self.assertNotIn("picture_triangles", geometry.mesh_report)
        self.assertIsNone(held_pages.read(mesh_bundle.decode(data)[0]))

    def test_walls_of_one_material_share_a_page_and_a_mesh_draws_only_so_many(self):
        tile, points = np.full((64, 128, 3), 0.4), np.array([(0, 0, 0), (128, 0, 0), (128, 64, 0)], float)

        def shown(wall, *_, **__):
            return [Picture(0, np.array([wall]), wall // 2, np.eye(3), np.array([0.0, 64.0, 0.0]), (128.0, 64.0),
                            tile * (1 - 0.01 * wall), points, np.array([(0, 1, 2)]), np.full((3, 2), np.nan))]

        rest = SimpleNamespace(pictures=[], walls=[0, 1, 2], bodies=[])
        job = SimpleNamespace(settings=SimpleNamespace(walls=SimpleNamespace(texel=1.0)))
        src = SimpleNamespace(tri_v=np.zeros((3, 3), int))
        with patch.object(mesh_import, "wall_pictures", shown):
            *_, page, entries = mesh_import.shade_flat(rest, job, None, src, None, None)
            self.assertEqual((page.tolist(), len(entries)), ([0, 0, 1], 2))
            with patch.object(mesh_import.uv_transfer, "MATERIALS_MAX", 1), \
                    self.assertRaisesRegex(SettingsError, "geometry.walls"):
                mesh_import.shade_flat(rest, job, None, src, None, None)

        # The texture stage numbers the source's own textures beside the pages.
        job.object, scene = SimpleNamespace(name="street"), SimpleNamespace(path="street.scene.toml")
        src.names, src.textures = ["brick", "stone"], [1, 1]
        with patch.object(mesh_import, "wall_pictures", shown), \
                patch("r3d.texture.texture_settings.renderer_textures", return_value=SimpleNamespace(materials=["*"])):
            for limit in (4, 3):
                with patch.object(mesh_import.uv_transfer, "MATERIALS_MAX", limit):
                    if limit == 4:
                        self.assertEqual(len(mesh_import.shade_flat(rest, job, scene, src, None, None)[-1]), 2)
                    else:
                        with self.assertRaisesRegex(SettingsError, "2 picture pages and 2 textured materials"):
                            mesh_import.shade_flat(rest, job, scene, src, None, None)

    def test_walls_are_off_unless_asked_and_need_probes(self):
        path = self.job(on=False).settings.path
        plain = path.read_text()
        self.assertIsNone(load_import_settings(path).walls)
        path.write_text(plain.replace("[geometry]\n", "[geometry]\nwalls = { texel = 4.5 }\n"))
        self.assertEqual(load_import_settings(path).walls.texel, 4.5)
        for bad in (path.read_text().replace("4.5", "0"), path.read_text().replace("probes = {}\n", "")):
            path.write_text(bad)
            with self.assertRaisesRegex(SettingsError, "geometry.walls"):
                load_import_settings(path)

    def test_the_setting_needs_probes(self):
        path = self.job().settings.path
        path.write_text(path.read_text().replace("probes = {}\n", ""))
        with self.assertRaisesRegex(SettingsError, "probes"):
            load_import_settings(path)


if __name__ == "__main__":
    unittest.main()

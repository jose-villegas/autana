"""A renderer whose textures are filled: its levels cut every cluster until each textured triangle has a chart."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d import lit_mesh, mesh_bundle  # noqa: E402
from r3d.geometry import face_normals  # noqa: E402
from r3d.import_settings import SettingsError  # noqa: E402
from r3d.lit_mesh import build_lit_mesh, bundle_entries, read_bundle_mesh  # noqa: E402
from r3d.lod.levels_stage import levels  # noqa: E402
from r3d.texture import source_charts, texture_settings, uv_transfer as luvs  # noqa: E402

CELLS = 24
CELL = 10
SCALE = 4
SIZE = 64
CLUSTER = 32
NAMES = ("Cobble", "Brick", "Slab")


def ground(patch=3):
    """(points, triangles, source): flat ground whose squares of `patch` cells take three materials in turn."""
    across, along = np.meshgrid(np.arange(CELLS + 1), np.arange(CELLS + 1))
    points = np.column_stack([across.ravel(), 0 * across.ravel(), along.ravel()]).astype(float) * CELL
    corner = (np.arange(CELLS)[:, None] * (CELLS + 1) + np.arange(CELLS)).ravel()
    quads = np.column_stack([corner, corner + CELLS + 1, corner + CELLS + 2, corner + 1])
    tris = quads[:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    column, row = corner % (CELLS + 1) // patch, corner // (CELLS + 1) // patch
    texture = SimpleNamespace(levels=[np.full((16, 16, 3), 0.5)])
    source = SimpleNamespace(p=points, tri_v=tris, tri_t=tris, uv=points[:, [0, 2]] / (CELL * 8), names=list(NAMES),
                             tri_m=np.repeat((column + row) % len(NAMES), 2), textures=[texture] * len(NAMES))
    return points, tris, source


def filled(lod, fill, source, points, tris):
    """(mesh, its codes) of the levels made with this `fill`."""
    textures = SimpleNamespace(materials=list(NAMES), size=SIZE, fill=fill)
    mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int), position_scale=SCALE,
                          meshlet_triangles=CLUSTER)
    with mock.patch("r3d.mesh_source.load_source", return_value=source):
        data = levels(mesh_bundle.encode(bundle_entries("m", mesh), []), "m", lod, CLUSTER, textures=textures,
                      settings=SimpleNamespace())
    stored = read_bundle_mesh(mesh_bundle.decode(data)[0], "m")
    rows = source_charts.source_entries(stored, "m", source, source_charts.source_layout(source, SIZE), list(NAMES),
                                        limit=fill or source_charts.ERROR_LIMIT)
    return stored, luvs.decode({name: blob for name, _, blob in rows}[luvs.name_for_mesh("m")]).codes


class TextureFillTests(unittest.TestCase):
    def test_every_level_draws_its_ground_textured(self):
        points, tris, source = ground()
        for lod in (False, True):
            with self.subTest(lod=lod):
                _, before = filled(lod, None, source, points, tris)
                self.assertGreater((before == luvs.PLAIN).sum(), 0, "a cluster over three materials draws one plain")
                stored, codes = filled(lod, 8.0, source, points, tris)
                fine = np.repeat(lit_mesh.finest(stored), [cluster[3] for cluster in stored.clusters])
                self.assertEqual((codes[fine] == luvs.PLAIN).sum(), 0)
                self.assertEqual(fine.sum(), len(tris))
                if lod:
                    self.assertGreater(len(stored.groups), 0)
                    corners = source_charts.corner_uvs(stored.pos / SCALE, stored.tris,
                                                       source_charts.source_layout(source, SIZE), 8.0)
                    spans = face_normals(stored.pos, stored.tris)[1] > 0
                    np.testing.assert_array_equal((codes == luvs.PLAIN)[spans],
                                                  (corners.material == source_charts.UNMAPPED)[spans])

    def test_without_a_fill_the_levels_never_load_the_source(self):
        points, tris, _ = ground()
        mesh = build_lit_mesh(points, np.full((len(points), 3), 90), tris, np.zeros(len(tris), int),
                              position_scale=SCALE)
        data = mesh_bundle.encode(bundle_entries("m", mesh), [])
        with mock.patch("r3d.mesh_source.load_source", side_effect=AssertionError("loaded")):
            plain = levels(data, "m", True, CLUSTER)
            self.assertEqual(plain, levels(data, "m", True, CLUSTER, settings=SimpleNamespace(),
                                           textures=SimpleNamespace(materials=["Cobble"], size=SIZE, fill=None)))

    def test_the_setting_reads_back_and_names_its_mistakes(self):
        row = '[[renderers]]\nobject = "a"\nmaterials = ["Cobble"]\nsize = 64\n'

        def read(extra):
            with tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder) / "s.textures.toml"
                path.write_text(row + extra)
                return texture_settings.load(path)["a"].fill

        self.assertIsNone(read(""))
        self.assertEqual(read("fill = 8.0\n"), 8.0)
        with self.assertRaisesRegex(SettingsError, "fill"):
            read("fill = 1.0\n")


if __name__ == "__main__":
    unittest.main()

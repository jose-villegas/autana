"""Far-level selection, textured card bakes and the view mesh's cluster order."""

from dataclasses import replace
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from tests.r3d_env import needs_llvm
from tests.test_impostor import carved_of, source_of

STRIP_SIDE = 4
LATHE_SEGMENTS = 32
LATHE_PROFILE = ((0.5, -1.0), (1.0, 0.0), (0.5, 1.0))


class FarChainTests(unittest.TestCase):
    def test_keeps_only_measured_levels_with_strictly_increasing_error(self):
        from r3d.cards.far_chain import FAR_AXIAL, FAR_CARDS, FAR_VIEWS, FarLevel, far_chain

        views, cards, axial = (FarLevel(kind, {}, error, 0, False)
                               for kind, error in zip((FAR_VIEWS, FAR_CARDS, FAR_AXIAL), (0.5, 1.0, 1.5)))
        candidates = [views, cards, axial]
        self.assertEqual(far_chain(candidates, lambda level: 8), candidates)
        for rejected in (None, 0.25, 0.5):
            middle = cards if rejected is None else replace(cards, error=rejected)

            def measure(level):
                return None if rejected is None and level is middle else 8

            self.assertEqual(far_chain([views, middle, axial], measure), [views, axial])
        self.assertEqual(far_chain(candidates, lambda level: None if level is views else 8), [cards, axial])


@needs_llvm
class FarBakeTests(unittest.TestCase):
    def setUp(self):
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        azimuth = np.linspace(0, 2 * np.pi, LATHE_SEGMENTS, endpoint=False)
        ring = np.column_stack((np.cos(azimuth), np.zeros_like(azimuth), np.sin(azimuth)))
        points = np.concatenate([radius * ring + [0, y, 0] for radius, y in LATHE_PROFILE])
        lower = np.arange(LATHE_SEGMENTS)
        adjacent = (lower + 1) % LATHE_SEGMENTS
        strip = np.concatenate([np.column_stack((lower, adjacent, lower + LATHE_SEGMENTS)),
                                np.column_stack((adjacent, adjacent + LATHE_SEGMENTS, lower + LATHE_SEGMENTS))])
        triangles = np.concatenate([strip + i * LATHE_SEGMENTS for i in range(len(LATHE_PROFILE) - 1)])
        settings, self.src = source_of(root, {'lathe': (points, triangles)})
        self.carved = carved_of(self.src, 0)
        self.args = self.src, self.carved, settings.alpha_keep, settings.seed

    def test_axial_keeps_the_lathe_and_averages_covered_views(self):
        from r3d.cards import AXIAL_TURNS
        from r3d.cards.axial import make_axial
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.texture import texture_asset, uv_transfer

        def radiance(points, normal):
            return 0.5 + 0.25 * normal

        with patch('r3d.cards.emit.cut_texture', wraps=texture_asset.cut_texture) as encode:
            axial = make_axial(*self.args, radiance, 0.0)
        self.assertGreater(AXIAL_TURNS, 1)
        self.assertEqual(len(axial.shape['tris']), len(QUAD_TRIANGLES))
        np.testing.assert_array_equal(axial.shape['positions'][:, 2], 0)
        mask, colours, _ = encode.call_args.args
        texels = axial.shape['vertex_uvs'] // (1 << uv_transfer.UV_SHIFT)
        x, y = (texels.min(axis=0) + texels.max(axis=0)) // 2
        self.assertTrue(mask[y, x])
        self.assertFalse(mask[texels[0, 1], texels[0, 0]])
        from r3d.light import LIGHT_GAMMA

        np.testing.assert_allclose(colours[mask], np.broadcast_to(0.5 ** (1 + LIGHT_GAMMA), colours[mask].shape),
                                   atol=1e-6)

    def test_views_bake_bin_centres_and_keep_one_ordered_cluster_per_view(self):
        from r3d import mesh_import
        from r3d.cards.views import make_views, strip_row, view_directions
        from r3d.cards.impostor import make_impostor
        from r3d.cards.axial import make_axial
        from r3d.texture import texture_asset

        light = lambda points, normal: 1.0  # noqa: E731
        strip, grid = (make_views(*self.args, STRIP_SIDE, symmetric, light, 0.0) for symmetric in (True, False))
        expected = (np.arange(STRIP_SIDE) + 0.5) * (np.pi / 2) / STRIP_SIDE
        normals = strip.shape['normals'][::len(mesh_import.QUAD_CORNERS)]
        np.testing.assert_allclose(normals, np.column_stack((np.zeros_like(expected), np.sin(expected),
                                                            np.cos(expected))), atol=1e-12)
        np.testing.assert_array_equal(strip_row(normals, STRIP_SIDE), np.arange(STRIP_SIDE))
        np.testing.assert_allclose(grid.shape['normals'][::len(mesh_import.QUAD_CORNERS)],
                                   view_directions(STRIP_SIDE, True), atol=1e-12)
        for level in (strip, grid, make_impostor(*self.args, light, 0.0), make_axial(*self.args, light, 0.0)):
            self.assertTrue(all(page.format == texture_asset.INDEX4_CUT for page in level.shape['pages']))
        from types import SimpleNamespace

        job = SimpleNamespace(renderer=SimpleNamespace(face_samples=False),
                              settings=SimpleNamespace(meshlet_triangles=32, lod=True))
        geometry = SimpleNamespace(scale={})
        for level in (strip, grid):
            mesh, _ = mesh_import.far_mesh(job, geometry, level, np.eye(3), mesh_import.NULL_RECORDER)
            shape = level.shape
            self.assertEqual(len(mesh.clusters), len(shape['page_of_card']))
            self.assertEqual(mesh.page_of_cluster, shape['page_of_card'])
            for k, (first, count, *_other) in enumerate(mesh.clusters):
                start = k * len(mesh_import.QUAD_CORNERS)
                stop = start + len(mesh_import.QUAD_CORNERS)
                self.assertEqual(count, stop - start)
                self.assertEqual(sorted(map(tuple, mesh.vertex_uvs[first:first + count])),
                                 sorted(map(tuple, shape['vertex_uvs'][start:stop])))
                np.testing.assert_allclose(mesh.pos[first:first + count] / mesh.position_scale,
                                           shape['positions'][start:stop], atol=1 / mesh.position_scale)

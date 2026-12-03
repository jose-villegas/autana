"""Source ownership and welded simplifier groups."""

import pathlib
import sys
import unittest

import numpy as np
from scipy.spatial import ConvexHull

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import simplify as owner
from soup import edge_counts
from tests.r3d_env import needs_llvm  # noqa: E402


def props():
    n = 300
    k = np.arange(n)
    y = 1 - 2 * (k + 0.5) / n
    angle = k * np.pi * (3 - np.sqrt(5))
    radius = np.sqrt(1 - y * y)
    p = np.column_stack([radius * np.cos(angle), y, radius * np.sin(angle)])
    t = ConvexHull(p).simplices
    return np.concatenate([p + [0, 0, 5], p + [0, 0, 100]]), np.concatenate([t, t + n]), np.repeat([0, 1], len(t))


class ObjectBudgetTests(unittest.TestCase):
    def test_shared_edge_and_free_object(self):
        p = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
                      [5, 0, 0], [6, 0, 0], [5, 1, 0]], dtype=float)
        t = np.arange(9).reshape(-1, 3)
        groups = owner.object_groups(p, t, np.arange(3))
        self.assertEqual(groups[0], groups[1])
        self.assertNotEqual(groups[0], groups[2])


    @needs_llvm
    def test_ownership_through_bake_geometry(self):
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from r3d import mesh_import as importer, mesh_source
        p, t, o = props()
        uv = np.array([[0., 0.], [1., 0.]])
        tt = np.ones_like(t)
        masked_rows = 10
        tt[:masked_rows] = 0
        texture = NS(levels=[np.zeros((1, 1, 4))],
                     sample=lambda coords, lod: np.column_stack([np.ones((len(coords), 3)), coords[:, 0]]))
        src = NS(p=p, uv=uv, tri_v=t, tri_t=tt, tri_m=o.copy(), tri_o=o.copy(),
                 object_names=['near', 'far'], names=['plain', 'leaf'], textures=[texture, texture])
        settings = NS(seed=5, position_scale=None, alpha_keep=0.5, double_sided=[], cards=None, curves=False,
                      thin=NS(material='leaf', keep=0.7),
                      simplify=NS(dense_edge=0.5, seal_seams=True, colour_deviation=1),
                      meshes=[{'match': {'object': 'far'}}])
        job = NS(settings=settings, renderer=NS(visibility=NS(source='camera_region', rounds=1),
                                                variant=NS(name='full', triangles=2000)), bake=None)
        probe_source = NS(**vars(src))
        stages = []
        def mask(*args, **kwargs):
            result = original_mask(*args, **kwargs)
            self.assertEqual(len(result[0]), np.count_nonzero(result[3]))
            stages.append('alpha')
            return result
        def probe_query(source, alpha_keep):
            self.assertIs(source, probe_source)
            self.assertEqual(alpha_keep, settings.alpha_keep)
            np.testing.assert_array_equal(source.tri_v, t)
            np.testing.assert_array_equal(source.tri_t, tt)
            np.testing.assert_array_equal(source.tri_o, o)

        def visible(p, triangles, *args, unit):
            np.testing.assert_array_equal(triangles, t[masked_rows:], "visibility sees the alpha-masked triangles")
            keep = np.ones(len(triangles), dtype=bool)
            keep[::11] = False
            stages.append('visibility')
            return keep
        def dense(p, triangles, ownership, *args):
            self.assertEqual(len(ownership), len(triangles))
            result = owner.densify(p, triangles, ownership, *args)
            self.assertEqual(len(result[2]), len(result[1]))
            stages.append('thin/dense')
            return result
        original_repair = owner.repair
        def repair(p, c, triangles, ownership, *args):
            self.assertEqual(len(ownership), len(triangles))
            result = original_repair(p, c, triangles, ownership, *args)
            self.assertEqual(len(result[2]), len(result[3]))
            stages.append('seal')
            return result
        original_mask = mesh_source.drop_masked
        camera = NS(component=NS(near_z=0.1))
        region = NS(camera=camera, region=([-1.] * 3, [1.] * 3))
        with patch.object(importer, 'load_source', side_effect=[src, probe_source]) as load, \
                patch.object(importer, 'RayQuery'), \
                patch.object(importer, 'path_light_for', return_value=None), \
                patch.object(mesh_source, 'drop_masked', side_effect=mask), \
                patch.object(importer.probes, 'source_query', side_effect=probe_query) as query, \
                patch.object(importer.probes, 'free_space', return_value=(np.zeros((1, 3)), ('kept',))), \
                patch.object(importer, 'visible_from_region', side_effect=visible), \
                patch.object(importer, 'densify', side_effect=dense), \
                patch.object(owner, 'repair', side_effect=repair), \
                patch.object(importer, 'shade_unlit', side_effect=lambda src, mat, p, t, double: (p, np.full_like(p, 100), t)):
            result = importer.bake_geometry(job, region, carve=True)
        query.assert_called_once()
        self.assertEqual(load.call_args_list[-1].args, (settings, np.float32))
        self.assertEqual(stages, ['alpha', 'visibility', 'thin/dense', 'seal'])
        _, (positions, _, faces, materials) = result.shapes[0]["copies"][0]
        self.assertGreater(len(faces), 0)
        self.assertTrue(np.all(materials == 1))
        self.assertTrue(np.all(positions[faces][:, :, 2] > 40))



    def test_no_new_cracks(self):
        from r3d.meshopt import PERMISSIVE, REGULARIZE
        from test_r3d_detail import sphere

        p, t = sphere(rings=10)
        # Two source objects tile one closed surface; independent passes would open its seam.
        o = (p[t].mean(axis=1)[:, 0] > 0).astype(int)
        budget = 3 * len(t) // 4
        pieces = []
        for label in (0, 1):
            sp, _, st, _ = owner._run_pass(p, np.full_like(p, 100), t[o == label], o[o == label],
                                          budget // 2, 1, REGULARIZE | PERMISSIVE)
            pieces.append(sp[st])
        independent = np.concatenate(pieces)
        independent_edges = np.sort(np.concatenate([independent[:, [0, 1]], independent[:, [1, 2]],
                                                    independent[:, [2, 0]]]), axis=1).reshape(-1, 6)
        _, independent_count = np.unique(independent_edges, axis=0, return_counts=True)
        self.assertTrue(np.any(independent_count == 1))
        result = owner.simplify(p, np.full_like(p, 100), t, o, budget, allocation=owner.Allocation(tri_o=o), colour_deviation=1)
        sp, _, st, _ = result
        count = edge_counts(st)
        np.testing.assert_array_equal(count, np.full(len(count), 2))
        self.assertLess(len(st), len(t))
        self.assertEqual(len(np.unique(sp, axis=0)), len(sp))


if __name__ == '__main__':
    unittest.main()

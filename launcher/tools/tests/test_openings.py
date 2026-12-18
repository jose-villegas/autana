"""Geometric opening cards on synthetic walls and interiors."""

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from tests.r3d_env import needs_llvm  # noqa: E402

UNIT = 1.0
STREET_EYES = np.array([[-.1, 0, 3], [0, .1, 3], [.1, 0, 3]])
WALL, SCREEN, INTERIOR, EXTRA = range(4)
# Metre-scale fixtures need millimetre output ticks to resolve the individual slats.
TICKS_PER_METRE = 1000


def fixture(*, panel=False, extra=None, window=None):
    points, triangles, owners = [], [], []

    def quad(owner, corners):
        start = len(points)
        points.extend(corners)
        triangles.extend(np.array([[0, 1, 2], [2, 1, 3]]) + start)
        owners.extend([owner] * 2)

    def rectangle(owner, x0, y0, x1, y1, z):
        quad(owner, [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)])

    if window in ('paired', 'nested'):
        rectangle(WALL, -2., -2., -1., 2., 0.)
        rectangle(WALL, 1., -2., 2., 2., 0.)
        rectangle(WALL, -1., -2., 1., -1., 0.)
        rectangle(WALL, -1., 1., 1., 2., 0.)
        if window == 'paired':
            rectangle(WALL, -.1, -1., .1, 1., 0.)
        else:
            rectangle(WALL, -.5, -.5, -.4, .5, 0.)
            rectangle(WALL, .4, -.5, .5, .5, 0.)
            rectangle(WALL, -.4, -.5, .4, -.4, 0.)
            rectangle(WALL, -.4, .4, .4, .5, 0.)
    else:
        rectangle(WALL, -2, -2, -.5, 2, 0)
        rectangle(WALL, .5, -2, 2, 2, 0)
        rectangle(WALL, -.5, -2, .5, -.5, 0)
        rectangle(WALL, -.5, .5, .5, 2, 0)
        rectangle(SCREEN, -.5, -.5, -.25, .5, -.15)
        near, far, side = -.25, -1.5, .55
        rectangle(INTERIOR, -side, -side, side, side, far)
        if not panel:
            for x in (-side, side):
                quad(INTERIOR, [(x, -side, near), (x, -side, far), (x, side, near), (x, side, far)])
            for y in (-side, side):
                quad(INTERIOR, [(-side, y, near), (-side, y, far), (side, y, near), (side, y, far)])
        if extra == 'hidden':
            quad(EXTRA, [(-.1, -.1, -2), (.1, -.1, -2), (0, .1, -2), (0, .1, -2.2)])
        if extra == 'protruding':
            quad(EXTRA, [(0, -.1, -.4), (0, .1, -.4), (1.2, -.1, .2), (1.2, .1, .2)])
    return SimpleNamespace(p=np.array(points), tri_v=np.array(triangles), tri_o=np.array(owners),
                           tri_m=np.zeros(len(triangles), dtype=int), textures=[None])


class RectangleTests(unittest.TestCase):
    def test_neighbour_fan(self):
        from r3d.cards.openings.ornaments import crosses, rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        # One tip just in front of the plane fans into the deep back of a clipped neighbour.
        p = np.array([[-1., 0., .009], [0., -.4, -3.92], [0., 0., -3.92],
                      [0., .4, -3.92], [.2, .5, -3.92]])
        fan = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4]])
        self.assertTrue(crosses(card, p[fan]).all())
        # A face receding behind the card merely touches the plane at its boundary.
        touching = p.copy()
        touching[0, 2] = 0.
        touching[1:, 2] = -.5
        self.assertFalse(crosses(card, touching[fan]).any())
        self.assertFalse(crosses(card, p[fan] - [1., 0., 0.]).any())


    def test_merge_and_edges(self):
        from r3d.cards.openings.ornaments import rectangles, MARGIN
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        for window, count in [(None, 1), ('paired', 2)]:
            src = fixture(window=window)
            plane = wall_planes(src, UNIT)[0]
            holes = wall_holes(src, plane)
            card, = rectangles(src, plane, holes)
            self.assertEqual(len(card.members), count)
            self.assertTrue((card.margin <= MARGIN).all())
            self.assertTrue((card.lo >= plane.uv(src.p).min(axis=0)).all())
            self.assertTrue((card.hi <= plane.uv(src.p).max(axis=0)).all())
            nested, = rectangles(src, plane, holes + holes[:1])
            self.assertEqual(len(nested.members), count + 1)

    def test_cut_and_stitch(self):
        from r3d.cards.openings.ornaments import cut_wall, rectangles, crosses
        from r3d.cards.openings.emit import stitched_mesh, RIM_TRIANGLES
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True, extra='protruding')
        src.colors, src.uv, src.tri_t = None, np.empty((0, 2)), src.tri_v
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        cut = cut_wall(src, [card])
        self.assertNotIn(SCREEN, cut.tri_o)
        self.assertTrue((cut.tri_o == EXTRA).any())
        self.assertFalse(crosses(card, cut.p[cut.tri_v]).any())
        border = cut.p[np.unique(cut.tri_v[cut.tri_o == WALL])]
        points, _, triangles = stitched_mesh(card, border)
        self.assertGreater(len(triangles), len(RIM_TRIANGLES))
        tick = 1 / TICKS_PER_METRE
        near_corner = np.array([[-1., -1. + tick, 0.], [-1., -1., 0.]])
        _, _, close = stitched_mesh(card, near_corner, tick)
        self.assertEqual(len(close), len(RIM_TRIANGLES) + 1)
        for vertex in border:
            if np.isclose(abs(vertex[:2]), 1).any() and np.max(abs(vertex[:2])) <= 1:
                self.assertTrue(np.isclose(points[triangles], vertex).all(axis=2).any())
    @staticmethod
    def panel_fixture(window=None):
        from tests.test_r3d_reference import sun_scene

        source = fixture(panel=True, window=window)
        if not window:
            vertices = np.array([[-.3, -.3, -.8], [.3, -.3, -.8], [0., .3, -.8]])
            source.tri_v = np.vstack((source.tri_v, np.arange(len(source.p), len(source.p) + len(vertices))))
            source.p = np.vstack((source.p, vertices))
            source.tri_o = np.append(source.tri_o, EXTRA)
            source.tri_m = np.append(source.tri_m, 0)
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.colors = None
        source.far_skin = None
        source.two_sided = False
        source.names = ['surface']
        source.materials = {'surface': {'Kd': (1., 1., 1.)}}
        source.object_names = list(map(str, range(EXTRA + 1)))
        job, scene = sun_scene([0., 0., 1.])
        scene.tonemap_white = 0.
        scene.indirect = SimpleNamespace(intensity=1.)
        scene.region = ((-1., -1., 2.), (1., 1., 4.))
        scene.camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=.1, half_fov_short_tan=.5)})
        job.bake.indirect = None
        job.bake.colour_merge_step = 1
        job.object = None
        job.settings = SimpleNamespace(seed=1, position_scale=TICKS_PER_METRE, alpha_keep=None, simplify=None, thin=None,
                                       meshes=[], double_sided=set())
        job.renderer = SimpleNamespace(visibility=None, face_samples=None, variant=SimpleNamespace(triangles=None))
        job.asset_name = 'fixture'
        return source, job, scene


    @needs_llvm
    def test_packed_window(self):
        from r3d import mesh_bundle, mesh_import, reference_render, lit_mesh
        from r3d.import_settings import load_geometry
        from r3d.cards.openings.emit import RIM_TRIANGLES

        source, job, scene = self.panel_fixture()
        with (patch.object(mesh_import, 'load_source', return_value=source),
              patch('r3d.mesh_source.load_source', return_value=source),
              patch.object(reference_render, 'load_source', return_value=source),
              patch('r3d.cards.openings.street.street_eyes', return_value=STREET_EYES),
              patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.)),
              tempfile.TemporaryDirectory() as directory):
            root = pathlib.Path(directory)
            path = root / (job.asset_name + mesh_bundle.SUFFIX)
            load_geometry({}, job.settings)
            mesh_import.write_baked(job, scene, root, job.asset_name)
            uncut = path.read_bytes()
            load_geometry({'openings': {'metre': UNIT}}, job.settings)
            loser = mesh_import.bake_geometry(job, scene, carve=True)
            mesh_import.write_baked(job, scene, root, job.asset_name, loser)
            self.assertEqual(uncut, path.read_bytes())
            self.assertFalse(loser.mesh_report['openings'][0]['card'])
            # Independent slats inside the rectangle have the card as their floor.
            for x in np.linspace(-.4, .4, 32):
                start = len(source.p)
                source.p = np.vstack((source.p, [[x, -.3, .1], [x + .01, -.3, .1], [x, .3, .1]]))
                source.tri_v = np.vstack((source.tri_v, np.arange(start, start + 3)))
                source.tri_m = np.append(source.tri_m, 0)
                source.tri_o = np.append(source.tri_o, SCREEN)
            source.tri_t = source.tri_v.copy()
            source.uv = np.zeros((len(source.p), 2))
            job.settings.lod = True
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
            mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
            entries, copies = mesh_bundle.decode(path.read_bytes())
            record, = mesh_bundle.opening_records(copies[0])
            self.assertIn(SCREEN, record['stand_in_objects'])
            choice = record['choice']
            self.assertGreater(choice['net'], 0)
            # The back wall covers the opening but lies behind the capture slab.
            self.assertEqual(choice['sky'], 0.)
            self.assertGreater(choice['beyond'], 0.)
            card = lit_mesh.read_bundle_mesh(entries, copies[0]['mesh'])
            self.assertEqual(len(card.tris), len(RIM_TRIANGLES) + choice['stitches'])
            self.assertGreater(choice['stitches'], 0)
            self.assertEqual(choice['net'], choice['uncut'] - choice['cut'] - len(card.tris))
            self.assertTrue(np.all(lit_mesh.finest_triangles(card)[3]))
            from r3d.cards.openings.rims import rim_ticks, rim_locks
            held = rim_ticks(copies, TICKS_PER_METRE, fit=True)
            wall = geometry.tris[geometry.owners == WALL]
            self.assertTrue(rim_locks(np.rint(geometry.positions * TICKS_PER_METRE), held)[wall].all())
            self.assertEqual(len(geometry.intersector.tris), len(source.tri_v))
            rest = lit_mesh.read_bundle_mesh(entries, job.asset_name)
            stitched = card.pos[card.tris]
            for mask in lit_mesh.object_cuts(rest):
                for visible, cluster in zip(mask, rest.clusters, strict=True):
                    if visible:
                        start, count = cluster[2:4]
                        for point in rest.pos[np.unique(rest.tris[start:start + count])]:
                            if point[2] == 0 and max(abs(point[:2])) == TICKS_PER_METRE:
                                self.assertTrue((stitched == point).all(axis=2).any())
            # The CPU levels stage reads the same card and holds from the packed start.
            from r3d.lod.levels_stage import levels
            entries, copies = mesh_bundle.decode(levels(path.read_bytes(), job.asset_name, True,
                                                        job.settings.meshlet_triangles))
            rebaked = lit_mesh.read_bundle_mesh(entries, copies[0]['mesh'])
            np.testing.assert_array_equal(rebaked.pos[rebaked.tris], stitched)
            load_geometry(dict(openings={'metre': UNIT},
                               simplify=dict(dense_edge=.35, seal_seams=False, colour_deviation=1.)), job.settings)
            job.renderer.variant.triangles = 1000
            fitted = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertIn('openings', fitted.mesh_report)
            self.assertTrue(all(row['triangles'] for row in fitted.mesh_report['object_triangles']))

            second, _, _ = self.panel_fixture()
            shift = np.array([6., 0., 0.])
            source.tri_v = np.vstack((source.tri_v, second.tri_v + len(source.p)))
            source.p = np.vstack((source.p, second.p + shift))
            source.tri_t = source.tri_v.copy()
            source.uv = np.zeros((len(source.p), 2))
            source.tri_m = np.r_[source.tri_m, second.tri_m]
            source.tri_o = np.r_[source.tri_o, second.tri_o + len(source.object_names)]
            source.object_names = list(map(str, range(len(source.object_names) * 2)))
            load_geometry({}, job.settings)
            baseline = mesh_import.bake_geometry(job, scene, carve=True)
            load_geometry({'openings': {'metre': UNIT}}, job.settings)
            mixed = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertTrue(baseline.shapes)
            # Repeated walls are stored as copy prototypes. Charge each placed copy.
            for row in mixed.mesh_report["openings"]:
                self.assertEqual(row["card"], row["uncut"] > row["cut"] + row["triangles"])
                self.assertGreater(row["uncut"], len(second.tri_v))

            # Isolate restoration from the shared error solver. load_geometry leaves simplify set.
            job.settings.simplify = None
            load_geometry({}, job.settings)
            baseline = mesh_import.bake_geometry(job, scene, carve=True)
            load_geometry({'openings': {'metre': UNIT}}, job.settings)
            mixed = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertCountEqual([row['card'] for row in mixed.mesh_report['openings']], [True, False])
            for owner in np.unique(second.tri_o) + len(second.object_names):
                def corners(mesh):
                    return mesh.positions[mesh.tris[mesh.owners == owner]].tobytes()
                self.assertEqual(corners(baseline), corners(mixed))



    def test_floor_rejects_crossing(self):
        from r3d.cards.openings.ornaments import rectangles, crosses
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes
        from r3d.simplify import rest_piece

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        points = np.array([[-1., 0., .009], [0., -.4, -3.92], [0., 0., -3.92],
                           [0., .4, -3.92], [.2, .5, -3.92], [-1., 0., -.5], [-1., -.4, -.5]])
        faces = np.array([[5, 1, 2], [5, 2, 3], [5, 3, 4], [0, 5, 6]])
        labels = np.zeros(len(faces), int)
        locks = np.zeros(len(points), bool)
        _, _, collapse = rest_piece(0, points, np.ones_like(points), faces, labels, labels, locks)
        from dataclasses import replace
        collapse = replace(collapse, cards=(card,), owners=None)
        fan = faces[:-1].copy()
        fan[:, 0] = 0
        self.assertFalse(crosses(card, points[faces]).any())
        with patch('r3d.simplify.simplify_with_update',
                   return_value=(points.copy(), np.ones_like(points), fan, np.arange(len(points)))):
            p, t, _ = collapse.run(np.inf, locks)
        self.assertFalse(crosses(card, p[t]).any())

    def test_level_rejects_changed_cut_faces(self):
        from r3d.lod.bake_levels import guarded_groups

        corners = np.array([[-100, -100, 0], [100, -100, 0], [100, 100, 0], [-100, 100, 0]])
        fine = np.array([[[-100, 0, -50], [0, -40, -392], [0, 40, -392]]])
        fan = fine.copy()
        fan[0, 0, 2] = 1
        coarse = [dict(own=i, corners=faces) for i, faces in enumerate((fine, fan, fine))]
        kept = np.ones(len(coarse), bool)
        guarded_groups(kept, coarse, [[], [], [1]], fine, [corners])
        self.assertEqual(kept.tolist(), [True, False, False])

        # The coarse cluster may expose another straight run after its interior collapses.
        a, b, mid, outside = corners[0], corners[1], [0, -100, 0], [0, -200, 0]
        wall = np.array([[a, mid, outside], [mid, b, outside]])
        cluster = dict(own=0, corners=wall)
        guarded_groups(np.ones(1, bool), [cluster], [[]], wall, [corners])
        self.assertEqual(len(cluster["corners"]), 1)
        self.assertEqual(set(map(tuple, cluster["corners"][0])), set(map(tuple, (a, b, outside))))

    def test_collapse_rejects_flip_and_fan(self):
        from r3d.cards.openings.ornaments import rectangles, collapse_edges, crosses
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes
        from r3d.objects.detail import SourceSurface

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        p = np.array([[-1., -1., 0.], [-1., 0., 0.], [-1., 1., 0.], [-2., 0., 0.]])
        t = np.array([[0, 1, 3], [1, 2, 3]])
        surface = SourceSurface(p, t)
        m = np.zeros(len(t), int)
        reduced, _ = collapse_edges([card], surface, p, t, m, .01, np.zeros(len(p), bool))
        self.assertEqual(len(reduced), 1)
        self.assertFalse(crosses(card, p[reduced]).any())
        self.assertEqual(set(reduced.ravel()), {0, 2, 3})
        # A step along this side would flip the triangle on the outside.
        p = np.vstack((p, [[-2., -.5, 0.], [-3., -.5, 0.]]))
        t = np.array([[0, 1, 3], [1, 4, 5]])
        retained, _ = collapse_edges([card], SourceSurface(p, t), p, t, m, np.inf, np.zeros(len(p), bool))
        np.testing.assert_array_equal(retained, t)

        # Moving the tip along one edge can cross a neighbouring perpendicular card.
        from dataclasses import replace
        from r3d.cards.openings.walls import WallPlane
        n, v, u = np.eye(3)
        neighbour = replace(card, plane=WallPlane(n, -1.5, u, v, None, UNIT),
                            lo=np.array([-.5, -.8]), hi=np.array([.5, -.2]))
        p = np.array([[-1., -1., 0.], [-1., 0., 0.], [-1.1, 0., 0.],
                      [-2., 0., -.2], [-2., 0., .2]])
        t = np.array([[0, 1, 2], [1, 3, 4]])
        self.assertFalse(crosses(neighbour, p[t]).any())
        self.assertTrue(crosses(neighbour, p[[[0, 3, 4]]]).all())
        retained, _ = collapse_edges([card, neighbour], SourceSurface(p, t), p, t, m, np.inf, np.zeros(len(p), bool))
        np.testing.assert_array_equal(retained, t)

    def test_depth_limit_and_stopped_margin(self):
        from r3d.cards.openings.ornaments import cut_wall, rectangles, FLATTEN
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True, extra='protruding')
        src.colors, src.uv, src.tri_t = None, np.empty((0, 2)), src.tri_v
        src.p[src.p[:, 0] == -2, 0] = -.75
        src.p[src.p[:, 2] == .2, 2] = FLATTEN + .01
        wall = wall_planes(src, UNIT)[0]
        card, = rectangles(src, wall, wall_holes(src, wall))
        self.assertAlmostEqual(card.corners[:, 0].min(), -.75)
        cut = cut_wall(src, [card])
        np.testing.assert_array_equal(cut.tri_v[cut.tri_o == EXTRA], src.tri_v[src.tri_o == EXTRA])
        self.assertNotIn(EXTRA, card.objects)


    def test_projected_stitch(self):
        from build import packages

        main, *includes = packages.include_roots()
        with tempfile.TemporaryDirectory() as directory:
            probe = pathlib.Path(directory) / "stitch.exe"
            subprocess.run([os.environ.get("CC", "gcc"), "-O2", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", *["-I" + str(path) for path in (main, *includes)],
                            pathlib.Path(__file__).with_name("stitch_probe.c"), main / "render/r3d_span.c",
                            main / "render/path/r3d_path.c", "-lm", "-o", probe], check=True)
            subprocess.run([probe], check=True)

    @needs_llvm
    def test_solid_wall_bundle(self):
        from r3d import mesh_bundle, mesh_import
        from r3d.import_settings import load_geometry
        source, job, scene = self.panel_fixture()
        source.tri_v = source.tri_t = source.tri_v[:2]
        source.tri_o, source.tri_m = source.tri_o[:2], source.tri_m[:2]
        with patch.object(mesh_import, 'load_source', return_value=source), tempfile.TemporaryDirectory() as directory:
            bundles = []
            for rules in ({}, {'openings': {'metre': UNIT}}):
                load_geometry(rules, job.settings)
                mesh_import.write_baked(job, scene, directory, job.asset_name)
                bundles.append((pathlib.Path(directory) / (job.asset_name + mesh_bundle.SUFFIX)).read_bytes())
            self.assertEqual(*bundles)

    def test_nested_rectangle(self):
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(window='nested')
        plane = wall_planes(src, UNIT)[0]
        merged, = rectangles(src, plane, wall_holes(src, plane))
        self.assertEqual(merged.members, [0, 1])
        np.testing.assert_allclose(merged.hi, [1.5, 1.5])

    def test_stitched_levels(self):
        from r3d.cards.openings.emit import stitched_mesh, RIM_TRIANGLES
        from r3d.cards.openings.ornaments import rectangles, crosses
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes
        from r3d.lit_mesh import object_cuts
        from r3d.lod.bake_levels import bake_lit_mesh

        source = fixture(panel=True)
        plane = wall_planes(source, UNIT)[0]
        card, = rectangles(source, plane, wall_holes(source, plane))
        side = np.linspace(-2., 2., 33)
        x, y = np.meshgrid(side, side)
        p = np.column_stack((x.ravel(), y.ravel(), np.zeros(x.size)))
        grid = np.arange(len(p)).reshape(x.shape)
        a, b = grid[:-1, :-1].ravel(), grid[1:, :-1].ravel()
        t = np.vstack((np.stack((a, a + 1, b), 1), np.stack((b, a + 1, b + 1), 1)))
        t = t[np.max(abs(p[t].mean(axis=1)), axis=1) > 1.]
        points, _, triangles = stitched_mesh(card, p[np.unique(t)])
        ticks = points * TICKS_PER_METRE
        mesh = bake_lit_mesh(p, np.full_like(p, 128), t, np.zeros(len(t), int),
                             position_scale=TICKS_PER_METRE, locked_ticks=np.rint(ticks),
                             rectangles=[card.corners * TICKS_PER_METRE], lod=True)
        cuts = list(object_cuts(mesh))
        self.assertGreater(len(cuts), 1)
        stitched = ticks[triangles[len(RIM_TRIANGLES):, 1]]
        for cut in cuts:
            rows = np.repeat(cut, [c[3] for c in mesh.clusters])
            faces = mesh.pos[mesh.tris[rows]]
            self.assertFalse(crosses(card, faces / TICKS_PER_METRE).any())
            border = np.unique(faces.reshape(-1, 3), axis=0)
            for point in border[np.max(abs(border), axis=1) == TICKS_PER_METRE]:
                if min(abs(point[:2])) < TICKS_PER_METRE:
                    self.assertEqual((stitched == point).all(axis=1).sum(), 1)

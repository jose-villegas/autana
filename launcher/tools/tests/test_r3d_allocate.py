"""Shape error allocation for prototypes and whole source objects."""

import math
import os
import pathlib
import sys
from functools import partial
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import geometry, mesh_import, simplify
from r3d.geometry import BOX_FACES, bounds_diagonal
from r3d.import_settings import SettingsError, rotation_matrix
from r3d.meshopt import ERROR_ABSOLUTE, PRUNE, simplify_to_error
from r3d.objects import allocate as owner, contact, detail, stand_ins
from r3d.procedural.wave_sheet import sheet
from soup import box, concatenate
from test_r3d_detail import sphere
from test_r3d_import import triangle_source
from test_r3d_objects import POINTS, TRIANGLES

SPHERE_RINGS = 8
SMALL_SCALE = 0.01
TINY_OBJECT_BUDGET = 80
COPY_SHIFT = np.array([2. ** 20, -2. ** 20, 2. ** 20])
ERROR_SAMPLES = 49
POOLED_ERROR = 0.12
FLOORED_RADIUS = 0.1
TOUCHING_RADIUS = 0.2
POST_FLOOR_TRIANGLES = 36
SPLIT_POLE_GAP = 0.00035
FRACTIONAL_PLACEMENT = 128.00025



def arch_ring(segments, outer=100., inner=85., depth=18.):
    """Half a ring standing on the ground, `segments` pieces around."""
    angles = np.linspace(0, np.pi, segments + 1)
    rim = np.stack((np.cos(angles), np.sin(angles)), axis=1)
    points = np.array([[x, *(radius * r)]
                       for x in (-depth, depth) for radius in (outer, inner) for r in rim])
    count = segments + 1
    index = lambda side, layer, k: (2 * side + layer) * count + k
    faces = []
    for k in range(segments):
        for side in (0, 1):  # the two faces of the ring
            a, b, c, d = (index(side, 0, k), index(side, 0, k + 1), index(side, 1, k + 1), index(side, 1, k))
            faces += [[a, b, c], [a, c, d]]
        for layer in (0, 1):  # its outer and inner surfaces
            a, b, c, d = (index(0, layer, k), index(0, layer, k + 1),
                          index(1, layer, k + 1), index(1, layer, k))
            faces += [[a, b, c], [a, c, d]]
    return points, np.array(faces)


def arcade(segments, arches=10):
    points, faces = arch_ring(segments)
    span = np.ptp(points[:, 1])
    return (np.concatenate([points + [0, span * k, 0] for k in range(arches)]),
            np.concatenate([faces + k * len(points) for k in range(arches)]))


def plaque(cells, relief, waves=3):
    """A closed 200-unit plaque: a flat back, walls up to a rim, and a front whose `waves` half-waves per side rise
    and sink by `relief` inside the rim, so every view keeps the same outline."""
    steps = np.linspace(0., 200., cells + 1)
    y, z = np.meshgrid(steps, steps, indexing="ij")
    rim = 24.
    front = rim - relief + relief * np.sin(y / 200. * waves * np.pi) * np.sin(z / 200. * waves * np.pi)
    front[(y == 0.) | (y == 200.) | (z == 0.) | (z == 200.)] = rim
    corners = np.array([[0., 0.], [200., 0.], [200., 200.], [0., 200.]])
    points = np.concatenate((np.stack((front, y, z), axis=-1).reshape(-1, 3),
                             np.column_stack((np.zeros(4), corners)), np.column_stack((np.full(4, rim), corners))))
    grid = np.arange((cells + 1) ** 2).reshape(cells + 1, cells + 1)
    a, b, c, d = grid[:-1, :-1].ravel(), grid[1:, :-1].ravel(), grid[1:, 1:].ravel(), grid[:-1, 1:].ravel()
    back, top = len(points) - 8, len(points) - 4
    walls = ([[back + k, back + (k + 1) % 4, top + (k + 1) % 4] for k in range(4)]
             + [[back + k, top + (k + 1) % 4, top + k] for k in range(4)])
    faces = np.concatenate((np.stack((a, b, c), axis=1), np.stack((a, c, d), axis=1),
                            [[back, back + 2, back + 1], [back, back + 3, back + 2]], walls))
    return points, faces

class CurveTests(unittest.TestCase):
    def test_measured_floor_matches_reference_distance(self):
        from dataclasses import replace

        def reference(points, search, limit=0.):
            distances = geometry.nearest_triangles(points, geometry.triangle_search(search.corners))[2]
            return max(limit, distances.max(initial=0.))

        for points, faces in (sphere(rings=SPHERE_RINGS), arch_ring(SPHERE_RINGS)):
            labels = np.zeros(len(faces), dtype=int)
            rest, _, _ = simplify.rest_piece(0, points, points * 0, faces, labels, labels,
                                             np.zeros(len(points), dtype=bool))
            for piece in (rest, owner.Piece("prototype", points, faces, 1)):
                original = replace(piece)
                with patch.object(detail, "_distance", reference):
                    limit = owner.cap(original, owner.FLOOR_SHARE)
                    expected = original._outline_floor, limit, owner.piece_count(original, limit)
                actual = owner.cap(piece, owner.FLOOR_SHARE)
                self.assertEqual((piece._outline_floor, actual, owner.piece_count(piece, actual)), expected)

    def test_losing_retry_skips_distance(self):
        points, faces = sphere(rings=SPHERE_RINGS)
        labels = np.zeros(len(faces), dtype=int)
        piece, _, collapse = simplify.rest_piece(0, points, points * 0, faces, labels, labels,
                                                 np.zeros(len(points), dtype=bool))
        # Force the next ask to zero. A losing final retry and the whole fallback both lose.
        with patch.object(collapse.surface, "error", return_value=math.inf) as distance:
            count, matches = piece._sample(owner.FLOOR_SHARE * piece.diagonal, beat=1)
        self.assertFalse(matches)
        self.assertGreaterEqual(count, 1)
        self.assertEqual(distance.call_count, 1)

    def test_wall_rim_stays_clear_at_the_outline_floor(self):
        from scipy.spatial import cKDTree
        from r3d.geometry import open_edges
        from r3d.lit_mesh import POSITION_SCALE
        from shapely import polygons, union_all

        # A raised reveal around a circular cut in a square grid.
        half, radius, depth, deviation = 8, 5, 2, 1.
        y, x = np.mgrid[-half:half + 1, -half:half + 1]
        points = np.column_stack((x.ravel(), y.ravel(), np.zeros(x.size)))
        grid = np.arange(x.size).reshape(x.shape)
        a, b = grid[:-1, :-1].ravel(), grid[1:, :-1].ravel()
        faces = np.vstack((np.stack((a, a + 1, b), 1), np.stack((b, a + 1, b + 1), 1)))
        faces = faces[np.linalg.norm(points[faces].mean(axis=1), axis=1) > radius]

        def border(p, t):
            edges, _ = open_edges(t)
            return edges[np.abs(p[edges, :2]).max(axis=(1, 2)) < half]

        rim = border(points, faces)
        points[np.unique(rim), 2] = depth
        ticks = points[np.unique(rim)] * POSITION_SCALE
        labels = np.zeros(len(faces), dtype=int)
        options = simplify.REST_OPTIONS | simplify.REGULARIZE | simplify.PERMISSIVE
        used, collapse = simplify._prepare_pass(points, points * 0, faces, labels, deviation, options, None, labels)
        locked, free = [owner.Piece("wall", collapse.points, collapse.triangles, 1, partial(collapse.run, held=mask))
                        for mask in (np.isin(used, rim), None)]
        share = owner.FLOOR_SHARES[-2]
        floor = owner.cap(free, share)
        count = owner.piece_count(free, floor, share)
        held = owner.piece_count(locked, floor, share)
        print(f"wall floors locked {held}, unlocked {count}, limits {locked.outline_limit}, {floor}")
        self.assertGreater(held, count)
        self.assertLess(locked.outline_limit, floor)

        wall = union_all(polygons(points[faces, :2]))
        aperture = wall.envelope.difference(wall)
        for error in (np.nextafter(owner.cap(locked, share), 0.), floor):
            def allocate(pieces, *args):
                piece, = pieces
                target = owner.piece_count(piece, error, share)
                return owner.SharedError(error, {piece.name: target}, share)

            report = {}
            with patch.object(owner, "allocate", allocate):
                p, _, t, _ = simplify.simplify(points, points * 0, faces, labels, len(faces),
                                              colour_deviation=deviation, locked_ticks=ticks,
                                              allocation=simplify.Allocation(report=report))
            output = np.rint(p * POSITION_SCALE)
            rest = union_all(polygons(p[t, :2]))
            overlap = rest.intersection(aperture).area
            print("wall triangles", len(t), "area inside cut", overlap)
            self.assertEqual(overlap, 0.)
            np.testing.assert_array_equal(cKDTree(output[np.unique(t)]).query(ticks)[0], 0.)
            self.assertEqual(len(t), report["scene_total"])

    def test_shared_error_matches_uncached_counts_with_one_search_per_piece(self):
        p, t = sphere(rings=SPHERE_RINGS)
        prototype = owner.Piece("prototype", p, t, 2)
        _, collapse = simplify._prepare_pass(p * SMALL_SCALE, np.full_like(p, 128.), t, np.zeros(len(t), dtype=int),
                                            1., simplify.REST_OPTIONS, None)
        rest = owner.Piece("rest", collapse.points, collapse.triangles, 1, partial(collapse.run, held=None))
        sources = [p[t] - p[0], collapse.points[collapse.triangles]]
        builds = [0, 0]
        search = detail.triangle_search

        def record(corners):
            for index, source in enumerate(sources):
                if np.array_equal(corners, source):
                    builds[index] += 1
            return search(corners)

        pieces = (prototype, rest)
        with patch.object(detail, "triangle_search", side_effect=record):
            owner._measure(pieces, [owner.cap(piece, owner.MAX_FLOOR_SHARE) for piece in pieces])
            budget = owner.allocate(pieces, 180, 110, costs={})
        for piece in pieces:
            cap = owner.piece_error(piece, budget.error, budget.floor_share)
            samples = [piece._sample(error) for error in piece._measured_curve[0] if error <= cap]
            self.assertEqual(budget.counts[piece.name], min(count for count, matches in samples if matches))
        self.assertEqual(builds, [1, 1])

    def test_allocation_matches_eager_curves(self):
        meshes = [sphere(rings=rings) for rings in range(SPHERE_RINGS - 2, SPHERE_RINGS + 1)]
        lazy = [owner.Piece(str(i), p * (i + 1), t, i + 1) for i, (p, t) in enumerate(meshes)]
        eager = [owner.Piece(piece.name, piece.positions, piece.triangles, piece.copies) for piece in lazy]
        for piece in eager:
            floor = owner.cap(piece, owner.FLOOR_SHARE)
            fine = [floor * owner.GRID_STEP ** k for k in range(-owner.GRID_FINE_STEPS, 0)]
            errors = [0.0, *fine, *(owner.cap(piece, share) for share in owner.FLOOR_SHARES)]
            counts = [piece.count(errors[0])]
            for error in errors[1:]:
                # A collapse that misses the source shape keeps the finer level's count.
                count, matches = piece._sample(error)
                counts.append(min(count, counts[-1]) if matches else counts[-1])
            piece.__dict__["_measured_curve"] = (errors, counts)
        for drawn, stored in ((420, 200), (300, 160), (220, 110)):
            with self.subTest(drawn=drawn, stored=stored):
                self.assertEqual(owner.allocate(lazy, drawn, stored, costs={}),
                                 owner.allocate(eager, drawn, stored, costs={}))

    def test_measurement_pool_honours_cpu_limit(self):
        from r3d.worker_pool import worker_pool

        limit = 2
        with (patch.dict(os.environ, {"PYTHON_CPU_COUNT": str(limit)}),
              patch("concurrent.futures.ProcessPoolExecutor") as executor):
            with owner._measurement_pool([]) as pool:
                pool()
            self.assertEqual(executor.call_args.args[0], limit)
            worker_pool(limit + 1)
            self.assertEqual(executor.call_args.args[0], limit)
            worker_pool(1)
            self.assertEqual(executor.call_args.args[0], 1)

    def test_pool_maps_individual_points_largest_piece_first(self):
        positions, faces = sphere(rings=SPHERE_RINGS)
        small = owner.Piece("small", positions, faces[:1], 1)
        large = owner.Piece("large", positions, faces, 1)
        batches = []
        measured = []
        pool = Mock()

        def measure(piece, error):
            measured.append((piece.name, error))
            return 1, True

        def run_tasks(function, tasks):
            batches.append(list(tasks))
            return list(map(function, batches[-1]))

        def executor(**kwargs):
            if "initializer" in kwargs:
                kwargs["initializer"](*kwargs["initargs"])
            return pool

        pool.__enter__ = Mock(return_value=pool)
        def shutdown(*_):
            owner._worker_pieces = ()

        pool.__exit__ = Mock(side_effect=shutdown)
        pool.map.side_effect = run_tasks
        with patch.object(owner, "_worker_pieces", (), create=True), \
                patch.object(owner, "worker_pool", side_effect=executor), \
                patch.object(owner.Piece, "_sample", new=measure):
            owner.allocate([small, large], len(faces), None)
        prefix = owner.GRID_FINE_STEPS + 2
        self.assertEqual(batches[0], [1, 0])
        self.assertGreater(len(batches[1]), 2)
        self.assertEqual([len(batch) for batch in batches], [2, 2 * prefix])
        scheduled = ["large", "small"] + ["large"] * prefix + ["small"] * prefix
        self.assertEqual([name for name, _ in measured[:len(scheduled)]], scheduled)

    def test_later_queries_measure_only_missing_prefix_points(self):
        positions, faces = sphere(rings=SPHERE_RINGS)
        piece = owner.Piece("sample", positions, faces, 1)
        finer = owner.cap(piece, owner.FLOOR_SHARE) / owner.GRID_STEP
        floor = owner.cap(piece, owner.FLOOR_SHARE)

        def sample(piece, error):
            count = len(faces) if error == 0 else (1 if error <= finer else 2)
            return count, True

        with patch.object(owner.Piece, "_sample", autospec=True, side_effect=sample) as measure:
            self.assertEqual(owner.piece_count(piece, 0), len(faces))
            self.assertEqual([call.args[1] for call in measure.call_args_list], [0.0])
            self.assertEqual(owner.piece_count(piece, floor), 1)
            errors = [call.args[1] for call in measure.call_args_list]
            self.assertEqual(len(errors), owner.GRID_FINE_STEPS + 2)
            self.assertEqual(errors[-1], floor)
            self.assertEqual(owner.sample_error(piece, floor), errors[1])
            self.assertEqual(owner.piece_count(piece, floor), 1)
            self.assertEqual(measure.call_count, len(errors))


class SharedErrorTests(unittest.TestCase):
    def setUp(self):
        self.positions, self.tris = sphere(rings=SPHERE_RINGS)
        self.large = owner.Piece("large", self.positions, self.tris, 3)
        self.small = owner.Piece("small", self.positions * SMALL_SCALE, self.tris, 1)
        self.maximum = owner.piece_error(self.large, np.inf)
        self.coarse = [owner.piece_count(piece, self.maximum) for piece in (self.large, self.small)]

    def test_thin_table_is_counted_and_emitted(self):
        top = np.array([[0, 0, .02], [.02, 0, .02], [0, .02, .02], [.02, .02, .02]])
        leg = np.array([[0, 0, 0], [.01, 0, .02], [0, 0, .02]])
        tiles = [(top + [x, y, 0], [[0, 1, 2], [1, 3, 2]]) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
        legs = [(leg + [x + .005, y, 0], [[0, 1, 2]]) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
        points = np.concatenate([p for p, _ in tiles + legs])
        faces = np.concatenate([np.array(t) + sum(len(p) for p, _ in (tiles + legs)[:i])
                                for i, (_, t) in enumerate(tiles + legs)])
        piece = owner.Piece("table", points, faces, 1)
        cap = owner.FLOOR_SHARE * piece.diagonal
        count = owner.piece_count(piece, cap)
        self.assertGreater(count, 0)
        nominal = owner.SharedError(2 * cap, {"0": count})
        with patch.object(owner, "allocate", return_value=nominal):
            (_, _, emitted, _), _ = self.emit_scene(points, faces, np.zeros(len(faces), int), ("table",), len(faces))
        self.assertEqual(len(emitted), count)

    def test_thin_post_floor_keeps_both_arms_and_matches_its_count(self):
        post = box((.08, 4, .08))
        arms = [box((.65, .08, .08)) for _ in range(2)]
        for arm, direction in zip(arms, (-1, 1)):
            arm.apply_translation((direction * .35, 1.65, 0))
        mesh = concatenate([post, *arms])
        points, faces = mesh.vertices, mesh.faces
        owners = np.zeros(len(faces), dtype=int)
        _, collapse = simplify._prepare_pass(points, np.zeros_like(points), faces, owners, 1.,
                                             simplify.REST_OPTIONS, None, owners)
        piece = owner.Piece("0", collapse.points, collapse.triangles, 1, partial(collapse.run, held=None))
        count = owner.piece_count(piece, np.inf, owner.MAX_FLOOR_SHARE)
        self.assertEqual(count, POST_FLOOR_TRIANGLES)
        nominal = owner.SharedError(piece.diagonal, {"0": count}, owner.MAX_FLOOR_SHARE)
        with patch.object(owner, "allocate", return_value=nominal):
            (positions, _, emitted, _), _ = self.emit_scene(points, faces, owners, ("post",), len(faces))
        self.assertEqual(len(emitted), count)
        corners = positions[emitted]
        for arm in arms:
            lo, hi = arm.vertices.min(axis=0), arm.vertices.max(axis=0)
            inside = np.all((corners >= lo) & (corners <= hi), axis=(1, 2))
            self.assertTrue(inside.any(), f"missing arm in {lo} to {hi}")
        for view, iou in zip(owner.OUTLINE_VIEWS, piece.outline_iou(positions, emitted)):
            with self.subTest(view=view):
                self.assertGreaterEqual(iou, owner.OUTLINE_IOU)

    def test_thin_band_outline_allows_a_subpixel_collapse(self):
        length = 10.
        pixel = length / (owner.OUTLINE_SIDE_MAX - 1)
        half_width = .3 * pixel
        points = np.array([[-length / 2, -half_width, 0.], [length / 2, -half_width, 0.],
                           [length / 2, half_width, 0.], [-length / 2, half_width, 0.], [0., 0., 0.]])
        faces = np.array([[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]])
        faces_after = np.array([[0, 1, 2], [0, 2, 3]])
        for offset in (0., pixel / 2):
            with self.subTest(offset=offset):
                collapsed = points[:4] * [1., .2, 1.] + [0., offset, 0.], faces_after, None
                piece = owner.Piece("band", points, faces, 1, lambda error: collapsed)
                self.assertGreater(piece.outline_limit, 0.)
                self.assertLess(owner.piece_count(piece, np.inf, owner.MAX_FLOOR_SHARE), len(faces))

    def test_arch_ring_floor_keeps_its_curve(self):
        piece = owner.Piece("arch", *arch_ring(64), 1)
        # Polygonised to quarter turns, the ring overlaps itself enough for the IoU but cuts across its opening.
        self.assertTrue(piece.matches_shape(*arch_ring(16)))
        self.assertFalse(piece.matches_shape(*arch_ring(4)))

    def test_thin_walls_planks_and_sheets_keep_the_base_outline_resolution(self):
        wall, plank = (box(size) for size in ((200, 200, 5), (200, 20, 5)))
        tilt_degrees = 30
        rotation = np.asarray(rotation_matrix((0, -tilt_degrees, 0))).T
        wavy = sheet(10, size=40, shape="sine", amplitude=0.5)
        for name, points, faces in (("wall", wall.vertices, wall.faces), ("plank", plank.vertices, plank.faces),
                                    ("tilted wall", wall.vertices @ rotation, wall.faces),
                                    ("tilted plank", plank.vertices @ rotation, plank.faces),
                                    ("wavy sheet", wavy.positions, wavy.tris)):
            with self.subTest(shape=name):
                piece = owner.Piece(name, points, faces, 1)
                self.assertEqual([side for side, _, _ in piece._source_outlines],
                                 [owner.OUTLINE_SIDE] * len(owner.OUTLINE_VIEWS))

    def test_an_arch_keeps_its_curve_in_a_long_arcade(self):
        piece = owner.Piece("arcade", *arcade(64), 1)
        self.assertGreater(max(side for side, _, _ in piece._source_outlines), owner.OUTLINE_SIDE)
        self.assertEqual(piece._source_depth[0].shape, (owner.OUTLINE_SIDE,) * 2)
        self.assertTrue(piece.matches_shape(*arcade(16)))
        self.assertFalse(piece.matches_shape(*arcade(2)))  # pointed, as a triangle stands for each arch

    def test_outline_spill_limit_stays_in_source_units_when_a_view_refines(self):
        points, faces = arcade(64)
        base = owner.Piece("arcade", points, faces, 1)
        refined = owner.Piece("arcade", points, faces, 1)
        with patch.object(owner, "OUTLINE_SIDE_MAX", owner.OUTLINE_SIDE):
            base_views = base._source_outlines
        refined_views = refined._source_outlines
        self.assertGreater(max(side for side, _, _ in refined_views), owner.OUTLINE_SIDE)
        for axis, (coarse, fine) in enumerate(zip(base_views, refined_views, strict=True)):
            with self.subTest(axis=axis):
                coarse_side, _, coarse_limit = coarse
                fine_side, _, fine_limit = fine
                self.assertAlmostEqual(coarse_limit / (coarse_side - 1), fine_limit / (fine_side - 1))

    def test_an_arcade_on_a_thick_slab_keeps_its_arches_round(self):
        def on_slab(segments):
            points, faces = arcade(segments)
            lo, hi = points.min(axis=0), points.max(axis=0)
            width, length, _ = hi - lo
            height = width / 2
            slab = box((10 * width, length, height))
            return (np.vstack([points, slab.vertices + [0, (lo[1] + hi[1]) / 2, -height / 2]]),
                    np.vstack([faces, slab.faces + len(points)]))

        piece = owner.Piece("arcade on slab", *on_slab(64), 1)
        thickness = [owner.outline_thickness(np.isfinite(view)) for view in piece._source_depth[::2]]
        self.assertLess(min(thickness), owner.OUTLINE_THICKNESS)
        self.assertGreaterEqual(max(thickness), owner.OUTLINE_THICKNESS)
        self.assertGreater(max(side for side, _, _ in piece._source_outlines), owner.OUTLINE_SIDE)
        self.assertTrue(piece.matches_shape(*on_slab(16)))
        self.assertFalse(piece.matches_shape(*on_slab(2)))

    def test_a_repeated_relief_keeps_its_depth_where_one_object_may_flatten(self):
        flat = plaque(1, 0.)
        for copies, flattens in ((1, True), (2, False)):
            with self.subTest(copies=copies):
                piece = owner.Piece("plaque", *plaque(48, 8.), copies)
                self.assertEqual(piece.matches_shape(*flat), flattens)
                self.assertTrue(piece.matches_shape(*plaque(24, 8.)))

    def test_a_repeated_relief_keeps_its_shading_where_its_depth_stays_within_a_pixel(self):
        # Sixteen ripples 3 units deep, under one outline pixel of the 200-unit plaque, turn its face by up to 37 degrees.
        piece = owner.Piece("plaque", *plaque(64, 3., waves=16), 2)
        flat = plaque(1, 0.)
        self.assertTrue(piece._inside_matches(*flat))
        self.assertFalse(piece.matches_shape(*flat))
        self.assertTrue(piece.matches_shape(*plaque(48, 3., waves=16)))

    def test_long_sloped_band_allows_removing_interior_vertices(self):
        # The YZ projection goes from a subpixel strip to a line when the interior vertex moves.
        length, rise, run = 1871., 228., 445.
        corners = np.array([[x, y, z] for x in (0., length) for y, z in ((0., 0.), (rise, run))])
        points = np.vstack((corners, corners.mean(axis=0) + [0., .01, 0.]))
        faces = np.array([[0, 2, 4], [2, 3, 4], [3, 1, 4], [1, 0, 4]])
        collapsed = corners, np.array([[0, 2, 3], [0, 3, 1]]), None
        piece = owner.Piece("sloped band", points, faces, 1, lambda error: collapsed)
        self.assertGreater(piece.outline_limit, 0.)
        self.assertEqual(owner.piece_count(piece, np.inf, owner.MAX_FLOOR_SHARE), len(collapsed[1]))

    def test_touching_band_collapses_while_keeping_its_contact_border(self):
        length, rise, run = 1871., 228., 445.
        band = np.array([[x, y, z] for x in np.linspace(0, length, 9) for y, z in ((0., 0.), (rise, run))])
        band[2:-2:2, 1] += .01
        band_faces = np.concatenate([np.array([[0, 2, 3], [0, 3, 1]]) + i for i in range(0, len(band) - 2, 2)])
        neighbour = np.array([[0., 0., 0.], [0., rise, run], [-length, 0., 0.]])
        points = np.vstack((band, neighbour))
        faces = np.vstack((band_faces, np.arange(len(band), len(points))))
        owners = np.repeat([0, 1], [len(band_faces), 1])
        edges = contact.contact_graph(points, faces, owners)
        locks = np.zeros(len(points), dtype=bool)
        simplify._lock_contacts(locks, edges, {1: "free"})
        self.assertTrue(np.all(locks[:2]))
        used, collapse = simplify._prepare_pass(points, np.zeros_like(points), band_faces, owners[:-1], 1.,
                                                simplify.REST_OPTIONS, None, owners[:-1])
        piece = owner.Piece("contact band", collapse.points, collapse.triangles, 1,
                            partial(collapse.run, held=locks[used]))
        cap = owner.cap(piece, owner.MAX_FLOOR_SHARE)
        self.assertGreater(cap, 0.)
        count = owner.piece_count(piece, cap, owner.MAX_FLOOR_SHARE)
        self.assertLess(count, len(band_faces))
        p, t, _ = piece.measure(owner.sample_error(piece, cap))
        self.assertTrue(any(np.all(np.any(np.all(face[:, None] == band[None, :2], axis=-1), axis=0)) for face in p[t]))

    def test_relief_floor_keeps_bump_inside_matching_outlines(self):
        slab = box((1, 1, .2))
        top = slab.vertices[:, 2].max()
        slab.faces = slab.faces[~np.all(slab.vertices[slab.faces, 2] == top, axis=1)]
        bump = box((.9, .9, top))
        bump.apply_translation((0, 0, -top / 2))
        mesh = concatenate([slab, bump])
        points, faces = mesh.vertices, mesh.faces
        flat = (points, slab.faces, None)
        full = (points, faces, None)
        removal_error = owner.FLOOR_SHARE * bounds_diagonal(points)

        def measure(error):
            return flat if error >= removal_error else full

        piece = owner.Piece("relief", points, faces, 1, measure)
        for iou in piece.outline_iou(*flat[:2]):
            self.assertEqual(iou, 1.0)
        floor = owner.cap(piece, owner.MAX_FLOOR_SHARE)
        self.assertLess(floor, removal_error, "the matching outlines hid the loss of the bump")
        self.assertEqual(owner.piece_count(piece, floor), len(faces))

    def test_bowl_floor_keeps_depth_with_disconnected_leaves(self):
        radius, height = np.array([[0, -1], [.12, -1], [.12, -.46], [.52, -.34], [.85, -.16],
                                   [1., .16], [.96, .16], [.79, -.14], [.47, -.29], [0, -.38]]).T
        sectors = 32
        angles = np.linspace(0, 2 * np.pi, sectors, endpoint=False)
        x, y = radius[:, None] * np.array([np.cos(angles), np.sin(angles)])[:, None, :]
        z = np.broadcast_to(height[:, None], x.shape)
        bowl_points, indices = np.unique(np.stack((x, y, z), axis=-1).reshape(-1, 3), axis=0, return_inverse=True)
        a = indices.reshape(-1, sectors)[:-1]
        b = np.roll(a, -1, axis=1)
        c = indices.reshape(-1, sectors)[1:]
        e = np.roll(c, -1, axis=1)
        bowl_faces = np.stack((a, b, e, a, e, c), axis=-1).reshape(-1, 3)
        bowl_faces = bowl_faces[np.all(bowl_faces != np.roll(bowl_faces, 1, axis=1), axis=1)]
        leaf_count, leaf_length = 128, .46
        angles = np.linspace(0, 2 * np.pi, leaf_count, endpoint=False)
        heights = .12 + leaf_length * (.2 + .2 * np.cos(37 * angles))
        tips = np.column_stack((np.cos(angles), np.sin(angles), heights))
        tangents = np.column_stack((-np.sin(angles), np.cos(angles), np.zeros(leaf_count)))
        leaves = np.stack((tips + leaf_length / 4 * tangents,
                           tips - leaf_length / 4 * tangents,
                           tips + np.array([0, 0, leaf_length])), axis=1)
        points = np.concatenate((bowl_points, leaves.reshape(-1, 3)))
        faces = np.concatenate((bowl_faces, len(bowl_points) + np.arange(leaves.size // 3).reshape(-1, 3)))
        materials = np.repeat([0, 1], [len(bowl_faces), len(leaves)])
        piece = owner.Piece("bowl", points, faces, 1)
        floor = owner.cap(piece, owner.MAX_FLOOR_SHARE)
        count = owner.piece_count(piece, floor, owner.MAX_FLOOR_SHARE)
        sample = owner.sample_error(piece, floor)
        emitted, _, _, _ = simplify.stand_in_within(
            points, np.full_like(points, 128.), faces, materials, count,
            simplify.PERMISSIVE, None, floor, sample)
        self.assertEqual(len(emitted.tris), count)
        bowl_piece = owner.Piece("bowl surface", bowl_points, bowl_faces, 1)
        with patch.object(owner, "INSIDE_AGREEMENT", .9):
            self.assertTrue(bowl_piece._inside_matches(emitted.positions, emitted.tris[emitted.materials == 0]))

    def test_a_stand_in_under_its_budget_keeps_its_moved_vertices(self):
        positions = self.positions * [1., 2., 3.]
        piece = owner.Piece("ellipsoid", positions, self.tris, 1)
        floor = owner.cap(piece, owner.MAX_FLOOR_SHARE)
        count = owner.piece_count(piece, floor, owner.MAX_FLOOR_SHARE)
        best = stand_ins.best_stand_in

        def short(positions, rgb, tris, materials, budget, *rest, **kwargs):
            # meshoptimizer may stop a triangle short of its target.
            return best(positions, rgb, tris, materials, budget - 1, *rest, **kwargs)

        with patch.object(stand_ins, "best_stand_in", side_effect=short):
            emitted, _, _, _ = simplify.stand_in_within(
                positions, np.full_like(positions, 128.), self.tris, np.zeros(len(self.tris), dtype=int), count,
                simplify.PERMISSIVE, None, floor, owner.sample_error(piece, floor))
        self.assertEqual(emitted.kind, "regular")
        self.assertLess(len(emitted.tris), count)

    def test_inside_matches_depth_shift_on_thin_piece(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        shift = np.array([0., 0., SMALL_SCALE])
        triangles = np.array([[0, 1, 2]])
        piece = owner.Piece("thin", np.concatenate((points, points + shift)),
                            np.concatenate((triangles, triangles + len(points))), 1)
        self.assertTrue(piece._inside_matches(points, triangles))

    def test_the_outline_floor_lies_between_grid_points(self):
        # The shape holds up to an error between two grid points: the floor is found there, coarser than the finer
        # grid point, and the piece is counted at that collapse.
        triangles = np.tile(self.tris, (8, 1))
        grid = owner.Piece("grid", self.positions, triangles, 2)._measured_curve[0]
        finer, coarser = grid[-4], grid[-3]
        threshold = math.sqrt(finer * coarser)
        def collapse(error):
            return self.positions, triangles[:max(1, round(len(triangles) * (1 - error / (2 * grid[-1]))))], None
        piece = owner.Piece("between", self.positions, triangles, 2, measure=collapse)
        holds = len(collapse(threshold)[1])
        with patch.object(owner.Piece, "matches_shape", lambda self, positions, faces: len(faces) >= holds):
            limit = piece.outline_limit
            self.assertGreater(limit, finer)
            self.assertLessEqual(limit, threshold)
            self.assertLess(piece.count(limit), piece.count(finer))
            self.assertEqual(owner.piece_count(piece, math.inf, owner.MAX_FLOOR_SHARE), piece.count(limit))

    def test_compact_cube_keeps_its_bounds_cap(self):
        cube = box((1, 1, 1))
        piece = owner.Piece("cube", cube.vertices, cube.faces, 1)
        self.assertEqual(owner.cap(piece, owner.MAX_FLOOR_SHARE), owner.MAX_FLOOR_SHARE * piece.diagonal)

    def test_floor_share_solves_both_budgets_and_names_impossible_sums(self):
        piece = owner.Piece("floor", self.positions, self.tris, 2)
        diagonal = piece.diagonal
        piece.__dict__["_outline_floor"] = (np.inf, None)
        piece.__dict__["_measured_curve"] = ([0, .05 * diagonal, .1 * diagonal, .2 * diagonal], [112, 30, 20, 12])
        for drawn, stored, share in ((224, 40, .05), (224, 32, .1), (64, 112, .1)):
            with self.subTest(drawn=drawn, stored=stored):
                result = owner.allocate([piece], drawn, stored)
                self.assertEqual(result.floor_share, share)
        with self.assertRaisesRegex(SettingsError, r"24 drawn.*12 stored.*0.2.*20.*10"):
            owner.allocate([piece], 20, 10)

    def test_openings_compare_at_the_uncut_reserve_share(self):
        piece = owner.Piece("wall", self.positions, self.tris, 2)
        piece.__dict__["_outline_floor"] = (np.inf, None)
        piece.__dict__["_measured_curve"] = ([share * piece.diagonal for share in (0., .05, .1, .2)],
                                             [112, 30, 20, 12])
        baseline = owner.allocate([piece], 224, 32, floors_only=owner.FLOOR_SHARES)
        self.assertEqual(baseline.floor_share, .1)
        for ceiling in (10, 112):
            trial = owner.allocate([piece], 224, ceiling, floors_only=(baseline.floor_share,))
            self.assertEqual(trial.counts, {"wall": 20})
        over = owner.allocate([piece], 224, 10, floors_only=owner.FLOOR_SHARES)
        self.assertEqual(over.floor_share, owner.MAX_FLOOR_SHARE)
        with self.assertRaises(owner.BudgetError):
            owner.allocate([piece], 224, 10)

    def test_floor_reserve_uses_budgets_left_after_fixed_triangles(self):
        # Fixed copies draw more triangles than they store.
        fixed_drawn, fixed_stored = 8, 6
        copies = 2
        floor_count = 2
        piece = owner.Piece("floor", self.positions, self.tris[:2 * floor_count], copies)
        piece.__dict__["_measured_curve"] = ([0, owner.cap(piece, owner.FLOOR_SHARE)],
                                             [len(piece.triangles), floor_count])
        drawn, stored = 14, 9
        result = owner.allocate([piece], drawn, stored, fixed=(fixed_drawn, fixed_stored))
        self.assertEqual(result.floor_share, owner.FLOOR_SHARE)
        count = result.counts[piece.name]
        self.assertLessEqual(copies * count + fixed_drawn, drawn)
        self.assertLessEqual(count + fixed_stored, stored)

        for limit, ceiling in ((drawn - 1, stored), (drawn, stored - 1)):
            with self.subTest(drawn=limit, stored=ceiling):
                with self.assertRaisesRegex(
                        SettingsError, rf"{copies * floor_count + fixed_drawn} drawn.*{floor_count + fixed_stored} stored.*"
                                       rf"{fixed_drawn} drawn and {fixed_stored} stored fixed.*{owner.MAX_FLOOR_SHARE:g}.*"
                                       rf"{owner.FLOOR_BUDGET_SHARE:g}.*budget {limit}.*ceiling {ceiling}.*"
                                       rf"drawn reserve {owner.FLOOR_BUDGET_SHARE * (limit - fixed_drawn)}.*"
                                       rf"stored reserve {owner.FLOOR_BUDGET_SHARE * (ceiling - fixed_stored)}"):
                    owner.allocate([piece], limit, ceiling, fixed=(fixed_drawn, fixed_stored))

    def test_the_split_reserve_comes_out_of_the_rest_in_both_totals(self):
        rest = owner.Piece("rest", self.positions, self.tris, 1)
        copy = owner.Piece("copy", self.positions, self.tris, 3)
        # Below the 4 and 2 source copies drawn and stored, so both limits bind.
        drawn, stored = 7 * len(self.tris) // 2, 7 * len(self.tris) // 4
        splits = owner.Splits(0.25, frozenset({rest.name}))
        plain = owner.allocate([rest, copy], drawn, stored).counts
        reserved = owner.allocate([rest, copy], drawn, stored, splits=splits).counts
        reserve = owner.split_reserve(reserved[rest.name], splits.rate)
        self.assertLessEqual(reserved[rest.name] + copy.copies * reserved[copy.name] + reserve, drawn)
        self.assertLessEqual(reserved[rest.name] + reserved[copy.name] + reserve, stored)
        # The reserve shrinks the start rather than raising either total.
        self.assertLess(sum(reserved.values()), sum(plain.values()))

    def test_refines_only_the_piece_that_straddles_the_budget(self):
        large = owner.Piece("straddle", self.positions, self.tris, 1)
        other = owner.Piece("constant", self.positions[:3], self.tris[:1], 1)
        threshold = .006 * large.diagonal
        large.__dict__["_measured_curve"] = ([0, threshold / 2, threshold * 2, .05 * large.diagonal], [112, 100, 60, 40])
        other.__dict__["_measured_curve"] = ([0], [1])

        def measure(positions, triangles, error, *, source=None, vertex_lock=None, beat=None):
            self.assertIsNone(vertex_lock)
            self.assertEqual(len(triangles), len(self.tris))
            return triangles[:80 if error >= np.nextafter(threshold, 0) else 100]

        with patch.object(owner, "level", side_effect=measure) as level, \
                patch.object(owner.Piece, "_inside_matches", return_value=True), \
                patch.object(owner.Piece, "_outlines_stay", return_value=True):
            result = owner.allocate([large, other], 81, None)
        self.assertLessEqual(sum(result.counts.values()), 81)
        self.assertLessEqual(81 - sum(result.counts.values()), 81 * owner.REFINE_SLACK)
        self.assertEqual(level.call_count, 1)
        self.assertEqual(other._measured_curve, ([0], [1]))

    def test_locked_prune_result_is_measured_against_its_cap(self):
        points = np.array([[0., 0, 0], [1, 0, 0], [0, .02, 0], [1, .02, 0]])
        faces = np.array([[0, 1, 2], [1, 3, 2]])
        locks = np.array([True, False, False, False])
        cap = .75 * bounds_diagonal(points)
        options = ERROR_ABSOLUTE | PRUNE
        raw = simplify.simplify_with_update(points, points, faces, 0, 1, options, locks, target_error=cap)
        self.assertEqual(len(raw[2]), 0)
        p, _, t, _ = simplify._run_pass(points, points, faces, np.zeros(len(faces), int), 0, 1,
                                         options, locks, target_error=cap)
        self.assertGreater(len(t), 0)
        self.assertLessEqual(detail.surface_error(points, faces, p, t), cap)

    def test_drawn_and_stored_each_bind(self):
        large, small = self.coarse
        fixed = 7
        drawn_floor = math.ceil((3 * large + small) / owner.FLOOR_BUDGET_SHARE)
        stored_floor = math.ceil((large + small) / owner.FLOOR_BUDGET_SHARE)
        for drawn, stored in ((drawn_floor + fixed, None),
                              (4 * len(self.tris) + fixed, stored_floor + fixed)):
            with self.subTest(drawn=drawn, stored=stored):
                result = owner.allocate([self.large, self.small], drawn, stored, (fixed, fixed))
                counts = result.counts
                self.assertGreater(result.error, 0)
                self.assertLessEqual(3 * counts["large"] + counts["small"] + fixed, drawn)
                if stored is not None:
                    self.assertLessEqual(sum(counts.values()) + fixed, stored)

    def test_tightening_never_raises_a_count(self):
        pieces = [self.large, self.small]
        ceiling = math.ceil(sum(self.coarse) / owner.FLOOR_BUDGET_SHARE)
        tight = owner.allocate(pieces, 4 * len(self.tris), ceiling)
        loose = owner.allocate(pieces, 4 * len(self.tris), 2 * len(self.tris))
        self.assertLess(loose.error, tight.error)
        for name, count in tight.counts.items():
            self.assertLessEqual(count, loose.counts[name])

    def test_identical_pieces_keep_equal_counts_after_translation(self):
        pieces = [owner.Piece(name, self.small.positions + shift, self.tris, 1)
                  for name, shift in (("local", 0), ("distant", COPY_SHIFT))]
        budget = math.ceil(2 * owner.piece_count(pieces[0], self.maximum) / owner.FLOOR_BUDGET_SHARE)
        self.assertLess(budget, 2 * len(self.tris))
        result = owner.allocate(pieces, budget, None)
        self.assertEqual(result.counts["local"], result.counts["distant"])

    def test_measured_small_piece_stays_at_its_floor(self):
        # One large copy keeps its floor at its cap, so the floors exactly fill the reserve.
        large = owner.Piece("large", self.positions, self.tris, 1)
        small = owner.Piece("small", self.small.positions, self.tris, 1)
        drawn = math.ceil((owner.piece_count(large, self.maximum) + self.coarse[1]) / owner.FLOOR_BUDGET_SHARE)
        result = owner.allocate([large, small], drawn, None)
        floor = owner.cap(small, result.floor_share)
        self.assertGreater(result.error, floor)
        self.assertEqual(owner.piece_error(small, result.error, result.floor_share), floor)
        positions = small.positions - small.positions[0]
        kept = detail.level(positions, self.tris, owner.sample_error(small, floor))
        self.assertEqual(result.counts["small"], len(kept))
        self.assertLessEqual(detail.surface_error(positions, self.tris, positions, kept), floor)

    def test_the_floor_does_not_discard_a_finer_feasible_measured_level(self):
        piece = owner.Piece("prototype", self.positions, self.tris, 1)
        floor = owner.piece_error(piece, np.inf)
        finer_error = floor * 2 / 3
        errors = np.linspace(finer_error, floor, ERROR_SAMPLES)
        self.assertTrue(np.all(np.diff([owner.piece_count(piece, error) for error in errors]) <= 0))
        limit = owner.piece_count(piece, finer_error)
        self.assertLess(limit, len(piece.triangles))
        self.assertLessEqual(owner.piece_count(piece, floor), limit)
        self.assertLessEqual(owner.allocate([piece], limit, limit).error, finer_error)

    def test_rest_uses_one_floor_and_keeps_a_distant_disconnected_part(self):
        tiny = np.array([[0., 0., 0.], [SMALL_SCALE, 0., 0.], [0., SMALL_SCALE, 0.]]) + [0, 0, 2]
        face = np.array([[0, 1, 2]])
        whole = owner.Piece("whole", np.concatenate([self.positions, tiny]),
                            np.concatenate([self.tris, face + len(self.positions)]), 1)
        floor = owner.piece_error(whole, np.inf)
        self.assertAlmostEqual(floor, owner.FLOOR_SHARE * bounds_diagonal(whole.positions))
        self.assertGreater(floor, owner.piece_error(owner.Piece("part", tiny, face, 1), np.inf))
        expected = simplify_to_error(whole.positions, whole.triangles, floor, ERROR_ABSOLUTE | PRUNE)
        self.assertTrue(np.all(expected < len(self.positions)))
        self.assertGreater(owner.piece_count(whole, floor), len(expected))

    def test_impossible_floors_name_both_totals(self):
        with self.assertRaisesRegex(SettingsError, r"7 drawn triangles.*7 stored triangles"):
            owner.allocate([], 6, 4, fixed=(7, 7))


    def test_actual_overrun_reallocates_within_both_limits(self):
        piece = self.large
        limit = owner.piece_count(piece, self.maximum / 2)
        growth = 2
        labels = np.zeros(len(piece.triangles), dtype=int)
        report = {}
        allocation = simplify.Allocation(
            tri_o=labels, object_names=(piece.name,), ceiling=limit,
            report=report,
        )

        def emit(positions, colours, faces, materials, budget, *args, **kwargs):
            actual = budget + growth
            return positions, colours, faces[:actual], materials[:actual]

        with patch.object(simplify, "_run_pass", side_effect=emit):
            output = simplify.simplify(piece.positions, np.zeros_like(piece.positions), piece.triangles,
                                       labels, limit, colour_deviation=1, allocation=allocation)
        self.assertEqual(report["allocation_trials"], 2)
        self.assertLessEqual(len(output[2]), limit)
        self.assertLessEqual(report["stored_total"], limit)

    def emit_scene(self, positions, faces, owners, names, limit, *, colours=None, materials=None, **settings):
        report = {}
        ceiling = settings.pop("ceiling", limit)
        materials = owners if materials is None else materials
        config = simplify.Allocation(tri_o=owners, object_names=names, material_names=names,
                                     ceiling=ceiling,
                                     report=report, **settings)
        colours = np.zeros_like(positions) if colours is None else colours
        output = simplify.simplify(positions, colours, faces, materials, limit,
                                   colour_deviation=1, allocation=config)
        return output, report

    def two_objects(self, radius=SMALL_SCALE, offset=(3, 0, 0)):
        small = self.positions * radius + offset
        p = np.concatenate([self.positions, small])
        t = np.concatenate([self.tris, self.tris + len(self.positions)])
        return p, t, np.repeat([0, 1], len(self.tris))

    def test_a_tiny_object_survives_a_tight_import(self):
        p, t, owners = self.two_objects(offset=(0, 1 + SMALL_SCALE, 0))
        (_, _, faces, materials), _ = self.emit_scene(p, t, owners, ("large", "tiny"), TINY_OBJECT_BUDGET)
        tiny = faces[materials == 1]
        self.assertEqual(len(tiny), stand_ins.BOX_TRIANGLES)
        self.assertEqual(len(np.unique(tiny)), np.unique(BOX_FACES).size)
        self.assertLessEqual(len(faces), TINY_OBJECT_BUDGET)

    def test_the_box_minimum_is_counted_in_the_rest_budget(self):
        p, t, owners = self.two_objects(offset=(0, 1 + SMALL_SCALE, 0))
        (_, _, faces, materials), report = self.emit_scene(p, t, owners, ("large", "tiny"), TINY_OBJECT_BUDGET)
        self.assertEqual(report["rest_budget"] - np.count_nonzero(materials == 0), stand_ins.BOX_TRIANGLES)
        self.assertEqual(report["rest_budget"], len(faces))

    def test_the_split_reserve_holds_the_stand_ins_and_held_faces_inside_the_budget(self):
        p, t, owners = self.two_objects(offset=(0, 1 + SMALL_SCALE, 0))
        corners = np.array(np.meshgrid([4, 5], [0, 1], [0, 1], indexing="ij"), dtype=float).reshape(3, -1).T
        missing = (corners, np.zeros_like(corners), BOX_FACES, np.full(len(BOX_FACES), 2))
        held = np.arange(len(t)) == 0
        rate, limit = 0.25, 2 * TINY_OBJECT_BUDGET
        with patch.object(owner, "allocate", wraps=owner.allocate) as charged:
            (_, _, faces, materials), report = self.emit_scene(
                p, t, owners, ("large", "tiny", "missing"), limit, held=held, split_rate=rate, stand_ins={2: missing})
        for call in charged.call_args_list:
            splits = call.args[5]
            self.assertEqual(splits.rate, rate)
            self.assertIn("2", splits.pieces)
            self.assertGreaterEqual(splits.held, np.count_nonzero(held))
        self.assertEqual(np.count_nonzero(materials == 2), len(BOX_FACES))
        self.assertEqual(report["split_reserve"], math.ceil(rate * len(faces)))
        self.assertLessEqual(report["scene_total"] + report["split_reserve"], limit)

    def test_rest_count_matches_emission_with_colour_and_shared_seam(self):
        p, t, owners = self.two_objects(radius=TOUCHING_RADIUS, offset=(0, 1 + TOUCHING_RADIUS, 0))
        colours = np.broadcast_to(np.where(p[:, :1] > 0, 255., 0.), p.shape).copy()

        def allocate(pieces, *args):
            counts = {piece.name: owner.piece_count(piece, self.maximum) for piece in pieces}
            return owner.SharedError(self.maximum, counts)

        with patch.object(owner, "allocate", side_effect=allocate):
            _, report = self.emit_scene(p, t, owners, ("large", "small"), len(t), colours=colours)
        (group,) = report["passes"]
        self.assertEqual(group["objects"], ["large", "small"])
        self.assertEqual(group["output_triangles"], group["budget"])

    def test_welded_rest_is_counted_and_emitted_as_one_unlocked_piece(self):
        p = self.positions
        owners = (p[self.tris].mean(axis=1)[:, 1] > 0).astype(int)
        seam = np.intersect1d(self.tris[owners == 0], self.tris[owners == 1])
        t = self.tris + owners[:, None] * len(p)
        p = np.concatenate([p, p])
        colours = np.zeros_like(p)
        options = simplify.REGULARIZE | simplify.PERMISSIVE | simplify.REST_OPTIONS
        apart = 0
        for obj in np.unique(owners):
            used, collapse = simplify._prepare_pass(p, colours, t[owners == obj], owners[owners == obj],
                                                    1, options, None)
            cap = owner.FLOOR_SHARE * bounds_diagonal(collapse.points)
            apart += len(collapse.run(cap, np.isin(used - obj * len(self.positions), seam))[1])

        def allocate(pieces, *args):
            (piece,) = pieces
            self.assertEqual(len(piece.triangles), len(t))
            self.assertEqual(piece.diagonal, bounds_diagonal(p))
            count = owner.piece_count(piece, np.inf)
            return owner.SharedError(self.maximum, {piece.name: count})

        names = ("south", "north")
        with patch.object(owner, "allocate", side_effect=allocate):
            (_, _, emitted, _), report = self.emit_scene(p, t, owners, names, len(t), colours=colours)
        (row,) = report["passes"]
        self.assertEqual(row["objects"], list(names))
        self.assertEqual(row["locked_vertices"], 0)
        self.assertEqual(row["budget"], len(emitted))
        self.assertLess(len(emitted), apart)

    def test_rest_count_uses_only_visible_rows(self):
        source = triangle_source(self.positions)
        source.tri_v = self.tris
        source.tri_o = source.tri_m = np.zeros(len(self.tris), int)
        seen = np.arange(len(self.tris)) < len(self.tris) // 2
        steps = SimpleNamespace(dense_edge=self.maximum / owner.FLOOR_SHARE, seal_seams=False, colour_deviation=1)
        settings = SimpleNamespace(cards=None, seed=1, position_scale=None, alpha_keep=None, thin=None, curves=False,
                                   simplify=steps, double_sided=set(), meshes=[])
        renderer = SimpleNamespace(visibility=True, variant=SimpleNamespace(triangles=len(self.tris)))
        job = SimpleNamespace(settings=settings, renderer=renderer, bake=None)
        with patch.object(mesh_import, "load_source", return_value=source), \
                patch.object(mesh_import, "RayQuery"), \
                patch.object(mesh_import, "visible_triangles", return_value=seen), \
                patch.object(mesh_import, "shade_unlit", side_effect=lambda src, mat, p, t, double: (p, np.zeros_like(p), t)), \
                patch.object(owner, "allocate", wraps=owner.allocate) as allocate:
            mesh_import.bake_geometry(job, None)
        (piece,) = allocate.call_args.args[0]
        self.assertEqual(piece.triangles.shape, self.tris[seen].shape)

    def test_capped_rest_locks_only_shared_positions(self):
        p = np.array([[0., 0, 0], [1, 0, 0], [0, 1, 0], [1, -1, 0],
                      [.2, .2, SPLIT_POLE_GAP], [.4, .2, SPLIT_POLE_GAP], [.2, .4, SPLIT_POLE_GAP]])
        t = np.array([[0, 1, 2], [1, 0, 3], [4, 5, 6]])
        owners = np.arange(len(t))
        edges = contact.contact_graph(p, t, owners)
        self.assertTrue(any(edge.unshared and (edge.a, edge.b) == (0, 2) for edge in edges))
        nominal = owner.SharedError(POOLED_ERROR, dict.fromkeys(map(str, owners), 1))
        selection = {1: {"seam": "free"}}
        with patch.object(owner, "allocate", return_value=nominal), patch.object(contact, "contact_graph", return_value=()):
            _, report = self.emit_scene(p, t, owners, ("capped", "separate", "near"), len(t), selection=selection)
        locked = {row["objects"][0]: row["locked_vertices"] for row in report["passes"]}
        self.assertEqual(locked, {"capped": 2, "separate": 0, "near": 0})

    def test_only_error_capped_pass_drops_regularization(self):
        regularization = simplify.REGULARIZE | simplify.REGULARIZE_LIGHT
        labels = np.zeros(len(self.tris), int)
        options = regularization | ERROR_ABSOLUTE
        target = len(self.tris) // 2
        with patch.object(simplify, "simplify_with_update", wraps=simplify.simplify_with_update) as run:
            simplify._run_pass(self.positions, self.positions, self.tris, labels, target, 1, options,
                               target_error=self.maximum)
            self.assertTrue(all(not call.args[5] & regularization for call in run.call_args_list))
            run.reset_mock()
            simplify._run_pass(self.positions, self.positions, self.tris, labels, target, 1, options)
            self.assertEqual(run.call_args.args[5] & regularization, regularization)

    def test_emitted_rest_objects_keep_their_own_caps(self):
        p, t, owners = self.two_objects()
        large = owner.Piece("large", self.positions, self.tris, 1)
        small = owner.Piece("small", self.small.positions, self.tris, 1)
        floor = sum(owner.piece_count(piece, self.maximum) for piece in (large, small))
        limit = math.ceil(floor / owner.FLOOR_BUDGET_SHARE)
        (q, _, faces, labels), report = self.emit_scene(p, t, owners, ("large", "small"), limit)
        self.assertGreater(report["error"], owner.piece_error(small, np.inf))
        for index, piece in enumerate((large, small)):
            moved = detail.surface_error(p, t[owners == index], q, faces[labels == index])
            self.assertLessEqual(moved, owner.piece_error(piece, report["error"], report["floor_share"]), piece.name)

    def test_pooled_rest_error_limits_each_object_before_its_count_target(self):
        p, t, owners = self.two_objects(radius=1)
        target = len(self.tris) // 4
        nominal = owner.SharedError(POOLED_ERROR, {"0": target, "1": target})
        with patch.object(owner, "allocate", return_value=nominal):
            (q, _, faces, labels), report = self.emit_scene(p, t, owners, ("left", "right"), len(t))
        (pooled,) = report["passes"]
        self.assertEqual(pooled["objects"], ["left", "right"])
        self.assertLess(len(faces), len(t))
        for index, name in enumerate(pooled["objects"]):
            moved = detail.surface_error(p, t[owners == index], q, faces[labels == index])
            self.assertLessEqual(moved, POOLED_ERROR, name)
        self.assertGreater(len(faces), pooled["budget"])

    def test_capped_rest_error_stops_the_pass_before_its_count_target(self):
        p, t, owners = self.two_objects(radius=FLOORED_RADIUS)
        target = len(self.tris) // 8
        nominal = owner.SharedError(POOLED_ERROR, {"0": 2 * target, "1": target})
        with patch.object(owner, "allocate", return_value=nominal):
            (q, _, faces, labels), report = self.emit_scene(p, t, owners, ("large", "small"), len(t))
        small = faces[labels == 1]
        self.assert_capped_rest_within_floor(p, t[owners == 1], q, small, report["error"])
        self.assertGreater(len(small), target)
        self.assertLess(len(small), len(self.tris))
        self.assertEqual(report["passes"][1]["objects"], ["small"])

    def test_a_capped_rest_object_preserves_its_shared_pole_and_held_face(self):
        p, t, owners = self.two_objects(radius=TOUCHING_RADIUS, offset=(0, 1 + TOUCHING_RADIUS, 0))
        target = len(self.tris) // 4
        nominal = owner.SharedError(self.maximum, {"0": 2 * target, "1": target})
        held = np.arange(len(t)) == len(self.tris)
        selection = {0: {"seam": "lock"}}
        with patch.object(owner, "allocate", return_value=nominal):
            (q, _, faces, labels), report = self.emit_scene(p, t, owners, ("large", "small"), len(t),
                                                            held=held, selection=selection)
        pole = tuple(p[np.argmax(p[:len(self.positions), 1])])
        for index in (0, 1):
            emitted = {tuple(point) for point in q[np.unique(faces[labels == index])]}
            self.assertIn(pole, emitted)
        emitted = {tuple(point) for point in q[np.unique(faces[labels == 1])]}
        self.assertTrue({tuple(point) for point in p[t[held][0]]} <= emitted)
        self.assert_capped_rest_within_floor(p, t[owners == 1], q, faces[labels == 1], report["error"])
        self.assertEqual(report["passes"][1]["budget"], target + 1)

    def assert_capped_rest_within_floor(self, p, source, q, emitted, shared_error):
        floor = owner.FLOOR_SHARE * bounds_diagonal(p[np.unique(source)])
        self.assertLess(floor, shared_error)
        self.assertLessEqual(detail.surface_error(p, source, q, emitted), floor)

    def test_capped_rest_preserves_selected_mesh_contact_policy(self):
        p, t, owners = self.two_objects(radius=TOUCHING_RADIUS, offset=(0, 1 + TOUCHING_RADIUS, 0))
        # The prototype touches the opposite pole of the large sphere.
        points = np.concatenate([p, POINTS[:, [0, 2, 1]] * [1, -1, 1] + [0, -1, 0]])
        faces = np.concatenate([t, TRIANGLES + len(p)])
        labels = np.concatenate([owners, np.full(len(TRIANGLES), 2)])
        target = len(self.tris) // 2
        nominal = owner.SharedError(self.maximum, {"0": target, "1": target, "2": len(TRIANGLES)})
        selection = {2: {"match": {"object": "prototype"}}}
        with patch.object(owner, "allocate", return_value=nominal), \
                patch.object(contact, "contact_graph", wraps=contact.contact_graph) as graph:
            _, report = self.emit_scene(points, faces, labels, ("large", "small", "prototype"), len(faces),
                                        selection=selection, shapes=[])
        self.assertEqual({(row["a"], row["b"]) for row in report["contacts"]},
                         {("large", "small"), ("large", "prototype")})
        graph.assert_called_once()
        (carved,) = report["meshes"]
        self.assertEqual(carved["policy"], "lock")
        self.assertGreater(carved["locked_vertices"], 0)

    def test_placement_preserves_the_rest_counts_through_simplify(self):
        p = np.vstack([self.positions, self.positions[0] + [SPLIT_POLE_GAP, 0, 0]])
        t = self.tris.copy()
        # A split pole fits one local weld cell and straddles a world-space cell boundary.
        split = np.flatnonzero(np.any(t == 0, axis=1))[:SPHERE_RINGS // 2]
        t[split] = np.where(t[split] == 0, len(self.positions), t[split])
        owners = np.zeros(len(t), dtype=int)
        limit = 2 * len(t) // 3
        counts = []
        with patch.object(owner.Piece, "_inside_matches", return_value=True):
            for offset in (0, FRACTIONAL_PLACEMENT):
                (_, _, faces, _), report = self.emit_scene(p + offset, t, owners, ("rest",), limit)
                counts.append((report["rest_budget"], len(faces)))
        local, distant = counts
        self.assertLess(local[1], len(t))
        self.assertEqual(distant, local)

    def test_unchanged_contact_pair(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.],
                           [.25, .25, 0.], [.25, .25, 1.], [.5, .25, 1.]])
        faces = np.arange(len(points)).reshape(-1, 3)
        owners = np.arange(len(faces))
        floors = {}
        # Skirt probes query emitted edges independently of the source contact graph.
        with (patch.object(simplify.skirts, "skirt_edges", return_value=None),
              patch.object(contact, "_surface_border", wraps=contact._surface_border) as border,
              patch.object(contact, "_seam_pairs", wraps=contact._seam_pairs) as seams):
            for shift in range(3):
                padded = np.pad(points, ((shift, 0), (0, 0)))
                _, report = self.emit_scene(padded, faces + shift, owners, ("base", "tip"), len(faces),
                                            floors=floors)
                edge, = report["contacts"]
                self.assertEqual(edge["vertices_b"], [len(points) // 2 + shift])
            self.assertEqual((border.call_count, seams.call_count), (2, 2))

    def test_opening_passes_reuse_local_emission(self):
        points, faces, owners = self.two_objects()
        floors = {}
        selection = {1: {"match": {"object": "copy"}}}
        with (patch.object(simplify, "_run_pass", wraps=simplify._run_pass) as rest,
              patch.object(simplify, "stand_in_within", wraps=simplify.stand_in_within) as prototype):
            for comparison in (owner.FLOOR_SHARES, owner.FLOOR_SHARES, ()):
                self.emit_scene(points, faces, owners, ("rest", "copy"), len(faces),
                                selection=selection, floors=floors, comparison=comparison)
            # Two identical floors, then a different full-detail target.
            self.assertEqual((rest.call_count, prototype.call_count), (2, 2))

    def test_stitch_retry_searches_past_the_soft_reserve(self):
        ceiling, stitches = 100, 8
        fine, floor = 82, 68
        self.assertGreater(floor + owner.split_reserve(floor), owner.FLOOR_BUDGET_SHARE * (ceiling - stitches))
        allocate = owner.allocate
        owners = np.zeros(len(self.tris), dtype=int)

        def measured(pieces, *args, **kwargs):
            piece, = pieces
            piece.__dict__["_outline_floor"] = (np.inf, None)
            threshold = owner.FLOOR_SHARE * piece.diagonal
            errors = [0., threshold / 2, threshold, owner.MAX_FLOOR_SHARE * piece.diagonal]
            piece.__dict__["_measured_curve"] = (errors, [len(self.tris), *counts, floor])
            return allocate(pieces, *args, **kwargs)

        def emit(p, c, t, m, budget, *args, **kwargs):
            return p, c, t[:budget], m[:budget]

        with (patch.object(owner, "allocate", side_effect=measured),
              patch.object(owner, "_refine", return_value=0),
              patch.object(simplify, "_run_pass", side_effect=emit)):
            counts = [ceiling, fine + stitches + 1]
            args = self.positions, self.tris, owners, ("rest",), len(self.tris)
            _, whole = self.emit_scene(*args, ceiling=ceiling, split_rate=owner.SPLIT_RATE)
            # The first nominal level fits before stitches, then exceeds only the stored limit with splits.
            counts = [fine + stitches, fine]
            _, cut = self.emit_scene(*args, ceiling=ceiling, split_rate=owner.SPLIT_RATE,
                                     boundary_cost=lambda p, t: stitches)
        self.assertEqual(cut["allocation_trials"], 2)
        self.assertEqual(cut["stored_total"], fine + stitches)
        self.assertLess(cut["stored_total"], whole["stored_total"])
        self.assertLessEqual(cut["error"], whole["error"])

    def test_retry_emits_at_the_floor_when_the_learned_excess_cannot_fit(self):
        attempts = []
        limit, floor_count, excess = 90, 65, 26

        def count(piece, error, share):
            return floor_count if error >= owner.cap(piece, share) else limit

        def emit(p, c, t, m, budget, *args, **kwargs):
            attempts.append(budget)
            emitted = budget + excess if budget == limit else budget
            return p, c, t[:emitted], m[:emitted]

        owners = np.zeros(len(self.tris), dtype=int)
        with patch.object(owner, "piece_count", side_effect=count), patch.object(simplify, "_run_pass", side_effect=emit):
            (_, _, faces, _), report = self.emit_scene(self.positions, self.tris, owners, ("rest",), limit)
        self.assertEqual(attempts, [limit, floor_count])
        self.assertEqual(len(faces), floor_count)
        self.assertEqual(report["allocation_trials"], 2)

    def test_persistent_excess_runs_three_rounds_and_errors_with_both_limits(self):
        limit, actual = 90, 100
        owners = np.zeros(len(self.tris), dtype=int)
        with patch.object(simplify, "_run_pass", return_value=(
                self.positions, np.zeros_like(self.positions), self.tris[:actual], owners[:actual])) as emit:
            with self.assertRaisesRegex(SettingsError, r"100 drawn triangles \(budget 90\).*100 stored triangles \(ceiling 90\)"):
                self.emit_scene(self.positions, self.tris, owners, ("rest",), limit)
        self.assertEqual(emit.call_count, 3)

    def test_cards_count_against_drawn_on_every_trial(self):
        self.assert_cards_overrun(drawn=True)

    def test_cards_count_against_stored_on_every_trial(self):
        self.assert_cards_overrun(drawn=False)

    def assert_cards_overrun(self, *, drawn):
        cards = 4
        emitted = len(self.tris)
        limit = emitted + cards - 1
        room = emitted + cards
        budget, ceiling = (limit, room) if drawn else (room, limit)
        owners = np.zeros(emitted, dtype=int)
        with patch.object(simplify, "_run_pass", return_value=(
                self.positions, np.zeros_like(self.positions), self.tris, owners)) as emit:
            (_, _, faces, _), report = self.emit_scene(
                self.positions, self.tris, owners, ("rest",), budget, ceiling=ceiling)
            self.assertEqual((len(faces), report["allocation_trials"]), (emitted, 1))
            emit.reset_mock()
            with self.assertRaisesRegex(SettingsError, rf"{room} drawn triangles \(budget {budget}\).*"
                                                       rf"{room} stored triangles \(ceiling {ceiling}\)"):
                self.emit_scene(self.positions, self.tris, owners, ("rest",), budget, ceiling=ceiling, fixed=(cards, cards))
        self.assertEqual(emit.call_count, simplify.ALLOCATION_TRIALS)

    def capture_rest_piece(self, owners):
        with patch.object(owner, "allocate", wraps=owner.allocate) as capture:
            self.emit_scene(self.positions, self.tris, owners, ("rest",), len(self.tris))
        (piece,) = capture.call_args.args[0]
        return piece

    def test_a_stored_only_overrun_retries_at_the_finest_feasible_error(self):
        owners = np.zeros(len(self.tris), dtype=int)
        piece = self.capture_rest_piece(owners)
        ceiling = owner.piece_count(piece, owner.cap(piece, owner.FLOOR_SHARE) / 2)
        excess = 2
        expected = owner.allocate([piece], len(self.tris), ceiling, fixed=(excess, excess))

        def emit(p, c, t, m, budget, *args, **kwargs):
            return p, c, t[:budget + excess], m[:budget + excess]

        with patch.object(simplify, "_run_pass", side_effect=emit) as run:
            (_, _, faces, _), report = self.emit_scene(
                self.positions, self.tris, owners, ("rest",), len(self.tris), ceiling=ceiling)
        self.assertEqual(run.call_count, 2)
        first, retry = [call.args[4] for call in run.call_args_list]
        self.assertGreater(first, ceiling - excess)
        self.assertEqual(retry, expected.counts["0"])
        self.assertEqual(report["error"], expected.error)
        self.assertEqual(len(faces), retry + excess)
        self.assertLessEqual(report["stored_total"], ceiling)

    def test_infeasible_floors_fail_before_emitting(self):
        owners = np.zeros(len(self.tris), dtype=int)
        piece = self.capture_rest_piece(owners)
        limit = owner.piece_count(piece, np.inf, owner.MAX_FLOOR_SHARE) - 1
        with patch.object(simplify, "_run_pass", wraps=simplify._run_pass) as emit:
            with self.assertRaisesRegex(SettingsError, rf"drawn triangles.*budget {limit}"):
                self.emit_scene(self.positions, self.tris, owners, ("rest",), limit)
        self.assertEqual(emit.call_count, 0)

    def test_bisection_reaches_the_finest_feasible_error_to_tolerance(self):
        piece = owner.Piece("rest", self.positions, self.tris, 1)
        threshold = 0.51 * owner.cap(piece, owner.FLOOR_SHARE)
        limit = len(self.tris) - 2

        def count(piece, error, share):
            if error >= owner.cap(piece, share):
                return int(owner.FLOOR_BUDGET_SHARE * limit)
            return limit if error >= threshold else len(piece.triangles)

        with patch.object(owner, "piece_count", side_effect=count):
            result = owner.allocate([piece], limit, None)
        self.assertGreaterEqual(result.error, threshold)
        self.assertLessEqual(result.error - threshold, threshold * owner.BISECTION_TOLERANCE)

    def test_emitted_rest_prunes_a_tiny_component_and_preserves_it_when_held(self):
        near = self.positions[0] + [0, SMALL_SCALE, 0]
        tiny = near + np.array([[0, 0, 0], [SMALL_SCALE, 0, 0], [0, 0, SMALL_SCALE]])
        p = np.concatenate([self.positions, tiny])
        t = np.concatenate([self.tris, [np.arange(len(self.positions), len(p))]])
        owners = np.zeros(len(t), dtype=int)
        limit = self.coarse[0] + 12
        for face in (0, len(t) - 1):
            held = np.arange(len(t)) == face
            hold_tiny = face == len(t) - 1
            with self.subTest(hold_tiny=hold_tiny):
                with patch.object(simplify, "simplify_with_update", wraps=simplify.simplify_with_update) as run, \
                        patch.object(owner.Piece, "_inside_matches", return_value=True):
                    (q, _, faces, _), report = self.emit_scene(p, t, owners, ("rest",), limit, held=held)
                options = [call.args[5] & (ERROR_ABSOLUTE | PRUNE) for call in run.call_args_list]
                per_trial = [ERROR_ABSOLUTE | PRUNE, ERROR_ABSOLUTE] if hold_tiny else [ERROR_ABSOLUTE | PRUNE]
                self.assertEqual(bool(np.any(np.all(q[faces, 1] > 1, axis=1))), hold_tiny)
                self.assertEqual(options[-len(per_trial):], per_trial)
                self.assertEqual(report["passes"][0]["output_triangles"], report["rest_budget"])

    def test_carved_overrun_lowers_the_nominal_count_before_shading(self):
        p = self.positions
        owners = np.zeros(len(self.tris), dtype=int)
        piece = owner.Piece("0", p, self.tris, 1)
        limit = owner.piece_count(piece, self.maximum / 2)
        growth = 2
        attempts, shapes = [], []

        def stand(positions, rgb, tris, materials, budget, *args):
            attempts.append(budget)
            actual = min(len(tris), budget + growth)
            result = SimpleNamespace(positions=positions, rgb=rgb, tris=tris[:actual],
                                     kept=np.arange(len(positions)), materials=materials[:actual], kind="test")
            return result, [], budget, 0

        def shade(p, c, t, m, **kwargs):
            return (p, c, t, m), np.arange(len(t))

        with patch.object(simplify, "stand_in_within", side_effect=stand):
            lit = Mock(side_effect=shade)
            _, report = self.emit_scene(p, self.tris, owners, ("prototype",), limit,
                                        selection={0: {"match": {"object": "prototype"}}}, shapes=shapes, shade=lit)
        self.assertEqual(len(attempts), 2)
        self.assertLess(attempts[1], attempts[0])
        self.assertLessEqual(report["scene_total"], limit)
        self.assertLessEqual(report["stored_total"], limit)
        self.assertEqual(lit.call_count, 1)

    def test_mirrored_copies_bind_the_stored_limit_per_variant(self):
        original = self.positions * [1, 2, 3]
        original[0] += [0.12, 0.23, 0.34]
        p = np.concatenate([original, original * [-1, 1, 1] + [8, 0, 0]])
        t = np.concatenate([self.tris, self.tris[:, ::-1] + len(original)])
        owners = np.repeat([0, 1], len(self.tris))
        names = ("original", "mirrored")
        selection = dict.fromkeys(range(len(names)), {"match": {"material": "shared"}})
        shapes = []
        # Two stored variants above the repeated shape's floor and below both at full detail.
        ceiling = 3 * len(self.tris) // 2
        _, report = self.emit_scene(p, t, owners, names, len(t), ceiling=ceiling, shapes=shapes,
                                    selection=selection, materials=np.zeros(len(t), dtype=int))
        (shape,) = shapes
        (carved,) = report["meshes"]
        self.assertEqual({instance.mirrored for instance, _ in shape["copies"]}, {False, True})
        self.assertEqual(carved["stored_meshes"], 2)
        self.assertEqual(report["allocation_trials"], 2)
        self.assertLess(report["scene_total"], len(t))
        self.assertEqual(report["stored_total"], 2 * carved["output_triangles"])
        self.assertLessEqual(report["stored_total"], ceiling)

    def test_a_carved_prototype_is_emitted_within_its_measured_floor(self):
        p, t, owners = self.two_objects()
        large = owner.Piece("large", self.positions, self.tris, 1)
        limit = owner.piece_count(large, np.inf) + len(self.tris) + 8
        colours = np.broadcast_to(np.where(p[:, :1] > 3, 255., 0.), p.shape).copy()
        colours[:len(self.positions)] = 0
        floor = owner.cap(self.small, owner.FLOOR_SHARE)
        shared_error = 2 * floor

        def allocate_at_error(pieces, *_limits):
            counts = {piece.name: owner.piece_count(piece, shared_error) for piece in pieces}
            return owner.SharedError(shared_error, counts)

        shapes = []
        with patch.object(owner, "allocate", side_effect=allocate_at_error):
            _, report = self.emit_scene(p, t, owners, ("large", "small"), limit, colours=colours,
                                        selection={1: {"match": {"object": "small"}}}, shapes=shapes)
        (shape,) = shapes
        (prototype,) = report["meshes"]
        self.assertEqual(report["error"], shared_error)
        self.assertAlmostEqual(prototype["error"], floor)
        _, (placed, _, faces, _) = shape["copies"][0]
        moved = detail.surface_error(p, t[owners == 1], placed, faces)
        self.assertLessEqual(moved, floor)

    def test_full_detail_keeps_the_original_counts_at_zero_error(self):
        positions = np.array([[x, y, 0.] for y in range(3) for x in range(3)])
        tris = np.array([[a, a + 1, a + 4] if side == 0 else [a, a + 4, a + 3]
                         for a in (0, 1, 3, 4) for side in (0, 1)])
        pieces = [owner.Piece(name, positions, tris, 1) for name in ("left", "right")]
        result = owner.allocate(pieces, 2 * len(tris), 2 * len(tris))
        self.assertEqual(result.error, 0)
        self.assertEqual(list(result.counts.values()), [len(tris)] * len(pieces))

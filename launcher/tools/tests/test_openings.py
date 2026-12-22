"""Geometric opening cards on synthetic walls and interiors."""

from contextlib import contextmanager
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
PANEL_BUDGET = 1000
# A clipped neighbour can fan from a tip just in front of the plane to the deep back.
FAN_POINTS = ((-1., 0., .009), (0., -.4, -3.92), (0., 0., -3.92), (0., .4, -3.92), (.2, .5, -3.92))


def fixture(*, panel=False, extra=None, window=None):
    points, triangles, owners = [], [], []

    def quad(owner, corners):
        start = len(points)
        points.extend(corners)
        triangles.extend(np.array([[0, 1, 2], [2, 1, 3]]) + start)
        owners.extend([owner] * 2)

    def rectangle(owner, x0, y0, x1, y1, z):
        quad(owner, [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)])

    if window in ('paired', 'nested', 'panes'):
        rectangle(WALL, -2., -2., -1., 2., 0.)
        rectangle(WALL, 1., -2., 2., 2., 0.)
        rectangle(WALL, -1., -2., 1., -1., 0.)
        rectangle(WALL, -1., 1., 1., 2., 0.)
        if window == 'panes':
            from r3d.cards.openings.ornaments import MARGIN
            rectangle(WALL, -MARGIN, -1., MARGIN, 1., 0.)
            rectangle(WALL, -1., -MARGIN, 1., MARGIN, 0.)
        elif window == 'paired':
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


def append_triangle(source, owner, vertices):
    source.tri_v = np.vstack((source.tri_v, np.arange(len(vertices)) + len(source.p)))
    source.p = np.vstack((source.p, vertices))
    source.tri_o = np.append(source.tri_o, owner)
    source.tri_m = np.append(source.tri_m, 0)
    source.tri_t = source.tri_v.copy()
    source.uv = np.zeros((len(source.p), 2))


class RectangleTests(unittest.TestCase):
    def test_window_page_applies_the_vertex_colour_once(self):
        from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, UV_SCALE
        from r3d.cards.openings.emit import opening_shape
        from r3d.texture import texture_asset

        # Bright triangles take a vertex tint. Very dark ones keep the page's neutral tint.
        colours = np.array([[57, 74, 61], [131, 107, 86], [10, 19, 13], [0, 0, 0]])
        cards = [SimpleNamespace(plane=SimpleNamespace(n=[0., 0., 1.]))] * len(colours)
        images = [np.full((4, 4, 3), (rgb / 255.) ** 2.2) for rgb in colours]
        meshes = [(QUAD_CORNERS, QUAD_CORNERS, QUAD_TRIANGLES)] * len(cards)
        tris = np.vstack([QUAD_TRIANGLES + 4 * i for i in range(len(cards))])
        shape, vertices = opening_shape(cards, images, meshes, shape=dict(tris=tris), tonemap_white=0.)
        np.testing.assert_array_equal(vertices, np.repeat(np.tile(colours, (1, 2)), 4, axis=0))
        page, = shape['pages']
        x, y = (shape['vertex_uvs'][::4] // UV_SCALE).T
        for level, indices in enumerate(page.levels):
            ratio = np.array(page.palette)[np.asarray(indices)[y >> level, x >> level]] / texture_asset.ONE
            light = colours.astype(float)
            light[2:] = texture_asset.display_luma(colours[2:])[:, None]
            np.testing.assert_allclose(ratio * light, colours, atol=1.)

    @needs_llvm
    def test_thin_window_bars_share_a_texel_edge_with_the_backing(self):
        from r3d.cards.openings import capture
        from r3d.cards.openings.walls import WallPlane
        from tests.test_r3d_reference import plane_source, square, sun_scene

        def panel(x0, y0, x1, y1, z):
            return [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]]

        # Each bar straddles a texel boundary, covering 1/16 of each neighbour.
        upright = panel(-.5 - 1 / 16, -1., -.5 + 1 / 16, 0., .1)
        rail = panel(.5, -1 / 16, 1.5, 1 / 16, .1)
        source = plane_source(upright, rail, square(-1.2))
        source.names = ['upright', 'rail', 'back']
        source.materials = {name: dict(Kd=rgb) for name, rgb in zip(source.names, np.eye(3))}
        source.textures = [None] * 3
        source.tri_m = np.arange(3).repeat(2)
        job, scene = sun_scene([0., 0., 1.])
        plane = WallPlane(np.array([0., 0., 1.]), 0., *np.eye(3)[:2], np.empty(0, int), UNIT)
        outline = np.array(panel(-1.5, -1., 1.5, 1., 0.))[:, :2]
        image = capture.capture_opaque(plane, (outline,), (-1., .5), 1., source, job, scene, np.arange(4),
                                       resolution=(3, 2), backing=capture.backing_source(source, UNIT))
        red, green, blue = np.eye(3)
        vertical = (red + 15 * blue) / 16
        horizontal = (green + 15 * blue) / 16
        np.testing.assert_allclose(image, [[vertical, vertical, horizontal], [blue, blue, horizontal]])

    @needs_llvm
    def test_window_keeps_a_rail_shadow_at_both_depths(self):
        from r3d.cards.openings import capture
        from r3d.cards.openings.walls import WallPlane
        from tests.test_r3d_reference import plane_source, square, sun_scene

        plane = WallPlane(np.array([0., 0., 1.]), 0., *np.eye(3)[:2], np.empty(0, int), UNIT)
        rail = np.array(square(.2))
        rail[:, 0] = np.minimum(rail[:, 0], 0.)
        job, scene = sun_scene([0., 0., 1.])
        for depth in (.3, 1.2):
            with self.subTest(depth=depth):
                source = plane_source(rail, square(-depth))
                image = capture.capture_opaque(plane, (np.array(square())[:, :2],), (-1., .5), 1.,
                                               source, job, scene, np.empty(0, int), resolution=(2, 1),
                                               backing=capture.backing_source(source, UNIT))
                self.assertTrue((image[0, 1] > 0).all())
                np.testing.assert_array_equal(image[0, 0], 0.)

    @needs_llvm
    def test_foreground_cut_uses_the_visible_side_of_a_thin_sheet(self):
        from r3d.cards.openings import capture
        from r3d.cards.openings.walls import WallPlane
        from r3d.reference_render import drawn_hit_rows
        from tests.test_r3d_reference import plane_source, square

        plane = WallPlane(np.array([0., 0., 1.]), 0., *np.eye(3)[:2], np.empty(0, int), UNIT)
        for front_first in (True, False):
            source = plane_source(square(.1, front_first), square(.1, not front_first), square())
            front, back = ([0, 1], [2, 3]) if front_first else ([2, 3], [0, 1])
            for cut, expected in ((front, front), (back, [4, 5])):
                with self.subTest(front_first=front_first, cut=cut):
                    source.camera_clip = capture._foreground(source, plane, cut)
                    result = drawn_hit_rows(source, [], np.array([[.4, .1, 1.]]), np.array([[0., 0., -1.]]))
                    face, = result.faces
                    self.assertIn(face, expected)

    @needs_llvm
    def test_only_window_misses_see_the_backing(self):
        from r3d.cards.openings import capture
        from r3d.cards.openings.holes import DEPTH
        from r3d.cards.openings.ornaments import BEHIND, FRONT
        from r3d.cards.openings.walls import WallPlane
        from tests.test_r3d_reference import plane_source, square, sun_scene

        unit = 100.
        plane = WallPlane(np.array([0., 0., 1.]), 0., *np.eye(3)[:2], np.empty(0, int), unit)
        outline = np.array([[-1., -.5], [3., -.5], [3., .5], [-1., .5]]) * unit

        def panel(left, right, depth):
            points = np.array(square(-depth))
            points[:, 0] = np.where(points[:, 0] < 0, left, right)
            return points * unit

        # A red frame, a separate rail in front, a green backing, a blue wall and a distant building.
        source = plane_source(panel(-1, 0, -.1), panel(0, 1, -.2), panel(-1, 1, 1.2),
                              panel(-1, 2, DEPTH - .1), panel(-1, 3, DEPTH + .1))
        source.names = ['red', 'rail', 'green', 'blue', 'distant']
        colours = [(1, 0, 0), (1, 0, 1), (0, 1, 0), (0, 0, 1), (0, 1, 1)]
        source.materials = {name: dict(Kd=rgb) for name, rgb in zip(source.names, colours)}
        source.textures = [None] * len(colours)
        source.tri_m = np.arange(len(colours)).repeat(2)
        source.camera_hidden = np.zeros(len(source.tri_v), bool)
        job, scene = sun_scene([0., 0., 1.])
        shade = capture.shade_rays

        def surface(src, job, scene, origin, direction):
            # Compare the first surface independently of the shadow the rail casts on it.
            _, covered, albedo, normal = shade(src, job, scene, origin, direction)
            return albedo, covered, albedo, normal

        for hidden in (False, True):
            source.camera_hidden[4:6] = hidden
            with self.subTest(hidden=hidden), patch.object(capture, 'shade_rays', side_effect=surface) as trace:
                image = capture.capture_opaque(plane, (outline,), (-FRONT * unit, BEHIND * unit), unit,
                                               source, job, scene, np.arange(2), resolution=(4, 1),
                                               backing=capture.backing_source(source, unit))
                red, _, green, blue, _ = colours
                np.testing.assert_allclose(image[0], [red, green, blue, red])
                self.assertEqual(source.camera_hidden[4:6].tolist(), [hidden, hidden])
                self.assertEqual(trace.call_count, 2)
                primary, origins = [call.args[3] for call in trace.call_args_list]
                np.testing.assert_array_equal(origins[:, :2], primary[primary[:, 0] > 0, :2])
                np.testing.assert_allclose(origins[:, 2], -BEHIND * unit)

        # With no cut faces, the frame and rail shadow the green backing. Only the last texel needs fill.
        source.camera_hidden[:] = False
        image = capture.capture_opaque(plane, (outline,), (-FRONT * unit, BEHIND * unit), unit,
                                       source, job, scene, np.empty(0, int), resolution=(4, 1),
                                       backing=capture.backing_source(source, unit))
        np.testing.assert_allclose(image[0, :2], 0.)
        self.assertGreater(image[0, 2, 2], 0.)
        np.testing.assert_allclose(image[0, 3], image[0, 2] / 3)

    @needs_llvm
    def test_window_sees_only_the_recessed_part_of_a_separate_card(self):
        from r3d.cards.openings import capture
        from r3d.cards.openings.ornaments import BEHIND, FRONT
        from r3d.cards.openings.walls import WallPlane
        from r3d.reference_render import camera_hidden
        from tests.test_r3d_reference import plane_source, square, sun_scene

        # A separate sheet crosses the wall and passes behind a cut panel on the right.
        sheet = np.array(square())
        sheet[:, 2] = -.25 * sheet[:, 0]
        source = plane_source(sheet, square(-.25))
        source.names = ['sheet', 'panel']
        source.materials = {'sheet': dict(Kd=(0, 1, 0)), 'panel': dict(Kd=(0, 0, 1))}
        source.textures = [None, None]
        source.tri_m = np.array([0, 0, 1, 1])
        job, scene = sun_scene([0., 0., 1.])
        plane = WallPlane(np.array([0., 0., 1.]), 0., *np.eye(3)[:2], np.empty(0, int), UNIT)
        outline = np.array(square())[:, :2]
        shade = capture.shade_rays

        def surface(*args):
            _, covered, albedo, normal = shade(*args)
            return albedo, covered, albedo, normal

        for matches in ([], [dict(material='sheet')]):
            source.camera_hidden = camera_hidden(source, job.settings, hidden_cards=matches)
            with self.subTest(matches=matches), patch.object(capture, 'shade_rays', side_effect=surface):
                image = capture.capture_opaque(plane, (outline,), (-FRONT, BEHIND), UNIT, source, job, scene,
                                               np.array([2, 3]), resolution=(4, 1),
                                               backing=capture.backing_source(source, UNIT))
                blue, green = (0, 0, 1), (0, 1, 0)
                np.testing.assert_allclose(image[0], [blue, blue, green, blue])

    def test_empty_curve_source(self):
        from r3d.curves.thin_parts import thin_parts_at

        src = fixture(panel=True)
        self.assertEqual(thin_parts_at(src.p, src.tri_v[:0], len(src.tri_v)), [])
        # A needle can lose its last transverse displacement in the detector's float32 copy.
        needle = np.array([[0., 1., 0.], [1., 1. + np.finfo(float).eps, 0.], [2., 1., 0.]])
        self.assertEqual(thin_parts_at(needle, np.array([[0, 1, 2]]), len(src.tri_v)), [])

    def test_clipped_bar(self):
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.ornaments import cut_wall, rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.curves.thin_parts import find_thin_parts
        from r3d.geometry import WELD_TOLERANCE, triangle_areas

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        # A tapered bar crosses the right edge. Its projecting flange carries virtually all the remaining area.
        edge = card.corners[:, 0].max()
        tip = edge + .9
        joint = edge + .04
        depth = -.1
        bar = [(0., 0., depth), (tip, 0., depth), (joint, WELD_TOLERANCE ** 2, depth),
               (edge + .1, -.16, depth), (edge + .1, .16, depth)]
        faces = np.array([[0, 1, 2], [2, 3, 4]])
        src.tri_v = np.vstack((src.tri_v, faces + len(src.p)))
        src.p = np.vstack((src.p, bar))
        src.tri_o = np.r_[src.tri_o, np.full(len(faces), EXTRA)]
        src.tri_m = np.zeros(len(src.tri_o), dtype=int)
        src.colors, src.uv, src.tri_t = None, np.empty((0, 2)), src.tri_v
        cut = cut_wall(src, [card])
        remnant = cut.tri_v[cut.tri_o == EXTRA]
        self.assertIn(EXTRA, card.objects)
        self.assertEqual(len(remnant), len(faces))
        self.assertFalse(find_thin_parts(cut.p, remnant, UNIT))
        self.assertTrue((triangle_areas(cut.p, remnant) > 0).all())
        self.assertEqual(len(cut.tri_t), len(cut.tri_v))
        self.assertEqual(len(cut.tri_m), len(cut.tri_v))

    def test_neighbour_fan(self):
        from r3d.cards.openings.ornaments import crosses, rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        p = np.array(FAN_POINTS)
        fan = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4]])
        self.assertTrue(crosses(card, p[fan]).all())
        # A face receding behind the card merely touches the plane at its boundary.
        touching = p.copy()
        touching[0, 2] = 0.
        touching[1:, 2] = -.5
        self.assertFalse(crosses(card, touching[fan]).any())
        self.assertFalse(crosses(card, p[fan] - [1., 0., 0.]).any())

    def test_seam_and_wall_edge(self):
        from r3d.cards.openings.ornaments import rectangles, MARGIN, STRIP
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True)
        seam = -.75
        edge = .75 + STRIP / 2
        src.p[src.p[:, 0] == -2, 0] = seam
        src.p[src.p[:, 0] == 2, 0] = edge
        outer = seam - STRIP / 4
        a, b, c, d = [(-2., -2., 0.), (outer, -2., 0.), (-2., 2., 0.), (outer, 2., 0.)]
        append_triangle(src, WALL, [a, b, c])
        append_triangle(src, WALL, [c, b, d])
        # A detached coplanar piece extends the plane bounds beyond the actual right edge.
        append_triangle(src, WALL, [(2., -2., 0.), (3., -2., 0.), (2., 2., 0.)])
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        x = card.corners[:, 0]
        with self.subTest(side="seam"):
            self.assertAlmostEqual(x.min(), -.5 - MARGIN)
        with self.subTest(side="edge"):
            self.assertLessEqual(x.max(), edge)
            self.assertAlmostEqual(x.max(), edge)

    def test_touching_panes(self):
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(window='panes')
        plane = wall_planes(src, UNIT)[0]
        holes = wall_holes(src, plane)
        self.assertEqual(len(holes), 4)
        card, = rectangles(src, plane, holes)
        self.assertEqual(card.members, list(range(len(holes))))

    def test_foreground_prism(self):
        from r3d.cards.openings.choice import hidden_area
        from r3d.cards.openings.ornaments import rectangles, FRONT, cut_wall
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        for near, far, share in [(FRONT * 4, FRONT * 4, 0.), (FRONT / 2, FRONT * 1.5, .5)]:
            with self.subTest(far=far):
                src = fixture(panel=True)
                plane = wall_planes(src, UNIT)[0]
                card, = rectangles(src, plane, wall_holes(src, plane))
                src.colors = None
                a, b, c, d = [(-1., -1., near), (-1., 1., near), (1., -1., far), (1., 1., far)]
                append_triangle(src, EXTRA, [a, b, c])
                append_triangle(src, EXTRA, [c, b, d])
                cut = cut_wall(src, [card])
                self.assertNotIn(EXTRA, card.objects)
                self.assertAlmostEqual(hidden_area(card, cut.p[cut.tri_v]), share)

    def test_section_parts(self):
        from shapely import MultiPolygon, Polygon
        from shapely.errors import GEOSException
        from r3d.cards.openings import choice
        from r3d.cards.openings.ornaments import BASIS, FACE, FRONT, Rectangle, cut_wall
        from r3d.cards.openings.walls import WallPlane
        from r3d.geometry import triangle_areas

        u, v, n = np.eye(3)
        plane = WallPlane(n, 0., u, v, np.array([0]), UNIT)
        card = Rectangle(plane, [WALL], BASIS.min(axis=0), BASIS.max(axis=0), np.zeros(4), WALL)
        card.objects = [WALL]
        card.mesh = (card.corners, card.outline, choice.RIM_TRIANGLES)
        src = fixture(panel=True)
        src.colors = None
        append_triangle(src, EXTRA, np.column_stack((BASIS, np.full(len(BASIS), FRONT / 2))))
        row = len(src.tri_v) - 1
        mesh = SimpleNamespace(positions=src.p, tris=src.tri_v[[row]], owners=src.tri_o[[row]], shapes=[])
        corner = Polygon(BASIS / 4)
        other = Polygon(BASIS / 4 + (.5, 0.))
        edge = Polygon([(0., .5), (0., .75), (-.25, .5)])
        point = Polygon([(0., 1.), (-.25, 1.), (0., 1.25)])
        for name, pieces in [('empty', []), ('edge', [edge]), ('point', [point]),
                             ('separate', [corner, other]), ('mixed edge', [corner, edge]),
                             ('mixed point', [corner, point])]:
            section = FACE.intersection(MultiPolygon(pieces))
            with self.subTest(section=name, operation='cut'):
                cut = cut_wall(src, [card], sections={card: [(row, section)]})
                remaining = triangle_areas(cut.p, cut.tri_v[cut.tri_o == EXTRA])
                self.assertAlmostEqual(remaining.sum(), FACE.area - section.area)
            with (self.subTest(section=name, operation='decision'),
                  patch.object(choice, 'slab_section', return_value=section),
                  patch.object(choice, 'log') as listing):
                result, = choice.decide([card], mesh, mesh)
                self.assertAlmostEqual(result['hidden'], section.area)
                self.assertEqual((result['uncut'], result['cut']), (0, 0))
                self.assertEqual(result['net'], -len(choice.RIM_TRIANGLES))
                self.assertFalse(result['card'])
                self.assertEqual(result['reason'], 'no saving')
                self.assertIn('reason=no saving', listing.call_args.args[0])

        with patch.object(choice, 'union_all', side_effect=GEOSException('overlay failed')):
            result, = choice.decide([card], mesh, mesh)
            self.assertIsNone(result['hidden'])
            self.assertFalse(result['card'])

    def test_opaque_card_leaks(self):
        from r3d import mesh_bundle
        from r3d.cards.openings.ornaments import rectangles, FRONT
        from r3d.cards.openings.report import opening_leaks
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        record = {mesh_bundle.OPENING_RIM: dict(points=card.corners, polygons=[card.outline]),
                  "corners": card.corners, "source_triangles": plane.tris, "choice": dict(wall=0, quad=card.outline)}
        eyes = STREET_EYES[1:2]
        lens = .5
        for depth, leaks in [(None, True), (-FRONT, True), (0., False), (FRONT, False)]:
            with self.subTest(depth=depth):
                def hits(origins, directions):
                    distance = ((depth or 0.) - origins[:, 2]) / directions[:, 2]
                    return np.full(len(distance), depth is not None), distance, np.zeros(len(distance), int)

                drawn = SimpleNamespace(first_hits=hits, positions=np.empty((0, 3)),
                                        tris=np.empty((0, 3), int), hit_filter=None)
                row, = opening_leaks(drawn, eyes, [record], lens, TICKS_PER_METRE)
                self.assertEqual(row["opening"], 0)
                self.assertEqual(row["through"] > 0, leaks)

    def test_packed_card_rechecks_a_ray_just_inside_an_edge(self):
        from r3d.cards.openings import report
        from r3d.cards.openings.emit import RIM_TRIANGLES

        corners = np.array([[-963.75, 114.5, 684.75], [-792., 114.5, 882.75],
                            [-792., 414.5, 882.75], [-963.75, 414.5, 684.75]])
        record = dict(corners=corners, source_triangles=[0], choice={})
        origin = np.array([[-906.8655611292029, 1208.2379267892088, 278.89326535815326]])
        ray = np.array([[.029381856838097554, -.8811558412022272, .47191216344139814]])
        expected = np.array([1076.238928304409])
        packed = corners[RIM_TRIANGLES]
        drawn = SimpleNamespace(first_hits=lambda o, d: (np.array([True]), np.array([1344.81]), np.array([0])))

        def probes(face, *_):
            if np.array_equal(face, packed[0]):
                yield origin, ray, expected

        with patch.object(report, 'opening_rays', side_effect=probes):
            for faces, masked, through in ((packed, (), 0), (packed[1:], (), 1),
                                           (packed + [0., 0., 1.], (), 1), (packed, [0], 1)):
                drawn.positions = faces.reshape(-1, 3)
                drawn.tris = np.arange(len(drawn.positions)).reshape(-1, 3)
                drawn.hit_filter = None
                row, = report.opening_leaks(drawn, origin, [record], .5, 4, masked=masked)
                self.assertEqual(row['through'], through)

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
    def panel_fixture(window=None, *, extra=None):
        from tests.test_r3d_reference import sun_scene

        source = fixture(panel=True, window=window, extra=extra)
        if not window:
            vertices = np.array([[-.3, -.3, -.8], [.3, -.3, -.8], [0., .3, -.8]])
            append_triangle(source, EXTRA, vertices)
        else:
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

    @staticmethod
    def add_slats(source):
        # Independent slats inside the rectangle have the card as their floor.
        for x in np.linspace(-.4, .4, 32):
            append_triangle(source, SCREEN, [[x, -.3, .1], [x + .01, -.3, .1], [x, .3, .1]])

    def append_panel(self, source, *, shared=False):
        second, _, _ = self.panel_fixture()
        width = np.ptp(second.p[:, 0])
        shift = np.array([width if shared else 6., 0., 0.])
        source.tri_v = np.vstack((source.tri_v, second.tri_v + len(source.p)))
        source.p = np.vstack((source.p, second.p + shift))
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        source.tri_m = np.r_[source.tri_m, second.tri_m]
        offset = len(source.object_names)
        source.tri_o = np.r_[source.tri_o, second.tri_o if shared else second.tri_o + offset]
        if not shared:
            source.object_names = list(map(str, range(offset * 2)))
        return second

    @staticmethod
    @contextmanager
    def panel_import(source):
        from r3d import mesh_import, reference_render

        with (patch.object(mesh_import, 'load_source', return_value=source),
              patch('r3d.mesh_source.load_source', return_value=source),
              patch.object(reference_render, 'load_source', return_value=source),
              patch('r3d.cards.openings.street.street_eyes', return_value=STREET_EYES),
              patch.object(mesh_import, 'switch_inputs', return_value=((24, 24), 1., 1.))):
            yield

    @needs_llvm
    def test_swallowed_source(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.import_settings import load_geometry
        from r3d.mesh_source import with_triangles

        source, job, scene = self.panel_fixture()
        plane = wall_planes(source, UNIT)[0]
        cards = rectangles(source, plane, wall_holes(source, plane))
        # End the wall at the grown perimeter. Its original face indices still address the plane.
        rows = np.isin(source.tri_o, [WALL, SCREEN])
        corners = cards[0].corners
        source.p[:, :2] = np.clip(source.p[:, :2], corners[:, :2].min(axis=0), corners[:, :2].max(axis=0))
        source = with_triangles(source, source.tri_v[rows], source.tri_t[rows], source.tri_m[rows],
                                tri_o=source.tri_o[rows])
        job.renderer.variant.triangles = PANEL_BUDGET
        job.renderer.visibility = SimpleNamespace(rounds=1)
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        load_geometry(dict(curves=True, simplify=simplify, openings=dict(metre=UNIT)), job.settings)
        with (self.panel_import(source),
              patch.object(mesh_import, 'detect_openings', return_value=(cards, STREET_EYES, UNIT)),
              patch.object(choice, 'decide', wraps=choice.decide) as decision):
            results = mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
        trial = decision.call_args.args[-1]
        self.assertEqual(len(trial.tris), 0)
        self.assertEqual(results[0]['card_floor'], [WALL, SCREEN])
        self.assertEqual(trial.mesh_report['scene_total'], results[0]['triangles'])

    def clipped_panel(self, *, visible=False, pair=False, partial=False):
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.import_settings import load_geometry
        from r3d.source import selection

        source, job, scene = self.panel_fixture(window='paired')
        if pair:
            self.append_panel(source)
        cards = [card for plane in wall_planes(source, UNIT)
                 for card in rectangles(source, plane, wall_holes(source, plane))]
        flap = np.array([[.7, -.2, -.15], [1.8, -.2, -.15], [.7, .2, -.15]])
        append_triangle(source, EXTRA, flap)
        if pair:
            append_triangle(source, EXTRA, flap + [6., 0., 0.])
        if partial:
            append_triangle(source, SCREEN, flap + [0., .5, 0.])
            append_triangle(source, SCREEN, flap + [0., 2., 0.])
        job.renderer.variant.triangles = PANEL_BUDGET
        job.renderer.visibility = SimpleNamespace(rounds=1)
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)
        windows = SimpleNamespace(cards=cards, source_rows=np.arange(len(source.tri_v)))
        plan = selection.select_source(job, scene, source, None, carve=False, unique=(source, []),
                                       windows=windows, reuse=SimpleNamespace(sections={}, views={}, queries={}))
        self.assertTrue(np.all(plan.ownership.claimed[source.tri_o == EXTRA]))
        self.assertTrue(np.any(windows.mesh.tri_o == EXTRA))
        seen = (windows.mesh.tri_o == WALL) | visible
        with patch.object(selection, 'visible_triangles', return_value=seen):
            plan.rest = selection.rest_geometry(job, scene, source, plan, carve=False, recorder=selection.NULL_RECORDER)
        return job, scene, source, plan

    @needs_llvm
    def test_clipped_hidden(self):
        from r3d import mesh_bundle, mesh_import

        job, scene, source, plan = self.clipped_panel()
        trial = mesh_import.allocated_geometry(job, scene, source, plan, False)
        card, = [c for c in plan.windows.cards if EXTRA in c.objects]
        self.assertIn(EXTRA, card.swallowed)
        record, = trial.opening_shape[mesh_bundle.OPENINGS]
        self.assertIn(EXTRA, record['stand_in_objects'])
        counts = trial.mesh_report['object_triangles']
        self.assertEqual(next(row['triangles'] for row in counts if row['name'] == str(EXTRA)), len(card.mesh[2]))

    @needs_llvm
    def test_clipped_visible_survives_thinning(self):
        from r3d.source import selection

        def drop_flaps(src, *args):
            return np.where(src.tri_o == EXTRA, .01, 1.), np.arange(len(src.tri_o))

        with patch.object(selection, 'thin_choice', side_effect=drop_flaps):
            _, _, _, plan = self.clipped_panel(visible=True)
        self.assertNotIn(EXTRA, plan.rest.drawn_elsewhere)
        self.assertIn(EXTRA, plan.rest.shown[2])

    @needs_llvm
    def test_clipped_joint_claim(self):
        _, _, source, plan = self.clipped_panel(pair=True)
        self.assertEqual(len(plan.windows.cards), 2)
        for card in plan.windows.cards:
            self.assertEqual(np.count_nonzero(source.tri_o[card.touched] == EXTRA), 1)
            self.assertIn(EXTRA, card.swallowed)

    @needs_llvm
    def test_clipped_partial_keeps_floor(self):
        from r3d import mesh_import

        job, scene, source, plan = self.clipped_panel(partial=True)
        self.assertNotIn(SCREEN, plan.rest.drawn_elsewhere)
        trial = mesh_import.allocated_geometry(job, scene, source, plan, False)
        self.assertGreater(trial.mesh_report['visibility_floors'][str(SCREEN)], 0)

    @needs_llvm
    def test_clipped_unrelated_loss_fails_before_allocation(self):
        from r3d.import_settings import SettingsError
        from r3d.source import selection

        show = selection.shown_at_floors

        def lose_visible(*args):
            points, shown = show(*args)
            return points, tuple(values[shown[2] != EXTRA] for values in shown)

        with (patch.object(selection, 'shown_at_floors', side_effect=lose_visible),
              self.assertRaisesRegex(SettingsError, f'^source parts emitted zero triangles: {EXTRA}$')):
            self.clipped_panel(visible=True)

    def test_unchanged_material_passes(self):
        from r3d import mesh_import
        from r3d.cards.openings import emit, ornaments
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.walls import wall_planes
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        self.add_slats(source)
        material = len(source.names)
        source.names.append('back')
        source.textures.append(None)
        source.tri_m[source.tri_o == INTERIOR] = material
        job.renderer.variant.triangles = PANEL_BUDGET
        load_geometry(dict(openings=dict(metre=UNIT)), job.settings)
        plane = wall_planes(source, UNIT)[0]
        cards = ornaments.rectangles(source, plane, wall_holes(source, plane))

        def shade(src, job, scene, material, points, faces, *args, labels):
            return points, np.ones_like(points), faces, labels

        with (self.panel_import(source),
              patch.object(mesh_import, 'detect_openings', return_value=(cards, STREET_EYES, UNIT)),
              patch.object(mesh_import.selection, 'RayQuery') as queries,
              patch.object(mesh_import.shade, 'shade_lit', side_effect=shade) as lit,
              patch.object(ornaments, 'slab_section', wraps=ornaments.slab_section) as sections,
              patch.object(emit, 'capture_cards') as capture):
            mesh_import.bake_geometry(job, scene, carve=True)
        capture.assert_called_once()
        self.assertEqual(sum(call.args[3] == material for call in lit.call_args_list), 1)
        self.assertEqual(queries.call_count, 1)
        self.assertEqual(sections.call_count, len(cards[0].touched))

    @needs_llvm
    def test_untouched_triangle(self):
        from r3d import geometry, mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        # A separate triangle between the camera region and every changed occluder.
        front = 1.5
        source.p[source.tri_v[source.tri_o == EXTRA], 2] = front
        # Only the tip of this triangle crosses out of the prism.
        bar = len(source.object_names)
        source.object_names.append(str(bar))
        tip = np.array([[0., -.01, -.1], [1.5, 0., -.1], [0., .01, -.1]])
        append_triangle(source, bar, tip)
        job.renderer.visibility = SimpleNamespace(rounds=1)
        job.renderer.variant.triangles = PANEL_BUDGET
        load_geometry(dict(curves=True, openings=dict(metre=UNIT)), job.settings)
        with (self.panel_import(source),
              patch.object(choice, 'decide', wraps=choice.decide) as decision,
              patch.object(geometry, 'principal_frame', wraps=geometry.principal_frame) as frames,
              patch.object(mesh_import.selection, 'visible_from_region',
                           wraps=mesh_import.selection.visible_from_region) as views):
            mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
        trial = decision.call_args.args[-1]
        self.assertEqual(np.count_nonzero(trial.src.tri_o == bar), 1)
        self.assertTrue(np.isfinite(trial.positions).all())
        self.assertTrue(np.isfinite(trial.rgb).all())
        self.assertEqual(len(views.call_args_list), 2)
        with self.subTest(stage='visibility'):
            back = source.p[source.tri_v[source.tri_o == INTERIOR], 2].min()
            for call in views.call_args_list:
                self.assertTrue(np.any(call.args[0][call.args[1], 2] == back))
            self.assertEqual(sum(np.all(call.args[0][call.args[1], 2] == front, axis=1).sum()
                                 for call in views.call_args_list), 1)
        with self.subTest(stage='thin'):
            self.assertEqual(sum(np.all(call.args[0][:, 2] == front) for call in frames.call_args_list), 1)

    @needs_llvm
    def test_shared_wall(self):
        """The winner splits the join that the uncut wall can collapse across.
        The loser's planar coverage must agree within each object's fitted error.
        A winner-only import must produce identical geometry and constraints.
        """
        from shapely import Polygon, box, union_all
        from r3d import mesh_import, mesh_bundle
        from r3d.import_settings import load_geometry
        from r3d.cards.openings import choice, pockets
        from r3d.procedural.wave_sheet import sheet
        from r3d.objects import allocate

        source, job, scene = self.panel_fixture()
        self.add_slats(source)
        join = source.p[:, 0].max()
        self.append_panel(source, shared=True)
        # A curved backing behind the slab forces a nonzero shared error even after restoration.
        grid = sheet(12, shape="sine", frequency=(1., 1.), amplitude=.1, z=-2.)
        job.renderer.variant.triangles = len(grid.tris)
        source.tri_v = np.vstack((source.tri_v, grid.tris + len(source.p)))
        source.p = np.vstack((source.p, grid.positions))
        source.tri_o = np.r_[source.tri_o, np.full(len(grid.tris), INTERIOR)]
        source.tri_m = np.zeros(len(source.tri_o), dtype=int)
        source.tri_t = source.tri_v.copy()
        source.uv = np.zeros((len(source.p), 2))
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        with self.panel_import(source):
            load_geometry(dict(simplify=simplify), job.settings)
            baseline = mesh_import.bake_geometry(job, scene, carve=True)
            load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)
            pool = allocate._measurement_pool
            backings, measured = [], []

            def count_floors(pieces):
                for piece in pieces:
                    if piece.name == str(INTERIOR):
                        colours = piece.measure.func.__self__.colours.tobytes()
                        backings.append(colours)
                        if '_outline_floor' not in vars(piece):
                            measured.append(colours)
                return pool(pieces)

            with (patch.object(choice, 'decide', wraps=choice.decide) as decision,
                  patch.object(allocate, '_measurement_pool', side_effect=count_floors),
                  patch.object(mesh_import, 'log') as log,
                  patch.object(choice, 'log') as listing,
                  patch.object(mesh_import, 'simplify', wraps=mesh_import.simplify) as fit):
                mixed = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertGreaterEqual(len(backings), 3)
            self.assertLess(len(measured), len(backings))
            self.assertCountEqual(measured, set(backings))
            cards, whole, trial = decision.call_args_list[0].args
            rows = mixed.mesh_report['openings']
            self.assertCountEqual([row['card'] for row in rows], [True, False])
            winner, = [row for row in rows if row['card']]
            retained, original, restored = decision.call_args.args
            self.assertEqual(len(retained), 1)
            self.assertEqual(winner['uncut'], choice.attribution(retained, original)[0][0])
            self.assertEqual(winner['cut'], choice.attribution(retained, restored)[0][0])
            with (patch.object(pockets, 'closed_openings', return_value=winner['members']),
                  patch.object(mesh_import, 'simplify', wraps=mesh_import.simplify) as clean_fit):
                clean = mesh_import.bake_geometry(job, scene, carve=True)

        loser = next(i for i, row in enumerate(rows) if not row['card'])
        row = rows[loser]
        self.assertTrue(all(WALL in card.objects for card in cards))
        self.assertEqual(cards[0].wall, cards[1].wall)
        self.assertGreater(winner['net'], 0)
        self.assertLess(winner['position'][0], join)
        self.assertGreater(row['position'][0], join)
        self.assertEqual(row['reason'], 'no saving')
        self.assertEqual(row['uncut'], choice.attribution(cards, baseline)[0][loser])
        self.assertEqual(row['cut'], choice.attribution(cards, trial)[0][loser])
        self.assertEqual(row['triangles'], len(cards[loser].mesh[2]))
        self.assertEqual(row['stitches'], row['triangles'] - len(choice.RIM_TRIANGLES))
        # A planar run can collapse to its endpoints. Only surviving interior ticks need stitches.
        scale = TICKS_PER_METRE
        ticks = np.unique(np.rint(trial.positions[np.unique(trial.tris)] * scale), axis=0)
        corners = np.rint(cards[loser].corners * scale)
        lo, hi = corners.min(axis=0), corners.max(axis=0)
        inside = ((ticks >= lo) & (ticks <= hi)).all(axis=1)
        boundary = ((ticks[:, :2] == lo[:2]) | (ticks[:, :2] == hi[:2])).sum(axis=1)
        self.assertEqual(row['stitches'], np.count_nonzero(inside & (boundary == 1)))
        self.assertEqual(row['net'], row['uncut'] - row['cut'] - row['triangles'])
        self.assertLess(row['net'], 0)
        line = listing.call_args_list[loser].args[0]
        for field in ('members', 'position', 'uncut', 'cut', 'triangles', 'stitches', 'net', 'reason'):
            self.assertIn(f"{field}={row[field]}", line)

        def recount(mesh):
            self.assertGreater(mesh.mesh_report['error'], 0)
            total = len(mesh.tris) + sum(len(shape['tris']) for shape in mesh.shapes or ())
            for key in ('scene_total', 'stored_total', 'output_triangles'):
                self.assertEqual(mesh.mesh_report[key], total)
            return total

        log.assert_any_call(f"openings totals: uncut={recount(whole)} cut={recount(trial)} "
                            f"restored={recount(mixed)} kept=1")

        def attributed(mesh):
            for t, owner in zip(mesh.tris, mesh.owners, strict=True):
                face = SimpleNamespace(positions=mesh.positions, tris=t[None], owners=np.array([owner]), shapes=None)
                counts, corners = choice.attribution(cards, face)
                if counts[loser]:
                    yield owner, corners[0]

        region = list(attributed(mixed))
        self.assertEqual({owner for owner, _ in region}, {WALL, SCREEN})
        panel = box(join, source.p[:, 1].min(), *source.p[:, :2].max(axis=0))
        for owner in (WALL, SCREEN):
            fitted = np.array([face for obj, face in region if obj == owner])
            uncut = baseline.positions[baseline.tris[baseline.owners == owner]]
            # The uncut wall can span the join even when its centroid falls on the winner's side.
            uncut = uncut[uncut[:, :, 0].max(axis=1) > join]
            error, = [part['error'] for part in mixed.mesh_report['passes'] if owner in part['object_triangles']]
            # Different collapse groups can move a float32 vertex by one ULP. Compare the emitted ticks.
            def projected(faces):
                ticks = np.rint(faces[:, :, :2] * scale)
                return union_all([Polygon(t / scale) for t in ticks])

            before = projected(uncut)
            after = projected(fitted)
            self.assertTrue(before.covers(after))
            self.assertTrue(after.covers(before.intersection(panel)))
            depth = uncut[:, :, 2]
            self.assertLessEqual(fitted[:, :, 2].max() - depth.min(), error)
            self.assertLessEqual(depth.max() - fitted[:, :, 2].min(), error)

        for attr in ('positions', 'tris', 'owners', 'rim', 'rectangles'):
            np.testing.assert_array_equal(getattr(mixed, attr), getattr(clean, attr))
        shape, = mixed.shapes
        reference, = clean.shapes
        for key in ('positions', 'tris'):
            np.testing.assert_array_equal(shape[key], reference[key])
        actual, = mesh_bundle.opening_records(shape)
        expected, = mesh_bundle.opening_records(reference)
        self.assertEqual(actual[mesh_bundle.OPENING_RIM], expected[mesh_bundle.OPENING_RIM])
        self.assertEqual(actual['choice']['supports'], expected['choice']['supports'])
        restored = fit.call_args.kwargs
        only_winner = clean_fit.call_args.kwargs
        np.testing.assert_array_equal(restored['locked_ticks'], only_winner['locked_ticks'])
        np.testing.assert_array_equal(restored['allocation'].held, only_winner['allocation'].held)

    @needs_llvm
    def test_window_owns_only_flush_grille_and_restores_it_on_retry(self):
        from r3d import mesh_import
        from r3d.cards.openings import capture, choice
        from r3d.cards.units import ThinUnit
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        self.add_slats(source)
        flush = np.arange(len(source.tri_v) - 32, len(source.tri_v))
        rail = len(source.tri_v)
        for z in (.18, .35):
            append_triangle(source, SCREEN, [[-.4, 0., z], [.4, 0., z], [0., .1, z]])
        units = [ThinUnit(rows, np.zeros(3), np.eye(3), np.ones(3), 4, flush=on)
                 for rows, on in ((flush, True), (np.array([rail]), False))]
        load_geometry(dict(openings=dict(metre=UNIT)), job.settings)
        job.settings.cards = SimpleNamespace(never=[], always=[])
        job.settings.fit = None
        selection = mesh_import.selection
        with (self.panel_import(source),
              patch.object(selection.card_decide, "source_units", return_value=units),
              patch.object(selection.card_emit, "carded", return_value=([], {})),
              patch.object(capture, "capture_opaque", wraps=capture.capture_opaque) as picture):
            result = mesh_import.bake_geometry(job, scene, carve=True)
            picture.assert_called_once()
            captured = set(picture.call_args.kwargs["triangles"])
            self.assertTrue(set(flush) <= captured)
            self.assertEqual(result.ownership.windows, captured)
            self.assertFalse(captured & {rail, rail + 1})
            self.assertEqual(sum(result.owners == SCREEN), 2)
            self.assertEqual(result.mesh_report["openings"][0]["net"],
                             len(source.tri_v) - result.mesh_report["scene_total"])
            decide = choice.decide

            def marginal(*args):
                row, = decide(*args)
                return [dict(row, uncut=row["cut"] + row["triangles"])]

            with patch.object(choice, "decide", side_effect=marginal):
                restored = mesh_import.bake_geometry(job, scene, carve=True)
            job.settings.openings = None
            normal = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertFalse(restored.ownership.windows)
            picture.assert_called_once()
            for name in ("positions", "tris", "owners"):
                np.testing.assert_array_equal(getattr(restored, name), getattr(normal, name))

    @needs_llvm
    def test_card_pricing_across_window_passes(self):
        from r3d import mesh_import
        from r3d.cards import emit, fidelity
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry
        from r3d.source import selection

        source, job, scene = self.panel_fixture()
        self.add_slats(source)
        points = np.column_stack((emit.QUAD_CORNERS + [1., 0.], np.ones(4)))
        for face in emit.QUAD_TRIANGLES:
            append_triangle(source, EXTRA, points[face])
        source.tri_m[-2:] = 1
        source.names.append('sign')
        source.textures.append(None)
        source.materials['sign'] = source.materials['surface']
        job.renderer.variant.triangles = PANEL_BUDGET
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)
        job.settings.cards = SimpleNamespace(never=[], always=['sign'])
        job.settings.fit = None
        probes = SimpleNamespace(held_out=[np.array([0., 0., 3., 0., 0., -1.])], face_lens=1.)

        def sign(*args, **kwargs):
            shape = emit.masked_shape('sign', 1, [points], [np.ones_like(points)], [np.ones((2, 2), bool)],
                                      [dict(n=np.array([0., 0., 1.]))])
            return shape, dict(group='sign', covered=1., covered_area=1., seen_area=1., opaque_area=1.,
                               spill=0., silhouette=1., objects_kept=[EXTRA], triangles=len(shape['tris']))

        price = fidelity.score_groups

        def run(cold=False):
            def score(pricing, *args):
                if cold and getattr(pricing, 'reuse', None) is not None:
                    pricing.reuse.clear()
                return price(pricing, *args)

            with (self.panel_import(source), patch.object(emit, 'make_shape', side_effect=sign),
                  patch.object(emit, 'material_views', return_value=(probes, None)),
                  patch.object(selection, 'probe_views', return_value=probes),
                  patch.object(selection, 'probe_face', return_value=16),
                  patch.object(fidelity, 'probe_face', return_value=16),
                  patch.object(fidelity, 'score_groups', side_effect=score),
                  patch.object(fidelity, 'compare_group', wraps=fidelity.compare_group) as compare,
                  patch.object(fidelity, 'sweep_rate', wraps=fidelity.sweep_rate) as sweep):
                result = mesh_import.bake_geometry(job, scene, carve=True, capture=False)
            return result, (sweep.call_count, compare.call_count)

        cold, full = run(cold=True)
        warm, shared = run()
        self.assertEqual(full, (3, 3))
        self.assertEqual(shared, (1, 1))
        self.assertEqual(cold.mesh_report['openings'], warm.mesh_report['openings'])
        self.assertEqual(cold.card_matches, warm.card_matches)
        for field in ('scene_total', 'stored_total'):
            self.assertEqual(cold.mesh_report[field], warm.mesh_report[field])
        allocate = mesh_import.allocated_geometry
        failures = []

        def late_limit(job, scene, src, plan, *args, **kwargs):
            if plan.windows and not kwargs.get('measure') and not kwargs.get('comparison') and not failures:
                failures.append(True)
                raise mesh_import.allocate.BudgetError('final stitches exceed the stored ceiling')
            return allocate(job, scene, src, plan, *args, **kwargs)

        with patch.object(mesh_import, 'allocated_geometry', side_effect=late_limit):
            retried, calls = run()
        self.assertEqual(calls, (2, 2))
        self.assertEqual(retried.mesh_report['openings'], cold.mesh_report['openings'])
        decide = choice.decide

        def reject(*args):
            row, = decide(*args)
            return [dict(row, uncut=row['cut'] + row['triangles'])]

        with patch.object(choice, 'decide', side_effect=reject):
            restored, calls = run()
        self.assertEqual(calls, (1, 1))
        job.settings.openings = None
        baseline, calls = run()
        self.assertEqual(calls, (1, 1))
        self.assertEqual(restored.card_matches, baseline.card_matches)
        for field in ('positions', 'tris', 'rgb', 'owners'):
            np.testing.assert_array_equal(getattr(restored, field), getattr(baseline, field))

    def test_only_retained_windows_reserve_flush_units(self):
        from r3d.cards import decide, emit, fidelity
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.units import ThinUnit
        from r3d.import_settings import load_geometry
        from r3d.source import selection

        source, job, scene = self.panel_fixture()
        offset = len(source.object_names)
        self.append_panel(source)
        rows = [np.flatnonzero(source.tri_o == owner) for owner in (SCREEN, SCREEN + offset, EXTRA)]
        # The two grilles and a third unit outside both cuts share one object's unit numbers.
        source.tri_o[np.concatenate(rows)] = SCREEN
        units = [ThinUnit(ids, np.zeros(3), np.eye(3), np.ones(3), 4) for ids in rows]
        load_geometry(dict(openings=dict(metre=UNIT)), job.settings)
        job.settings.cards = SimpleNamespace(never=[], always=[])
        job.settings.fit = SimpleNamespace()
        cards = [card for plane in wall_planes(source, UNIT)
                 for card in rectangles(source, plane, wall_holes(source, plane))]
        left, right = sorted(cards, key=lambda card: card.corners[:, 0].mean())
        reuse = SimpleNamespace(sections={})
        views = SimpleNamespace(training=[], held_out=[], face_lens=1.)

        def make(src, group, *args, **kwargs):
            match, _ = emit.fit_match(src, group, list(group.units))
            return (dict(rule=dict(match=match), tris=group.triangles[:1]),
                    dict(covered=1., covered_area=1., seen_area=1., opaque_area=1., spill=0., silhouette=1., epsilon=0.))

        with (patch.object(decide, 'source_units', return_value=units),
              patch.object(selection, 'probe_views', return_value=views),
              patch.object(selection, 'probe_face', return_value=192),
              patch.object(selection, 'flush_units', return_value=[True] * len(units)) as flush,
              patch.object(emit, 'source_query'), patch.object(emit, 'material_views', return_value=(views, None)),
              patch.object(emit, 'make_shape', side_effect=make),
              patch.object(fidelity, 'score_groups', return_value=(1., {}))):
            for cuts in ([], [left, right], [left], [right], []):
                with self.subTest(windows=len(cuts), left=left in cuts):
                    flush.reset_mock()
                    windows = SimpleNamespace(cards=cuts, source_rows=np.arange(len(source.tri_v))) if cuts else None
                    plan = selection.select_source(job, scene, source, None, carve=True, unique=(source, []),
                                                   windows=windows, reuse=reuse)
                    matches = [shape['rule']['match'] for _, shape, _ in plan.accepted]
                    masks = decide.matched_triangles(source, matches, units=units)
                    counts = sum(masks, np.zeros(len(source.tri_v), int))
                    for ids, card in zip(rows, (left, right, None), strict=True):
                        self.assertEqual(plan.ownership.windows.intersection(ids), set(ids) if card in cuts else set())
                        np.testing.assert_array_equal(counts[ids], int(card not in cuts))
                    self.assertEqual(flush.called, bool(cuts))

    def test_repeated_material_returns_only_the_restored_copy(self):
        from r3d.cards import decide, emit

        source, job, _ = self.panel_fixture()
        self.add_slats(source)
        self.append_panel(source)
        job.settings.cards = SimpleNamespace(never=[], always=source.names)
        owners = np.unique(source.tri_o)
        rules = dict.fromkeys(owners)

        def make(group):
            objects = [group.owner(copy) for copy in group.copies]
            match, _ = emit.fit_match(source, group, objects)
            return (dict(rule=dict(match=match), tris=group.triangles[:1]),
                    dict(objects_kept=objects, covered=1., covered_area=1., seen_area=1.,
                         opaque_area=1., spill=0., silhouette=1., epsilon=0.))

        for owner in (owners[-1], owners[0], None):
            reserved = source.tri_o == owner
            accepted, _ = decide.carded(source, job.settings, rules, make, units=[],
                                        fidelity=lambda *_: (1., {}), window_rows=reserved)
            matches = [shape['rule']['match'] for _, shape, _ in accepted]
            drawn = list(decide.matched_triangles(source, matches, units=[]))
            np.testing.assert_array_equal(np.sum(drawn, axis=0) + reserved, np.ones(len(reserved)))

    def test_restoring_a_neighbour_can_consume_the_saving(self):
        from r3d import mesh_import, mesh_bundle
        from r3d.cards.openings.emit import RIM_TRIANGLES

        plane = SimpleNamespace(unit=1., uv=lambda p: p[..., :2], depth=lambda p: p[..., 2])
        cards = [SimpleNamespace(plane=plane, objects=[i], members=[i], corners=np.zeros((4, 3)),
                                 lo=np.zeros(2), hi=np.ones(2), mesh=(None, None, RIM_TRIANGLES),
                                 margin=np.zeros(2), sky=False, beyond=False, swallowed=[]) for i in range(2)]

        def prepare(cuts=(), source_rows=None, comparison=(), **kwargs):
            # Cutting both clears the wall. Restoring the second puts five faces back beside the first.
            count = (6, 5, 0)[len(cuts)]
            if comparison and cuts:
                self.assertEqual(comparison, (.2,))
            shape = {mesh_bundle.OPENINGS: [dict(choice={}) for _ in cuts], "tris": RIM_TRIANGLES}
            return SimpleNamespace(positions=np.zeros((3, 3)), tris=np.zeros((count, 3), int),
                                   owners=np.zeros(count, int), shapes=[shape],
                                   mesh_report=dict(scene_total=count, stored_total=count, floor_share=.2))

        inputs = prepare, (cards, STREET_EYES, UNIT), []
        with (patch.object(mesh_import, '_geometry_inputs', return_value=inputs),
              patch('r3d.cards.openings.emit.capture_cards') as capture):
            mesh = mesh_import.bake_geometry(SimpleNamespace(settings=SimpleNamespace()), None)
        first, second = mesh.mesh_report['openings']
        self.assertEqual((first['uncut'], first['cut'], first['net']), (6, 5, -1))
        self.assertFalse(first['card'] or second['card'])
        capture.assert_not_called()

    @needs_llvm
    def test_final_stitches_can_consume_the_last_triangle_saved(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        self.add_slats(source)
        load_geometry({'openings': {'metre': UNIT}}, job.settings)
        decide = choice.decide

        def cheaper_joint(*args):
            row, = decide(*args)
            self.assertGreater(row['stitches'], 0)
            row.update(uncut=row['cut'] + row['triangles'], stitches=row['stitches'] - 1,
                       triangles=row['triangles'] - 1, net=1)
            return [row]

        with self.panel_import(source), patch.object(choice, 'decide', side_effect=cheaper_joint):
            mesh = mesh_import.bake_geometry(job, scene, carve=True)
        row, = mesh.mesh_report['openings']
        self.assertFalse(row['card'])
        self.assertEqual(row['net'], 0)
        self.assertIn(SCREEN, mesh.owners)

    @needs_llvm
    def test_packed_window(self):
        from r3d import mesh_bundle, mesh_import, lit_mesh
        from r3d.import_settings import load_geometry
        from r3d.cards.openings.emit import RIM_TRIANGLES
        from r3d.texture import texture_asset

        source, job, scene = self.panel_fixture()
        source.materials['surface']['Kd'] = (.2, .4, .3)
        with self.panel_import(source), tempfile.TemporaryDirectory() as directory:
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
            self.add_slats(source)
            job.settings.lod = True
            geometry = mesh_import.bake_geometry(job, scene, carve=True)
            mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
            entries, copies = mesh_bundle.decode(path.read_bytes())
            page, = [blob for _, kind, blob in entries if kind == texture_asset.TYPE]
            self.assertEqual(texture_asset.decode(page).tint, (255, 255, 255))
            record, = mesh_bundle.opening_records(copies[0])
            self.assertIn(SCREEN, record['stand_in_objects'])
            choice = record['choice']
            self.assertGreater(choice['net'], 0)
            # The back wall covers the opening but lies behind the capture slab.
            self.assertEqual(choice['sky'], 0.)
            self.assertGreater(choice['beyond'], 0.)
            card = lit_mesh.read_bundle_mesh(entries, copies[0]['mesh'])
            from r3d.fit.copies import placed_copy_cuts
            for flat in (False, True):
                frozen = placed_copy_cuts(path, flat)
                self.assertIsNone(frozen.rgb)
                self.assertEqual(len(frozen.fine.mesh.tris), len(card.tris))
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
            self.assertEqual([blob for _, kind, blob in entries if kind == texture_asset.TYPE], [page])
            rebaked = lit_mesh.read_bundle_mesh(entries, copies[0]['mesh'])
            np.testing.assert_array_equal(rebaked.pos[rebaked.tris], stitched)
            load_geometry(dict(openings={'metre': UNIT},
                               simplify=dict(dense_edge=.35, seal_seams=False, colour_deviation=1.)), job.settings)
            job.renderer.variant.triangles = PANEL_BUDGET
            fitted = mesh_import.bake_geometry(job, scene, carve=True)
            self.assertIn('openings', fitted.mesh_report)
            self.assertTrue(all(row['triangles'] for row in fitted.mesh_report['object_triangles']))

            second = self.append_panel(source)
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


    @staticmethod
    def dense_floors():
        from r3d.objects.allocate import FLOOR_SHARES
        from r3d.cards.openings.emit import edge_runs, stitched_mesh
        from r3d.cards.openings.ornaments import Rectangle, cut_wall
        from r3d.cards.openings.walls import WallPlane
        from r3d.geometry import WELD_TOLERANCE, weld_keeping
        from r3d.procedural.wave_sheet import sheet
        from r3d.simplify import Allocation, simplify

        grid = sheet(48, size=(8., 4.))
        x, y, z = np.eye(3)
        centres = (-2., 2.)
        mid = grid.positions[grid.tris].mean(axis=1)
        holes = np.logical_or.reduce([(abs(mid[:, 0] - centre) < .5) & (abs(mid[:, 1]) < .5)
                                      for centre in centres])
        faces = grid.tris[~holes]
        plane = WallPlane(z, 0., x, y, np.arange(len(faces)), UNIT)
        cards = []
        points = grid.positions
        for centre in centres:
            origin = np.array([centre, 0.])
            cards.append(Rectangle(plane, [], origin - UNIT, origin + UNIT, np.zeros(2), WALL))
            relief = sheet(12, centre=origin, shape='zigzag', frequency=(3., 3.), amplitude=.2)
            faces = np.vstack((faces, relief.tris + len(points)))
            points = np.vstack((points, relief.positions))
        neighbour = fixture(panel=True, extra='protruding')
        bar = neighbour.tri_v[neighbour.tri_o == EXTRA]
        owners = np.repeat([WALL, EXTRA], [len(faces), len(bar)])
        faces = np.vstack((faces, bar + len(points)))
        points = np.vstack((points, neighbour.p + centres[0] * x))
        source = SimpleNamespace(p=points, tri_v=faces, tri_o=owners, tri_m=np.zeros(len(faces), int),
                                 tri_t=faces, uv=np.empty((0, 2)), colors=None)
        cut = cut_wall(source, cards)
        rows = {}
        for mesh, active in ((source, ()), (cut, cards)):
            p, t = weld_keeping(mesh.p, mesh.tri_v)
            runs = [run for card in active for _, run in edge_runs(card, p, WELD_TOLERANCE)]
            ticks = np.rint(p[np.concatenate(runs)] * TICKS_PER_METRE) if runs else None
            report = {}
            allocation = Allocation(tri_o=mesh.tri_o, report=report, cards=active, comparison=FLOOR_SHARES)
            out, _, kept, _ = simplify(p, np.ones_like(p), t, mesh.tri_m, len(t), allocation=allocation,
                                        colour_deviation=0., position_scale=TICKS_PER_METRE, locked_ticks=ticks)
            budget = allocation.budget
            border = out[np.unique(kept)]
            cost = sum(len(stitched_mesh(card, border)[2]) for card in active)
            for part in report['passes']:
                owner, = part['object_triangles']
                charge = cost if owner == WALL else 0
                row = rows.setdefault(owner, dict(source=int((owners == owner).sum())))
                row['cut' if active else 'uncut'] = budget.counts[str(owner)] + charge
                if active:
                    row.update(locked=part['locked_vertices'], emitted=part['output_triangles'] + charge,
                               corners=sum(len(card.corners) for card in cards if owner in card.objects))
                    print(owner, row)
        return rows

    def test_dense_floor(self):
        rows = self.dense_floors()
        self.assertLessEqual(rows[WALL]['cut'], rows[WALL]['uncut'])
        self.assertLessEqual(sum(row['cut'] for row in rows.values()), sum(row['uncut'] for row in rows.values()))
        for owner, row in rows.items():
            self.assertEqual(row['cut'], row['emitted'], owner)

    def test_dense_locks(self):
        for owner, row in self.dense_floors().items():
            self.assertLessEqual(row['locked'], row['corners'], owner)

    @needs_llvm
    def test_over_budget_trial(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture(extra='protruding')
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        job.renderer.variant.triangles = len(source.tri_v)
        with self.panel_import(source):
            load_geometry(dict(simplify=simplify), job.settings)
            baseline = mesh_import.bake_geometry(job, scene, carve=True)
            load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)
            with patch.object(choice, 'decide', wraps=choice.decide) as decision:
                restored = mesh_import.bake_geometry(job, scene, carve=True)
        _, whole, trial = decision.call_args.args
        self.assertGreater(trial.mesh_report['scene_total'], job.renderer.variant.triangles)
        self.assertLessEqual(whole.mesh_report['scene_total'], job.renderer.variant.triangles)
        self.assertFalse(any(row['card'] for row in restored.mesh_report['openings']))
        np.testing.assert_array_equal(restored.tris, baseline.tris)

        # Even if attribution selects an infeasible subset, final allocation must recover.
        winner = restored.mesh_report['openings'][0] | dict(card=True, reason='saving')
        with self.panel_import(source), patch.object(choice, 'decide', return_value=[winner]):
            fallback = mesh_import.bake_geometry(job, scene, carve=True)
        self.assertEqual(fallback.mesh_report['openings'][0]['reason'], 'over budget')
        np.testing.assert_array_equal(fallback.tris, baseline.tris)

    @needs_llvm
    def test_repeat_outside_rim(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        # Two detached copies, one owned by the wall. Neither touches the cut.
        triangle = source.tri_v[source.tri_o == EXTRA]
        append_triangle(source, WALL, source.p[triangle[0]] + [0., 0., -UNIT])
        job.renderer.variant.triangles = PANEL_BUDGET
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)
        with (self.panel_import(source),
              patch.object(choice, 'decide', wraps=choice.decide) as decision):
            mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
        trial = decision.call_args.args[-1]
        self.assertTrue(any(set(row['objects']) == {str(WALL), str(EXTRA)}
                            for row in trial.mesh_report['meshes']))
        self.assertIn(WALL, trial.owners)

    @needs_llvm
    def test_opening_does_not_turn_a_distant_mesh_into_a_curve(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        rod = len(source.object_names)
        source.object_names.append(str(rod))
        # Its length falls between the curve thresholds before and after removing the panel area.
        append_triangle(source, rod, [[4., 0., 0.], [4.092, 0., 0.], [4., .003, 0.]])
        job.renderer.variant.triangles = PANEL_BUDGET
        load_geometry(dict(curves=True, openings=dict(metre=UNIT)), job.settings)
        with (self.panel_import(source), patch.object(choice, 'decide', wraps=choice.decide) as decision):
            mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
        for mesh in decision.call_args.args[1:]:
            self.assertIn(rod, mesh.owners)

    @needs_llvm
    def test_opening_keeps_shared_mesh_across_different_visibility(self):
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.import_settings import load_geometry

        source, job, scene = self.panel_fixture()
        copy = len(source.object_names)
        source.object_names.append(str(copy))
        face = source.tri_v[source.tri_o == EXTRA][0]
        append_triangle(source, copy, source.p[face] + [4., 0., 0.])
        job.renderer.visibility = SimpleNamespace(rounds=1)
        job.renderer.variant.triangles = PANEL_BUDGET
        simplify = dict(dense_edge=np.ptp(source.p[:, 0]), seal_seams=False, colour_deviation=1.)
        load_geometry(dict(simplify=simplify, openings=dict(metre=UNIT)), job.settings)

        def visible(settings, scene, p, faces, *args, **kwargs):
            return ~np.all(faces == face, axis=1)

        with (self.panel_import(source), patch.object(mesh_import.selection, 'visible_triangles', side_effect=visible),
              patch.object(choice, 'decide', wraps=choice.decide) as decision):
            mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
        for mesh in decision.call_args.args[1:]:
            self.assertTrue(any(set(row['objects']) == {str(EXTRA), str(copy)}
                                for row in mesh.mesh_report['meshes']))

    def test_local_crossing_floor(self):
        from r3d.cards.openings.ornaments import crosses, cut_wall, rectangles
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.walls import wall_planes
        from r3d.objects import allocate
        from r3d.procedural.wave_sheet import sheet
        from r3d.simplify import rest_piece

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        # A deep sheet passes through the prism and projects too far forward to cut.
        grid = sheet(48, size=4.)
        grid.positions[:, 2] = grid.positions[:, 0]
        src.tri_v = np.vstack((src.tri_v, grid.tris + len(src.p)))
        src.p = np.vstack((src.p, grid.positions))
        src.tri_o[src.tri_o == SCREEN] = EXTRA
        src.tri_o = np.r_[src.tri_o, np.full(len(grid.tris), EXTRA)]
        src.tri_m = np.zeros(len(src.tri_v), int)
        src.colors, src.uv, src.tri_t = None, np.empty((0, 2)), src.tri_v
        cut = cut_wall(src, [card])
        faces = cut.tri_v[cut.tri_o == EXTRA]
        self.assertEqual(len(faces), len(grid.tris))
        self.assertIn(EXTRA, card.objects)
        labels = np.zeros(len(faces), int)
        piece, _, _ = rest_piece(EXTRA, cut.p, np.ones_like(cut.p), faces, labels, labels,
                                 np.zeros(len(cut.p), bool), cards=(card,))
        error = allocate.cap(piece, allocate.FLOOR_SHARE)
        count = allocate.piece_count(piece, error)
        out, t, _ = piece.measure(allocate.sample_error(piece, error))
        self.assertEqual(count, len(t))
        before, after = cut.p[faces], out[t]
        original = {frozenset(map(tuple, face)) for face in before[crosses(card, before)]}
        hits = after[crosses(card, after)]
        self.assertTrue(len(hits))
        self.assertTrue(all(frozenset(map(tuple, face)) in original for face in hits))
        print("deep sheet", len(faces), len(t), len(hits))
        self.assertLess(len(t), len(faces) // 2)

    def test_floor_rejects_crossing(self):
        from r3d.cards.openings.ornaments import rectangles, crosses
        from r3d.cards.openings.walls import wall_planes
        from r3d.cards.openings.holes import wall_holes
        from r3d.simplify import rest_piece

        src = fixture(panel=True)
        plane = wall_planes(src, UNIT)[0]
        card, = rectangles(src, plane, wall_holes(src, plane))
        points = np.array([*FAN_POINTS, [-1., 0., -.5], [-1., -.4, -.5]])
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

    def test_resume_comparisons(self):
        from bake import bake
        from r3d import mesh_import
        from r3d.cards.openings import choice
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.ornaments import rectangles
        from r3d.cards.openings.passes import COMPARISON_ROOTS
        from r3d.cards.openings.walls import wall_planes
        from r3d.import_settings import load_geometry
        from r3d.objects.allocate import Measurements

        source, job, scene = self.panel_fixture()
        job.bake = None
        load_geometry({'openings': {'metre': UNIT}}, job.settings)
        plane = wall_planes(source, UNIT)[0]
        holes = wall_holes(source, plane)
        floor = Measurements((UNIT, len(source.tri_v)), {UNIT: (len(source.tri_v), True)})
        key = source.tri_v.tobytes()
        original = mesh_import._prepare_geometry

        def measure(*args, **kwargs):
            if kwargs.get('comparison'):
                kwargs['reuse'].floors[key] = floor
            else:
                self.assertEqual(kwargs['reuse'].floors[key], floor)
            return original(*args, **kwargs)

        with (tempfile.TemporaryDirectory() as directory, self.panel_import(source),
              patch.dict(os.environ, {bake.CACHE_VARIABLE: directory}),
              patch.object(mesh_import, 'detect_openings') as detect,
              patch.object(mesh_import, '_prepare_geometry', side_effect=measure) as prepare):
            path = pathlib.Path(directory) / 'panel.glb'
            job.settings.source = dict(path=path)
            path.write_bytes(source.p.tobytes())

            def run(expected):
                prepare.reset_mock()
                detect.return_value = rectangles(source, plane, holes), STREET_EYES, UNIT
                rows = mesh_import.bake_geometry(job, scene, carve=True, choice_only=True)
                self.assertEqual(prepare.call_count, expected)
                return rows

            with patch.object(choice, 'decide', side_effect=RuntimeError('interrupt')):
                with self.assertRaisesRegex(RuntimeError, 'interrupt'):
                    run(2)
            rows = run(0)
            with patch.object(choice, 'decide', side_effect=AssertionError('repeated decision')):
                self.assertEqual(run(0), rows)
                detect.return_value = rectangles(source, plane, holes), STREET_EYES, UNIT
                with patch('r3d.cards.openings.emit.capture_cards'):
                    mesh_import.bake_geometry(job, scene, carve=True)
                self.assertEqual(prepare.call_count, 1)
            job.settings.seed += 1
            run(2)
            path.write_bytes(source.tri_v.tobytes())
            run(2)
            units, _ = bake.stage_units('mesh', COMPARISON_ROOTS)
            names = {name for unit in units for name in unit.names}
            self.assertIn('cut_wall', names)
            self.assertNotIn('hidden_area', names)
            digest = bake.tool_digest
            with patch.object(bake, 'tool_digest', side_effect=lambda stage, entries:
                              'changed cut code' if entries == COMPARISON_ROOTS else digest(stage, entries)):
                run(2)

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
        from r3d.procedural.wave_sheet import sheet

        grid = sheet(32, size=4.)
        p, t = grid.positions, grid.tris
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

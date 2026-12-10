"""Geometric opening cards on synthetic walls and interiors."""

import unittest
from types import SimpleNamespace

import numpy as np

from tests.r3d_env import needs_llvm

UNIT = 1.0
STREET_EYES = np.array([[-.1, 0, 3], [0, .1, 3], [.1, 0, 3]])
WALL, SCREEN, INTERIOR, EXTRA = range(4)


def fixture(*, panel=False, extra=None):
    points, triangles, owners = [], [], []

    def quad(owner, corners):
        start = len(points)
        points.extend(corners)
        triangles.extend(np.array([[0, 1, 2], [2, 1, 3]]) + start)
        owners.extend([owner] * 2)

    def rectangle(owner, x0, y0, x1, y1, z):
        quad(owner, [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)])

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
        quad(EXTRA, [(0, -.1, -.4), (0, .1, -.4), (2.1, -.1, .2), (2.1, .1, .2)])
    return SimpleNamespace(p=np.array(points), tri_v=np.array(triangles), tri_o=np.array(owners),
                           tri_m=np.zeros(len(triangles), dtype=int), textures=[None])


class DetectionTests(unittest.TestCase):
    def detect(self, source, eyes=STREET_EYES):
        from r3d.cards.openings.holes import wall_holes
        from r3d.cards.openings.pockets import pockets
        from r3d.cards.openings.street import street_views
        from r3d.cards.openings.walls import wall_planes
        from r3d.ray_query import RayQuery

        walls = wall_planes(source, UNIT)
        holes = [hole for wall in walls for hole in wall_holes(source, wall)]
        self.assertEqual(len(holes), 1)
        query = RayQuery(source.p, source.tri_v)
        views = street_views(source, holes, eyes, query)
        return pockets(source, holes, views, query)

    @needs_llvm
    def test_room_drops(self):
        source = fixture()
        found = self.detect(source)
        self.assertEqual(len(found), 1)
        np.testing.assert_array_equal(found[0].tris, np.flatnonzero(source.tri_o == INTERIOR))

    @needs_llvm
    def test_flat_panel_stays(self):
        self.assertEqual(self.detect(fixture(panel=True)), [])

    @needs_llvm
    def test_protruding_part_stays(self):
        source = fixture(extra='protruding')
        found = self.detect(source, np.vstack([STREET_EYES, [2.4, 0, 1]]))
        self.assertEqual(len(found), 1)
        self.assertNotIn(EXTRA, source.tri_o[found[0].tris])

    @needs_llvm
    def test_unseen_part_stays(self):
        source = fixture(extra='hidden')
        found = self.detect(source)
        self.assertEqual(len(found), 1)
        self.assertNotIn(EXTRA, source.tri_o[found[0].tris])

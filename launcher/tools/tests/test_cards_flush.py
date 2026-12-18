"""A grille flush on its window is left to the window card; a railing standing clear of the wall is not."""

import pathlib
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards.decide import barred_triangles
from r3d.cards.flush import behind, flush_units
from r3d.cards.units import ThinUnit
from r3d.ray_query import STEP, RayQuery
from r3d.source.selection import window_grilles_left
from soup import box, concatenate
from tests.r3d_env import needs_llvm  # noqa: E402

# A probe face as the fit's: 192 pixels square at lens 1.0.
SIDE, LENS = 192, 1.0


def bars(left, out, count=8, spacing=12., width=2., height=120.):
    """`count` upright bars `out` cm in front of the wall z = 0, starting at x = `left`."""
    parts = []
    for index in range(count):
        part = box([width, height, width])
        part.vertices = part.vertices + [left + index * spacing, height / 2, out + width / 2]
        parts.append(part)
    return concatenate(parts)


def scene():
    wall = box([600., 300., 10.])
    wall.vertices = wall.vertices + [0., 150., -5.]
    ground = box([600., 10., 400.])
    ground.vertices = ground.vertices + [0., -5., 200.]
    grille, railing = bars(-200., 6.), bars(100., 80.)
    parts = [wall, grille, railing, ground]
    p = np.concatenate([part.vertices for part in parts])
    offsets = np.cumsum([0] + [len(part.vertices) for part in parts])
    tri_v = np.concatenate([part.faces + offset for part, offset in zip(parts, offsets)])
    counts = np.cumsum([0] + [len(part.faces) for part in parts])
    units = [ThinUnit(np.arange(counts[i], counts[i + 1]), np.zeros(3), np.eye(3), np.ones(3), bars=8) for i in (1, 2)]
    return NS(p=p, tri_v=tri_v), units


def faces(target):
    """Probe faces 400 cm out, looking at `target` from 30 to 60 degrees off the wall's normal."""
    out = []
    for degrees in (-60, -45, -30, 30, 45, 60):
        angle = np.radians(degrees)
        direction = np.array([np.sin(angle), 0., -np.cos(angle)])
        eye = target - direction * 400.
        out.append([*eye, *direction])
    return out


@needs_llvm
class FlushTests(unittest.TestCase):
    def test_backing_just_past_own_unit_and_sky(self):
        gap = STEP * 4
        triangle = np.array([[-1., -1., 1.], [1., -1., 1.], [0., 1., 1.]])
        points = np.vstack([triangle, triangle + [0., 0., gap]])
        query = RayQuery(points, np.arange(len(points)).reshape(-1, 3))
        normals = np.eye(3)[:2]
        distance, normal = behind(query, normals, np.arange(2), np.array([0, 1, 0]),
                                  np.array([[0., 0., 0.], [0., 0., 0.], [2., 0., 0.]]),
                                  np.tile([0., 0., 1.], (3, 1)))
        np.testing.assert_allclose(distance, [1 + gap, 1., np.inf])
        np.testing.assert_array_equal(normal, [normals[1], normals[0], np.zeros(3)])

    def test_strict_majority_of_seeing_faces(self):
        src, units = scene()
        query = RayQuery(src.p, src.tri_v)
        frontal = [142., 60., 480., 0., 0., -1.]
        oblique = faces(np.array([142., 60., 80.]))[0]
        unseen = [*frontal[:5], 1.]
        def backing(query, normals, owner, own, origins, directions):
            held = np.abs(directions[:, 0]) < 0.5
            return np.where(held, 0., np.inf), np.zeros_like(origins)

        for views, expected in (([unseen], False), ([frontal, oblique], False),
                                ([frontal, oblique, frontal, unseen], True)):
            with self.subTest(views=views), patch("r3d.cards.flush.behind", backing):
                self.assertEqual(flush_units(src, units[1:], views, LENS, SIDE, query).tolist(), [expected])

    def test_only_the_free_standing_railing_stays_a_bar_unit(self):
        src, units = scene()
        query = RayQuery(src.p, src.tri_v)
        grille_faces = faces(np.array([-158., 60., 6.]))
        railing_faces = faces(np.array([142., 60., 80.]))
        flush = flush_units(src, units, grille_faces + railing_faces, LENS, SIDE, query)
        self.assertEqual(flush.tolist(), [True, False])

    def test_selection_marks_the_flush_grille_and_keeps_the_unit_order(self):
        src, units = scene()
        src.tri_o = src.tri_m = np.zeros(len(src.tri_v), int)
        src.object_names = ["facade"]
        views = NS(training=faces(np.array([-158., 60., 6.])), held_out=faces(np.array([142., 60., 80.])),
                   face_lens=LENS)
        settings = NS(alpha_keep=None, fit=NS())
        with patch("r3d.source.selection.AlphaTest", lambda src, keep: None):
            left = window_grilles_left(src, settings, units, np.zeros(len(src.tri_v), bool), lambda: (views, SIDE))
        # The grille stays in the list, so later units keep their ordinals, but is marked to stay geometry.
        self.assertEqual([unit.flush for unit in left], [True, False])
        self.assertIs(left[1], units[1])
        # Only the railing's rows are reserved for bar cards.
        self.assertEqual(np.flatnonzero(barred_triangles(src, left)).tolist(), units[1].triangles.tolist())


if __name__ == "__main__":
    unittest.main()

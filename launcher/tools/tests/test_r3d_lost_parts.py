"""A repeated shape keeps its connected parts, joined into one surface or each with its own shape."""

import pathlib
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import simplify
from r3d.objects import allocate
from r3d.objects.detail import SurfaceDistance
from r3d.objects.lost_parts import LostParts, surface_samples
from test_r3d_detail import sphere

HEIGHT = 368.
# With the object as tall as the screen's short side, a unit is a pixel and 8 units are lost.
LOST = 8.
# Base and head wide enough that every outline overlaps by half without the post.
WIDE = 65


def tube(radius, low, high, sides=16, rings=8):
    """An open round post."""
    turns = np.arange(sides) * 2 * np.pi / sides
    points = np.array([[radius * np.cos(a), y, radius * np.sin(a)] for y in np.linspace(low, high, rings + 1) for a in turns])
    k, a = (axis.ravel() for axis in np.indices((rings, sides)))
    this, turned = k * sides + a, k * sides + (a + 1) % sides
    return points, np.concatenate([np.column_stack([this, this + sides, turned]),
                                   np.column_stack([turned, this + sides, turned + sides])])


def lamp():
    """A wide base and head joined by a separate thin post, all in one object and one material."""
    ball, faces = sphere(rings=8)
    meshes = [(ball * WIDE + [0, WIDE, 0], faces), (ball * WIDE + [0, HEIGHT - WIDE, 0], faces), tube(5, 2 * WIDE - 5, HEIGHT - 2 * WIDE + 5)]
    offsets = np.cumsum([0, *(len(points) for points, _ in meshes)])
    return (np.concatenate([points for points, _ in meshes]),
            np.concatenate([faces + offset for (_, faces), offset in zip(meshes, offsets)]), meshes[2][0])


def faces_across(points, tris):
    """Flat fans that close each height the mesh spans, so a point inside it lies on one."""
    heights = np.unique(points[tris][..., 1])
    square = np.array([[-1., 0, -1], [1, 0, -1], [1, 0, 1], [-1, 0, 1]])
    return np.concatenate([(square + [0, y, 0])[[[0, 1, 2], [0, 2, 3]]] for y in heights])


def emit(points, faces, error, copies=2):
    """The simplified triangles of a shape's first copy at a fixed shared error, and its pass."""
    owners, passes = np.repeat(np.arange(copies), len(faces)), []
    faces = np.concatenate([faces + k * len(points) for k in range(copies)])
    points = np.concatenate([points + [k * 4 * HEIGHT, 0, 0] for k in range(copies)])
    real = simplify._shared_passes

    def at_error(pieces, *_args, **_kwargs):
        share = allocate.MAX_FLOOR_SHARE
        return allocate.SharedError(error, {p.name: allocate.piece_count(p, error, share) for p in pieces}, share)

    def shared(*args, **kwargs):
        passes.extend(real(*args, **kwargs))
        return passes

    allocation = simplify.Allocation(tri_o=owners, object_names=("lamp", "lamp2")[:copies], material_names=("metal",),
                                     selection=dict.fromkeys(range(copies), {"match": {"object": "lamp*"}}), shapes=[])
    labels = np.zeros_like(owners)
    with patch.object(allocate, "allocate", side_effect=at_error), patch.object(simplify, "_shared_passes", side_effect=shared):
        simplify.simplify(points, np.zeros_like(points), faces, labels, None, colour_deviation=1, allocation=allocation)
    shape, = passes
    p, _, t, _ = shape.meshes[0]
    return p, t, shape


def stacked():
    """Discs, a thin post on them and a head, each touching the next; and the post's points."""
    ball, faces = sphere(rings=8)
    meshes = [(ball * [40, 12, 40] + [0, 12 + 20 * k, 0], faces) for k in range(6)]
    meshes += [tube(4, 128, HEIGHT), (ball * [30, 8, 30] + [0, HEIGHT, 0], faces)]
    offsets = np.cumsum([0, *(len(points) for points, _ in meshes)])
    return (np.concatenate([points for points, _ in meshes]),
            np.concatenate([faces + offset for (_, faces), offset in zip(meshes, offsets)]), meshes[6][0])


class LostPartTests(unittest.TestCase):
    def test_a_thin_post_between_a_base_and_a_head_stays(self):
        points, faces, post = lamp()
        p, t, _ = emit(points, faces, 70.)
        self.assertLess(len(t), len(faces) / 3)
        # A post that is left as a sliver is about its own radius, 5, away.
        self.assertLessEqual(SurfaceDistance(p[t]).farthest(post), 2.5)

    def test_a_shape_with_a_single_copy_restores_nothing(self):
        points, faces, post = lamp()
        with patch.object(LostParts, "completed", side_effect=AssertionError("restored")):
            p, t, _ = emit(points, faces, 70., copies=1)
        self.assertGreater(SurfaceDistance(p[t]).farthest(post), 5)

    def test_pieces_that_touch_become_one_surface_at_fewer_triangles(self):
        points, faces, post = stacked()
        labels = np.zeros(len(faces), int)
        whole = points, points, faces, labels
        parts = LostParts(points, points, faces, labels, LOST, 0)
        nothing = points, points, faces[:0], labels[:0]
        with patch.object(parts, "joined", return_value=None):
            apart = sum(len(t) for _, _, t, _ in parts.completed(nothing, None))
        p, _, t, _ = simplify.join_passes(parts.completed(whole, None))
        self.assertLess(len(t), apart)
        self.assertLessEqual(SurfaceDistance(p[t]).farthest(post), LOST)
        # Nothing opens between the pieces: the axis stays inside or within half a lost stretch of the surface.
        axis = np.column_stack([np.zeros(90), np.linspace(10, HEIGHT - 10, 90), np.zeros(90)])
        self.assertLessEqual(SurfaceDistance(np.concatenate([p[t], faces_across(p, t)])).farthest(axis), LOST)

    def test_a_joined_shape_refuses_to_hold_a_vertex(self):
        points, faces, _ = stacked()
        with patch.object(LostParts, "drawn_whole", autospec=True, side_effect=LostParts.drawn_whole) as whole:
            shape = emit(points, faces, 70.)[2]
            self.assertTrue(whole(*whole.call_args.args))
        self.assertIsNone(shape.run(np.array([0])))

    def test_a_shape_that_lost_nothing_stays_as_it_is(self):
        points, faces, _ = stacked()
        with patch.object(LostParts, "completed", side_effect=AssertionError("restored")):
            _, t, _ = emit(points, faces, 0.)
        self.assertEqual(len(t), len(faces))

    def test_a_joined_shape_stays_near_its_source(self):
        # A coarse surface can pass near every storey of a round wall and still cut across its curve.
        storeys = [tube(150, k * HEIGHT / 4, (k + 1) * HEIGHT / 4 - 1, rings=6) for k in range(4)]
        points = np.concatenate([p for p, _ in storeys])
        faces = np.concatenate([f + k * len(p) for k, (p, f) in enumerate(storeys)])
        parts = LostParts(points, points, faces, np.zeros(len(faces), int), LOST, 0)
        source = SurfaceDistance(points[faces])
        for p, _, t, _ in parts.joined(0, None):
            self.assertLessEqual(source.farthest(surface_samples(p[t], LOST)), LOST)

    def test_a_rod_of_another_material_on_a_drawn_wall_is_not_missing(self):
        ball, faces = sphere(rings=8)
        wall, rod = ball * [HEIGHT / 2, HEIGHT / 2, 20], tube(1, -40, 40)
        points = np.concatenate([wall, rod[0] + [0, 0, 20], rod[0] + [0, 0, 400]])
        labels = np.repeat([0, 1, 1], [len(faces), len(rod[1]), len(rod[1])])
        tris = np.concatenate([faces, rod[1] + len(wall), rod[1] + len(wall) + len(rod[0])])
        parts = LostParts(points, points, tris, labels, LOST, 0)
        drawn = labels == 0
        drawn[-1] = True
        lost = [int(rows[0]) for rows in parts.missing(points, tris[drawn], labels[drawn])]
        self.assertEqual([len(faces) + len(rod[1])], lost)

    def test_a_restored_frame_keeps_its_opening(self):
        outer, inner = np.array([[-1., -1], [1, -1], [1, 1], [-1, 1]]) * 50, np.array([[-1., -1], [1, -1], [1, 1], [-1, 1]]) * 40
        ring = np.concatenate([np.column_stack([square, np.full(4, z)]) for z in (0., 2) for square in (outer, inner)])
        a, b = np.arange(4), (np.arange(4) + 1) % 4
        quads = [(a, b, 4 + b, 4 + a), (8 + a, 12 + a, 12 + b, 8 + b), (a, 8 + a, 8 + b, b), (4 + a, 4 + b, 12 + b, 12 + a)]
        tris = np.concatenate([np.concatenate([np.column_stack([i, j, k]), np.column_stack([i, k, m])]) for i, j, k, m in quads])
        parts = LostParts(ring, ring, tris, np.zeros(len(tris), int), LOST, 0)
        p, _, t, _ = parts.shape(np.arange(len(tris)), None)
        self.assertGreater(SurfaceDistance(p[t]).farthest(np.zeros((1, 3))), 30)

    def test_a_restored_part_is_drawn_from_every_side(self):
        points, faces, post = lamp()
        p, t, _ = emit(points, faces, 70.)
        corners = p[t]
        middle = np.all(np.abs(corners[..., [0, 2]]) <= 10, axis=(1, 2))
        normals = np.cross(corners[middle, 1] - corners[middle, 0], corners[middle, 2] - corners[middle, 0])
        for side in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1)):
            self.assertTrue(np.any(normals @ side > 0), side)

    def test_a_ball_made_coarse_is_not_drawn_twice(self):
        ball, faces = sphere(rings=8)
        ball = ball * HEIGHT / 2
        p, t, _ = emit(ball, faces, 70., copies=1)
        self.assertGreater(SurfaceDistance(p[t]).farthest(ball), LOST)
        parts = LostParts(ball, ball, faces, np.zeros(len(faces), int), LOST, 0)
        self.assertEqual([], list(parts.missing(p, t, np.zeros(len(t), int))))

    def test_a_loose_bit_too_short_to_miss_stays_out(self):
        points, faces, _ = lamp()
        bit = np.array([[0., 0, 0], [6, 0, 0], [0, 6, 0]]) + [90, HEIGHT / 2, 0]
        p, t, _ = emit(np.vstack([points, bit]), np.vstack([faces, np.arange(3)[None] + len(points)]), 70.)
        self.assertLessEqual(p[t][..., 0].max(), 90)


if __name__ == "__main__":
    unittest.main()

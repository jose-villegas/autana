"""A shape's connected parts are drawn as one surface where that takes fewer triangles."""

import pathlib
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import simplify
from r3d.objects import allocate
from r3d.objects.detail import SurfaceDistance
from r3d.geometry import BOX_FACES
from r3d.objects.lost_parts import LostParts, surface_samples
from test_r3d_detail import sphere

HEIGHT = 368.
# With the object as tall as the screen's short side, a unit is a pixel and 8 units are lost.
LOST = 8.
# Base and head wide enough that every outline overlaps by half without the post.
WIDE = 65
# A box's corners, one unit from its middle.
CORNERS = 2. * np.indices((2, 2, 2)).reshape(3, -1).T - 1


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


def relief():
    """A flat stone with raised bars on its face, all in one object and one material."""
    boxes = [([HEIGHT / 2, HEIGHT / 2, 20], [0, 0, 0])]
    boxes += [([4, 40, 10], [x, y, 30]) for x in (-60, 0, 60) for y in (-60, 60)]
    return (np.concatenate([CORNERS * half + middle for half, middle in boxes]),
            np.concatenate([BOX_FACES + k * len(CORNERS) for k in range(len(boxes))]))


def faces_across(points, tris):
    """Flat fans that close each height the mesh spans, so a point inside it lies on one."""
    heights = np.unique(points[tris][..., 1])
    square = np.array([[-1., 0, -1], [1, 0, -1], [1, 0, 1], [-1, 0, 1]])
    return np.concatenate([(square + [0, y, 0])[[[0, 1, 2], [0, 2, 3]]] for y in heights])


def emit(points, faces, error, copies=2, labels=None, held=None):
    """The simplified triangles of a shape's first copy at a fixed shared error, and its pass."""
    owners, passes = np.repeat(np.arange(copies), len(faces)), []
    faces = np.concatenate([faces + k * len(points) for k in range(copies)])
    points = np.concatenate([points + [k * 4 * HEIGHT, 0, 0] for k in range(copies)])
    held = None if held is None else np.arange(len(faces)) == held
    real = simplify._shared_passes

    def at_error(pieces, *_args, **_kwargs):
        share = allocate.MAX_FLOOR_SHARE
        return allocate.SharedError(error, {p.name: allocate.piece_count(p, error, share) for p in pieces}, share)

    def shared(*args, **kwargs):
        passes.extend(real(*args, **kwargs))
        return passes

    allocation = simplify.Allocation(tri_o=owners, object_names=tuple(f"lamp{k}" for k in range(copies)), material_names=("metal",),
                                     selection=dict.fromkeys(range(copies), {"match": {"object": "lamp*"}}), shapes=[], held=held)
    labels = np.zeros_like(owners) if labels is None else np.tile(labels, copies)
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

    def test_a_relief_does_not_come_back(self):
        points, faces = relief()
        for copies in (1, 3):
            with self.subTest(copies=copies), \
                 patch.object(LostParts, "completed", autospec=True, side_effect=LostParts.completed) as completed:
                _, t, _ = emit(points, faces, 70., copies)
                tried = completed(*completed.call_args.args)
                self.assertLess(len(t), sum(len(tris) for _, _, tris, _ in tried))

    def test_a_material_that_vanished_comes_back_whole(self):
        points, faces, _ = stacked()
        strings = [CORNERS * [1, 6, 1] + [x, 12, 0] for x in (-43, 43)]
        tris = np.concatenate([faces, BOX_FACES + len(points), BOX_FACES + len(points) + len(CORNERS)])
        labels = np.repeat([0, 1], [len(faces), 2 * len(BOX_FACES)])
        points = np.concatenate([points, *strings])
        for string in strings:
            self.assertLess(SurfaceDistance(points[faces]).farthest(string), LOST, "lost by its distance too")
        meshes = LostParts(points, points, tris, labels, LOST, 0).completed((points, points, faces, labels[:len(faces)]))
        self.assertEqual(2 * len(BOX_FACES), sum(np.count_nonzero(m == 1) for _, _, _, m in meshes))
        # The floor a vanished material is drawn at must not hide that it vanished.
        with patch.object(LostParts, "completed", autospec=True, side_effect=LostParts.completed) as completed:
            emit(points, tris, 70., labels=labels)
        self.assertNotIn(1, completed.call_args.args[1][3])

    def test_a_lost_part_of_another_material_comes_back_beside_the_joined_surface(self):
        points, faces, _ = stacked()
        strings = [CORNERS * [1, 30, 1] + [x, HEIGHT / 2, 0] for x in (100, 200)]
        tris = np.concatenate([faces, BOX_FACES + len(points), BOX_FACES + len(points) + len(CORNERS)])
        points, labels = np.concatenate([points, *strings]), np.repeat([0, 1], [len(faces), 2 * len(BOX_FACES)])
        drawn = len(tris) - len(BOX_FACES)
        parts = LostParts(points, points, tris, labels, LOST, 0)
        p, _, t, m = simplify.join_passes(parts.completed((points, points, tris[:drawn], labels[:drawn])))
        self.assertLess(len(t), drawn)
        self.assertLessEqual(SurfaceDistance(p[t[m == 1]]).farthest(strings[1]), LOST)

    def test_pieces_that_touch_become_one_surface_at_fewer_triangles(self):
        points, faces, post = stacked()
        labels = np.zeros(len(faces), int)
        whole = points, points, faces, labels
        parts = LostParts(points, points, faces, labels, LOST, 0)
        p, _, t, _ = simplify.join_passes(parts.completed(whole))
        self.assertLess(len(t), len(faces) / 4)
        self.assertLessEqual(SurfaceDistance(p[t]).farthest(post), LOST)
        # Nothing opens between the pieces: the axis stays inside or within half a lost stretch of the surface.
        axis = np.column_stack([np.zeros(90), np.linspace(10, HEIGHT - 10, 90), np.zeros(90)])
        self.assertLessEqual(SurfaceDistance(np.concatenate([p[t], faces_across(p, t)])).farthest(axis), LOST)

    def test_a_joined_shape_refuses_to_hold_a_vertex(self):
        points, faces, _ = stacked()
        with patch.object(LostParts, "completed", autospec=True, side_effect=LostParts.completed) as made:
            _, t, shape = emit(points, faces, 70.)
        self.assertLess(len(t), len(made.call_args.args[1][2]), "not joined")
        self.assertIsNone(shape.run(np.array([0])))

    def test_a_shape_with_a_locked_vertex_is_not_joined(self):
        points, faces, _ = stacked()
        with patch.object(LostParts, "completed", side_effect=AssertionError("completed")):
            _, _, shape = emit(points, faces, 70., copies=1, held=0)
        self.assertTrue(shape.row["locked_vertices"])

    def test_a_shape_that_lost_nothing_stays_as_it_is(self):
        points, faces, _ = stacked()
        with patch.object(LostParts, "completed", side_effect=AssertionError("completed")):
            _, t, _ = emit(points, faces, 0.)
        self.assertEqual(len(t), len(faces))

    def test_a_joined_shape_stays_near_its_source(self):
        # A coarse surface can pass near every storey of a round wall and still cut across its curve.
        storeys = [tube(150, k * HEIGHT / 4, (k + 1) * HEIGHT / 4 - 1, rings=6) for k in range(4)]
        points = np.concatenate([p for p, _ in storeys])
        faces = np.concatenate([f + k * len(p) for k, (p, f) in enumerate(storeys)])
        parts = LostParts(points, points, faces, np.zeros(len(faces), int), LOST, 0)
        source = SurfaceDistance(points[faces])
        for p, _, t, _ in parts.joined(0):
            self.assertLessEqual(source.farthest(surface_samples(p[t], LOST)), LOST)

    def test_a_restored_frame_keeps_its_opening(self):
        outer, inner = np.array([[-1., -1], [1, -1], [1, 1], [-1, 1]]) * 50, np.array([[-1., -1], [1, -1], [1, 1], [-1, 1]]) * 40
        ring = np.concatenate([np.column_stack([square, np.full(4, z)]) for z in (0., 2) for square in (outer, inner)])
        a, b = np.arange(4), (np.arange(4) + 1) % 4
        quads = [(a, b, 4 + b, 4 + a), (8 + a, 12 + a, 12 + b, 8 + b), (a, 8 + a, 8 + b, b), (4 + a, 4 + b, 12 + b, 12 + a)]
        tris = np.concatenate([np.concatenate([np.column_stack([i, j, k]), np.column_stack([i, k, m])]) for i, j, k, m in quads])
        parts = LostParts(ring, ring, tris, np.zeros(len(tris), int), LOST, 0)
        p, _, t, _ = parts.shape(np.arange(len(tris)))
        self.assertGreater(SurfaceDistance(p[t]).farthest(np.zeros((1, 3))), 30)

    def test_a_restored_part_is_drawn_from_every_side(self):
        points, faces, post = lamp()
        p, t, _ = emit(points, faces, 70.)
        corners = p[t]
        middle = np.all(np.abs(corners[..., [0, 2]]) <= 10, axis=(1, 2))
        normals = np.cross(corners[middle, 1] - corners[middle, 0], corners[middle, 2] - corners[middle, 0])
        for side in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1)):
            self.assertTrue(np.any(normals @ side > 0), side)

    def test_a_ball_made_coarse_is_not_lost(self):
        ball, faces = sphere(rings=8)
        ball = ball * HEIGHT / 2
        p, t, _ = emit(ball, faces, 70., copies=1)
        surface = SurfaceDistance(p[t])
        self.assertGreater(surface.farthest(ball), LOST)
        parts = LostParts(ball, ball, faces, np.zeros(len(faces), int), LOST, 0)
        self.assertEqual([], list(parts._beyond(surface, parts.by_label[0])))

    def test_a_loose_bit_too_short_to_miss_stays_out(self):
        points, faces, _ = lamp()
        bit = np.array([[0., 0, 0], [6, 0, 0], [0, 6, 0]]) + [90, HEIGHT / 2, 0]
        p, t, _ = emit(np.vstack([points, bit]), np.vstack([faces, np.arange(3)[None] + len(points)]), 70.)
        self.assertLessEqual(p[t][..., 0].max(), 90)


if __name__ == "__main__":
    unittest.main()

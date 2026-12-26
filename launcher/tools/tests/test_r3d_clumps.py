"""Which loose solid pieces become clump cards, and how a clump's masks, colours and planes are chosen."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards import clumps, decide, emit  # noqa: E402
from r3d.cards.pages import pack_pages  # noqa: E402

LEAF = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0.2]])
GREEN, LILAC, ORANGE = (0.1, 0.3, 0.05), (0.5, 0.4, 0.6), (0.8, 0.2, 0.01)


def leaves(count, *, size=1.0, spread=10.0, aligned=False, seed=1):
    """`count` separate triangles over a cube of side `spread`, turned every way or, `aligned`, one of three."""
    rng = np.random.default_rng(seed)
    turns = [np.eye(3), np.eye(3)[[1, 2, 0]], np.eye(3)[[2, 0, 1]]]
    parts = []
    for i in range(count):
        turn = turns[i % 3] if aligned else np.linalg.qr(rng.normal(size=(3, 3)))[0]
        parts.append(size * LEAF @ turn + spread * rng.random(3))
    return np.concatenate(parts), np.arange(3 * count).reshape(-1, 3)


def source(*objects, textures=(None,)):
    """A source of (points, triangles, material) objects."""
    p, t, m, o = [], [], [], []
    for index, (points, tris, material) in enumerate(objects):
        t.append(tris + sum(map(len, p)))
        p.append(points)
        m.append(np.full(len(tris), material))
        o.append(np.full(len(tris), index))
    t = np.concatenate(t)
    return SimpleNamespace(p=np.concatenate(p), uv=np.zeros((0, 2)), tri_v=t, tri_t=np.zeros_like(t), tri_m=np.concatenate(m),
                           tri_o=np.concatenate(o), names=[f"m{i}" for i in range(len(textures))], textures=list(textures),
                           object_names=[f"o{i}" for i in range(len(objects))], materials={})


CARDS = SimpleNamespace(never=(), always=())


class Detection(unittest.TestCase):
    def found(self, *objects, cards=CARDS, **options):
        return {m: sorted(rows) for m, rows in clumps.clump_rows(source(*objects, **options), cards).items()}

    def test_many_small_pieces_turned_every_way_are_a_clump(self):
        self.assertEqual(self.found((*leaves(200), 0)), {0: [0]})

    def test_pieces_facing_a_few_ways_are_not(self):
        self.assertEqual(self.found((*leaves(200, aligned=True), 0)), {})

    def test_few_or_large_pieces_are_not(self):
        self.assertEqual(self.found((*leaves(31), 0)), {})
        self.assertEqual(self.found((*leaves(200, size=6.0), 0)), {})

    def test_a_cut_out_or_named_material_is_left_to_the_other_cards(self):
        cut = SimpleNamespace(levels=[np.zeros((2, 2, 4))])
        self.assertEqual(self.found((*leaves(200), 0), textures=(cut,)), {})
        for cards in (dict(never=("m0",), always=()), dict(never=(), always=("m0",))):
            self.assertEqual(self.found((*leaves(200), 0), cards=SimpleNamespace(**cards)), {})

    def test_a_clumps_own_cut_out_leaves_are_one_too(self):
        cut = SimpleNamespace(levels=[np.zeros((2, 2, 4))])
        plant, strands, alone = leaves(200), leaves(5, seed=3), leaves(5, seed=4)
        src = source((*plant, 0), (*strands, 1), (*alone, 1), textures=(None, cut))
        src.tri_o[src.tri_o == 1] = 0
        rows = clumps.clump_rows(src, CARDS)
        self.assertEqual({m: {o: len(t) for o, t in objects.items()} for m, objects in rows.items()}, {0: {0: 200}, 1: {0: 5}})

    def test_a_clump_may_miss_as_much_as_the_geometry_it_replaces(self):
        report = dict(covered=1.0, spill=0.3, silhouette=0.35, ring_iou=0.4)
        self.assertFalse(decide.fit_passes(report))
        self.assertTrue(decide.fit_passes(dict(report, clump=True)))
        self.assertFalse(decide.fit_passes(dict(report, clump=True, spill=0.5)))

    def test_touching_objects_are_told_apart_and_copies_share_a_group(self):
        p, t = leaves(200)
        groups = list(clumps.groups(source((p, t, 0), (p + [0, 0, 50], t, 0), (*leaves(200, seed=2), 0)), CARDS))
        self.assertEqual(sorted(sorted(int(c.object_name) for c in g.copies) for g in groups), [[0, 1], [2]])
        self.assertTrue(all(g.clump and g.unit is None for g in groups))


class Layers(unittest.TestCase):
    def test_a_rare_colour_far_from_the_rest_gets_a_layer(self):
        colours = np.array([GREEN] * 95 + [LILAC] * 4 + [ORANGE])
        layer = clumps.colour_layers(colours, np.ones(100))
        self.assertEqual([len(set(layer[part])) for part in (slice(95), slice(95, 99), slice(99, 100))], [1, 1, 1])
        self.assertEqual(len(set(layer)), 3)

    def test_shades_of_one_colour_share_a_layer(self):
        colours = np.array(GREEN) * np.linspace(0.8, 1.2, 50)[:, None]
        self.assertEqual(set(clumps.colour_layers(colours, np.ones(50))), {0})

    def test_masks_split_the_covered_texels_by_area(self):
        rng = np.random.default_rng(4)
        shares = rng.random((3, 32, 32)) ** 4 * np.array([0.9, 0.12, 0.05])[:, None, None]
        masks = clumps.layer_masks(shares)
        self.assertLessEqual(masks.sum(axis=0).max(), 1)
        np.testing.assert_allclose(masks.sum(axis=(1, 2)), shares.sum(axis=(1, 2)), atol=1.5)


class Slabs:
    """Two level sheets at z = 1 and z = -1 in place of a ray query: a ray along z meets the one it faces first."""
    positions = np.array([[-9, -9, 1], [9, -9, 1], [0, 9, 1], [-9, -9, -1], [9, -9, -1], [0, 9, -1.0]])
    tris = np.arange(6).reshape(2, 3)
    hit_filter = SimpleNamespace(rgba=lambda tri, points: np.tile([0.5, 0.5, 0.5, 1.0], (len(tri), 1)))

    def first_hit(self, origins, directions):
        front = directions[:, 2] < 0
        points = np.column_stack([origins[:, :2], np.where(front, 1.0, -1.0)])
        return points, np.arange(len(origins)), np.where(front, 0, 1)


class Light(unittest.TestCase):
    def test_each_side_is_lit_where_its_piece_lies(self):
        cards = clumps.LayeredCards(np.zeros(2, int), 2)
        cards.query = Slabs()
        card = dict(c=np.zeros(3), n=np.array([0, 0, 1.0]), a=np.array([1.0, 0, 0]), b=np.array([0, 1.0, 0]),
                    lo=np.array([-1.0, -1]), hi=np.array([1.0, 1]), depth=(-5.0, 5.0))
        (quad, mask, *_), = cards.bake(card)
        at, spots = quad["lit_at"]
        self.assertTrue(mask.all())
        self.assertLessEqual(len(at), clumps.LIT_TEXELS)
        for view, height in zip(spots, (1.0, -1.0)):
            np.testing.assert_allclose(view[:, 0, 2], height)
            np.testing.assert_allclose(view[:, 1], np.tile([0, 0, height], (len(at), 1)))
            np.testing.assert_allclose(view[:, 0, :2], 2 * at - 1, atol=2 / clumps.MASK_TEXELS)


class Pages(unittest.TestCase):
    def test_a_page_holds_one_layer(self):
        masks = [np.ones((40, 20), bool)] * 6
        layers = [0, 1, 2, 0, 1, 2]
        pages, rects = emit.layer_pages(masks, layers, clumps.PAGE_SIDE)
        self.assertEqual([page for page, *_ in rects], layers)
        self.assertEqual([int(page.sum()) for page in pages], [2 * 40 * 20] * 3)

    def test_cards_without_layers_pack_as_one(self):
        masks = [np.ones((40, 20), bool), np.ones((10, 30), bool)]
        pages, rects = emit.layer_pages(masks, [0, 0], clumps.PAGE_SIDE)
        expected, places = pack_pages(masks, side=clumps.PAGE_SIDE)
        self.assertEqual(rects, places)
        np.testing.assert_array_equal(pages, expected)


class Copies(unittest.TestCase):
    def test_an_unseen_copy_takes_the_cards_of_the_others(self):
        weights = {4: np.array([1.0, 0]), 5: np.zeros(2), 6: np.array([0, 2.0])}
        self.assertEqual(clumps.with_unseen([4], weights), [4, 5])
        self.assertEqual(clumps.with_unseen([], weights), [])


class Planes(unittest.TestCase):
    def fewest(self, overlaps):
        reports = {upright: dict(silhouette=overlap, ring_iou=None) for upright, overlap in overlaps.items()}
        shape, _ = clumps.fewest_planes(lambda upright: (upright, reports[upright]))
        return shape

    def test_another_plane_must_improve_the_outline(self):
        self.assertEqual(self.fewest({2: 0.70, 3: 0.705, 4: 0.90}), 2)
        self.assertEqual(self.fewest({2: 0.60, 3: 0.68, 4: 0.75}), 4)


if __name__ == "__main__":
    unittest.main()
"""Which loose solid pieces become clump cards, and how a clump's masks, colours and planes are chosen."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards import clumps, decide, emit  # noqa: E402
from r3d.cards.pages import pack_pages  # noqa: E402
from r3d.views import probes  # noqa: E402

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

    def test_small_solid_pieces_are_not(self):
        p, t = leaves(200)
        corners = p[t]
        top = corners.mean(axis=1) + np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        solid = np.concatenate([p, top])
        tip = len(p) + np.arange(len(t))
        faces = np.concatenate([t[:, ::-1], *(np.column_stack([t[:, k], t[:, (k + 1) % 3], tip]) for k in range(3))])
        self.assertEqual(self.found((solid, faces, 0)), {})
        self.assertEqual(self.found((solid, faces[len(t):], 0)), {0: [0]})

    def test_few_or_large_pieces_are_not(self):
        self.assertEqual(self.found((*leaves(31), 0)), {})
        self.assertEqual(self.found((*leaves(200, size=6.0), 0)), {})

    def test_cut_out_leaves_are_a_clump_and_cut_out_bars_are_not(self):
        cut = SimpleNamespace(levels=[np.zeros((2, 2, 4))])
        self.assertEqual(self.found((*leaves(200), 0), textures=(cut,)), {0: [0]})
        self.assertEqual(self.found((*leaves(200, aligned=True), 0), textures=(cut,)), {})

    def test_a_named_material_is_left_to_the_other_cards(self):
        for cards in (dict(never=("m0",), always=()), dict(never=(), always=("m0",))):
            self.assertEqual(self.found((*leaves(200), 0), cards=SimpleNamespace(**cards)), {})

    def test_a_clumps_own_cut_out_leaves_are_one_too(self):
        cut = SimpleNamespace(levels=[np.zeros((2, 2, 4))])
        plant, strands, alone = leaves(200), leaves(5, seed=3), leaves(5, seed=4)
        src = source((*plant, 0), (*strands, 1), (*alone, 1), textures=(None, cut))
        src.tri_o[src.tri_o == 1] = 0
        rows = clumps.clump_rows(src, CARDS)
        self.assertEqual({m: {o: len(t) for o, t in objects.items()} for m, objects in rows.items()}, {0: {0: 200}, 1: {0: 5}})

    def test_a_clump_is_judged_by_its_outline_and_not_by_spill(self):
        report = dict(covered=1.0, spill=0.5, silhouette=0.45, ring_iou=0.4)
        self.assertFalse(decide.fit_passes(report))
        self.assertTrue(decide.fit_passes(dict(report, clump=True)))
        self.assertFalse(decide.fit_passes(dict(report, clump=True, silhouette=0.35)))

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
        cards = clumps.LayeredCards(np.zeros(2, int), np.zeros(2, int), 0.0)
        cards.queries = [(Slabs(), np.zeros(2, int))]
        card = dict(part=0, c=np.zeros(3), n=np.array([0, 0, 1.0]), a=np.array([1.0, 0, 0]), b=np.array([0, 1.0, 0]),
                    lo=np.array([-1.0, -1]), hi=np.array([1.0, 1]), depth=(-5.0, 5.0))
        (quad, mask, *_), = cards.bake(card)
        at, spots = quad["lit_at"]
        self.assertTrue(mask.all())
        self.assertLessEqual(len(at), clumps.LIT_TEXELS)
        for view, height in zip(spots, (1.0, -1.0)):
            np.testing.assert_allclose(view[:, 0, 2], height)
            np.testing.assert_allclose(view[:, 1], np.tile([0, 0, height], (len(at), 1)))
            np.testing.assert_allclose(view[:, 0, :2], 2 * at - 1, atol=2 / clumps.MASK_TEXELS)


    def test_a_texel_is_never_finer_than_the_one_asked_for(self):
        cards = clumps.LayeredCards(np.zeros(2, int), np.zeros(2, int), 0.25)
        cards.queries = [(Slabs(), np.zeros(2, int))]
        card = dict(part=0, c=np.zeros(3), n=np.array([0, 0, 1.0]), a=np.array([1.0, 0, 0]), b=np.array([0, 1.0, 0]),
                    lo=np.array([-1.0, -1]), hi=np.array([1.0, 1]), depth=(-5.0, 5.0))
        (_, mask, *_), = cards.bake(card)
        self.assertEqual(mask.shape, (8, 8))


class Parts(unittest.TestCase):
    """Which connected parts of a quad stay, a texel seeing background from `missing` of the eyes that see it."""

    def kept(self, missing):
        mask = missing >= 0
        card = dict(c=np.zeros(3), a=np.array([1.0, 0, 0]), b=np.array([0, 1.0, 0]), lo=np.zeros(2),
                    hi=np.array(mask.shape[::-1], float))

        def support(points):
            x, y = points[:, :2].astype(int).T
            return np.ones(len(points)), missing[y, x]

        emit.filter_parts(card, mask, support)
        return mask

    def test_a_leaf_alone_in_the_open_goes_and_the_crowns_ragged_edge_stays(self):
        missing = np.full((8, 12), -1.0)
        missing[:, :6], missing[:, 5] = 0.1, 1.0
        missing[2:5, 8:11] = 0.9
        kept = self.kept(missing)
        self.assertTrue(kept[:, :6].all())
        self.assertFalse(kept[:, 6:].any())

    def test_a_leaf_that_covers_leaves_for_some_eyes_stays(self):
        missing = np.full((8, 12), -1.0)
        missing[2:5, 8:11] = 0.6
        self.assertEqual(self.kept(missing).sum(), 9)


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


class Sets(unittest.TestCase):
    def test_a_clump_is_split_until_no_set_is_longer_than_a_mask(self):
        p, t = leaves(400, spread=100.0)
        src = source((p * [2, 1, 1], t, 0))
        self.assertEqual(set(clumps.sets(src, 210.0)[0]), {0})
        part, lengths = clumps.sets(src, 60.0)
        self.assertEqual(len(lengths), part.max())
        middles = src.p[src.tri_v].mean(axis=1)
        for k in range(part.max() + 1):
            self.assertLessEqual(np.ptp(middles[part == k], axis=0).max(), 60.0)
        self.assertLessEqual(part.max() + 1, 32)
        self.assertGreater(np.bincount(part).min(), 400 / 64)

    def test_each_coarser_split_joins_whole_sets_down_to_one(self):
        p, t = leaves(400, spread=100.0)
        src = source((p * [2, 1, 1], t, 0))
        splits = list(clumps.coarser_sets(src, 60.0))
        np.testing.assert_array_equal(splits[0], clumps.sets(src, 60.0)[0])
        counts = [part.max() + 1 for part in splits]
        self.assertEqual(counts[-1], 1)
        for fine, coarse in zip(splits, splits[1:]):
            self.assertEqual(coarse.max() + 1, (fine.max() + 1) // 2)
            for k in range(fine.max() + 1):
                self.assertEqual(len(set(coarse[fine == k])), 1)

    def test_a_clump_that_is_one_set_has_one_split(self):
        self.assertEqual(len(list(clumps.coarser_sets(source((*leaves(100), 0)), 100.0))), 1)
    def test_each_set_has_its_own_planes(self):
        p, t = leaves(200)
        part = np.repeat([0, 1], 200)
        points = np.concatenate([p, p + [50, 0, 0]])
        cards = clumps.LayeredCards(np.zeros(400, int), part, 0.0).planes(points, np.ones(len(points)), points)
        self.assertEqual([card["part"] for card in cards], [0] * 3 + [1] * 3)
        for card in cards:
            self.assertLess((card["hi"] - card["lo"]).max(), 20)


class Alike(unittest.TestCase):
    """Which of a clump's splits is kept, from the finest on, by the outline score of its cards."""

    def kept(self, *scores, copies=None):
        """The index of the split kept, and how many were tried."""
        tried = []

        def fit(index):
            tried.append(index)
            report = dict(silhouette=scores[index], ring_iou=None, covered=1.0, index=index,
                          objects_kept=range(copies[index] if copies else 1))
            return {}, report

        _, report = clumps.coarsest_alike(range(len(scores)), fit, lambda shape, report: report["silhouette"] >= 0.4)
        return report["index"], len(tried)

    def test_the_coarsest_that_looks_about_the_same_is_kept(self):
        self.assertEqual(self.kept(0.60, 0.59, 0.58), (2, 3))

    def test_the_first_that_looks_worse_ends_the_search(self):
        self.assertEqual(self.kept(0.60, 0.59, 0.50, 0.60), (1, 3))

    def test_small_losses_do_not_add_up(self):
        self.assertEqual(self.kept(0.60, 0.58, 0.56, 0.54), (1, 3))
        self.assertEqual(self.kept(0.55, 0.60, 0.55), (1, 3))

    def test_one_that_fails_a_limit_is_not_kept(self):
        self.assertEqual(self.kept(0.41, 0.39), (0, 2))

    def test_a_clump_whose_finest_split_fails_is_not_tried_again(self):
        self.assertEqual(self.kept(0.39, 0.60), (0, 1))

    def test_one_that_loses_a_copy_is_not_kept(self):
        self.assertEqual(self.kept(0.60, 0.60, copies=(3, 2)), (0, 2))

class Texel(unittest.TestCase):
    """The size of a clump's texels (emit.nearest_pixel)."""
    corners = np.array([[-300.0, 0, -400], [300.0, 0, 400]])

    def pixel(self, *places, spacing=1.0, region=None):
        copies = [SimpleNamespace(linear=np.eye(3), position=np.array(at, float)) for at in places or [(0, 0, 0)]]
        return emit.nearest_pixel(self.corners, copies, dict(spacing=spacing) | ({} if region is None else dict(region=region)))

    def test_it_does_not_change_with_the_size_of_the_scene(self):
        small, large = ([[-side] * 3, [side] * 3] for side in (600.0, 60000.0))
        self.assertEqual(self.pixel(region=small), self.pixel(region=large))
        self.assertEqual(self.pixel(region=large), self.pixel())

    def test_it_grows_with_how_far_off_the_nearest_camera_stays(self):
        near = self.pixel()
        self.assertAlmostEqual(self.pixel(spacing=1000.0), 2 * near)
        beyond = [[2000.0, -100, -100], [9000.0, 100, 100]]
        self.assertAlmostEqual(self.pixel(region=beyond), 4 * near)
        self.assertAlmostEqual(self.pixel((0, 0, 0), (1000, 0, 0), region=beyond), 2 * near)


class Eyes(unittest.TestCase):
    """How far the first ring of eyes stands from a group (probes.first_ring)."""

    def test_a_small_object_is_judged_from_two_diagonals(self):
        region = [[-100.0, 0, -100], [100.0, 20, 100]]
        self.assertEqual(probes.first_ring(np.zeros((1, 3)), 3.0, 1.0, region), 6.0)
        self.assertEqual(probes.first_ring(np.zeros((1, 3)), 300.0, 1.0, None), 600.0)

    def test_the_rings_of_a_large_one_stay_inside_the_region(self):
        region = [[-30.0, 0, -40], [30.0, 0, 40]]
        first = probes.first_ring(np.zeros((1, 3)), 100.0, 1.0, region)
        self.assertEqual(first * 2 ** (probes.EYE_OCTAVES - 1), 50.0)


if __name__ == "__main__":
    unittest.main()
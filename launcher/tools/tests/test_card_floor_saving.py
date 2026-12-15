"""Drawn floor triangles a card frees from the geometry it replaces."""

import contextlib
import io
import math
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.cards import decide, emit
from r3d.cards.floor_saving import floor_saving, settle_cards
from r3d.geometry import compact
from r3d.objects.allocate import (FLOOR_BUDGET_SHARE, FLOOR_SHARE, FLOOR_SHARES, MAX_FLOOR_SHARE,
                                  Piece, SharedError, allocate, drawn_floor, piece_count)
from test_r3d_detail import sphere

PLATE_CELLS = 16
# A card is one quad.
CARD_TRIANGLES = 2
COPIES = 3
CROSSED_TRIANGLES = 2 * len(emit.QUAD_TRIANGLES)


def plate(cells=PLATE_CELLS):
    """A flat square grid of 2 * cells**2 triangles: dense in source, a few triangles at its floor."""
    side = np.linspace(0.0, 1.0, cells + 1)
    x, z = np.meshgrid(side, side, indexing="ij")
    positions = np.stack((x, np.zeros_like(x), z), axis=-1).reshape(-1, 3)
    index = lambda i, j: i * (cells + 1) + j
    triangles = []
    for i in range(cells):
        for j in range(cells):
            a, b, c, d = index(i, j), index(i + 1, j), index(i + 1, j + 1), index(i, j + 1)
            triangles += [[a, b, c], [a, c, d]]
    return positions, np.array(triangles)


def split(positions, triangles, carded, copies=1):
    whole = Piece("whole", positions, triangles, copies)
    rest = Piece("rest", positions, triangles[~carded], copies) if not carded.all() else None
    return whole, rest


class CardPriceTest(unittest.TestCase):
    def select(self, positions, triangles, materials=None, *, omit=(), fidelity=None):
        names = ['sheet'] if materials is None else ['centre', 'rim']
        owners = np.zeros(len(triangles), int)
        source = SimpleNamespace(p=positions, tri_v=triangles, tri_o=owners, names=names, object_names=['panel'],
                                 textures=[None] * len(names), tri_m=owners if materials is None else materials)
        settings = SimpleNamespace(cards=SimpleNamespace(never=omit, always=[name for name in names if name not in omit]))

        def make(group):
            name = names[group.material]
            shape = dict(tris=np.tile(emit.QUAD_TRIANGLES, (2, 1)), rule=dict(match=dict(material=name)))
            return shape, dict(group=name, covered=1., spill=0., silhouette=1., objects_kept=[0],
                               triangles=len(shape['tris']))

        with contextlib.redirect_stderr(io.StringIO()) as capture:
            accepted, reports = decide.carded(source, settings, {}, make, units=[], fidelity=fidelity)
        return [r['group'] for _, _, r in accepted], reports, capture.getvalue()

    def test_fidelity_prices_a_loss_at_the_measured_rate_and_rejects_an_exact_tie(self):
        p, t = sphere()
        low, high = 1., 2.
        extra = 2
        for card, geometry, rate, expected in ((high, low, 0., []), (low, high, 0., ['sheet']),
                                               (high, low, low, ['sheet']), (high, low, low / extra, [])):
            with self.subTest(card=card, geometry=geometry, rate=rate):
                def score(accepted, rows, keep):
                    return rate, {0: (CROSSED_TRIANGLES + extra, card, geometry)}

                kept, reports, log = self.select(p, t, fidelity=score)
                self.assertEqual(kept, expected)
                self.assertIn(f'D {card:.3f}/{geometry:.3f}', log)
                self.assertEqual(reports['sheet']['accepted'], bool(expected))

    def test_more_expensive_card_can_buy_a_larger_distortion_reduction(self):
        rate = 1.
        score = Mock(return_value=(rate, {0: (CARD_TRIANGLES, 0., rate * CROSSED_TRIANGLES)}))
        kept, _, log = self.select(*plate(1), fidelity=score)
        self.assertEqual(kept, ['sheet'])
        self.assertIn(f'N {CROSSED_TRIANGLES}/{CARD_TRIANGLES}', log)

    def test_rate_divides_by_drawn_change_not_budget_step(self):
        from r3d.cards.fidelity import marginal_rate

        low, high = (100, 40.), (104, 30.)
        self.assertEqual(marginal_rate(low, high), 2.5)
        self.assertEqual(marginal_rate(low, low), 0.)

    def test_non_improving_rate_logs_zero(self):
        from r3d.cards.fidelity import marginal_rate

        for error in (1., 2.):
            with self.subTest(error=error), contextlib.redirect_stderr(io.StringIO()) as capture:
                self.assertEqual(marginal_rate((1, 1.), (2, error)), 0.)
                self.assertIn('lambda', capture.getvalue())

    def test_extra_budget_keeps_the_base_floor_even_when_finer_floors_fit(self):
        from r3d import mesh_import
        from r3d.cards.fidelity import RATE_STEP_SHARE, marginal_rate
        from r3d.source import selection

        p, t = sphere()
        piece = Piece('sphere', p, t, 1)
        limit = math.ceil(drawn_floor(piece, FLOOR_SHARE) / FLOOR_BUDGET_SHARE) - 1
        step = math.ceil(limit * RATE_STEP_SHARE)
        base = allocate([piece], limit, limit)
        self.assertLess(allocate([piece], limit + step, limit + step).floor_share, base.floor_share)
        src = SimpleNamespace(p=p, tri_v=t, tri_o=np.zeros(len(t), int), textures=[None])
        variant = SimpleNamespace(triangles=limit, ceiling=limit)
        job = SimpleNamespace(settings=SimpleNamespace(cards=True, simplify=True, alpha_keep=None),
                              renderer=SimpleNamespace(variant=variant))

        def solve(job, *args, measure, floor_share=None):
            v = job.renderer.variant
            result = allocate([piece], v.triangles, v.ceiling, floor_share=floor_share)
            # Fill the residual budget to isolate the share change from flat steps on the sphere's curve.
            return SimpleNamespace(mesh_report=dict(floor_share=result.floor_share, scene_total=v.triangles))

        def price(*args, allocations, returned, **kwargs):
            low, high = [a.mesh_report for a in allocations([], returned, step, [])]
            self.assertGreater(high['scene_total'], low['scene_total'])
            # A change in the floor adds distortion unrelated to the extra triangles.
            penalty = step if high['floor_share'] != low['floor_share'] else 0
            samples = (low['scene_total'], 1.), (high['scene_total'], penalty)
            self.assertGreater(marginal_rate(*samples), 0.)
            self.assertEqual(high['floor_share'], base.floor_share)
            return [], {}

        with patch.object(emit, 'card_rules', return_value=(src, np.ones(len(t), bool), {})), \
                patch.object(decide, 'source_units', return_value=[]), patch.object(emit, 'carded', price), \
                patch.object(selection, 'rest_geometry'), patch.object(mesh_import, 'allocated_geometry', solve):
            selection.select_source(job, None, src, None, carve=False)

    def priced_choice(self, costs, seen, *, minimum=1, rates=None):
        from r3d.cards import fidelity

        views = SimpleNamespace(held_out=[None], face_lens=None)
        p, t = plate(1)
        src = SimpleNamespace(p=p, tri_v=t)
        scores = np.array([[saving] for saving, _, _ in costs])

        def allocations(selected, returned, step, held):
            share = FLOOR_SHARES[len(seen)] if rates else FLOOR_SHARE
            seen.append(len(selected))
            if len(selected) < minimum:
                allocate([], 0, 0, fixed=(len(held), len(held)))
            for extra in (0, step):
                yield SimpleNamespace(mesh_report=dict(floor_share=share, scene_total=len(selected) + extra))

        def price(accepted, rows, keep):
            return fidelity.score_groups(src, accepted, rows, keep, None, None, None, CROSSED_TRIANGLES, allocations)

        with patch.object(fidelity, 'probe_views', return_value=views), patch.object(fidelity, 'probe_face'), \
                patch.object(fidelity, 'probe_source', return_value=[None]), \
                patch.object(fidelity, 'group_savings', return_value=(scores, None)), \
                patch.object(fidelity, 'geometry_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'compare_group', side_effect=[pair[1:] for pair in costs] * len(FLOOR_SHARES)), \
                patch.object(fidelity, 'card_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'distortion', side_effect=lambda refs, arms: [next(errors)]):
            errors = iter(value for rate in rates or [1.] * len(FLOOR_SHARES) for value in (rate, 0.))
            return self.select(p, t, np.arange(len(t)) if len(costs) > 1 else None, fidelity=price)

    def test_infeasible_geometry_raises_price_and_keeps_a_feasible_choice(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        kept, reports, log = self.priced_choice([(saving, 2., 0.), (saving, 4., 0.)], seen)
        self.assertEqual(seen, [2, 0, 1])
        self.assertEqual(kept, ['centre'])
        self.assertGreater(reports['centre']['rate'], 2.)
        self.assertIn('infeasible', log)

    def test_all_cards_remain_available_when_no_price_can_choose_them(self):
        kept, _, _ = self.priced_choice([(CARD_TRIANGLES, 1., 0.)], [])
        self.assertEqual(kept, ['sheet'])

    def test_infeasible_retry_reuses_all_cards(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        kept, _, _ = self.priced_choice([(saving, 2., 0.), (saving, 4., 0.)], seen, minimum=2)
        self.assertEqual(seen, [2, 0, 1])
        self.assertEqual(kept, ['centre', 'rim'])

    def test_changing_rate_and_share_bound_the_number_of_pairs(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        self.priced_choice([(saving, 2., 0.), (saving, 4., 0.)], seen, minimum=0, rates=[1., 3., 1., 3., 1.])
        self.assertLessEqual(len(seen), 3)

    def test_scoring_settles_the_group_and_measures_the_rate_with_its_returned_floor(self):
        from r3d.cards import fidelity

        p, t = sphere()
        src = SimpleNamespace(p=p, tri_v=t, tri_o=np.zeros(len(t), int), object_names=['sphere'])
        views = SimpleNamespace(held_out=[None], face_lens=None)
        rows = [np.arange(len(t))]
        group = SimpleNamespace(copies=[None], unit=None)
        target = MAX_FLOOR_SHARE
        cost = floor_saving(Piece('sphere', p, t, 1), None, target)
        accepted = [(group, dict(tris=t[:cost], rule={}), dict(drawn=cost))]
        seen = []

        def allocations(selected, returned, step, held=()):
            seen.append((len(selected), int(returned.sum()), len(held)))
            for extra in (0, step):
                yield SimpleNamespace(mesh_report=dict(floor_share=target, scene_total=cost + extra))

        errors = [[CROSSED_TRIANGLES], [0.], [CARD_TRIANGLES], [0.]]
        with patch.object(fidelity, 'probe_views', return_value=views), patch.object(fidelity, 'probe_face'), \
                patch.object(fidelity, 'probe_source', return_value=[None]), \
                patch.object(fidelity, 'geometry_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'compare_group', return_value=(0., 0.)), \
                patch.object(fidelity, 'card_arm', return_value=(SimpleNamespace(tris=src.tri_v), None)), \
                patch.object(fidelity, 'distortion', side_effect=errors):
            rate, scores = fidelity.score_groups(src, accepted, rows, np.ones(1, bool),
                                                 SimpleNamespace(alpha_keep=None), None, None, CARD_TRIANGLES,
                                                 allocations)
        self.assertEqual(seen, [(1, 0, 0), (0, len(t), 1)])
        self.assertEqual(scores[0][0], cost)
        self.assertEqual(rate, CARD_TRIANGLES)

    def test_dense_plate_returns_to_geometry_at_break_even(self):
        kept, reports, _ = self.select(*plate())
        self.assertEqual(kept, [])
        report = reports['sheet']
        self.assertFalse(report['accepted'])
        self.assertIsNone(report['match'])
        self.assertEqual((report['drawn'], report['triangles'], report['copies']), (0, 0, 0))

    def test_curved_surface_keeps_the_card_and_logs_both_shares(self):
        p, t = sphere()
        kept, _, log = self.select(p, t)
        self.assertEqual(kept, ['sheet'])
        whole = Piece('sheet', p, t, 1)
        coarse, fine = (floor_saving(whole, None, share) for share in (MAX_FLOOR_SHARE, FLOOR_SHARE))
        self.assertGreater(coarse, CROSSED_TRIANGLES)
        self.assertNotEqual(coarse, fine)
        self.assertIn(f'cards: group sheet material sheet objects 1 drawn {CROSSED_TRIANGLES} saves {coarse} '
                      f'(at {FLOOR_SHARE}: {fine}) -> card', log)

    def test_rim_only_fails_after_the_centre_returns(self):
        p, t = plate()
        x, _, z = p[t].mean(axis=1).T
        centre = (abs(x - .5) < .25) & (abs(z - .5) < .25)
        rim = Piece('rim', *compact(p, t[~centre]), 1)
        self.assertGreater(floor_saving(rim, None, MAX_FLOOR_SHARE), CROSSED_TRIANGLES)
        kept, _, log = self.select(p, t, (~centre).astype(int))
        self.assertEqual(kept, [])
        lines = [line for line in log.splitlines() if line.startswith('cards: group ')]
        self.assertEqual([line.split()[2] for line in lines], ['rim', 'centre'])
        self.assertTrue(all(line.endswith(' -> geometry') for line in lines))

    def test_partial_sphere_frees_enough_only_at_the_finer_share(self):
        p, t = sphere()
        lower = p[t].mean(axis=1)[:, 1] < 0
        whole = Piece('sphere', p, t, 1)
        rest = Piece('lower', *compact(p, t[lower]), 1)
        self.assertGreater(floor_saving(whole, rest, FLOOR_SHARE), CROSSED_TRIANGLES)
        self.assertLessEqual(floor_saving(whole, rest, MAX_FLOOR_SHARE), CROSSED_TRIANGLES)
        kept, _, _ = self.select(p, t, lower.astype(int), omit=['rim'])
        self.assertEqual(kept, [])


class FloorSavingTest(unittest.TestCase):
    def test_card_breaking_even_at_the_settled_share_stays_in_geometry(self):
        positions, triangles = sphere()
        whole, rest = split(positions, triangles, positions[triangles].mean(axis=1)[:, 1] > 0.0)
        target = FLOOR_SHARES[1]
        cost = floor_saving(whole, rest, target)
        self.assertGreater(cost, 0)
        limit = math.ceil(drawn_floor(whole, target) / FLOOR_BUDGET_SHARE)
        choices = []

        def choose(share):
            pays = floor_saving(whole, rest, share) > cost
            choices.append((share, pays))
            return pays

        def budget(pays):
            fixed = cost if pays else 0
            return allocate([rest if pays else whole], limit, limit, fixed=(fixed, fixed))

        pays, result = settle_cards(choose, budget)
        self.assertEqual(choices, [(FLOOR_SHARE, True), (target, False)])
        self.assertFalse(pays)
        self.assertEqual(result.floor_share, target)
        self.assertEqual(set(result.counts), {whole.name})

    def test_unchanged_share_prices_once(self):
        calls = []
        result = SharedError(0.0, {})
        self.assertEqual(settle_cards(calls.append, lambda choice: result), (None, result))
        self.assertEqual(calls, [FLOOR_SHARE])

    def test_changed_share_with_equal_choices_allocates_once(self):
        choose = Mock(side_effect=[[], []])
        result = SharedError(0.0, {}, MAX_FLOOR_SHARE)
        budget = Mock(return_value=result)

        self.assertEqual(settle_cards(choose, budget), ([], result))
        self.assertEqual(choose.call_args_list, [call(FLOOR_SHARE), call(MAX_FLOOR_SHARE)])
        budget.assert_called_once_with([])

    def test_repeated_share_keeps_the_choice_and_allocation_with_the_finest_settled_share(self):
        shares = iter((MAX_FLOOR_SHARE, FLOOR_SHARE))
        calls = []

        def choose(share):
            calls.append(share)
            return len(calls)

        choice, result = settle_cards(choose, lambda choice: SharedError(0.0, {}, next(shares)))
        self.assertEqual(calls, [FLOOR_SHARE, MAX_FLOOR_SHARE])
        self.assertEqual(choice, 2)
        self.assertEqual(result.floor_share, FLOOR_SHARE)

    def test_a_card_over_flat_dense_geometry_frees_fewer_drawn_triangles_than_source_ones(self):
        positions, triangles = plate()
        carded = positions[triangles].mean(axis=1)[:, 0] < 0.5
        whole, rest = split(positions, triangles, carded)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        self.assertGreater(np.count_nonzero(carded), 100 * CARD_TRIANGLES)
        self.assertLessEqual(saving, CARD_TRIANGLES)

    def test_replacing_all_of_a_piece_frees_its_floor_once_per_copy(self):
        positions, triangles = sphere()
        whole, rest = split(positions, triangles, np.ones(len(triangles), dtype=bool), COPIES)
        self.assertIsNone(rest)
        saving = floor_saving(whole, rest, FLOOR_SHARE)
        self.assertEqual(saving, COPIES * piece_count(whole, math.inf, FLOOR_SHARE))
        self.assertGreater(saving, 0)

    def test_replacing_part_of_a_curved_piece_frees_the_floor_difference_at_the_allocation_share(self):
        # One copy: a repeated sphere keeps its relief and reaches the same floor at both shares.
        positions, triangles = sphere()
        carded = positions[triangles].mean(axis=1)[:, 1] > 0.0
        whole, rest = split(positions, triangles, carded)
        floors = {share: piece_count(Piece("w", positions, triangles, 1), math.inf, share)
                  for share in (FLOOR_SHARE, MAX_FLOOR_SHARE)}
        self.assertNotEqual(floors[FLOOR_SHARE], floors[MAX_FLOOR_SHARE])
        for share in (FLOOR_SHARE, MAX_FLOOR_SHARE):
            with self.subTest(share=share):
                expected = floors[share] - piece_count(Piece("r", positions, triangles[~carded], 1), math.inf, share)
                saving = floor_saving(whole, rest, share)
                self.assertEqual(saving, expected)
                self.assertGreater(saving, 0)
                self.assertLess(saving, np.count_nonzero(carded))


if __name__ == "__main__":
    unittest.main()

"""Drawn floor triangles a card frees from the geometry it replaces."""

import contextlib
import io
import math
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.cards import decide, emit
from r3d.cards.floor_saving import floor_saving
from r3d.geometry import compact
from r3d.objects.allocate import (FLOOR_BUDGET_SHARE, FLOOR_SHARE, FLOOR_SHARES, MAX_FLOOR_SHARE,
                                  Piece, allocate, drawn_floor, piece_count)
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

    def test_noisy_sweep_recovers_the_slope_across_a_bad_local_step(self):
        from r3d.cards import fidelity

        budget, price = 100, 3.
        points = [(n, (2 * budget - n) * price) for n in range(70, 131, 10)]
        middle = len(points) // 2
        n, error = points[middle]
        points[middle] = (n, error + budget)
        self.assertGreater(fidelity.marginal_rate(*points[middle:middle + 2]), price)
        self.assertEqual(fidelity.sweep_rate(points, budget), price)

    def test_rate_divides_by_drawn_change_not_budget_step(self):
        from r3d.cards.fidelity import marginal_rate

        low, high = (100, 40.), (104, 30.)
        self.assertEqual(marginal_rate(low, high), 2.5)
        self.assertEqual(marginal_rate(low, low), 0.)

    def test_card_must_beat_the_rate_line(self):
        saving, drawn, rate = CROSSED_TRIANGLES, CARD_TRIANGLES, 1.
        line = rate * (saving - drawn)
        for error, wins in ((math.nextafter(line, 0.), True), (line, False),
                            (math.nextafter(line, math.inf), False)):
            with self.subTest(error=error):
                self.assertEqual(decide.card_wins(drawn, (saving, error, 0.), rate), wins)
        self.assertTrue(decide.card_wins(drawn, (saving, 0., 1.), 0.))
        self.assertFalse(decide.card_wins(drawn, (saving, 0., 0.), 0.))
        self.assertFalse(decide.card_wins(saving, (drawn, 0., 0.), rate))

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
        job = SimpleNamespace(settings=SimpleNamespace(cards=True, simplify=True, alpha_keep=None), bake=None,
                              renderer=SimpleNamespace(variant=variant))

        def solve(job, *args, measure, floor_share=None):
            v = job.renderer.variant
            result = allocate([piece], v.triangles, v.ceiling, floor_share=floor_share)
            # Fill the residual budget to isolate the share change from flat steps on the sphere's curve.
            return SimpleNamespace(mesh_report=dict(floor_share=result.floor_share, scene_total=v.triangles))

        def exercise(*args, price, returned, **kwargs):
            price([], [], [])
            return [], {}

        def price(pricing, accepted, rows, keep, allocations):
            returned = np.zeros(len(t), bool)
            low, high = [a.mesh_report for a in allocations([], returned, [0, step], [])]
            self.assertGreater(high['scene_total'], low['scene_total'])
            # A change in the floor adds distortion unrelated to the extra triangles.
            penalty = step if high['floor_share'] != low['floor_share'] else 0
            samples = (low['scene_total'], 1.), (high['scene_total'], penalty)
            self.assertGreater(marginal_rate(*samples), 0.)
            self.assertEqual(high['floor_share'], base.floor_share)
            return 0., {}, [], []

        with patch.object(emit, 'card_rules', return_value=(src, np.ones(len(t), bool), {})), \
                patch.object(decide, 'source_units', return_value=[]), patch.object(emit, 'carded', exercise), \
                patch.object(selection.fidelity, 'score_groups', price), patch.object(selection, 'probe_views'), \
                patch.object(emit, 'source_query'), patch.object(selection, 'probe_face'), \
                patch.object(selection, 'rest_geometry'), patch.object(mesh_import, 'allocated_geometry', solve):
            selection.select_source(job, None, src, None, carve=False)

    def priced_choice(self, costs, seen, *, minimum=1, rates=None, strip=False, reuse=None, priced=None, omit=()):
        from r3d.cards import fidelity

        views = SimpleNamespace(held_out=[None], face_lens=None)
        p, t = plate(1)
        src = SimpleNamespace(p=p, tri_v=t, tri_o=np.zeros(len(t), int))
        scores = np.array([[saving] for saving, _, _ in costs])

        def allocations(selected, returned, offsets, held):
            share = FLOOR_SHARES[len(seen)] if rates else FLOOR_SHARE
            seen.append(len(selected))
            if len(selected) < minimum:
                allocate([], 0, 0, fixed=(len(held), len(held)))
            for extra in offsets:
                errors.append(-extra * (rates[0] if rates else 1.))
                yield SimpleNamespace(mesh_report=dict(floor_share=share, scene_total=CROSSED_TRIANGLES + extra))

        def compare(src, group, shape, *args, variants=None):
            if priced is not None:
                priced.append(group.material)
            if variants is not None:
                return variants(None)
            return costs[group.material][1:]

        def variants(pricing, group, shape, report, rows, geometry, score, measured):
            # The larger split wins at both prices, but cannot draw within the all-card baseline.
            _, error, geometry_error = costs[group.material]
            base = dict(shape, pages=[], masks=[], shift_px=0.)
            larger = dict(base, tris=np.vstack([shape['tris'], emit.QUAD_TRIANGLES]))
            measured.extend([(len(base['tris']), math.inf, base), (len(larger['tris']), error, larger)])
            return error, geometry_error

        def price(accepted, rows, keep):
            if strip:
                accepted[-1][1]['strips'] = []
            pricing = fidelity.CardPricing(src, None, None, None, budget=CROSSED_TRIANGLES, reuse=reuse)
            return fidelity.score_groups(pricing, accepted, rows, keep, allocations)[:2]

        with patch.object(fidelity, 'probe_views', return_value=views), patch.object(fidelity, 'probe_face'), \
                patch.object(fidelity, 'probe_source', return_value=[None]), \
                patch.object(fidelity, 'group_savings', return_value=(scores, None)), \
                patch.object(fidelity, 'geometry_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'compare_group', compare), patch('r3d.cards.strip.price_strips', variants), \
                patch.object(fidelity, 'card_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'distortion', side_effect=lambda refs, arms: [errors.pop(0)]):
            errors = []
            return self.select(p, t, np.arange(len(t)) if len(costs) > 1 else None, fidelity=price, omit=omit)

    def test_window_reuses_scores_until_another_claim_on_the_owner_changes(self):
        saving = CROSSED_TRIANGLES + 1
        costs = [(saving, 0., 1.), (saving, 2., 0.)]
        reuse, priced, seen = {}, [], []

        def run(omit=()):
            return self.priced_choice(costs, seen, minimum=0, reuse=reuse, priced=priced, omit=omit)[0]

        self.assertEqual(run(), ['centre'])
        self.assertEqual(run(('rim',)), ['centre'])
        self.assertEqual(run(), ['centre'])
        self.assertEqual(priced, [0, 1, 0])
        self.assertEqual(seen, [2, 1, 1, 1])

    def test_window_rechecks_even_an_all_card_choice_without_a_sweep(self):
        reuse, seen, priced = {}, [], []
        for _ in range(2):
            kept, _, _ = self.priced_choice([(CROSSED_TRIANGLES + 1, 0., 1.)], seen, reuse=reuse, priced=priced)
            self.assertEqual(kept, ['sheet'])
        self.assertEqual(seen, [1, 1])
        self.assertEqual(priced, [0])

    def test_window_infeasible_reuse_restarts_the_sweep(self):
        saving = CROSSED_TRIANGLES + 1
        costs = [(saving, 2., 0.), (saving, 4., 0.)]
        reuse, seen = {}, []
        self.assertEqual(self.priced_choice(costs, seen, minimum=0, reuse=reuse, strip=True)[0], [])
        kept, _, log = self.priced_choice(costs, seen, minimum=1, reuse=reuse, strip=True)
        self.assertEqual(kept, ['centre'])
        self.assertIn('sweep', log)
        self.assertEqual(seen, [2, 0, 0, 2, 0, 1])

    def test_infeasible_geometry_raises_price_and_keeps_a_feasible_choice(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        kept, reports, log = self.priced_choice([(saving, 2., 0.), (saving, 4., 0.)], seen)
        self.assertEqual(seen, [2, 0, 1])
        self.assertEqual(kept, ['centre'])
        for report in reports.values():
            self.assertNotIn('budget_fallback', report)
        self.assertGreater(reports['centre']['rate'], 2.)
        self.assertIn('infeasible', log)

    def test_all_cards_remain_available_when_no_price_can_choose_them(self):
        kept, _, _ = self.priced_choice([(CARD_TRIANGLES, 1., 0.)], [])
        self.assertEqual(kept, ['sheet'])

    def test_infeasible_retry_reuses_all_cards(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        costs = [(saving, 2., 0.), (saving + CARD_TRIANGLES, 4., 0.)]
        kept, reports, _ = self.priced_choice(costs, seen, minimum=2, strip=True)
        self.assertEqual(seen, [2, 0, 1])
        self.assertEqual(kept, ['centre', 'rim'])
        for report in reports.values():
            self.assertTrue(report['budget_fallback'])
            self.assertTrue(report['accepted'])
            self.assertGreater(report['drawn'], 0)
            self.assertLessEqual(report['drawn'], CROSSED_TRIANGLES)

    def test_choice_does_not_repeat_the_sweep(self):
        seen = []
        saving = CROSSED_TRIANGLES + 1
        self.priced_choice([(saving, 2., 0.), (saving, 4., 0.)], seen, minimum=0, rates=[1., 3., 1., 3., 1.])
        self.assertEqual(seen, [2, 0])

    def sphere_scored(self, events=None):
        """Score one sphere card group under a linear sweep; `events` records allocations, prices and progress."""
        from r3d.cards import fidelity

        p, t = sphere()
        src = SimpleNamespace(p=p, tri_v=t, tri_o=np.zeros(len(t), int), object_names=['sphere'])
        views = SimpleNamespace(held_out=[None], face_lens=None)
        rows = [np.arange(len(t))]
        group = SimpleNamespace(copies=[None], unit=None)
        target = MAX_FLOOR_SHARE
        cost = floor_saving(Piece('sphere', p, t, 1), None, target)
        accepted = [(group, dict(tris=t[:cost], rule={}), dict(drawn=cost))]
        events = [] if events is None else events
        seen = []

        def allocations(selected, returned, offsets, held=()):
            seen.append((len(selected), int(returned.sum()), len(held)))
            for extra in offsets:
                errors.append([-extra * CROSSED_TRIANGLES])
                events.append('allocation')
                yield SimpleNamespace(mesh_report=dict(floor_share=target, scene_total=cost + extra))

        def compare(*_):
            events.append('priced')
            return 0., 0.

        errors = []
        with patch.object(fidelity, 'probe_views', return_value=views), patch.object(fidelity, 'probe_face'), \
                patch.object(fidelity, 'probe_source', return_value=[None]), \
                patch.object(fidelity, 'geometry_arm', return_value=(SimpleNamespace(tris=t), None)), \
                patch.object(fidelity, 'compare_group', side_effect=compare), \
                patch.object(fidelity, 'card_arm', return_value=(SimpleNamespace(tris=src.tri_v), None)), \
                patch.object(fidelity, 'distortion', side_effect=errors), \
                patch.object(fidelity, 'progressed', side_effect=lambda: events.append('progress')):
            pricing = fidelity.CardPricing(src, SimpleNamespace(alpha_keep=None), None, None, budget=CARD_TRIANGLES)
            rate, scores, _, _ = fidelity.score_groups(pricing, accepted, rows, np.ones(1, bool), allocations)
        return rate, scores, seen, len(t), cost

    def test_scoring_uses_the_all_card_rate_and_checks_the_returned_floor(self):
        rate, scores, seen, triangles, cost = self.sphere_scored()
        self.assertEqual(seen, [(1, 0, 0), (0, triangles, 1)])
        self.assertEqual(scores[0][0], cost)
        self.assertEqual(rate, CROSSED_TRIANGLES)

    def test_each_sweep_allocation_and_priced_group_is_stage_progress(self):
        # A bake stage's guard stops a stage that reports nothing for hours, and a fitted scene's sweep runs that long.
        events = []
        self.sphere_scored(events)
        sweep, rest = events[:-3], events[-3:]
        self.assertGreater(len(sweep), 2)
        self.assertEqual(sweep, ['allocation', 'progress'] * (len(sweep) // 2))
        self.assertEqual(rest, ['priced', 'progress', 'allocation'])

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
    def test_cached_neighbour_stays_reserved_without_measuring_its_floor(self):
        from r3d.cards import floor_saving as floors

        p, t = plate()
        x, _, z = p[t].mean(axis=1).T
        centre = (abs(x - .5) < .25) & (abs(z - .5) < .25)
        src = SimpleNamespace(p=p, tri_v=t, tri_o=np.zeros(len(t), int), object_names=['plate'])
        rows = [np.flatnonzero(centre), np.flatnonzero(~centre)]
        shares = (MAX_FLOOR_SHARE,)
        full, _ = floors.group_savings(src, rows, shares=shares)
        returned, _ = floors.group_savings(src, rows[1:], shares=shares)
        self.assertNotEqual(full[1, 0], returned[0, 0])
        with patch.object(floors, 'floor_saving', wraps=floor_saving) as measure:
            partial, _ = floors.group_savings(src, rows, shares=shares, targets={1})
        self.assertEqual(partial[1, 0], full[1, 0])
        self.assertEqual(measure.call_count, 1)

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

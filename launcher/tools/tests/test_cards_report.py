"""Cards reports from the import geometry and their generated Markdown tables."""

import csv
import unittest
import tempfile
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from r3d.cards import CARD_EPSILON, CARD_SILHOUETTE_MIN, cards_report, decide
from r3d.import_settings import albedo_jobs, load_import_settings
from r3d.light import drop_masked
from r3d.mesh_source import load_source
from tests.test_cards import profitable_cards, SEEDS, SIDE, leaf_import, quads, card_settings
from tests.r3d_env import needs_llvm  # noqa: E402


def report_job(root):
    p, t = quads()
    settings_path = leaf_import(root, p, t)
    settings_path.write_text(settings_path.read_text().replace('name = "mesh"\n', ''))
    with settings_path.open('a') as stream:
        stream.write(f'simplify = {{ dense_edge = {SIDE}, seal_seams = false, colour_deviation = 1.0 }}\n'
                     f'[[variants]]\nname = "mesh"\ntriangles = {len(t)}\nceiling = {len(t)}\n')
    job = albedo_jobs(card_settings(settings_path))[0]
    job.object = SimpleNamespace(name='fitted_full', components={'mesh_renderer': None})
    job.bake = object()
    return job


class CardsReportTests(unittest.TestCase):
    @profitable_cards
    def test_material_report_weights_coverage_and_scales_cost_by_prototypes(self):
        import numpy as np
        from r3d.cards import CARD_COVERED_MIN, emit
        from r3d.objects.instances import Instance

        copies = tuple(Instance(str(i), np.eye(3), np.zeros(3), i == 2, 0.) for i in range(3))
        groups = [decide.CardGroup(0, None, copies, np.array([0])),
                  decide.CardGroup(0, None, copies[:1], np.array([1]))]
        faces = len(emit.QUAD_TRIANGLES)
        shape = dict(tris=emit.QUAD_TRIANGLES, labels=np.zeros(faces, int), rule=dict(match=dict(material='leaf')))
        reports = iter([
            dict(covered=CARD_COVERED_MIN, covered_area=.25, seen_area=4., opaque_area=2., epsilon=CARD_EPSILON,
                 silhouette=CARD_SILHOUETTE_MIN, spill=0., objects_kept=[0, 1, 2],
                 triangles=faces, pages=1, texture_bytes=16),
            dict(covered=1., covered_area=1., seen_area=1., opaque_area=2., epsilon=2 * CARD_EPSILON, silhouette=1.,
                 spill=0., objects_kept=[0], triangles=faces, pages=2, texture_bytes=32),
        ])
        with patch.object(decide, 'candidates', return_value=groups), \
                patch.object(decide.clumps, 'groups', return_value=[]):
            _, by_material = decide.carded(SimpleNamespace(names=['leaf'], tri_m=np.zeros(2, int), tri_v=np.zeros((2, 3), int)),
                                            SimpleNamespace(cards=None, alpha_keep=None), {},
                                            lambda _: (shape, next(reports)), units=[])
        report = by_material['leaf']
        self.assertAlmostEqual(report['covered'], (4 * CARD_COVERED_MIN + 1) / 5)
        self.assertAlmostEqual(report['covered_area'], (6 * .25 + 2) / 8)
        self.assertAlmostEqual(report['silhouette'], (6 * CARD_SILHOUETTE_MIN + 2) / 8)
        self.assertEqual(report['epsilon'], 2 * CARD_EPSILON)
        fit, crossed = report['groups']
        crossed = dict(crossed, epsilon=None, kind='crossed')
        self.assertEqual(decide.material_report([fit, crossed])['epsilon'], CARD_EPSILON)
        self.assertIsNone(decide.material_report([crossed, crossed])['epsilon'])
        self.assertEqual((report['pages'], report['texture_bytes']), (4, 64))
        self.assertEqual((report['triangles'], report['drawn'], report['copies']), (3 * faces, 4 * faces, 4))

    @needs_llvm
    def test_cards_report_csv_fields_and_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            job = report_job(tmp_path)
            data = tmp_path / 'docs/render/offline/data'
            data.mkdir(parents=True)
            scene = tmp_path / 'leaves.scene.toml'
            src = load_source(job.settings)
            _, _, materials, _ = drop_masked(src.p, src.uv, src.tri_v, src.tri_t, src.tri_m,
                                              src.textures, job.settings.alpha_keep)
            for seed in SEEDS:
                job.settings.seed = seed
                with patch.object(cards_report, 'REPO', tmp_path), patch.object(cards_report, 'load_scene',
                                  return_value=SimpleNamespace(renderers=[job], camera=None)):
                    assert cards_report.main([str(scene), '--object', job.object.name, '--docs']) == 0
                with (data / 'leaves-fitted-full-cards.csv').open(newline='') as stream:
                    reader = csv.DictReader(stream)
                    assert reader.fieldnames == ['material', 'see_through', 'covered', 'covered_area', 'silhouette', 'epsilon',
                                                 'copies', 'drawn', 'accepted',
                                                 'replaced', 'cards',
                                                 'pages', 'texture_bytes', 'triangles', 'ceiling', 'budget', 'scene_total',
                                                 'group', 'kind', 'ring_iou', 'held_out_iou', 'card_count',
                                                 'spill', 'objects_kept', 'objects_rest']
                    leaf, total = list(reader)
                assert leaf['material'] == leaf['group'] == 'leaf'
                assert leaf['kind'] == 'fit'
                assert int(leaf['card_count']) > 0
                assert float(leaf['epsilon']) == CARD_EPSILON
                assert float(leaf['silhouette']) >= CARD_SILHOUETTE_MIN
                assert leaf['accepted'] == str(True)
                assert int(leaf['objects_kept']) == 1
                assert int(leaf['cards']) > 0
                assert leaf['copies'] == '1'
                assert leaf['drawn'] == leaf['cards']
                assert int(leaf['replaced']) == sum(materials == src.names.index('leaf'))
                assert total['material'] == ''
                assert int(total['scene_total']) > int(leaf['cards'])
                assert job.bake is not None

    @needs_llvm
    def test_cards_report_table(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            job = report_job(tmp_path)
            rows = cards_report.rows_for(job, None)
            rows[0]['material'] = 'leaf|branch'
            rows[0]['see_through'] = 'always'
            data, output = tmp_path / 'cards.csv', tmp_path / 'cards.md'
            cards_report.write(data, rows)
            assert cards_report.main([str(data), '--table', str(output)]) == 0
            text = output.read_text()
            leaf, total = rows
            assert '| Material | Group | Kind |' in text
            assert '| Training IoU | Ring IoU | Held-out IoU |' in text
            assert (f"| leaf\\|branch | leaf | fit | always | {leaf['covered']:.1%} | {leaf['covered_area']:.1%} | "
                    f"{leaf['silhouette']:.1%} |  | {leaf['held_out_iou']:.1%} | {leaf['epsilon']:g} | "
                    f"{leaf['copies']} | {leaf['drawn']} | yes | 1 | 0 | {leaf['spill']:.1%} | "
                    f"{leaf['replaced']} | {leaf['card_count']} | {leaf['cards']} | {leaf['pages']} | {leaf['texture_bytes']} |") in text
            assert (f"requested {total['triangles']}, ceiling {total['ceiling']}, "
                    f"rest budget {total['budget']}, "
                    f"emitted by the unlit import {total['scene_total']}") in text

    def test_write_creates_missing_parent_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'docs/render/offline/data/cards.csv'
            cards_report.write(data, [dict(material='leaf')])
            with data.open(newline='', encoding='utf-8') as stream:
                self.assertEqual([row['material'] for row in csv.DictReader(stream)], ['leaf'])

    def test_table_includes_card_copies_and_drawn_triangles(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'cards.csv'
            row = dict(material='leaf', see_through=.5, covered=.8, covered_area=.6, epsilon=CARD_EPSILON,
                       accepted=True, cards=4, copies=3, drawn=6)
            cards_report.write(data, [row, {}])
            lines = cards_report.table(data).splitlines()
            self.assertIn('| Epsilon | Copies | Drawn |', lines[0])
            self.assertEqual(lines[2].split('|')[11:13], [' 3 ', ' 6 '])

    def test_table_preserves_trailing_zeroes_in_epsilon(self):
        from r3d.cards import CARD_SLAB_DOUBLINGS

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'cards.csv'
            row = dict(see_through=.5, covered=.5, covered_area=.5, spill=.5, objects_kept=0, accepted=False)
            rows = [dict(row, material=f'depth {step}', epsilon=CARD_EPSILON * 2 ** step)
                    for step in range(1, CARD_SLAB_DOUBLINGS)]
            cards_report.write(data, [*rows, {}])
            for row, line in zip(rows, cards_report.table(data).splitlines()[2:2 + len(rows)], strict=True):
                self.assertEqual(line.split('|')[10].strip(), str(int(row['epsilon'])))

    @needs_llvm
    def test_cards_report_rejected_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            job = report_job(tmp_path)
            with patch.object(decide, 'CARD_COVERED_MIN', float('inf')):
                leaf, total = cards_report.rows_for(job, None)
            assert not leaf['accepted']
            assert leaf['cards'] == 0
            assert leaf['objects_rest'] == 1
            assert leaf['replaced'] == 0
            assert 0 < total['budget'] <= job.renderer.variant.triangles

    @needs_llvm
    def test_cards_report_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            job = report_job(tmp_path)
            variant = job.renderer.variant
            requested = variant.triangles
            leaf, _ = cards_report.rows_for(job, None)
            cards = leaf['cards']
            for ceiling in (None, requested, requested + cards):
                variant.ceiling = ceiling
                leaf, total = cards_report.rows_for(job, None)
                assert total['triangles'] == requested
                assert total['ceiling'] == ('' if ceiling is None else ceiling)
                limit = requested if ceiling is None else min(requested, ceiling)
                assert 0 < total['budget'] <= limit - leaf['cards']
                assert total['scene_total'] <= limit

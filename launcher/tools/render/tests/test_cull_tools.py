"""Check cull fate plots and tables."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from docs.plot_style import subplots
from render import cull_counts, cull_figures


class CullToolsTests(unittest.TestCase):
    def test_skipped_is_plotted_in_its_fate_colour_only_when_present(self):
        skipped = "#aa63ee"
        self.assertIn(("skipped", skipped), cull_counts.fates())
        for rows, expected in (([{"clusters_hidden": 1}], {"hidden"}),
                               ([{"clusters_hidden": 1, "clusters_skipped": 2}], {"hidden", "skipped"})):
            _, (clusters, triangles) = subplots(1, 2, (8, 4))
            cull_counts.plot_counts(clusters, triangles, [0], rows, "fates", legend=False)
            lines = {line.get_label(): line.get_color() for line in clusters.lines}
            self.assertEqual(expected, set(lines))
            if "skipped" in expected:
                self.assertEqual(skipped, lines["skipped"])

    def test_figures_table_reads_kept_fates_and_accepts_an_absent_column(self):
        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(tables=pathlib.Path(directory), stem="capture", label="scene")
            row = dict.fromkeys(cull_counts.fields(), 1)
            row.pop("clusters_skipped")
            cull_figures.means_table(args, [row])
            table = args.tables / (args.stem + ".md")
            self.assertNotIn("skipped", table.read_text())
            row["clusters_skipped"] = 2
            cull_figures.means_table(args, [row])
            self.assertIn("hidden / skipped / drawn", table.read_text())

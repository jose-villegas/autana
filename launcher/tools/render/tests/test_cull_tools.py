"""Check cull fate plots and the firmware header generated from the board fit."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from docs.plot_style import subplots
from render import cull_cost, cull_counts, cull_figures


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

    def test_board_fit_writes_the_gate_header_with_or_without_a_scan_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory)
            header, scan = path / "cost.h", path / "scan.log"
            log = cull_cost.SCAN_LOG.with_name("cull-cost-board.log")
            args = [str(log), "--header", str(header), "--scan-log", str(scan)]
            cull_cost.main(args)
            provisional = header.read_text()
            self.assertIn("HIDDEN_CLUSTER_SETUP_NS  3476U", provisional)
            self.assertIn("HIDDEN_TRIANGLE_SETUP_NS 460U", provisional)
            self.assertIn("PROVISIONAL (autana-gi46): not measured on the board yet", provisional)
            scan.write_text("hidden cluster scan: 15 ns/px (15 us over 1000 pixels)\n"
                            "hidden cluster scan: 20 ns/px (40 us over 2000 pixels)\n")
            cull_cost.main(args)
            measured = header.read_text()
            self.assertNotIn("PROVISIONAL", measured)
            self.assertIn("HIDDEN_SCAN_NS_PER_PIXEL 19.000000F", measured)

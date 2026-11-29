"""Check cull fate plots and the firmware header generated from the board fit."""

import pathlib
import re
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

    def test_header_only_regenerates_the_committed_header_from_the_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            header = pathlib.Path(directory) / "cost.h"
            cull_cost.main(["--header", str(header)])
            self.assertEqual((cull_cost.ROOT / "launcher/main/render/hidden_gate_cost.h").read_bytes(),
                             header.read_bytes())

    def test_scan_fit_uses_the_device_format_and_recovers_both_terms(self):
        source = (cull_cost.ROOT / "launcher/main/apps/render_lab/tests/suite_cull_cost.c").read_text()
        prefix = re.escape(cull_cost.SCAN_PREFIX)
        fmt = re.search(rf'ESP_LOGI\(TAG, "({prefix} [^"]+)"', source)[1].replace("%lld", "%d")
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory)
            scan, header = path / "scan.log", path / "cost.h"
            log = cull_cost.CULL_LOG
            args = [str(log), "--header", str(header), "--scan-log", str(scan)]
            with self.assertRaisesRegex(SystemExit, r"scan.log:.*missing"):
                cull_cost.main(args)
            sizes = (16, 192, 3072)
            scan.write_text("\n".join(fmt % (500, pixels, 125 + pixels * 5) for pixels in sizes))
            cull_cost.main(args)
            measured = header.read_text()
            self.assertNotIn("PROVISIONAL: scan", measured)
            self.assertRegex(measured, r"HIDDEN_SCAN_NS_PER_TEST +250\.000000F")
            self.assertRegex(measured, r"HIDDEN_SCAN_NS_PER_PIXEL +10\.000000F")
            for invalid in ("", " \n\t", "other log output", fmt % (500, 0, 1), f"{cull_cost.SCAN_PREFIX} malformed"):
                with self.subTest(invalid=invalid):
                    scan.write_text(invalid)
                    with self.assertRaisesRegex(SystemExit, r"scan.log:"):
                        cull_cost.main(args)

    def test_draw_fit_uses_the_device_format_and_requires_independent_samples(self):
        source = (cull_cost.ROOT / "launcher/main/apps/render_lab/tests/suite_cull_cost.c").read_text()
        prefix = re.escape("hidden cluster draw:")
        fmt = re.search(rf'ESP_LOGI\(TAG, "({prefix} [^"]+)"', source)[1].replace("%lld", "%d")
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory)
            draw, header = path / "draw.log", path / "cost.h"
            args = ["--header", str(header), "--draw-log", str(draw)]
            cull_cost.main(args)
            self.assertIn("PROVISIONAL: hidden draw", header.read_text())
            runs = 500
            sizes = ((2, 16), (4, 16), (2, 192), (4, 192))
            samples = [fmt % (runs, n, pixels, 250 + n * 125 + pixels * 5) for n, pixels in sizes]
            draw.write_text("\n".join(samples))
            cull_cost.main(args)
            measured = header.read_text()
            self.assertNotIn("PROVISIONAL", measured)
            for term, value in (("CLUSTER", 500), ("TRIANGLE", 250), ("BOX_PIXEL", 10)):
                self.assertRegex(measured, rf"HIDDEN_DRAW_NS_PER_{term} +{value}\.000000F")
            for invalid in ("", " \n\t", f"{prefix} malformed", fmt % (runs, 0, 16, 100),
                            "\n".join(samples[:2] + [fmt % (runs, 6, 16, 1000)])):
                with self.subTest(invalid=invalid):
                    draw.write_text(invalid)
                    with self.assertRaisesRegex(SystemExit, r"draw.log:"):
                        cull_cost.main(args)
                    self.assertEqual(measured, header.read_text())

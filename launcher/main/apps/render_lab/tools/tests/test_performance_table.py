"""The report table preserves the capture's stage identities."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PERF = Path(__file__).resolve().parents[5] / "tools/perf"
sys.path.insert(0, str(PERF))
from layout_measure import parse_report, parse_timings


class PerformanceTableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def report(self, text):
        path = Path(__file__).resolve().parents[1] / "report_performance.py"
        capture = self.root / "fixture.log"
        capture.write_text(text)
        self.table = self.root / "table.md"
        return subprocess.run([sys.executable, str(path), str(capture), str(self.table), "--table"],
                              capture_output=True, text=True)

    def test_table_mode_preserves_all_stage_rows(self):
        text = "\n".join(f"capybara_perf: stage=frame paused={paused} quarter={quarter} mean_us={412+paused}"
                         for quarter in ("portrait", "landscape") for paused in (0, 1))
        text += "\ncapybara_perf: stage=skin cores=2 worker_samples=100 samples=100 mean_us=17\n"
        text += "capybara_perf: stage=custom mean_us=19\n"
        done = self.report(text)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(parse_report(self.table), parse_timings(text))
        self.assertEqual(len(parse_report(self.table)), 6)

    def test_a_later_valid_sample_cannot_hide_a_worker_failure(self):
        for stage, workers in (("skin", 0), ("animate", 99)):
            with self.subTest(stage=stage):
                row = f"capybara_perf: stage={stage} cores=2 samples=100 mean_us=336"
                done = self.report(f"{row} worker_samples={workers}\n{row} worker_samples=100\n")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"ran {workers} of 100", done.stderr)
                self.assertFalse(self.table.exists())

    def test_a_two_core_row_needs_worker_counts(self):
        done = self.report("capybara_perf: stage=skin cores=2 samples=100 mean_us=336\n")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("worker_samples", done.stderr)
        self.assertFalse(self.table.exists())


if __name__ == "__main__":
    unittest.main()

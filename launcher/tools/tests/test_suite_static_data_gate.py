"""Tests for the diagnostics suite static-data gate.

    python -m unittest discover -s launcher/tools/tests
"""
import subprocess
import sys
import unittest
from pathlib import Path


GATE = Path(__file__).resolve().parents[1] / "quality" / "suite_static_data_gate.py"


def run_gate(csv_text):
    return subprocess.run(
        [sys.executable, str(GATE)], input=csv_text, text=True, capture_output=True, check=False
    )


class SuiteStaticDataGateTest(unittest.TestCase):
    def test_missing_size_columns_and_excess_static_data_fail(self):
        sys.path.insert(0, str(GATE.parent))
        import suite_static_data_gate as gate
        limit = gate.SUITE_STATIC_DATA_LIMIT
        result = run_gate(f"Object File,.bss,.data\nsuite_x.c.obj,{limit},1\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("suite_x.c.obj", result.stdout)
        self.assertEqual(run_gate("Object File,.text\nsuite_x.c.obj,0\n").returncode, 1)

    def test_missing_suite_rows_fails(self):
        result = run_gate("Object File,.bss,.data\nmain.c.obj,0,0\n")

        self.assertEqual(1, result.returncode)
        self.assertIn("no suite object rows", result.stdout)


if __name__ == "__main__":
    unittest.main()

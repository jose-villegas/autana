"""Regression tests for the clang-tidy finding counter."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

QUALITY = Path(__file__).resolve().parents[3] / "launcher/tools/quality"
sys.path.insert(0, str(QUALITY))

import misra_tidy_gate  # noqa: E402


class MisraTidyGateTest(unittest.TestCase):
    def test_first_party_scan_rejects_growth_and_empty_selection(self):
        complexity = misra_tidy_gate.complexity
        source = complexity.LAUNCHER_DIR / "main/probe.c"
        warning = f"{source}:1:1: warning: probe [{misra_tidy_gate.CHECKS[0]}]"
        folder = self.enterContext(tempfile.TemporaryDirectory())
        baseline = Path(folder) / "baseline"
        baseline.touch()
        files = [str(source)]
        self.enterContext(mock.patch.object(sys, "argv", ["gate", "--baseline", str(baseline)]))
        self.enterContext(mock.patch.object(complexity, "resolve_clang_tidy", return_value=("clang-tidy", "19")))
        self.enterContext(mock.patch.object(complexity, "build_compile_db", return_value=(baseline, files, {})))
        self.enterContext(mock.patch.object(complexity, "check_main_coverage", return_value=(1, [])))
        result = subprocess.CompletedProcess([], 0, warning, "")
        self.enterContext(mock.patch.object(complexity, "run_clang_tidy_parallel", return_value=result))
        self.assertEqual(misra_tidy_gate.main(), 1)
        result.stdout = ""
        self.assertEqual(misra_tidy_gate.main(), 0)
        files[:] = [str(complexity.LAUNCHER_DIR / "test/suites/suite_probe.c")]
        with self.assertRaisesRegex(SystemExit, "no first-party"):
            misra_tidy_gate.main()

    def test_combined_check_labels_are_counted_separately(self):
        source = QUALITY.parents[1] / "main/core/tune.c"
        output = (f"{source}:79:5: warning: ignored result "
                  "[bugprone-unused-return-value,cert-err33-c]")
        counts, _ = misra_tidy_gate.count_diagnostics(output)
        self.assertEqual(counts[("bugprone-unused-return-value", "main/core/tune.c")], 1)
        self.assertEqual(counts[("cert-err33-c", "main/core/tune.c")], 1)

    def test_a_package_source_counts_and_its_tests_and_other_trees_are_dropped(self):
        launcher = QUALITY.parents[1]
        check = "bugprone-unused-return-value"
        line = f"{{}}:7:3: warning: ignored result [{check}]"
        counted = ("packages/math/src/x.c", "main/y.c")
        dropped = ("packages/math/tests/suite_x.c", "test/suites/suite_y.c", "components/bsp/z.c")
        output = "\n".join(line.format(launcher / name) for name in (*counted, *dropped))
        counts, locations = misra_tidy_gate.count_diagnostics(output)
        self.assertEqual({(check, name): 1 for name in counted}, dict(counts))
        self.assertEqual({(check, name): 7 for name in counted}, locations)


if __name__ == "__main__":
    unittest.main()

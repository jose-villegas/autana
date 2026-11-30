"""Pin the suite guard's diagnostics and platform policy."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


GATE = Path(__file__).resolve().parents[1] / "check_suite_guards.py"
RUNNER = "void run_probe(void) { RUN_TEST(test_probe); }\n"
REGISTER = "SUITE_REGISTER(run_probe);\n"


class SuiteGuardTest(unittest.TestCase):
    def check_gate(self, source, expected=()):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "suite_probe.c"
            path.write_text(source, encoding="utf-8")
            run = subprocess.run([sys.executable, str(GATE), str(path)],
                                 capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, int(bool(expected)), run.stderr)
        self.assertEqual(run.stderr.splitlines(), [f"{path}:{line}: run_probe: {issue}" for line, issue in expected])

    def test_default_scan_visits_each_suite_root(self):
        launcher = GATE.parents[2] / "launcher"
        for directory in ("test/suites", "main", "packages"):
            with self.subTest(directory=directory):
                with tempfile.NamedTemporaryFile(dir=launcher / directory, prefix="suite_", suffix=".c",
                                                 delete=False) as fixture:
                    path = Path(fixture.name)
                    fixture.write(REGISTER.encode())
                try:
                    run = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, check=False)
                    self.assertEqual(run.returncode, 1)
                    self.assertIn(f"{path}:1: run_probe: suite runner has no tests on device", run.stderr)
                finally:
                    path.unlink()

    def test_conditions_hiding_a_device_registration(self):
        for directive in ("#ifndef DEVICE_BUILD", "#ifndef ESP_PLATFORM",
                          "#if !defined(DEVICE_BUILD)", "#if !defined ESP_PLATFORM",
                          "#if DEVICE_BUILD == 0"):
            with self.subTest(directive=directive):
                self.check_gate(RUNNER + directive + "\n" + REGISTER + "#endif\n",
                                [(3, "suite registration is excluded on device")])

    def test_else_elif_and_nested_conditions(self):
        for guard, line in [
            ("#ifdef DEVICE_BUILD\n#else\n", 4),
            ("#if ESP_PLATFORM\n#elif 1\n", 4),
            ("#if OTHER\n#if !DEVICE_BUILD\n", 4),
            ("#if OTHER && \\\n    !DEVICE_BUILD\n", 4),
        ]:
            with self.subTest(guard=guard):
                self.check_gate(RUNNER + guard + REGISTER + "#endif\n" * (2 if guard.count("#if") == 2 else 1),
                                [(line, "suite registration is excluded on device")])

    def test_opening_parenthesis_on_the_next_line(self):
        self.check_gate(RUNNER + "#ifndef DEVICE_BUILD\nSUITE_REGISTER\n(run_probe);\n#endif\n",
                        [(3, "suite registration is excluded on device")])

    def test_empty_and_missing_runners(self):
        for condition, target in (("DEVICE_BUILD", "host"), ("!DEVICE_BUILD", "device")):
            for body in ("", "void run_probe(void) {}\n",
                         "void run_probe(void) { /* RUN_TEST(test_probe); */ }\n",
                         'void run_probe(void) { suites_test_runs("test_probe"); }\n'):
                with self.subTest(condition=condition, body=body):
                    self.check_gate(f"#if {condition}\n{RUNNER}#else\n{body}#endif\n{REGISTER}",
                                    [(5 + bool(body), f"suite runner has no tests on {target}")])

    def test_runnable_bodies_and_declared_skips(self):
        self.check_gate(RUNNER + REGISTER)
        self.check_gate(RUNNER.replace("RUN_TEST(test_probe)", 'RUN_TEST_CASE(test_probe, "case")') + REGISTER)
        for condition, kind, target in (("!DEVICE_BUILD", "HOST", "device"),
                                        ("DEVICE_BUILD", "DEVICE", "host")):
            registered = f'SUITE_{kind}_ONLY(run_probe, "requires the {kind.lower()} harness");\n'
            with self.subTest(kind=kind):
                self.check_gate(f"#if {condition}\n{RUNNER}#endif\n{registered}")
                self.check_gate(f"#if {condition}\n{RUNNER}{registered}#endif\n",
                                [(3, f"suite registration is excluded on {target}")])

    def test_dead_code_comments_and_literals_are_not_registrations(self):
        self.check_gate(f'#if 0\n{REGISTER}#endif\n'
                        f'/*\n{REGISTER}*/\n// continued \\\n{REGISTER}'
                        '"SUITE_REGISTER(run_probe);";\n')

    def test_test_call_in_dead_branch_does_not_count(self):
        self.check_gate("void run_probe(void) {\n#if 0\nRUN_TEST(test_probe);\n#endif\n}\n" + REGISTER,
                        [(6, "suite runner has no tests on host"),
                         (6, "suite runner has no tests on device")])


if __name__ == "__main__":
    unittest.main()

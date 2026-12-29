"""Compile the suite runner in both modes and verify its console protocol."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


LAUNCHER = Path(__file__).resolve().parents[2]
TEST = LAUNCHER / "test"
MAIN = LAUNCHER / "main"
KIT = LAUNCHER / "packages" / "testkit"
MAX_NAME = "suite_at_the_maximum_name_length_limit"
MAX_REASON = "0123456789ab" * 8
HOST_SKIP = "SUITE_SKIP name=host_runner reason=fixture uses host precision = reference input"
DEVICE_SKIP = "SUITE_SKIP name=device_runner reason=fixture exercises the device harness"
MAX_SKIP = f"SUITE_SKIP name={MAX_NAME} reason={MAX_REASON}"


class SuiteRunnerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = os.environ.get("SUITE_TEST_CC") or shutil.which("cc") or shutil.which("gcc")
        if not cc:
            raise unittest.SkipTest("host C compiler unavailable")
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.directory = Path(scratch.name)
        cls.command = [cc, "-std=c11", "-I", str(MAIN), "-I", str(TEST),
                       "-I", str(KIT / "include"), "-I", str(TEST / "stubs")]
        cls.binaries = {}
        for device in (False, True):
            exe = cls.directory / f"runner-{int(device)}.exe"
            built = subprocess.run(cls.command + cls.flags(device) + [str(p) for p in (
                TEST / "tests/suite_runner_probe.c", TEST / "suites.c", KIT / "harness/registry.c",
                MAIN / "selftest/console_runsuite.c", MAIN / "console/console_verbs.c", MAIN / "console/console_words.c",
                MAIN / "console/console_frame_request.c",
            )] + ["-o", str(exe)], check=False, capture_output=True, text=True)
            if built.returncode:
                raise RuntimeError(built.stderr)
            cls.binaries[device] = exe

    @staticmethod
    def flags(device):
        return ["-DDEVICE_BUILD=1"] if device else []

    def output(self, mode, device=True):
        run = subprocess.run([self.binaries[device], mode], capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.splitlines()

    def test_nested_selection_current_counts_and_reporting(self):
        lines = self.output("nested")
        self.assertEqual([line for line in lines if line.startswith("SUITE_")], [
            "SUITE_TEST name=outer_before selected=1",
            "SUITE_TEST name=outer_excluded selected=0",
            "SUITE_TEST name=outer_after selected=1",
        ])
        self.assertEqual(lines[-1], "RUNSUITE_COMPLETE name=outer_runner found=1 selected=2 unmatched=1 skipped=0 refused=0")

    def test_skips_are_informational_in_full_runs(self):
        for device, skip, active, absent in [(True, HOST_SKIP, "DEVICE_RUNNER", "HOST_RUNNER"),
                                              (False, DEVICE_SKIP, "HOST_RUNNER", "DEVICE_RUNNER")]:
            for mode in ("all", "registry"):
                with self.subTest(device=device, mode=mode):
                    lines = self.output(mode, device)
                    self.assertIn(skip, lines)
                    self.assertIn(active, lines)
                    self.assertNotIn(absent, lines)
                    self.assertNotIn("MAX_RUNNER", lines)
        self.assertNotIn(MAX_SKIP, self.output("all"))

    def test_named_skip_includes_a_failed_selection_and_preserves_on_request(self):
        for device, name, skip in ((True, "host_runner", HOST_SKIP), (False, "device_runner", DEVICE_SKIP)):
            with self.subTest(device=device):
                self.assertEqual(self.output("request", device), [
                    skip, "", f"RUNSUITE_COMPLETE name={name} found=1 selected=0 unmatched=0 skipped=1 refused=0",
                ])
        self.assertEqual(self.output("on_request"), [
            MAX_SKIP, "", f"RUNSUITE_COMPLETE name={MAX_NAME} found=1 selected=0 unmatched=0 skipped=1 refused=0",
        ])

    def test_console_listing_preserves_the_maximum_name_and_reason(self):
        lines = self.output("listing")
        self.assertIn("RUNSUITE_SUITE name=host_runner on_request=0 skip_reason=fixture uses host precision = reference input", lines)
        self.assertIn("RUNSUITE_SUITE name=device_runner on_request=0", lines)
        self.assertIn(f"RUNSUITE_SUITE name={MAX_NAME} on_request=1 skip_reason={MAX_REASON}", lines)
        self.assertIn("RUNSUITE_SUITE name=device_runner on_request=0 skip_reason=fixture exercises the device harness",
                      self.output("listing", device=False))
        self.assertEqual(lines[-1], f"RUNSUITE_END count={len(lines) - 1}")

    def test_reason_over_the_limit_fails_to_compile_in_both_modes(self):
        source = self.directory / "long_reason.c"
        for device in (False, True):
            for kind in ("HOST", "DEVICE"):
                with self.subTest(device=device, kind=kind):
                    source.write_text('#include "testkit/suite.h"\n'
                                      'void runner(void) {}\n'
                                      f'SUITE_{kind}_ONLY(runner, "{MAX_REASON}x");\n', encoding="utf-8")
                    run = subprocess.run(self.command + self.flags(device) + ["-fsyntax-only", str(source)],
                                         capture_output=True, text=True, check=False)
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("invalid suite skip reason", run.stderr)


if __name__ == "__main__":
    unittest.main()

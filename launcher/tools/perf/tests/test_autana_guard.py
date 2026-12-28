"""The perf tests' guard against the installed autana, in this process and in a child."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

import autana_guard

TESTS = Path(__file__).resolve().parent
PERF = TESTS.parent
sys.path.insert(0, str(PERF))
from layout_measure import autana_command  # noqa: E402


class AutanaGuardTests(unittest.TestCase):
    def test_a_bare_command_is_refused_and_recorded(self):
        with self.assertRaises(autana_guard.InstalledAutanaTouched):
            autana_command("status")
        self.assertEqual(autana_guard.violations.pop(), autana_guard.COMMAND)
        self.assertEqual(autana_guard.violations, [])

    def test_the_fake_resolves_without_a_lookup(self):
        command = autana_command("status", override=autana_guard.FAKE_AUTANA)
        self.assertEqual([Path(part).name for part in command[1:]], ["job_autana.py", "status"])
        self.assertTrue(Path(command[0]).is_absolute())
        self.assertEqual(autana_guard.violations, [])

    def test_a_swallowed_refusal_still_fails_the_run(self):
        script = ("import sys; sys.path[:0] = sys.argv[1:]\n"
                  "import autana_guard, layout_measure\n"
                  "try:\n    layout_measure.autana_command('status')\n"
                  "except BaseException:\n    pass\n")
        done = subprocess.run([sys.executable, "-c", script, str(TESTS), str(PERF)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("looked up the installed autana", done.stderr)

    def test_a_child_job_reaches_the_stand_in(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "bin"
            folder.mkdir()
            autana_guard.guard_path(folder)
            self.assertEqual(autana_guard.stand_in_calls(root), [])
            script = (f"PYTHON={shlex.quote(Path(sys.executable).as_posix())}; TOOLS_DIR={shlex.quote(PERF.as_posix())}; "
                      "autana=autana; . \"$TOOLS_DIR/perf_job.sh\"; perf_job_autana status")
            done = subprocess.run(autana_guard.with_path(folder, ["sh", "-c", script]), capture_output=True, text=True,
                                  env=dict(os.environ, PERF_JOB_TEST_ROOT=root))
            self.assertEqual(done.returncode, autana_guard.STAND_IN_EXIT, done.stderr)
            self.assertEqual(autana_guard.stand_in_calls(root), ["status"])

    def test_a_child_finds_its_fakes_before_the_shells_own_folders(self):
        with tempfile.TemporaryDirectory() as root:
            fake = Path(root) / "git"
            fake.write_text("#!/bin/sh\necho fake-git\n", newline="\n")
            fake.chmod(0o755)
            done = subprocess.run(autana_guard.with_path(root, ["sh", "-c", "git --version"]),
                                  capture_output=True, text=True)
            self.assertEqual(done.stdout.strip(), "fake-git", done.stderr)


if __name__ == "__main__":
    unittest.main()

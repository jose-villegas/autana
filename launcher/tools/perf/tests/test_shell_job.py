"""shell_job.fake_running: a recorded fake runs while its pid is alive and is still the process that
recorded it, so a pid the system handed to a later process does not count."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from shell_job import PERF, fake_running, job_environment, process_start


class FakeRunningTests(unittest.TestCase):
    def setUp(self):
        self.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self.child.wait)
        self.addCleanup(self.child.kill)
        self.started = process_start(self.child.pid)

    def test_the_process_that_recorded_the_call_is_running(self):
        self.assertTrue(fake_running(dict(pid=self.child.pid, started=self.started)))

    def test_a_later_process_with_the_same_pid_is_not(self):
        if self.started is None:
            self.skipTest("this system gives no process start")
        self.assertFalse(fake_running(dict(pid=self.child.pid, started=self.started - 100)))

    def test_an_exited_process_is_not(self):
        self.child.kill()
        self.child.wait()
        self.assertFalse(fake_running(dict(pid=self.child.pid, started=self.started)))

    def test_a_start_unknown_when_recorded_falls_back_to_the_pid_being_alive(self):
        self.assertTrue(fake_running(dict(pid=self.child.pid, started=None)))

    def test_this_process_records_a_start(self):
        self.assertIsNotNone(process_start(os.getpid()))


class JobGitTests(unittest.TestCase):
    def test_a_git_the_fake_does_not_shadow_checks_nothing_out(self):
        plain = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, work = root / "repo", root / "work"
            work.mkdir()

            def git(*words):
                return subprocess.run(["git", *words], env=plain, check=True, capture_output=True, text=True).stdout

            git("init", "--quiet", str(repo))
            git("-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "commit", "--quiet", "--allow-empty", "-m", "base")
            script = '. "$1"; revision_worktree_setup "$2" "$3"; revision_worktree_checkout HEAD restore'
            done = subprocess.run(["sh", "-c", script, "checkout", (PERF.parent / "revision_worktree.sh").as_posix(),
                                   repo.as_posix(), work.as_posix()],
                                  env=job_environment(root, "compare", "ok"), capture_output=True, text=True)
            self.assertFalse((work / "tree_restore").exists(), "real git made a checkout")
            self.assertEqual(git("-C", str(repo), "worktree", "list", "--porcelain").count("worktree "), 1)
            self.assertIn("not a revision", done.stderr)
            self.assertNotEqual(done.returncode, 0)

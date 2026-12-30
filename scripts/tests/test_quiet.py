"""quiet_end's failure summary lists the pattern's lines, not text a passing test printed."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUN_TOOL_TESTS = SCRIPTS / "run-tool-tests.sh"
FIXTURE = "test_clip:FAIL: Expected 3 Was 4"
FAILURE = "FAIL: test_real (module.Class)"


def summary(log_text, pattern):
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "run.log"
        script = (f'. "{SCRIPTS / "quiet.sh"}"\nquiet_begin "{log}" >/dev/null\n'
                  f'printf %s "$LOG" >>"{log}"\n{pattern}quiet_end sample 1\n')
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                              env={"LOG": log_text, "PATH": "/usr/bin:/bin"})
        return done.stdout


class QuietSummaryTests(unittest.TestCase):
    LOG = f"{FIXTURE}\nerror: argparse fixture\n{FAILURE}\n"

    def test_default_pattern_lists_fixture_text(self):
        self.assertIn(FIXTURE, summary(self.LOG, ""))

    def test_narrowed_pattern_lists_only_the_failure_header(self):
        shown = summary(self.LOG, "QUIET_ERROR_PATTERN='^FAIL: '\n")
        self.assertIn(FAILURE, shown)
        self.assertNotIn(FIXTURE, shown)
        self.assertNotIn("argparse fixture", shown)

    def test_a_nul_byte_in_the_log_still_lists_the_failure(self):
        # wsl.exe prints UTF-16, so a passing suite can leave NUL bytes in the log.
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "run.log"
            log.write_bytes(b"W\0S\n" + FAILURE.encode() + b"\n")
            script = (f'. "{SCRIPTS / "quiet.sh"}"\nQUIET_LOG="{log.as_posix()}" QUIET_STATUS=0\n'
                      "QUIET_ERROR_PATTERN='^FAIL: '\nquiet_end sample 1\n")
            done = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        self.assertIn(FAILURE, done.stdout)
        self.assertNotIn("matches", done.stdout)

    def test_run_tool_tests_narrows_the_pattern(self):
        text = RUN_TOOL_TESTS.read_text(encoding="utf-8")
        self.assertIn("QUIET_ERROR_PATTERN=", text)


class QuietFailedSectionTests(unittest.TestCase):
    def test_a_failed_section_names_its_own_file_and_stops_before_the_next(self):
        body = "".join(f"line {index}\n" for index in range(5))
        log_text = f"== passed.py ==\nok\n== failed.py ==\n{body}Segmentation fault\n== next.py ==\nnext output\n"
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "run.log"
            log.write_text(log_text, encoding="utf-8")
            script = (f'. "{SCRIPTS / "quiet.sh"}"\nQUIET_LOG="{log.as_posix()}" QUIET_STATUS=0 QUIET_LIMIT=3\n'
                      "QUIET_ERROR_PATTERN='^FAIL: '\nquiet_record failed.py 139\nquiet_end sample\n")
            done = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        shown = [line.strip() for line in done.stdout.splitlines()[1:]]
        self.assertEqual(shown, ["== failed.py ==", "line 3", "line 4", "Segmentation fault"])

    def test_a_label_with_a_dot_and_a_backslash_is_matched_as_written(self):
        label = r"dir\a.b"
        log_text = f"== dirxaxb ==\nwrong\n== {label} ==\nright\n"
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "run.log"
            log.write_text(log_text, encoding="utf-8")
            script = (f'. "{SCRIPTS / "quiet.sh"}"\nQUIET_LOG="{log.as_posix()}" QUIET_STATUS=0\n'
                      "QUIET_ERROR_PATTERN='^FAIL: '\nquiet_record 'dir\\a.b' 1\nquiet_end sample\n")
            done = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        self.assertEqual([line.strip() for line in done.stdout.splitlines()[1:]], [f"== {label} ==", "right"])


HELPER = SCRIPTS / "lib" / "crash_reported_unittest.py"
SEM_NOGPFAULTERRORBOX = 0x2


# A small system DLL under LLVM's name, freed as Python exits.
UNLOADS_LLVM = '''import atexit, ctypes, os, shutil, unittest
from ctypes import wintypes
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
copy = shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "version.dll"), os.path.abspath("LLVM-C.dll"))
def free():
    kernel32.FreeLibrary(library._handle)
    print("loaded after its last free:", bool(kernel32.GetModuleHandleW("LLVM-C.dll")))
class One(unittest.TestCase):
    def test_loads(self):
        global library
        library = ctypes.WinDLL(copy)
        atexit.register(free)
'''


def run_helper(directory, test_source):
    """The helper discovering one test file in a tests/ folder under `directory`, run from `directory`."""
    tests = Path(directory, "tests")
    tests.mkdir()
    Path(tests, "test_one.py").write_text(test_source, encoding="utf-8")
    return subprocess.run([sys.executable, str(HELPER), "discover", "-s", str(tests), "-p", "test_one.py"],
                          cwd=directory, capture_output=True, text=True)


class CrashReportedUnittestTests(unittest.TestCase):
    def test_a_package_beside_the_working_directory_imports_as_under_dash_m(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sibling").mkdir()
            Path(directory, "sibling", "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
            done = run_helper(directory, "import unittest\nfrom sibling import VALUE\n"
                                         "class T(unittest.TestCase):\n    def test_x(self):\n"
                                         "        self.assertEqual(VALUE, 1)\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Ran 1 test", done.stderr)

    @unittest.skipUnless(sys.platform == "win32", "the error mode is Windows'")
    def test_a_crash_is_left_to_windows_error_reporting(self):
        import ctypes

        kernel32 = ctypes.windll.kernel32
        before = kernel32.SetErrorMode(kernel32.GetErrorMode() | SEM_NOGPFAULTERRORBOX)
        try:
            with tempfile.TemporaryDirectory() as directory:
                done = run_helper(directory, "import ctypes, unittest\nclass T(unittest.TestCase):\n"
                                             "    def test_x(self):\n"
                                             f"        mode = ctypes.windll.kernel32.GetErrorMode()\n"
                                             f"        self.assertEqual(mode & {SEM_NOGPFAULTERRORBOX}, 0)\n")
        finally:
            kernel32.SetErrorMode(before)
        self.assertEqual(done.returncode, 0, done.stderr)

    @unittest.skipUnless(sys.platform == "win32", "only Windows unloads the DLL")
    def test_llvm_stays_loaded_until_the_process_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            done = run_helper(directory, UNLOADS_LLVM)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("loaded after its last free: True", done.stdout)


class QuietTeeTests(unittest.TestCase):
    def test_the_command_status_survives_the_pipe_and_both_streams_are_kept(self):
        for code in (0, 3):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                log = Path(directory) / "run.log"
                log.write_text("before\n", encoding="utf-8")
                script = (f'set -eu\n. "{SCRIPTS / "quiet.sh"}"\n'
                          f'quiet_tee "{log}" sh -c "echo out; echo err >&2; exit {code}"\n'
                          'echo "status=$QUIET_TEE_STATUS"\n')
                done = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0)
                self.assertEqual(done.stdout.splitlines(), ["out", "err", f"status={code}"])
                self.assertEqual(log.read_text(encoding="utf-8"), "before\nout\nerr\n")
                self.assertEqual(list(Path(directory).iterdir()), [log])


if __name__ == "__main__":
    unittest.main()

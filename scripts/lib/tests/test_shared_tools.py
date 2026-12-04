"""Shared tool resolution, shell paths and capture contracts."""
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(LIB.parent / 'device'))
import pinned_tool
import native_path
sys.path.insert(0, str(LIB.parent / 'device' / 'tests'))
import port_guard  # noqa: E402,F401  (before device: no test reaches a real board)
import device
import device_capture as capture


class SharedToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.versions = {}
        self.env = mock.patch.dict(os.environ, {'PATH': str(self.bin),
            'IDF_TOOLS_PATH': str(self.root), 'CLANG_TIDY': '',
            'CLANG_FORMAT_ANY_VERSION': '', 'CLANG_TIDY_ANY_VERSION': ''})
        self.env.start()
        self.addCleanup(self.env.stop)
        roots = mock.patch.object(pinned_tool, 'pinned_tools_root', lambda: self.root)
        roots.start()
        self.addCleanup(roots.stop)
        # The fixtures' own pin, so a bump of launcher/idf-pin.json changes nothing here.
        for name, value in (('PINNED_VERSION', '19.1.2'), ('PINNED_MAJOR', '19')):
            patch = mock.patch.object(pinned_tool, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def candidate(self, name, major='19', version=None):
        folder = self.bin if version is None else self.root / 'tools/esp-clang' / version / 'esp-clang/bin'
        folder.mkdir(parents=True, exist_ok=True)
        suffix = '.exe' if os.name == 'nt' else ''
        path = folder / (name + suffix)
        path.write_text('fixture')
        path.chmod(0o755)
        self.versions[os.path.normcase(str(path))] = major
        return shutil.which(name) if version is None else str(path)

    def version_run(self, args, **kwargs):
        major = self.versions[os.path.normcase(shutil.which(args[0]) or args[0])]
        if major == 'timeout':
            raise subprocess.TimeoutExpired(args, 15)
        return subprocess.CompletedProcess(args, 1 if major == 'nonzero' else 0,
            'clang version 19' if major == 'nonzero' else 'clang version ' + major, '')

    def test_real_candidate_order_and_pinned_resolution_for_both_tools(self):
        for tool in ('clang-format', 'clang-tidy'):
            with self.subTest(tool=tool):
                versioned = self.candidate(tool + '-19', '20')
                plain = self.candidate(tool, '18')
                old = self.candidate(tool, version='v9')
                new = self.candidate(tool, version='v10')
                self.assertEqual(pinned_tool.candidates(tool), [versioned, plain, new, old])
                with mock.patch.object(subprocess, 'run', side_effect=self.version_run):
                    self.assertEqual(pinned_tool.resolve(tool), (new, '19'))
                    self.versions[os.path.normcase(versioned)] = '19'
                    self.assertEqual(pinned_tool.resolve(tool), (versioned, '19'))
                    self.versions[os.path.normcase(versioned)] = 'unparseable'
                    self.versions[os.path.normcase(plain)] = '19'
                    self.assertEqual(pinned_tool.resolve(tool), (plain, '19'))

    def test_the_pinned_install_is_searched_whatever_the_environment_selects(self):
        pinned = self.root / 'pinned'
        folder = pinned / 'tools/esp-clang/esp-19.1.2_x/esp-clang/bin'
        folder.mkdir(parents=True)
        binary = folder / ('clang-format.exe' if os.name == 'nt' else 'clang-format')
        binary.write_text('fixture')
        self.versions[os.path.normcase(str(binary))] = '19'
        elsewhere = self.root / 'other'
        with mock.patch.object(pinned_tool, 'espressif_tools_root', lambda: elsewhere), \
             mock.patch.object(pinned_tool, 'pinned_tools_root', lambda: pinned), \
             mock.patch.object(subprocess, 'run', side_effect=self.version_run):
            self.assertEqual(pinned_tool.resolve('clang-format'), (str(binary), '19'))

    def test_the_pinned_release_beats_another_patch_of_its_major(self):
        near = self.candidate('clang-format', '19.1.7')
        exact = self.candidate('clang-format', '19.1.2', version='esp-19.1.2')
        with mock.patch.object(subprocess, 'run', side_effect=self.version_run):
            self.assertEqual(pinned_tool.resolve('clang-format'), (exact, '19'))
            self.versions[os.path.normcase(exact)] = '18.1.8'
            with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                self.assertEqual(pinned_tool.resolve('clang-format'), (near, '19'))
            self.assertIn('clang-format 19.1.7 here, 19.1.2 pinned', err.getvalue())

    def test_override_and_first_wrong_major_fallback(self):
        override = self.candidate('custom-tidy', '18')
        self.candidate('clang-tidy-19', '20')
        with mock.patch.dict(os.environ, {'CLANG_TIDY': override}), \
             mock.patch.object(subprocess, 'run', side_effect=self.version_run):
            with self.assertRaises(SystemExit):
                pinned_tool.resolve('clang-tidy')
            with mock.patch.dict(os.environ, {'CLANG_TIDY_ANY_VERSION': '1'}):
                self.assertEqual(pinned_tool.resolve('clang-tidy'), (override, '18'))

    def test_missing_and_unusable_candidates_fail_for_both_tools(self):
        for tool in ('clang-format', 'clang-tidy'):
            with self.subTest(tool=tool), mock.patch.object(subprocess, 'run', side_effect=self.version_run):
                with self.assertRaises(SystemExit):
                    pinned_tool.resolve(tool)
                for version in ('unparseable', 'nonzero', 'timeout'):
                    with self.subTest(version=version):
                        self.candidate(tool + '-19', version)
                        with self.assertRaises(SystemExit):
                            pinned_tool.resolve(tool)
                fallback = self.candidate(tool, '18')
                with mock.patch.dict(os.environ, {tool.upper().replace('-', '_') + '_ANY_VERSION': '1'}):
                    self.assertEqual(pinned_tool.resolve(tool), (fallback, '18'))
                    first = self.candidate(tool + '-19', '20')
                    self.assertEqual(pinned_tool.resolve(tool), (first, '20'))

    def test_companion_driver_requires_pinned_major(self):
        tidy = self.candidate('clang-tidy-19', '19.1.2')
        driver = self.candidate('clang-19', '18.1.2')
        version = lambda path: self.versions.get(os.path.normcase(path))
        with mock.patch.object(pinned_tool, 'tool_version', side_effect=version), \
             mock.patch.dict(os.environ, {'CLANG_ANY_VERSION': '1'}):
            with self.assertRaises(SystemExit):
                pinned_tool.resolve('clang', companion=tidy)
            self.versions[os.path.normcase(driver)] = '19.1.2'
            self.assertEqual(pinned_tool.resolve('clang', companion=tidy), (driver, '19'))

    def test_native_conversion_on_windows_and_linux(self):
        with mock.patch.object(native_path.os, 'name', 'nt'):
            self.assertEqual(native_path.to_native('/c/space here/a.c'), 'c:/space here/a.c')
            self.assertEqual(native_path.to_native('--check'), '--check')
        with mock.patch.object(native_path.os, 'name', 'posix'):
            self.assertEqual(native_path.to_native('/c/a.c'), '/c/a.c')


class ShellPathTests(unittest.TestCase):
    def test_shell_passthrough_cygpath_stdin_and_failure(self):
        shell = device.git_bash() if os.name == 'nt' else shutil.which('sh')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prefix = 'PATH=$(cygpath -u "$1"); ' if os.name == 'nt' else 'PATH="$1"; '
            script = prefix + '. "' + (LIB / 'native_path.sh').as_posix() + '"; '
            env = dict(os.environ, PATH=root.as_posix())
            def run(code):
                return subprocess.run([shell, '-c', script + code, 'paths', root.as_posix()], env=env,
                    capture_output=True, text=True, timeout=30)
            result = run('to_native "/c/space here/a.c"')
            self.assertEqual((result.returncode, result.stdout), (0, '/c/space here/a.c\n'))
            cat = root / 'cat'
            cat.write_text('#!/bin/sh\nwhile IFS= read -r line; do printf \"%s\\n\" \"$line\"; done\n')
            cat.chmod(0o755)
            self.assertEqual(run('printf \"a\\nb\\n\" | to_native').stdout, 'a\nb\n')
            fake = root / 'cygpath'
            fake.write_text('#!/bin/sh\n[ "$1" = -m ] || exit 9\nshift\nif [ "$1" = -f ]; then while IFS= read -r line; do printf "native:%s\\n" "$line"; done; else printf "native:%s\\n" "$1"; fi\n')
            fake.chmod(0o755)
            self.assertEqual(run('to_native "/c/space here/a.c"').stdout, 'native:/c/space here/a.c\n')
            self.assertEqual(run('printf "a\\nb\\n" | to_native').stdout, 'native:a\nnative:b\n')
            fake.write_text('#!/bin/sh\nexit 7\n')
            self.assertEqual(run('to_native /c/a').returncode, 7)


    @unittest.skipUnless(os.name == 'nt', 'cygpath belongs to Git Bash')
    def test_real_cygpath_with_msys_conversion_disabled(self):
        shell = device.git_bash()
        code = '. "' + (LIB / 'native_path.sh').as_posix() + '"; to_native "/c/space here/a.c"; printf "/c/one\\n/c/two\\n" | to_native'
        for disabled in ('0', '1'):
            result = subprocess.run([shell, '-c', code], capture_output=True, text=True,
                env=dict(os.environ, MSYS_NO_PATHCONV=disabled), timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'C:/space here/a.c\nC:/one\nC:/two\n')


class CaptureTests(unittest.TestCase):
    def test_result_and_sentinel_shapes(self):
        text = ':1:one:PASS\r\nf.c:2:two:FAIL: reason\n:3:skip:IGNORE\nnoise:PASS\nf.c:4:bad:PASSjunk\n'
        rows = capture.results(text)
        self.assertEqual([r['status'] for r in rows], ['PASS', 'FAIL'])
        self.assertEqual(rows[1]['message'], 'reason')
        self.assertEqual(len(capture.results(text, ignored=True)), 3)
        self.assertEqual(capture.BUILD_ID_BYTES_RE.search(b'I BUILD_ID=abc\r\n').group(1), b'abc')
        for line in (b':1:one:PASS\r\n', b'f.c:2:two:FAIL: reason\n'):
            self.assertIsNotNone(device.SUITE_RESULT.search(line))
        self.assertIsNone(device.SUITE_RESULT.search(b':1:skip:IGNORE\n'))
        for line, groups in [('I SELFTEST_COMPLETE failures=2 elapsed_ms=30', ('2', '30')),
                             ('SELFTEST_COMPLETE', (None, None))]:
            self.assertEqual(capture.SELFTEST_COMPLETE_RE.search(line).groups(), groups)


# The shape of q9kf's reboot, shortened: the assert, abort()'s line, then the
# ROM's banner of the boot that followed.
CRASH = ('assert failed: gfx_present gfx.c:120 (fb != NULL)\n'
         'abort() was called at PC 0x40376f2b on core 0\n')
BOOT = 'ESP-ROM:esp32s3-20210327\nrst:0xc (RTC_SW_CPU_RST),boot:0x8 (SPI_FAST_FLASH_BOOT)\n'


class SuiteFailureSignTests(unittest.TestCase):
    def test_no_hidden_failures_show_none(self):
        for text, failed in [('', 0), ('SELFTEST_COMPLETE', 0),
                             ('SELFTEST_COMPLETE failures=0 elapsed_ms=30', 0),
                             ('SELFTEST_COMPLETE failures=1 elapsed_ms=30', 1),
                             ('SELFTEST_COMPLETE failures=1 elapsed_ms=30', 2)]:
            with self.subTest(text=text, failed=failed):
                self.assertEqual(capture.suite_failure_signs(text, failed), [])

    def test_each_prefixed_overflow_line_is_a_sign(self):
        lines = ['I suites: SUITE OVERFLOW: run_first_suite',
                 'SUITE OVERFLOW: run_second_suite']
        self.assertEqual(capture.suite_failure_signs('\r\n'.join(lines), 0), lines)

    def test_sentinel_exceeding_fail_count_is_a_sign(self):
        for failed in (0, 1):
            with self.subTest(failed=failed):
                self.assertEqual(capture.suite_failure_signs(
                    'I SELFTEST_COMPLETE failures=2 elapsed_ms=30', failed),
                    [f'SELFTEST_COMPLETE failures=2, but {failed} FAIL lines'])

    def test_overflow_and_sentinel_are_both_reported(self):
        self.assertEqual(capture.suite_failure_signs(
            'SUITE OVERFLOW: run_extra_suite\nSELFTEST_COMPLETE failures=2 elapsed_ms=30', 0),
            ['SUITE OVERFLOW: run_extra_suite', 'SELFTEST_COMPLETE failures=2, but 0 FAIL lines'])

    def test_a_name_reported_twice_is_a_sign_once_whatever_its_status(self):
        text = ('a.c:1:test_one:PASS\nb.c:9:test_one:FAIL: again\n:3:test_two/x/portrait:IGNORE\n'
                ':4:test_two/x/portrait:PASS\n:5:test_two/x/landscape:PASS\n:6:test_one:PASS\n')
        self.assertEqual(capture.suite_failure_signs(text, 1),
                         ['test name reported twice: test_one', 'test name reported twice: test_two/x/portrait'])

    def test_case_names_are_results_of_their_own(self):
        text = 'C:/w/f.c:12:test_profile/capybara/front/portrait:PASS\n:13:test_profile/bistro:FAIL: slow\n'
        self.assertEqual([(r['name'], r['status']) for r in capture.results(text)],
                         [('test_profile/capybara/front/portrait', 'PASS'), ('test_profile/bistro', 'FAIL')])
        self.assertEqual(capture.suite_failure_signs(text, 1), [])

    def test_lines_that_only_look_like_results_are_not_results(self):
        text = ('I (12) app: f.c:3:mode x:PASS\n:4:a//b:PASS\n:5:/a:PASS\n:6:a/:FAIL\n'
                'f.c:7:test_one:FAIL: expected f.c:8:test_two:PASS\n:9:test_three/x:PASS  \r\n')
        self.assertEqual([(r['name'], r['status'], r['message']) for r in capture.results(text)],
                         [('test_one', 'FAIL', 'expected f.c:8:test_two:PASS'), ('test_three/x', 'PASS', None)])

    def test_the_host_run_check_fails_on_a_sign_and_passes_without_one(self):
        log = Path(tempfile.mkdtemp()) / 'host_run.log'
        self.addCleanup(shutil.rmtree, log.parent)
        for text, code in [(':1:test_one:PASS\n:2:test_two:PASS\n', 0), (':1:test_one:PASS\n:2:test_one:PASS\n', 1)]:
            with self.subTest(text=text):
                log.write_text(text, encoding='utf-8')
                result = subprocess.run([sys.executable, str(LIB / 'device_capture.py'), str(log)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, '' if code == 0 else 'FAIL: test name reported twice: test_one\n')


# The cases suite_test_matches() is held to (launcher/test/suites/suite_filter_cases.inc).
FILTER_CASES = LIB.parents[1] / 'launcher' / 'test' / 'suites' / 'suite_filter_cases.inc'
FILTER_CASE = re.compile(r'^SUITE_FILTER_CASE\("([^"]*)", "([^"]*)", (true|false)\)$', re.M)


class SuiteListTests(unittest.TestCase):
    def test_parses_entries_with_and_without_a_skip_reason_in_name_order(self):
        replies = ["RUNSUITE_SUITE name=host_runner on_request=1 skip_reason=fixture uses host precision = reference",
                   "RUNSUITE_SUITE name=device_runner on_request=0", "RUNSUITE_END count=2"]
        self.assertEqual(capture.parse_suite_list(replies), [
            {"name": "device_runner", "on_request": False},
            {"name": "host_runner", "on_request": True, "skip_reason": "fixture uses host precision = reference"}])

    def test_a_missing_or_short_listing_is_refused(self):
        for replies in ([], ["RUNSUITE_SUITE name=a on_request=0"],
                        ["RUNSUITE_SUITE name=a on_request=0", "RUNSUITE_END count=2"],
                        ["RUNSUITE_SUITE name=a on_request=yes", "RUNSUITE_END count=1"]):
            with self.subTest(replies=replies), self.assertRaises(ValueError):
                capture.parse_suite_list(replies)


class TestMatchTests(unittest.TestCase):
    def test_each_pattern_picks_exactly_the_names_its_case_says(self):
        text = FILTER_CASES.read_text(encoding='utf-8')
        cases = FILTER_CASE.findall(text)
        self.assertEqual(len(cases), text.count('SUITE_FILTER_CASE('))
        for pattern, name, picks in cases:
            with self.subTest(pattern=pattern, name=name):
                self.assertEqual(capture.test_matches(pattern, name), picks == 'true')


class CrashSignTests(unittest.TestCase):
    def test_a_clean_boot_shows_none(self):
        self.assertEqual(capture.crash_signs(BOOT + ':1:one:PASS\n', 1), [])

    def test_each_crash_line_is_a_sign(self):
        panic = "\x1b[0;31mGuru Meditation Error: Core  0 panic'ed (LoadProhibited).\n"
        signs = capture.crash_signs(BOOT + CRASH + panic, 1)
        self.assertEqual(len(signs), 3)
        self.assertTrue(all(sign.startswith('crash: ') for sign in signs))

    def test_a_boot_beyond_the_allowed_is_a_reboot(self):
        self.assertEqual(capture.crash_signs(BOOT + BOOT, 1),
                         ['rebooted: 2 boots, expected at most 1 '
                          '(last rst:0xc (RTC_SW_CPU_RST),boot:0x8 (SPI_FAST_FLASH_BOOT))'])
        self.assertEqual(len(capture.crash_signs(BOOT, 0)), 1)

    def test_either_banner_line_counts_a_boot(self):
        self.assertEqual(len(capture.crash_signs('ESP-ROM:esp32s3-20210327\n', 0)), 1)
        self.assertEqual(len(capture.crash_signs('rst:0x1 (POWERON),boot:0x8\n', 0)), 1)

    def test_a_log_line_naming_abort_is_not_a_crash(self):
        self.assertEqual(capture.crash_signs('I (5) app: abort requested by the user\n', 0), [])

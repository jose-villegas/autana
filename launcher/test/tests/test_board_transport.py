"""Board transport contracts without opening a physical port."""
import contextlib
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import pexpect
from pytest_embedded.log import DuplicateStdoutPopen

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/test/device"))
import console_pytest

PYTEST_TIMEOUT_S = 60


class RecipeStepTests(unittest.TestCase):
    def test_a_step_timeout_reaches_the_expect_and_defaults_otherwise(self):
        console = mock.Mock()
        console_pytest.run_recipe(console, [{"command": "SCREENSHOT", "expect": "SCREENSHOT_END", "timeout": 90},
                                            {"command": "HOME", "expect": "HOME_OK"}])
        self.assertEqual(console.exchange.call_args_list, [
            mock.call("SCREENSHOT", "SCREENSHOT_END", timeout=90),
            mock.call("HOME", "HOME_OK", timeout=console_pytest.REPLY_TIMEOUT_S)])

    def test_bad_steps_are_refused(self):
        for step in ({"command": "HOME", "expect": "HOME_OK", "timeout": 0},
                     {"command": "HOME", "expect": "HOME_OK", "timeout": "90"},
                     {"command": "HOME", "expect": "HOME_OK", "wait": 1},
                     {"command": "HOME"}):
            with self.subTest(step=step), self.assertRaises(AssertionError):
                console_pytest.run_recipe(mock.Mock(), [step])


BOOT_LINES = (b"rst:0xc (RTC_SW_CPU_RST),boot:0x8\n", b"RESET_REASON=POWERON\n",
              console_pytest.qemu_run.LISTENING.encode(), b"BUILD_ID=host\n",
              b"IMU_OK quarter=0 quarters=4 sample_ms=20 commit_ms=1580\n")
QEMU_ASSERTION = "qemu-system-xtensa: ../system/physmem.c:2517: iotlb_to_section: Assertion failed"


class Emulator(DuplicateStdoutPopen):
    """A child process in QEMU's place, run and logged by the class the plugin's
    QEMU is. It ends with `code` on a line saying die, after writing
    QEMU_ASSERTION, and on nothing else."""

    CHILD = ("import os, sys\n"
             "for line in sys.stdin:\n"
             "    if line.strip() == 'die':\n"
             f"        print({QEMU_ASSERTION!r}, flush=True)\n"
             "        os._exit(int(sys.argv[1]))\n"
             "    print('got ' + line.strip(), flush=True)\n")

    SOURCE = "QEMU"
    REDIRECT_CLS = None

    def __init__(self, folder, code=7):
        super().__init__(None, [sys.executable, "-c", self.CHILD, str(code)],
                         meta=SimpleNamespace(logdir=str(folder), logfile_extension=".log"))

    def die(self):
        self.write("die")
        self.wait(PYTEST_TIMEOUT_S)

    def log(self):
        return Path(self._logfile).read_text()


class DeadEmulatorTests(unittest.TestCase):
    """The emulator's own exit code and last output outlive its death."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.emulator = Emulator(folder.name)
        self.addCleanup(self.stop)
        self.dut = mock.Mock(spec=["expect", "write", "qemu", "logfile"])
        self.dut.qemu = self.emulator
        self.dut.write.side_effect = self.emulator.write
        self.expect = self.dut.expect
        self.expect.side_effect = [[line] for line in BOOT_LINES]

    def stop(self):
        self.emulator.kill()
        self.emulator.wait(PYTEST_TIMEOUT_S)
        self.emulator.close()
        with contextlib.suppress(OSError):
            self.emulator.stdin.close()

    def start(self):
        self.fixture = console_pytest.console.__wrapped__(self.dut)
        self.addCleanup(self.close_fixture)
        shell = next(self.fixture)
        self.expect.side_effect = None
        self.expect.return_value = [b"BUILD_ID=host\n"]
        return shell

    def close_fixture(self):
        with contextlib.suppress(console_pytest.QemuDied):
            self.fixture.close()

    def assert_names_the_death(self, error):
        self.assertIn("returncode 7", str(error))
        self.assertIn(QEMU_ASSERTION, str(error))
        self.assertIn(self.emulator._logfile, str(error))

    def test_teardown_names_the_exit_code_and_log_of_a_dead_emulator(self):
        self.start()
        self.emulator.die()
        with self.assertRaises(console_pytest.QemuDied) as raised:
            next(self.fixture)
        self.assert_names_the_death(raised.exception)
        self.assertIsInstance(raised.exception.__cause__, OSError)

    def test_a_reply_that_never_comes_from_a_dead_emulator_names_it(self):
        shell = self.start()

        def die_waiting(*_, **__):
            self.emulator.die()
            raise pexpect.TIMEOUT("Not found")

        self.expect.side_effect = die_waiting
        with self.assertRaises(console_pytest.QemuDied) as raised:
            shell.exchange("HOME", "HOME_OK")
        self.assert_names_the_death(raised.exception)
        self.assertIsInstance(raised.exception.__cause__, pexpect.TIMEOUT)

    def test_a_log_that_cannot_be_read_does_not_hide_the_death(self):
        shell = self.start()
        self.emulator.die()
        log = Path(self.emulator._logfile)
        for name, path in (("missing", str(log.with_name("gone.log"))), ("a folder", str(log.parent)), ("unset", None)):
            with self.subTest(name):
                self.emulator._logfile = path
                with self.assertRaises(console_pytest.QemuDied) as raised:
                    shell.exchange("HOME", "HOME_OK")
                self.assertIn("returncode 7", str(raised.exception))
                self.assertIn("cannot be read", str(raised.exception))
                self.assertIsInstance(raised.exception.__cause__, OSError)
        del self.emulator._logfile
        with self.assertRaisesRegex(console_pytest.QemuDied, "returncode 7"):
            shell.exchange("HOME", "HOME_OK")

    def test_an_emulator_that_dies_booting_is_named(self):
        def die_booting(*_, **__):
            self.emulator.die()
            raise pexpect.TIMEOUT("Not found")

        self.expect.side_effect = die_booting
        with self.assertRaises(console_pytest.QemuDied) as raised:
            next(console_pytest.console.__wrapped__(self.dut))
        self.assert_names_the_death(raised.exception)

    def test_an_emulator_that_dies_after_the_last_reply_fails_the_teardown(self):
        self.start()

        def reply_then_die(*_, **__):
            self.emulator.die()
            return [b"BUILD_ID=host\n"]

        self.expect.side_effect = reply_then_die
        with self.assertRaises(console_pytest.QemuDied) as raised:
            next(self.fixture)
        self.assert_names_the_death(raised.exception)

    def test_a_live_emulator_that_does_not_answer_is_still_a_timeout(self):
        shell = self.start()
        self.expect.side_effect = pexpect.TIMEOUT("Not found")
        with self.assertRaises(pexpect.TIMEOUT):
            shell.exchange("HOME", "HOME_OK")
        with self.assertRaises(pexpect.TIMEOUT):
            next(self.fixture)
        self.assertIsNone(self.emulator.poll())

    def test_a_firmware_crash_is_not_called_the_emulators(self):
        self.start()
        self.expect.return_value = [b"Guru Meditation"]
        self.emulator.die()
        with self.assertRaisesRegex(AssertionError, "crash or reset"):
            self.dut.expect("HOME_OK")

    def test_a_healthy_emulator_is_released_and_left_running(self):
        self.start()
        with self.assertRaises(StopIteration):
            next(self.fixture)
        deadline = time.monotonic() + PYTEST_TIMEOUT_S
        while "got IMU release" not in self.emulator.log() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.emulator.log().splitlines()[-2:], ["got " + console_pytest.BUILD_ID_REQUEST, "got IMU release"])
        self.assertIsNone(self.emulator.poll())

    def test_a_signal_is_named_beside_its_number(self):
        self.assertEqual(console_pytest.exit_text(-signal.SIGSEGV), f"{-signal.SIGSEGV} (SIGSEGV)")
        self.assertEqual(console_pytest.exit_text(7), "7")
        self.assertEqual(console_pytest.exit_text(0), "0")

    def test_the_tests_own_failure_is_reported_beside_the_death(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "conftest.py").write_text(textwrap.dedent(f'''
                import sys
                from unittest import mock
                import pytest
                sys.path[:0] = {[str(ROOT / "launcher/test/device"), str(ROOT / "launcher/test/tests")]!r}
                import test_board_transport as transport
                from console_pytest import console

                @pytest.fixture
                def dut(tmp_path):
                    emulator = transport.Emulator(tmp_path)
                    dut = mock.Mock(spec=["expect", "write", "qemu", "logfile"])
                    dut.qemu = emulator
                    dut.write.side_effect = emulator.write
                    dut.expect.side_effect = [[line] for line in transport.BOOT_LINES]
                    yield dut
                    emulator.kill()
                    emulator.wait()
            '''))
            (path / "test_inner.py").write_text(textwrap.dedent('''
                def test_body_fails_then_emulator_dies(console):
                    console.dut.qemu.die()
                    assert 1 + 1 == 3, "the body's own failure"
            '''))
            result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(path)],
                                    cwd=path, capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertRegex(result.stdout, r"1 failed,.* 1 error")
            self.assertIn("the body's own failure", result.stdout)
            self.assertIn("returncode 7", result.stdout)
            self.assertIn(QEMU_ASSERTION, result.stdout)


def running_qemu_dut():
    """A mock DUT whose emulator is still running."""
    dut = mock.Mock(spec=["expect", "write", "qemu"])
    dut.qemu.wait.side_effect = subprocess.TimeoutExpired("qemu", 0)
    return dut


class BoardTransportTests(unittest.TestCase):
    def test_qemu_waits_for_boot_before_probing(self):
        dut = running_qemu_dut()
        dut.expect.side_effect = [[line] for line in BOOT_LINES]
        original_expect, original_write = dut.expect, dut.write
        fixture = console_pytest.console.__wrapped__(dut)
        next(fixture)
        self.assertEqual(original_write.call_args_list[0], mock.call(console_pytest.BUILD_ID_REQUEST))
        self.assertEqual(original_expect.call_count, 5)
        fixture.close()

    def test_qemu_boot_patterns_match_a_real_boot_transcript(self):
        transcript = (b"ESP-ROM:esp32s3-20210327\r\nBuild:Mar 27 2021\r\n"
                      b"rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)\r\nI (12) boot: ESP-IDF\r\n"
                      b"I (6529) console: " + console_pytest.qemu_run.LISTENING.encode() + b", 'apps'\r\n"
                      b"RESET_REASON=POWERON\r\nCOREDUMP=none\r\n"
                      b"BUILD_ID=host\r\nIMU_OK quarter=0 quarters=4 sample_ms=20 commit_ms=1580\r\n")

        consumed = [0]

        def expect(patterns, **kwargs):
            """pexpect's way: the earliest match after what earlier calls consumed."""
            patterns = patterns if isinstance(patterns, list) else [patterns]
            found = [match for match in (re.compile(pattern) if isinstance(pattern, bytes) else pattern
                                         for pattern in patterns)
                     for match in [match.search(transcript, consumed[0])] if match]
            self.assertTrue(found, f"no pattern matched the boot transcript: {patterns!r}")
            first = min(found, key=lambda match: match.start())
            consumed[0] = first.end()
            return [first.group(0)]

        dut = running_qemu_dut()
        dut.expect.side_effect = expect
        fixture = console_pytest.console.__wrapped__(dut)
        next(fixture)
        fixture.close()

    def test_board_boot_lines_fail_the_initial_probe(self):
        for line in (b"ESP-ROM:esp32s3-20210327\n",
                     b"rst:0xc (RTC_SW_CPU_RST),boot:0x8\n",
                     b"RESET_REASON=POWERON\n"):
            with self.subTest(line=line):
                dut = mock.Mock(spec=["expect", "write", "serial"])
                dut.serial = object()
                dut.expect.return_value = [line]
                original_write = dut.write
                fixture = console_pytest.console.__wrapped__(dut)
                with self.assertRaisesRegex(AssertionError, "crash or reset"):
                    next(fixture)
                self.assertEqual(original_write.call_args_list[0], mock.call(console_pytest.BUILD_ID_REQUEST))

    def test_board_reset_after_startup_fails_the_exchange(self):
        dut = mock.Mock(spec=["expect", "write", "serial"])
        dut.serial = object()
        original_expect = dut.expect
        original_expect.side_effect = [[b"BUILD_ID=host\n"],
                                       [b"IMU_OK quarter=0 quarters=4 sample_ms=20 commit_ms=1580\n"]]
        fixture = console_pytest.console.__wrapped__(dut)
        shell = next(fixture)
        original_expect.side_effect = None
        for pattern in console_pytest.FORBIDDEN:
            for line in (b"ESP-ROM:esp32s3-20210327\n", b"RESET_REASON=POWERON\n",
                         b"rst:0xc (RTC_SW_CPU_RST),boot:0x8\n", b"assert failed: host\n"):
                if pattern.search(line):
                    original_expect.return_value = [line]
                    with self.assertRaisesRegex(AssertionError, "crash or reset"):
                        shell.exchange(console_pytest.BUILD_ID_REQUEST, console_pytest.BUILD_ID_RE.pattern)
        fixture.close()

    def test_session_port_with_per_test_wrappers(self):
        self.run_session("idf,serial")

    def test_qemu_keeps_plugin_transport(self):
        self.run_session("idf,qemu")

    def run_session(self, services):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "conftest.py").write_text(textwrap.dedent('''
                import queue
                from types import SimpleNamespace
                import pytest
                import serial
                from pytest_embedded_serial import Serial

                import runpy
                pytest_plugins = runpy.run_path(CONFTEST_PATH)["pytest_plugins"]
                events = []

                @pytest.fixture(autouse=True)
                def windows_modem_policy(monkeypatch):
                    import board_serial
                    monkeypatch.setattr(board_serial, "os", SimpleNamespace(name="nt"))

                @pytest.fixture
                def qemu_prog_path():
                    return None

                @pytest.fixture
                def qemu_extra_args():
                    return None

                class FakeSerial(serial.SerialBase):
                    def __setattr__(self, name, value):
                        if name in ("dtr", "rts"):
                            events.append((name, value))
                        super().__setattr__(name, value)

                    def _reconfigure_port(self, **kwargs):
                        pass

                    def _update_dtr_state(self):
                        pass

                    def _update_rts_state(self):
                        pass

                    def open(self):
                        events.append(("open", self.dtr, self.rts))
                        self.is_open = True

                    def close(self):
                        if self.is_open:
                            events.append(("close", self.dtr, self.rts))
                            self.is_open = False

                    def read_all(self):
                        return b""

                serial.Serial = FakeSerial

                def serial_for_url(port, **kwargs):
                    connection = FakeSerial(**kwargs)
                    connection.port = port
                    connection.open()
                    return connection

                serial.serial_for_url = serial_for_url

                @pytest.fixture
                def msg_queue():
                    return queue.Queue()

                @pytest.fixture
                def app():
                    return SimpleNamespace()

                @pytest.fixture
                def _fixture_classes_and_options(msg_queue, embedded_services):
                    if "qemu" in embedded_services:
                        return SimpleNamespace(classes={}, kwargs={})
                    return SimpleNamespace(classes={"serial": Serial},
                        kwargs={"serial": {"port": "FAKE", "baud": Serial.DEFAULT_BAUDRATE,
                                           "msg_queue": msg_queue}})

                @pytest.fixture(scope="session", autouse=True)
                def verify_closed(request):
                    yield
                    if "qemu" in request.config.getoption("embedded_services"):
                        assert events == []
                    else:
                        assert [event for event in events if event[0] == "close"] == [("close", False, False)]
            ''').replace("CONFTEST_PATH", repr(str(ROOT / "launcher/test/device/conftest.py"))))
            (path / "test_session.py").write_text(textwrap.dedent('''
                from conftest import events

                connections = []
                wrappers = []

                def test_first(serial):
                    connections.append(serial.proc)
                    wrappers.append(serial)
                    assert [event for event in events if event[0] == "open"] == [("open", False, False)]
                    opened = events.index(("open", False, False))
                    assert ("dtr", False) in events[:opened]
                    assert ("rts", False) in events[:opened]

                def test_second(serial):
                    assert serial is not wrappers[0]
                    assert serial.proc is connections[0]
                    assert serial.proc.is_open
                    assert len([event for event in events if event[0] == "open"]) == 1
                    assert not any(event[0] == "close" for event in events)

                def test_third(serial):
                    assert serial.proc is connections[0]
                    assert len([event for event in events if event[0] == "open"]) == 1
            '''))
            if "qemu" in services:
                (path / "test_session.py").write_text('''
def test_plugin_transport(serial):
    assert serial is None
''')
            import os
            env = dict(os.environ, PYTHONPATH=str(ROOT / "launcher/test/device"))
            result = subprocess.run([sys.executable, "-m", "pytest", "-q", str(path),
                                     "--embedded-services=" + services],
                                    cwd=path, env=env, capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

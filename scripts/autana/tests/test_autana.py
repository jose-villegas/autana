"""Dispatch and console-routing tests for scripts/autana/autana.py. No
hardware and no real device.py process: every device-touching call is
mocked at the subprocess boundary, or at send() (autana's own thin wrapper
around one `device.py send` call), for the commands built on top of it. See
scripts/device/tests/test_device.py and launcher/tools/tests/test_screenshot.py
for device.py's and the wire protocol's own coverage.

    python -m unittest discover -s scripts/autana/tests
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "device" / "tests"))
import isolation  # noqa: E402,F401  (first: keeps the suite out of real records)
import contextlib
import getpass
import io
import json
import socket
import os
import tempfile
import unittest
from unittest import mock

EXAMPLE_PREFIX = "EXAMPLE"

AUTANA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AUTANA))
import autana  # noqa: E402


sys.path.insert(0, str(AUTANA.parent / "device"))
import device_lock  # noqa: E402

# The real one, for the tests that run device.py's verbs in this process.
DEVICE_HERE = autana.device_here
# device.py itself, under the isolation above: a temporary lock store, and no real port.
DEVICE = autana.device_module()


def setUpModule():
    """Most tests here check the command a device.py verb is sent as a
    child; the in-process run is off for them, and on where a test asks."""
    patcher = mock.patch.object(autana, "device_here", return_value=None)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class SuiteListTests(unittest.TestCase):
    REPLIES = [
        "RUNSUITE_SUITE name=host_runner on_request=1 skip_reason=fixture uses host precision = reference input",
        "RUNSUITE_SUITE name=device_runner on_request=0",
        "RUNSUITE_END count=2",
    ]
    ROWS = [
        {"name": "device_runner", "on_request": False},
        {"name": "host_runner", "on_request": True, "skip_reason": "fixture uses host precision = reference input"},
    ]

    def test_suite_list_text_and_json(self):
        for args in ([], ["--json"]):
            with self.subTest(args=args), mock.patch.object(autana, "send", return_value=(0, self.REPLIES)) as send:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(autana.suite_list(args), 0)
                if args:
                    self.assertEqual(json.loads(out.getvalue()), {"suites": self.ROWS})
                else:
                    self.assertIn("  device_runner\n", out.getvalue())
                    self.assertIn("  host_runner [skipped: fixture uses host precision = reference input]\n",
                                  out.getvalue())
                send.assert_called_once_with("RUNSUITE ?", reply="RUNSUITE_", until=["RUNSUITE_END"])


def busy_status(owner="someone-else@0001", port="COM3"):
    """`device.py status --json` with one board that `owner` holds."""
    return json.dumps({"boards": [{
        "board": "90:70:69:FE:A3:08", "port": port, "state": "held",
        "holder": {"owner": owner, "purpose": "autana screenshot"}, "since": 1000,
        "estimated_free": None, "lapsed": None, "waiting": []}]})


@contextlib.contextmanager
def project_call(git_output=None):
    with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
         mock.patch.object(autana, "call_device", return_value=0) as called, \
         (mock.patch.object(autana, "git", return_value=git_output)
          if git_output is not None else contextlib.nullcontext()):
        yield called


def forwarded_command(handler, args, git_output=None):
    """The device command `handler` builds from `args`."""
    with project_call(git_output) as called:
        handler(args)
    return called.call_args[0][0]


def value_after(command, flag):
    return command[command.index(flag) + 1]


@contextlib.contextmanager
def sent_reply(result):
    with mock.patch.object(autana, "send", return_value=result) as sent, mock.patch("builtins.print"):
        yield sent


@contextlib.contextmanager
def status_command(argv, environ, handler):
    with mock.patch.dict(autana.os.environ, environ), \
         mock.patch.dict(autana.COMMANDS, {"status": handler}), \
         mock.patch.object(autana.sys, "argv", ["autana", *argv]):
        yield


def run_main(argv, environ=None, handler=None):
    handler = handler or mock.Mock(return_value=0)
    with status_command(argv, environ or {}, handler), \
         mock.patch.object(autana, "device_tool", return_value=Path("device.py")):
        with unittest.TestCase().assertRaises(SystemExit) as stop:
            autana.main()
    return stop.exception.code, handler


@contextlib.contextmanager
def project_directory():
    with tempfile.TemporaryDirectory() as directory:
        marker = Path(directory) / autana.PROJECT_MARKER
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        yield directory


@contextlib.contextmanager
def user_identity(environ, **user):
    with mock.patch.dict(autana.os.environ, environ, clear=True), \
         mock.patch.object(getpass, "getuser", **user), \
         mock.patch.object(device_lock, "host_identity", return_value="devbox"), \
         mock.patch.object(autana.os, "getpid", return_value=4242):
        yield


@contextlib.contextmanager
def device_call(status):
    with mock.patch.object(autana, "capture_device", return_value=status), \
         mock.patch.object(autana, "call_device", return_value=0) as called:
        yield called


@contextlib.contextmanager
def without_environment(key):
    environ = {name: value for name, value in autana.os.environ.items() if name != key}
    with mock.patch.dict(autana.os.environ, environ, clear=True):
        yield


class SendCommandBuildingTests(unittest.TestCase):
    """send() is the one place that actually shells out to `device.py send`;
    every device-verb command (freeze, touch, tune, ...) goes through it,
    so its own command-building is worth pinning once, directly."""

    def setUp(self):
        status = mock.Mock(stdout='{"boards": []}', stderr="", returncode=0)
        answered = mock.Mock(stdout="TUNE_OK launcher.ridge_trail=200\n", stderr="", returncode=0)
        self.calls = []

        def fake_run(command, **unused_kwargs):
            self.calls.append(command)
            return status if "status" in command else answered

        patcher = mock.patch.object(autana, "capture_device", side_effect=fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def last_send_command(self):
        return self.calls[-1]

    def test_the_default_reply_adds_no_reply_or_until_flags(self):
        autana.send("TUNE")
        command = self.last_send_command()
        self.assertIn("send", command)
        self.assertIn("TUNE", command)
        self.assertNotIn("--reply", command)
        self.assertNotIn("--optional", command)
        self.assertNotIn("--seconds", command)

    def test_a_non_default_reply_adds_reply_and_until(self):
        autana.send("BUILDID", reply="BUILD_ID")
        command = self.last_send_command()
        self.assertEqual(command[command.index("--reply") + 1], "BUILD_ID")
        self.assertEqual(command[command.index("--until") + 1], "BUILD_ID")

    def test_an_explicit_until_list_overrides_the_reply_default(self):
        """An app's own command (forward()) ends on either of two lines,
        not one, a multi-line reply's _END, or its _ERR."""
        autana.send("EXAMPLE status", reply="EXAMPLE", until=["EXAMPLE_END", "EXAMPLE_ERR"])
        command = self.last_send_command()
        untils = [command[i + 1] for i, word in enumerate(command) if word == "--until"]
        self.assertEqual(untils, ["EXAMPLE_END", "EXAMPLE_ERR"])

    def test_optional_and_seconds_are_forwarded(self):
        autana.send("TOUCH down 1 2", reply="TOUCH", optional=True, seconds=0.5)
        command = self.last_send_command()
        self.assertIn("--optional", command)
        self.assertEqual(command[command.index("--seconds") + 1], "0.5")

    def test_a_busy_board_sends_nothing(self):
        busy = mock.Mock(stdout=busy_status())
        with mock.patch.object(autana, "capture_device", return_value=busy):
            code, replies = autana.send("TUNE")
        self.assertEqual(code, autana.EXIT_BUSY)
        self.assertEqual(replies, [])

    def test_the_short_fail_fast_wait_is_used_by_default(self):
        with without_environment(autana.WAIT_ENV):
            autana.send("TUNE")
        command = self.last_send_command()
        self.assertEqual(command[command.index("--wait") + 1], str(autana.SEND_WAIT_S))

    def test_the_global_wait_replaces_the_short_fail_fast_wait(self):
        with mock.patch.dict(autana.os.environ, {autana.WAIT_ENV: "90"}):
            autana.send("TUNE")
        command = self.last_send_command()
        self.assertEqual(command[command.index("--wait") + 1], "90")

    def test_a_busy_board_is_waited_for_under_the_global_wait(self):
        busy = mock.Mock(stdout=busy_status(), stderr="", returncode=0)
        with mock.patch.dict(autana.os.environ, {autana.WAIT_ENV: "3600"}), \
             mock.patch.object(autana, "capture_device", return_value=busy) as run:
            code, unused_replies = autana.send("TUNE")
        self.assertEqual(code, 0)
        command = run.call_args[0][0]
        self.assertIn("send", command)
        self.assertEqual(command[command.index("--wait") + 1], "3600")


class BoardHolderTests(unittest.TestCase):
    """board_holder() reads `device.py status --json`, pinned here from a
    real store's own status entry."""

    BOARD = "90:70:69:FE:A3:08"

    def status_output(self, holder_pid, owner="killed@0pac", port="COM3"):
        with tempfile.TemporaryDirectory() as root:
            store = device_lock.LockStore(root, is_alive=lambda pid: pid == 1)
            device_lock.write_json(store.lock_path(self.BOARD), {
                "acquired_at": store.now(), "board": self.BOARD, "heartbeat_at": store.now(),
                "expected_build_id": "", "host": device_lock.host_identity(), "kind": "screenshot",
                "owner": owner, "pid": holder_pid, "purpose": "autana screenshot",
                "token": "old",
            })
            entry = device_lock.status_entry(store, self.BOARD, port, durations={})
        return json.dumps({"boards": [entry]})

    def holder_seen(self, status_text):
        with mock.patch.object(autana, "capture_device", return_value=mock.Mock(stdout=status_text)):
            return autana.board_holder()

    def test_a_lock_whose_holder_died_does_not_make_the_board_busy(self):
        self.assertEqual(self.holder_seen(self.status_output(holder_pid=99)), "")

    def test_a_lock_whose_holder_lives_still_makes_the_board_busy(self):
        self.assertEqual(self.holder_seen(self.status_output(holder_pid=1)),
                         "held by killed@0pac for autana screenshot")

    def test_a_lock_this_autana_holds_is_not_somebody_else_s(self):
        self.assertEqual(self.holder_seen(self.status_output(1, owner=autana.owner())), "")

    def test_a_held_board_that_is_not_plugged_in_blocks_nothing(self):
        self.assertEqual(self.holder_seen(self.status_output(holder_pid=1, port=None)), "")

    def test_the_named_board_is_judged_even_off_usb(self):
        named_off_usb = self.status_output(holder_pid=1, port=None)
        with mock.patch.dict(autana.os.environ, {autana.BOARD_ENV: self.BOARD}):
            self.assertEqual(self.holder_seen(named_off_usb),
                             "held by killed@0pac for autana screenshot")

    def test_with_two_boards_plugged_and_none_named_device_py_decides(self):
        held = json.loads(self.status_output(holder_pid=1))["boards"][0]
        free = dict(held, board="90:70:69:FE:B1:22", port="COM7", state="unlocked", holder=None)
        self.assertEqual(self.holder_seen(json.dumps({"boards": [held, free]})), "")


class BorrowedConsoleTests(unittest.TestCase):
    def test_live_dead_and_missing_token_use_inprocess_validation(self):
        for token, live in (("live", True), ("dead", False), ("", False)):
            with self.subTest(token=token), \
                    mock.patch.dict(os.environ, {autana.TOKEN_ENV: token}), \
                    mock.patch.object(autana, "capture_device", return_value=mock.Mock(stdout=busy_status())), \
                    mock.patch.object(autana, "call_device") as call, \
                    mock.patch.object(autana.device_module().device_lock, "LockStore") as store:
                store.return_value.check_token.return_value = live
                result = autana.board_holder()
                self.assertEqual(bool(result), not live)
                self.assertEqual(store.return_value.check_token.call_count, int(bool(token)))
                if token:
                    store.return_value.check_token.assert_called_once_with("90:70:69:FE:A3:08", token)
                call.assert_not_called()

    def test_wait_caps_only_when_requested(self):
        for cap in (None, "0", "3"):
            environment = {name: value for name, value in os.environ.items() if name != autana.WAIT_ENV}
            if cap is not None:
                environment[autana.WAIT_ENV] = cap
            with mock.patch.dict(os.environ, environment, clear=True), project_call() as call:
                self.assertEqual(autana.lock_wait([]), 0)
            command = call.call_args.args[0]
            self.assertIn("wait-free", command)
            self.assertEqual("--cap" in command, cap is not None)
            if cap is not None:
                self.assertEqual(value_after(command, "--cap"), cap)

    def test_token_validation_rejects_empty_and_whitespace(self):
        for token in ("", " ", "two words"):
            code, called = run_main(["--lock-token", token, "status"])
            self.assertNotEqual(code, 0)
            called.assert_not_called()



class DeviceVerbCommandTests(unittest.TestCase):
    """freeze/resume/step/touch/imu: each is a thin line-builder over
    send(), so the contract worth pinning is what line, reply and mode each
    one asks send() for."""

    def test_freeze_sends_the_bare_verb(self):
        with sent_reply((0, ["FREEZE_STATE frozen=1 steps=0"])) as sent:
            code = autana.freeze([])
        sent.assert_called_once_with("FREEZE", reply="FREEZE_STATE")
        self.assertEqual(code, 0)

    def test_freeze_rejects_arguments(self):
        with self.assertRaises(SystemExit):
            autana.freeze(["extra"])

    def test_resume_sends_the_bare_verb(self):
        with sent_reply((0, [])) as sent:
            autana.resume([])
        sent.assert_called_once_with("RESUME", reply="FREEZE_STATE")

    def test_step_with_no_count_sends_a_bare_step(self):
        with sent_reply((0, [])) as sent:
            autana.step([])
        sent.assert_called_once_with("STEP", reply="FREEZE_STATE")

    def test_step_with_a_count_appends_it(self):
        with sent_reply((0, [])) as sent:
            autana.step(["5"])
        sent.assert_called_once_with("STEP 5", reply="FREEZE_STATE")

    def test_step_rejects_a_non_numeric_count(self):
        with self.assertRaises(SystemExit):
            autana.step(["five"])

    def test_step_rejects_more_than_one_argument(self):
        with self.assertRaises(SystemExit):
            autana.step(["5", "6"])

    def test_touch_passes_its_arguments_through_and_is_optional(self):
        with sent_reply((0, [])) as sent:
            autana.touch(["down", "10", "20"])
        sent.assert_called_once_with("TOUCH down 10 20", reply="TOUCH",
                                     optional=True, seconds=0.5)

    def test_touch_rejects_a_state_word_that_is_not_down_or_up(self):
        with self.assertRaises(SystemExit):
            autana.touch(["sideways", "1", "2"])

    def test_touch_rejects_non_integer_coordinates(self):
        with self.assertRaises(SystemExit):
            autana.touch(["down", "x", "2"])

    def test_imu_passes_its_arguments_through_and_is_optional(self):
        with sent_reply((0, [])) as sent:
            autana.imu(["100", "-200", "16384"])
        sent.assert_called_once_with("IMU 100 -200 16384", reply="IMU",
                                     optional=True, seconds=0.5)

    def test_imu_rejects_a_non_integer_axis(self):
        with self.assertRaises(SystemExit):
            autana.imu(["1", "two", "3"])

    def test_tap_sends_the_default_screenshot_point_in_the_panel_frame(self):
        with sent_reply((0, [])) as sent:
            autana.tap(["10", "20"])
        sent.assert_called_once_with("TAP 347 10", reply="TAP", until=["TAP_OK"])

    def test_press_turns_its_point_and_keeps_its_duration(self):
        with sent_reply((0, [])) as sent:
            autana.press(["10", "20", "300"])
        sent.assert_called_once_with("PRESS 347 10 300", reply="PRESS", until=["PRESS_OK"])

    def test_drag_turns_both_points_and_keeps_its_duration(self):
        with sent_reply((0, [])) as sent:
            autana.drag(["0", "0", "447", "367", "200"])
        sent.assert_called_once_with("DRAG 367 0 0 447 200", reply="DRAG", until=["DRAG_OK"])

    def test_tap_refuses_a_point_outside_the_screenshot_without_sending(self):
        with mock.patch.object(autana, "send") as sent, self.assertRaises(SystemExit) as raised:
            autana.tap(["448", "0"])
        sent.assert_not_called()
        self.assertIn("outside the 448 x 368 screenshot", str(raised.exception.code))

    def test_drag_requires_its_duration(self):
        with self.assertRaises(SystemExit):
            autana.drag(["1", "2", "3", "4"])

    def test_button_waits_for_the_board_to_answer(self):
        with mock.patch.object(autana, "send", return_value=(0, ["BUTTON_OK"])) as sent, \
             mock.patch("builtins.print") as printed:
            autana.button(["power", "long"])
        sent.assert_called_once_with("BUTTON power long", reply="BUTTON",
                                     until=["BUTTON_OK", "BUTTON_ERR"])
        printed.assert_called_once_with("BUTTON_OK")

    def test_apps_waits_for_the_complete_listing(self):
        with mock.patch.object(autana, "send", return_value=(0, ["APPS name=Star Chart running=0", "APPS_END"])) as sent, \
             mock.patch("builtins.print") as printed:
            autana.apps([])
        sent.assert_called_once_with("APPS", reply="APPS", until=["APPS_END"])
        printed.assert_called_once_with("APPS name=Star Chart running=0")

    def test_open_sends_the_app_name(self):
        with sent_reply((0, ["OPEN_OK name=Star Chart"])) as sent:
            autana.open_app(["star"])
        sent.assert_called_once_with("OPEN star", reply="OPEN")


class ScreenshotCommandTests(unittest.TestCase):
    """autana screenshot goes straight to `device.py screenshot`, not
    through send(), see device.py's own screenshot() for the capture and
    decode this only triggers."""

    def test_builds_the_device_screenshot_invocation_with_out(self):
        status = mock.Mock(stdout="")
        with device_call(status) as called:
            code = autana.screenshot(["-o", "out.png"])
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertIn("screenshot", command)
        self.assertEqual(command[command.index("--out") + 1], "out.png")

    def test_no_path_omits_out(self):
        status = mock.Mock(stdout="")
        with device_call(status) as called:
            autana.screenshot([])
        command = called.call_args[0][0]
        self.assertNotIn("--out", command)

    def test_as_shown_is_forwarded_to_device(self):
        status = mock.Mock(stdout="")
        with device_call(status) as called:
            autana.screenshot(["--as-shown"])
        self.assertIn("--as-shown", called.call_args[0][0])

    def test_framebuffer_is_forwarded_to_device(self):
        status = mock.Mock(stdout="")
        with device_call(status) as called:
            autana.screenshot(["--framebuffer"])
        self.assertIn("--framebuffer", called.call_args[0][0])

    def test_screenshot_views_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit):
            autana.screenshot(["--as-shown", "--framebuffer"])

    def test_unrecognised_flags_are_rejected(self):
        with self.assertRaises(SystemExit):
            autana.screenshot(["bogus"])

    def test_frames_primes_then_freezes_and_steps_between_captures(self):
        events = []
        status = mock.Mock(stdout="")

        def capture(command):
            events.append("capture " + (command[command.index("--out") + 1] if "--out" in command else ""))
            return 0

        def sent(line, **kwargs):
            events.append(line)
            return 0, []

        with mock.patch.object(autana, "capture_device", return_value=status), \
             mock.patch.object(autana, "call_device", side_effect=capture), \
             mock.patch.object(autana, "send", side_effect=sent), mock.patch("builtins.print"):
            code = autana.screenshot(["--frames", "3", "-o", "cap"])
        self.assertEqual(code, 0)
        self.assertEqual(events[1:], ["FREEZE", "capture cap-00", "STEP", "capture cap-01", "STEP",
                                      "capture cap-02", "RESUME"])
        self.assertTrue(events[0].startswith("capture "), "one capture before freezing primes band mode")

    def test_frames_needs_a_positive_count_and_a_path(self):
        for args in (["--frames", "0", "-o", "cap"], ["--frames", "x", "-o", "cap"], ["--frames", "3"]):
            with self.assertRaises(SystemExit):
                autana.screenshot(list(args))

    def test_a_busy_board_is_refused_without_calling_device(self):
        busy = mock.Mock(stdout=busy_status())
        with mock.patch.object(autana, "capture_device", return_value=busy), \
             mock.patch.object(autana, "call_device") as called:
            code = autana.screenshot([])
        self.assertEqual(code, autana.EXIT_BUSY)
        called.assert_not_called()

    def test_a_busy_board_is_waited_for_under_the_global_wait(self):
        busy = mock.Mock(stdout=busy_status())
        with mock.patch.dict(autana.os.environ, {autana.WAIT_ENV: "3600"}), \
             mock.patch.object(autana, "capture_device", return_value=busy), \
             mock.patch.object(autana, "call_device", return_value=0) as called:
            code = autana.screenshot([])
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--wait") + 1], "3600")

    def test_an_unknown_flag_is_named_and_rejected(self):
        status = mock.Mock(stdout="")
        with mock.patch.object(autana, "capture_device", return_value=status), \
             mock.patch.object(autana, "call_device", return_value=0) as called, \
             self.assertRaises(SystemExit) as caught:
            autana.screenshot(["--owner", "delegate-1"])
        self.assertEqual(str(caught.exception), "autana screenshot: unknown flag --owner")
        called.assert_not_called()


class PopValueTests(unittest.TestCase):
    """pop_value() is the one flag-with-a-value stripper every board
    command's own parsing is built on."""

    def test_absent_flag_leaves_args_untouched(self):
        value, rest = autana.pop_value(["a", "b"], "--owner")
        self.assertIsNone(value)
        self.assertEqual(rest, ["a", "b"])

    def test_present_flag_is_removed_with_its_value(self):
        value, rest = autana.pop_value(["suite", "--owner", "sam", "30"], "--owner")
        self.assertEqual(value, "sam")
        self.assertEqual(rest, ["suite", "30"])

    def test_a_flag_with_no_value_is_a_usage_error(self):
        with self.assertRaises(SystemExit):
            autana.pop_value(["suite", "--owner"], "--owner")


class OwnerTests(unittest.TestCase):
    """owner() is the one place a board command's lock identity comes from:
    the global `--owner` first (with this process's own pid still appended,
    so two shells sharing the label don't see each other's lock as
    theirs), else "<user>@<host>:<pid>", no git, no worktree, so it works
    the same whether or not this process is anywhere near a project."""

    def test_the_global_owner_wins_but_keeps_the_pid(self):
        with mock.patch.dict(autana.os.environ, {autana.OWNER_ENV: "env-owner"}), \
             mock.patch.object(getpass, "getuser", side_effect=AssertionError("unused")), \
             mock.patch.object(autana.os, "getpid", return_value=4242):
            self.assertEqual(autana.owner(), "env-owner:4242")

    def test_the_shape_is_user_at_host_colon_pid(self):
        with user_identity({}, return_value="sam"):
            self.assertEqual(autana.owner(), "sam@devbox:4242")

    def test_a_callers_autana_device_owner_is_ignored(self):
        with user_identity({"AUTANA_DEVICE_OWNER": "ci-7"}, return_value="sam"):
            self.assertEqual(autana.owner(), "sam@devbox:4242")

    def test_getpass_failure_falls_back_to_user(self):
        with user_identity({}, side_effect=OSError("no username")):
            self.assertEqual(autana.owner(), "user@devbox:4242")


class DeviceCommandTests(unittest.TestCase):
    """device_command() is where every board command's `--owner`/`--wait`
    actually reach `device.py`, filled in one place ahead of the subcommand
    word, in place of a flag every command used to parse for itself."""

    def setUp(self):
        patcher = mock.patch.object(autana, "device_tool", return_value=Path("device.py"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_owner_precedes_the_subcommand(self):
        command = autana.device_command("status")
        self.assertEqual(command[command.index("--owner") + 1], autana.owner())
        self.assertLess(command.index("--owner"), command.index("status"))

    def test_no_wait_is_added_by_default(self):
        with without_environment(autana.WAIT_ENV):
            command = autana.device_command("status")
        self.assertNotIn("--wait", command)

    def test_the_global_wait_is_forwarded(self):
        with mock.patch.dict(autana.os.environ, {autana.WAIT_ENV: "45"}):
            command = autana.device_command("status")
        self.assertEqual(command[command.index("--wait") + 1], "45")
        self.assertLess(command.index("--wait"), command.index("status"))

    def test_a_callers_own_wait_is_used_when_the_environment_gives_none(self):
        with without_environment(autana.WAIT_ENV):
            command = autana.device_command("send", wait=5)
        self.assertEqual(command[command.index("--wait") + 1], "5")

    def test_a_callers_own_wait_wins_over_the_environment(self):
        with mock.patch.dict(autana.os.environ, {autana.WAIT_ENV: "90"}):
            command = autana.device_command("send", wait=5)
        self.assertEqual(command[command.index("--wait") + 1], "5")


class BoardCommandSpawnTests(unittest.TestCase):
    """A command that never builds or flashes starts no process when this
    Python has pyserial: device.py's verb runs in this one. Without pyserial
    it starts device.py alone, never ESP-IDF's lookup, a dozen git calls, a
    second or more each on a loaded Windows machine."""

    BOARD_COMMANDS = (["devices", "--json"], ["status", "--json"], ["status"], ["lock", "release", "token"],
                      ["lock", "wait"])

    def setUp(self):
        patcher = mock.patch.object(autana, "device_here", DEVICE_HERE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def spawns(self, run, pyserial):
        """What `run` started (device.py children, then every other process)
        and the device.py verbs it ran in this process."""
        device = mock.Mock()
        device.return_value.wait.return_value = 0
        device.return_value.poll.return_value = 0
        device.return_value.returncode = 0
        device.return_value.communicate.return_value = (json.dumps({"boards": []}), "")
        here = mock.Mock(IN_PROCESS_VERBS=DEVICE.IN_PROCESS_VERBS)
        here.main.side_effect = lambda argv: print(json.dumps({"boards": []})) or 0
        spec = mock.Mock() if pyserial else None
        with mock.patch.object(autana, "launch_process_tree", device), \
             mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "device_module", return_value=here), \
             mock.patch.object(autana.importlib.util, "find_spec", return_value=spec), \
             mock.patch("subprocess.Popen", side_effect=OSError("no other process")) as other, \
             mock.patch("builtins.print"):
            run()
        return device.call_args_list, other.call_args_list, [call.args[0] for call in here.main.call_args_list]

    def main_spawns(self, argv, pyserial):
        with mock.patch.object(autana.sys, "argv", ["autana", *argv]):
            return self.spawns(lambda: self.assertRaises(SystemExit, autana.main), pyserial)

    def test_board_commands_start_no_process_with_pyserial(self):
        for argv in self.BOARD_COMMANDS:
            with self.subTest(argv=argv):
                device, other, ran = self.main_spawns(argv, pyserial=True)
                self.assertEqual((device, other), ([], []))
                self.assertEqual(len(ran), 1)
                self.assertEqual(ran[0][:2], ["--owner", autana.owner()])

    def test_board_commands_start_device_py_alone_without_pyserial(self):
        for argv in self.BOARD_COMMANDS:
            with self.subTest(argv=argv):
                device, other, ran = self.main_spawns(argv, pyserial=False)
                self.assertEqual((len(device), other, ran), (1, [], []))
                self.assertEqual(device[0].args[0][0], autana.sys.executable)

    def test_records_busy_check_starts_no_process(self):
        for pyserial, children in ((True, 0), (False, 1)):
            with self.subTest(pyserial=pyserial), without_environment(autana.WAIT_ENV):
                device, other, ran = self.spawns(autana.refused_as_busy, pyserial)
                self.assertEqual((len(device), other, len(ran)), (children, [], 1 - children))


@unittest.skipIf(autana.importlib.util.find_spec("serial") is None, "pyserial is not installed here")
class DeviceHereTests(unittest.TestCase):
    """device.py's own main() run in this process, against the test lock store."""

    def here(self, *args):
        with mock.patch.object(DEVICE, "plugged_boards", return_value=[]), \
             without_environment(autana.WAIT_ENV):
            done = DEVICE_HERE(*args, capture=True)
            self.assertNotIn(autana.WAIT_ENV, autana.os.environ, "device.py's --wait stays in device.py")
        return done

    def test_status_json_prints_the_boards(self):
        status, out, _ = self.here("status", "--json")
        self.assertEqual(status, 0)
        self.assertIn("boards", json.loads(out))

    def test_a_bad_flag_exits_as_argparse_would(self):
        status, _, err = self.here("status", "--no-such-flag")
        self.assertEqual(status, 2)
        self.assertIn("--no-such-flag", err)

    def test_a_verb_that_holds_a_lock_runs_as_a_child(self):
        self.assertIsNone(DEVICE_HERE("take"))

    def test_a_system_exit_says_its_message_and_exits_1(self):
        def main(argv):
            raise SystemExit("device: the lock store is unreadable")

        with mock.patch.object(DEVICE, "main", side_effect=main):
            self.assertEqual(DEVICE_HERE("status", capture=True), (1, "", "device: the lock store is unreadable\n"))
        with mock.patch.object(DEVICE, "main", side_effect=SystemExit(None)):
            self.assertEqual(DEVICE_HERE("status")[0], 0)


def make_project(root):
    marker = Path(root) / autana.PROJECT_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return Path(root)


class ProjectResolutionTests(unittest.TestCase):
    """resolve_project(), no git, no worktree, no upward search: the
    project the environment names, or the current directory itself, like
    `make -C`. Either way it must carry PROJECT_MARKER."""

    def test_no_project_uses_the_current_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            make_project(directory)
            with mock.patch.dict(autana.os.environ), \
                 mock.patch.object(autana.Path, "cwd", return_value=Path(directory)):
                autana.os.environ.pop(autana.PROJECT_ENV, None)
                self.assertEqual(autana.resolve_project(), str(Path(directory).resolve()))

    def test_an_explicit_project_is_used_as_is(self):
        with tempfile.TemporaryDirectory() as directory:
            make_project(directory)
            with mock.patch.dict(autana.os.environ, {autana.PROJECT_ENV: directory}):
                self.assertEqual(autana.resolve_project(), str(Path(directory).resolve()))

    def test_a_subfolder_given_explicitly_is_not_searched_upward(self):
        with tempfile.TemporaryDirectory() as directory:
            make_project(directory)
            sub = Path(directory) / "sub"
            sub.mkdir()
            with mock.patch.dict(autana.os.environ, {autana.PROJECT_ENV: str(sub)}), \
                 self.assertRaises(SystemExit) as caught:
                autana.resolve_project()
            self.assertIn("--project", str(caught.exception))

    def test_the_current_directory_not_a_project_is_refused_naming_project(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(autana.os.environ), \
                 mock.patch.object(autana.Path, "cwd", return_value=Path(directory)), \
                 self.assertRaises(SystemExit) as caught:
                autana.os.environ.pop(autana.PROJECT_ENV, None)
                autana.resolve_project()
            self.assertIn("--project", str(caught.exception))


class RunCommandTests(unittest.TestCase):
    """run_command() applies the global flags for one call and restores the
    environment after it."""

    def test_the_flags_hold_for_the_call_only(self):
        seen = {}

        def handler(args):
            seen["args"] = args
            seen["wait"] = autana.os.environ.get(autana.WAIT_ENV)
            return 0

        with mock.patch.dict(autana.os.environ):
            autana.os.environ.pop(autana.WAIT_ENV, None)
            autana.run_command(handler, ["dev", "--quiet"], flags={"--wait": "7"})
            after = autana.os.environ.get(autana.WAIT_ENV)
        self.assertEqual(seen, {"args": ["dev", "--quiet"], "wait": "7"})
        self.assertIsNone(after)


class FlashCommandTests(unittest.TestCase):
    def test_perf_scope_is_forwarded(self):
        with project_call(git_output="") as called:
            autana.flash(["diag", "--quiet", "--perf-scope"])
        command = called.call_args[0][0]
        self.assertIn("--perf-scope", command)

    def test_no_variant_flashes_dev(self):
        with project_call(git_output="") as called, \
             mock.patch("builtins.print"):
            autana.flash(["--quiet"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--variant") + 1], "dev")

    def test_no_perf_scope_flag_is_not_forwarded(self):
        with project_call(git_output="") as called:
            autana.flash(["diag", "--quiet"])
        command = called.call_args[0][0]
        self.assertNotIn("--perf-scope", command)

    def test_hot_tunables_are_forwarded(self):
        self.assertIn("--hot-tunables", forwarded_command(autana.flash, ["diag", "--quiet", "--hot-tunables"]))

    def test_frame_laps_are_forwarded_with_the_perf_scope(self):
        command = forwarded_command(autana.flash, ["diag", "--quiet", "--perf-scope", "--frame-laps"])
        self.assertIn("--frame-laps", command)
        self.assertNotIn("--frame-laps", forwarded_command(autana.flash, ["diag", "--quiet", "--perf-scope"]))

    def test_frame_laps_without_the_perf_scope_are_refused(self):
        with project_call(git_output="") as called, self.assertRaises(SystemExit) as refused:
            autana.flash(["diag", "--quiet", "--frame-laps"])
        self.assertIn("needs --perf-scope", str(refused.exception))
        called.assert_not_called()

    def test_layout_seed_is_forwarded(self):
        with project_call(git_output="") as called:
            autana.flash(["diag", "--quiet", "--layout-seed", "4"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--layout-seed") + 1], "4")

    def test_no_layout_seed_is_not_forwarded(self):
        with project_call(git_output="") as called:
            autana.flash(["diag", "--quiet"])
        self.assertNotIn("--layout-seed", called.call_args[0][0])

    def test_the_owner_is_this_processs_own_name(self):
        with project_call(git_output="") as called:
            autana.flash(["diag", "--quiet"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--owner") + 1], autana.owner())

    def test_an_unknown_flag_is_named_and_rejected(self):
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "git", return_value=""), \
             self.assertRaises(SystemExit) as caught:
            autana.flash(["diag", "--owner", "delegate-1"])
        self.assertEqual(str(caught.exception), "autana flash: unknown flag --owner")

    def test_project_is_resolved_and_used_for_both_the_banner_and_the_flash(self):
        with project_directory() as directory:
            with mock.patch.object(autana, "git", return_value=""), \
                 mock.patch.object(autana, "call_device", return_value=0) as called:
                autana.run_command(autana.flash, ["diag", "--quiet"], flags={"--project": directory})
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--worktree") + 1], str(Path(directory).resolve()))


class BuildCommandTests(unittest.TestCase):
    """autana build: device.py's build half, in this process, taking no
    board and no lock, LockStore and device.py's own command line both
    refuse here."""

    def build(self, *args, code=0):
        device = autana.device_module()
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "git", return_value=""), \
             mock.patch.object(device, "build_worktree", return_value=code) as built, \
             mock.patch.object(device.device_lock, "LockStore",
                               side_effect=AssertionError("lock")), \
             mock.patch.object(autana, "call_device",
                               side_effect=AssertionError("device.py")), \
             mock.patch("builtins.print"):
            returned = autana.build(list(args))
        return returned, built

    def test_each_variant_word_builds_that_variant_and_dev_when_omitted(self):
        for words, variant in (((), "dev"), (("rel",), "release"), (("release",), "release"),
                               (("dev",), "dev"), (("diag",), "diag")):
            with self.subTest(words=words):
                _, built = self.build(*words)
                built.assert_called_once_with("C:/wt", variant, [])

    def test_perf_scope_is_forwarded(self):
        _, built = self.build("diag", "--perf-scope")
        built.assert_called_once_with("C:/wt", "diag", ["--perf-scope"])

    def test_frame_laps_are_forwarded_with_the_perf_scope(self):
        _, built = self.build("diag", "--perf-scope", "--frame-laps")
        built.assert_called_once_with("C:/wt", "diag", ["--frame-laps", "--perf-scope"])

    def test_configure_is_forwarded_to_the_build(self):
        _, built = self.build("rel", "--configure")
        built.assert_called_once_with("C:/wt", "release", ["--configure"])

    def test_hot_tunables_are_forwarded_to_the_build(self):
        _, built = self.build("diag", "--hot-tunables")
        built.assert_called_once_with("C:/wt", "diag", ["--hot-tunables"])

    def test_hot_tunables_on_release_are_refused(self):
        device = autana.device_module()
        with mock.patch.object(device, "build_worktree") as built, self.assertRaises(SystemExit):
            autana.build(["rel", "--hot-tunables"])
        built.assert_not_called()

    def test_layout_seed_is_forwarded_to_the_build(self):
        _, built = self.build("diag", "--layout-seed", "3")
        built.assert_called_once_with("C:/wt", "diag", ["--layout-seed", "3"])

    def test_a_layout_seed_on_a_release_build_is_refused(self):
        device = autana.device_module()
        with mock.patch.object(device, "build_worktree") as built,                 mock.patch.object(autana, "resolve_project", return_value="C:/wt"),                 mock.patch.object(autana, "git", return_value=""),                 mock.patch("builtins.print"), self.assertRaises(SystemExit):
            autana.build(["rel", "--layout-seed", "3"])
        built.assert_not_called()

    def test_a_layout_seed_that_is_not_a_number_is_refused(self):
        device = autana.device_module()
        with mock.patch.object(device, "build_worktree") as built,                 self.assertRaises(SystemExit):
            autana.build(["diag", "--layout-seed", "three"])
        built.assert_not_called()

    def test_the_exit_status_is_the_builds(self):
        self.assertEqual(self.build("dev", code=2)[0], 2)
        self.assertEqual(self.build("dev", code=0)[0], 0)

    def test_a_second_variant_word_is_refused(self):
        device = autana.device_module()
        with mock.patch.object(device, "build_worktree") as built, \
                self.assertRaises(SystemExit):
            autana.build(["dev", "diag"])
        built.assert_not_called()

    def test_an_unknown_variant_is_refused(self):
        device = autana.device_module()
        with mock.patch.object(device, "build_worktree") as built, \
                self.assertRaises(SystemExit):
            autana.build(["qemu"])
        built.assert_not_called()

    def test_project_is_resolved_and_built(self):
        device = autana.device_module()
        with project_directory() as directory:
            with mock.patch.object(autana, "git", return_value=""), \
                 mock.patch.object(device, "build_worktree", return_value=0) as built, \
                 mock.patch("builtins.print"):
                autana.run_command(autana.build, ["dev"], flags={"--project": directory})
            built.assert_called_once_with(str(Path(directory).resolve()), "dev", [])

    def test_diag_check_runs_the_diag_check_script(self):
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "build_diag_check", return_value=0) as checked:
            code = autana.build(["diag", "--check"])
        self.assertEqual(code, 0)
        checked.assert_called_once_with("C:/wt")

    def test_check_without_diag_is_refused(self):
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "build_diag_check") as checked, \
                self.assertRaises(SystemExit):
            autana.build(["dev", "--check"])
        checked.assert_not_called()

    def test_check_with_a_second_word_is_refused(self):
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "build_diag_check") as checked, \
                self.assertRaises(SystemExit):
            autana.build(["diag", "rel", "--check"])
        checked.assert_not_called()

    def test_check_with_perf_scope_is_refused(self):
        """build_diag_check.sh has no --perf-scope of its own; dropping the
        flag silently would build something other than what was asked for."""
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "build_diag_check") as checked, \
                self.assertRaises(SystemExit):
            autana.build(["diag", "--check", "--perf-scope"])
        checked.assert_not_called()


class BuildDiagCheckTests(unittest.TestCase):
    """build_diag_check() shells out to build_diag_check.sh unchanged,
    the ratchet and the diagnostics build, together, no board."""

    def test_runs_the_script_under_git_bash_in_the_worktree(self):
        device = autana.device_module()
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "launcher" / "tools" / "build"
            script.mkdir(parents=True)
            (script / "build_diag_check.sh").write_text("#!/usr/bin/env bash\n")
            with mock.patch.object(device, "git_bash", return_value="bash.exe"), \
                 mock.patch.object(autana.subprocess, "call", return_value=0) as called:
                code = autana.build_diag_check(directory)
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertEqual(command[0], "bash.exe")
        self.assertTrue(command[1].endswith("build_diag_check.sh"))
        self.assertEqual(called.call_args.kwargs["cwd"], directory)

    def test_a_missing_script_is_refused(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(SystemExit):
            autana.build_diag_check(directory)


class MonitorCommandTests(unittest.TestCase):
    """autana monitor forwards to `device.py listen`, which matches the
    capture's own BUILD_ID to a build directory itself when --elf is not
    given; autana no longer guesses an ELF by file mtime."""

    def test_no_elf_given_omits_the_flag_entirely(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as called:
            autana.monitor(["--follow"])
        self.assertNotIn("--elf", called.call_args[0][0])

    def test_an_explicit_elf_is_passed_through_as_is(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as called:
            autana.monitor(["30", "--elf", "mine.elf"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--seconds") + 1], "30.0")
        self.assertEqual(command[command.index("--elf") + 1], "mine.elf")

    def test_elf_with_no_value_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.monitor(["--elf"])

    def test_echo_only_when_stdout_is_a_terminal(self):
        for tty in (False, True):
            with self.subTest(tty=tty), \
                 mock.patch.object(autana.sys.stdout, "isatty", return_value=tty), \
                 mock.patch.object(autana, "close_process_tree"), \
                 mock.patch.object(autana, "launch_process_tree") as started:
                autana.monitor(["--follow"])
            self.assertEqual("--echo" in started.call_args.args[0], tty)

    def test_follow_is_forwarded_without_seconds(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started:
            autana.monitor(["--follow"])
        command = started.call_args.args[0]
        self.assertIn("--follow", command)
        self.assertNotIn("--seconds", command)

    def test_follow_and_seconds_is_a_usage_error(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started, \
             self.assertRaises(SystemExit):
            autana.monitor(["30", "--follow"])
        started.assert_not_called()

    def test_parent_waits_for_child_after_interrupt(self):
        process = mock.Mock()
        process.wait.side_effect = [KeyboardInterrupt, 7]
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree", return_value=process):
            self.assertEqual(autana.monitor(["--follow"]), 7)
        self.assertEqual(process.wait.call_count, 2)

    def test_terminal_without_duration_follows(self):
        with mock.patch.object(autana.sys.stdout, "isatty", return_value=True), \
             mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started:
            autana.monitor([])
        self.assertIn("--follow", started.call_args.args[0])

    def test_pipe_without_duration_reports_usage_code_two(self):
        with mock.patch.object(autana.sys.stdout, "isatty", return_value=False), \
             mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started, \
             self.assertRaises(SystemExit) as caught:
            autana.monitor([])
        self.assertEqual(caught.exception.code, 2)
        started.assert_not_called()

    def test_stream_forces_echo_in_pipe(self):
        with mock.patch.object(autana.sys.stdout, "isatty", return_value=False), \
             mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started:
            autana.monitor(["30", "--stream"])
        self.assertIn("--echo", started.call_args.args[0])

    def test_follow_and_elf_are_forwarded(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started:
            autana.monitor(["--follow", "--elf", "mine.elf"])
        self.assertIn("--follow", started.call_args.args[0])
        self.assertIn("mine.elf", started.call_args.args[0])

    def test_second_interrupt_stops_waiting(self):
        process = mock.Mock()
        process.wait.side_effect = [KeyboardInterrupt, KeyboardInterrupt]
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree", return_value=process):
            self.assertEqual(autana.monitor(["--follow"]), 130)

    def test_an_unknown_flag_is_named_and_rejected(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started, \
             self.assertRaises(SystemExit) as caught:
            autana.monitor(["--follow", "--purpose", "watching a repro"])
        self.assertEqual(str(caught.exception), "autana monitor: unknown flag --purpose")
        started.assert_not_called()

    def test_out_is_forwarded(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started:
            autana.monitor(["--follow", "--out", "capture.log"])
        command = started.call_args.args[0]
        self.assertEqual(command[command.index("--out") + 1], "capture.log")


class ResetCommandTests(unittest.TestCase):
    def test_verbose_reaches_reset_capture(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.reset(["--capture", "--verbose"])
        self.assertIn("--verbose", called.call_args.args[0])

    def test_an_unknown_flag_is_named_and_rejected(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called, \
             self.assertRaises(SystemExit) as caught:
            autana.reset(["--owner", "delegate-1"])
        self.assertEqual(str(caught.exception), "autana reset: unknown flag --owner")
        called.assert_not_called()

    def test_capture_forwards_its_window_to_device(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            code = autana.reset(["--capture", "15"])
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertIn("reset", command)
        self.assertIn("--capture", command)
        self.assertEqual(command[command.index("--seconds") + 1], "15.0")

    def test_capture_without_a_window_leaves_the_default_to_device(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.reset(["--capture"])
        self.assertNotIn("--seconds", called.call_args[0][0])

    def test_window_without_capture_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.reset(["30"])


class SelftestCommandTests(unittest.TestCase):
    def test_verbose_reaches_device(self):
        with project_call() as called:
            autana.selftest(["--verbose"])
        self.assertIn("--verbose", called.call_args.args[0])

    def test_builds_the_device_selftest_invocation(self):
        with project_call() as called:
            code = autana.selftest([])
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertIn("selftest", command)
        self.assertEqual(command[command.index("--worktree") + 1], "C:/wt")
        self.assertNotIn("--max-seconds", command)

    def test_a_seconds_argument_is_forwarded(self):
        with project_call() as called:
            autana.selftest(["120"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--max-seconds") + 1], "120.0")

    def test_an_unknown_flag_is_named_and_rejected(self):
        with project_call() as called, \
             self.assertRaises(SystemExit) as caught:
            autana.selftest(["--owner", "delegate-1"])
        self.assertEqual(str(caught.exception), "autana selftest: unknown flag --owner")
        called.assert_not_called()

    def test_project_is_resolved_and_used(self):
        with project_directory() as directory:
            with mock.patch.object(autana, "call_device", return_value=0) as called:
                autana.run_command(autana.selftest, [], flags={"--project": directory})
            command = called.call_args[0][0]
            self.assertEqual(command[command.index("--worktree") + 1], str(Path(directory).resolve()))

    def test_out_is_forwarded(self):
        """A report script (launcher/tools/device/device_report.sh) needs its own
        capture path, not the command's default `records/`-rooted one."""
        with project_call() as called:
            autana.selftest(["--out", "C:/report/raw.log"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--out") + 1], "C:/report/raw.log")

    def test_out_is_omitted_when_not_given(self):
        with project_call() as called:
            autana.selftest([])
        self.assertNotIn("--out", called.call_args[0][0])

    def test_perf_scope_is_forwarded(self):
        with project_call() as called:
            autana.selftest(["--perf-scope"])
        self.assertIn("--perf-scope", called.call_args[0][0])


class BatchCommandTests(unittest.TestCase):
    def test_verbose_reaches_device(self):
        with project_call() as called:
            autana.batch(["run_gfx_suite", "--verbose"])
        self.assertIn("--verbose", called.call_args.args[0])

    def test_one_suite_defaults_runs_and_is_always_diag(self):
        with project_call() as called:
            code = autana.batch(["run_sand_perf_suite"])
        self.assertEqual(code, 0)
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--suite") + 1], "run_sand_perf_suite")
        self.assertEqual(command[command.index("--runs") + 1], "3")
        self.assertEqual(command[command.index("--variant") + 1], "diag")
        self.assertNotIn("--perf-scope", command)

    def test_several_suites_each_get_their_own_flag(self):
        with project_call() as called:
            autana.batch(["run_sand_perf_suite", "run_gfx_suite", "--runs", "5", "--perf-scope"])
        command = called.call_args[0][0]
        self.assertEqual(command.count("--suite"), 2)
        self.assertEqual(command[command.index("--runs") + 1], "5")
        self.assertIn("--perf-scope", command)

    def test_no_variant_option_exists(self):
        # A suite only exists to run in the diagnostics image; offering a
        # variant choice here would only ever have one real answer.
        with self.assertRaises(SystemExit):
            autana.batch(["run_sand_perf_suite", "--variant", "dev"])

    def test_no_suite_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.batch(["--runs", "3"])

    def test_an_unknown_flag_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.batch(["run_sand_perf_suite", "--bogus"])

    def test_out_is_forwarded(self):
        command = forwarded_command(autana.batch, ["run_sand_perf_suite", "--runs", "1", "--out", "capture.log"])
        self.assertEqual(value_after(command, "--out"), "capture.log")

    def test_expect_build_id_is_forwarded(self):
        command = forwarded_command(autana.batch, ["run_sand_perf_suite", "--expect-build-id", "abc123-diag"])
        self.assertEqual(value_after(command, "--expect-build-id"), "abc123-diag")

    def test_project_is_resolved_and_used(self):
        with project_directory() as directory:
            with mock.patch.object(autana, "call_device", return_value=0) as called:
                autana.run_command(autana.batch, ["run_sand_perf_suite"], flags={"--project": directory})
            command = called.call_args[0][0]
            self.assertEqual(command[command.index("--worktree") + 1], str(Path(directory).resolve()))


class SuiteCommandTests(unittest.TestCase):
    def test_verbose_reaches_device(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "--verbose"])
        self.assertIn("--verbose", called.call_args.args[0])

    def test_an_unknown_flag_is_named_and_rejected(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called, \
             self.assertRaises(SystemExit) as caught:
            autana.suite(["run_gfx_suite", "--owner", "delegate-1"])
        self.assertEqual(str(caught.exception), "autana suite: unknown flag --owner")
        called.assert_not_called()

    def test_out_is_forwarded(self):
        command = forwarded_command(autana.suite, ["run_gfx_suite", "--out", "capture.log"])
        self.assertEqual(value_after(command, "--out"), "capture.log")

    def test_expect_build_id_is_forwarded(self):
        command = forwarded_command(autana.suite, ["run_gfx_suite", "--expect-build-id", "abc123-diag"])
        self.assertEqual(value_after(command, "--expect-build-id"), "abc123-diag")

    def test_each_send_is_forwarded(self):
        lines = ["sound stop all", "sound play tap loop"]
        command = forwarded_command(autana.suite, ["sand", "--send", lines[0], "--send", lines[1]])
        self.assertEqual([command[i + 1] for i, part in enumerate(command) if part == "--send"], lines)

    def test_each_set_is_forwarded(self):
        settings = ["r3d_span.small_max_side=3", "a.b=0x10", "x=010"]
        command = forwarded_command(
            autana.suite, ["run_gfx_suite", *(word for setting in settings for word in ("--set", setting))])
        self.assertEqual([command[i + 1] for i, word in enumerate(command) if word == "--set"], settings)

    def test_a_set_without_a_whole_number_is_refused(self):
        for value in ("r3d_span.small_max_side", "=3", "a.b=three"):
            with self.subTest(value=value), \
                 mock.patch.object(autana, "call_device", return_value=0) as called, \
                 self.assertRaises(SystemExit):
                autana.suite(["run_gfx_suite", "--set", value])
            called.assert_not_called()


class LockCommandTests(unittest.TestCase):
    """status/release/hand/take-back: thin pass-throughs to device.py's own
    lock-level commands."""

    def test_nested_autana_consumes_only_its_own_caller_pid(self):
        probe = """
import json, os, subprocess, sys
from unittest import mock
sys.path.insert(0, sys.argv[1])
import autana
lock = autana.device_module().device_lock
with mock.patch.object(autana, "device_command", side_effect=lambda *args: list(args)), \
     mock.patch.object(autana, "call_device", return_value=0) as called:
    autana.take(["--until-released", "note"])
command = called.call_args.args[0]
seen = {"environment": lock.CALLER_PID_ENV in os.environ,
        "caller": int(command[command.index("--pid") + 1])}
if len(sys.argv) == 3:
    relay = "import subprocess, sys; print(subprocess.check_output(sys.argv[1:], text=True), end='')"
    child = subprocess.check_output(
        [sys.executable, "-c", relay, sys.executable, "-c", sys.argv[2], sys.argv[1], sys.argv[2], "child"],
        text=True, timeout=30)
    seen["child"] = json.loads(child)
else:
    seen["parent"] = os.getppid()
print(json.dumps(seen))
"""
        result = autana.subprocess.check_output(
            [sys.executable, "-c", probe, str(AUTANA), probe],
            env=dict(os.environ, **{device_lock.CALLER_PID_ENV: str(os.getpid())}),
            text=True, timeout=60)
        seen = json.loads(result)
        self.assertFalse(seen["environment"])
        self.assertEqual(seen["caller"], os.getpid())
        self.assertFalse(seen["child"]["environment"])
        self.assertEqual(seen["child"]["caller"], seen["child"]["parent"])
        self.assertNotEqual(seen["child"]["caller"], os.getpid())

    def test_status_takes_no_arguments_and_calls_device(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            code = autana.status([])
        self.assertEqual(code, 0)
        self.assertEqual(called.call_args[0][0][-1], "status")

    def test_status_json_is_device_json_passed_through(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            code = autana.status(["--json"])
        self.assertEqual(code, 0)
        self.assertEqual(called.call_args[0][0][-2:], ["status", "--json"])

    def test_status_rejects_arguments(self):
        with self.assertRaises(SystemExit):
            autana.status(["extra"])

    def test_run_child_globals_after_separator_are_untouched(self):
        flags, words = autana.pop_globals(["lock", "run", "--", "autana", "--wait", "0", "status"])
        self.assertEqual(flags, {})
        command = forwarded_command(autana.lock_run, words[2:])
        self.assertEqual(command[command.index("run") + 1:],
                         ["--", "autana", "--wait", "0", "status"])

    def test_release_forwards_the_token(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.release(["deadbeef"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--token") + 1], "deadbeef")

    def test_release_without_a_token_or_the_variable_is_a_usage_error(self):
        environment = {key: value for key, value in autana.os.environ.items()
                       if key != autana.TOKEN_ENV}
        with mock.patch.dict(autana.os.environ, environment, clear=True), \
                self.assertRaises(SystemExit):
            autana.release([])

    def test_release_without_a_token_uses_the_one_a_running_command_has(self):
        with mock.patch.dict(autana.os.environ, {autana.TOKEN_ENV: "cafe"}), \
                mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.release([])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--token") + 1], "cafe")

    def test_release_takes_no_more_than_one_token(self):
        with self.assertRaises(SystemExit):
            autana.release(["one", "two"])

    def test_lock_token_global_is_scoped_to_the_command(self):
        environment = {key: value for key, value in autana.os.environ.items()
                       if key != autana.TOKEN_ENV}
        with mock.patch.dict(autana.os.environ, environment, clear=True):
            flags, words = autana.pop_globals(["--lock-token", "cafe", "screenshot"])
            self.assertEqual(words, ["screenshot"])
            with autana.applied(flags):
                self.assertEqual(autana.os.environ[autana.TOKEN_ENV], "cafe")
            self.assertNotIn(autana.TOKEN_ENV, autana.os.environ)

    def test_hand_joins_its_words_into_one_note(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.hand(["checking", "the", "panel"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--note") + 1], "checking the panel")

    def test_hand_needs_a_note(self):
        with self.assertRaises(SystemExit):
            autana.hand([])

    def test_hand_forwards_until_back_and_note(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as called:
            called.return_value.wait.return_value = autana.EXIT_BUSY
            code = autana.hand(["--until-back", "10", "enter", "download", "mode"])
        self.assertEqual(code, autana.EXIT_BUSY)
        command = called.call_args.args[0]
        after = command[command.index("hand-to-human"):]
        self.assertEqual(after[after.index("--until-back") + 1], "10")
        self.assertEqual(command[command.index("--note") + 1], "enter download mode")

    def test_hand_interrupt_returns_the_childs_interrupted_status(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree") as started, \
             mock.patch("builtins.print") as output:
            started.return_value.wait.side_effect = [KeyboardInterrupt, autana.EXIT_INTERRUPTED]
            started.return_value.returncode = autana.EXIT_INTERRUPTED
            code = autana.hand(["--until-back", "10", "download mode"])
        self.assertEqual(code, autana.EXIT_INTERRUPTED)
        started.return_value.terminate.assert_not_called()
        output.assert_not_called()

    def test_hand_interrupt_before_child_binding_returns_interrupted(self):
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree", side_effect=KeyboardInterrupt), \
                mock.patch("builtins.print") as printed:
            code = autana.hand(["--until-back", "10", "download mode"])
        self.assertEqual(code, autana.EXIT_INTERRUPTED)
        printed.assert_called_once_with("human reservation wait interrupted", file=sys.stderr)

    def test_hand_rejects_until_back_without_seconds(self):
        with self.assertRaises(SystemExit):
            autana.hand(["--until-back", "enter mode"])

    def test_take_back_takes_no_arguments(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called:
            code = autana.take_back([])
        self.assertEqual(code, 0)
        self.assertIn("take-back", called.call_args[0][0])

    def test_take_back_rejects_arguments(self):
        with self.assertRaises(SystemExit):
            autana.take_back(["extra"])


class DeviceProcessInterruptTests(unittest.TestCase):
    def test_running_child_is_terminated_and_reaped_after_body_error(self):
        for error in (KeyboardInterrupt(), RuntimeError("body failed")):
            with self.subTest(error=type(error).__name__):
                process = mock.Mock()
                process.poll.return_value = None
                expired = autana.subprocess.TimeoutExpired("device", autana.INTERRUPT_GRACE_SECONDS)
                process.wait.side_effect = ([expired, 1] if isinstance(error, KeyboardInterrupt) else [1])
                with mock.patch.object(autana, "close_process_tree") as close, \
                     mock.patch.object(autana, "launch_process_tree", return_value=process):
                    with self.assertRaises(type(error)):
                        with autana.device_process(["device"]):
                            raise error
                process.terminate.assert_called_once_with()
                expected = ([mock.call(timeout=autana.INTERRUPT_GRACE_SECONDS), mock.call()]
                            if isinstance(error, KeyboardInterrupt) else [mock.call()])
                self.assertEqual(process.wait.call_args_list, expected)
                close.assert_called_once_with(process)

    @unittest.skipUnless(os.name == "nt", "Windows job descendants")
    def test_call_device_reaps_descendants_while_cli_stays_alive(self):
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "descendant.pid"
            code = ("import subprocess, sys; from pathlib import Path; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    f"Path({str(pid_file)!r}).write_text(str(child.pid))")
            child_pid = None
            try:
                self.assertEqual(autana.call_device([sys.executable, "-c", code]), 0)
                child_pid = int(pid_file.read_text())
                deadline = time.monotonic() + 10
                while device_lock.process_alive(child_pid) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(device_lock.process_alive(child_pid))
                self.assertTrue(device_lock.process_alive(os.getpid()))
            finally:
                if child_pid is None and pid_file.exists():
                    child_pid = int(pid_file.read_text())
                if child_pid is not None and device_lock.process_alive(child_pid):
                    subprocess.run(["taskkill", "/F", "/PID", str(child_pid)],
                                   capture_output=True, timeout=10)

    def test_interrupt_waits_for_device_cleanup(self):
        process = mock.Mock()
        process.poll.return_value = 130
        process.wait.return_value = 130
        with mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree", return_value=process):
            with self.assertRaises(KeyboardInterrupt):
                with autana.device_process(["device"]):
                    raise KeyboardInterrupt
        process.wait.assert_called_once_with(timeout=autana.INTERRUPT_GRACE_SECONDS)
        process.terminate.assert_not_called()


class TuneCommandTests(unittest.TestCase):
    """Tuning is no longer implicit; `tune` and its subforms are the only
    way to a tunable, on the command line and in the console alike."""

    ROWS = [("ridge.trail", "226", "0", "255", "226"),
           ("ridge.glow_radius", "13", "1", "31", "13"),
           ("wave.height", "40", "0", "100", "40")]

    def test_bare_tune_lists_every_row(self):
        with mock.patch.object(autana, "tunables", return_value=self.ROWS), \
             mock.patch("builtins.print") as printed:
            code = autana.tune([])
        self.assertEqual(code, 0)
        self.assertEqual(printed.call_count, 3)

    def test_filter_text_narrows_the_listing(self):
        with mock.patch.object(autana, "tunables", return_value=self.ROWS), \
             mock.patch("builtins.print") as printed:
            autana.tune(["wave"])
        printed.assert_called_once()
        self.assertIn("wave.height", printed.call_args[0][0])

    def test_no_matches_prints_a_message(self):
        with mock.patch.object(autana, "tunables", return_value=self.ROWS), \
             mock.patch("builtins.print") as printed:
            autana.tune(["zzz"])
        printed.assert_called_once_with("no tunables containing 'zzz'")

    def test_an_exact_unambiguous_name_shows_just_that_one(self):
        with mock.patch.object(autana, "tunables", return_value=self.ROWS), \
             mock.patch("builtins.print") as printed:
            autana.tune(["trail"])
        printed.assert_called_once()
        self.assertIn("ridge.trail", printed.call_args[0][0])

    def test_an_ambiguous_name_falls_back_to_the_filtered_listing(self):
        rows = self.ROWS + [("other.trail", "1", "0", "2", "1")]
        with mock.patch.object(autana, "tunables", return_value=rows), \
             mock.patch("builtins.print") as printed:
            autana.tune(["trail"])
        self.assertEqual(printed.call_count, 2)

    def test_two_arguments_set_the_resolved_name(self):
        with sent_reply((0, ["TUNE_OK ridge.trail=200"])) as sent, \
             mock.patch.object(autana, "tunables", return_value=self.ROWS):
            code = autana.tune(["trail", "200"])
        self.assertEqual(code, 0)
        sent.assert_called_once_with("SET ridge.trail 200")

    def test_reset_needs_exactly_a_name(self):
        with self.assertRaises(SystemExit):
            autana.tune(["reset"])

    def test_reset_resets_the_resolved_name(self):
        with sent_reply((0, ["TUNE_OK ridge.trail=226"])) as sent, \
             mock.patch.object(autana, "tunables", return_value=self.ROWS):
            autana.tune(["reset", "trail"])
        sent.assert_called_once_with("RESET ridge.trail")

    def test_save_is_filter_text_now_the_source_writer_is_its_own_tool(self):
        with mock.patch.object(autana, "tunables", return_value=self.ROWS) as rows,                 contextlib.redirect_stdout(io.StringIO()):
            code = autana.tune(["save"])
        rows.assert_called_once_with()
        self.assertEqual(code, 0)

    def test_reset_as_a_value_is_a_set_not_the_reset_subcommand(self):
        # "reset"/"save" are only ever a subcommand in first position; here
        # "trail" is first, so "reset" is just the value being set.
        with sent_reply((0, ["TUNE_OK ridge.trail=reset"])) as sent, \
             mock.patch.object(autana, "tunables", return_value=self.ROWS):
            autana.tune(["trail", "reset"])
        sent.assert_called_once_with("SET ridge.trail reset")

    def test_too_many_arguments_are_rejected(self):
        with self.assertRaises(SystemExit):
            autana.tune(["a", "b", "c"])


class PerfCommandTests(unittest.TestCase):
    """`perf` wraps the board's PERF verb: arm, listen for the `perf:` line,
    disarm, and print one summary of what it carried."""

    LINE = "I (1000) shell: perf: {name} cyc avg/min/max {avg}/{low}/{high} insn avg {event} n={n}\n"
    ARMED = (0, ["PERFMON_OK sand.sweep insn"])
    OFF = (0, ["PERFMON_OK off"])

    def collect(self, *windows, name="sand.sweep"):
        text = "ms/frame avg/worst: sand.sweep 4.1/5.0 | total 4.1\n" + "".join(
            self.LINE.format(name=name, avg=a, low=lo, high=hi, event=e, n=n) for a, lo, hi, e, n in windows)
        return mock.patch.object(autana, "perf_collect", return_value=(0, text))

    def test_a_bare_perf_and_a_question_mark_both_list(self):
        replies = ["PERFMON_NAME sand.sweep", "PERFMON_NAME present", "PERFMON_NAMES_DROPPED 2",
                   "PERFMON_EVENT insn", "PERFMON_EVENT window", "PERFMON_END"]
        for words in ([], ["?"]):
            with self.subTest(words=words), mock.patch.object(autana, "send", return_value=(0, replies)) as sent, \
                 mock.patch("builtins.print") as printed:
                self.assertEqual(autana.perf(words), 0)
            self.assertEqual(sent.call_args.args[0], "PERF ?")
            text = printed.call_args.args[0]
            self.assertIn("  sand.sweep", text)
            self.assertIn("  window", text)
            self.assertIn("2 more did not fit", text)
            self.assertNotIn("PERFMON_", text)

    def test_off_disarms_and_says_so(self):
        with mock.patch.object(autana, "send", return_value=self.OFF) as sent, mock.patch("builtins.print") as printed:
            self.assertEqual(autana.perf(["off"]), 0)
        self.assertEqual(sent.call_args.args[0], "PERF off")
        printed.assert_called_once_with("counters off")

    def test_an_off_the_board_does_not_confirm_is_a_failure(self):
        for reply in ((0, ["PERFMON_ERR busy"]), (0, []), (1, ["PERFMON_ERR busy"])):
            with self.subTest(reply=reply), mock.patch.object(autana, "send", return_value=reply), \
                 mock.patch("builtins.print") as printed:
                self.assertEqual(autana.perf(["off"]), 1)
            self.assertIn("may still be armed", printed.call_args.args[0])

    def test_a_name_arms_listens_for_ten_seconds_by_default_and_disarms(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]) as sent, \
             self.collect((1000, 900, 1200, 400, 5)) as collected, mock.patch("builtins.print") as printed:
            code = autana.perf(["sand.sweep"])
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in sent.call_args_list], ["PERF sand.sweep", "PERF off"])
        collected.assert_called_once_with(10.0)
        self.assertEqual(printed.call_args_list[0].args[0], "OK sand.sweep insn")
        self.assertIn("2.50 cycles per insn", printed.call_args.args[0])

    def test_event_and_seconds_are_positional(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]) as sent, \
             self.collect((100, 90, 120, 50, 2)) as collected, mock.patch("builtins.print"):
            autana.perf(["sand.sweep", "window", "3"])
        self.assertEqual(sent.call_args_list[0].args[0], "PERF sand.sweep window")
        collected.assert_called_once_with(3.0)

    def test_a_second_word_is_the_event_even_when_it_is_a_number(self):
        with mock.patch.object(autana, "send", side_effect=[(0, ["PERFMON_ERR unknown event 3"])]) as sent, \
             mock.patch("builtins.print"):
            self.assertEqual(autana.perf(["sand.sweep", "3"]), 1)
        self.assertEqual(sent.call_args.args[0], "PERF sand.sweep 3")

    def test_windows_are_combined_weighted_by_their_samples(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]), \
             self.collect((1000, 900, 1200, 400, 1), (2000, 800, 3000, 800, 3)), \
             mock.patch("builtins.print") as printed:
            autana.perf(["sand.sweep"])
        summary = printed.call_args.args[0]
        self.assertIn("cycles avg 1750 min 800 max 3000", summary)
        self.assertIn("insn avg 700 | n=4", summary)

    def test_no_ratio_is_printed_when_the_event_never_counted(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]), \
             self.collect((1000, 900, 1200, 0, 5)), mock.patch("builtins.print") as printed:
            self.assertEqual(autana.perf(["sand.sweep"]), 0)
        self.assertNotIn("cycles per", printed.call_args.args[0])

    def test_the_counters_are_disarmed_and_the_exception_propagates_when_listening_breaks(self):
        for failure in (KeyboardInterrupt, RuntimeError):
            with self.subTest(failure=failure.__name__), \
                 mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]) as sent, \
                 mock.patch.object(autana, "perf_collect", side_effect=failure), mock.patch("builtins.print"):
                with self.assertRaises(failure):
                    autana.perf(["sand.sweep"])
            self.assertEqual(sent.call_args_list[-1].args[0], "PERF off")

    def test_a_listen_that_fails_still_disarms_and_returns_its_code(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]) as sent, \
             mock.patch.object(autana, "perf_collect", return_value=(3, "")), mock.patch("builtins.print"):
            self.assertEqual(autana.perf(["sand.sweep"]), 3)
        self.assertEqual(sent.call_args_list[-1].args[0], "PERF off")

    def test_a_summary_with_the_disarm_unconfirmed_is_a_failure(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, (0, ["PERFMON_ERR busy"])]), \
             self.collect((1000, 900, 1200, 400, 5)), mock.patch("builtins.print") as printed:
            self.assertEqual(autana.perf(["sand.sweep"]), 1)
        self.assertIn("cycles avg 1000", printed.call_args_list[-1].args[0])

    def test_a_refused_arm_prints_the_reply_and_never_listens_or_disarms(self):
        with mock.patch.object(autana, "send", return_value=(1, ["PERFMON_ERR unknown name nope"])) as sent, \
             mock.patch.object(autana, "perf_collect") as collected, mock.patch("builtins.print") as printed:
            self.assertEqual(autana.perf(["nope"]), 1)
        collected.assert_not_called()
        sent.assert_called_once()
        printed.assert_called_once_with("ERR unknown name nope")

    def test_no_samples_is_a_failure_that_names_the_bracket(self):
        with mock.patch.object(autana, "send", side_effect=[self.ARMED, self.OFF]), \
             mock.patch.object(autana, "perf_collect", return_value=(0, "quiet\n")), \
             mock.patch("builtins.print") as printed:
            self.assertEqual(autana.perf(["sand.sweep"]), 1)
        self.assertIn("no samples of sand.sweep", printed.call_args.args[0])

    def test_other_names_lines_are_not_counted(self):
        text = ("perf: present cyc avg/min/max 9/9/9 insn avg 9 n=9\n"
                "perf: sand.sweep cyc avg/min/max 4/3/5 insn avg 2 n=1\n")
        self.assertEqual(autana.perf_segments(text, "sand.sweep"), [("insn", 4, 3, 5, 2, 1)])

    def test_bad_words_are_a_usage_error(self):
        for words in (["a", "b", "c", "d"], ["a", "b", "x"], ["a", "b", "0"], ["a", "b", "-4"]):
            with self.subTest(words=words), self.assertRaises(SystemExit):
                autana.perf(words)

    def test_collect_listens_through_device_py_into_a_capture_and_returns_its_text(self):
        def fake_run(command, **unused):
            Path(command[command.index("--out") + 1]).write_text("perf: x cyc\n", encoding="utf-8")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(autana, "capture_device", side_effect=fake_run) as ran:
            code, text = autana.perf_collect(7.0)
        command = ran.call_args.args[0]
        self.assertEqual((code, text), (0, "perf: x cyc\n"))
        self.assertEqual(command[command.index("listen"):command.index("listen") + 3],
                         ["listen", "--seconds", "7.0"])
        self.assertIn("--out", command)

    def test_a_listen_that_fails_gives_its_code_and_no_text(self):
        failed = mock.Mock(returncode=4, stdout="", stderr="no board")
        with mock.patch.object(autana, "capture_device", return_value=failed), mock.patch("builtins.print"):
            self.assertEqual(autana.perf_collect(1.0), (4, ""))


class ConsoleRoutingTests(unittest.TestCase):
    """A bare word in the session is only ever an autana command (which
    includes the device console verbs autana now exposes directly) or "not
    understood", never an implicit tunable lookup."""

    def run_console(self, lines):
        with mock.patch("builtins.input", side_effect=[*lines, EOFError()]):
            autana.console()

    def test_a_known_device_verb_is_dispatched_as_a_command(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.COMMANDS, {"screenshot": fake}):
            self.run_console(["screenshot"])
        fake.assert_called_once_with([])

    def test_a_device_verb_with_arguments_passes_them_through(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.COMMANDS, {"touch": fake}):
            self.run_console(["touch down 10 20"])
        fake.assert_called_once_with(["down", "10", "20"])

    def test_a_line_no_autana_command_recognises_is_forwarded_to_the_device(self):
        """The reply prefix autana asks for is the line's own first word in
        capitals; an app's own reply always starts with its own prefix."""
        with mock.patch.object(autana, "send", return_value=(0, ["EXAMPLE status=ok", "EXAMPLE_END"])) as sent, \
             mock.patch("builtins.print") as printed:
            self.run_console(["example status"])
        sent.assert_called_once_with("example status", reply="EXAMPLE", until=["EXAMPLE_END", "EXAMPLE_ERR"], optional=True)
        printed.assert_any_call("EXAMPLE status=ok\nEXAMPLE_END")

    def test_a_forwarded_line_with_no_reply_says_sent(self):
        with mock.patch.object(autana, "send", return_value=(0, [])), mock.patch("builtins.print") as printed:
            self.run_console(["trail 200"])
        printed.assert_any_call("sent")

    def test_a_forwarded_lines_several_reply_lines_are_joined(self):
        with mock.patch.object(autana, "send", return_value=(0, ["EXAMPLE alpha=1", "EXAMPLE beta=2", "EXAMPLE_END"])), \
             mock.patch("builtins.print") as printed:
            self.run_console(["example status"])
        printed.assert_any_call("EXAMPLE alpha=1\nEXAMPLE beta=2\nEXAMPLE_END")

    def test_tune_with_a_name_is_still_the_way_to_reach_a_tunable(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.COMMANDS, {"tune": fake}):
            self.run_console(["tune trail"])
        fake.assert_called_once_with(["trail"])

    def test_quit_ends_the_session_without_dispatching_anything(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.COMMANDS, {"tune": fake}), \
             mock.patch("builtins.input", side_effect=["quit"]):
            code = autana.console()
        self.assertEqual(code, 0)
        fake.assert_not_called()


class SoundOnsetCommandTests(unittest.TestCase):
    def test_onset_has_long_reply_timeout(self):
        prefix, until = autana.reply_prefix("sound onset amp-off")
        with sent_reply((0, [prefix + " onset event=amp-off", until[0]])) as sent:
            self.assertEqual(autana.sound(["onset", "amp-off"]), 0)
        self.assertEqual(sent.call_args.kwargs["seconds"], autana.SOUND_ONSET_SECONDS)
        self.assertEqual(sent.call_args.kwargs["until"], list(until))

    def test_other_sound_commands_keep_the_default_timeout(self):
        _, until = autana.reply_prefix("sound stats")
        with sent_reply((0, [until[0]])) as sent:
            self.assertEqual(autana.sound(["stats"]), 0)
        self.assertNotIn("seconds", sent.call_args.kwargs)


class MainTest(unittest.TestCase):
    def run_main(self, argv):
        with mock.patch.object(autana.sys, "argv", ["autana", *argv]):
            with self.assertRaises(SystemExit) as stop:
                autana.main()
        return stop.exception.code


class VersionCommandTests(MainTest):
    def test_dash_dash_version_prints_the_version_and_exits_zero(self):
        with mock.patch("builtins.print") as printed:
            code = self.run_main(["--version"])
        printed.assert_called_once_with(autana.__version__)
        self.assertEqual(code, 0)

    def test_dash_v_is_the_same_flag(self):
        with mock.patch("builtins.print") as printed:
            code = self.run_main(["-V"])
        printed.assert_called_once_with(autana.__version__)
        self.assertEqual(code, 0)


class R3dCommandTests(MainTest):
    def test_live_dispatches_to_device_under_r3d(self):
        with mock.patch.object(autana, "refused_as_busy", return_value=False), \
             mock.patch.object(autana, "device_command", return_value=["device.py", "live"]) as command, \
             mock.patch.object(autana, "call_device", return_value=0) as call, \
             mock.patch.object(autana, "send", return_value=(0, [])):
            self.assertEqual(self.run_main(["r3d", "live", "status"]), 0)
        command.assert_called_once_with("live")
        call.assert_called_once_with(["device.py", "live", "status"])

    def test_r3d_without_a_verb_lists_its_commands(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
             mock.patch.object(autana, "send", return_value=(0, [])) as sent:
            self.assertEqual(self.run_main(["r3d"]), 0)
        sent.assert_not_called()
        self.assertIn("r3d live", output.getvalue())

    def test_old_live_command_is_refused_without_contacting_the_board(self):
        with mock.patch.object(autana, "refused_as_busy", return_value=False), \
             mock.patch.object(autana, "call_device", return_value=0) as call, \
             mock.patch.object(autana, "send", return_value=(0, [])) as sent:
            code = self.run_main(["live", "status"])
        self.assertIn("unknown command 'live'", str(code))
        call.assert_not_called()
        sent.assert_not_called()


class GlobalWaitTests(unittest.TestCase):
    """`autana --wait SECONDS <command>` is the only way to set the wait:
    main() hands it to device_command() and every child process through
    one private variable, and a caller's AUTANA_DEVICE_WAIT is ignored."""

    def wait_seen_by_device_step(self, argv, environ=None):
        seen = []

        def handler(args):
            seen.append(autana.device_command("status"))
            return 0

        run_main(argv, environ, handler)
        command = seen[0]
        return command[command.index("--wait") + 1] if "--wait" in command else None

    def test_wait_zero_reaches_the_device_step_as_a_zero_wait(self):
        self.assertEqual(self.wait_seen_by_device_step(["--wait", "0", "status"]), "0")

    def test_wait_overrides_the_environment(self):
        seen = self.wait_seen_by_device_step(
            ["--wait", "7", "status"], {"AUTANA_DEVICE_WAIT": "90"})
        self.assertEqual(seen, "7")

    def test_a_callers_autana_device_wait_no_longer_changes_the_wait(self):
        environ = {key: value for key, value in autana.os.environ.items()
                   if key != autana.WAIT_ENV}
        environ["AUTANA_DEVICE_WAIT"] = "90"
        with mock.patch.dict(autana.os.environ, environ, clear=True):
            seen = self.wait_seen_by_device_step(["status"])
        self.assertIsNone(seen)

    def test_a_nested_autana_keeps_the_wait_it_inherited(self):
        seen = self.wait_seen_by_device_step(["status"], {autana.WAIT_ENV: "5"})
        self.assertEqual(seen, "5")

    def test_the_command_receives_its_own_arguments_only(self):
        _, handler = run_main(["--wait", "0", "status", "x"])
        handler.assert_called_once_with(["x"])

    def test_a_nested_process_inherits_the_wait(self):
        seen = []

        def handler(args):
            seen.append(autana.subprocess.check_output(
                [sys.executable, "-c",
                 "import os, sys; print(os.environ[sys.argv[1]])", autana.WAIT_ENV],
                text=True).strip())
            return 0

        run_main(["--wait", "0", "status"], {"AUTANA_DEVICE_WAIT": "90"}, handler)
        self.assertEqual(seen, ["0"])


    def test_an_invalid_value_is_rejected(self):
        for value in ("-1", "abc", "1.5", ""):
            with self.subTest(value=value):
                code, handler = run_main(["--wait", value, "status"])
                self.assertIn("non-negative integer number of seconds", str(code))
                handler.assert_not_called()

    def test_a_missing_value_is_rejected(self):
        code, _ = run_main(["--wait"])
        self.assertIn("non-negative integer number of seconds", str(code))

    def test_help_lists_the_option_once_as_a_global_option(self):
        text = autana.help_text(["flags"])
        self.assertEqual(text.count("--wait SECONDS"), 1)
        self.assertEqual(autana.help_text([]).count("--wait SECONDS"), 1)


class GlobalOwnerTests(unittest.TestCase):
    """`autana --owner NAME <command>` labels this run in the lock: main()
    hands it to owner() and every child process through one private
    variable, and a caller's AUTANA_DEVICE_OWNER is ignored."""

    def run_main(self, argv, environ=None, handler=None):
        with mock.patch.object(autana.os, "getpid", return_value=4242):
            return run_main(argv, environ, handler)

    def owner_seen_by_device_step(self, argv, environ=None):
        seen = []

        def handler(args):
            command = autana.device_command("status")
            seen.append(command[command.index("--owner") + 1])
            return 0

        self.run_main(argv, environ, handler)
        return seen[0]

    def test_owner_reaches_the_lock_record_with_the_pid(self):
        self.assertEqual(
            self.owner_seen_by_device_step(["--owner", "ci-7", "status"]), "ci-7:4242")

    def test_both_globals_work_in_either_order(self):
        seen = []

        def handler(args):
            command = autana.device_command("status")
            seen.append((command[command.index("--owner") + 1],
                         command[command.index("--wait") + 1]))
            return 0

        self.run_main(["--wait", "0", "--owner", "a-b", "status"], handler=handler)
        self.run_main(["--owner", "a-b", "--wait", "0", "status"], handler=handler)
        self.assertEqual(seen, [("a-b:4242", "0")] * 2)

    def test_a_nested_process_inherits_the_owner(self):
        seen = []

        def handler(args):
            seen.append(autana.subprocess.check_output(
                [sys.executable, "-c",
                 "import os, sys; print(os.environ[sys.argv[1]])", autana.OWNER_ENV],
                text=True).strip())
            return 0

        self.run_main(["--owner", "ci-7", "status"], handler=handler)
        self.assertEqual(seen, ["ci-7"])

    def test_a_callers_autana_device_owner_is_ignored(self):
        environ = {key: value for key, value in autana.os.environ.items()
                   if key != autana.OWNER_ENV}
        environ["AUTANA_DEVICE_OWNER"] = "ci-7"
        with mock.patch.dict(autana.os.environ, environ, clear=True):
            seen = self.owner_seen_by_device_step(["status"])
        self.assertNotIn("ci-7", seen)


    def test_an_empty_owner_is_rejected(self):
        for value in ("", "  "):
            with self.subTest(value=value):
                code, handler = self.run_main(["--owner", value, "status"])
                self.assertIn("--owner needs a name", str(code))
                handler.assert_not_called()

    def test_a_missing_owner_value_is_rejected(self):
        code, _ = self.run_main(["--owner"])
        self.assertIn("--owner needs a name", str(code))

    def test_help_lists_both_globals_once_each(self):
        for text in (autana.help_text(["flags"]), autana.help_text([])):
            self.assertEqual(text.count("--owner NAME"), 1)
            self.assertEqual(text.count("--wait SECONDS"), 1)


class OneShotForwardingTests(MainTest):
    """The maintainer's rule (every board operation goes through autana)
    applies to a one-shot invocation the same as a session line, main()
    forwards a first argument no COMMANDS entry recognises rather than
    refusing it."""

    def test_an_unrecognised_first_argument_is_forwarded_to_the_device(self):
        with mock.patch.object(autana, "send", return_value=(0, ["EXAMPLE status=ok", "EXAMPLE_END"])) as sent, \
             mock.patch("builtins.print") as printed:
            code = self.run_main(["example", "status"])
        sent.assert_called_once_with("example status", reply="EXAMPLE", until=["EXAMPLE_END", "EXAMPLE_ERR"], optional=True)
        printed.assert_any_call("EXAMPLE status=ok\nEXAMPLE_END")
        self.assertEqual(code, 0)

    def test_the_raw_live_verb_is_still_forwarded(self):
        with mock.patch.object(autana, "send", return_value=(0, [])) as sent, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_main(["LIVE", "STATUS"]), 0)
        sent.assert_called_once_with("LIVE STATUS", reply="LIVE", until=["LIVE_END", "LIVE_ERR"], optional=True)

    def test_a_cut_off_forwarded_reply_returns_failure(self):
        with mock.patch.object(autana, "send", return_value=(1, [f"{EXAMPLE_PREFIX}_BEGIN"])), \
             mock.patch("builtins.print") as printed:
            code = self.run_main([EXAMPLE_PREFIX.lower()])
        self.assertEqual(code, 1)
        printed.assert_any_call(f"{EXAMPLE_PREFIX}_BEGIN")

    def test_forward_through_real_device_send(self):
        import device
        from fake_serial import FakeConnection
        from test_device import mock_store, BOARD

        for transcript, expected in ((b"EXAMPLE partial", 1),
                                     (b"EXAMPLE_BEGIN\nEXAMPLE partial", 1),
                                     (b"EXAMPLE one\nEXAMPLE_END\n", 0)):
            with self.subTest(transcript=transcript):
                def capture(command, **options):
                    stdout, stderr = io.StringIO(), io.StringIO()
                    args = command[command.index("send"):] + ["--seconds", "0.001"]
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        code = device.main(args)
                    return autana.subprocess.CompletedProcess(command, code, stdout.getvalue(), stderr.getvalue())

                output, errors = io.StringIO(), io.StringIO()
                with mock.patch.dict(os.environ), \
                     mock.patch.object(autana, "capture_device", side_effect=capture), \
                     mock.patch.object(autana, "refused_as_busy", return_value=False), \
                     mock.patch.object(device.device_lock, "LockStore", return_value=mock_store()), \
                     mock.patch.object(device, "board_for_lock", return_value=(BOARD, None)), \
                     mock.patch.object(device, "open_when_free", return_value=FakeConnection([transcript])), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(expected, self.run_main(["example"]))
                self.assertNotIn("Traceback", errors.getvalue())
                if expected:
                    self.assertIn("reply cut off", errors.getvalue())
                else:
                    self.assertEqual(transcript.decode(), output.getvalue())

    def test_a_recognised_command_is_still_dispatched_directly(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.COMMANDS, {"buildid": fake}), \
             mock.patch.object(autana, "send") as sent:
            self.run_main(["buildid"])
        fake.assert_called_once_with([])
        sent.assert_not_called()

    def test_a_leading_dash_verb_is_refused_without_calling_the_device(self):
        with mock.patch.object(autana, "send") as sent:
            code = self.run_main(["--foo", "bar"])
        sent.assert_not_called()
        self.assertIn("unknown option --foo", code)

    def test_a_leading_dash_console_line_is_refused_without_calling_the_device(self):
        with mock.patch.object(autana, "send") as sent, \
             mock.patch("builtins.input", side_effect=["--foo bar", EOFError()]), \
             mock.patch("builtins.print") as printed:
            autana.console()
        sent.assert_not_called()
        printed.assert_any_call("autana: unknown option --foo; 'autana help' lists the commands")

    def test_the_global_options_still_reach_version(self):
        with mock.patch.object(autana, "send") as sent, mock.patch("builtins.print") as printed:
            code = self.run_main(["--wait", "0", "--version"])
        sent.assert_not_called()
        printed.assert_any_call(autana.__version__)
        self.assertEqual(code, 0)


class GlobalFlagValueTests(unittest.TestCase):
    """Each global flag checks its own value; a refusal names the flag, the
    value and an example."""

    GOOD = {"--wait": ["0", "3600"], "--owner": ["ci-7", "a@b"],
            "--board": ["90:70:69:FE:A3:08", "90:70:69:fe:a3:08"]}
    BAD = {"--wait": ["-1", "1.5", "abc", ""], "--owner": ["", "two words", "tab\tx"],
           "--board": ["", "90706 9FEA308", "90:70:69:FE:A3", "90:70:69:FE:A3:0G", "COM3"]}

    def test_good_values_are_kept(self):
        for flag, values in self.GOOD.items():
            for value in values:
                with self.subTest(flag=flag, value=value):
                    expected = value.upper() if flag == "--board" else value
                    self.assertEqual(autana.pop_globals([flag, value, "x"]), ({flag: expected}, ["x"]))

    def test_bad_values_are_refused_naming_flag_value_and_example(self):
        for flag, values in self.BAD.items():
            for value in values:
                with self.subTest(flag=flag, value=value), self.assertRaises(SystemExit) as stop:
                    autana.pop_globals([flag, value])
                message = str(stop.exception.code)
                self.assertIn(repr(value), message)
                self.assertIn(f"{flag} needs", message)
                self.assertIn("e.g. autana", message)

    def test_a_project_without_the_marker_is_refused_the_same_way(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(SystemExit) as stop:
            autana.pop_globals(["--project", directory])
        self.assertIn(repr(directory), str(stop.exception.code))
        self.assertIn("e.g. autana", str(stop.exception.code))


class GlobalFlagOrderTests(unittest.TestCase):
    """The global flags are one parser's: where they stand on the line does
    not change what a command receives."""

    def run_main(self, argv):
        seen = {}

        def handler(args):
            seen["args"] = args
            seen["env"] = {name: autana.os.environ.get(name) for name in (
                autana.WAIT_ENV, autana.OWNER_ENV, autana.BOARD_ENV, autana.PROJECT_ENV)}
            return 0

        with mock.patch.dict(autana.COMMANDS, {"status": handler}), \
             mock.patch.object(autana.sys, "argv", ["autana", *argv]):
            with self.assertRaises(SystemExit):
                autana.main()
        return seen

    def test_the_same_line_in_every_order_gives_the_same_call(self):
        with tempfile.TemporaryDirectory() as directory:
            make_project(directory)
            project, wait = ["--project", directory], ["--wait", "5"]
            orders = {
                "first": [*project, *wait, "status", "-v"],
                "between": ["status", *project, "-v", *wait],
                "last": ["status", "-v", *wait, *project],
                "equals": [f"--wait=5", "status", f"--project={directory}", "-v"],
            }
            with mock.patch.dict(autana.os.environ):
                results = {name: self.run_main(argv) for name, argv in orders.items()}
        first = results["first"]
        self.assertEqual(first["args"], ["-v"])
        self.assertEqual(first["env"][autana.WAIT_ENV], "5")
        self.assertEqual(first["env"][autana.PROJECT_ENV], str(Path(directory).resolve()))
        for name, result in results.items():
            self.assertEqual(result, first, name)

    def test_the_flags_are_gone_after_the_command(self):
        with tempfile.TemporaryDirectory() as directory:
            make_project(directory)
            with mock.patch.dict(autana.os.environ):
                autana.os.environ.pop(autana.WAIT_ENV, None)
                seen = self.run_main(["status", "--wait", "5", "--project", directory])
                self.assertEqual(seen["env"][autana.WAIT_ENV], "5")
                self.assertNotIn(autana.WAIT_ENV, autana.os.environ)

    def test_a_project_that_is_not_one_exits_naming_its_path(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(autana.sys, "argv", ["autana", "status", "--project", directory]), \
                 self.assertRaises(SystemExit) as stop:
                autana.main()
        self.assertIn(str(Path(directory).resolve()), str(stop.exception.code))


class SuiteFlashAndRunsTests(unittest.TestCase):
    """`suite` merged what `batch` used to do on its own: several suites,
    N runs, one lock, an optional flash first; all through device.py's
    own `batch` subcommand, never `run-suite` directly any more."""

    def test_default_is_one_run_with_no_flash(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite"])
        command = called.call_args[0][0]
        self.assertIn("batch", command)
        self.assertEqual(command[command.index("--runs") + 1], "1")
        self.assertIn("--no-flash", command)

    def test_flash_drops_no_flash_and_needs_no_worktree_error(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "--flash"])
        command = called.call_args[0][0]
        self.assertNotIn("--no-flash", command)

    def test_several_suite_names_each_get_their_own_flag(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "run_sand_perf_suite", "--runs", "5"])
        command = called.call_args[0][0]
        self.assertEqual(command.count("--suite"), 2)
        self.assertEqual(command[command.index("--runs") + 1], "5")

    def test_project_without_flash_is_accepted_but_not_resolved(self):
        """`suite` without `--flash` builds nothing, so its `--project` (if
        any) is metadata only, not resolve_project(),
        and never validated against PROJECT_MARKER."""
        with mock.patch.object(autana, "resolve_project",
                               side_effect=AssertionError("should not validate")), \
             mock.patch.object(autana, "call_device", return_value=0) as called:
            autana.run_command(autana.suite, ["run_gfx_suite"], flags={"--project": "/anywhere"})
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--worktree") + 1], "/anywhere")

    def test_project_with_flash_is_resolved_and_used(self):
        with project_directory() as directory:
            with mock.patch.object(autana, "call_device", return_value=0) as called:
                autana.run_command(autana.suite, ["run_gfx_suite", "--flash"], flags={"--project": directory})
            command = called.call_args[0][0]
            self.assertEqual(command[command.index("--worktree") + 1], str(Path(directory).resolve()))

    def test_perf_scope_is_forwarded(self):
        self.assertIn("--perf-scope", forwarded_command(autana.suite, ["run_gfx_suite", "--flash", "--perf-scope"]))

    def test_hot_tunables_are_forwarded(self):
        self.assertIn("--hot-tunables",
                      forwarded_command(autana.suite, ["run_gfx_suite", "--flash", "--hot-tunables"]))

    def test_layout_seed_is_forwarded(self):
        command = forwarded_command(autana.suite, ["run_gfx_suite", "--flash", "--layout-seed", "5"])
        self.assertEqual(value_after(command, "--layout-seed"), "5")

    def test_no_suite_name_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.suite(["--runs", "3"])

    def test_an_unknown_flag_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.suite(["run_gfx_suite", "--bogus"])


class SuiteSecondsTests(unittest.TestCase):
    """`suite`'s own per-call timeout: a trailing `suite <name> [seconds]`,
    forwarded as device.py batch's --max-seconds. Left out, batch's own
    1800 s stands."""

    def test_no_seconds_leaves_the_window_to_device_py(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite"])
        self.assertNotIn("--max-seconds", called.call_args[0][0])

    def test_a_trailing_seconds_argument_is_forwarded(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "120"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--max-seconds") + 1], "120.0")
        self.assertEqual(command.count("--suite"), 1)

    def test_seconds_after_several_suite_names(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "run_sand_perf_suite", "45"])
        command = called.call_args[0][0]
        self.assertEqual(command.count("--suite"), 2)
        self.assertEqual(command[command.index("--max-seconds") + 1], "45.0")

    def test_seconds_survives_alongside_flash_and_runs(self):
        with project_call() as called:
            autana.suite(["run_gfx_suite", "90", "--flash", "--runs", "2"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--max-seconds") + 1], "90.0")
        self.assertEqual(command[command.index("--runs") + 1], "2")


class SuiteTestFilterTests(unittest.TestCase):
    """`suite --test` reaches device.py's batch, which sends it to the board."""

    def run_suite(self, *args):
        with project_call() as called:
            autana.suite(list(args))
        return called.call_args[0][0]

    def values(self, command):
        return [command[i + 1] for i, word in enumerate(command) if word == "--test"]

    def test_a_pattern_is_forwarded(self):
        command = self.run_suite("run_sand_perf_suite", "--test", "fire")
        self.assertEqual(self.values(command), ["fire"])

    def test_repeated_and_comma_patterns_are_all_forwarded(self):
        command = self.run_suite("run_sand_perf_suite", "--test", "fire,gas", "--test", "water")
        self.assertEqual(self.values(command), ["fire,gas", "water"])

    def test_no_test_flag_forwards_none(self):
        self.assertEqual(self.values(self.run_suite("run_sand_perf_suite")), [])

    def test_it_composes_with_runs_and_seconds(self):
        command = self.run_suite("run_sand_perf_suite", "900", "--runs", "2", "--test", "fire")
        self.assertEqual(self.values(command), ["fire"])
        self.assertEqual(command[command.index("--runs") + 1], "2")
        self.assertEqual(command[command.index("--max-seconds") + 1], "900.0")

    def test_a_test_flag_without_a_value_is_rejected(self):
        with self.assertRaises(SystemExit):
            autana.suite(["run_sand_perf_suite", "--test"])

    def test_help_names_the_flag(self):
        self.assertIn("--test", autana.help_text(["suite"]))


class BatchAliasTests(unittest.TestCase):
    """`autana batch` is the old spelling of `suite ... --flash`; it must
    keep working and say so once, to stderr, before running the new form."""

    def test_prints_the_new_spelling_once_to_stderr(self):
        stream = io.StringIO()
        with mock.patch.object(autana, "resolve_project", return_value="C:/wt"), \
             mock.patch.object(autana, "call_device", return_value=0), \
             contextlib.redirect_stderr(stream):
            autana.COMMANDS["batch"](["run_gfx_suite"])
        self.assertEqual(stream.getvalue().count("autana batch: use `autana suite"), 1)

    def test_defaults_to_three_runs_and_flashes(self):
        with project_call() as called, \
             mock.patch("builtins.print"):
            autana.batch(["run_gfx_suite"])
        command = called.call_args[0][0]
        self.assertEqual(command[command.index("--runs") + 1], "3")
        self.assertNotIn("--no-flash", command)


class LockAndDebugDispatchTests(unittest.TestCase):
    """`lock` and `debug` are thin verb routers; each verb's own behaviour is
    covered where it is defined (LockCommandTests, DeviceVerbCommandTests)."""

    def test_lock_routes_to_its_verb(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.LOCK_VERBS, {"release": fake}):
            code = autana.lock(["release", "--json"])
        fake.assert_called_once_with(["--json"])
        self.assertEqual(code, 0)

    def test_lock_with_no_or_unknown_verb_is_a_usage_error(self):
        with self.assertRaises(SystemExit):
            autana.lock([])
        with self.assertRaises(SystemExit):
            autana.lock(["nope"])

    def test_debug_routes_to_its_verb(self):
        fake = mock.Mock(return_value=0)
        with mock.patch.dict(autana.DEBUG_VERBS, {"freeze": fake}):
            code = autana.debug(["freeze"])
        fake.assert_called_once_with([])
        self.assertEqual(code, 0)

    def test_debug_with_no_or_unknown_verb_is_a_usage_error(self):
        with self.assertRaises(SystemExit):
            autana.debug([])
        with self.assertRaises(SystemExit):
            autana.debug(["nope"])


class CommandNameForTheLockTests(unittest.TestCase):
    def seen_by_child(self, argv):
        seen = []
        with mock.patch.object(autana.sys, "argv", ["autana", *argv]), \
                mock.patch.dict(autana.COMMANDS, {
                    name: (lambda args: seen.append(os.environ.get(autana.COMMAND_ENV)) or 0)
                    for name in ("tune", "lock", "debug")}), \
                self.assertRaises(SystemExit):
            autana.main()
        return seen[0], os.environ.get(autana.COMMAND_ENV)

    def test_the_child_is_told_the_command_and_it_is_forgotten_after(self):
        self.assertEqual(self.seen_by_child(["tune", "x", "1"]), ("tune", None))

    def test_a_router_names_its_verb(self):
        self.assertEqual(self.seen_by_child(["debug", "freeze"]), ("debug freeze", None))
        self.assertEqual(self.seen_by_child(["lock", "hand", "note"]), ("lock hand", None))

    def test_it_is_not_a_setting_a_caller_can_pass_in(self):
        self.assertTrue(autana.COMMAND_ENV.startswith("_AUTANA_"))


class RemovedLockSpellingTests(unittest.TestCase):
    def test_the_old_top_level_spellings_are_gone(self):
        for old in ("id", "release", "hand", "take-back"):
            self.assertNotIn(old, autana.COMMANDS)

    def test_lock_id_is_not_a_verb(self):
        self.assertNotIn("id", autana.LOCK_VERBS)
        self.assertFalse(hasattr(autana, "identify"))
        with self.assertRaises(SystemExit):
            autana.lock(["id"])

    def test_no_command_names_a_purpose_to_the_device(self):
        with mock.patch.object(autana, "call_device", return_value=0) as called, \
                mock.patch.object(autana, "close_process_tree"), \
                mock.patch.object(autana, "launch_process_tree") as started:
            started.return_value.wait.return_value = 0
            autana.reset([])
            autana.take_back([])
            autana.hand(["note"])
        for call in [*called.call_args_list, *started.call_args_list]:
            self.assertNotIn("--purpose", call.args[0])


class RenamedVerbAliasTests(unittest.TestCase):
    """Every old spelling in RENAMED_VERBS still works, printing the new
    one to stderr before calling straight through to the same handler."""

    def test_every_alias_forwards_and_announces_the_new_spelling(self):
        for old, (new, handler) in autana.RENAMED_VERBS.items():
            fake = mock.Mock(return_value=0)
            stream = io.StringIO()
            with mock.patch.dict(autana.COMMANDS, {old: autana.alias(old, new, fake)}), \
                    contextlib.redirect_stderr(stream):
                code = autana.COMMANDS[old](["x"])
            fake.assert_called_once_with(["x"])
            self.assertEqual(code, 0)
            self.assertIn(f"autana {old}: use `autana {new}`", stream.getvalue())

    def test_the_real_handlers_are_wired_up(self):
        expected = {"freeze": autana.freeze, "resume": autana.resume, "step": autana.step, "touch": autana.touch,
                   "imu": autana.imu, "batch": autana.batch}
        self.assertEqual({old: handler for old, (_, handler) in autana.RENAMED_VERBS.items()},
                         expected)

    def test_debug_framewatch_announces_the_top_level_spelling(self):
        stream = io.StringIO()
        with mock.patch.object(autana, "send", return_value=(0, ['{"allocs": 0}'])),                 contextlib.redirect_stderr(stream), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(autana.debug(["framewatch"]), 0)
        self.assertIn("autana debug framewatch: use `autana framewatch`", stream.getvalue())


class BoardOnlyCommandsTests(unittest.TestCase):
    """Every command that only talks to the board, never a project, must
    never call resolve_project(); a fresh clone with no launcher/ folder
    can still `autana tap 1 2` or `autana suite <name>` against whatever is
    already on the board."""

    def run_board_only(self, handler, args):
        status = mock.Mock(stdout='{"boards": []}', stderr="", returncode=0)
        popen = mock.Mock()
        popen.wait.return_value = 0
        with sent_reply((0, ["OK"])), \
             mock.patch.object(autana, "resolve_project",
                               side_effect=AssertionError("must not resolve a project")), \
             mock.patch.object(autana, "call_device", return_value=0), \
             mock.patch.object(autana, "capture_device", return_value=status), \
             mock.patch.object(autana, "close_process_tree"), \
             mock.patch.object(autana, "launch_process_tree", return_value=popen), \
             mock.patch.object(autana.sys.stdout, "isatty", return_value=False):
            return autana.run_command(handler, args)

    def test_board_only_commands_never_resolve_a_project(self):
        cases = [
            (autana.monitor, ["--follow"]),
            (autana.reset, []),
            (autana.status, []),
            (autana.buildid, []),
            (autana.tune, ["ridge_trail"]),
            (autana.perf, ["off"]),
            (autana.tap, ["1", "2"]),
            (autana.press, ["1", "2"]),
            (autana.drag, ["1", "2", "3", "4", "100"]),
            (autana.button, ["boot"]),
            (autana.screenshot, []),
            (autana.freeze, []),
            (autana.step, []),
            (autana.resume, []),
            (autana.apps, []),
            (autana.open_app, ["star"]),
            (autana.home, []),
            (autana.lock, ["take-back"]),
            (autana.debug, ["freeze"]),
            (autana.suite, ["run_gfx_suite"]),
        ]
        for handler, args in cases:
            with self.subTest(command=handler.__name__, args=args):
                self.run_board_only(handler, args)


class GlobalBoardTests(unittest.TestCase):
    """`autana --board SERIAL <command>` names the board, through one private
    variable every child reads; a caller's AUTANA_BOARD is ignored."""

    def run_main(self, argv, handler=None, environ=None):
        handler = handler or mock.Mock(return_value=0)
        with status_command(argv, environ or {}, handler):
            with self.assertRaises(SystemExit) as stop:
                autana.main()
        return stop.exception.code, handler

    def test_a_nested_process_inherits_the_board(self):
        seen = []

        def handler(args):
            seen.append(autana.subprocess.check_output(
                [sys.executable, "-c",
                 "import os, sys; print(os.environ[sys.argv[1]])", autana.BOARD_ENV],
                text=True).strip())
            return 0

        self.run_main(["--board", "90:70:69:FE:A3:08", "status"], handler)
        self.assertEqual(seen, ["90:70:69:FE:A3:08"])

    def test_a_callers_autana_board_is_ignored(self):
        seen = []
        environ = {key: value for key, value in autana.os.environ.items()
                   if key != autana.BOARD_ENV}
        environ["AUTANA_BOARD"] = "90:70:69:FE:A3:08"
        with mock.patch.dict(autana.os.environ, environ, clear=True):
            self.run_main(["status"], lambda args: seen.append(
                autana.os.environ.get(autana.BOARD_ENV)) or 0)
        self.assertEqual(seen, [None])


    def test_an_empty_board_is_rejected(self):
        code, handler = self.run_main(["--board", " ", "status"])
        self.assertIn("--board needs a board's USB serial number", str(code))
        handler.assert_not_called()


class ProjectSettingsTests(unittest.TestCase):
    """Every command reads the settings file of the project it acts on, and
    refuses to run on one it cannot trust."""

    def run_main(self, argv, handler):
        with mock.patch.dict(autana.COMMANDS, {"status": handler}), \
             mock.patch.object(autana.sys, "argv", ["autana", *argv]):
            with self.assertRaises(SystemExit) as stop:
                autana.main()
        return stop.exception.code

    def test_children_are_told_which_project_the_command_acts_on(self):
        seen = []
        with isolation.project() as project:
            make_project(project)
            self.run_main(["status", "--project", str(project)], lambda args: seen.append(
                autana.os.environ[autana.PROJECT_ENV]) or 0)
        self.assertEqual(seen, [str(project.resolve())])

    def test_a_child_autana_reads_its_own_checkouts_settings_not_an_outer_ones(self):
        seen = []
        with isolation.project() as outer, isolation.project() as inner:
            make_project(inner)
            with mock.patch.dict(autana.os.environ, {autana.PROJECT_ENV: str(outer)}):
                self.run_main(["status", "--project", str(inner)], lambda args: seen.append(
                    autana.os.environ[autana.PROJECT_ENV]) or 0)
                previous = Path.cwd()
                os.chdir(inner)
                try:
                    self.run_main(["status"], lambda args: seen.append(
                        autana.os.environ[autana.PROJECT_ENV]) or 0)
                finally:
                    os.chdir(previous)
        self.assertEqual(seen, [str(inner.resolve())] * 2)

    def test_an_unknown_key_stops_the_command_naming_the_file_and_the_key(self):
        handler = mock.Mock(return_value=0)
        with isolation.project() as project:
            make_project(project)
            (project / "autana.local.toml").write_text("recods = 'x'\n")
            code = self.run_main(["status", "--project", str(project)], handler)
        self.assertIn("autana.local.toml", str(code))
        self.assertIn("recods", str(code))
        handler.assert_not_called()

    def test_help_config_lists_every_key(self):
        text = autana.help_text(["config"])
        for key in autana.autana_config.KEYS:
            self.assertIn(key, text)

    def test_help_config_works_when_the_project_file_is_broken(self):
        with isolation.project() as project:
            (project / "autana.local.toml").write_text("recods = 'x'\n")
            with mock.patch.object(autana.sys, "argv", ["autana", "help", "config"]), \
                 contextlib.redirect_stdout(io.StringIO()) as printed, \
                 self.assertRaises(SystemExit) as stop:
                autana.main()
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("records", printed.getvalue())



class IdfNoteTests(unittest.TestCase):
    def note(self, local_commit, pinned_commit="a" * 40):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "launcher").mkdir()
            (Path(folder) / "launcher" / "idf-pin.json").write_text(json.dumps({"commit": pinned_commit}))
            import espressif
            with mock.patch.object(espressif, "idf_commit", return_value=local_commit), \
                 mock.patch.object(espressif, "require_idf", return_value=(Path(folder), Path(folder))), \
                 mock.patch.object(espressif, "idf_path", return_value=Path(folder)), \
                 mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                autana.idf_note(folder)
        return out.getvalue()

    def test_another_esp_idf_commit_is_a_note_naming_both(self):
        printed = self.note("b" * 40)
        self.assertIn("note: ESP-IDF", printed)
        self.assertIn("b" * 40, printed)
        self.assertIn("a" * 40, printed)

    def test_every_build_names_the_installation(self):
        self.assertIn("aaaaaaaa, pinned", self.note("a" * 40))

    def test_override_label(self):
        self.assertIn("bbbbbbbb, override", self.note("b" * 40))


if __name__ == "__main__":
    unittest.main()

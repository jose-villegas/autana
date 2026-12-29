"""The board lock as every command meets it: boards found by USB serial
number, the guard on each port primitive, what a lost lock stops, the flash
hand-off to build.sh and flash_image.sh, and the durations status estimates from."""

import isolation  # (first: keeps the suite out of real records)
import ast
import collections
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest import mock

DEVICE = Path(__file__).resolve().parents[1]
ENGINE = DEVICE.parents[1]
sys.path.insert(0, str(DEVICE))
import device  # noqa: E402
import build_lock  # noqa: E402  (on the path device sets up)
import device_lock  # noqa: E402
from fake_serial import FakeConnection, Replies, VanishingConnection
from suite_filter import SUITES_HEADER  # noqa: E402
import fake_esp_idf  # noqa: E402
import fake_flash  # noqa: E402
from autana_config import BOARD_ENV  # noqa: E402
from console_protocol import TUNE_END, TUNE_ERR

BOARD_A = "90:70:69:FE:A3:08"
BOARD_B = "90:70:69:FE:B1:22"
CANCELLATION_TIMEOUT_SECONDS = 5


def usb(serial, port):
    return types.SimpleNamespace(vid=device.ESPRESSIF_VID, serial_number=serial, device=port)


class FakeSerial:
    opened = []

    def __init__(self, port=None):
        self.port = port

    def open(self):
        FakeSerial.opened.append(self.port)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        return False


@contextlib.contextmanager
def plugged(*ports):
    """pyserial as device.py imports it, with `ports` on USB. The list can be
    changed while patched, as a board renumbering after a reset does."""
    listing = list(ports)
    list_ports = types.ModuleType("serial.tools.list_ports")
    list_ports.comports = lambda: list(listing)
    tools = types.ModuleType("serial.tools")
    tools.list_ports = list_ports
    serial = types.ModuleType("serial")
    serial.tools = tools
    serial.Serial = FakeSerial
    FakeSerial.opened = []
    with mock.patch.dict(sys.modules, {"serial": serial, "serial.tools": tools,
                                       "serial.tools.list_ports": list_ports}):
        yield listing


def durations_rows(store):
    path = store.root / device_lock.DURATIONS_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def replace_lock_once(store, started):
    """Hands BOARD_A's lock to another token once `started` exists, under the
    guard so a heartbeat cannot write the old token back over it."""
    def replace():
        deadline = time.monotonic() + 30
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        with store.guard(BOARD_A):
            lock = store.read_json(store.lock_path(BOARD_A))
            device_lock.write_json(store.lock_path(BOARD_A), dict(lock, token="other"))

    threading.Thread(target=replace, daemon=True).start()


class Store(unittest.TestCase):
    def setUp(self):
        self.root = isolation.scratch_root(self)
        self.store = device_lock.LockStore(self.root / "locks")


class HoldProcessTests(Store):
    def command(self, *words, wait="5"):
        return [sys.executable, str(DEVICE / "device.py"), "--board", BOARD_A,
                "--wait", wait, *words]

    def run_command(self, *words, env=None):
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        return subprocess.run(self.command(*words), capture_output=True, text=True,
                              env=env, timeout=20, **options)

    def setUp(self):
        super().setUp()
        self.environment = dict(os.environ, _AUTANA_DEVICE_LOCK_ROOT=str(self.store.root))
        self.environment.pop(device.TOKEN_ENV, None)

    def start_process(self, command, env=None, ready=None, **options):
        process = subprocess.Popen(command, env=env or self.environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **options)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        if ready is not None:
            deadline = time.monotonic() + 20
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists())
        return process

    def wait_for_queue(self, count, *, dead_pid=None):
        timeout = 20 if dead_pid is None else CANCELLATION_TIMEOUT_SECONDS
        deadline = time.monotonic() + timeout
        pending = self.store.status(BOARD_A)["queue"]
        while (len(pending) != count or
               (dead_pid is not None and device_lock.process_alive(dead_pid))) and time.monotonic() < deadline:
            time.sleep(0.05)
            pending = self.store.status(BOARD_A)["queue"]
        self.assertEqual(len(pending), count)
        if dead_pid is not None:
            self.assertFalse(device_lock.process_alive(dead_pid))
        return pending

    @unittest.skipUnless(os.name == "nt", "Windows launcher callers")
    def test_windows_launcher_preserves_the_real_caller(self):
        launcher = ENGINE / "tools" / "autana.cmd"
        for shell, suffix in (("powershell.exe", ".ps1"), ("cmd.exe", ".cmd")):
            with self.subTest(shell=shell):
                script = self.root / ("caller" + suffix)
                invocation = f'"{launcher}" --board {BOARD_A} lock take --until-released bench'
                script.write_text(("& " + invocation + "\nStart-Sleep -Seconds 2\n") if suffix == ".ps1"
                                  else ("@echo off\ncall " + invocation + "\nping -n 3 127.0.0.1 >nul\n"))
                command = ([shell, "-NoProfile", "-File", str(script)] if suffix == ".ps1"
                           else [shell, "/c", str(script)])
                process = subprocess.Popen(command, env=self.environment, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True)
                self.addCleanup(lambda p=process: p.kill() if p.poll() is None else None)
                stdout, stderr = process.communicate(timeout=20)
                self.assertEqual(process.returncode, 0, stderr)
                record = self.store.read_json(self.store.lock_path(BOARD_A))
                self.assertEqual(record["pid"], process.pid)
                self.assertEqual(record["token"], stdout.strip())
                self.store.release(BOARD_A, record["token"])

    @unittest.skipUnless(os.name == "nt", "Git Bash caller on Windows")
    def test_git_bash_take_uses_shell_winpid(self):
        bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        self.assertTrue(bash.is_file())
        launcher = (ENGINE / "tools/autana").as_posix()
        command = [str(bash), "-c",
                   'cat /proc/$$/winpid; '
                   f'token=$("{launcher}" --board {BOARD_A} lock take --until-released bench); '
                   'printf "%s\\n" "$token"; sleep 1']
        shell = self.start_process(command)
        caller = int(shell.stdout.readline().strip())
        token = shell.stdout.readline().strip()
        self.assertTrue(token)
        record = self.store.status(BOARD_A)["lock"]
        self.assertIsNotNone(record)
        self.assertEqual(record["pid"], caller)
        self.assertEqual(record["token"], token)
        shell.communicate(timeout=10)
        self.assertIsNotNone(self.store.status(BOARD_A)["reclaimable"])

    def test_wait_observes_release_lapse_death_and_never_enqueues(self):
        for ending in ("release", "lapse", "death", "human"):
            with self.subTest(ending=ending):
                owner = None
                if ending == "death":
                    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                             env=self.environment)
                    self.addCleanup(lambda p=owner: p.kill() if p.poll() is None else None)
                    words = ("take", "--until-released", "--pid", str(owner.pid), "bench")
                elif ending == "human":
                    words = ("hand-to-human", "--note", "bench")
                else:
                    words = ("take", "--for", "2" if ending == "lapse" else "30", "bench")
                taken = self.run_command(*words, env=self.environment)
                self.assertEqual(taken.returncode, 0, taken.stderr)
                before = self.store.lock_path(BOARD_A).read_bytes()
                waiter = subprocess.Popen(self.command("wait-free", "--cap", "5"),
                                          env=self.environment, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, text=True)
                self.addCleanup(lambda p=waiter: p.kill() if p.poll() is None else None)
                time.sleep(0.2)
                self.assertEqual(self.store.tickets(BOARD_A), [])
                self.assertEqual(self.store.lock_path(BOARD_A).read_bytes(), before)
                self.assertEqual(self.run_command("wait-free", "--cap", "0",
                                                 env=self.environment).returncode, device_lock.EXIT_BUSY)
                if ending == "release":
                    self.run_command("release", "--token", taken.stdout.strip(), env=self.environment)
                elif ending == "human":
                    self.store.end_human(BOARD_A)
                elif owner is not None:
                    owner.kill()
                    owner.wait(timeout=5)
                stdout, stderr = waiter.communicate(timeout=10)
                self.assertEqual(waiter.returncode, 0, stdout + stderr)
                self.assertEqual(self.store.tickets(BOARD_A), [])
                if ending in ("release", "human"):
                    self.assertFalse(self.store.lock_path(BOARD_A).exists())
                if ending in ("death", "lapse"):
                    self.assertEqual(self.store.lock_path(BOARD_A).read_bytes(), before)
                    self.store.release(BOARD_A, taken.stdout.strip())


    def test_real_cli_cancelled_take_gives_up_fifo_place(self):
        taken = self.run_command("take", "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        launcher = ENGINE / "tools" / ("autana.cmd" if os.name == "nt" else "autana")
        command = [str(launcher), "--board", BOARD_A, "--wait", "600",
                   "lock", "take", "cancelled"]
        first = self.start_process(command)
        [ticket] = self.wait_for_queue(1)
        self.addCleanup(self.stop_waiter, ticket["pid"])
        next_waiter = self.start_waiter(wait="600")
        self.wait_for_queue(2)
        if os.name == "nt":
            parents = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-Command",
                 f"$ancestor = {ticket['pid']}; "
                 "$deadline = (Get-Date).AddSeconds(10); "
                 "do { $entry = Get-CimInstance Win32_Process -Filter "
                 "('ProcessId=' + $ancestor); $ancestor = $entry.ParentProcessId } "
                 "while ($entry.CommandLine -notmatch 'scripts[\\\\/]autana[\\\\/]autana.py' "
                 "-and $ancestor -and (Get-Date) -lt $deadline); "
                 "if ($entry.CommandLine -notmatch 'scripts[\\\\/]autana[\\\\/]autana.py') "
                 "{ throw 'autana interpreter not found' }; $entry.ProcessId"],
                text=True)
            autana_pid = int(parents.strip())
            subprocess.run(["taskkill", "/F", "/PID", str(autana_pid)], check=True,
                           capture_output=True)
        else:
            import signal
            autana_pid = int(device_lock.linux_stat_fields(ticket["pid"])[1])
            arguments = Path(f"/proc/{autana_pid}/cmdline").read_bytes().split(b"\0")
            self.assertIn(str(ENGINE / "scripts/autana/autana.py").encode(), arguments,
                          "refusing to kill a process that is not the autana interpreter")
            os.kill(autana_pid, signal.SIGKILL)
        first.communicate(timeout=15)
        self.wait_for_queue(1, dead_pid=ticket["pid"])
        self.store.release(BOARD_A, taken.stdout.strip())
        stdout, stderr = next_waiter.communicate(timeout=15)
        self.assertEqual(next_waiter.returncode, 0, stdout + stderr)
        self.assertFalse(self.store.lock_path(BOARD_A).exists())

    @unittest.skipUnless(os.name == "nt", "Windows program launching Git Bash")
    def test_powershell_git_bash_drops_inherited_caller(self):
        self.environment[device_lock.CALLER_PID_ENV] = str(os.getpid())
        self.test_powershell_git_bash_preserves_caller()

    @unittest.skipUnless(os.name == "nt", "Windows program launching Git Bash")
    def test_powershell_git_bash_preserves_caller(self):
        script = self.root / "bash-caller.ps1"
        launcher = (ENGINE / "tools/autana").as_posix()
        bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
        script.write_text(f"& '{bash}' '{launcher}' --board {BOARD_A} lock take "
                          "--until-released bench\nStart-Sleep -Seconds 2\n")
        shell = self.start_process(["powershell.exe", "-NoProfile", "-File", str(script)])
        stdout, stderr = shell.communicate(timeout=20)
        self.assertEqual(shell.returncode, 0, stderr)
        record = self.store.read_json(self.store.lock_path(BOARD_A))
        self.assertEqual(record["pid"], shell.pid)
        self.assertEqual(record["token"], stdout.strip())
        self.store.release(BOARD_A, record["token"])



    def test_background_take_cancellation_from_shell(self):
        taken = self.run_command("take", "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        stop = self.root / "stop-background"
        token_file = self.root / "token.txt"
        launcher = ENGINE / "tools" / ("autana.cmd" if os.name == "nt" else "autana")
        if os.name == "nt":
            script = self.root / "background.ps1"
            script.write_text(
                f"$p = Start-Process '{launcher}' -ArgumentList '--board','{BOARD_A}',"
                f"'lock','take','queued' -RedirectStandardOutput '{token_file}' "
                "-NoNewWindow -PassThru; $null = $p.Handle\n"
                "$deadline = (Get-Date).AddSeconds(30)\n"
                f"while (!(Test-Path '{stop}') -and (Get-Date) -lt $deadline) "
                "{ Start-Sleep -Milliseconds 50 }\n"
                "taskkill /T /F /PID $p.Id | Out-Null\n$p.WaitForExit(); $p.ExitCode\n")
            command = ["powershell.exe", "-NoProfile", "-File", str(script)]
        else:
            import shlex
            script = self.root / "background.sh"
            script.write_text(
                f"{shlex.quote(str(launcher))} --board {BOARD_A} lock take queued "
                f"> {shlex.quote(str(token_file))} &\n"
                "waiter=$!\ndeadline=$((SECONDS+30))\n"
                f"while [ ! -f {shlex.quote(str(stop))} ] && [ $SECONDS -lt $deadline ]; "
                "do sleep 0.05; done\nkill $waiter\nwait $waiter\n")
            command = ["bash", str(script)]
        shell = self.start_process(command)
        [ticket] = self.wait_for_queue(1)
        self.addCleanup(self.stop_waiter, ticket["pid"])
        stop.touch()
        stdout, stderr = shell.communicate(timeout=30)
        self.wait_for_queue(0, dead_pid=ticket["pid"])
        self.assertEqual(token_file.read_text().strip(), "")
        self.store.release(BOARD_A, taken.stdout.strip())
        self.assertFalse(self.store.lock_path(BOARD_A).exists())

    def test_background_take_checks_exit_code_before_token(self):
        environment = dict(self.environment, **{BOARD_ENV: BOARD_A})
        environment["PATH"] = str(ENGINE / "tools") + os.pathsep + environment["PATH"]
        token_file = self.root / "background-token.txt"
        for busy in (False, True):
            with self.subTest(busy=busy):
                if busy:
                    taken = self.run_command("take", "bench", env=self.environment)
                    self.assertEqual(taken.returncode, 0, taken.stderr)
                if os.name == "nt":
                    script = self.root / "background-exit.ps1"
                    wait_args = "'--wait','0'," if busy else ""
                    script.write_text(
                        "$p = Start-Process autana -ArgumentList "
                        f"{wait_args}'lock','take','inspecting the panel' "
                        f"-RedirectStandardOutput '{token_file}' -NoNewWindow -PassThru; "
                        "$null = $p.Handle\n$p.WaitForExit(); $p.ExitCode\n")
                    command = ["powershell.exe", "-NoProfile", "-File", str(script)]
                else:
                    import shlex
                    script = self.root / "background-exit.sh"
                    wait_args = "--wait 0 " if busy else ""
                    script.write_text(
                        f"autana {wait_args}lock take inspecting the panel "
                        f"> {shlex.quote(str(token_file))} &\nwait $!\nexit $?\n")
                    command = ["bash", str(script)]
                result = subprocess.run(command, env=environment, capture_output=True,
                                        text=True, timeout=20)
                code = int(result.stdout.strip()) if os.name == "nt" else result.returncode
                self.assertEqual(code, device_lock.EXIT_BUSY if busy else 0, result.stderr)
                token = token_file.read_text().strip()
                if busy:
                    self.assertEqual(token, "")
                    self.store.release(BOARD_A, taken.stdout.strip())
                else:
                    self.assertTrue(self.store.check_token(BOARD_A, token))
                    self.store.release(BOARD_A, token)

    def stop_waiter(self, pid):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        else:
            import signal
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_parallel_borrowed_runs_have_independent_scopes(self):
        taken = self.run_command("take", "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        environment = dict(self.environment, **{device.TOKEN_ENV: taken.stdout.strip()})
        ready = self.root / "long-ready"
        finish = self.root / "short-finished"
        source = ("import pathlib,time; "
                  f"pathlib.Path({str(ready)!r}).touch(); "
                  f"finish=pathlib.Path({str(finish)!r}); "
                  "deadline=time.monotonic()+15; "
                  "exec('while not finish.exists() and time.monotonic()<deadline: time.sleep(0.05)'); "
                  "assert finish.exists()")
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        long = self.start_process(self.command("run", "--", sys.executable, "-c", source),
                                  env=environment, ready=ready, **options)
        short = self.run_command("run", "--", sys.executable, "-c", "pass", env=environment)
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertIsNone(long.poll())
        finish.touch()
        stdout, stderr = long.communicate(timeout=20)
        self.assertEqual(long.returncode, 0, stdout + stderr)
        self.store.release(BOARD_A, taken.stdout.strip())

    def test_cancelled_take_gives_up_fifo_place(self):
        taken = self.run_command("take", "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        first = self.start_process(self.command("take", "cancelled", wait="600"))
        [ticket] = self.wait_for_queue(1)
        self.addCleanup(self.stop_waiter, ticket["pid"])
        next_waiter = self.start_waiter(wait="600")
        self.wait_for_queue(2)
        first.kill()
        first.communicate(timeout=5)
        [pending] = self.wait_for_queue(1, dead_pid=ticket["pid"])
        self.assertNotEqual(pending["ticket"], ticket["ticket"])
        self.run_command("release", "--token", taken.stdout.strip(), env=self.environment)
        stdout, stderr = next_waiter.communicate(timeout=10)
        self.assertEqual(next_waiter.returncode, 0, stdout + stderr)
        self.assertEqual(self.store.tickets(BOARD_A), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux detached descendants")
    def test_borrow_reaps_its_detached_child_and_preserves_sibling(self):
        taken = self.run_command("take", "bench", env=self.environment)
        token = taken.stdout.strip()
        self.assertEqual(taken.returncode, 0, taken.stderr)
        environment = dict(self.environment, **{device.TOKEN_ENV: token})
        sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                   env=environment)
        self.addCleanup(lambda: sibling.kill() if sibling.poll() is None else None)
        child_file = self.root / "child-pid"
        source = ("import os,subprocess,sys,pathlib; "
                  f"assert os.environ[{device.TOKEN_ENV!r}] == {token!r}; "
                  "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'], "
                  "start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                  f"pathlib.Path({str(child_file)!r}).write_text(str(p.pid))")
        result = self.run_command("run", "--", sys.executable, "-c", source, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = int(child_file.read_text())
        self.addCleanup(subprocess.run, ["kill", "-KILL", str(pid)], capture_output=True)
        import lock_group
        self.assertFalse(lock_group.tagged(pid, token))
        try:
            environment = Path(f"/proc/{pid}/environ").read_bytes()
        except FileNotFoundError:
            environment = b""
        self.assertFalse(environment)
        self.assertIsNone(sibling.poll())
        self.assertEqual(self.store.status(BOARD_A)["lock"]["token"], token)

    def start_waiter(self, wait="5"):
        waiter = subprocess.Popen(self.command("run", "--", sys.executable, "-c", "pass", wait=wait),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  env=self.environment)
        self.addCleanup(lambda: waiter.kill() if waiter.poll() is None else None)
        time.sleep(0.2)
        self.assertIsNone(waiter.poll())
        return waiter

    def test_take_blocks_a_waiter_until_release_and_until_lapse(self):
        for duration in (None, "1"):
            words = ["take", "--for", duration, "bench"] if duration else ["take", "bench"]
            taken = self.run_command(*words, env=self.environment)
            self.assertEqual(taken.returncode, 0, taken.stderr)
            token = taken.stdout.strip()
            self.assertEqual(taken.stdout, token + "\n")
            waiter = self.start_waiter()
            if duration is None:
                released = self.run_command("release", "--token", token, env=self.environment)
                self.assertEqual(released.returncode, 0, released.stderr)
            stdout, stderr = waiter.communicate(timeout=10)
            self.assertEqual(waiter.returncode, 0, stdout + stderr)

    def test_token_command_passes_while_other_command_waits(self):
        taken = self.run_command("take", "bench", env=self.environment)
        token = taken.stdout.strip()
        self.assertEqual(taken.returncode, 0, taken.stderr)
        waiter = self.start_waiter()
        nested = self.run_command("run", "--", sys.executable, "-c", "pass",
                                  env=dict(self.environment, **{device.TOKEN_ENV: token}))
        self.assertEqual(nested.returncode, 0, nested.stderr)
        self.assertEqual(self.store.status(BOARD_A)["lock"]["token"], token)
        wrong = self.run_command("run", "--", sys.executable, "-c", "pass",
                                 env=dict(self.environment, **{device.TOKEN_ENV: "wrong"}))
        self.assertEqual(wrong.returncode, 1)
        self.assertIn("not live", wrong.stderr)
        self.assertEqual(len(self.store.tickets(BOARD_A)), 1)
        self.run_command("release", "--token", token, env=self.environment)
        waiter.communicate(timeout=10)
        self.assertEqual(waiter.returncode, 0)

    def test_run_accepts_duration_estimate(self):
        result = self.run_command("run", "--estimate", "30m", "--", sys.executable, "-c", "pass",
                                  env=self.environment)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_run_releases_or_keeps_on_failure_and_child_sees_token(self):
        for code in (0, 7):
            result = self.run_command("run", "--", sys.executable, "-c",
                                      f"import os,sys; assert os.environ.get('{device.TOKEN_ENV}'); sys.exit({code})",
                                      env=self.environment)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertIsNone(self.store.status(BOARD_A)["lock"])
        held = self.run_command("run", "--keep-on-failure", "2", "--", sys.executable,
                                "-c", "import sys; sys.exit(7)", env=self.environment)
        self.assertEqual(held.returncode, 7, held.stderr)
        self.assertIn("release early", held.stderr)
        self.assertIsNotNone(self.store.status(BOARD_A)["lock"])
        waiter = self.run_command("run", "--", sys.executable, "-c", "pass",
                                  env=self.environment)
        self.assertEqual(waiter.returncode, 0, waiter.stderr)
        success = self.run_command("run", "--keep-on-failure", "2", "--",
                                   sys.executable, "-c", "pass", env=self.environment)
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertIsNone(self.store.status(BOARD_A)["lock"])

    def test_released_and_lapsed_tokens_fail_without_queueing(self):
        for duration in (None, "0.2"):
            words = ["take", "--for", duration, "bench"] if duration else ["take", "bench"]
            taken = self.run_command(*words, env=self.environment)
            token = taken.stdout.strip()
            self.assertEqual(taken.returncode, 0, taken.stderr)
            if duration:
                time.sleep(0.3)
            else:
                self.run_command("release", "--token", token, env=self.environment)
            nested = self.run_command("run", "--", sys.executable, "-c", "pass",
                                      env=dict(self.environment, **{device.TOKEN_ENV: token}))
            self.assertEqual(nested.returncode, 1)
            self.assertIn("not live", nested.stderr)
            self.assertEqual(self.store.tickets(BOARD_A), [])

    def test_until_released_uses_owner_pid_and_next_waiter_reclaims_it(self):
        owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 env=self.environment)
        self.addCleanup(lambda: owner.kill() if owner.poll() is None else None)
        taken = self.run_command("take", "--until-released", "--pid", str(owner.pid),
                                 "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        entry = device_lock.status_entry(self.store, BOARD_A)
        self.assertEqual(entry["state"], "held")
        self.assertIsNone(entry["expires_at"])
        self.assertIn("until released", "\n".join(device_lock.status_lines(entry, time.time())))
        owner.kill()
        owner.wait(timeout=5)
        next_command = self.run_command("run", "--", sys.executable, "-c", "pass",
                                        env=self.environment)
        self.assertEqual(next_command.returncode, 0, next_command.stderr)
        self.assertIn("dead process", next_command.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux zombie owner")
    def test_until_released_reclaims_unreaped_owner(self):
        finish = self.root / "owner-finish"
        source = ("import pathlib,time; "
                  f"finish=pathlib.Path({str(finish)!r}); "
                  "deadline=time.monotonic()+20; "
                  "exec('while not finish.exists() and time.monotonic()<deadline: time.sleep(0.05)')")
        owner = self.start_process([sys.executable, "-c", source])
        self.addCleanup(owner.wait, timeout=5)
        taken = self.run_command("take", "--until-released", "--pid", str(owner.pid),
                                 "bench", env=self.environment)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        finish.touch()
        deadline = time.monotonic() + CANCELLATION_TIMEOUT_SECONDS
        while device_lock.linux_stat_fields(owner.pid)[0] != "Z" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(device_lock.linux_stat_fields(owner.pid)[0], "Z")
        self.assertFalse(device_lock.process_alive(owner.pid))
        next_command = self.run_command("run", "--", sys.executable, "-c", "pass",
                                        env=self.environment)
        self.assertEqual(next_command.returncode, 0, next_command.stderr)
        self.assertIn("dead process", next_command.stderr)
        owner.wait(timeout=5)

    def test_streamed_console_interrupt_stops_log_follower_and_releases_lock(self):
        import signal
        ready = self.root / "interrupt-ready"
        source = ("import pathlib,signal,time; signal.signal(signal.SIGINT,signal.SIG_IGN); "
                  f"pathlib.Path({str(ready)!r}).touch(); time.sleep(30)")
        log = self.root / "flash.log"
        log.touch()
        child = self.root / "interrupt-device.py"
        child.write_text(
            f"import sys; sys.path.insert(0, {str(DEVICE)!r})\n"
            "import device,device_lock,subprocess,time\n"
            f"with device.HeldLock(device_lock.LockStore(), {BOARD_A!r}, 'test', 'run', 5):\n"
            f"    print({('flash log: ' + str(log))!r}, flush=True)\n"
            f"    subprocess.Popen({[sys.executable, '-c', source]!r})\n"
            "    deadline = time.monotonic()+30\n"
            "    try:\n"
            "        while time.monotonic()<deadline: print('streaming',flush=True); time.sleep(0.05)\n"
            "    finally:\n"
            "        print('unwinding',flush=True); time.sleep(0.2)\n")
        driver = (f"import sys; sys.path.insert(0, {str(ENGINE / 'scripts/autana')!r}); "
                  "import autana; "
                  + ("import ctypes; ctypes.WinDLL('kernel32').SetConsoleCtrlHandler(None,False); "
                     if os.name == "nt" else "")
                  + f"autana.run_streaming_its_log({[sys.executable, '-u', str(child)]!r})")
        options = {}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NEW_CONSOLE
            startup = subprocess.STARTUPINFO()
            startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            options["startupinfo"] = startup
        else:
            options["start_new_session"] = True
        process = self.start_process([sys.executable, "-c", driver], ready=ready, **options)
        self.assertTrue(process.stdout.readline().startswith("flash log: "))
        self.assertEqual(process.stdout.readline().strip(), "streaming")
        started = time.monotonic()
        if os.name == "nt":
            sender = ("import ctypes,time; k=ctypes.WinDLL('kernel32'); k.FreeConsole(); "
                      f"assert k.AttachConsole({process.pid}); "
                      "assert k.SetConsoleCtrlHandler(None,True); "
                      "assert k.GenerateConsoleCtrlEvent(0,0); time.sleep(0.2)")
            subprocess.run([sys.executable, "-c", sender], check=True, timeout=5,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(process.pid, signal.SIGINT)
        stdout, stderr = process.communicate(timeout=CANCELLATION_TIMEOUT_SECONDS)
        self.assertLess(time.monotonic() - started, CANCELLATION_TIMEOUT_SECONDS)
        self.assertFalse(self.store.lock_path(BOARD_A).exists(), stdout + stderr)
        last = self.store.read_json(self.store.last_path(BOARD_A))
        self.assertEqual(last["how"], "released")

    @unittest.skipUnless(os.name == "nt", "Windows console Ctrl-Break")
    def test_ctrl_break_releases_lock_through_interrupt_unwind(self):
        sys.path.insert(0, str(ENGINE / "scripts" / "autana"))
        import autana

        for tool in ("device", "autana"):
            with self.subTest(tool=tool):
                ready = self.root / (tool + "-ready")
                child = self.root / "child.py"
                child_lifetime_seconds = 60
                child.write_text("from pathlib import Path\nimport time\n"
                                 f"Path({str(ready)!r}).touch()\n"
                                 f"time.sleep({child_lifetime_seconds})\n")
                command = (self.command("run", "--", sys.executable, str(child)) if tool == "device" else
                           [sys.executable, str(ENGINE / "scripts/autana/autana.py"), "--board", BOARD_A,
                            "lock", "run", "--", sys.executable, str(child)])
                process = self.start_process(
                    command, ready=ready,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
                self.addCleanup(process.communicate, timeout=autana.INTERRUPT_GRACE_SECONDS)
                lock = self.store.status(BOARD_A)["lock"]
                self.assertIsNotNone(lock)
                started = time.monotonic()
                process.send_signal(signal.CTRL_BREAK_EVENT)
                stdout, stderr = process.communicate(timeout=autana.INTERRUPT_GRACE_SECONDS)
                self.assertLess(time.monotonic() - started, autana.INTERRUPT_GRACE_SECONDS)
                self.assertFalse(device_lock.process_alive(lock["pid"]))
                status = device_lock.status_entry(self.store, BOARD_A, durations={})
                with self.subTest("normal release"):
                    self.assertIsNone(status["lapsed"], stdout + stderr)
                    self.assertFalse(self.store.lock_path(BOARD_A).exists())
                    last = self.store.read_json(self.store.last_path(BOARD_A))
                    self.assertEqual(last["how"], "released")
                with self.subTest("interrupted exit"):
                    self.assertEqual(process.returncode, device.EXIT_INTERRUPTED, stdout + stderr)

    def test_stale_take_token_names_how_to_clear_it(self):
        result = self.run_command("take", "bench", env=dict(
            self.environment, **{device.TOKEN_ENV: "stale"}))
        self.assertEqual(result.returncode, 1)
        self.assertIn("unset " + device.TOKEN_ENV, result.stderr)
        self.assertIn("drop --lock-token", result.stderr)
        self.assertEqual(self.store.tickets(BOARD_A), [])

    def test_autana_token_flag_runs_inside_hold(self):
        taken = self.run_command("take", "bench", env=self.environment)
        token = taken.stdout.strip()
        self.assertEqual(taken.returncode, 0, taken.stderr)
        cli = ENGINE / "scripts" / "autana" / "autana.py"
        nested = subprocess.run([sys.executable, str(cli), "--board", BOARD_A,
                                 "--lock-token", token, "lock", "run", "--",
                                 sys.executable, "-c", "import os; assert os.environ.get("
                                 "'_AUTANA_DEVICE_LOCK_TOKEN')"],
                                capture_output=True, text=True, env=self.environment, timeout=20)
        self.assertEqual(nested.returncode, 0, nested.stderr)
        wrong = subprocess.run([sys.executable, str(cli), "--board", BOARD_A,
                                "--lock-token", "wrong", "lock", "run", "--",
                                sys.executable, "-c", "pass"],
                               capture_output=True, text=True, env=self.environment, timeout=20)
        self.assertEqual(wrong.returncode, 1)
        self.assertEqual(self.store.tickets(BOARD_A), [])
        self.assertEqual(self.store.status(BOARD_A)["lock"]["token"], token)
        self.run_command("release", "--token", token, env=self.environment)

    def test_default_owner_pid_from_real_launcher_dies_with_its_shell(self):
        launcher = ENGINE / "tools" / ("autana.cmd" if os.name == "nt" else "autana")
        token_file = self.root / "launcher-token"
        if os.name == "nt":
            command = ["powershell", "-NoProfile", "-Command",
                       f"& '{launcher}' --board '{BOARD_A}' lock take --until-released bench "
                       f"> '{token_file}'; "
                       "Start-Sleep -Seconds 30"]
        else:
            command = ["bash", "-c", f"'{launcher}' --board '{BOARD_A}' lock take "
                       f"--until-released bench > '{token_file}'; sleep 30"]
        shell = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=self.environment)
        self.addCleanup(lambda: shell.kill() if shell.poll() is None else None)
        deadline = time.monotonic() + 10
        token = ""
        while time.monotonic() < deadline:
            token = token_file.read_text().strip() if token_file.exists() else ""
            if token or shell.poll() is not None:
                break
            time.sleep(0.05)
        self.assertTrue(token, "launcher did not print a token")
        held = self.store.read_json(self.store.lock_path(BOARD_A))
        self.assertEqual(held["pid"], shell.pid)
        shell.kill()
        shell.communicate(timeout=5)
        next_command = self.run_command("run", "--", sys.executable, "-c", "pass",
                                        env=self.environment)
        self.assertEqual(next_command.returncode, 0, next_command.stderr)
        self.assertIn("dead process", next_command.stderr)

    def test_killed_run_is_reclaimed_by_next_waiter(self):
        runner = subprocess.Popen(self.command("run", "--", sys.executable, "-c",
                                               "import time; time.sleep(30)"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=self.environment)
        self.addCleanup(lambda: runner.kill() if runner.poll() is None else None)
        deadline = time.monotonic() + 5
        while self.store.status(BOARD_A)["lock"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(self.store.status(BOARD_A)["lock"])
        runner.kill()
        runner.communicate(timeout=5)
        next_command = self.run_command("run", "--", sys.executable, "-c", "pass",
                                        env=self.environment)
        self.assertEqual(next_command.returncode, 0, next_command.stderr)
        self.assertIn("dead process", next_command.stderr)

    def test_nested_command_stops_when_its_timed_hold_lapses(self):
        taken = self.run_command("take", "--for", str(device_lock.HOLD_MAX_SECONDS), "bench",
                                 env=self.environment)
        token = taken.stdout.strip()
        self.assertEqual(taken.returncode, 0, taken.stderr)
        ready = self.root / "borrow-ready"
        source = ("import pathlib,time; "
                  f"pathlib.Path({str(ready)!r}).touch(); time.sleep(15)")
        nested = self.start_process(self.command("run", "--", sys.executable, "-c", source),
                                    env=dict(self.environment, **{device.TOKEN_ENV: token}), ready=ready)
        with self.store.guard(BOARD_A):
            record = self.store.read_json(self.store.lock_path(BOARD_A))
            self.assertEqual(record["token"], token)
            record["expires_at"] = self.store.now()
            device_lock.write_json(self.store.lock_path(BOARD_A), record)
        started = time.monotonic()
        stdout, stderr = nested.communicate(timeout=2 * device.HeldLock.HEARTBEAT_SECONDS)
        self.assertNotEqual(nested.returncode, 0)
        self.assertLess(time.monotonic() - started, 2 * device.HeldLock.HEARTBEAT_SECONDS)
        self.assertIn("lock was lost", stderr)


class PrimitiveGuardTests(Store):
    def test_every_port_primitive_asks_for_the_locked_port(self):
        tree = ast.parse((DEVICE / "device.py").read_text(encoding="utf-8"))
        primitives = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef)
            and not (node.args.args and node.args.args[0].arg == "port")  # handed its port, not asking
            and (any(isinstance(use, ast.Attribute) and use.attr == "Serial"
                     for use in ast.walk(node))  # a call or a subclass
                 or (any(isinstance(arg, ast.Constant) and arg.value == "esptool"
                         for arg in ast.walk(node))
                     and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                             and call.func.attr == "run"
                             or isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                             and call.func.id == "run_resetting" for call in ast.walk(node))))
        }
        self.assertEqual(primitives, {"open_serial", "reset"})
        for name in primitives:
            with self.subTest(name=name), mock.patch.object(
                    device, "locked_port", side_effect=RuntimeError("no lock")) as guard:
                with self.assertRaisesRegex(RuntimeError, "no lock"):
                    getattr(device, name)()
                guard.assert_called_once()

    def test_no_lock_no_port(self):
        with plugged(usb(BOARD_A, "COM5")):
            with self.assertRaisesRegex(RuntimeError, "requires the device lock"):
                device.open_serial()

    def test_a_replaced_or_stale_lock_refuses_the_port(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        with plugged(usb(BOARD_A, "COM5")), device.HeldLock(store, BOARD_A, "a", "send", 0) as held:
            self.assertEqual(device.locked_port(), "COM5")
            path = store.lock_path(BOARD_A)
            device_lock.write_json(path, dict(held.held, token="replacement"))
            with self.assertRaises(device.LockLost):
                device.locked_port()
            device_lock.write_json(path, held.held)
            clock[0] += device_lock.DEFAULT_STALE_SECONDS + 1
            with self.assertRaises(device.LockLost):
                device.locked_port()
            clock[0] -= device_lock.DEFAULT_STALE_SECONDS + 1

    def test_a_nested_lock_restores_the_outer_one(self):
        inner_store = device_lock.LockStore(self.root / "inner")
        with device.HeldLock(self.store, BOARD_A, "a", "send", 0) as outer:
            with mock.patch.dict(os.environ, {device.TOKEN_ENV: ""}), \
                    device.HeldLock(inner_store, BOARD_A, "b", "send", 0) as inner:
                self.assertIs(device.ACTIVE_LOCK.held, inner)
            self.assertIs(device.ACTIVE_LOCK.held, outer)

    def test_a_second_process_cannot_take_a_live_lock_and_a_reclaim_stops_the_first(self):
        probe = ("import sys, time; sys.path.insert(0, sys.argv[1]); import device_lock; "
                 "s = device_lock.LockStore(sys.argv[2], now=lambda: time.time() + float(sys.argv[4])); "
                 "print(bool(s.acquire(sys.argv[3], 'second', 'send', wait=0)))")
        # No heartbeat inside the test: one landing between the reclaim and
        # the restore below would find the lock lost and fail the exit.
        with mock.patch.object(device.HeldLock, "HEARTBEAT_SECONDS", 3600), \
                device.HeldLock(self.store, BOARD_A, "first", "listen", 0) as held:
            def second(offset):
                return subprocess.run([sys.executable, "-c", probe, str(DEVICE),
                                       str(self.store.root), BOARD_A, str(offset)],
                                      capture_output=True, text=True).stdout.strip()
            self.assertEqual(second(0), "False")
            self.assertEqual(second(device_lock.DEFAULT_STALE_SECONDS + 1), "True")
            with self.assertRaises(device.LockLost):
                device.require_live_lock()
            device_lock.write_json(self.store.lock_path(BOARD_A), held.held)

    def test_check_token_refuses_a_foreign_missing_stale_or_dead_lock(self):
        held = self.store.acquire(BOARD_A, "agent", "flash")

        def check(token):
            with mock.patch.object(device_lock, "default_root", return_value=self.store.root):
                return device.main(["--board", " " + BOARD_A.lower() + "\n",
                                    "check-token", "--token", token])
        self.assertEqual(check(held["token"]), 0)
        self.assertNotEqual(check("foreign"), 0)
        self.store.lock_path(BOARD_A).unlink()
        self.assertNotEqual(check(held["token"]), 0)
        device_lock.write_json(self.store.lock_path(BOARD_A), dict(held, heartbeat_at=1))
        self.assertNotEqual(check(held["token"]), 0)
        device_lock.write_json(self.store.lock_path(BOARD_A),
                              dict(held, heartbeat_at=time.time(), pid=99999999))
        self.assertNotEqual(check(held["token"]), 0)


class BoardTests(Store):
    """Boards are named by USB serial number; two plugged in at once are two
    boards with two locks."""

    def test_the_only_board_plugged_in_is_found_without_a_name(self):
        with plugged(usb(BOARD_A.lower(), "COM5")):
            self.assertEqual(device.find_board(), device.Board(BOARD_A, "COM5"))

    def test_autana_board_picks_one_of_two_by_serial(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")), \
                mock.patch.dict(os.environ, {BOARD_ENV: BOARD_B.lower()}):
            self.assertEqual(device.find_board(), device.Board(BOARD_B, "COM7"))
            self.assertEqual(device.find_board(BOARD_A), device.Board(BOARD_A, "COM5"))

    def test_a_callers_autana_board_is_ignored(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")), \
                mock.patch.dict(os.environ, {"AUTANA_BOARD": BOARD_B}):
            with self.assertRaises(RuntimeError):
                device.find_board()

    def test_two_boards_and_none_chosen_fails_naming_both(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")):
            with self.assertRaises(RuntimeError) as caught:
                device.find_board()
        self.assertNotIsInstance(caught.exception, device.NoBoard)
        self.assertIn(BOARD_A, str(caught.exception))
        self.assertIn(BOARD_B, str(caught.exception))

    def test_a_board_not_on_usb_is_no_board(self):
        with plugged(usb(BOARD_A, "COM5")):
            with self.assertRaises(device.NoBoard):
                device.find_board(BOARD_B)
        with plugged():
            with self.assertRaises(device.NoBoard):
                device.find_board()

    def test_each_board_locks_independently(self):
        self.assertTrue(self.store.acquire(BOARD_A, "a", "flash"))
        self.assertTrue(self.store.acquire(BOARD_B, "b", "flash"))
        self.assertIsNone(self.store.acquire(BOARD_A, "c", "flash", wait=0))
        self.assertEqual(self.store.boards(), [BOARD_A, BOARD_B])

    def status(self, *argv):
        with mock.patch.object(device_lock, "default_root", return_value=self.store.root), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(device.main(["status", *argv]), 0)
        return output.getvalue()

    def test_status_json_lists_every_board_plugged_in_or_locked(self):
        self.store.acquire(BOARD_A, "alice", "flash")
        self.store.reserve_human("90:70:69:FE:C0:01", "maintainer", "on the bench")
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")):
            boards = json.loads(self.status("--json"))["boards"]
        by_board = {entry["board"]: entry for entry in boards}
        self.assertEqual(list(by_board), sorted(by_board))
        self.assertEqual((by_board[BOARD_A]["port"], by_board[BOARD_A]["state"],
                          by_board[BOARD_A]["holder"]),
                         ("COM5", "held", {"owner": "alice", "purpose": "autana flash",
                                           "protocol": device.device_lock.LOCK_PROTOCOL,
                                           "autana_version": device.device_lock.__version__}))
        self.assertEqual((by_board[BOARD_B]["port"], by_board[BOARD_B]["state"]),
                         ("COM7", "unlocked"))
        self.assertEqual((by_board["90:70:69:FE:C0:01"]["port"],
                          by_board["90:70:69:FE:C0:01"]["state"]), (None, "human"))
        self.assertEqual(set(by_board[BOARD_B]), {
            "board", "port", "state", "holder", "since", "estimated_free", "estimated_start", "lapsed",
            "expires_at", "waiting"})

    def test_status_names_one_board_when_one_is_chosen(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")):
            with mock.patch.dict(os.environ, {BOARD_ENV: BOARD_B}):
                text = self.status()
        self.assertEqual(text, f"{device.short_id(BOARD_B)} {BOARD_B} COM7\n  unlocked\nheavy: unlocked\n")

    def test_status_keeps_a_reclaimable_lock_visible(self):
        device_lock.write_json(self.store.lock_path(BOARD_A), {
            "acquired_at": 1, "board": BOARD_A, "heartbeat_at": 1, "host": "elsewhere",
            "kind": "listen", "owner": "gone", "pid": 1, "purpose": "listen", "token": "t"})
        with plugged():
            entry = json.loads(self.status("--json"))["boards"][0]
        self.assertEqual((entry["state"], entry["lapsed"]),
                         ("unlocked", {"owner": "gone", "purpose": "listen",
                                       "reason": "heartbeat expiry", "at": None}))


class PortFollowingTests(Store):
    """A reset can bring the board back on another COM number; the lock is
    the board's, so every port operation looks the port up again."""

    def test_open_and_reset_use_the_port_the_board_has_now(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM6")) as ports, \
                mock.patch.object(device.subprocess, "run",
                                  return_value=subprocess.CompletedProcess([], 0)) as run, \
                mock.patch.object(device, "python_with_pyserial", return_value="python"), \
                mock.patch.object(device, "reconnect_after_reset"), \
                device.HeldLock(self.store, BOARD_A, "a", "reset", 0):
            device.open_serial()
            device.reset()
            ports[:] = [usb(BOARD_B, "COM5"), usb(BOARD_A, "COM9")]
            device.open_serial()
            device.reset()
        # A reset opens the port first, to wait out a straggler still holding it.
        self.assertEqual(FakeSerial.opened, ["COM5", "COM5", "COM9", "COM9"])
        reset_ports = [call.args[0][call.args[0].index("-p") + 1] for call in run.call_args_list]
        self.assertEqual(reset_ports, ["COM5", "COM9"])

    def test_a_board_off_usb_is_waited_for_not_mistaken(self):
        with plugged() as ports, device.HeldLock(self.store, BOARD_A, "a", "reset", 0):
            def back(unused_seconds):
                ports[:] = [usb(BOARD_A, "COM9")]
            connection = device.open_when_free(5, sleep=back)
        self.assertEqual(connection.port, "COM9")


class LostLockTests(Store):
    def lose_heartbeat(self, held):
        with mock.patch.object(self.store, "heartbeat", return_value=False):
            self.assertTrue(held.lost.wait(5))

    def test_a_lost_heartbeat_alone_stops_the_next_port_operation(self):
        with plugged(usb(BOARD_A, "COM5")), \
                mock.patch.object(device.HeldLock, "HEARTBEAT_SECONDS", 0.01), \
                contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(device.LockLost):
            with device.HeldLock(self.store, BOARD_A, "a", "listen", 0) as held:
                self.lose_heartbeat(held)
                self.assertTrue(self.store.check_token(BOARD_A, held.held["token"]))
                with self.assertRaises(device.LockLost):
                    device.open_serial()
                with self.assertRaises(device.LockLost):
                    device.reset()

    def test_a_lost_heartbeat_stops_a_capture_mid_read(self):
        class Endless(Replies):
            def read(self, size):
                data = super().read(size)
                self.data = data
                return data

        with mock.patch.object(device.HeldLock, "HEARTBEAT_SECONDS", 0.01), \
                contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(device.LockLost):
            with device.HeldLock(self.store, BOARD_A, "a", "listen", 0) as held:
                self.lose_heartbeat(held)
                started = time.monotonic()
                with self.assertRaises(device.LockLost):
                    device.capture(Endless(b"line\n"), self.root / "capture.log", 30, None, complete=None)
                self.assertLess(time.monotonic() - started, 5)

    def test_a_heartbeat_on_a_stale_lock_is_refused(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        held = store.acquire(BOARD_A, "a", "listen")
        clock[0] += device_lock.DEFAULT_STALE_SECONDS - 1
        self.assertTrue(store.heartbeat(BOARD_A, held["token"]))
        clock[0] += device_lock.DEFAULT_STALE_SECONDS + 1
        self.assertFalse(store.heartbeat(BOARD_A, held["token"]))

    def test_a_replaced_lock_raises_at_exit_and_records_the_loss(self):
        with self.assertRaises(device.LockLost):
            with device.HeldLock(self.store, BOARD_A, "a", "send", 0) as held:
                device_lock.write_json(self.store.lock_path(BOARD_A),
                                      dict(held.held, token="replacement"))
        self.assertEqual(durations_rows(self.store)[-1]["error"], "device lock was lost")

    def test_a_command_that_kept_its_lock_ends_cleanly(self):
        with device.HeldLock(self.store, BOARD_A, "a", "send", 0):
            pass
        self.assertIsNone(durations_rows(self.store)[-1]["error"])
        self.assertIsNone(self.store.status(BOARD_A)["lock"])

    def reopen_after_reset(self, reconnected):
        connection = VanishingConnection([b"boot line\n"])
        with mock.patch.object(device, "open_when_free", return_value=connection), \
                mock.patch.object(device, "reconnect_after_reset", side_effect=reconnected), \
                contextlib.redirect_stderr(io.StringIO()):
            return device.capture_after_reset(self.root / "reset.log", 30, None, connection=connection)

    def test_a_reopen_after_reset_ends_port_lost_only_on_usb_absence(self):
        with device.HeldLock(self.store, BOARD_A, "a", "reset", 0):
            self.assertEqual(self.reopen_after_reset(device.PortUnavailable("gone"))[1],
                             "port lost")
            with self.assertRaises(device.LockLost):
                self.reopen_after_reset(device.LockLost())
            with self.assertRaisesRegex(RuntimeError, "several boards"):
                self.reopen_after_reset(RuntimeError("several boards are plugged in"))

    def test_send_stops_on_a_lost_lock(self):
        class Silent(FakeConnection):
            def __init__(self, held):
                super().__init__()
                self.held = held

            def read(self, size):
                data = super().read(size)
                self.held.lost.set()
                return data

        args = Namespace(owner="a", purpose="send", wait=0, line="TUNE", reply="TUNE",
                         until=[TUNE_END], seconds=30, optional=False)
        with mock.patch.object(device, "open_when_free",
                               side_effect=lambda: Silent(device.ACTIVE_LOCK.held)):
            started = time.monotonic()
            with self.assertRaises(device.LockLost):
                device.send(args, self.store, BOARD_A)
        self.assertLess(time.monotonic() - started, 5)

    def test_screenshot_stops_on_a_lost_lock(self):
        import screenshot as screenshot_tool

        def lost_mid_read(unused_connection, unused_timeout, on_status=None):
            device.ACTIVE_LOCK.held.lost.set()
            return b"png", "{}"

        args = Namespace(owner="a", purpose="screenshot", wait=0, timeout=1,
                         out=str(self.root / "shot.png"), framebuffer=False, as_shown=False)
        with mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                mock.patch.object(screenshot_tool, "read_screenshot", lost_mid_read), \
                mock.patch.object(screenshot_tool, "write_capture") as written:
            with self.assertRaises(device.LockLost):
                device.screenshot(args, self.store, BOARD_A)
        written.assert_not_called()


class ClockTests(Store):
    reply = "TIME utc=946684800 tz=UTC0 local=2000-01-01T00:00:00 rtc=946684800 drift_ms=0 synced_s=10"

    def test_board_time_sends_read_or_set_under_lock(self):
        import rtc_time

        connection = object()

        def exchange(port, line, prefix, endings, seconds):
            self.assertTrue(self.store.check_token(BOARD_A, device.ACTIVE_LOCK.held.held["token"]))
            self.assertIs(port, connection)
            self.assertEqual(line, "TIME" if read else "TIME SET 946684800 UTC0")
            self.assertEqual((prefix, endings), ("TIME", ("TIME",)))
            return [self.reply], True, True

        for read, reply_json in ((True, False), (False, False), (False, True)):
            args = Namespace(owner="agent", wait=0, read=read, reply_json=reply_json)
            with self.subTest(read=read, reply_json=reply_json), \
                    mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext(connection)), \
                    mock.patch.object(device, "exchange", side_effect=exchange), \
                    mock.patch.object(rtc_time, "host_posix_tz", return_value=("Etc/UTC", "UTC0")) as zone, \
                    mock.patch.object(rtc_time.time, "time_ns", return_value=946684800000000000), \
                    mock.patch.object(rtc_time.time, "sleep"), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(device.board_time(args, self.store, BOARD_A), 0)
                self.assertEqual(zone.call_count, 0 if read else 1)
                if reply_json:
                    self.assertEqual(json.loads(output.getvalue()),
                                     dict(reply=self.reply, fields=rtc_time.parse_time_reply(self.reply)))
                else:
                    self.assertEqual(output.getvalue().strip(), self.reply)
            self.assertIsNone(self.store.status(BOARD_A)["lock"])

    def test_board_time_rejects_absent_malformed_and_error_replies(self):
        args = Namespace(owner="agent", wait=0, read=True, reply_json=False)
        for replies, message in (([], "no TIME reply"),
                                 (["TIME malformed"], "invalid TIME reply"),
                                 (["TIME error rtc"], "TIME error rtc")):
            with self.subTest(replies=replies), \
                    mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                    mock.patch.object(device, "exchange", return_value=(replies, bool(replies), False)), \
                    self.assertRaisesRegex(RuntimeError, message):
                device.board_time(args, self.store, BOARD_A)
            self.assertIsNone(self.store.status(BOARD_A)["lock"])


class FlashTests(Store):
    def args(self, variant="dev", out=None):
        worktree = fake_flash.worktree(self.root / "engine")
        return Namespace(owner="agent", purpose="flash", wait=0, variant=variant,
                         worktree=str(worktree), out=out)

    @contextlib.contextmanager
    def scripts(self, **fakes):
        with mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                mock.patch.object(device, "reconnect_after_reset",
                                  side_effect=lambda: (device.require_live_lock(), FakeConnection())[1]), \
                mock.patch.object(device, "run_to_end", side_effect=fake_flash.scripts(**fakes)), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                yield
            finally:
                self.output = output.getvalue()

    def test_flash_waits_for_console_then_syncs_clock_under_lock_except_release(self):
        for variant in ("dev", "diag", "release"):
            with self.subTest(variant=variant):
                args = self.args(variant)
                events = []

                def console(args, board, build_id, acquired_at, connection):
                    self.assertEqual(build_id, "abc")
                    self.assertTrue(self.store.check_token(board, device.ACTIVE_LOCK.held.held["token"]))
                    connection.close()
                    events.append("console")

                def sync():
                    self.assertTrue(self.store.check_token(BOARD_A, device.ACTIVE_LOCK.held.held["token"]))
                    events.append("sync")

                with self.scripts(), mock.patch.object(device.device_lock, "LockStore", return_value=self.store), \
                        mock.patch.object(device, "board_for_lock", return_value=(BOARD_A, None)), \
                        mock.patch.object(device, "await_console", side_effect=console), \
                        mock.patch.object(device, "sync_clock_after_flash", side_effect=sync):
                    self.assertEqual(device.main(["--board", BOARD_A, "flash", "--variant", variant,
                                                  "--worktree", args.worktree]), 0)
                self.assertEqual(events, [] if variant == "release" else ["console", "sync"])
                self.assertIsNone(self.store.status(BOARD_A)["lock"])

    def test_flash_clock_errors_warn_but_lock_failures_propagate(self):
        args = self.args()
        for error, code in ((OSError, 0), (RuntimeError, 0), (ValueError, 0),
                            (device.LockBusy, device_lock.EXIT_BUSY), (device.LockLost, 1)):
            with self.subTest(error=error), self.scripts(), \
                    mock.patch.object(device.device_lock, "LockStore", return_value=self.store), \
                    mock.patch.object(device, "board_for_lock", return_value=(BOARD_A, None)), \
                    mock.patch.object(device, "await_console"), \
                    mock.patch.object(device, "exchange_time", side_effect=error("clock failure")), \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(device.main(["--board", BOARD_A, "flash", "--variant", "dev",
                                              "--worktree", args.worktree]), code)
                self.assertIn("clock failure", stderr.getvalue())
                self.assertEqual("warning: could not synchronize board clock" in stderr.getvalue(), code == 0)
            self.assertIsNone(self.store.status(BOARD_A)["lock"])

    def flash(self, store=None, variant="dev", out=None, **fakes):
        store = store or self.store
        args = self.args(variant, out)
        with self.scripts(**fakes), device.build_image(args, BOARD_A) as built:
            with device.HeldLock(store, BOARD_A, built.args.owner, "flash", 0) as held:
                _, connection = device.write_image(built, store, BOARD_A, held)
                connection.close()
        return self.output

    def entry(self):
        index = isolation.RECORDS / "index.jsonl"
        return json.loads(index.read_text(encoding="utf-8").splitlines()[-1])

    def test_every_variant_names_its_build_and_says_its_boot_is_unverified(self):
        for variant in ("release", "dev", "diag"):
            with self.subTest(variant=variant):
                output = self.flash(variant=variant)
                self.assertIn("flashed BUILD_ID=abc (esptool hash verified; boot not verified)",
                              output)
                self.assertEqual((self.entry()["board"], self.entry()["build_id"]),
                                 (BOARD_A, "abc"))

    def test_a_reused_log_path_starts_fresh(self):
        log = self.root / "flash.log"
        log.write_bytes(b"BUILD_ID=stale\n")
        self.flash(out=str(log))
        self.assertNotIn(b"stale", log.read_bytes())
        self.assertEqual(self.entry()["build_id"], "abc")

    def records(self):
        return sorted(path.relative_to(isolation.RECORDS).as_posix()
                      for path in isolation.RECORDS.rglob("*"))

    @contextlib.contextmanager
    def snapshots(self):
        """Every snapshot folder device.py makes while this is entered."""
        made = []
        real = device.new_image_directory

        def recorded():
            made.append(real())
            return made[-1]

        with mock.patch.object(device, "new_image_directory", side_effect=recorded):
            yield made

    def test_the_snapshot_is_gone_after_the_write_and_nothing_image_sized_is_recorded(self):
        seen = []
        with self.snapshots() as made:
            self.flash(write=lambda command, **unused: seen.append(Path(command[-1])))
        self.assertEqual(seen, made)
        self.assertFalse(made[0].exists())
        self.assertFalse([name for name in self.records()
                          if name.endswith((".image", ".bin", "flash_args", "build_id.txt"))])

    def test_the_snapshot_is_gone_after_a_failed_write_a_failed_build_and_an_abort(self):
        def failing(command, **unused_keywords):
            raise subprocess.CalledProcessError(2, command)

        def interrupted(command, **unused_keywords):
            raise KeyboardInterrupt

        for fakes, raised in (({"write": failing}, RuntimeError),
                              ({"build": failing}, RuntimeError),
                              ({"write": interrupted}, KeyboardInterrupt),
                              ({"build": interrupted}, KeyboardInterrupt)):
            with self.subTest(fakes=sorted(fakes)), self.snapshots() as made:
                with self.assertRaises(raised):
                    self.flash(**fakes)
                self.assertEqual(len(made), 1)
                self.assertFalse(made[0].exists())

    def test_the_snapshot_is_gone_as_soon_as_the_write_ends(self):
        with self.snapshots() as made, self.scripts(), \
                device.build_image(self.args(), BOARD_A) as built:
            with device.HeldLock(self.store, BOARD_A, built.args.owner, "flash", 0) as held:
                _, connection = device.write_image(built, self.store, BOARD_A, held)
                connection.close()
            self.assertFalse(made[0].exists())

    def test_batch_and_selftest_record_the_snapshots_id_from_a_write_that_prints_none(self):
        silent_write = lambda command, stdout, **unused: stdout.write(b"=== Done ===\n")
        expected = []

        def suite(args, store, board, **unused_keywords):
            expected.append(args.expect_build_id)
            if args.out:
                Path(args.out).write_text(":1:test_one:PASS\n", encoding="utf-8")
            return 0

        worktree = fake_flash.worktree(self.root / "engine")
        batch = Namespace(owner="agent", purpose="p", wait=0, worktree=str(worktree),
                          variant="diag", suite=["run_gfx_suite"], runs=1, perf_scope=False,
                          flash=True, max_seconds=5, idle_seconds=None, out=None,
                          expect_build_id=None)
        selftest = Namespace(owner="agent", purpose="p", wait=0, worktree=str(worktree), out=None,
                             perf_scope=False, max_seconds=5, idle_seconds=None)
        with self.scripts(write=silent_write), \
                mock.patch.object(device, "registered_suites", return_value=batch.suite), \
                mock.patch.object(device, "run_suite", side_effect=suite), \
                mock.patch.object(device, "await_console"), \
                mock.patch.object(device, "reset_and_capture",
                                  return_value=(b"BUILD_ID=abc\nSELFTEST_COMPLETE failures=0\n",
                                                "complete")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(device.batch(batch, self.store, BOARD_A), 0)
            self.assertEqual(expected, ["abc"])
            self.assertEqual(device.selftest(selftest, self.store, BOARD_A), 0)
        flashes = [json.loads(line) for line in (isolation.RECORDS
                                                 / "index.jsonl").read_text().splitlines()
                   if json.loads(line)["command"] == "flash"]
        self.assertEqual([(entry["build_id"], entry["error"]) for entry in flashes[-2:]],
                         [("abc", None), ("abc", None)])

    def test_two_flashes_in_one_second_keep_their_own_snapshots(self):
        first_args, second_args = self.args(), self.args()
        written = []

        def write(command, **unused_keywords):
            written.append((Path(command[-1]) / "build_id.txt").read_text().strip())

        builds = iter(["first", "second"])

        def build(command, cwd, **unused_keywords):
            fake_flash.write_image(Path(cwd) / "launcher" / "build.dev", next(builds))

        with mock.patch.object(device, "now", return_value=datetime(2026, 9, 27, 12, 0, 0)), \
                self.scripts(build=build, write=write), \
                device.build_image(first_args, BOARD_A) as first, \
                device.build_image(second_args, BOARD_A) as second:
            self.assertNotEqual(first.image, second.image)
            with device.HeldLock(self.store, BOARD_A, first.args.owner, "flash", 0) as held:
                _, connection = device.write_image(first, self.store, BOARD_A, held)
                connection.close()
            with device.HeldLock(self.store, BOARD_A, second.args.owner, "flash", 0) as held:
                _, connection = device.write_image(second, self.store, BOARD_A, held)
                connection.close()
        self.assertEqual(written, ["first", "second"])

    def test_the_build_runs_with_the_board_free_for_anyone_else(self):
        seen = []

        def build(command, cwd, stdout, **unused_keywords):
            source = ("import sys; sys.path.insert(0, sys.argv[1]); import device_lock; "
                      "store = device_lock.LockStore(sys.argv[2]); "
                      "held = store.acquire(sys.argv[3], 'someone-else', 'flash'); "
                      "print(bool(held)); store.release(sys.argv[3], held['token'])")
            environment = dict(os.environ, **{device.autana_config.HEAVY_TOKEN_ENV: ""})
            result = subprocess.run([sys.executable, "-c", source, str(Path(device_lock.__file__).parent),
                                     str(self.store.root), BOARD_A], env=environment,
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            seen.append(result.stdout.strip() == "True")
            fake_flash.write_image(Path(cwd) / "launcher" / "build.dev", "abc")

        self.flash(build=build)
        self.assertEqual(seen, [True])
        self.assertEqual(self.entry()["build_id"], "abc")

    def test_a_flash_records_when_it_took_the_lock_after_its_build(self):
        built_at = []

        def build(command, cwd, **unused_keywords):
            fake_flash.write_image(Path(cwd) / "launcher" / "build.dev", "abc")
            time.sleep(0.05)
            built_at.append(datetime.now())

        self.flash(build=build)
        self.assertIsNotNone(self.entry()["acquired_at"])
        self.assertGreaterEqual(datetime.fromisoformat(self.entry()["acquired_at"]),
                                built_at[0].replace(microsecond=0))
        self.assertGreater(datetime.fromisoformat(self.entry()["acquired_at"]),
                           datetime.fromisoformat(self.entry()["started_at"]))

    def test_a_failed_build_never_takes_the_lock(self):
        def failing_build(command, stdout, **unused_keywords):
            stdout.write(b"error: it does not compile\n")
            raise subprocess.CalledProcessError(1, command)

        with mock.patch.object(self.store, "acquire", wraps=self.store.acquire) as acquire, \
                self.assertRaisesRegex(RuntimeError, "build.sh failed .exit 1.: "
                                                     "error: it does not compile"):
            self.flash(build=failing_build)
        acquire.assert_not_called()
        self.assertIn("build.sh failed", self.entry()["error"])
        self.assertIsNone(self.entry()["acquired_at"])

    def test_the_build_and_the_flash_share_one_log(self):
        self.flash()
        log = Path(self.entry()["capture_path"]).read_bytes()
        self.assertEqual(log.replace(b"\r\n", b"\n"), b"built\nwrote abc\n")

    def test_the_write_is_the_snapshot_even_after_a_rebuild_of_its_directory(self):
        written = []

        def write(command, stdout, **unused_keywords):
            image = Path(command[-1])
            written.append((image / "launcher.bin").read_bytes())

        args = self.args()
        with self.scripts(write=write), device.build_image(args, BOARD_A) as built:
            fake_flash.write_image(built.build_dir, "xyz", app=b"another build")
            with device.HeldLock(self.store, BOARD_A, built.args.owner, "flash", 0) as held:
                _, connection = device.write_image(built, self.store, BOARD_A, held)
                connection.close()
        self.assertEqual(written, [b"app"])
        self.assertEqual(self.entry()["build_id"], "abc")
        self.assertEqual(self.store.status(BOARD_A)["lock"], None)

    def test_a_heartbeat_lost_during_the_flash_fails_before_the_flash_is_claimed(self):
        def write_then_lose(command, stdout, **unused_keywords):
            stdout.write(b"BUILD_ID=abc\n")
            device.ACTIVE_LOCK.held.lost.set()

        with self.assertRaises(device.LockLost):
            self.flash(write=write_then_lose)
        self.assertNotIn("flashed", self.output)
        self.assertEqual((self.entry()["build_id"], self.entry()["error"]),
                         (None, "device lock was lost"))

    def test_a_lock_gone_after_the_write_fails(self):
        def write_then_lose(command, stdout, **unused_keywords):
            stdout.write(b"BUILD_ID=abc\n")
            lock = self.store.read_json(self.store.lock_path(BOARD_A))
            device_lock.write_json(self.store.lock_path(BOARD_A), dict(lock, token="other"))

        with self.assertRaises(device.LockLost):
            self.flash(write=write_then_lose)
        self.assertEqual(self.entry()["build_id"], None)

    def real_scripts(self, write_source):
        worktree = self.root / "engine"
        for script in (device.BUILD_SCRIPT, device.FLASH_SCRIPT):
            (worktree / script).parent.mkdir(parents=True, exist_ok=True)
        (worktree / device.BUILD_SCRIPT).write_text(fake_flash.build_source("launcher/build.dev"))
        (worktree / device.FLASH_SCRIPT).write_text(write_source)
        return worktree

    def test_an_in_flight_flash_is_stopped_when_the_lock_is_lost(self):
        started = self.root / "started"
        worktree = self.real_scripts("import pathlib, sys, time\n"
                                     f"pathlib.Path({str(started)!r}).write_text('')\n"
                                     "time.sleep(60)\n")
        args = Namespace(owner="agent", purpose="flash", wait=0, variant="dev",
                         worktree=str(worktree), out=str(self.root / "flash.log"))
        popen = subprocess.Popen
        children = []

        def recorded(*arguments, **options):
            children.append(popen(*arguments, **options))
            return children[-1]

        def lose_when_started(held):
            deadline = time.monotonic() + 30
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            held.lost.set()

        with mock.patch.object(device, "git_bash", return_value=sys.executable), \
                mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                mock.patch.object(device.subprocess, "Popen", side_effect=recorded), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with device.build_image(args, BOARD_A) as built, \
                    self.assertRaises(device.LockLost), \
                    device.HeldLock(self.store, BOARD_A, "agent", "flash", 0) as held:
                threading.Thread(target=lose_when_started, args=(held,), daemon=True).start()
                begun = time.monotonic()
                device.write_image(built, self.store, BOARD_A, held_lock=held)
        self.assertLess(time.monotonic() - begun, 30)
        self.assertIsNotNone(children[-1].poll())

    def test_a_write_that_fails_fails_the_flash_with_its_reason(self):
        worktree = self.real_scripts(
            "import sys\n"
            "print('A fatal error occurred: Could not open COM3, the port is busy')\n"
            "sys.exit(2)\n")
        log = self.root / "flash.log"
        args = Namespace(owner="agent", purpose="flash", wait=0, variant="dev",
                         worktree=str(worktree), out=str(log))
        with mock.patch.object(device, "git_bash", return_value=sys.executable), \
                mock.patch.object(device, "reconnect_after_reset", return_value=FakeConnection()), \
                mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(RuntimeError) as caught:
                with device.build_image(args, BOARD_A) as built:
                    with device.HeldLock(self.store, BOARD_A, built.args.owner, "flash", 0) as held:
                        _, connection = device.write_image(built, self.store, BOARD_A, held)
                        connection.close()
        self.assertEqual(str(caught.exception),
                         "flash_image.sh failed (exit 2): A fatal error occurred: Could not open "
                         f"COM3, the port is busy - flash log: {log}")
        self.assertNotIn("flashed", output.getvalue())
        self.assertIn("exit 2", self.entry()["error"])
        self.assertIsNone(self.entry()["build_id"])


class BuildDirectoryLockTests(Store):
    """One build directory, one build at a time, whether a flash's build or
    `autana build`, and the snapshot comes from inside that turn."""

    def setUp(self):
        super().setUp()
        self.worktree = fake_flash.worktree(self.root / "engine")
        self.events = []
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self.tries = collections.Counter()
        real = build_lock.try_lock_file

        def counted(handle):
            taken = real(handle)
            if not taken:
                self.tries[threading.current_thread().name] += 1
            return taken

        patcher = mock.patch.object(build_lock, "try_lock_file", side_effect=counted)
        patcher.start()
        self.addCleanup(patcher.stop)
        interval = mock.patch.object(build_lock, "POLL_SECONDS", 0.01)
        interval.start()
        self.addCleanup(interval.stop)
        policy = mock.patch.object(device, "build_policy", return_value=contextlib.nullcontext({}))
        policy.start()
        self.addCleanup(policy.stop)
        active = mock.patch.object(device, "ACTIVE_LOCK")
        active.start()
        self.addCleanup(active.stop)
        token = mock.patch.dict(os.environ, {device.autana_config.HEAVY_TOKEN_ENV: "directory-test"})
        token.start()
        self.addCleanup(token.stop)
        quiet = contextlib.redirect_stderr(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def build(self, command, cwd, **unused_keywords):
        name = threading.current_thread().name
        self.events.append(name + " starts")
        if name == "first":
            self.first_started.set()
            self.release_first.wait(10)
        variant = fake_flash.variant_of(command)
        fake_flash.write_image(Path(cwd) / "launcher" / device.BUILD_DIRS[variant], name)
        self.events.append(name + " ends")

    def run_threads(self, first, second):
        """Runs `first` until its build is under way, then `second`; lets the
        first build finish once the second is seen blocked on the lock, or
        has finished on its own."""
        self.first_started.clear()
        self.release_first.clear()
        threads = [threading.Thread(target=first, name="first"),
                   threading.Thread(target=second, name="second")]
        with mock.patch.object(device, "run_to_end", side_effect=fake_flash.scripts(
                build=self.build)), mock.patch.object(device, "git_commit", return_value="c0"), \
                contextlib.redirect_stdout(io.StringIO()):
            threads[0].start()
            self.assertTrue(self.first_started.wait(10))
            threads[1].start()
            deadline = time.monotonic() + 10
            while (not self.tries["second"] and threads[1].is_alive()
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            self.release_first.set()
            for thread in threads:
                thread.join(10)

    def flash_build(self, variant="dev"):
        args = Namespace(owner="agent", purpose="flash", wait=0, variant=variant,
                         worktree=str(self.worktree), out=None)
        return lambda: device.build_image(args, BOARD_A).__exit__(None, None, None)

    def autana_build(self, variant="dev"):
        return lambda: device.build_worktree(self.worktree, variant)

    def test_builds_of_one_variant_take_turns(self):
        for second in (self.flash_build(), self.autana_build("dev")):
            with self.subTest(second=second):
                self.events.clear()
                self.tries.clear()
                self.run_threads(self.flash_build(), second)
                self.assertGreater(self.tries["second"], 0)
                self.assertEqual(self.events, ["first starts", "first ends",
                                               "second starts", "second ends"])

    def test_autana_build_of_another_variant_does_not_wait(self):
        self.run_threads(self.flash_build("dev"), self.autana_build("diag"))
        self.assertEqual(self.tries["second"], 0)
        self.assertEqual(self.events, ["first starts", "second starts", "second ends",
                                       "first ends"])

    def test_the_snapshot_is_taken_inside_the_builds_turn(self):
        held_at_snapshot = []
        real = device.snapshot_image

        def snapshot(build_dir, image_dir):
            with open(Path(build_dir) / build_lock.BUILD_LOCK, "a+b") as probe:
                held_at_snapshot.append(not build_lock.try_lock_file(probe))
            return real(build_dir, image_dir)

        with mock.patch.object(device, "snapshot_image", side_effect=snapshot):
            self.run_threads(self.flash_build(), self.flash_build())
        self.assertEqual(held_at_snapshot, [True, True])


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = isolation.scratch_root(self)

    def test_every_listed_file_is_copied_byte_for_byte_where_flash_args_puts_it(self):
        build = self.root / "build"
        files = {"bootloader/bootloader.bin": bytes(range(256)) * 3,
                 "launcher.bin": b"\x00\xffapp" * 1000,
                 "partition_table/partition-table.bin": b"parts\r\n"}
        for relative, content in files.items():
            (build / relative).parent.mkdir(parents=True, exist_ok=True)
            (build / relative).write_bytes(content)
        (build / "flash_args").write_bytes(fake_flash.FLASH_ARGS.encode())
        (build / "build_id.txt").write_bytes(b"abc\n")
        (build / "unlisted.bin").write_bytes(b"no")
        self.assertEqual(device.snapshot_image(build, self.root / "image"), "abc")
        copied = {path.relative_to(self.root / "image").as_posix(): path.read_bytes()
                  for path in (self.root / "image").rglob("*") if path.is_file()}
        self.assertEqual(copied, dict(files, flash_args=fake_flash.FLASH_ARGS.encode(),
                                      **{"build_id.txt": b"abc\n"}))

    def test_a_flash_args_listing_no_image_is_refused(self):
        build = self.root / "build"
        build.mkdir()
        (build / "flash_args").write_text("--flash_mode dio --flash_size 16MB\n")
        (build / "build_id.txt").write_text("abc\n")
        with self.assertRaisesRegex(RuntimeError, "no flash_args images"):
            device.snapshot_image(build, self.root / "image")

    def test_a_listed_file_the_build_did_not_leave_is_refused(self):
        build = self.root / "build"
        fake_flash.write_image(build, "abc")
        (build / "launcher.bin").unlink()
        with self.assertRaises(OSError):
            device.snapshot_image(build, self.root / "image")


class ScriptEnvironmentTests(unittest.TestCase):
    def test_windows_adds_msystem_when_absent_and_keeps_one_already_set(self):
        with mock.patch.object(device, "on_windows", return_value=True):
            self.assertEqual(device.script_environment({})["MSYSTEM"], "MINGW64")
            self.assertEqual(device.script_environment({"MSYSTEM": "UCRT64"})["MSYSTEM"],
                             "UCRT64")

    def test_posix_adds_no_msystem(self):
        with mock.patch.object(device, "on_windows", return_value=False):
            self.assertNotIn("MSYSTEM", device.script_environment({"PATH": "/bin"}))


class FlashImageScriptTests(unittest.TestCase):
    """The real flash_image.sh, copied beside the files it sources, run to its
    last line with esptool, idf.py and pyserial stubbed: it writes the
    snapshot it is given with esptool, never idf.py, and only on the live
    token."""

    def setUp(self):
        try:
            self.bash = device.git_bash()
        except RuntimeError as error:
            self.skipTest(str(error))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name)
        (self.tree / "launcher").mkdir()
        for relative in ("scripts/device/flash_image.sh", "launcher/tools/build/idf.sh",
                         "launcher/tools/build/idf_shim.bat", "launcher/tools/build/espressif.py",
                         "launcher/tools/build/build_paths.py", "launcher/tools/build/build_lock.py",
                         "launcher/tools/build/c_header.py", "launcher/tools/build/math_constants.py",
                         "launcher/tools/perf/perf_targets.py",
                         "launcher/tools/perf/log_format.py", "launcher/test/perf_budget.h",
                         "launcher/main/console/console_tune.h", "launcher/main/core/tune.h",
                         "scripts/lib/python.sh", "scripts/lib/python-min-version",
                         "scripts/device/device.py", "scripts/device/device_lock.py",
                         "scripts/device/device_hook.py", "scripts/device/device_report.py",
                         "scripts/device/lock_job.py", "scripts/device/lock_scope.py",
                         "scripts/device/lock_group.py",
                         "scripts/autana/version.py"):
            (self.tree / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ENGINE / relative, self.tree / relative)
        for source in (ENGINE / "scripts/lib").glob("*.py"):
            target = self.tree / "scripts/lib" / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
        stubs = self.tree / "stubs"
        (stubs / "serial" / "tools").mkdir(parents=True)
        (stubs / "serial" / "__init__.py").write_text(
            "class Serial:\n"
            "    def __init__(self, port=None):\n"
            "        self.port = port\n"
            "    def close(self):\n"
            "        pass\n")
        (stubs / "serial" / "tools" / "__init__.py").write_text("")
        (stubs / "serial" / "tools" / "list_ports.py").write_text(
            "from types import SimpleNamespace\n"
            "def comports():\n"
            f"    return [SimpleNamespace(vid=0x303A, serial_number={BOARD_A!r}, device='COM42')]\n")
        self.log = self.tree / "calls.log"
        (stubs / "esptool.py").write_text(
            "import os, sys\n"
            "app = [line.split()[1] for line in open('flash_args') if ' launcher.bin' in line]\n"
            f"with open({str(self.log)!r}, 'a') as log:\n"
            "    log.write('esptool ' + ' '.join(sys.argv[1:]) + ' | ' + os.getcwd() + ' | '\n"
            "              + open(app[0], 'rb').read().decode() + '\\n')\n")
        self.export = fake_esp_idf.stub_esp_idf(
            stubs, "import sys\n"
            f"with open({str(self.log)!r}, 'a') as log:\n"
            "    log.write('idf.py ' + ' '.join(sys.argv[1:]) + '\\n')\n")
        self.stubs = stubs
        self.image = self.tree / "flash.image"
        fake_flash.write_image(self.image, "abc123-dev", app=b"the built app")
        self.store = device_lock.LockStore(self.tree / "locks")

    def run_script(self, token, image=None):
        environment = dict(os.environ, _AUTANA_DEVICE_LOCK_TOKEN=token, _AUTANA_BOARD=BOARD_A,
                           _AUTANA_DEVICE_LOCK_ROOT=str(self.store.root), PYTHONPATH=str(self.stubs),
                           PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                           IDF_PATH=str(self.export.parent))
        return subprocess.run([self.bash, str(self.tree / "scripts/device/flash_image.sh"),
                               (image or self.image).as_posix()],
                              env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_a_foreign_token_stops_before_any_write(self):
        held = self.store.acquire(BOARD_A, "agent", "flash")
        self.addCleanup(self.store.release, BOARD_A, held["token"])
        result = self.run_script("foreign")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("device lock token is not active for board " + BOARD_A, result.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_folder_that_is_no_snapshot_stops_before_any_write(self):
        held = self.store.acquire(BOARD_A, "agent", "flash")
        self.addCleanup(self.store.release, BOARD_A, held["token"])
        result = self.run_script(held["token"], image=self.tree / "launcher")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not an image snapshot", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_the_live_token_writes_the_snapshot_with_esptool_to_the_port_the_board_has_now(self):
        held = self.store.acquire(BOARD_A, "agent", "flash")
        self.addCleanup(self.store.release, BOARD_A, held["token"])
        result = self.run_script(held["token"])
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        esptool, cwd, written = self.calls()[0].split(" | ")
        self.assertEqual(esptool, "esptool --chip esp32s3 -p COM42 -b 460800 --before "
                                  "default_reset --after hard_reset write_flash @flash_args")
        self.assertEqual(Path(cwd).resolve(), self.image.resolve())
        self.assertEqual(written, "the built app")
        self.assertEqual(len(self.calls()), 1, self.calls())
        self.assertEqual(result.stdout.splitlines()[-1],
                         "=== Done - abc123-dev is on the device ===")


class DurationTests(Store):
    def test_estimates_follow_the_kind_not_the_purpose(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        store.acquire(BOARD_A, "alice", "flash")
        store.enqueue(BOARD_A, "bob", "listen")
        store.enqueue(BOARD_A, "cara", "flash")
        clock[0] = 1020.0
        entry = device_lock.status_entry(store, BOARD_A, durations={
            "flash": 120, "listen": 30, "firmware": 999, "watch": 999})
        self.assertEqual(entry["since"], 1000)
        self.assertIn("elapsed 20s", device_lock.status_lines(entry, clock[0])[0])
        self.assertEqual(entry["estimated_free"], 1120)
        self.assertEqual([(w["owner"], w["estimated_start"]) for w in entry["waiting"]],
                         [("bob", 1120), ("cara", 1150)])

    def test_an_unknown_kind_ends_the_estimates_after_it(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        held = store.acquire(BOARD_A, "alice", "flash")
        store.enqueue(BOARD_A, "bob", "new")
        store.enqueue(BOARD_A, "cara", "flash")
        entry = device_lock.status_entry(store, BOARD_A, durations={"flash": 100})
        self.assertEqual([w["estimated_start"] for w in entry["waiting"]], [1100, None])
        for ticket in store.tickets(BOARD_A):
            store.cancel(BOARD_A, ticket["ticket"])
        store.release(BOARD_A, held["token"])
        store.reserve_human(BOARD_A, "maintainer", "bench")
        store.enqueue(BOARD_A, "bob", "new")
        store.enqueue(BOARD_A, "cara", "flash")
        entry = device_lock.status_entry(store, BOARD_A, durations={"flash": 100})
        self.assertEqual([w["estimated_start"] for w in entry["waiting"]], [None, None])

    def test_history_needs_enough_successes_and_uses_only_the_recent_runs(self):
        root = self.store.root
        for seconds in range(device_lock.ESTIMATE_MINIMUM_RUNS - 1):
            device_lock.record_duration("send", seconds, root=root, board=BOARD_A)
        device_lock.record_duration("send", 999, "failed", root=root, board=BOARD_A)
        self.assertEqual(device_lock.duration_history(root), {})
        device_lock.record_duration("send", 50, root=root, board=BOARD_A)
        self.assertIn("send", device_lock.duration_history(root))
        recent = device_lock.ESTIMATE_RECENT_RUNS
        for seconds in [10_000] * recent + list(range(recent)):
            device_lock.record_duration("flash", seconds, root=root, board=BOARD_A)
        self.assertEqual(device_lock.duration_history(root)["flash"], (recent - 1) / 2)

    def test_the_estimate_is_a_median(self):
        for seconds in (10, 10, 1000):
            device_lock.record_duration("flash", seconds, root=self.store.root, board=BOARD_A)
        self.assertEqual(device_lock.duration_history(self.store.root), {"flash": 10})

    def test_durations_are_recorded_under_the_kind_not_the_purpose(self):
        with device.HeldLock(self.store, BOARD_A, "a", "listen", 0):
            pass
        self.assertEqual(durations_rows(self.store)[-1]["command"], "listen")

    def test_the_file_stays_bounded_however_many_kinds_there_are(self):
        root = self.store.root
        path = root / device_lock.DURATIONS_FILE
        kinds = device_lock.DURATIONS_TRIM_LINES // device_lock.ESTIMATE_RECENT_RUNS + 5
        root.mkdir(parents=True)
        path.write_text("".join(
            json.dumps({"command": f"kind{index % kinds}", "duration_seconds": index,
                        "error": None}) + "\n"
            for index in range(device_lock.DURATIONS_TRIM_LINES)), encoding="utf-8")
        for index in range(10):
            device_lock.record_duration(f"kind{index % kinds}", index, root=root, board=BOARD_A)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(lines), device_lock.DURATIONS_TRIM_LINES)

    def trimmed(self, rows):
        path = self.root / device_lock.DURATIONS_FILE
        device_lock.trim_durations(path, rows)
        return durations_rows(types.SimpleNamespace(root=self.root))

    def test_a_trim_keeps_each_kinds_newest_successes_and_drops_failures(self):
        def row(kind, seconds, error=None):
            return {"command": kind, "duration_seconds": seconds, "error": error}

        recent = device_lock.ESTIMATE_RECENT_RUNS
        rows = ([row("selftest", 900), row("selftest", 901), row("flash", 5, "boom")]
                + [row("flash", seconds) for seconds in range(3 * recent)]
                + [row("send", 1, "timed out")])
        kept = self.trimmed(rows)
        self.assertEqual([r["duration_seconds"] for r in kept if r["command"] == "flash"],
                         list(range(2 * recent, 3 * recent)))
        self.assertEqual([r["duration_seconds"] for r in kept if r["command"] == "selftest"],
                         [900, 901])
        self.assertFalse([r for r in kept if r["error"]])

    def test_a_trim_caps_the_file_when_kinds_pile_up(self):
        recent = device_lock.ESTIMATE_RECENT_RUNS
        kinds = device_lock.DURATIONS_TRIM_LINES // recent + 5
        rows = [{"command": f"kind{index % kinds}", "duration_seconds": index, "error": None}
                for index in range(kinds * recent)]
        kept = self.trimmed(rows)
        self.assertEqual(len(kept), device_lock.DURATIONS_TRIM_LINES)
        self.assertEqual(kept, rows[-device_lock.DURATIONS_TRIM_LINES:])

    def test_each_command_records_its_own_duration_and_a_nested_error(self):
        with device.HeldLock(self.store, BOARD_A, "a", "batch", 0) as outer:
            time.sleep(0.02)
            with device.holding(self.store, BOARD_A, None, outer, "flash"):
                time.sleep(0.02)
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with device.holding(self.store, BOARD_A, None, outer, "run-suite"):
                    raise RuntimeError("boom")
        rows = {row["command"]: row for row in durations_rows(self.store)}
        self.assertGreater(rows["batch"]["duration_seconds"], rows["flash"]["duration_seconds"])
        self.assertEqual([rows[kind]["error"] for kind in ("batch", "flash", "run-suite")],
                         [None, None, "boom"])

    def test_a_command_that_answers_an_error_is_recorded_with_it(self):
        args = Namespace(owner="a", purpose="send", wait=0, line="SET x 1", reply="TUNE",
                         until=[TUNE_ERR], seconds=5, optional=False)
        with mock.patch.object(device, "open_when_free", return_value=Replies(b"TUNE_ERR unknown\n")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(device.send(args, self.store, BOARD_A), 1)
        self.assertEqual(durations_rows(self.store)[-1]["error"], "TUNE_ERR unknown")

    def test_a_waiter_hears_its_place_at_most_every_thirty_seconds(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        store.acquire(BOARD_A, "alice", "flash")

        def sleep(seconds):
            clock[0] += seconds

        with mock.patch.object(device_lock.time, "sleep", side_effect=sleep), \
                contextlib.redirect_stderr(io.StringIO()) as notices:
            with self.assertRaisesRegex(RuntimeError, "not acquired"):
                device.HeldLock(store, BOARD_A, "bob", "look", 100)
        lines = notices.getvalue().splitlines()
        holder_line = (f"board held by alice (autana {device_lock.__version__}, "
                       f"lock protocol {device_lock.LOCK_PROTOCOL}) - waiting")
        place_line = "waiting for board: queue place 1; estimated start unknown (no duration history)"
        self.assertEqual(lines, [holder_line, place_line] * 4)

    def test_a_waiter_hears_its_place_again_once_the_notice_interval_has_passed(self):
        clock = [1000.0]
        store = device_lock.LockStore(self.root / "locks", now=lambda: clock[0])
        store.acquire(BOARD_A, "alice", "flash")
        ticket = store.enqueue(BOARD_A, "bob", "send")
        notice_state = {}
        interval = device.WAIT_NOTICE_SECONDS
        with contextlib.redirect_stderr(io.StringIO()) as notices:
            for offset in (0, interval - 0.01, interval):
                clock[0] = 1000.0 + offset
                device.wait_notice(store, BOARD_A, notice_state, ticket)
        # Two notices fire (offset 0 and interval; the middle one is too soon),
        # and each now prints two lines: the holder's, then the queue place.
        self.assertEqual(len(notices.getvalue().splitlines()), 4)

    def test_a_waiter_behind_a_reservation_hears_who_and_how_long(self):
        store = device_lock.LockStore(self.root / "locks", now=lambda: 1000.0)
        store.reserve_human(BOARD_A, "maintainer", "on the bench")
        ticket = store.enqueue(BOARD_A, "bob", "send")
        notice_state = {}
        with contextlib.redirect_stderr(io.StringIO()) as notices:
            device.wait_notice(store, BOARD_A, notice_state, ticket)
        self.assertIn("board reserved by maintainer: on the bench - waiting "
                      "(1h left, unless renewed", notices.getvalue())

    def test_a_capture_record_carries_the_board_and_when_it_was_acquired(self):
        store = device_lock.LockStore(self.root / "locks", now=lambda: 1000.0)
        args = Namespace(owner="a", purpose="reset", wait=0, capture=True, seconds=1.0,
                         out=str(self.root / "reset.log"))
        with mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext()), \
                mock.patch.object(device, "reset_and_capture", return_value=(b"boot\n", "idle")), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stdout(io.StringIO()):
            device.reset_device(args, store, BOARD_A)
        index = isolation.RECORDS / "index.jsonl"
        entry = json.loads(index.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((entry["board"], entry["acquired_at"]),
                         (BOARD_A, datetime.fromtimestamp(1000.0).isoformat()))


class SuiteFailureTests(Store):
    """A suite that reports FAIL fails its command, in the exit status and in
    the recorded durations, which never count it towards an estimate."""

    FAILED_SUITE = b":1:test_one:FAIL: boom\nRUNSUITE_COMPLETE name=sand found=1\n"

    def suite_args(self, **extra):
        return Namespace(owner="a", purpose="p", wait=0, suite="sand",
                         out=str(self.root / "suite.log"), max_seconds=5, idle_seconds=None,
                         expect_build_id=None, **extra)

    def errors(self):
        return {row["command"]: row["error"] for row in durations_rows(self.store)}

    def test_run_suite(self):
        with mock.patch.object(device, "open_when_free",
                               side_effect=lambda *unused, **unused_kw: Replies(self.FAILED_SUITE)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(device.run_suite(self.suite_args(), self.store, BOARD_A), 1)
        self.assertIsNone(self.errors()["run-suite"])

    def test_selftest(self):
        args = Namespace(owner="a", purpose="p", wait=0, worktree=str(self.root), out=None,
                         perf_scope=False, max_seconds=5, idle_seconds=None)
        replies = Replies(b":1:test_one:FAIL: boom\nSELFTEST_COMPLETE failures=1\n")
        with mock.patch.object(device, "build_image"), \
                mock.patch.object(device, "write_image", return_value=("abc", FakeConnection())), \
                mock.patch.object(device, "reset", return_value=replies), \
                mock.patch.object(device, "open_when_free", return_value=replies), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(device.selftest(args, self.store, BOARD_A), 1)
        self.assertIsNone(self.errors()["selftest"])

    def batch_args(self, runs, flash=True):
        return Namespace(owner="a", purpose="p", wait=0, worktree=str(self.root), variant="diag",
                         suite=["sand"], runs=runs, perf_scope=False, flash=flash, max_seconds=5,
                         idle_seconds=None, out=None, expect_build_id=None)

    def batched(self, args, **stubs):
        """device.batch(args) with the build, the image write, the boot wait
        and git stubbed, plus `stubs` (name: patch keywords) on device."""
        stubs = {"build_image": {}, "write_image": {"return_value": ("abc", FakeConnection())}, "await_console": {},
                 "registered_suites": {"return_value": args.suite},
                 "git_commit": {"return_value": "c0ffee"}, **stubs}
        with contextlib.ExitStack() as stack:
            for name, keywords in stubs.items():
                stack.enter_context(mock.patch.object(device, name, **keywords))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            return device.batch(args, self.store, BOARD_A)

    def test_batch_release_skips_console_wait(self):
        args = self.batch_args(runs=1)
        args.variant = "release"
        console = mock.Mock()
        connection = mock.Mock()
        self.batched(args, await_console={"new": console}, run_suite={"return_value": 0},
                     write_image={"return_value": ("abc", connection)})
        console.assert_not_called()
        connection.close.assert_called_once_with()

    def test_batch(self):
        code = self.batched(self.batch_args(runs=2), open_when_free={
            "side_effect": lambda *unused, **unused_kw: Replies(self.FAILED_SUITE)})
        self.assertEqual(code, 1)
        self.assertIsNone(self.errors()["batch"])
        index = isolation.RECORDS / "index.jsonl"
        entry = json.loads(index.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((entry["command"], entry["error"]), ("batch", None))

    def test_a_batch_capture_that_breaks_is_an_error(self):
        code = self.batched(self.batch_args(runs=1),
                                    run_suite={"side_effect": RuntimeError("port lost")})
        self.assertEqual(code, 1)
        self.assertEqual(self.errors()["batch"], "a batch capture failed")

    def test_a_board_that_would_answer_every_run_the_same_ends_the_batch(self):
        for error in (device.BoardNotReading("not reading"), device.TuneRefused("refused"),
                      device.TestFilterError("no filter")):
            run_suite = mock.Mock(side_effect=error)
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)):
                    self.batched(self.batch_args(runs=2, flash=False), run_suite={"new": run_suite})
                self.assertEqual(run_suite.call_count, 1)
                self.assertIsNone(self.store.read_json(self.store.lock_path(BOARD_A)))


class DyingHandle(Replies):
    """A handle whose board resets under it: the port leaves USB."""

    def __init__(self):
        super().__init__(b"")

    def read(self, unused_size):
        raise OSError("device re-enumerated")


class Booted(Replies):
    """A board past its boot: RUNSUITE is answered on this handle only if
    the console was up when it was sent."""

    def __init__(self, board):
        super().__init__(b"")
        self.board = board

    def write(self, data):
        if data.startswith(b"\nRUNSUITE ") and self.board.console_up:
            suite = data.split()[1].decode("ascii")
            self.data += (b":1:test_one:PASS\nRUNSUITE_COMPLETE name=" + suite.encode("ascii")
                          + b" found=1 selected=1 unmatched=0\n")
        self.board.sent.append((data, self.board.console_up))


class PostFlashBoard:
    """Every port open under one batch after the flash's reset is waited
    out: the boot to the console, then the board up."""

    BOOT = (b"BUILD_ID=abc-diag\nI (2100) shell: listening for 'screenshot' on the console\n"
            b"I (2101) shell: Ready, 4 apps registered\nBUILD_ID=abc-diag\n")

    def __init__(self, store, contender):
        self.store = store
        self.contender = contender
        self.console_up = False
        self.sent = []
        self.refused = []
        self.opens = 0

    def open(self, *unused, **unused_keywords):
        self.opens += 1
        # Another command asking for the board between any two steps.
        self.refused.append(self.store.acquire(BOARD_A, self.contender, "run-suite", wait=0))
        if self.opens == 1:
            board = self

            class Boot(Replies):
                def read(self, size):
                    data = super().read(size)
                    board.console_up = board.console_up or b"listening for" in data
                    return data
            return Boot(self.BOOT)
        return Booted(self)


class BatchLockTests(Store):
    """`suite --runs N --flash` as the board and a second command see it:
    one lock from the flash to the last capture, and no request sent before
    the flashed image has booted to its console."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(device, "registered_suites", return_value=["sand"]))
        header = self.root / SUITES_HEADER
        header.parent.mkdir(parents=True)
        shutil.copy(ENGINE / SUITES_HEADER, header)

    def run_batch(self, runs=3, test_filter=None):
        board = PostFlashBoard(self.store, "someone-else")
        tokens = []
        self.waiter_got_it = []

        def wait_for_the_board():
            held = self.store.acquire(BOARD_A, "queued", "run-suite", wait=30)
            self.waiter_got_it.append((time.monotonic(), held))
            self.store.release(BOARD_A, held["token"])

        def write_image(built, store, board_id, held_lock):
            tokens.append(store.status(board_id)["lock"]["token"])
            self.waiter = threading.Thread(target=wait_for_the_board)
            self.waiter.start()
            return "abc-diag", board.open()

        args = Namespace(owner="a", purpose="p", wait=0, worktree=str(self.root), variant="diag",
                         suite=["sand"], runs=runs, perf_scope=False, flash=True, max_seconds=5,
                         idle_seconds=None, out=None, expect_build_id=None,
                         test_filter=test_filter)
        with mock.patch.object(device, "build_image"), \
                mock.patch.object(device, "write_image", write_image), \
                mock.patch.object(device, "open_when_free", side_effect=board.open), \
                mock.patch.object(device, "RESET_FIRST_BYTE_SECONDS", 0.05), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = device.batch(args, self.store, BOARD_A)
        self.batch_ended = time.monotonic()
        self.waiter.join()
        return code, board, tokens

    def test_no_other_command_gets_the_board_between_flash_boot_and_runs(self):
        code, board, tokens = self.run_batch(runs=3)
        self.assertEqual(code, 0)
        self.assertEqual(len(tokens), 1)
        self.assertEqual(len(board.refused), board.opens)
        self.assertTrue(all(refused is None for refused in board.refused))
        (got_it, held), = self.waiter_got_it
        self.assertIsNotNone(held)
        self.assertGreaterEqual(got_it, self.batch_ended - 0.5)

    def test_the_first_request_after_a_flash_waits_for_the_console(self):
        code, board, unused_tokens = self.run_batch(runs=3, test_filter=["one"])
        self.assertEqual(code, 0)
        self.assertEqual(len(board.sent), 3)
        self.assertTrue(all(console_up for unused_data, console_up in board.sent))

    def test_a_board_that_never_reaches_its_console_is_reported_not_refused(self):
        args = Namespace(owner="a", purpose="p", worktree=str(self.root), variant="diag")
        errors = io.StringIO()
        with mock.patch.object(device, "capture_after_reset",
                               return_value=(b"Guru Meditation Error\n", "timeout")), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stderr(errors):
            device.await_console(args, BOARD_A, "abc-diag", None, FakeConnection())
        self.assertIn("no console from BUILD_ID=abc-diag", errors.getvalue())

    def test_a_filtered_capture_cut_short_does_not_end_the_batch(self):
        board = PostFlashBoard(self.store, "someone-else")
        connections = iter([Replies(PostFlashBoard.BOOT), DyingHandle()])

        def open_port(*unused, **unused_keywords):
            board.console_up = True
            return next(connections, None) or Booted(board)

        args = Namespace(owner="a", purpose="p", wait=0, worktree=str(self.root), variant="diag",
                         suite=["sand"], runs=3, perf_scope=False, flash=True, max_seconds=5,
                         idle_seconds=None, out=None, expect_build_id=None, test_filter=["one"])
        with mock.patch.object(device, "build_image"), \
                mock.patch.object(device, "write_image", side_effect=lambda *a, **kw: ("abc-diag", open_port())), \
                mock.patch.object(device, "open_when_free", side_effect=open_port), \
                mock.patch.object(device, "RESET_FIRST_BYTE_SECONDS", 0.05), \
                mock.patch.object(device, "git_commit", return_value="c0ffee"), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = device.batch(args, self.store, BOARD_A)
        self.assertEqual(code, 1)
        self.assertEqual(len(board.sent), 2, "runs 2 and 3 still ran after run 1 was cut short")


class EstimateTests(Store):
    def setUp(self):
        super().setUp()
        self.clock = [1000.0]
        self.store = device_lock.LockStore(self.root / "locks", now=lambda: self.clock[0])

    def test_since_stays_when_the_holder_took_the_board(self):
        held = self.store.acquire(BOARD_A, "alice", "flash")
        self.clock[0] = 1200.0
        self.assertTrue(self.store.heartbeat(BOARD_A, held["token"]))
        entry = device_lock.status_entry(self.store, BOARD_A, durations={})
        self.assertEqual(entry["since"], 1000.0)
        self.assertIn("elapsed 200s", device_lock.status_lines(entry, self.clock[0])[0])

    def test_a_holder_past_its_estimate_frees_now_and_waiters_follow_from_now(self):
        self.store.acquire(BOARD_A, "alice", "flash")
        self.store.enqueue(BOARD_A, "bob", "listen")
        self.store.enqueue(BOARD_A, "cara", "flash")
        self.clock[0] = 1500.0
        entry = device_lock.status_entry(self.store, BOARD_A,
                                         durations={"flash": 100, "listen": 30})
        self.assertEqual(entry["estimated_free"], 1500.0)
        self.assertEqual([w["estimated_start"] for w in entry["waiting"]], [1500.0, 1530.0])

    def test_on_a_free_board_the_first_waiter_starts_now(self):
        self.store.enqueue(BOARD_A, "bob", "listen")
        self.store.enqueue(BOARD_A, "cara", "flash")
        entry = device_lock.status_entry(self.store, BOARD_A, durations={"listen": 30})
        self.assertEqual([w["estimated_start"] for w in entry["waiting"]], [1000.0, 1030.0])

    def test_a_human_reservation_waits_for_a_live_lock(self):
        held = self.store.acquire(BOARD_A, "alice", "flash")
        self.assertEqual(self.store.reserve_human(BOARD_A, "maintainer", "checking the panel"), (None, False))
        self.store.release(BOARD_A, held["token"])
        self.store.reserve_human(BOARD_A, "maintainer", "checking the panel")
        entry = device_lock.status_entry(self.store, BOARD_A, durations={"flash": 100})
        self.assertEqual((entry["state"], entry["holder"], entry["estimated_free"]),
                         ("human", {"owner": "maintainer", "purpose": "checking the panel"},
                          None))


class IsolationCheckTests(Store):
    """The records guard every test module imports, run in a child process
    whose "real" records root is a scratch directory."""

    CHILD = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
import isolation
real, elsewhere = Path(sys.argv[1]), Path(sys.argv[2])
try:
    (real / "refused.txt").write_text("x")
    print("written", flush=True)
except PermissionError:
    print("refused", flush=True)
try:
    open(real / "swallowed.txt", "w").close()
except Exception:
    pass
(elsewhere / "allowed.txt").write_text("x")
print("allowed", flush=True)
"""

    def test_a_write_into_a_real_root_is_refused_and_fails_the_run(self):
        real = self.root / "real-records"
        elsewhere = self.root / "elsewhere"
        real.mkdir()
        elsewhere.mkdir()
        with isolation.project(records=str(real)) as project:
            result = subprocess.run(
                [sys.executable, "-c", self.CHILD, str(real), str(elsewhere),
                 str(Path(__file__).parent)],
                env=dict(os.environ, _AUTANA_PROJECT=str(project)), capture_output=True,
                text=True, timeout=60)
        self.assertEqual(result.stdout.split(), ["refused", "allowed"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("swallowed.txt", result.stderr)
        self.assertEqual(list(real.iterdir()), [])
        self.assertTrue((elsewhere / "allowed.txt").exists())


class BoardChoiceTests(Store):
    """Which board a command acts on, and that it can queue for one the
    holder's reset has taken off USB."""

    def test_only_an_espressif_port_with_a_serial_number_is_a_board(self):
        other_vendor = types.SimpleNamespace(vid=0x10C4, serial_number="0001", device="COM3")
        no_serial = types.SimpleNamespace(vid=device.ESPRESSIF_VID, serial_number=None,
                                          device="COM4")
        with plugged(other_vendor, no_serial, usb(BOARD_A, "COM5")):
            self.assertEqual(device.plugged_boards(), [device.Board(BOARD_A, "COM5")])

    def test_a_padded_autana_board_still_names_its_board(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")), \
                mock.patch.dict(os.environ, {BOARD_ENV: " " + BOARD_B.lower() + "\n"}):
            self.assertEqual(device.find_board(), device.Board(BOARD_B, "COM7"))

    def test_a_command_stores_the_board_as_every_record_spells_it(self):
        with plugged():
            self.main("--board", " " + BOARD_A.lower() + " ", "hand-to-human", "--note", "x")
        records = [self.store.read_json(path) for path in self.store.root.glob("*.json")]
        self.assertEqual([record["board"] for record in records], [BOARD_A])

    def test_resolve_port_honours_board_without_autana_board(self):
        with plugged(usb(BOARD_A, "COM5"), usb(BOARD_B, "COM7")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(device.main(["--board", BOARD_B, "resolve-port"]), 0)
        self.assertEqual(output.getvalue(), "COM7\n")

    def test_boards_include_one_known_only_from_a_waiters_ticket(self):
        self.store.enqueue(BOARD_B, "bob", "look")
        self.assertEqual(self.store.boards(), [BOARD_B])

    def main(self, *argv):
        with mock.patch.object(device_lock, "default_root", return_value=self.store.root), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            code = device.main(list(argv))
        return code, errors.getvalue()

    def test_a_waiter_queues_while_the_board_is_off_usb(self):
        self.store.acquire(BOARD_A, "alice", "flash")
        with plugged():
            self.assertEqual(device.board_for_lock(self.store), (BOARD_A, None))
            waiting = mock.Mock(wraps=self.store.enqueue)
            with mock.patch.object(device_lock.LockStore, "enqueue", waiting):
                code, errors = self.main("--wait", "0.2", "--owner", "bob", "send", "TUNE")
        self.assertEqual(code, 75)
        self.assertIn("waiting for board: queue place 1", errors)
        self.assertIn("device: device lock was not acquired: board held by alice for autana flash since ",
                      errors)
        self.assertEqual(waiting.call_args.args[:2], (BOARD_A, "bob"))

    def test_a_command_that_will_not_wait_exits_with_the_busy_code(self):
        self.store.acquire(BOARD_A, "alice", "flash")
        with plugged():
            code, errors = self.main("--wait", "0", "--owner", "bob", "send", "TUNE")
        self.assertEqual(code, 75)
        self.assertIn("board held by alice", errors)

    def test_other_failures_keep_exit_one(self):
        self.store.acquire(BOARD_A, "alice", "flash")
        with plugged():
            code, errors = self.main("--wait", "0", "hand-to-human", "--note", "x")
        self.assertEqual(code, device_lock.EXIT_BUSY)
        self.assertIn("board held by alice", errors)

    def test_status_never_shows_a_lock_token(self):
        held = self.store.acquire(BOARD_A, "alice", "flash")
        entry = device_lock.status_entry(self.store, BOARD_A, durations={})
        shown = json.dumps(entry) + "\n".join(device_lock.status_lines(entry, 1000))
        self.assertNotIn(held["token"], shown)

    def test_take_back_works_while_the_board_is_unplugged(self):
        self.store.reserve_human(BOARD_A, "maintainer", "bench")
        with plugged():
            self.assertEqual(self.main("take-back")[0], 0)
        self.assertIsNone(self.store.status(BOARD_A)["human"])

    def test_ordinary_commands_never_fall_back_to_a_merely_seen_board(self):
        # boards(), the fallback every command but hand/take-back uses, has
        # to mean lock/reservation/waiter only: a seen-only board still
        # resolving would send a plain `send`/`flash` into a 600 s port wait
        # instead of failing at once.
        with plugged(usb(BOARD_A, "COM5")):
            board, _ = device.board_for_lock(self.store)
            held = self.store.acquire(board, "alice", "flash")
            self.store.release(board, held["token"])
        with plugged(), self.assertRaises(device.NoBoard):
            device.board_for_lock(self.store)

    def test_status_does_not_list_a_seen_only_board_forever(self):
        with plugged(usb(BOARD_A, "COM5")):
            board, _ = device.board_for_lock(self.store)
            held = self.store.acquire(board, "alice", "flash")
            self.store.release(board, held["token"])
        with plugged():
            self.assertEqual(device.board_statuses(self.store), [])

    def test_hand_off_still_reaches_a_board_merely_seen_before(self):
        # The idle state, no lock, no reservation, no waiter, is the common
        # one, and the one a dropped-USB `hand`/`take-back` needs: nothing
        # left behind by an ordinary flash should erase the board from
        # hand-to-human's own memory of it.
        with plugged(usb(BOARD_A, "COM5")):
            board, _ = device.board_for_lock(self.store)
            held = self.store.acquire(board, "alice", "flash")
            self.store.release(board, held["token"])
        with plugged():
            self.assertEqual(device.board_for_lock(self.store, remembered=True), (BOARD_A, None))
            code, errors = self.main("--owner", "agent", "hand-to-human",
                                     "--note", "power cycle it")
        self.assertEqual(code, 0)
        self.assertTrue(errors.startswith("human reservation recorded;"), errors)
        self.assertEqual(self.store.status(BOARD_A)["human"]["note"], "power cycle it")
        with plugged():
            self.assertEqual(self.main("take-back")[0], 0)
        self.assertIsNone(self.store.status(BOARD_A)["human"])

    def test_with_several_boards_known_and_none_plugged_the_choice_fails(self):
        self.store.reserve_human(BOARD_A, "maintainer", "bench")
        self.store.enqueue(BOARD_B, "bob", "look")
        with plugged(), self.assertRaises(RuntimeError) as caught:
            device.board_for_lock(self.store)
        self.assertIn(BOARD_A, str(caught.exception))
        self.assertIn(BOARD_B, str(caught.exception))
        with plugged(usb(BOARD_B, "COM7")):
            self.assertEqual(device.board_for_lock(self.store), (BOARD_B, None))


if __name__ == "__main__":
    unittest.main()

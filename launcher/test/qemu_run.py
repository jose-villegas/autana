#!/usr/bin/env python3
"""Boot a build.qemu image under Espressif's QEMU and report its self test.

run_qemu_tests.sh builds the image and calls this; it also runs alone against
a build directory that already exists:

    launcher/test/qemu_run.py launcher/build.qemu.shell [--jobs N] [--shard K/N] [--icount] [--timeout S]
    launcher/test/qemu_run.py --merge-shards --workdir DIR
    launcher/test/qemu_run.py launcher/build.qemu.shell --suite run_gfx_suite
                              [--suite ...] [--touch down,184,224 --touch up,184,224]
                              [--screenshot shot.png]

It merges the build's binaries into one flash image, writes the default eFuse
block ESP-IDF's own `idf.py qemu` uses, and starts qemu-system-xtensa
-M esp32s3 with the console on a local TCP socket, which it logs to a file.
The image boots into the shell and waits for the console.

With no --suite, --touch, --do or --screenshot the run is every suite a full
run takes: the image lists its suites (RUNSUITE ?), and --jobs instances
(default: one per two CPUs) each take the next one off a shared queue and run it
as RUNSUITE, waited out to its RUNSUITE_COMPLETE. Suites go longest first by
the seconds the last full run took, kept in qemu_suites.times in the work
directory. A suite longer than half of one instance's part of the run is
split into shares (RUNSUITE <suite> share=K/N, launcher/test/suites.h), so it
does not finish alone after the rest. An instance whose suite never completes,
or that stops answering, is replaced by a fresh one; each instance's console
log is in its own qemu-<n>/ folder.

--shard K/N runs the Kth of N parts of that run, so N machines share it: each
plans the whole run for N times --jobs instances from the same times file,
takes its part (each request to the part with the fewest seconds so far), and
writes what it planned and ran to qemu_shard.K.json. --merge-shards then
reads the records anywhere under --workdir, checks there is one per part and
every request ran once, gives the verdict over every console log beside them,
and keeps the seconds.

Otherwise each --suite is sent as RUNSUITE and waited out, each --touch is
left on the screen in turn, and then --screenshot sends SCREENSHOT and writes
the frame as a PNG (and its state as .json) the way `autana screenshot` does
from a board: turned to its default landscape view.

--do drives that same image as a user would, one ordered step at a time, and
runs after the --suite and --touch options and before --screenshot:

    --do "tap 95 187" --do "wait 2500" --do "screenshot sponza.png"
    --do "tilt 0 -4096 0" --do "swipe 222 1 222 200"
    --do "send open <app>" --do "send home"

A tap or swipe takes pixels of that screenshot, as `autana tap` does, and
goes in as TOUCH lines in the panel's own frame; a touch (and --touch) is
sent as it is, in panel pixels. A tilt goes in as an IMU line, and a send
writes its line to the console as typed, as `autana console` forwards one.
Leave --icount off for this: emulated time then runs far slower than the
host's, and how long a press lasts is counted in the emulated clock.

After every step the image must answer BUILDID, and any run fails on a crash
line (a panic, abort(), a failed assert) or a second boot banner: the same
verdict the board's captures get from scripts/lib/device_capture.py.

What a run can and cannot say. Pass and fail are real for anything that does
not read a clock. A ceiling pegged on the board is reported and not enforced
in a CONFIG_LAUNCHER_QEMU image, and tests of hardware QEMU lacks (the
performance monitor, a touch controller that physically answers) skip
themselves. With
--icount virtual time advances one nanosecond per executed instruction, so a
"us per step" line times 1000 is instructions per step, never a time;
docs/testing/QEMU.md covers repeatability and the limits of
shared-core counts.

Several runs go at once; give each its own --workdir, since the flash image
is written beside the log.
"""

import argparse
import ast
import base64
import binascii
import collections
import glob
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tools", "device"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tools", "build"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "scripts", "device"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "qemu"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "gates"))
from check_suite_guards import clean_source, platform_source, registrations  # noqa: E402
import device_profile  # noqa: E402  (path must be set up first)
from espressif import espressif_tools_root, idf_python, idf_path  # noqa: E402  (path must be set up first)
from device_report import SUITE_COMPLETE_RE, SUITE_SKIP_RE, suite_was_skipped  # noqa: E402  (the board tool's own reading)
from device_capture import (BOOTS_FROM_RESET, BUILD_ID_RE, BUILD_ID_REQUEST,  # noqa: E402
                            SUITE_LIST_END, SUITE_LIST_REPLY, SUITE_LIST_REQUEST, crash_signs, parse_suite_list,
                            results, suite_failure_signs)  # (the board tool's own verdict)
from console_protocol import ANSI  # noqa: E402
from local_port import free_port  # noqa: E402
import screenshot as wire  # noqa: E402  (the board tool's own protocol)
import patched_qemu  # noqa: E402  (path must be set up first)

MEBIBYTE_BYTES = 1024 * 1024
ICOUNT_SHIFT = 0

QEMU_PASS_RE = re.compile(r":PASS$", re.M)
QEMU_IGNORE_RE = re.compile(r":IGNORE")

LISTENING = "listening for 'screenshot'"


def registered_suites(root):
    """{name: on request} for each runnable suite under launcher/, build output aside."""
    found = {}
    for folder in sorted((Path(root) / "launcher").glob("*")):
        if folder.name.startswith("build"):
            continue
        for source in folder.rglob("*.c") if folder.is_dir() else [folder]:
            if source.suffix != ".c":
                continue
            text = source.read_text(encoding="utf-8", errors="replace")
            if "SUITE_" not in text:
                continue
            for registration in registrations(platform_source(clean_source(text), True)):
                kind, name = registration.groups()
                if not kind.startswith("HOST_ONLY"):
                    found[name] = kind.endswith("_ON_REQUEST")
    return found


def icount_suites(root):
    suites = [name for name, on_request in registered_suites(root).items()
              if on_request and name.endswith("_icount_suite")]
    if not suites:
        raise ValueError("no instruction ratchet suites registered")
    return sorted(suites)


def find_one(pattern, what):
    found = sorted(glob.glob(os.path.expanduser(pattern)))
    if not found:
        sys.exit("qemu_run: no %s found (%s) - install it with "
                 "`idf_tools.py install qemu-xtensa`" % (what, pattern))
    return found[-1]


def default_efuse(idf_path):
    """The esp32s3 eFuse image from ESP-IDF's own QEMU target table."""
    src_path = os.path.join(idf_path, "tools", "idf_py_actions", "qemu_ext.py")
    with open(src_path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "QemuTarget"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "esp32s3"):
            continue
        for inner in ast.walk(node):
            if (isinstance(inner, ast.Call)
                    and getattr(inner.func, "attr", "") == "unhexlify"):
                return binascii.unhexlify(inner.args[0].value)
    sys.exit("qemu_run: no esp32s3 eFuse image in %s" % src_path)


# A locally administered address. The image file starts at EFUSE_RD_WR_DIS
# (0x2C), so EFUSE_RD_MAC_SPI_SYS_0/1 (0x44, 0x48) sit at 0x18: the low four
# bytes of the MAC first, then the high two, each little-endian.
QEMU_MAC = bytes.fromhex("02005145 4d55".replace(" ", ""))
MAC_FILE_OFFSET = 0x44 - 0x2C


def efuse_with_mac(image):
    image = bytearray(image)
    image[MAC_FILE_OFFSET:MAC_FILE_OFFSET + 4] = QEMU_MAC[2:][::-1]
    image[MAC_FILE_OFFSET + 4:MAC_FILE_OFFSET + 6] = QEMU_MAC[:2][::-1]
    return bytes(image)


def psram_mib():
    profile = device_profile.load(None, None)
    return device_profile.require(profile, "DP_PSRAM_BYTES", int) // MEBIBYTE_BYTES


def merge_flash(build_dir, out_path, python):
    with open(os.path.join(build_dir, "flasher_args.json")) as fh:
        args = json.load(fh)
    settings = args["flash_settings"]
    cmd = [python, "-m", "esptool", "--chip", "esp32s3", "merge_bin",
           "-o", out_path, "--fill-flash-size", settings["flash_size"],
           "--flash_mode", settings["flash_mode"],
           "--flash_size", settings["flash_size"],
           "--flash_freq", settings["flash_freq"]]
    for offset, name in sorted(args["flash_files"].items(),
                               key=lambda kv: int(kv[0], 16)):
        cmd += [offset, os.path.join(build_dir, name)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


# How a console stopped before the run finished.
CONSOLE_CLOSED = "QEMU closed the console"
QEMU_EXITED = "QEMU exited"
QEMU_EXITED_UNCONNECTED = "QEMU exited before its console opened"
RUN_TIMED_OUT = "the run's --timeout passed"


class Console:
    """QEMU's serial port over TCP: every byte is logged, lines are matched."""

    def __init__(self, proc, port, log_path, deadline):
        self.proc = proc
        self.deadline = deadline
        self.ended = None  # why lines() stopped on its own: one of the console ends above
        self.log = open(log_path, "wb")
        self.pending = b""
        self.sock = None
        while self.sock is None:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), 1.0)
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    self.log.close()
                    raise
                time.sleep(0.2)
        self.sock.settimeout(1.0)

    def close(self):
        self.log.close()
        self.sock.close()

    def send(self, line):
        self.sock.sendall(line.encode() + b"\n")

    def lines(self, seconds=None):
        """Complete lines as they arrive, until QEMU exits or time runs out:
        the run's, or `seconds` from now when that comes first. What QEMU sent
        before it exited is still read: its last lines say why it stopped."""
        deadline = self.deadline
        if seconds is not None:
            deadline = min(deadline, time.monotonic() + seconds)
        while time.monotonic() < deadline:
            exited = self.proc.poll() is not None
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                if exited:
                    break
                continue
            except (ConnectionResetError, ConnectionAbortedError):
                chunk = b""  # QEMU exited with a line of ours unread: its end, like a close
            if not chunk:
                if exited or self.proc.poll() is not None:
                    break
                self.ended = CONSOLE_CLOSED
                return
            self.log.write(chunk)
            self.log.flush()
            self.pending += chunk
            while b"\n" in self.pending:
                raw, self.pending = self.pending.split(b"\n", 1)
                text = raw.decode("utf-8", errors="replace").rstrip("\r")
                yield ANSI.sub("", text)
        if self.proc.poll() is not None:
            self.ended = QEMU_EXITED
        elif time.monotonic() >= self.deadline:
            self.ended = RUN_TIMED_OUT

    def wait_for(self, needle, seconds=None):
        for line in self.lines(seconds):
            if needle in line:
                return True
        return False


def take_screenshot(console, out_path):
    console.send(wire.TRIGGER.decode().strip())
    total, chunks, state = None, [], None
    for line in console.lines():
        if line.startswith(wire.REFUSED_PREFIX):
            print("screenshot refused: %s" % line[len(wire.REFUSED_PREFIX):])
            return False
        begin = wire.BEGIN_RE.match(line)
        if begin:
            total = int(begin.group(1))
        elif total is None:
            continue
        elif line.startswith(wire.DATA_PREFIX):
            chunks.append(line[len(wire.DATA_PREFIX):])
        elif line.startswith(wire.STATE_PREFIX):
            state = line[len(wire.STATE_PREFIX):]
        elif line == wire.END_LINE:
            bmp = base64.b64decode("".join(chunks))
            if len(bmp) != total:
                print("screenshot: decoded %d bytes, device announced %d"
                      % (len(bmp), total))
                return False
            png = wire.turn_png(wire.bmp_bytes_to_png(bmp), wire.DEFAULT_TURN_QUARTER)
            png_path, _ = wire.write_capture(out_path, png, state, wire.DEFAULT_TURN_QUARTER)
            print("screenshot: %s" % png_path)
            return True
    print("screenshot: the capture never finished")
    return False


# A sample is a LEVEL the image's polling task picks up on its own schedule,
# so each one is left in place long enough to be seen and acted on. There is
# no acknowledgement to wait for instead: see main/input/console/console_inject.c's
# own top comment for why it sets no flag.
TOUCH_SETTLE_S = 0.6


def suite_failure(console, name, tests=None):
    """Sends RUNSUITE and waits out its completion: None when it never came,
    else why the request fails, or "" when it does not. `tests` is the
    request's patterns or share."""
    console.send("RUNSUITE %s %s" % (name, tests) if tests else "RUNSUITE %s" % name)
    for line in console.lines():
        complete = SUITE_COMPLETE_RE.search(line)
        if complete is None or complete.group("name") != name:
            continue
        if complete.group("found") != "1":
            return "not registered in this image"
        if complete.group("refused") == "1":
            return "request refused"
        if suite_was_skipped(complete):
            return "skipped on this platform"
        if int(complete.group("unmatched") or 0):
            return "selected no test"
        return ""
    return None


def run_suite(console, name, tests=None):
    failure = suite_failure(console, name, tests)
    if failure != "":
        print("suite %s: %s" % (name, failure or "never completed"))
    return failure == ""


# A swipe is this many samples, each left in place long enough to be polled.
SWIPE_POINTS = 12
SWIPE_POINT_S = 0.08


def touch(console, state, x, y):
    console.send("TOUCH %s %d %d" % (state, x, y))
    return True


def touch_tap(console, x, y):
    x, y = wire.panel_point(x, y, wire.DEFAULT_TURN_QUARTER)
    touch(console, "down", x, y)
    time.sleep(TOUCH_SETTLE_S)
    touch(console, "up", x, y)
    time.sleep(TOUCH_SETTLE_S)
    return True


def touch_swipe(console, x0, y0, x1, y1):
    x0, y0 = wire.panel_point(x0, y0, wire.DEFAULT_TURN_QUARTER)
    x1, y1 = wire.panel_point(x1, y1, wire.DEFAULT_TURN_QUARTER)
    for i in range(SWIPE_POINTS + 1):
        touch(console, "down", x0 + (x1 - x0) * i // SWIPE_POINTS,
              y0 + (y1 - y0) * i // SWIPE_POINTS)
        time.sleep(SWIPE_POINT_S)
    touch(console, "up", x1, y1)
    time.sleep(TOUCH_SETTLE_S)
    return True


def run_action(console, action):
    words = action.split()
    verb, args = words[0], words[1:]
    try:
        if verb == "suite" and len(args) in (1, 2):
            return run_suite(console, *args)
        if verb == "screenshot" and len(args) == 1:
            return take_screenshot(console, args[0])
        if verb == "touch" and len(args) == 3 and args[0] in ("down", "up"):
            touch(console, args[0], int(args[1]), int(args[2]))
            time.sleep(TOUCH_SETTLE_S)
            return True
        if verb == "tap" and len(args) == 2:
            return touch_tap(console, *map(int, args))
        if verb == "swipe" and len(args) == 4:
            return touch_swipe(console, *map(int, args))
        if verb == "tilt" and len(args) == 3:
            console.send("IMU %d %d %d" % tuple(map(int, args)))
            time.sleep(TOUCH_SETTLE_S)
            return True
        if verb == "send" and args:
            console.send(action.split(None, 1)[1])
            time.sleep(TOUCH_SETTLE_S)
            return True
        if verb == "wait" and len(args) == 1:
            time.sleep(int(args[0]) / 1000.0)
            return True
    except ValueError as error:
        print("not an action: %r (%s)" % (action, error))
        return False
    print("not an action: %r" % action)
    return False


# After each step the image is asked for its build id: the console task
# answering proves the firmware is still up. A reboot answers too, once the
# new boot's console is listening, and is caught by its second boot banner.
# Generous, because without --icount a heavy frame can starve the console.
HEARTBEAT_S = 15


def heartbeat(console):
    console.send(BUILD_ID_REQUEST)
    for line in console.lines(HEARTBEAT_S):
        if BUILD_ID_RE.search(line):
            return True
    return False


def drive_shell(console, actions):
    if not console.wait_for(LISTENING):
        print("the console listener never came up - is this an image that "
              "boots into the shell (no sdkconfig.defaults.diag_autorun)?")
        return False
    time.sleep(0.3)
    ok = True
    for action in actions:
        ok = run_action(console, action) and ok
        if not heartbeat(console):
            print("no heartbeat within %d s after %r - the firmware stopped "
                  "answering; the rest of the steps are skipped" % (HEARTBEAT_S, action))
            return False
    return ok


def read_log(log_path):
    if not os.path.exists(log_path):
        return ""
    with open(log_path, "rb") as fh:
        return ANSI.sub("", fh.read().decode("utf-8", errors="replace")).replace("\r", "")


def summarise(log_paths):
    """Prints the logs' results, as one run, and returns how many failures
    they show: failed tests, crashes and the board tool's other failure signs.
    Each log is one boot."""
    texts = [read_log(path) for path in log_paths]
    text = "".join(texts)
    for name, why in SUITE_SKIP_RE.findall(text):
        print(f"  {name} skipped: {why}")
    passed = len(QEMU_PASS_RE.findall(text))
    ignored = len(QEMU_IGNORE_RE.findall(text))
    failed = [(r["name"], r["message"] or "") for r in results(text) if r["status"] == "FAIL"]
    for line in re.findall(r"device_tests: (.*us per step.*)$", text,
                           flags=re.M):
        print("  " + line)
    for name, why in failed:
        print("  FAIL %s: %s" % (name, why[:120]))
    # Each boot starts from QEMU's own power-on.
    crashes = [sign for log in texts for sign in crash_signs(log, BOOTS_FROM_RESET)]
    signs = suite_failure_signs(text, len(failed))
    for sign in crashes + signs:
        print("  " + sign)
    print("%d passed, %d failed, %d skipped" % (passed, len(failed), ignored))
    return len(failed) + len(crashes) + len(signs)


# A console that stopped before the run finished gives QEMU this long to exit
# on its own, so the run reads QEMU's exit status rather than the kill's.
QEMU_EXIT_GRACE_SECONDS = 5
# How much of QEMU's own output a run that stopped early prints.
QEMU_OUTPUT_TAIL_LINES = 20
# Windows exit codes from here up are NTSTATUS errors (0xC0000005: access
# violation), searchable only in hex.
NTSTATUS_ERROR = 0xC0000000


def exit_status_text(code):
    if code < 0:
        try:
            return "killed by %s" % signal.Signals(-code).name
        except ValueError:
            return "killed by signal %d" % -code
    if code >= NTSTATUS_ERROR:
        return "exit code 0x%08X" % code
    return "exit code %d" % code


def stop_text(ended, proc):
    """Why a run stopped before it finished: how its console ended and, unless
    its time ran out, whether QEMU exited and how."""
    if ended == RUN_TIMED_OUT:
        return ended
    try:
        code = proc.wait(timeout=QEMU_EXIT_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return "%s; QEMU was still running" % ended
    return "%s; QEMU %s" % (ended, exit_status_text(code))


def last_lines(path, count):
    return [line for line in read_log(path).splitlines() if line.strip()][-count:]


def verdict(log_path, finished, stopped=None, qemu_output=None):
    failures = summarise([log_path])
    if stopped:
        print("run stopped: %s" % stopped)
        for line in last_lines(log_path, 1):
            print("  console's last line: " + line)
        if qemu_output:
            print("  QEMU's own output: %s" % qemu_output)
            for line in last_lines(qemu_output, QEMU_OUTPUT_TAIL_LINES):
                print("    " + line)
    return 0 if finished and not failures else 1


def run_qemu(cmd, port, log_path, qemu_output, timeout, actions):
    """Start QEMU, follow its console through `actions`, and stop it:
    (finished, why it stopped early or None)."""
    # QEMU's own messages (an abort, an assertion) go to their own file: the
    # guest's console alone cannot say why QEMU stopped.
    with open(qemu_output, "wb") as output:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT)
        finished, stopped = False, None
        try:
            try:
                console = Console(proc, port, log_path, time.monotonic() + timeout)
            except OSError:
                if proc.poll() is None:
                    raise
                return False, stop_text(QEMU_EXITED_UNCONNECTED, proc)
            try:
                finished = drive_shell(console, actions)
            finally:
                console.close()
            if not finished and console.ended:
                stopped = stop_text(console.ended, proc)
        finally:
            proc.kill()
            proc.wait()
    return finished, stopped


def qemu_machine_args(psram_mib, efuse_path):
    return ["-m", "%dM" % psram_mib,
            "-drive", "file=%s,if=none,format=raw,id=efuse" % efuse_path,
            "-global", "driver=nvram.esp32s3.efuse,property=drive,value=efuse",
            "-global", "driver=timer.esp32s3.timg,property=wdt_disable,value=true",
            "-global", "driver=ssi_psram,property=is_octal,value=true",
            "-monitor", "none"]


def qemu_command(args, qemu, psram_mib, flash, efuse, port):
    cmd = [qemu, "-M", "esp32s3", *qemu_machine_args(psram_mib, efuse),
           "-drive", "file=%s,if=mtd,format=raw" % flash,
           "-nographic", "-serial", "tcp:127.0.0.1:%d,server=on,wait=on" % port]
    if args.icount:
        cmd += ["-icount", f"shift={ICOUNT_SHIFT},sleep=off"]
    return cmd


# A full run: last run's seconds per suite, beside the run's other files.
TIMES_FILE = "qemu_suites.times"
# Each instance's flash, eFuse and logs, numbered in the order they boot.
INSTANCE_FOLDER = "qemu-%d"
INSTANCE_FOLDERS = "qemu-*"
# RUNSUITE <suite> share=K/N, as launcher/test/suites.h names it.
SHARE_PREFIX = re.search(r'#define SUITE_SHARE_PREFIX\s+"([^"]+)"',
                         (Path(__file__).resolve().parent / "suites.h").read_text(encoding="utf-8")).group(1)
# A suite past this part of one instance's seconds is split into shares, so
# no suite is left running alone at the end.
LONG_SUITE_PART = 0.5
# Each instance runs both of the chip's cores, one host thread each. Instances
# sharing a CPU stretch two-core and timed tests until they fail (a busy core 1
# loses its steered share) and race QEMU itself ("Bad ram pointer").
EMULATED_CORES = 2
# From QEMU's start to the console listener; a boot takes about 10 s.
BOOT_S = 120
LISTING_S = 30

# What one part of a full run planned and ran, for --merge-shards.
SHARD_RECORD = "qemu_shard.%d.json"
SHARD_RECORDS = "qemu_shard.*.json"

Share = collections.namedtuple("Share", "suite share seconds")


def request_text(share):
    return share.suite + (" " + share.share if share.share else "")


def split(shares, count):
    """`shares` in `count` parts, each in plan order: each request goes to the
    part with the fewest seconds so far. One no run has timed weighs as the
    longest that has been."""
    untimed = max((s.seconds for s in shares if s.seconds is not None), default=1.0)
    parts, loads = [[] for _ in range(count)], [0.0] * count
    for share in shares:
        least = loads.index(min(loads))
        parts[least].append(share)
        loads[least] += untimed if share.seconds is None else share.seconds
    return parts


def merged_times(times, records):
    """`times` with each suite the records ran to the end in every share
    replaced by the seconds those shares took together."""
    measured, cut_short, ran = collections.Counter(), set(), set()
    for record in records:
        for request, seconds, _ in record["ran"]:
            suite = request.split(" ")[0]
            ran.add(request)
            if seconds is None:
                cut_short.add(suite)
            else:
                measured[suite] += seconds
    for record in records:
        cut_short.update(request.split(" ")[0] for request in record["plan"] if request not in ran)
    return {**times, **{suite: seconds for suite, seconds in measured.items() if suite not in cut_short}}


def shard_problems(records):
    """What keeps `records` from being one passing full run: a part missing
    or there twice, one that planned another run, a request run twice or never,
    or one that failed."""
    records = sorted(records, key=lambda record: record["part"])
    parts = records[0]["parts"]
    if [record["part"] for record in records] != list(range(1, parts + 1)) or \
            any(record["parts"] != parts for record in records):
        return ["records for parts %s, of a run in %d" % (
            " ".join("%d/%d" % (record["part"], record["parts"]) for record in records), parts)]
    problems = []
    planned = records[0]["plan"]
    for record in records[1:]:
        if record["plan"] != planned:
            problems.append("part %d planned another run than part 1" % record["part"])
    ran = collections.Counter(request for record in records for request, _, _ in record["ran"])
    problems += ["%s ran %d times" % (request, n) for request, n in sorted(ran.items()) if n > 1]
    problems += ["%s never ran" % request for request in planned if request not in ran]
    problems += ["%s: %s" % (request, failure) for record in records for request, _, failure in record["ran"]
                 if failure]
    return problems


def read_times(path):
    """{suite: seconds} from a times file; empty when there is none."""
    times = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                seconds, _, suite = line.strip().partition(" ")
                if suite:
                    times[suite] = float(seconds)
    return times


def write_times(path, times):
    with open(path, "w", encoding="utf-8") as fh:
        for suite, seconds in sorted(times.items()):
            fh.write("%.1f %s\n" % (seconds, suite))


def plan(suites, times, jobs):
    """The requests a full run makes, in the order they are taken: suites no
    run has timed first, as they may be long, then by seconds, longest first.
    A suite past LONG_SUITE_PART of one instance's part of the run goes as
    shares of the same size."""
    part = sum(times.get(suite, 0) for suite in suites) / jobs * LONG_SUITE_PART
    shares = []
    for suite in suites:
        seconds = times.get(suite)
        count = 1
        if seconds is not None and part > 0 and seconds > part:
            count = min(jobs, math.ceil(seconds / part))
        for k in range(1, count + 1):
            share = "%s%d/%d" % (SHARE_PREFIX, k, count) if count > 1 else None
            shares.append(Share(suite, share, None if seconds is None else seconds / count))
    return sorted(shares, key=lambda s: (s.seconds is not None, -(s.seconds or 0)))


class Instance:
    """One QEMU booted into the shell, from its own copy of the flash and
    eFuse images, in `folder`. `ready` once its console listens."""

    def __init__(self, cmd_for, flash, efuse, folder, deadline):
        os.makedirs(folder, exist_ok=True)
        self.flash = os.path.join(folder, "qemu_flash.bin")
        self.efuse = os.path.join(folder, "qemu_efuse.bin")
        shutil.copyfile(flash, self.flash)
        shutil.copyfile(efuse, self.efuse)
        self.log = os.path.join(folder, "qemu_serial.log")
        self.output_path = os.path.join(folder, "qemu_output.log")
        self.output = open(self.output_path, "wb")
        port = free_port()
        self.proc = subprocess.Popen(cmd_for(self.flash, self.efuse, port), stdin=subprocess.DEVNULL,
                                     stdout=self.output, stderr=subprocess.STDOUT)
        self.console = None
        try:
            self.console = Console(self.proc, port, self.log, deadline)
        except OSError:
            pass
        self.ready = self.console is not None and self.console.wait_for(LISTENING, BOOT_S)

    def stop(self):
        if self.console is not None:
            self.console.close()
        self.proc.kill()
        self.proc.wait()
        self.output.close()


def list_suites(console):
    """The suites the image registers, as parse_suite_list() gives them."""
    console.send(SUITE_LIST_REQUEST)
    replies = []
    for line in console.lines(LISTING_S):
        if line.startswith(SUITE_LIST_REPLY):
            replies.append(line)
            if line.startswith(SUITE_LIST_END):
                break
    return parse_suite_list(replies)


def run_shares(shares, jobs, first, boot, deadline):
    """Runs `shares` over `jobs` instances, `first` and others `boot(n)`
    starts, each taking the next share as it finishes the last. Returns each
    share's (share, failure or "", seconds or None when it never completed)
    and every instance's console log."""
    queue = collections.deque(shares)
    lock = threading.Lock()
    finished, logs, spare = [], [first.log], [first]
    numbers = iter(range(1, 1 << 30))

    def take():
        with lock:
            return queue.popleft() if queue else None

    def work():
        with lock:
            instance = spare.pop() if spare else None
        while (share := take()) is not None:
            if time.monotonic() > deadline:
                with lock:
                    finished.append((share, RUN_TIMED_OUT, None))
                continue
            if instance is None:
                with lock:
                    number = next(numbers)
                instance = boot(number)
                with lock:
                    logs.append(instance.log)
            started = time.monotonic()
            failure = suite_failure(instance.console, share.suite, share.share) if instance.ready else "the instance never booted"
            completed = instance.ready and failure is not None
            seconds = time.monotonic() - started if completed else None
            if failure is None:
                failure = "never completed: %s; console: %s" % (
                    stop_text(instance.console.ended, instance.proc), instance.log)
            if not instance.ready or not completed or not heartbeat(instance.console):
                failure = failure or "no heartbeat after it; console: %s" % instance.log
                instance.stop()
                instance = None
            with lock:
                finished.append((share, failure, seconds))
        if instance is not None:
            instance.stop()

    threads = [threading.Thread(target=work) for _ in range(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return finished, logs


def run_every_suite(args, cmd_for, flash, efuse, workdir):
    """Every suite a full run takes, or its args.shard part, over args.jobs
    instances; the exit status."""
    deadline = time.monotonic() + args.timeout
    for old in glob.glob(os.path.join(workdir, INSTANCE_FOLDERS)):
        shutil.rmtree(old)
    for old in glob.glob(os.path.join(workdir, SHARD_RECORDS)):
        os.remove(old)

    def boot(number):
        return Instance(cmd_for, flash, efuse, os.path.join(workdir, INSTANCE_FOLDER % number), deadline)

    first = boot(0)
    try:
        listed = list_suites(first.console) if first.ready else None
    except ValueError as error:
        print("the image gave no suite listing (%s)" % error)
        listed = None
    if listed is None:
        first.stop()
        print("the first instance never listed its suites; console: %s" % first.log)
        return 1
    suites = [row["name"] for row in listed if not row["on_request"] and "skip_reason" not in row]
    for row in listed:
        if not row["on_request"] and "skip_reason" in row:
            print("  %s skipped: %s" % (row["name"], row["skip_reason"]))

    times_path = os.path.join(workdir, TIMES_FILE)
    part, parts = args.shard
    shares = plan(suites, read_times(times_path), args.jobs * parts)
    mine = split(shares, parts)[part - 1]
    started = time.monotonic()
    finished, logs = run_shares(mine, args.jobs, first, boot, deadline)
    failures = [(share, failure) for share, failure, _ in finished if failure]
    for share, failure in failures:
        print("  %s: %s" % (request_text(share), failure))
    never = len(mine) - len(finished)
    if never:
        print("  %d of %d requests never ran" % (never, len(mine)))
    record = {"part": part, "parts": parts, "plan": [request_text(s) for s in shares],
              "ran": [[request_text(s), seconds, failure] for s, failure, seconds in finished]}
    with open(os.path.join(workdir, SHARD_RECORD % part), "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=1)
    # A suite's seconds are kept when every share of it completed, whatever its
    # tests reported; the others keep last run's. A part leaves that to
    # --merge-shards, which sees every share.
    if parts == 1:
        write_times(times_path, merged_times(read_times(times_path), [record]))
    print("%d suites as %d requests over %d instances in %.0f s; consoles: %s"
          % (len(suites), len(mine), args.jobs, time.monotonic() - started,
             os.path.join(workdir, INSTANCE_FOLDERS)))
    return 0 if summarise(sorted(logs)) == 0 and not failures and not never else 1


def merge_shards(workdir):
    """The verdict over the parts of a full run whose records and console logs
    are under `workdir`; keeps their seconds in its times file."""
    records = []
    for path in glob.glob(os.path.join(workdir, "**", SHARD_RECORDS), recursive=True):
        with open(path, encoding="utf-8") as fh:
            records.append(json.load(fh))
    problems = shard_problems(records) if records else ["no part left a record"]
    times_path = os.path.join(workdir, TIMES_FILE)
    write_times(times_path, merged_times(read_times(times_path), records))
    for problem in problems:
        print("  %s" % problem)
    logs = sorted(glob.glob(os.path.join(workdir, "**", INSTANCE_FOLDERS, "qemu_serial.log"), recursive=True))
    return 0 if logs and summarise(logs) == 0 and not problems else 1


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("build_dir", nargs="?")
    parser.add_argument("--icount", action="store_true",
                        help=f"count instructions: -icount shift={ICOUNT_SHIFT}")
    parser.add_argument("--icount-ratchet", action="store_true",
                        help="count instructions in every on-request run_*_icount_suite")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 1) // EMULATED_CORES),
                        help="instances a full run spreads its suites over (default: one per two CPUs)")
    parser.add_argument("--shard", default="1/1", metavar="K/N",
                        help="run the Kth of N parts of a full run (default: all of it)")
    parser.add_argument("--merge-shards", action="store_true",
                        help="check the parts under --workdir made one full run, "
                             "and give its verdict")
    parser.add_argument("--suite", action="append", default=[],
                        help="run this registered suite by name (repeatable); "
                             "needs an image that boots into the shell")
    parser.add_argument("--test", default=None, metavar="PATTERN[,PATTERN...]",
                        help="run only each --suite's tests whose name contains "
                             "a pattern, as the board tool's --test does")
    parser.add_argument("--touch", action="append", default=[],
                        metavar="down|up,X,Y",
                        help="leave this touch sample in place, in panel "
                             "coordinates (repeatable, in order); needs a "
                             "CONFIG_LAUNCHER_QEMU image, where no controller "
                             "answers and the injected sample is all the polling "
                             "task has to read")
    parser.add_argument("--do", action="append", default=[], metavar="ACTION",
                        help="one step, in order (repeatable): 'suite NAME [TESTS]', "
                             "'tap X Y', 'swipe X0 Y0 X1 Y1', 'touch down|up "
                             "X Y', 'tilt AX AY AZ', 'send LINE', 'wait MS', "
                             "'screenshot PNG'. A tap or swipe takes pixels of the "
                             "screenshot, a touch the panel's own; tilt is raw "
                             "accelerometer counts, 4096 to the g; send writes "
                             "LINE to the console as typed, e.g. 'send home'")
    parser.add_argument("--screenshot", default=None, metavar="PNG",
                        help="capture the screen once the suites and touches "
                             "are done")
    parser.add_argument("--workdir", default=None,
                        help="where flash, eFuse and log go "
                             "(default: the build directory)")
    parser.add_argument("--log", default=None)
    parser.add_argument("--idf-path", default=None,
                        help="the ESP-IDF checkout (default: resolved install)")
    args = parser.parse_args(argv)
    if args.test and not args.suite:
        parser.error("--test narrows a --suite; give one")
    if args.jobs < 1:
        parser.error("--jobs takes at least one instance")
    part, _, parts = args.shard.partition("/")
    if not (part.isdigit() and parts.isdigit() and 1 <= int(part) <= int(parts)):
        parser.error("--shard takes K/N with 1 <= K <= N")
    args.shard = (int(part), int(parts))
    if args.shard != (1, 1) and (args.suite or args.touch or args.do or args.screenshot):
        parser.error("--shard splits a full run; it takes no --suite, --touch, --do or --screenshot")
    if args.merge_shards and not args.workdir:
        parser.error("--merge-shards reads a --workdir")
    if not args.merge_shards and not args.build_dir:
        parser.error("give the build directory")
    if args.icount_ratchet:
        args.icount = True
        try:
            args.suite += icount_suites(Path(__file__).resolve().parents[2])
        except ValueError as error:
            parser.error(str(error))
    return args


def main(argv):
    args = parse_args(argv)
    if args.merge_shards:
        return merge_shards(args.workdir)
    args.idf_path = args.idf_path or str(idf_path())

    actions = [" ".join(["suite", name] + ([args.test] if args.test else [])) for name in args.suite]
    actions += ["touch " + spec.replace(",", " ") for spec in args.touch]
    actions += args.do
    if args.screenshot:
        actions.append("screenshot %s" % args.screenshot)

    workdir = args.workdir or args.build_dir
    os.makedirs(workdir, exist_ok=True)
    flash = os.path.join(workdir, "qemu_flash.bin")
    efuse = os.path.join(workdir, "qemu_efuse.bin")
    log_path = args.log or os.path.join(workdir, "qemu_serial.log")
    qemu_output = os.path.join(workdir, "qemu_output.log")

    python = idf_python()
    qemu = patched_qemu.installed(args.idf_path)
    if qemu:
        print("qemu_run: QEMU %s, with launcher/test/qemu/patches" % qemu)
    else:
        qemu = find_one(str(espressif_tools_root() / "tools" / "qemu-xtensa" / "*" / "qemu" / "bin" /
                            "qemu-system-xtensa*"), "qemu-system-xtensa")
        print("qemu_run: Espressif's prebuilt QEMU, without launcher/test/qemu/patches; "
              "`patched_qemu.py build` adds them on Linux")

    merge_flash(args.build_dir, flash, python)
    with open(efuse, "wb") as fh:
        fh.write(efuse_with_mac(default_efuse(args.idf_path)))
    # The board's own PSRAM size: QEMU would happily offer more.
    psram = psram_mib()
    if not actions:
        return run_every_suite(args, lambda flash, efuse, port: qemu_command(args, qemu, psram, flash, efuse, port),
                               flash, efuse, workdir)
    if os.path.exists(log_path):
        os.remove(log_path)

    port = free_port()
    cmd = qemu_command(args, qemu, psram, flash, efuse, port)

    finished, stopped = run_qemu(cmd, port, log_path, qemu_output, args.timeout, actions)

    print("console: %s" % log_path)
    return verdict(log_path, finished, stopped, qemu_output)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

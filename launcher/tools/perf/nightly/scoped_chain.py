"""Plan and acquire board-local first-parent performance chains."""
import argparse
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
from types import SimpleNamespace

PERF = Path(__file__).resolve().parents[1]
REPO = PERF.parents[2]
sys.path.insert(0, str(PERF))
sys.path.insert(0, str(PERF.parent / "build"))
sys.path.insert(0, str(REPO / "scripts" / "gates"))
from check_suite_guards import REGISTRATION_CANDIDATE, registers
from build_paths import remove_output
import autana_config
from capture import require_same_board
from device_lock import normalise_board, short_id, write_json
from layout_measure import autana_command, capture_for, run_flash, run_stamped, REPORT_LINE, latest_build
from device_report import parse_suite_results, read_capture_text
from device_capture import board_steps_completed
from ci_step import output, summarize
from process_tree import (launch_process_tree, stop_process_tree, close_process_tree, install_console_interrupt_handler,
                          terminate_unwinds)
from local_schedule import (Clock, wait_idle, gpu_pending, gpu_on_host, GPU_NOT_ON_HOST, QUIET_HOST_WORKFLOWS,
                            NIGHT_STEP_HANG_SECONDS, MARKER_KEY_FORMAT, QUEUE_POLL_SECONDS, heavy_root, night_cutoff,
                            night_end)
from nightly.lnt import (lnt_report, night_manifest, night_ran, read_night, read_last_night,
                         manifests_since, night_record_path, read_last_night_record, VARIANT, BUILD_FLAGS,
                         LAYOUT_SEED)

IMAGE_HEADER_BYTES = 24
SEGMENT_HEADER_BYTES = 8
APP_DESC_OFFSET = IMAGE_HEADER_BYTES + SEGMENT_HEADER_BYTES
APP_DESC_BYTES = 256
IMAGE_SEGMENT_COUNT_OFFSET = 1
SEGMENT_DATA_LENGTH_OFFSET = 4
SEGMENT_DATA_LENGTH_BYTES = 4
IMAGE_HASH_DIGITS = 16
REPORT_SHA_DIGITS = 12
STEP_INDEX_DIGITS = 2
FIRST_STEP_SECONDS = 23 * 60
RESCAN_SECONDS = 60
CAPTURE_FAILURE_LIMIT = 2
BUILD_FAILED = "build_failed"
# The step outcomes that settle a commit: the next night moves past them.
ATTEMPTED = ("measured", "skipped_same_image", BUILD_FAILED, "tables_refused")
# A lane fails on these step outcomes and these self-test outcomes.
FAILED_STEPS = (BUILD_FAILED, "capture_failed")
FAILED_SELFTEST = ("failed", "incomplete")
# A self-test that ended, whatever its tests reported.
ENDED_SELFTEST = ("passed", "failed")
# How much of a refused table's reason a lane's failure quotes; the step's .command.log holds it whole.
REFUSAL_CHARS = 200
# How many of a self-test's failed tests a lane's failure names; its capture holds them all.
LISTED_FAILURES = 10
SELFTEST_ALLOWANCE_SECONDS = 120 * 60
# The plan waits for quiet-host GPU work at most as long as such a stage may run, then plans without it: a
# stuck run must not hold the board night (its builds still wait for the heavy lock the GPU stage holds).
GPU_STILL_PENDING = "GPU work still pending at the night's BOARD_LAST_START; the night plans without waiting"
CAPTURE_TIMEOUT_SECONDS = 1800
BUILD_TIMEOUT_SECONDS = 3600
LANE_HANG_FACTOR = 2
# A command that reaches the boards of other machines, POSIX-quoted with forward slashes; unset, the
# night uses this machine's only.
# - `<command> boards` prints {"boards": [board, ...], "unreachable": [host, ...]}; each board is its host's
#   `autana status --json` entry (board, port, state, holder, waiting) plus `host`, `name` (the host's short
#   name for its captures) and, while the host refuses other machines' jobs, `gated` (why).
# - `<command> run HOST BOARD FOLDER WAIT -- SCRIPT ARGS...` runs this checkout's SCRIPT on HOST's BOARD
#   under one device lock, queueing for it up to WAIT seconds, with FOLDER copied there first and back
#   after, and paths in ARGS naming their copies there.
# - `<command> stop HOST BOARD` asks that run to stop; its run command then returns with what it has.
REMOTE_LANE_ENV = "REMOTE_LANE_COMMAND"
# How long a stopped remote lane gets to restore its board and bring its folder back.
REMOTE_STOP_SECONDS = 20 * 60
# Without board evidence only a build failure raises an alarm on main.
NIGHT_SKIPPED = "skipped"
# The night's selftest output when a lane ran the self-test to its end; else the output says what the night lacked.
SELFTEST_RAN = "ran"


@dataclass
class Step:
    commit: str
    pr: int | None
    role: str
    position: int


@dataclass
class StepResult:
    step: Step
    outcome: str
    image_hash: str | None = None
    build_id: str | None = None
    wait_seconds: float = 0
    build_seconds: float = 0
    measure_seconds: float = 0
    report: str | None = None
    # The suites whose table command refused their complete capture, with its reason: their rows are lost.
    refused: dict | None = None


def lane_failures(manifest, deadline=None):
    """Why a lane's night manifest failed, one line per cause: each failed step, each suite whose table was
    refused, an end past the plan's `deadline`, then the self-test with the first failed tests of the capture beside its report. Empty when
    the lane passed."""
    lines = [f"step {step['position']} {step['commit'][:REPORT_SHA_DIGITS]}: {step['outcome']}"
             for step in manifest["steps"] if step["outcome"] in FAILED_STEPS]
    lines += [f"step {step['position']} {step['commit'][:REPORT_SHA_DIGITS]}: {suite} lost its rows: {reason[:REFUSAL_CHARS]}"
              for step in manifest["steps"] for suite, reason in (step.get("refused") or {}).items()]
    late = (datetime.fromisoformat(manifest["ended"]) - datetime.fromisoformat(deadline)
            if deadline and manifest.get("ended") else timedelta())
    if late > timedelta():
        lines.append(f"ended {math.ceil(late.total_seconds() / 60)} min past the deadline {deadline}")
    selftest = manifest["selftest"]
    if selftest["outcome"] not in FAILED_SELFTEST:
        return lines
    capture = capture_for(Path(selftest["report"]))
    failures = parse_suite_results(read_capture_text(capture))[2] if capture.is_file() else []
    # The count comes first: GitHub keeps only the first ten error annotations of a step.
    counted = f", {len(failures)} failed tests" if failures else ""
    lines.append(f"self-test {selftest['outcome']}{counted}: {selftest['report']}")
    lines += [f"self-test FAIL {name}" + (f": {message}" if message else "")
              for name, message in failures[:LISTED_FAILURES]]
    if capture.is_file() and not failures and selftest["outcome"] == "failed":
        # board-steps.sh exits with the console tests' status when every self-test passed.
        lines.append("self-test: every test in its capture passed, so the console tests failed")
    return lines


def image_hash(build_dir):
    directory = Path(build_dir)
    app = (directory / "launcher.bin").read_bytes()
    if len(app) < APP_DESC_OFFSET + APP_DESC_BYTES:
        raise ValueError("application image is too short")
    end = IMAGE_HEADER_BYTES
    for _ in range(app[IMAGE_SEGMENT_COUNT_OFFSET]):
        length_at = end + SEGMENT_DATA_LENGTH_OFFSET
        length = int.from_bytes(app[length_at:length_at + SEGMENT_DATA_LENGTH_BYTES], "little")
        end += SEGMENT_HEADER_BYTES + length
        if end > len(app):
            raise ValueError("application segment exceeds image")
    if end < APP_DESC_OFFSET + APP_DESC_BYTES:
        raise ValueError("application segments omit app descriptor")
    assets = (directory / "assets.bin").read_bytes()
    image = app[:APP_DESC_OFFSET] + bytes(APP_DESC_BYTES) + app[APP_DESC_OFFSET + APP_DESC_BYTES:end]
    return hashlib.sha256(image + assets).hexdigest()[:IMAGE_HASH_DIGITS]


def git(repo, *words):
    return subprocess.check_output(["git", "-C", str(repo), "-c", "core.longpaths=true", *words],
                                   encoding="utf-8", stderr=subprocess.STDOUT).strip()


def registered_suites(repo, suites, commit=None):
    """The requested suites available at commit, or in the working tree by default."""
    try:
        found = git(repo, "grep", "-lzE", REGISTRATION_CANDIDATE, *([commit] if commit else []), "--", "launcher/*.c")
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:  # 1: no line matched
            raise RuntimeError(f"git grep for suite registrations failed: {error.output.strip()}") from error
        return []
    sources = [git(repo, "show", path) if commit else (repo / path).read_text(encoding="utf-8")
               for path in found.rstrip("\0").split("\0")]
    registered = [suite for suite in suites if any(registers(source, suite[0]) for source in sources)]
    # Older anchors registered suite_job only in full diagnostics.
    if any(name == "suite_job" for name, _, _ in registered):
        scope = "launcher/test/scope_perf.cmake"
        linked = git(repo, "show", f"{commit}:{scope}") if commit else (repo / scope).read_text(encoding="utf-8")
        if "suites/suite_job.c" not in linked:
            registered = [suite for suite in registered if suite[0] != "suite_job"]
    return registered


def step_suites(worktree, suites):
    """The night's suites this step can run: a step measures without the ones it predates (the night checks that
    its tip registers them all), and one that registers none is a capture failure."""
    registered = registered_suites(worktree, suites)
    dropped = [suite[0] for suite in suites if suite not in registered]
    if not registered:
        raise ValueError(f"commit does not register suite(s) {', '.join(dropped)}")
    if dropped:
        print(f"scoped_chain: step predates suite(s) {', '.join(dropped)}; measured without them", file=sys.stderr)
    return registered


def history_steps(repo, tip):
    history = git(repo, "log", "--first-parent", "--reverse", "--format=%H%x00%s", tip)
    steps = []
    for position, line in enumerate(history.splitlines(), start=1):
        commit, subject = line.split("\0", 1)
        matches = list(re.finditer(r"\(#(\d+)\)|Merge pull request #(\d+)", subject))
        pr = matches[-1] if matches else None
        steps.append(Step(commit, int(pr[1] or pr[2]) if pr else None, "new", position))
    return steps


def on_history(history, commit, name, fallback=None):
    """The step of `commit` on the tip's first-parent history; `name` says which cursor it is. A saved cursor passes
    `fallback`: off history (history was rewritten) it logs that the night starts from `fallback` and gives None."""
    found = next((step for step in history if step.commit == commit), None)
    if found is None:
        if fallback is None:
            raise ValueError(f"{name} is not on the tip's first-parent history")
        print(f"scoped_chain: {name} {commit[:REPORT_SHA_DIGITS]} is not on the tip's first-parent history; "
              f"starting from {fallback}", file=sys.stderr)
    return found


def night_queue(repo, tip, data, from_sha=None):
    """The night's new steps, oldest first: what the last night record still owes, then every commit after its tip;
    `--from` replaces it with history from that commit on. No commit is dropped, a commit may be measured twice."""
    history = history_steps(repo, tip)
    first_night = history[-1:]  # the first night ever takes the tip
    if from_sha:
        first = git(repo, "rev-parse", from_sha + "^{commit}")
        return history[on_history(history, first, "--from").position - 1:]
    saved = read_last_night_record(data)
    if saved:
        key, record = saved
        through = on_history(history, record["through"], "the night record's tip", "the tip, as a first night")
        after = history[through.position:] if through else first_night
        owed = {*(commit for dealt in record["dealt"].values() for commit in dealt), *record["rest"],
                *(step.commit for step in after)}
        settled = attempted(manifests_since(data, key))
    else:
        owed, settled = {step.commit for step in first_night}, set()
    return [step for step in history if step.commit in owed and step.commit not in settled]


def attempted(nights):
    """The commits these night manifests settled: the steps the next night moves past."""
    return {step["commit"] for night in nights for step in night["steps"] if step["outcome"] in ATTEMPTED}


def step_seconds(previous):
    """A board's wall-clock seconds per step, as the deadline and the hang guard count them: the median heavy
    queue wait, build and measure time of the measured steps in its last night manifest, else FIRST_STEP_SECONDS."""
    seconds = [step["wait_seconds"] + step["build_seconds"] + step["measure_seconds"]
               for step in (previous or {}).get("steps", []) if step["outcome"] == "measured"]
    return statistics.median(seconds) if seconds else FIRST_STEP_SECONDS


def lane_pace(results, previous):
    """The seconds a lane's next step is taken to need: its slowest measured step this night, so a slow step
    in the last slot still ends by the deadline; else the pace its board's last night manifest gives."""
    tonight = [result.wait_seconds + result.build_seconds + result.measure_seconds
               for result in results if result.outcome == "measured"]
    return max(tonight) if tonight else step_seconds(previous)


def takes_selftest(selection, start, remote):
    """Whether a lane started at `start` runs the night's one self-test: the night owes it, no lane has it yet, the
    board is on this machine and the self-test fits before the deadline. So the first such board to start takes it,
    planned or joining."""
    deadline = selection.get("deadline")
    return (bool(selection.get("selftest")) and not remote
            and not any(lane.get("selftest") for lane in selection["lanes"].values())
            and (deadline is None
                 or start + timedelta(seconds=SELFTEST_ALLOWANCE_SECONDS) <= datetime.fromisoformat(deadline)))


def selftest_verdict(planned, manifests):
    """SELFTEST_RAN when a lane of the night ran the self-test to its end, else what to report: the night by name
    and the lanes it did run."""
    if any(manifest and manifest["selftest"]["outcome"] in ENDED_SELFTEST for manifest in manifests.values()):
        return SELFTEST_RAN
    return (f"night {planned['night']}: no board ran the self-test to its end; lanes that ran without it: "
            + (", ".join(sorted(manifests)) or "none"))


def lane_capacity(previous, start, deadline, selftest=False):
    """How many new steps a lane started at `start` fits before `deadline`, after its anchor and, on the
    lane that takes it, the self-test; None without a deadline."""
    if deadline is None:
        return None
    pace = step_seconds(previous)
    left = ((deadline - start).total_seconds() - (SELFTEST_ALLOWANCE_SECONDS if selftest else 0)
            - (pace if (previous or {}).get("last_measured") else 0))
    return max(0, math.floor(left / pace))


def record_night(data, planned):
    """Save the night's record for the next night: the tip it planned at, each lane's dealt steps and the rest.
    A `--from` range is a person's, not the night's: it saves none."""
    if planned.get("from_sha"):
        return
    write_json(night_record_path(data, datetime.fromisoformat(planned["started"]).strftime(MARKER_KEY_FORMAT)),
               dict(through=planned["tip"], rest=[step["commit"] for step in planned["queue"]],
                    dealt={board: [step["commit"] for step in lane["steps"] if step["role"] == "new"]
                           for board, lane in planned["lanes"].items()}))


def deal(repo, tip, previous, queue, count):
    """A lane's steps and the queue left after it: the board's own anchor, then the queue's next `count` steps
    (all with None)."""
    history = history_steps(repo, tip)
    anchor = previous and previous.get("last_measured")
    found = anchor and on_history(history, anchor, "last_measured", "no anchor, as a board's first night")
    anchors = [Step(**dict(asdict(found), role="anchor"))] if found else []
    new = [step for step in queue if step.commit != anchor]
    dealt = new[:count] if count is not None else new
    return anchors + dealt, [step for step in queue if step not in dealt]


def rerange(repo, tip, steps, from_sha=None, max_steps=None):
    """A lane's steps rerun on part of its own: its new steps from `--from` on, then the first `--max-steps`."""
    anchors = [step for step in steps if step.role == "anchor"]
    new = [step for step in steps if step.role == "new"]
    if from_sha:
        first = on_history(history_steps(repo, tip), git(repo, "rev-parse", from_sha + "^{commit}"), "--from")
        new = [step for step in new if step.position >= first.position]
    return anchors + new[:max_steps]


def run_chain(steps, args, runner=None, clock=None):
    runner, clock = runner or run_stamped, clock or Clock()
    started = clock.now()
    night_started = datetime.fromisoformat(args.started) if getattr(args, "started", None) else started
    night = getattr(args, "night", None) or started.date().isoformat()
    output = Path(args.out).resolve()
    output.mkdir(parents=True, exist_ok=True)
    board = short_id(args.board)
    previous = getattr(args, "previous", None) or {}
    machine = previous.get("machine")
    last_measured = previous.get("last_measured")
    last_attempted = previous.get("last_attempted") or last_measured
    previous_hash = previous.get("last_image_hash")
    deadline = getattr(args, "deadline", None)
    deadline = deadline and datetime.fromisoformat(deadline)
    positions = {step.commit: step.position for step in history_steps(args.repo, args.tip)}
    results, failures, stop_reason, current = [], 0, None, None
    ended = None
    selftest = dict(board=board, outcome="not_run", report=None, started=None, seconds=0)
    manifest = Path(args.data) / "scoped" / board / night_started.strftime(MARKER_KEY_FORMAT) / "night.json"

    cleanup = "pending"

    def save():
        value = night_manifest(board, machine, night, args.lane, results, stop_reason, last_measured, selftest,
                               started.isoformat(), ended)
        value["last_attempted"] = last_attempted
        value["cleanup"] = cleanup
        value["last_image_hash"] = previous_hash
        write_json(manifest, value)

    def gone():
        try:
            return board not in plugged_boards()
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f"devices: {error}", file=sys.stderr)
            return False

    def run_selftest():
        if not getattr(args, "selftest", None):
            return
        begin = clock.now()
        selftest["started"] = begin.isoformat()
        log_path = output / "selftest.log"
        selftest["report"] = str(log_path.relative_to(output))
        with log_path.open("w", encoding="utf-8") as log:
            try:
                code, lines, _ = runner(args.selftest, log, SELFTEST_ALLOWANCE_SECONDS)
                complete = board_steps_completed(line for _, line in lines)
                selftest["outcome"] = "passed" if not code else "failed" if complete else "incomplete"
                reports = [match[1] for _, line in lines if (match := REPORT_LINE.match(line))]
                selftest["report"] = reports[-1] if reports else str(log_path.relative_to(output))
            except (OSError, RuntimeError) as error:
                log.write(str(error) + "\n")
                selftest["outcome"] = "incomplete"
        selftest["seconds"] = (clock.now() - begin).total_seconds()
        save()

    save()
    # Beside the output, not in it: a tree left by a failed cleanup must not travel back with a remote lane's folder.
    directory = tempfile.mkdtemp(prefix="nightly-", dir=output.parent)
    worktree = Path(directory) / "tree"
    try:
        run_selftest()
        for index, step in enumerate(steps):
            if not stop_reason and gone():
                stop_reason = "unplugged"
            # A step that would end past the deadline is left to the next night.
            if not stop_reason and deadline and clock.now() + timedelta(seconds=lane_pace(results, previous)) > deadline:
                stop_reason = "deadline"
            outcome = {"capture_failures": "not_run_stopped", "unplugged": "not_run_unplugged", "busy": "not_run_busy",
                       "deadline": "not_run_deadline"}
            result = StepResult(step, outcome.get(stop_reason, "not_run"))
            results.append(result)
            if stop_reason:
                save()
                continue
            current = result
            def run_step(command, log, timeout, **options):
                response = runner(command, log, timeout, **options)
                result.wait_seconds += sum(float(line.removeprefix(autana_config.HEAVY_WAIT_PREFIX))
                                           for _, line in response[1] if line.startswith(autana_config.HEAVY_WAIT_PREFIX))
                return response

            begin = clock.now()
            result.outcome = BUILD_FAILED
            code = None
            with (output / f"{index:0{STEP_INDEX_DIGITS}}-{step.commit[:REPORT_SHA_DIGITS]}-build.log").open("w", encoding="utf-8") as log:
                try:
                    if not worktree.exists():
                        git(args.repo, "worktree", "add", "--detach", str(worktree), step.commit)
                        # Captures land with the lane's output, on whichever machine runs it.
                        (worktree / autana_config.CONFIG_NAME).write_text(
                            f"records = '{(output / 'device').as_posix()}'\n", encoding="utf-8")
                    git(worktree, "checkout", "--detach", step.commit)
                    git(worktree, "submodule", "update", "--init", "--recursive")
                    code, _, _ = run_step(autana_command("--project", str(worktree), "build", VARIANT,
                                                      *BUILD_FLAGS), log, BUILD_TIMEOUT_SECONDS)
                    if code == autana_config.EXIT_BUSY:
                        stop_reason = "busy"
                        result.outcome = "not_run_busy"
                    if code:
                        raise RuntimeError(f"build exited {code}")
                    build = latest_build(worktree)
                    result.build_id = (build / "build_id.txt").read_text().strip()
                    result.image_hash = image_hash(build)
                except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
                    log.write(str(error) + "\n")
            result.build_seconds = max(0, (clock.now() - begin).total_seconds() - result.wait_seconds)
            if result.image_hash:
                if step.role != "anchor" and result.image_hash == previous_hash:
                    result.outcome = "skipped_same_image"
                else:
                    measure = clock.now()
                    result.outcome = "capture_failed"
                    try:
                        capture_args = SimpleNamespace(project=worktree, out=output / f"{index:0{STEP_INDEX_DIGITS}}-capture",
                                                       suite=step_suites(worktree, args.suite),
                                                       runs=1,
                                                       drop_refused_tables=True,
                                                       timeout=CAPTURE_TIMEOUT_SECONDS,
                                                       wait=NIGHT_STEP_HANG_SECONDS)
                        record = run_flash(capture_args, seed=LAYOUT_SEED, runner=run_step)
                        actual = require_same_board({"previous": machine, "capture": record["board"]}
                                                    if machine else {"capture": record["board"]})
                        if not actual or normalise_board(args.board) not in (normalise_board(actual), short_id(actual)):
                            raise ValueError("capture does not identify the requested board")
                        if record["build_id"] != result.build_id:
                            raise ValueError(f"flashed build {record['build_id']} differs from hashed build {result.build_id}")
                        machine = actual
                        rows = {}
                        for suite, entry in record["suites"].items():
                            for run in entry["runs"]:
                                if not run["rows"]:
                                    raise ValueError(f"{suite}: no timings for {entry['tests']}")
                                for row, value in run["rows"].items():
                                    rows.setdefault(suite + "/" + row, []).append(value)
                        result.refused = record.get("refused") or None
                        if not rows and not result.refused:
                            raise ValueError("capture has no timing rows")
                        # The board answered either way, so this is no capture failure.
                        failures = 0
                        result.outcome = "tables_refused"
                        if rows:
                            result.report = f"{index:0{STEP_INDEX_DIGITS}}-{step.commit[:REPORT_SHA_DIGITS]}.json"
                            write_json(manifest.parent / result.report,
                                       lnt_report(machine, board, step.commit, step.pr, step.role, night,
                                                  record["build_id"], result.image_hash, measure.isoformat(),
                                                  clock.now().isoformat(), rows))
                            result.outcome = "measured"
                            if step.position >= positions.get(last_measured, 0):
                                previous_hash, last_measured = result.image_hash, step.commit
                    except (OSError, RuntimeError, ValueError) as error:
                        (output / f"{index:0{STEP_INDEX_DIGITS}}-error.log").write_text(str(error), encoding="utf-8")
                        if gone():
                            stop_reason = "unplugged"
                            result.outcome = "not_run_unplugged"
                        else:
                            failures += 1
                            if failures >= CAPTURE_FAILURE_LIMIT:
                                stop_reason = "capture_failures"
                    result.measure_seconds = (clock.now() - measure).total_seconds()
            if result.outcome in ATTEMPTED:
                if step.position >= positions.get(last_attempted, 0):
                    last_attempted = step.commit
            current = None
            save()
    except KeyboardInterrupt:
        stop_reason = "interrupted"
        if current and current.outcome in FAILED_STEPS:
            # A step stopped part way settles nothing: the next night owes it again.
            current.outcome = "not_run_interrupted"
        raise
    finally:
        errors = []
        try:
            records = worktree / ".records/device"
            if records.exists():
                shutil.copytree(records, output / "device", dirs_exist_ok=True)
        except OSError as error:
            errors.append(str(error))
        try:
            if worktree.exists():
                git(args.repo, "worktree", "remove", "--force", "--force", str(worktree))
        except (OSError, subprocess.CalledProcessError) as error:
            errors.append(str(error) + ": " + str(getattr(error, "output", None) or getattr(error, "stderr", "")))
            try:
                remove_output(worktree)
            except OSError as error:
                errors.append(str(error))
        try:
            remove_output(directory)
        except OSError as error:
            errors.append(str(error))
        try:
            if steps:
                git(args.repo, "worktree", "prune")
        except (OSError, subprocess.CalledProcessError) as error:
            errors.append(str(error))
        cleanup = "failed: " + "; ".join(errors) if errors else "passed"
        try:
            if errors:
                (output / "cleanup.log").write_text(cleanup + "\n", encoding="utf-8")
        except OSError as error:
            cleanup += "; cleanup log: " + str(error)
        finally:
            ended = clock.now().isoformat()
            save()
    return results


def local_boards(autana=None):
    """This machine's plugged boards, as `autana devices --json` lists them."""
    listing = subprocess.check_output(autana_command("devices", "--json", override=autana), text=True)
    return [board for board in json.loads(listing)["boards"] if board["port"]]


def plugged_boards(autana=None):
    """Short ids of the boards on this machine's USB, in `autana devices` order."""
    return [short_id(board["board"]) for board in local_boards(autana)]


def remote_command():
    command = shlex.split(os.environ.get(REMOTE_LANE_ENV, ""))
    if command:
        # Windows looks in System32 before PATH, where a bare `bash` is WSL's.
        command[0] = shutil.which(command[0]) or command[0]
    return command


def remote_boards():
    """The other machines' plugged boards (short id, host, name and their lock state) and the hosts that did
    not answer."""
    if not remote_command():
        return [], []
    try:
        listing = json.loads(subprocess.check_output([*remote_command(), "boards"], text=True))
        boards = [dict(board, board=short_id(board["board"]), name=board.get("name") or board["host"])
                  for board in listing["boards"] if board["port"]]
        unreachable = list(listing.get("unreachable", []))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        boards, unreachable = [], [REMOTE_LANE_ENV]
        print(f"remote boards: {error}", file=sys.stderr)
    return boards, unreachable


def report_unreachable(unreachable, before=()):
    """Warn of hosts that stopped answering since `before`, and note those that answer again."""
    # An unreachable host costs its lanes, not the night; the summary says which.
    if lost := [host for host in unreachable if host not in before]:
        print("::warning::remote boards not listed from " + ", ".join(lost), file=sys.stderr)
    if back := [host for host in before if host not in unreachable]:
        print("::notice::remote boards listed again from " + ", ".join(back), file=sys.stderr)


def board_listing():
    """Every board the night can reach, this machine's first, and the hosts that did not answer."""
    local = local_boards()
    seen = {short_id(board["board"]) for board in local}
    remote, unreachable = remote_boards()
    return dict(boards=local + [board for board in remote if board["board"] not in seen], unreachable=unreachable)


def busy(board):
    """Why a listed board takes no new lane now, or None when its lock is free: a lane never queues behind
    a day job, and a host whose person is present refuses other machines' jobs."""
    if board.get("gated"):
        return board["gated"]
    if board.get("state") != "unlocked":
        return "held by " + ((board.get("holder") or {}).get("owner") or str(board.get("state")))
    if board.get("waiting"):
        return f"{len(board['waiting'])} job(s) queued for it"
    return None


def fleet_scan(taken, before=()):
    """Free boards on any host the night has no lane for (`taken` short ids), and the whole listing.
    Held, queued and gated boards are left for a later scan."""
    listing = board_listing()
    report_unreachable(listing["unreachable"], before)
    free = [dict(board, board=short_id(board["board"])) for board in listing["boards"]
            if short_id(board["board"]) not in taken and not busy(board)]
    return free, listing


def plan_lane(args, selection, board, start, queue, remote=None, share=None, joiner=False):
    """The lane for `board` started at `start`, dealt off the head of `queue`, and the queue it leaves; no lane
    when the board takes no self-test and fits no step before the deadline, or joins with nothing left to deal."""
    previous = read_last_night(args.data, board)
    deadline = selection.get("deadline")
    selftest = takes_selftest(selection, start, remote)
    capacity = lane_capacity(previous, start, deadline and datetime.fromisoformat(deadline), selftest)
    if capacity == 0 and not selftest:
        print(f"::notice::board {board} fits no step before the deadline {deadline}; it stays free", file=sys.stderr)
        return None, queue
    limits = [limit for limit in (capacity, selection.get("max_steps"), share) if limit is not None]
    steps, rest = deal(args.repo, selection["tip"], previous, queue, min(limits) if limits else None)
    if joiner and len(rest) == len(queue) and not selftest:
        print(f"::notice::board {board} joins with the night's queue dealt; it stays free", file=sys.stderr)
        return None, queue
    estimate = math.ceil(len(steps) * step_seconds(previous) + (SELFTEST_ALLOWANCE_SECONDS if selftest else 0))
    planned = dict(lane=str(len(selection["lanes"])), previous=previous, capacity=capacity,
                   selftest=selftest, steps=[asdict(step) for step in steps], estimate=estimate)
    return (dict(planned, host=remote["host"], host_name=remote["name"]) if remote else planned), rest


def run_night(args, clock=None, launch=None):
    clock, launch = clock or Clock(), launch or launch_process_tree
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    cutoff = datetime.fromisoformat(planned["cutoff"])
    deadline = planned.get("deadline") and datetime.fromisoformat(planned["deadline"])
    processes, skipped = [], set()
    # Failed: a lane's tests failed or its board could not run; down: only the latter.
    failed, down, interrupted = False, False, False
    # Lanes stopped by a guard: hung ones past LANE_HANG_FACTOR, late ones still running at the deadline.
    hung, late = set(), set()
    unreachable, seen = [], bool(planned["listed"])
    # Every step measures without the suites it predates, so a suite the tip lacks (renamed, dropped, mistyped)
    # would go unmeasured without a word: the night fails for it here, once, and its lanes still run.
    registered = registered_suites(args.repo, args.suite, planned["tip"])
    missing = [suite[0] for suite in args.suite if suite not in registered]
    if missing:
        print(f"::error::night: the tip {planned['tip'][:12]} does not register suite(s) {', '.join(missing)}",
              file=sys.stderr)
        failed = True

    def start(board, lane, lane_plan, wait=NIGHT_STEP_HANG_SECONDS):
        if lane.get("host"):
            return start_remote(board, lane, lane_plan, wait)
        command = autana_command("--board", board, "--wait", str(wait), "lock", "run",
                                 "--estimate", str(lane["estimate"]), "--", sys.executable,
                                 str(Path(__file__).resolve()), "run", "--plan", str(lane_plan.resolve()),
                                 "--repo", str(args.repo.resolve()), "--data", str(args.data.resolve()),
                                 "--out", str(args.out.resolve() / board), "--board", board, "--lane", lane["lane"])
        for suite in args.suite:
            command.extend(["--suite", *suite])
        env = dict(os.environ)
        env.pop("BOARD_CI_LOG", None)
        if lane.get("selftest"):
            shell = shutil.which("bash")
            if not shell:
                raise OSError("bash is required for the self-test")
            env["BOARD_CI_LOG"] = str(args.out.resolve() / f"{board}-selftest.log")
            if cygpath := shutil.which("cygpath"):
                shell = subprocess.check_output([cygpath, "-w", shell], text=True).strip()
                env["BOARD_CI_LOG"] = subprocess.check_output(
                    [cygpath, "-u", env["BOARD_CI_LOG"]], text=True).strip()
            command.extend(["--selftest", shell, str(args.repo.resolve() / "scripts/ci/board-steps.sh")])
        process = launch(command, cwd=args.repo, env=env)
        processes.append((process, clock.now(), lane["estimate"], board))

    def start_remote(board, lane, lane_plan, wait):
        # The lane's folder travels: its plan in, its data and captures back.
        folder = args.out.resolve() / board
        write_json(folder / "lane.json", dict(json.loads(lane_plan.read_text(encoding="utf-8")), lanes={board: lane}))
        script = args.repo.resolve() / Path(__file__).resolve().relative_to(REPO)
        command = [*remote_command(), "run", lane["host"], board, str(folder), str(wait), "--",
                   str(script), "run",
                   "--plan", str(folder / "lane.json"), "--repo", str(args.repo.resolve()),
                   "--data", str(folder / "data"), "--out", str(folder), "--board", board, "--lane", lane["lane"]]
        for suite in args.suite:
            command.extend(["--suite", *suite])
        env = dict(os.environ)
        env.pop("BOARD_CI_LOG", None)
        process = launch(command, cwd=args.repo, env=env)
        processes.append((process, clock.now(), lane["estimate"], board))

    def stop(lanes, grace):
        """Stops each (process, board) lane. Remote lanes are all asked first, so their hosts restore the boards
        and the folders come back within one shared `grace`; what is still running then is stopped here."""
        asked = []
        for process, board in lanes:
            host = planned["lanes"].get(board, {}).get("host")
            if not host:
                continue
            try:
                subprocess.run([*remote_command(), "stop", host, board], timeout=RESCAN_SECONDS,
                               stdin=subprocess.DEVNULL)
                asked.append(process)
            except (OSError, subprocess.SubprocessError) as error:
                print(f"lane {board}: remote stop: {error}", file=sys.stderr)
        until = clock.now() + timedelta(seconds=grace)
        for process, _ in lanes:
            try:
                if process in asked:
                    process.wait(timeout=max(0, (until - clock.now()).total_seconds()))
                    continue
            except subprocess.TimeoutExpired:
                pass
            stop_process_tree(process)

    previous_handler = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        # Remote lanes ship this checkout, so they start before a local self-test can build in it.
        for board in sorted(planned["lanes"], key=lambda board: not planned["lanes"][board].get("host")):
            try:
                start(board, planned["lanes"][board], args.plan)
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                print(f"lane {board}: {error}", file=sys.stderr)
                failed = down = True
                skipped.add(board)
        # Before the cut-off the night watches the fleet even with no lane running; after it, only its lanes.
        while (clock.now() < cutoff
               or any(id(process) not in hung and board not in late and process.poll() is None
                      for process, _, _, board in processes)):
            clock.sleep(RESCAN_SECONDS)
            stopping = []
            for process, started, estimate, board in processes:
                if id(process) in hung or board in late or process.poll() is not None:
                    continue
                if (clock.now() - started).total_seconds() >= LANE_HANG_FACTOR * max(estimate, FIRST_STEP_SECONDS):
                    print(f"LANE_HANG_FACTOR expired for board {board}", file=sys.stderr)
                    hung.add(id(process))
                    failed = down = True
                elif deadline and clock.now() >= deadline:
                    # The board is the day's from the deadline: a lane whose step overran its pace is cut there.
                    print(f"::warning::lane {board} still running at the deadline {deadline.isoformat()}; stopped",
                          file=sys.stderr)
                    late.add(board)
                    failed = True
                else:
                    continue
                stopping.append((process, board))
            if stopping:
                stop(stopping, REMOTE_STOP_SECONDS)
            if clock.now() >= cutoff:
                continue
            try:
                free, listing = fleet_scan({*planned["lanes"], *skipped}, unreachable)
                unreachable, seen = listing["unreachable"], seen or bool(listing["boards"])
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                # Like a host that does not answer: asked again next minute.
                print(f"::warning::devices: {error}", file=sys.stderr)
                free = []
            for row in free:
                board = row["board"]
                try:
                    queue = [Step(**step) for step in planned.get("queue", [])]
                    lane, rest = plan_lane(args, planned, board, clock.now(), queue,
                                           row if row.get("host") else None, joiner=True)
                    if lane is None:
                        # Its room only shrinks as the night goes on, and the queue only empties.
                        skipped.add(board)
                        continue
                    # A slow scan or plan can reach the cut-off; a board taken after the scan is queued on
                    # no later than it.
                    left = (cutoff - clock.now()).total_seconds()
                    if left <= 0:
                        break
                    lane_plan = args.out / board / "lane.json"
                    write_json(lane_plan, dict(planned, lanes={board: lane}))
                    start(board, lane, lane_plan, math.ceil(left))
                    planned["lanes"][board] = lane
                    planned["queue"] = [asdict(step) for step in rest]
                    write_json(args.plan, planned)
                    record_night(args.data, planned)
                except (OSError, ValueError, subprocess.CalledProcessError) as error:
                    print(f"lane {board}: {error}", file=sys.stderr)
                    failed = down = True
                    skipped.add(board)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        try:
            pending = [process for process, *_ in processes]
            while pending:
                try:
                    if interrupted:
                        # A cancelled job has seconds: the remote board is freed, its data may not return.
                        stop([(process, board) for process, _, _, board in processes
                              if process in pending and process.poll() is None], 0)
                    if pending[0].wait():
                        failed = True
                    close_process_tree(pending.pop(0))
                except KeyboardInterrupt:
                    interrupted = True
            for board, lane in planned["lanes"].items():
                returned = args.out.resolve() / board / "data" / "scoped"
                if lane.get("host") and returned.is_dir():
                    shutil.copytree(returned, args.data / "scoped", dirs_exist_ok=True)
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
    if interrupted:
        raise KeyboardInterrupt
    # Busy boards are working, not down: only a night that never listed a board fails for it.
    if not planned["lanes"] and seen:
        print("::warning::night: no listed board was free before its cut-off", file=sys.stderr)
    elif not planned["lanes"]:
        print("night: no board is plugged in", file=sys.stderr)
        failed = down = True
    verdict, manifests = NIGHT_SKIPPED, {}
    key = datetime.fromisoformat(planned["started"]).strftime(MARKER_KEY_FORMAT)
    for board in planned["lanes"]:
        manifest = manifests[board] = read_night(args.data, board, key)
        if board in late and manifest:
            # A supervisor cut can leave the last saved step without a lane end.
            manifest = dict(manifest, stop_reason="deadline", ended=manifest.get("ended") or deadline.isoformat())
        ran = night_ran(manifest)
        if ran is False:
            down = True
        elif ran:
            verdict = True
        elif verdict == NIGHT_SKIPPED and any(step["outcome"] == BUILD_FAILED for step in manifest.get("steps", [])):
            verdict = BUILD_FAILED
    outputs = {"boards_ran": False if down else verdict}
    if planned.get("selftest"):
        outputs["selftest"] = selftest_verdict(planned, manifests)
        if outputs["selftest"] != SELFTEST_RAN:
            print(f"::warning::{outputs['selftest']}", file=sys.stderr)
            summarize(outputs["selftest"])
    output(outputs)
    return int(failed)


def plan(args, clock=None, request=None):
    clock = clock or Clock()
    marker = datetime.fromisoformat(args.marker)
    if gpu_on_host(clock):
        if not wait_idle(lambda: gpu_pending(QUIET_HOST_WORKFLOWS, request=request), clock, idle_polls=2,
                         # Past the cutoff (a daytime override) one more poll still tells idle from pending.
                         until=max(night_cutoff(marker), clock.now() + timedelta(seconds=QUEUE_POLL_SECONDS))):
            print(f"::warning::{GPU_STILL_PENDING}", file=sys.stderr)
            summarize(GPU_STILL_PENDING)
    else:
        print(GPU_NOT_ON_HOST, file=sys.stderr)
        summarize(GPU_NOT_ON_HOST)
    now = clock.now()
    discovered = not args.boards
    # A discovered night takes boards as they free until BOARD_LAST_START; named boards are the whole night.
    cutoff = night_cutoff(marker) if discovered else now
    later = "waits for the rescan" if cutoff > now else "sits this night out"
    listing = board_listing()
    listing, unreachable = listing["boards"], listing["unreachable"]
    report_unreachable(unreachable)
    remote = {board["board"]: board for board in listing if board.get("host")}
    # Only free boards plan, named or not: a lane never queues behind a day job.
    waiting = {short_id(board["board"]): board for board in listing if busy(board)}
    for name, board in waiting.items():
        print(f"::notice::board {name} on {board.get('name', 'this machine')} {later}: {busy(board)}",
              file=sys.stderr)
    # GPU night work can hold a night's plan past its cut-off; an override marked after it is not late.
    late = discovered and marker < cutoff <= now
    if discovered:
        args.boards = [] if late else [short_id(board["board"]) for board in listing]
    args.boards = [board for board in args.boards if short_id(board) not in waiting]
    if late:
        print(f"::notice::plan: held past the last lane start ({cutoff.isoformat()}); the night runs no lane",
              file=sys.stderr)
    elif not args.boards:
        print(f"::notice::plan: no free board; the night {later}", file=sys.stderr)
    # A run marked after the deadline is a daytime override, which no deadline sizes.
    deadline = night_end(marker) if marker <= night_end(marker) else None
    tip = git(args.repo, "rev-parse", args.tip + "^{commit}")
    planned = dict(tip=tip, night=marker.date().isoformat(), started=now.isoformat(),
                   marker=args.marker, cutoff=cutoff.isoformat(), deadline=deadline and deadline.isoformat(),
                   listed=[short_id(board["board"]) for board in listing],
                   # Named boards are a person's run, which owes no self-test.
                   selftest=discovered, lanes={}, from_sha=args.from_sha, max_steps=args.max_steps)
    lanes = planned["lanes"]
    queue = night_queue(args.repo, tip, args.data, args.from_sha)
    for index, board in enumerate(args.boards):
        board = short_id(board)
        # Unsized, the queue splits into even runs; sized, each board takes what it fits.
        share = None if deadline else math.ceil(len(queue) / (len(args.boards) - index))
        lane, queue = plan_lane(args, planned, board, now, queue, remote.get(board), share)
        if lane:
            lanes[board] = lane
    planned["queue"] = [asdict(step) for step in queue]
    # The next night owes what this one does not settle.
    record_night(args.data, planned)
    write_json(Path(args.out), planned)
    # For the workflow's later steps, which run one lane per board.
    print("SCOPED_BOARDS=" + " ".join(lanes))


def timeline(args):
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    marker = datetime.fromisoformat(planned["marker"])
    key = marker.strftime(MARKER_KEY_FORMAT)
    steps = []
    for path in sorted((heavy_root() / "night-steps" / key).glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        steps.append(dict(name="gpu " + record["workflow"], started=record["started"],
                          ended=record["ended"], outcome="failed" if record["exit"] else "passed"))
    lane_key = datetime.fromisoformat(planned["started"]).strftime(MARKER_KEY_FORMAT)
    lanes = []
    for board in planned["lanes"]:
        record = read_night(args.data, board, lane_key)
        if record is None:
            lanes.append(f"{board}: no night manifest\n\n")
            continue
        failures = lane_failures(record, planned.get("deadline"))
        steps.append(dict(name="board " + board, started=record["started"], ended=record["ended"],
                          outcome="failed" if failures else "passed" if record["ended"] else "running"))
        counts = Counter(step["outcome"] for step in record["steps"])
        lanes.append(f"{board}: " + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
                     + f"\n\nSelf-test {board}: {record['selftest']['outcome']}; report: {record['selftest']['report']}\n\n"
                     + (f"### Lane {board} failed\n\n" + "".join(f"- {line}\n" for line in failures) + "\n"
                        if failures else ""))
    ended = [datetime.fromisoformat(step["ended"]) for step in steps if step["ended"]]
    free_at = max(ended, default=marker)
    write_json(args.data / "scoped" / "timeline" / (key + ".json"),
               dict(marker=planned["marker"], steps=steps, free_at=free_at.isoformat()))
    if args.summary:
        spans = [step["name"] + " " + datetime.fromisoformat(step["started"]).astimezone().strftime("%H:%M")
                 + "–" + (datetime.fromisoformat(step["ended"]).astimezone().strftime("%H:%M")
                          if step["ended"] else "running") for step in steps]
        hours, remainder = divmod(free_at - marker, timedelta(hours=1))
        minutes = remainder // timedelta(minutes=1)
        line = (f"Night {marker:%Y-%m-%d}: marker {marker:%H:%M}, " + ", ".join(spans)
                + f", host free {free_at.astimezone():%H:%M} ({hours}h {minutes:02d}min after the marker)\n")
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write("".join(lanes) + line)


def steps_count(value):
    """A --max-steps value: a nonnegative whole number."""
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("--max-steps must be nonnegative")
    return count


def lane_of(plan, board):
    return plan["lanes"][short_id(board)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("boards", help="every board the night can reach, as `autana devices --json` lists them")
    timing = commands.add_parser("timeline")
    timing.add_argument("--plan", type=Path, required=True)
    timing.add_argument("--data", type=Path, required=True)
    timing.add_argument("--summary", type=Path)
    planning = commands.add_parser("plan")
    planning.add_argument("--boards", nargs="+", help="default: every board `autana devices` lists as plugged in")
    planning.add_argument("--tip", default="origin/main")
    planning.add_argument("--marker", required=True)
    night = commands.add_parser("night")
    night.add_argument("--plan", type=Path, required=True)
    night.add_argument("--suite", nargs=3, action="append", default=[])
    running = commands.add_parser("run")
    running.add_argument("--plan", type=Path, required=True)
    running.add_argument("--board", required=True)
    running.add_argument("--lane", required=True)
    running.add_argument("--suite", nargs=3, action="append", default=[])
    running.add_argument("--selftest", nargs=argparse.REMAINDER)
    for command in (planning, running, night):
        command.add_argument("--repo", type=Path, default=REPO)
        command.add_argument("--data", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
    for command in (planning, running):
        command.add_argument("--from", dest="from_sha")
        command.add_argument("--max-steps", type=steps_count)
    args = parser.parse_args()
    os.environ[autana_config.BUILD_PRIORITY_ENV] = autana_config.BUILD_PRIORITY_BELOW_NORMAL
    if args.command == "boards":
        listing = board_listing()
        report_unreachable(listing["unreachable"])
        print(json.dumps(listing))
        return 0
    if args.command == "timeline":
        timeline(args)
        return 0
    if args.command == "plan":
        plan(args)
        return 0
    if not args.suite:
        parser.error(f"{args.command} requires at least one --suite")
    if args.command == "night":
        return run_night(args)
    if not os.environ.get("_AUTANA_DEVICE_LOCK_TOKEN"):
        parser.error("run requires an enclosing autana lock run hold")
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    lane = lane_of(planned, args.board)
    if lane["lane"] != args.lane:
        parser.error("lane differs from the shared plan")
    args.previous = lane["previous"]
    args.night, args.started, args.tip = (planned[key] for key in ("night", "started", "tip"))
    args.deadline = planned.get("deadline")
    steps = [Step(**step) for step in lane["steps"]]
    if args.from_sha is not None or args.max_steps is not None:
        steps = rerange(args.repo, planned["tip"], steps, args.from_sha, args.max_steps)
    # A stop (Ctrl-Break on Windows, TERM elsewhere) unwinds, so the manifest and cleanup still save.
    install_console_interrupt_handler()
    with terminate_unwinds():
        results = run_chain(steps, args)
    manifest = read_last_night(args.data, short_id(args.board))
    failures = lane_failures(manifest, planned.get("deadline"))
    for line in failures:
        print(f"::error::lane {short_id(args.board)}: {line}", file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())

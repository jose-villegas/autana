"""Keeps perf tests off the installed autana.

Importing this refuses a PATH lookup of `autana` in this process, and the run
exits non-zero if one was attempted, even where the code under test swallowed
the refusal. The lookup alone is a fault: it walks every PATH folder, network
mounts included. A test hands the code under test FAKE_AUTANA, whose absolute
interpreter needs no PATH walk.

A child process is not guarded here: guard_path() writes a recording stand-in,
and with_path() starts the child with it first on PATH.
"""
import atexit
import os
from pathlib import Path
import shlex
import shutil
import sys

COMMAND = "autana"
FAKE_AUTANA = shlex.join([Path(sys.executable).as_posix(),
                          (Path(__file__).resolve().parent / "fixtures/job_autana.py").as_posix()])
STAND_IN_LOG = "installed_autana.log"
STAND_IN_EXIT = 97


class InstalledAutanaTouched(BaseException):
    """A test looked up the installed autana. Not a RuntimeError or OSError,
    which the measuring loops catch and count as a failed capture."""


violations = []
real_which = shutil.which


def which(command, *arguments, **options):
    name = os.fspath(command)
    if not os.path.dirname(name) and Path(name).stem == COMMAND:
        violations.append(name)
        raise InstalledAutanaTouched(f"a test looked up {name} on PATH; hand the code under test FAKE_AUTANA")
    return real_which(command, *arguments, **options)


def guard_path(folder):
    """Writes the stand-in a child finds before any installed autana; it
    records its arguments in STAND_IN_LOG under $PERF_JOB_TEST_ROOT and fails."""
    folder = Path(folder)
    script = folder / COMMAND
    script.write_text("#!/bin/sh\n"
                      f"printf '%s\\n' \"$*\" >> \"$PERF_JOB_TEST_ROOT/{STAND_IN_LOG}\"\n"
                      f"exit {STAND_IN_EXIT}\n", newline="\n")
    script.chmod(0o755)
    (folder / (COMMAND + ".cmd")).write_text(f"@echo %*>>\"%PERF_JOB_TEST_ROOT%\\{STAND_IN_LOG}\"\n"
                                             f"@exit /b {STAND_IN_EXIT}\n", newline="\r\n")


def with_path(folder, command):
    """`command` run with `folder` first on PATH. Set inside a shell, since Git
    for Windows' sh puts its own folders before the PATH it was started with."""
    return ["sh", "-c", 'PATH="$(cd "$1" && pwd):$PATH"; export PATH; shift; exec "$@"', "with-path",
            Path(folder).as_posix(), *command]


def stand_in_calls(root):
    """The calls that reached the stand-in, one argument line each."""
    log = Path(root) / STAND_IN_LOG
    return log.read_text().splitlines() if log.exists() else []


def finish():
    if violations:
        sys.stderr.write("FAIL: the test run looked up the installed autana\n")
        sys.stderr.flush()
        os._exit(1)


shutil.which = which
atexit.register(finish)

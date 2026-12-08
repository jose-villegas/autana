"""Runs `python -m unittest` with its arguments, letting Windows Error Reporting see a native crash.

A process started from Git Bash inherits the msys runtime's error mode, which includes SEM_NOGPFAULTERRORBOX: a
crash then skips Windows Error Reporting, so it leaves no crash record and no LocalDumps minidump. This clears that
bit; anywhere else it only runs unittest. Imports resolve as under `-m`: from the working directory, not this
script's folder."""

import ctypes
import os
import runpy
import sys

SEM_NOGPFAULTERRORBOX = 0x2

if sys.platform == "win32":
    kernel32 = ctypes.windll.kernel32
    kernel32.SetErrorMode(kernel32.GetErrorMode() & ~SEM_NOGPFAULTERRORBOX)
sys.path[0] = os.getcwd()
sys.argv[0] = "python -m unittest"
runpy.run_module("unittest", run_name="__main__", alter_sys=True)

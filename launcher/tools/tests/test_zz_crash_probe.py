"""Crashes the test process at exit on Windows, to show the shard's crash dump and crash record."""

import atexit
import ctypes
import sys
import unittest


class CrashProbe(unittest.TestCase):
    def test_the_process_crashes_at_exit_on_windows(self):
        if sys.platform == "win32":
            atexit.register(ctypes.string_at, 0)


if __name__ == "__main__":
    unittest.main()

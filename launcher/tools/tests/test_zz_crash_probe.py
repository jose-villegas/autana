"""Crashes the test process at exit on Windows, to show the shard's crash dump and crash record."""

import atexit
import ctypes
import sys
import unittest


def read_null():
    """An unguarded read of address 0: ctypes.string_at would raise OSError instead of crashing."""
    return ctypes.c_int.from_address(0).value


class CrashProbe(unittest.TestCase):
    def test_the_process_crashes_at_exit_on_windows(self):
        if sys.platform == "win32":
            atexit.register(read_null)


if __name__ == "__main__":
    unittest.main()

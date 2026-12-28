"""Content checks for the command-line bake tool cache."""

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from bake import bake, tool_cache  # noqa: E402


class ToolCacheTests(unittest.TestCase):
    def test_code_shadow_header_and_index_each_expire_the_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            tools = root / "launcher/tools"
            tools.mkdir(parents=True)
            source = tools / "stage.py"
            source.write_bytes(b"import math")
            (root / ".gitmodules").touch()
            index = ["160000 commit 0\tlib"]
            compute = mock.Mock(side_effect=lambda stage: bake.digest([stage, compute.call_count]))

            def run():
                cache = tool_cache.ToolCache(root, root / "cache", index)
                return cache.lookup("mesh", compute)

            first = run()
            self.assertEqual(run(), first)
            compute.assert_called_once_with("mesh")
            for path, data in [(source, b"import time"), (tools / "time.py", b""),
                               (tools / "requirements.txt", b"pin==1"), (tools / "version.h", b"#define V 2")]:
                stamp = source.stat().st_mtime_ns
                path.write_bytes(data)
                os.utime(path, ns=(stamp, stamp))
                changed = run()
                self.assertNotEqual(changed, first, path)
                first = changed
            index[0] = "160000 other 0\tlib"
            self.assertNotEqual(run(), first)

    def test_damaged_record_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / ".gitmodules").touch()
            cache = root / "cache"
            stored = bake.digest("good")
            tool_cache.ToolCache(root, cache, []).lookup("sound", lambda _: stored)
            record, = cache.rglob("*.json")
            record.write_bytes(record.read_bytes().replace(stored.encode(), bake.digest("bad").encode()))
            self.assertEqual(tool_cache.ToolCache(root, cache, []).lookup("sound", lambda _: stored), stored)

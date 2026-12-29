"""Full scans reject missing inputs, even with unrelated tracked files."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

import gate_tree

GATES = Path(__file__).resolve().parents[1]


class EmptyScanTests(unittest.TestCase):
    def assert_empty(self, root, command):
        script, *args = command.split()
        result = subprocess.run([sys.executable, str(GATES / (script + ".py")), *args],
                                cwd=root, env=dict(os.environ, IDF_PATH=str(root)), capture_output=True, text=True)
        self.assertIn("nothing to check", result.stderr, result.stdout + result.stderr)
        self.assertNotEqual(result.returncode, 0)

    def test_full_scans(self):
        with gate_tree.temporary_tree([("notes.txt", "unrelated")]) as root:
            gate_tree.commit(root, ".")
            (root / "scripts/autana/tests").mkdir(parents=True)
            for command in (
                "check_autana_source .", "check_comment_layers", "check_comment_length",
                "check_comment_symbols", "check_device_access", "check_file_headers",
                "find_narrative_comments --tombstones", "check_skip_facts .", "check_workflows",
                "check_suite_guards --launcher .", "check_magic_numbers --report",
                "check_style_audit --rule INCLUDE-DIRECTION", "check_style_audit",
            ):
                with self.subTest(command=command):
                    self.assert_empty(root, command)

    def test_discovery_after_filtering(self):
        for command, path, text in (
            ("check_style_audit --rule MODEL-NAMED-TOOL", "scripts/tool.py", "pass"),
            ("check_style_audit --rule MODEL-NAMED-TOOL", "demo/model.obj", "model"),
            ("check_suite_guards --launcher .", "main/suite_stub.c", "// SUITE_REGISTER(run_stub);"),
            ("check_comment_layers", "launcher/main/apps/demo/app_demo.c", "int demo;"),
            ("check_skip_facts .", "sand.c", "int x;"),
        ):
            with self.subTest(command=command, path=path), gate_tree.temporary_tree([(path, text)]) as root:
                gate_tree.commit(root, ".")
                self.assert_empty(root, command)

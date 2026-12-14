"""Every help screen autana prints fits 80 columns, and every command the
CLI dispatches is listed under a group. The screens and the commands come
from the CLI itself: its dispatch table, its help topics and its renamed
spellings."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "device" / "tests"))
import isolation  # noqa: E402,F401  (first: keeps the suite out of real records)
import contextlib
import io
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autana  # noqa: E402

WIDTH = 80


def run_main(argv):
    """(exit code, stdout, stderr) of `autana <argv>`."""
    out, err = io.StringIO(), io.StringIO()
    refuse = AssertionError("help ran a command")
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(sys, "argv", ["autana", *argv]), \
            mock.patch.object(autana, "forward", side_effect=refuse), \
            mock.patch.object(autana, "run_command", side_effect=refuse), \
            mock.patch.object(autana, "console", side_effect=refuse):
        try:
            autana.main()
            code = 0
        except SystemExit as stop:
            code = stop.code
        except AssertionError as ran:
            code = str(ran)
    return code, out.getvalue(), err.getvalue()


def help_screens():
    """(how it was asked, text) for every help screen, one-shot and in the
    console."""
    screens = []
    for argv in (["help"], ["--help"], ["-h"]):
        screens.append(argv)
    for topic in autana.HELP_TOPICS:
        screens.append(["help", topic])
    for name in autana.COMMANDS:
        screens.append([name, "--help"])
        screens.append([name, "-h"])
    found = []
    for argv in screens:
        code, out, err = run_main(argv)
        found.append((" ".join(argv), code, out + err))
    for topic in [None, *autana.HELP_TOPICS]:
        found.append((f"console: help {topic or ''}".rstrip(), 0,
                      autana.help_text([topic] if topic else [], prefix="")))
    return found


def listed_names(text):
    """The command each entry line of a help screen names: `  name  brief`
    in the bare listing, `  autana name ...` in a group's own help."""
    names = set()
    for line in text.splitlines():
        if line.startswith("  ") and not line.startswith("   "):
            words = line.split()
            names.add(words[1] if words[0] == "autana" and len(words) > 1 else words[0])
    return names


class HelpLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.screens = help_screens()

    def test_every_help_screen_exits_zero(self):
        for asked, code, text in self.screens:
            with self.subTest(asked=asked):
                self.assertIn(code, (0, None), text)
                self.assertTrue(text.strip(), asked)

    def test_every_help_line_fits_80_columns(self):
        long_lines = [f"{asked}: {len(line)}: {line}"
                      for asked, _, text in self.screens
                      for line in text.splitlines() if len(line) > WIDTH]
        self.assertEqual(long_lines, [], "\n" + "\n".join(long_lines))

    def test_every_dispatched_command_is_listed_under_a_group(self):
        _, _, bare = next(screen for screen in self.screens if screen[0] == "help")
        listed = listed_names(bare)
        for key in autana.HIDDEN_GROUPS:
            listed |= listed_names(autana.help_text([key]))
        for name in autana.COMMANDS:
            with self.subTest(command=name):
                renamed = autana.RENAMED_VERBS.get(name)
                self.assertIn(renamed[0].split()[0] if renamed else name, listed)

    def test_the_bare_help_gives_each_command_one_line(self):
        bare = autana.help_text([])
        for key, _, commands in autana.COMMAND_GROUPS:
            if key in autana.HIDDEN_GROUPS:
                continue
            for command in commands:
                with self.subTest(command=command.name):
                    rows = [line for line in bare.splitlines()
                            if line.split()[:1] == [command.name]]
                    self.assertEqual(len(rows), 1, rows)
                    self.assertTrue(rows[0].endswith(command.brief), rows[0])

    def test_a_command_help_flag_prints_its_help_topic(self):
        for name in autana.COMMANDS:
            renamed = autana.RENAMED_VERBS.get(name)
            topic = renamed[0].split()[0] if renamed else name
            with self.subTest(command=name):
                self.assertEqual(run_main([name, "--help"])[1].rstrip(),
                                 autana.help_text([topic]).rstrip())


if __name__ == "__main__":
    unittest.main()

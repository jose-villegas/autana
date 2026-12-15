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
import re
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autana  # noqa: E402

WIDTH = 80
REPO = Path(__file__).resolve().parents[3]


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
    screens = [["help"], ["--help"], ["-h"]]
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


class Stop(Exception):
    """A handler reached its parser or the board, which ends the probe."""


def help_topic(name):
    renamed = autana.RENAMED_VERBS.get(name)
    return renamed[0].split()[0] if renamed else name


def own_parser(handler):
    """The argparse parser `handler` hands `--help` to, or None when it
    parses its arguments itself; the board and every child process are
    refused."""
    seen = []

    def capture(parser, *_args, **_kwargs):
        seen.append(parser)
        raise Stop

    with mock.patch("argparse.ArgumentParser.parse_args", capture), \
            mock.patch.object(autana, "send", side_effect=Stop), \
            mock.patch.object(autana, "forward", side_effect=Stop), \
            mock.patch.object(autana, "call_device", side_effect=Stop), \
            mock.patch.object(autana, "device_command", side_effect=Stop), \
            mock.patch.object(autana, "resolve_project", return_value=str(REPO)), \
            mock.patch("subprocess.run", side_effect=Stop), \
            mock.patch("subprocess.Popen", side_effect=Stop), \
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            handler(["--help"])
        except (Stop, SystemExit):
            pass
    return seen[0] if seen else None


def listed_names(text):
    """The command each entry of a help screen names: its first word, on a
    line one space in (deeper lines continue an entry)."""
    return {line.split()[0] for line in text.splitlines()
            if line.startswith(" ") and not line.startswith("  ")}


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

    def test_the_bare_help_gives_each_command_one_entry(self):
        bare = " ".join(autana.help_text([]).split())
        for key, _, commands in autana.COMMAND_GROUPS:
            if key in autana.HIDDEN_GROUPS:
                continue
            for command in commands:
                arguments, text = command.synopsis, command.brief
                with self.subTest(command=command.name):
                    entry = f"{command.name} {arguments}".rstrip()
                    self.assertEqual(bare.count(f" {entry} {text}"), 1)

    def test_a_help_flag_after_the_double_dash_belongs_to_the_command(self):
        self.assertEqual(run_main(["lock", "run", "--", "x", "-h"])[0], "help ran a command")
        self.assertEqual(run_main(["lock", "run", "-h", "--", "x"])[1].rstrip(),
                         autana.help_text(["lock"]))

    def test_a_console_line_asking_help_prints_its_topic(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                mock.patch("builtins.input", side_effect=["tune --help", EOFError]), \
                mock.patch.object(autana, "install_completion"), \
                mock.patch.object(autana, "run_command", side_effect=AssertionError("ran tune")), \
                mock.patch.object(autana, "forward", side_effect=AssertionError("sent to the board")):
            self.assertEqual(autana.console(), 0)
        self.assertIn(autana.help_text(["tune"], prefix=""), out.getvalue())

    def test_a_flag_an_overview_text_names_shows_in_its_entry(self):
        """A mode the overview mentions is reachable from the overview: each
        --flag its text names stands in the entry's arguments too."""
        for _, _, commands in autana.COMMAND_GROUPS:
            for command in commands:
                arguments, text = command.synopsis, command.brief
                with self.subTest(command=command.name):
                    for flag in re.findall(r"--[a-z][a-z-]*", text):
                        self.assertIn(flag, re.findall(r"--[a-z][a-z-]*", arguments))

    def test_a_command_with_its_own_parser_lists_every_option_in_its_help(self):
        """Each command's handler runs once with --help: one that hands its
        arguments to an argparse parser must list every option of it."""
        found = []
        for name, handler in autana.COMMANDS.items():
            if name == "console":
                continue
            parser = own_parser(handler)
            if parser is None:
                continue
            found.append(name)
            text = autana.help_text([help_topic(name)])
            with self.subTest(command=name):
                for action in parser._actions:
                    for option in action.option_strings:
                        if option not in ("-h", "--help"):
                            self.assertIn(f" {option}", text)
        self.assertIn("docs", found)

    def test_a_command_help_flag_prints_its_help_topic(self):
        for name in autana.COMMANDS:
            renamed = autana.RENAMED_VERBS.get(name)
            topic = renamed[0].split()[0] if renamed else name
            with self.subTest(command=name):
                self.assertEqual(run_main([name, "--help"])[1].rstrip(),
                                 autana.help_text([topic]).rstrip())


if __name__ == "__main__":
    unittest.main()

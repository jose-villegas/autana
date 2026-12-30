"""check_doc_measurements.py: what counts as a typed measurement, and which lines of a change are judged."""
import contextlib
import io
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import check_doc_measurements  # noqa: E402


def found(text):
    return [(number, what) for number, what, _ in check_doc_measurements.problems(text)]


class ProblemTests(unittest.TestCase):
    def test_measurements_estimates_and_boards_are_found(self):
        for line, what in (("| Bistro | 84.4 ms |", "a measured time"), ("shows 29.2 fps", "a measured time"),
                           ("takes about 15 ms", "an estimate"), ("a ~41 KB grid", "an estimate"),
                           ("**~17 ms**", "an estimate"), ("*est* 30-50 ms a frame", "an estimate"),
                           ("measured on A308", "a board's name"), ("on board 2124", "a board's name"),
                           ("serial 90:70:69:FE:A3:08", "a board's name")):
            with self.subTest(line=line):
                self.assertEqual(found(line), [(1, what)])

    def test_constants_layouts_and_code_are_not(self):
        for line in ("| `GRAVITY_MAX_DT_MS` | 100 ms |", "Header, 8 bytes at 0", "32 KiB, 32-byte lines", "at 60 fps",
                     "`--board A308` pins one", "a 65,536-entry table", "about 3 rows", "a scale of 1.5", "in 2026",
                     "[figure](https://example.org/about-1.5ms/A308)", "FACE", "1024", "U+0020-007F", "B978-0-12"):
            with self.subTest(line=line):
                self.assertEqual(found(line), [])

    def test_generated_blocks_and_fences_are_not_read_and_keep_the_line_numbers(self):
        text = ("<!-- generated: a check: python a.py -->\n| 84.4 ms |\n<!-- /generated: a -->\n"
                "```text\nlap 1.5 ms\n```\ntyped 2.5 ms\n")
        self.assertEqual(found(text), [(7, "a measured time")])


class ChangeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = pathlib.Path(scratch.name)
        (self.root / "docs").mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit("old", a="old 1.5 ms\nmoved 2.5 ms\nplain\n", b="text\n")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "core.hooksPath=", *args],
                       cwd=self.root, check=True, capture_output=True)

    def commit(self, message, **pages):
        for name, text in pages.items():
            (self.root / f"docs/{name}.md").write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_gate(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = check_doc_measurements.main(["--root", str(self.root), "--base", "main"])
        return code, said.getvalue()

    def test_only_an_added_line_fails(self):
        self.git("switch", "-q", "-c", "work")
        self.commit("moves a line to the other page", a="old 1.5 ms\nplain\n", b="text\nmoved 2.5 ms\n")
        self.assertEqual(self.run_gate()[0], 0)
        self.commit("adds one", b="text\nmoved 2.5 ms\nnew 3.5 ms\n")
        code, said = self.run_gate()
        self.assertEqual(code, 1)
        self.assertIn("docs/b.md:3: a measured time, '3.5 ms'", said)
        self.assertIn("typed measurements: 1", said)

    def test_a_deleted_page_is_no_problem(self):
        self.git("switch", "-q", "-c", "work")
        self.git("rm", "-q", "docs/a.md")
        self.commit("drops a page")
        self.assertEqual(self.run_gate()[0], 0)


if __name__ == "__main__":
    unittest.main()

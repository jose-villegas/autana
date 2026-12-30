#!/usr/bin/env python3
"""Reject a measurement typed into a document: it goes stale the day the code changes.

    python scripts/gates/check_doc_measurements.py [--base REF]    the lines this branch adds
    python scripts/gates/check_doc_measurements.py --all           every line, as a list to work through

A typed line may not hold:

- a time or frame rate with a fraction: 16.5 ms, 29.2 fps
- a time, frame rate or size behind a hedge: about 15 ms, ~41 KB
- a board's name: A308, or its whole serial

A script writes a measurement between generated markers (docs/tools/Generated-Files.md); the text says what to look at.
Whole numbers pass, because constants, limits and layouts are written so: a measurement typed as "84 ms" is the
reviewer's to catch. Generated blocks, code fences, code spans and link targets are not read, nor is a line that only
moved.
"""
import argparse
from collections import Counter
import pathlib
import re
import sys

from check_clones import comparison_base, git
from tracked import repository, require_inputs, tracked_files

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "launcher/tools/render"))
from generated_blocks import blocks  # noqa: E402
from markdown_fences import blank_fences  # noqa: E402

TIME = r"(?:ms|us|µs|μs|fps)\b"
SIZE = r"(?:[KMG]i?B|kB|bytes)\b"
AMOUNT = r"\d[\d,.]*(?:\s?[-–]\s?~?\d[\d,.]*)?\s?"
HEDGE = r"(?:~\s?|\b(?:about|around|roughly|approximately|nearly|almost|est\.?\*?)\s+\**)"
RULES = (
    ("a measured time", re.compile(r"(?<![\w.])\d[\d,]*\.\d+\s?" + TIME)),
    ("an estimate", re.compile(HEDGE + AMOUNT + f"(?:{TIME}|{SIZE})", re.I)),
    # A board goes by its serial or that serial's last four digits; four decimal digits alone are any number.
    ("a board's name", re.compile(r"(?<![\w+-])(?:(?:[0-9A-F]{2}:){5}[0-9A-F]{2}|(?=\d*[A-F])(?=[A-F]*\d)[0-9A-F]{4}"
                                  r"|(?<=board )\d{4})(?![\w-])")),
)
UNREAD = re.compile(r"`[^`\n]*`|\]\([^)\n]*\)|<[^>\n]*>|https?://\S+")
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


def typed_lines(text):
    """{line number: what a person typed there} outside generated blocks, fences, code spans and link targets."""
    text = text.replace("\r\n", "\n")
    for start, end, *_ in blocks(text).values():
        text = text[:start] + re.sub(r"[^\n]", " ", text[start:end]) + text[end:]
    return {number: UNREAD.sub(" ", line) for number, line in enumerate(blank_fences(text.split("\n")), 1)}


def problems(text, lines=None):
    """(line number, what, the words) of each measurement `text` holds, in the line numbers `lines` when given."""
    return [(number, what, found[0]) for number, line in typed_lines(text).items() if lines is None or number in lines
            for what, pattern in RULES for found in [pattern.search(line)] if found]


def added_lines(root, base):
    """{document: line numbers} the tree adds to `base`, less those `base` had and this change took out elsewhere."""
    diff = git(root, "diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMRD", base, "--", "*.md").decode("utf-8")
    removed, added, name, number = Counter(), [], None, 0
    in_hunk = False
    for line in diff.split("\n"):
        hunk = HUNK.match(line)
        if line.startswith("diff --git "):
            in_hunk = False
        elif hunk:
            in_hunk, number = True, int(hunk[1])
        elif not in_hunk and line.startswith("+++ b/"):
            name = line.removeprefix("+++ b/").rstrip("\t")
        elif in_hunk and line.startswith("-"):
            removed[line[1:].strip()] += 1
        elif in_hunk and line.startswith("+"):
            added.append((name, number, line[1:].strip()))
            number += 1
    found = {}
    for name, number, line in added:
        if removed[line]:
            removed[line] -= 1
        else:
            found.setdefault(name, set()).add(number)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="judge the lines added since the merge-base with this")
    parser.add_argument("--all", action="store_true", help="judge every line")
    parser.add_argument("--root", type=pathlib.Path, default=repository())
    args = parser.parse_args(argv)
    if args.all:
        documents = dict.fromkeys(require_inputs(tracked_files(args.root, ["*.md"]), "documents"))
    else:
        documents = added_lines(args.root, comparison_base(args.root, against=args.base))
    documents = {name: lines for name, lines in documents.items() if name.startswith("docs/") or "/" not in name}
    count = 0
    for name, lines in sorted(documents.items()):
        for number, what, words in problems((args.root / name).read_text(encoding="utf-8"), lines):
            print(f"{name}:{number}: {what}, '{words.strip()}': have a script write it into a generated block, or say "
                  "it without the number (docs/tools/Generated-Files.md)")
            count += 1
    print(f"typed measurements: {count}")
    return int(count > 0)


if __name__ == "__main__":
    raise SystemExit(main())

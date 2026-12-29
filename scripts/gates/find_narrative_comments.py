#!/usr/bin/env python3
"""List comments that narrate how the code got here, worst first.

    python scripts/gates/find_narrative_comments.py [--min-chars 300] [--json PATH]
    python scripts/gates/find_narrative_comments.py --tombstones   fail on any "moved to <file>"
    Add --paths FILE... to scope either mode to complete files.

docs/c-style/README.md's first comment rule: a comment states the constraint that holds
now, never the journey. This finds candidates for that rule by keyword, so it
is a WORKLIST, NOT A VERDICT; "previously" can describe current behaviour and
"failed" can be what a test asserts. Every hit still needs a person deciding
whether what is left is a constraint or a story.
"""
import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from c_comments import SOURCE_EXTENSIONS, scan, sources  # noqa: E402
from tracked import require_inputs, repository_from_here  # noqa: E402

SIGNS = re.compile(
    r"(a first attempt|an earlier version|was considered|used to |reverted|"
    r"before this|previously|the old |at first|turned out|tried |attempt|"
    r"originally|no longer|once (?:did|was|let|made)|instead of the|"
    r"we (?:tried|found|had)|did not work|failed|regressed|"
    r"this (?:used|was) |earlier|first version|second version|"
    r"now that|since the fix|after the fix)", re.I)

# A comment recording where code went ("moved to sand_priv.h", "now lives in
# x.c") describes a layout the reader never saw. Narrow enough to fail on:
# naming a destination file is what makes it a tombstone.
SOURCE_NAME = r"`?[\w/{},]+(?:" + "|".join(map(re.escape, SOURCE_EXTENSIONS)) + r")\b"
TOMBSTONE = re.compile(
    r"\b(?:moved|split|lifted)\s+(?:out\s+)?(?:to|into|from)\s+" + SOURCE_NAME +
    r"|\bnow\s+lives\s+in\b"
    r"|\blives\s+in\s+" + SOURCE_NAME + r"`?\s+now\b",
    re.I)

# Vendored code; a build's output and anything git ignores never reach the walk.
SKIP = ("components",)


def find(root, min_chars, files=None):
    for p in sources(root, exclude=False, files=files):
        if any(s in p.parts for s in SKIP):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for c in scan(p.as_posix(), text):
            if c.length > min_chars and SIGNS.search(c.text):
                yield {"chars": c.length, "lines": c.lines,
                       "path": p.as_posix(), "line": c.line,
                       "banner": c.is_banner}


def tombstones(root, files=None):
    scanned = False
    for p in sources(root, exclude=False, files=files):
        if any(s in p.parts for s in SKIP):
            continue
        scanned = True
        text = p.read_text(encoding="utf-8", errors="replace")
        for c in scan(p.as_posix(), text):
            if TOMBSTONE.search(" ".join(c.text.split())):
                yield p.as_posix(), c.line
    if files is None:
        require_inputs(scanned, "C/C++ sources")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=None)
    ap.add_argument("--min-chars", type=int, default=300)
    ap.add_argument("--json")
    ap.add_argument("--tombstones", action="store_true")
    ap.add_argument("--paths", nargs="+")
    args = ap.parse_args()
    args.root = args.root or repository_from_here()

    if args.tombstones:
        found = list(tombstones(args.root, args.paths))
        for path, line in found:
            print(f"{path}:{line}: comment records where code moved; state the constraint or delete it")
        print(f"{len(found)} tombstone comment{'' if len(found) == 1 else 's'}")
        return 1 if found else 0

    rows = sorted(find(args.root, args.min_chars, args.paths), key=lambda r: -r["chars"])
    for r in rows[:25]:
        print(f"  {r['chars']:5d} chars {r['lines']:4d} lines  "
              f"{r['path']}:{r['line']}")
    files = {r["path"] for r in rows}
    print(f"\n{len(rows)} comments, {sum(r['chars'] for r in rows):,} chars, "
          f"{len(files)} files")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rows, indent=1),
                                           encoding="utf-8")
        print(f"worklist -> {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

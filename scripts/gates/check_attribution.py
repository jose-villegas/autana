"""Reject AI co-authors and generation credits in commit messages and PR bodies."""
import argparse
from pathlib import Path
import re
import sys

from pushed_ranges import git
from tracked import require_inputs, repository

ASSISTANTS = ("Claude", "Anthropic", "Codex", "OpenAI", "ChatGPT", "GPT",
              "Copilot", "Cursor", "Gemini", "OpenCode")
CREDIT = re.compile(r"^\s*(?:co-authored-by\s*:|(?:🤖\s*)?generated\s+(?:with|by)\s+)"
                    r".*?\b(?:" + "|".join(ASSISTANTS) + r")\b", re.IGNORECASE)


def check(source, message):
    require_inputs(message.strip(), f"message text in {source}")
    refused = False
    for number, line in enumerate(message.splitlines(), 1):
        if CREDIT.match(line):
            print(f"{source}:{number}: AI attribution is not allowed: {line}", file=sys.stderr)
            refused = True
    return refused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("file", nargs="?", type=Path, help="commit message file (default: PR body on stdin)")
    inputs.add_argument("--range", metavar="BASE..HEAD")
    args = parser.parse_args()
    sys.stderr.reconfigure(encoding="utf-8")
    if args.range is not None:
        result = git(repository(), "log", "-z", "--format=%h %s%x00%B", "--end-of-options", args.range, "--")
        if result.returncode:
            parser.error(result.stderr.strip())
        fields = iter(result.stdout.split("\0"))
        refused = False
        for source, message in zip(fields, fields):
            refused |= check(source, message)
        return refused
    if args.file:
        try:
            return check(args.file, args.file.read_text(encoding="utf-8", errors="replace"))
        except OSError as error:
            parser.error(str(error))
    return check("PR body", sys.stdin.buffer.read().decode("utf-8", errors="replace"))


if __name__ == "__main__":
    sys.exit(main())

"""Reject suite registrations in source branches excluded by device guards."""

import argparse
from pathlib import Path
import re
import sys


DEVICE = r"(?:DEVICE_BUILD|ESP_PLATFORM)"
DIRECTIVE = re.compile(r"^\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b\s*(.*)")
REGISTRATION = re.compile(r"\bSUITE_(?:REGISTER(?:_ON_REQUEST)?|HOST_ONLY)\s*\(")
COMMENTS_AND_LITERALS = re.compile(r"""\/\*.*?\*\/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.S)


def device_truth(expression):
    """Return the condition's truth on device, or None for unknown macros."""
    expression = re.sub(r"defined\s*(?:\(\s*" + DEVICE + r"\s*\)|" + DEVICE + r"\b)", "1", expression)
    expression = re.sub(r"\b" + DEVICE + r"\b", "1", expression)
    expression = re.sub(r"\s+", "", expression)
    for operator in ("||", "&&"):
        depth = 0
        for i, char in enumerate(expression):
            depth += (char == "(") - (char == ")")
            if depth == 0 and expression.startswith(operator, i):
                terms = device_truth(expression[:i]), device_truth(expression[i + 2:])
                decisive = operator == "||"
                if decisive in terms:
                    return decisive
                return None if None in terms else not decisive
    if expression.startswith("(") and expression.endswith(")"):
        return device_truth(expression[1:-1])
    if expression.startswith("!"):
        inner = device_truth(expression[1:])
        return None if inner is None else not inner
    return {"0": False, "1": True}.get(expression)


def hidden_registrations(path):
    source = COMMENTS_AND_LITERALS.sub(lambda m: " " + "\n" * m[0].count("\n"), path.read_text(encoding="utf-8"))
    stack = []
    active = True
    continued = ""
    for number, line in enumerate(source.splitlines(), 1):
        line = continued + line
        if line.endswith("\\"):
            continued = line[:-1]
            continue
        continued = ""
        directive = DIRECTIVE.match(line)
        if directive is None:
            if not active and REGISTRATION.search(line):
                yield number
            continue
        kind, condition = directive.groups()
        if kind == "endif":
            active, _ = stack.pop()
            continue
        if kind in ("else", "elif"):
            parent, remaining = stack.pop()
        else:
            parent, remaining = active, True
        if kind in ("ifdef", "ifndef"):
            condition = ("!" if kind == "ifndef" else "") + "defined(" + condition.strip() + ")"
        truth = True if kind == "else" else device_truth(condition)
        active = parent and remaining and truth is not False
        stack.append((parent, remaining and truth is not True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    launcher = Path(__file__).resolve().parents[1]
    roots = launcher / "test/suites", launcher / "main", launcher / "packages"
    paths = args.paths or sorted(path for root in roots for path in root.rglob("suite_*.c"))
    failures = 0
    for path in paths:
        for line in hidden_registrations(path):
            print(f"{path}:{line}: suite registration is excluded on device", file=sys.stderr)
            failures += 1
    return int(failures != 0)


if __name__ == "__main__":
    sys.exit(main())

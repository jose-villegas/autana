"""Check suite registrations and runner bodies against their declared platforms."""

import argparse
from pathlib import Path
import re
import sys

from tracked import require_inputs

from c_comments import blank_comments


DEVICE = r"(?:DEVICE_BUILD|ESP_PLATFORM)"
DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(\w+)\b((?:[^\n]*\\\n)*[^\n]*)", re.M)
REGISTRATION_KINDS = "|".join(kind + suffix
                              for kind in ("REGISTER", "HOST_ONLY", "DEVICE_ONLY")
                              for suffix in ("", "_ON_REQUEST"))
REGISTRATION_CANDIDATE = rf"SUITE_({REGISTRATION_KINDS})([^[:alnum:]_]|$)"
REGISTRATION = re.compile(rf"^[ \t]*SUITE_({REGISTRATION_KINDS})\s*\(\s*([A-Za-z_]\w*)\s*[,)]", re.M)
TEST_CALL = re.compile(r"\bRUN_TEST(?:_CASE)?\s*\(")
BRACE = re.compile(r"[{}]")


def clean_source(text):
    return blank_comments(text, mode="code")


def registrations(code):
    """Yield registrations from source with comments and literals blanked."""
    return REGISTRATION.finditer(code.replace("\\\n", " \n"))


def registered_suites(root):
    """{name: on request} for each runnable suite under launcher/, build output aside."""
    found = {}
    for folder in sorted((Path(root) / "launcher").glob("*")):
        if folder.name.startswith("build"):
            continue
        for source in folder.rglob("*.c") if folder.is_dir() else [folder]:
            if source.suffix != ".c":
                continue
            text = source.read_text(encoding="utf-8", errors="replace")
            if "SUITE_" not in text:
                continue
            for registration in registrations(platform_source(clean_source(text), True)):
                kind, name = registration.groups()
                if not kind.startswith("HOST_ONLY"):
                    found[name] = kind.endswith("_ON_REQUEST")
    return found


def registers(text, suite):
    """Whether the named suite is registered by this source."""
    return any(match[2] == suite for match in registrations(platform_source(clean_source(text), None)))


def platform_truth(expression, device):
    """Return the condition's truth for a platform, or None for unknown macros."""
    if device is not None:
        value = str(int(device))
        expression = re.sub(r"defined\s*(?:\(\s*" + DEVICE + r"\s*\)|" + DEVICE + r"\b)", value, expression)
        expression = re.sub(r"\b" + DEVICE + r"\b", value, expression)
    expression = re.sub(r"\s+", "", expression)
    for operator in ("||", "&&"):
        depth = 0
        for i, char in enumerate(expression):
            depth += (char == "(") - (char == ")")
            if depth == 0 and expression.startswith(operator, i):
                terms = platform_truth(expression[:i], device), platform_truth(expression[i + 2:], device)
                decisive = operator == "||"
                if decisive in terms:
                    return decisive
                return None if None in terms else not decisive
    comparison = re.fullmatch(r"([01])(==|!=)([01])", expression)
    if comparison:
        left, operator, right = comparison.groups()
        return (left == right) == (operator == "==")
    if expression.startswith("(") and expression.endswith(")"):
        return platform_truth(expression[1:-1], device)
    if expression.startswith("!"):
        inner = platform_truth(expression[1:], device)
        return None if inner is None else not inner
    return {"0": False, "1": True}.get(expression)


def platform_source(code, device):
    """Keep possible branches and preserve offsets for diagnostics."""
    stack = []
    active = True
    start = 0
    parts = []

    def append(end, visible):
        text = code[start:end]
        parts.append(text if visible else re.sub(r"[^\n]", " ", text))

    for directive in DIRECTIVE.finditer(code):
        append(directive.start(), active)
        end = directive.end()
        start = directive.start()
        append(end, False)
        start = end
        kind, condition = directive.groups()
        condition = condition.replace("\\\n", "")
        if kind == "endif":
            active, _ = stack.pop()
            continue
        if kind not in ("if", "ifdef", "ifndef", "elif", "else"):
            continue
        parent, remaining = stack.pop() if kind in ("elif", "else") else (active, True)
        if kind in ("ifdef", "ifndef"):
            condition = ("!" if kind == "ifndef" else "") + f"defined({condition.strip()})"
        truth = True if kind == "else" else platform_truth(condition, device)
        active = parent and remaining and truth is not False
        stack.append((parent, remaining and truth is not True))
    append(len(code), active)
    return "".join(parts)


def runner_has_tests(code, name):
    definition = re.compile(rf"\b{name}\s*\(\s*(?:void)?\s*\)\s*\{{")
    for match in definition.finditer(code):
        depth = 1
        for brace in BRACE.finditer(code, match.end()):
            depth += 1 if brace[0] == "{" else -1
            if depth == 0:
                if TEST_CALL.search(code, match.end(), brace.start()):
                    return True
                break
    return False


def violations(text):
    code = clean_source(text)
    possible = platform_source(code, None)
    platforms = {target: platform_source(code, target == "device") for target in ("host", "device")}
    for match in registrations(possible):
        kind, name = match.groups()
        line = code.count("\n", 0, match.start(1)) + 1
        for target, source in platforms.items():
            if source[match.start(1):match.end(1)] != kind:
                yield line, f"{name}: suite registration is excluded on {target}"
            elif not kind.startswith({"host": "DEVICE_ONLY", "device": "HOST_ONLY"}[target]) and not runner_has_tests(source, name):
                yield line, f"{name}: suite runner has no tests on {target}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, default=Path(__file__).resolve().parents[2] / "launcher",
                        help="scan test/suites, main, and packages under DIR when no paths are given "
                             "(default: repository launcher/)", metavar="DIR")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    launcher = args.launcher
    roots = launcher / "test/suites", launcher / "main", launcher / "packages"
    paths = args.paths or sorted(path for root in roots for path in root.rglob("suite_*.c"))
    if not args.paths:
        require_inputs(any(True for path in paths for _ in registrations(clean_source(path.read_text(encoding="utf-8")))),
                       "suite registrations")
    failed = False
    for path in paths:
        for line, issue in violations(path.read_text(encoding="utf-8")):
            print(f"{path}:{line}: {issue}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

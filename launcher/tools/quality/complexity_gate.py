#!/usr/bin/env python3
"""
complexity_gate.py: a ratchet on clang-tidy's own
readability-function-cognitive-complexity check, not a fixed threshold.

Measures every first-party .c file under launcher/main/ and
launcher/packages/ (diagnostics and package test-app ESP-IDF databases,
esp-clang targeting Xtensa) and every portable file the host test runner
compiles, merged into one set with no double counting. A first-party .c
file that neither source measures, and that is not on EXCLUDED_MAIN_FILES below with a
reason, fails the gate by name: coverage cannot silently shrink.

The gate FAILS when a function scores above FAIL_THRESHOLD and either
rose above its last committed baseline or has no baseline entry, or when
clang-tidy reports a parse error anywhere; a partial parse can hide
functions, so it is never accepted quietly. A rise that stays at or under
FAIL_THRESHOLD only WARNS (a GitHub annotation in CI). A falling score
PASSES with a note to lower the baseline; lowering it is always an
explicit --update-baseline, never automatic. See
docs/tools/Complexity-Gate.md for the coverage accounting and the
threshold's reasoning.

USAGE
    complexity_gate.py                    the ratchet (default: --check)
    complexity_gate.py --update-baseline  overwrite the baseline with today's
                                           scores, a deliberate, human act
    complexity_gate.py --changed <ref>    scan only files git diff finds
                                           against <ref> (fast, local use)

Needs launcher/build.diag/compile_commands.json; run
launcher/tools/build/build_diag_check.sh first.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
from compile_db import compile_flags
from espressif import espressif_tools_root  # noqa: E402  (path must be set up first)
from find_cc import host_cc  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/lib"))
from pinned_tool import PINNED_MAJOR, resolve
from native_path import to_native as to_native_path

TOOLS_DIR = Path(__file__).resolve().parent
LAUNCHER_DIR = TOOLS_DIR.parent.parent
REPO_ROOT = LAUNCHER_DIR.parent
RUN_TESTS = LAUNCHER_DIR / "test" / "run_tests.sh"
CLANG_TIDY_CONFIG = LAUNCHER_DIR / ".clang-tidy"
BASELINE_PATH = TOOLS_DIR / "complexity_baseline.txt"
BUILD_DIR = LAUNCHER_DIR / "build.tidy"
IDF_DB_PATH = LAUNCHER_DIR / "build.diag" / "compile_commands.json"


# The project's own documented standard (docs/sand/Sand-Simulation.md,
# "Broken down further") is Sonar's *default* line of 15, not the 25 the
# standalone check used; every function in main/ was driven under 15 by
# hand once already. Above it a function may not grow and a new one may not
# land; at or under it a rise is the reviewer's call, not the gate's.
FAIL_THRESHOLD = 15

# Below this fraction of the baseline's function count, something broke the
# scan itself (a flag rejected, a path silently unmatched) rather than the
# tree actually losing that many functions, the same "quiet zero" failure
# mode being replaced, one step less total. Fail loudly instead of trusting
# a number that different from history.
MIN_COVERAGE_RATIO = 0.5

# A first-party .c file that no source below can give real flags to. Reviewed by hand, not grown casually; each entry needs a reason a
# reader can check.
EXCLUDED_MAIN_FILES = {
    "main/apps/sand/tools/crossflow_bench.c":
        "uses C11 timespec_get()/TIME_UTC; esp-clang's driver does not "
        "expose them under this project's -std=c11 with the MinGW headers "
        "the host route resolves against, unrelated to the Xtensa target "
        "- host gcc compiles it fine (report_crossflow.sh).",
}

# Variant-only files borrow a diagnostics command with the required headers
# and target flags. Add the variant's symbol when it gates declarations.
VARIANT_ONLY_FILES = {
    "main/gfx/present/panel/gfx_null_panel_device.c": ("main/gfx/present/gfx_present.c", "CONFIG_LAUNCHER_QEMU"),
    "packages/testkit/runner/idf_main.c": ("main/selftest/selftest.c", None),
}

VENDORED_DIR_NAMES = {"components", "managed_components", "third_party"}

# Vendored source -> its pristine upstream copy (a pinned submodule). A
# vendored function is measured only where this project changed its BODY
# relative to that copy; a function identical to upstream is the upstream
# author's code and outside this ratchet.
VENDORED_REFERENCES = {
    "launcher/components/microui/src/microui.c":
        "third_party/upstream/microui/src/microui.c",
    "launcher/components/microui/include/microui.h":
        "third_party/upstream/microui/src/microui.h",
    "third_party/tlsf/tlsf.c": "third_party/upstream/tlsf/tlsf.c",
    "third_party/tlsf/tlsf_block_functions.h": "third_party/upstream/tlsf/tlsf_block_functions.h",
    "third_party/tlsf/tlsf_control_functions.h": "third_party/upstream/tlsf/tlsf_control_functions.h",
    "third_party/tlsf/include/tlsf.h": "third_party/upstream/tlsf/include/tlsf.h",
}

# ANALYSIS_SCAN skips table uses of macros, so its unused-macro warning
# differs from the firmware compile.
ANALYSIS_UNUSED_MACROS_FLAG = "-Werror=unused-macros"
CLANG_PROBE_TIMEOUT_SECONDS = 15
CLANG_REJECTED_FLAG_RE = re.compile(
    r"^.*error: (?:unknown argument|argument unused during compilation): "
    r"'(?P<flag>[^']+)'(?: \[-Werror,-Wunused-command-line-argument\])?$")

GCC_INCLUDE_START = "#include <...> search starts here:"
GCC_INCLUDE_END = "End of search list."
GCC_PROBE_TIMEOUT_SECONDS = 15
LIBC_HEADER = "stdio.h"

DIAG_RE = re.compile(
    r"^(?P<file>.+):(?P<line>\d+):\d+: warning: function '(?P<name>[^']+)' "
    r"has cognitive complexity of (?P<score>\d+) \(threshold"
)
FILE_ERROR_RE = re.compile(
    r"^(?P<file>[A-Za-z]:[\\/].+|/.+):(?P<line>\d+):(?P<col>\d+): error: (?P<msg>.+)$"
)
BARE_ERROR_RE = re.compile(r"^error: (?P<msg>.+)$")


def resolve_clang_tidy():
    return resolve("clang-tidy")


def resolve_analysis_clang():
    """Probe with a validated driver matching the pinned LLVM major."""
    clang_tidy, _ = resolve_clang_tidy()
    return resolve("clang", companion=clang_tidy)[0]


def find_xtensa_toolchain_root():
    """The xtensa-esp-elf GCC install esp-clang needs pointed at
    (--sysroot/--gcc-toolchain) to resolve IDF's libc include_next shims:
    esp-clang carries no libc of its own for this target. Same
    glob-and-take-newest convention as the esp-clang lookup above, under
    the same ESP-IDF tools root."""
    env = os.environ.get("XTENSA_GCC_ROOT")
    if env:
        return env
    pattern = str(espressif_tools_root() / "tools" / "xtensa-esp-elf" /
                  "*" / "xtensa-esp-elf")
    matches = sorted(glob.glob(pattern), reverse=True)
    return matches[0] if matches else None


def find_host_toolchain():
    """esp-clang's own default target is a bare riscv32-esp-unknown-elf
    with no real libc at all; a host file needing <stdio.h> fails
    exactly like an unfixed Xtensa file did, unless it too is pointed at
    a real toolchain. Asks tools/build/find_cc.sh for the same compiler
    run_tests.sh proved these sources compile with (never a second,
    independently-guessed one), then derives that compiler's own native
    target and install root from itself, portable to whatever compiler
    a given machine's find_cc() resolves to, MinGW or a Linux system gcc
    alike."""
    resolved_cc = host_cc()
    if resolved_cc is None:
        return None, None, None
    try:
        target = subprocess.run([resolved_cc, "-dumpmachine"],
                                 capture_output=True, text=True,
                                 timeout=15).stdout.strip()
    except OSError:
        return None, None, None
    if not target:
        return None, None, None
    toolchain_root = Path(resolved_cc).resolve().parent.parent
    sysroot = toolchain_root / target
    return target, str(toolchain_root), str(sysroot) if sysroot.is_dir() else None


def run_tests_print(flag):
    result = subprocess.run(["sh", str(RUN_TESTS), flag],
                             capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(
            f"run_tests.sh {flag} failed (exit {result.returncode}):\n"
            f"{result.stderr}"
        )
    return [to_native_path(line) for line in result.stdout.splitlines()
            if line.strip()]


def is_vendored(path_str):
    """launcher/components/ (microui, the board support package),
    managed_components/ (registry drivers), third_party/, and the vendored Unity framework
    under packages/testkit/unity/, third-party code, out of scope for a ratchet on
    THIS project's own functions."""
    parts = Path(path_str).parts
    if any(p in VENDORED_DIR_NAMES for p in parts):
        return True
    if "testkit" in parts and "unity" in parts:
        return True
    return False


def _blank(text, start, end, keep_newlines=True):
    return "".join(c if (keep_newlines and c == "\n") else " "
                   for c in text[start:end])


def mask_source(text):
    """Two same-length views of a C source. `code` has comments and string
    and character literals blanked; `parse` additionally blanks preprocessor
    lines, so a brace inside a directive cannot unbalance function bodies.
    Offsets agree between the two, so a body located in `parse` is read
    back from `code` with its directives intact."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out[i:end] = _blank(text, i, end)
            i = end
        elif c == "/" and nxt == "/":
            end = text.find("\n", i)
            end = n if end < 0 else end
            out[i:end] = _blank(text, i, end)
            i = end
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            end = min(j + 1, n)
            out[i + 1:end - 1] = _blank(text, i + 1, end - 1)
            i = end
        else:
            i += 1
    code = "".join(out)
    parse = []
    continued = False
    for line in code.splitlines(keepends=True):
        directive = continued or line.lstrip().startswith("#")
        parse.append(_blank(line, 0, len(line)) if directive else line)
        continued = directive and line.rstrip("\r\n").endswith("\\")
    return code, "".join(parse)


IDENT_RE = re.compile(r"[A-Za-z_]\w*$")


def function_bodies(text):
    """Every file-scope function definition in a C source, as
    name -> body with all whitespace removed. A definition is a file-scope
    `{` whose previous significant character closes a parameter list; the
    name is the identifier before that list's `(`. Signature and linkage are
    deliberately excluded, so changing a function to `static inline`
    without touching its body does not count as modifying it."""
    code, parse = mask_source(text)
    bodies = {}
    depth = 0
    for i, ch in enumerate(parse):
        if ch == "{":
            if depth == 0:
                j = i - 1
                while j >= 0 and parse[j].isspace():
                    j -= 1
                if j >= 0 and parse[j] == ")":
                    k, paren = j, 0
                    while k >= 0:
                        if parse[k] == ")":
                            paren += 1
                        elif parse[k] == "(":
                            paren -= 1
                            if paren == 0:
                                break
                        k -= 1
                    m = IDENT_RE.search(parse[:k].rstrip())
                    if m:
                        close, d = i, 0
                        while close < len(parse):
                            if parse[close] == "{":
                                d += 1
                            elif parse[close] == "}":
                                d -= 1
                                if d == 0:
                                    break
                            close += 1
                        bodies[m.group(0)] = "".join(code[i:close + 1].split())
            depth += 1
        elif ch == "}":
            depth = max(depth - 1, 0)
    return bodies


def modified_vendored_functions():
    """Vendored file -> (names whose body differs from the pinned upstream
    copy or that upstream lacks, every function name found in our copy).
    Exits with the init command when a reference submodule is not checked
    out; a missing reference must never read as "nothing modified"."""
    result = {}
    for ours_rel, upstream_rel in VENDORED_REFERENCES.items():
        upstream = REPO_ROOT / upstream_rel
        if not upstream.is_file():
            sys.exit(
                f"Upstream reference {upstream_rel} is not checked out, so "
                "vendored modifications cannot be measured. Run: "
                "git submodule update --init"
            )
        ours = function_bodies((REPO_ROOT / ours_rel).read_text(
            encoding="utf-8", errors="replace"))
        theirs = function_bodies(upstream.read_text(encoding="utf-8",
                                                    errors="replace"))
        modified = {name for name, body in ours.items()
                    if theirs.get(name) != body}
        result[ours_rel] = (modified, set(ours))
    return result


INCLUDE_RE = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.M)


def translation_units_reaching(header, sources):
    """Measured sources that include `header` directly or through a
    first-party header that does; a header is scored by clang-tidy only
    from inside a translation unit that pulls it in."""
    candidates = [p for p in (LAUNCHER_DIR / "main").rglob("*")
                  if p.suffix in (".c", ".h")]
    candidates += [p for p in (LAUNCHER_DIR / "test").rglob("*")
                   if p.suffix in (".c", ".h")]
    includes = {}
    for path in candidates:
        text = path.read_text(encoding="utf-8", errors="replace")
        includes[path.resolve()] = {Path(inc).name for inc in INCLUDE_RE.findall(text)}
    reaching = {header.name}
    grew = True
    while grew:
        grew = False
        for path, names in includes.items():
            if path.suffix == ".h" and path.name not in reaching and names & reaching:
                reaching.add(path.name)
                grew = True
    wanted = {str(Path(s).resolve()) for s in sources}
    return sorted(str(p) for p, names in includes.items()
                  if p.suffix == ".c" and names & reaching and str(p) in wanted)


def scan_vendored(clang_tidy, db_path, sources):
    """Scores for the vendored functions this project modified, keyed like
    the first-party scan by (vendored path, name). A header is scored from
    every translation unit that reaches it and the highest score kept,
    since each includer's own #defines can change the code compiled. Every
    function clang-tidy reports in a vendored file must also be found by
    function_bodies(); a mismatch means the body comparison cannot see what
    the scan sees, and fails rather than trusting a partial answer."""
    scores = {}
    for ours_rel, (modified, found) in modified_vendored_functions().items():
        path = (REPO_ROOT / ours_rel).resolve()
        if path.suffix == ".c":
            units, header_filter = [str(path)], None
        else:
            units = translation_units_reaching(path, sources)
            header_filter = re.escape(path.name)
        if not units:
            if modified:
                sys.exit(f"FAIL: {ours_rel} has modified functions "
                         f"{sorted(modified)} but no measured file includes it.")
            continue
        cmd = clang_tidy_cmd(clang_tidy, db_path)
        if header_filter:
            cmd.append(f"--header-filter={header_filter}")
        proc = subprocess.run(cmd + units, capture_output=True, text=True)
        errors = find_parse_errors(proc.stdout)
        if errors:
            print(f"FAIL: parse error while scoring {ours_rel}:")
            for file, msg in errors:
                print(f"  {file or '(no file attributed)'}: {msg}")
            sys.exit(1)
        reported = {}
        for line in proc.stdout.splitlines():
            m = DIAG_RE.match(line)
            if not m or Path(m.group("file")).resolve() != path:
                continue
            name, score, ln = m.group("name"), int(m.group("score")), int(m.group("line"))
            if name not in reported or score > reported[name][0]:
                reported[name] = (score, ln)
        unseen = sorted(set(reported) - found)
        if unseen:
            sys.exit(f"FAIL: clang-tidy scored {unseen} in {ours_rel}, but the "
                     "body comparison against upstream did not find them - it "
                     "cannot judge what it cannot see.")
        for name in modified:
            if name in reported:
                scores[(ours_rel, name)] = reported[name]
        # clang-tidy reports nothing for a function with no control flow, or
        # one no measured translation unit compiles (a disabled #if). Neither
        # can be ratcheted, but a modified function must never vanish from
        # the report because the scan could not score it.
        for name in sorted(modified - set(reported)):
            print(f"  {ours_rel}  {name}()  modified, unscored: no control "
                  "flow, or not compiled in any measured configuration")
    return scores


@lru_cache(maxsize=None)
def gcc_libc_includes(compiler, specs, directory):
    """Clang does not interpret GCC specs, which select the firmware's libc.
    Query GCC with those specs and keep its libc header order, without
    substituting GCC's private intrinsic headers for clang's own."""
    if not specs:
        return ()
    probe = [compiler, *specs, "-E", "-v", "-x", "c", "-"]
    result = subprocess.run(probe, input="", capture_output=True, text=True,
                            cwd=directory, env={**os.environ, "LC_ALL": "C"},
                            timeout=GCC_PROBE_TIMEOUT_SECONDS)
    if result.returncode:
        sys.exit(f"FAIL: GCC libc include probe failed: {result.stderr}")
    _, start, tail = result.stderr.partition(GCC_INCLUDE_START)
    search, end, _ = tail.partition(GCC_INCLUDE_END)
    includes = tuple(str((Path(directory) / line.strip()).resolve())
                     for line in search.splitlines()
                     if line.strip() and (Path(directory) / line.strip() / LIBC_HEADER).is_file())
    if not start or not end or not includes:
        sys.exit("FAIL: GCC specs probe reported no libc include directories")
    return includes


@lru_cache(maxsize=None)
def clang_accepts_flag(clang, flag, target):
    """Unknown or unused flags are rejected in the analyzer's syntax-only mode.
    Other probe failures must not hide invalid compile commands."""
    result = subprocess.run([clang, f"--target={target}", "-Werror", "-fsyntax-only", "-x", "c", "-", flag],
                            input="", capture_output=True, text=True,
                            env={**os.environ, "LC_ALL": "C"},
                            timeout=CLANG_PROBE_TIMEOUT_SECONDS)
    if result.returncode == 0:
        return True
    errors = [line for line in result.stderr.splitlines() if "error:" in line]
    if errors and all((match := CLANG_REJECTED_FLAG_RE.fullmatch(line)) and
                      match.group("flag") == flag for line in errors):
        return False
    sys.exit(f"FAIL: Clang flag probe failed for {flag}: {result.stderr}")


def build_idf_entries(toolchain_root, vendored=False):
    """Device commands for first-party sources or modified vendored sources.
    Strip GCC-only flags, resolve specs-selected libc headers through GCC,
    and supply the toolchain sysroot for IDF's include_next shims. Entry
    padding changes machine code placement only, so analysis omits it."""
    if not IDF_DB_PATH.exists():
        return {}
    clang = resolve_analysis_clang()
    databases = [IDF_DB_PATH, *sorted(
        (LAUNCHER_DIR / "packages").glob("*/test_apps/build/compile_commands.json"))]
    db = [entry for database in databases
          for entry in json.loads(database.read_text(encoding="utf-8"))
          if database == IDF_DB_PATH or
          database.parent not in Path(entry["file"]).resolve().parents]
    sysroot = f"{toolchain_root}/xtensa-esp-elf"
    entries = {}
    for e in db:
        path = Path(e["file"])
        try:
            rel = path.resolve().relative_to(LAUNCHER_DIR)
        except ValueError:
            continue
        parts = rel.parts
        if str(path.resolve()) in entries:
            continue
        # Assembly (a package's src/*.S kernels) has no C functions to score.
        if path.suffix.lower() == ".s":
            continue
        if vendored:
            if ("launcher/" + rel.as_posix()) not in VENDORED_REFERENCES:
                continue
        elif not parts or parts[0] not in ("main", "packages", "test"):
            continue
        elif is_vendored(str(rel)) or "tools" in parts:
            continue
        argv = compile_flags(e)
        compiler = argv[0]
        specs = tuple(flag for flag in argv if flag.startswith(("-specs=", "--specs=")))
        includes = gcc_libc_includes(compiler, specs, e["directory"])
        argv = [arg for arg in argv if arg not in specs and arg != ANALYSIS_UNUSED_MACROS_FLAG and
                (not arg.startswith(("-f", "-m")) or
                 clang_accepts_flag(clang, arg, Path(sysroot).name))]
        for include in includes:
            argv += ["-isystem", include]
        argv += [f"--sysroot={sysroot}", f"--gcc-toolchain={toolchain_root}",
                 "-Wno-unknown-warning-option", "-Wno-string-plus-int",
                 "-Dpatchable_function_entry(...)=", str(path)]
        entries[str(path.resolve())] = argv
    if not vendored:
        for rel, (sibling_rel, variant_symbol) in VARIANT_ONLY_FILES.items():
            sibling = str((LAUNCHER_DIR / sibling_rel).resolve())
            target = str((LAUNCHER_DIR / rel).resolve())
            if sibling not in entries or target in entries:
                continue
            # The two may sit in different folders, so the whole relative
            # path is swapped, in either separator: a Windows database writes
            # backslashes.
            borrowed = [arg.replace(sibling_rel, rel).replace(
                sibling_rel.replace("/", "\\"), rel.replace("/", "\\")) for arg in entries[sibling]]
            if borrowed == entries[sibling]:
                sys.exit(f"{sibling_rel}'s compile command does not name it; "
                         f"cannot borrow it for {rel}")
            if variant_symbol is not None:
                borrowed.append(f"-D{variant_symbol}=1")
            entries[target] = borrowed
    return entries


# apps/*/tools/**/*.c and shell/apps/*/tools/**/*.c, at any depth, are
# excluded from the firmware and the host build (main/CMakeLists.txt,
# run_tests.sh), but check_main_coverage() includes their tracked sources, so
# they get real flags: each compiles on a host with the runner's flags plus
# -I main/apps/sand for sibling headers (material.h, sand.h, ...).
TOOLS_FILES_EXTRA_INCLUDE = "apps/sand"


def build_tools_entries(host_flags, already_covered):
    entries = {}
    main_dir = LAUNCHER_DIR / "main"
    for path in sorted([*main_dir.glob("apps/*/tools/**/*.c"), *main_dir.glob("shell/apps/*/tools/**/*.c")]):
        resolved = str(path.resolve())
        if resolved in already_covered:
            continue
        rel = path.resolve().relative_to(LAUNCHER_DIR).as_posix()
        if rel in EXCLUDED_MAIN_FILES:
            continue
        extra_include = (LAUNCHER_DIR / "main" / TOOLS_FILES_EXTRA_INCLUDE).as_posix()
        render_include = (LAUNCHER_DIR / "tools" / "render").as_posix()
        entries[resolved] = (["clang"] + host_flags +
                              ["-I", extra_include, "-I", render_include,
                               Path(resolved).as_posix()])
    return entries


def build_host_entries(host_flags, already_covered, vendored=False):
    sources = {str(Path(src).resolve()) for src in run_tests_print("--print-sources")}
    references = {str((REPO_ROOT / rel).resolve()) for rel in VENDORED_REFERENCES}
    sources = {src for src in sources if (src in references if vendored else not is_vendored(src))}
    runners = set() if vendored else {
        str(path.resolve()) for path in (LAUNCHER_DIR / "packages").glob("*/runner/**/*.c")
        if not is_vendored(str(path))}
    entries = {}
    clang = resolve_analysis_clang()
    for source in sorted(sources | runners):
        if source in already_covered:
            continue
        command = [clang] + host_flags + [Path(source).as_posix()]
        # Separate main() functions cannot link into the firmware host runner;
        # only a successful host compile gives these extra sources host flags.
        if source not in sources:
            probe = subprocess.run(command[:-1] + ["-fsyntax-only", command[-1]],
                                   capture_output=True, text=True,
                                   timeout=CLANG_PROBE_TIMEOUT_SECONDS)
            if probe.returncode:
                continue
        entries[source] = command
    return entries


def build_compile_db():
    toolchain_root = find_xtensa_toolchain_root()
    if toolchain_root is None:
        sys.exit(
            "No xtensa-esp-elf GCC toolchain found under "
            "~/.espressif/tools/xtensa-esp-elf/ (or $XTENSA_GCC_ROOT) - "
            "needed to point esp-clang at the right libc headers. Install "
            "ESP-IDF for the esp32s3 target."
        )
    if not IDF_DB_PATH.exists():
        sys.exit(
            f"{IDF_DB_PATH} not found. This gate measures hardware-facing "
            "files (app_*.c, gfx/, ui.c, boot/, board/, input/) through "
            "the diagnostics build's own compile database - run "
            "./launcher/tools/build/build_diag_check.sh first (a full build, "
            "several minutes, foreground), then re-run this gate."
        )

    idf_entries = build_idf_entries(toolchain_root)

    host_target, host_root, host_sysroot = find_host_toolchain()
    if host_target is None:
        sys.exit(
            "Could not resolve a host compiler via tools/build/find_cc.sh - "
            "needed to point esp-clang at a real host libc the same way "
            "the Xtensa toolchain above was found. Install a host "
            "compiler (see run_tests.sh's own message for how)."
        )

    host_flags = run_tests_print("--print-flags") + [
        f"--target={host_target}", f"--gcc-toolchain={host_root}",
        "-Wno-unknown-warning-option",
        # A string literal offset by an int ("ABCD" + n) is legitimate,
        # deliberate pointer arithmetic in several suites (see
        # suite_ui_transform.c), not the indexing-vs-offset typo this
        # check exists to catch.
        "-Wno-string-plus-int",
    ]
    if host_sysroot:
        host_flags.append(f"--sysroot={host_sysroot}")
    clang = resolve_analysis_clang()
    host_flags = [flag for flag in host_flags
                  if not flag.startswith(("-f", "-m")) or
                  clang_accepts_flag(clang, flag, host_target)]
    host_entries = build_host_entries(host_flags, idf_entries)

    tools_entries = build_tools_entries(
        host_flags, set(idf_entries) | set(host_entries))

    all_entries = {**idf_entries, **host_entries, **tools_entries}
    # Written to the database so clang-tidy can parse them, but never part
    # of the first-party source list: scan_vendored() scores only the
    # functions this project modified.
    vendored_entries = build_idf_entries(toolchain_root, vendored=True)
    vendored_entries.update(build_host_entries(
        host_flags, {*all_entries, *vendored_entries}, vendored=True))

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    db_json = []
    for path, cmd in {**all_entries, **vendored_entries}.items():
        entry = {"directory": str(LAUNCHER_DIR), "file": path}
        entry["arguments"] = cmd
        db_json.append(entry)
    db_path = BUILD_DIR / "compile_commands.json"
    db_path.write_text(json.dumps(db_json, indent=2), encoding="utf-8")

    counts = {"idf": len(idf_entries), "host": len(host_entries),
              "tools": len(tools_entries)}
    return db_path, sorted(all_entries), counts


def check_main_coverage(measured_files):
    """Check tracked first-party C sources independently of build databases.

    Untracked build output is never first-party coverage. Any unmeasured
    source needs a reason in EXCLUDED_MAIN_FILES or fails the gate by name.
    """
    measured = {str(Path(f).resolve()) for f in measured_files}
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "main/*.c", "packages/*.c"],
        cwd=LAUNCHER_DIR, text=True).split("\0")
    sources = sorted(LAUNCHER_DIR / path for path in tracked
                     if path and not is_vendored(str(LAUNCHER_DIR / path)))
    if not sources:
        sys.exit("no tracked first-party C files for coverage")
    missing = []
    for path in sources:
        resolved = str(path.resolve())
        rel = path.resolve().relative_to(LAUNCHER_DIR).as_posix()
        if resolved in measured or rel in EXCLUDED_MAIN_FILES:
            continue
        missing.append(rel)
    return len(sources), missing


def find_parse_errors(stdout):
    errors = []
    for line in stdout.splitlines():
        m = FILE_ERROR_RE.match(line)
        if m:
            errors.append((m.group("file"), m.group("msg")))
            continue
        m = BARE_ERROR_RE.match(line)
        if m:
            errors.append((None, m.group("msg")))
    return errors


def clang_tidy_cmd(clang_tidy, db_path):
    """ANALYSIS_SCAN stubs the macros that expand into data tables, which
    no function score can depend on (IgnoreMacros); unstubbed, one palette
    file alone held clang-tidy for over a minute."""
    return [clang_tidy, "-p", str(db_path.parent), "--config-file",
            str(CLANG_TIDY_CONFIG), "--quiet", "--extra-arg=-DANALYSIS_SCAN=1"]


def run_clang_tidy_parallel(cmd, files):
    """One clang-tidy per core over an equal share of the files, output
    joined in a fixed order. Without a header filter every diagnostic
    belongs to the file it was reported for, so the shares cannot overlap."""
    jobs = min(os.cpu_count() or 1, len(files))
    shares = [files[i::jobs] for i in range(jobs)]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(
            lambda share: subprocess.run(cmd + share, capture_output=True,
                                         text=True),
            shares))
    return subprocess.CompletedProcess(
        cmd + files,
        max(r.returncode for r in results),
        "".join(r.stdout for r in results),
        "".join(r.stderr for r in results))


def scan(clang_tidy, db_path, files):
    if not files:
        return {}, None
    result = run_clang_tidy_parallel(clang_tidy_cmd(clang_tidy, db_path), files)
    scores = {}
    for line in result.stdout.splitlines():
        m = DIAG_RE.match(line)
        if not m:
            continue
        path = Path(m.group("file"))
        try:
            rel = str(path.resolve().relative_to(REPO_ROOT)).replace("\\", "/")
        except ValueError:
            rel = str(path).replace("\\", "/")
        scores[(rel, m.group("name"))] = (int(m.group("score")),
                                           int(m.group("line")))
    return scores, result


def load_baseline(path):
    baseline = {}
    if not path.exists():
        return baseline
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        score_s, loc, name = line.split("\t")
        rel, line_s = loc.rsplit(":", 1)
        baseline[(rel, name)] = (int(score_s), int(line_s))
    return baseline


def write_baseline(path, scores):
    lines = [
        "# generated by launcher/tools/quality/complexity_gate.py --update-baseline",
        "# score\tfile:line\tfunction",
    ]
    for (rel, name), (score, line) in sorted(
            scores.items(), key=lambda kv: (-kv[1][0], kv[0][0], kv[0][1])):
        lines.append(f"{score}\t{rel}:{line}\t{name}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def changed_rel_paths(ref):
    result = subprocess.run(["git", "-C", str(REPO_ROOT), "diff",
                              "--name-only", ref],
                             capture_output=True, text=True, check=True)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def changed_files(ref, all_sources):
    result = subprocess.run(["git", "-C", str(REPO_ROOT), "diff",
                              "--name-only", ref],
                             capture_output=True, text=True, check=True)
    changed_abs = {str((REPO_ROOT / line).resolve()) for line in
                   result.stdout.splitlines() if line.strip()}
    return [s for s in all_sources if str(Path(s).resolve()) in changed_abs]


# What clang-tidy's cognitive complexity counts, in a body function_bodies()
# has stripped of whitespace, which joins `goto done` into `gotodone`: case
# and goto match as prefixes, so an identifier starting with one only errs
# toward scanning. A body without any scores nothing.
CONTROL_FLOW_RE = re.compile(r"(?<![A-Za-z0-9_])(?:(?:if|for|while|switch)\(|case|goto)|&&|\|\||\?")


def defines_scored_functions(path):
    """False for a file clang-tidy has nothing to score in: data only, such
    as a generated table, or functions without control flow. An empty scan
    of such files alone is a clean result."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return any(CONTROL_FLOW_RE.search(body) for body in function_bodies(text).values())


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--update-baseline", action="store_true",
                     help="overwrite the baseline with today's scan (full scan only)")
    ap.add_argument("--changed", metavar="REF",
                     help="scan only files that differ from REF")
    ap.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    args = ap.parse_args()

    if args.update_baseline and args.changed:
        sys.exit("--update-baseline needs a full scan; drop --changed.")

    clang_tidy, major = resolve_clang_tidy()
    print(f"clang-tidy {major}: {clang_tidy}")

    db_path, all_sources, counts = build_compile_db()
    print(f"compile database: {db_path} ({len(all_sources)} files - "
          f"{counts['idf']} from the diagnostics build, {counts['host']} "
          f"host-only, {counts['tools']} apps/*/tools/**/*.c)")

    total_tracked, missing = check_main_coverage(all_sources)
    print(f"first-party coverage: {total_tracked} git-tracked .c files, "
          f"{len(missing)} unmeasured and unexcluded")
    if missing:
        sys.exit(
            "FAIL: the following first-party files are measured by "
            "nothing and are not on EXCLUDED_MAIN_FILES:\n" +
            "\n".join(f"  {m}" for m in missing)
        )

    if not all_sources:
        sys.exit("no source files in the analysis database")
    files = all_sources
    if args.changed:
        touched = changed_files(args.changed, all_sources)
        files = [f for f in touched if defines_scored_functions(f)]
        print(f"--changed {args.changed}: {len(touched)} of those files "
              f"touched, {len(touched) - len(files)} define no function with control flow")

    current, proc = scan(clang_tidy, db_path, files)

    if proc is not None:
        parse_errors = find_parse_errors(proc.stdout)
        if parse_errors:
            print("FAIL: clang-tidy reported a parse error - a partial "
                  "parse can hide functions, never accepted quietly:")
            for file, msg in parse_errors:
                print(f"  {file or '(no file attributed)'}: {msg}")
            return 1

    if files and not current:
        sys.exit(
            "clang-tidy scanned {} file(s) and found ZERO functions - an "
            "empty scan is a broken scan, never a clean result. clang-tidy "
            "stderr:\n{}".format(len(files), proc.stderr[-4000:])
        )

    vendored_changed = not args.changed or any(
        rel in changed_rel_paths(args.changed) for rel in VENDORED_REFERENCES)
    if vendored_changed:
        vendored = scan_vendored(clang_tidy, db_path, all_sources)
        print(f"vendored functions modified from upstream and scored: {len(vendored)}")
        for (rel, name), (score, _) in sorted(vendored.items()):
            print(f"  {rel}  {name}()  {score}")
        current.update(vendored)

    baseline = load_baseline(args.baseline)

    if not args.changed and baseline:
        ratio = len(current) / len(baseline)
        if ratio < MIN_COVERAGE_RATIO:
            sys.exit(
                f"clang-tidy measured only {len(current)} functions; the "
                f"baseline lists {len(baseline)} ({ratio:.0%}). That is too "
                "large a drop to be real drift - the scan likely broke "
                "(a rejected flag, an unmatched path). Refusing to compare."
            )

    if args.update_baseline:
        write_baseline(args.baseline, current)
        print(f"wrote {len(current)} functions to {args.baseline}")
        return 0

    failures = []
    warnings = []
    lowered = []
    for key, (score, line) in sorted(current.items(),
                                      key=lambda kv: (-kv[1][0], kv[0])):
        rel, name = key
        if key in baseline:
            base_score, _ = baseline[key]
            if score > base_score:
                entry = (rel, line, f"{name}()  rose from {base_score} to {score}")
                (failures if score > FAIL_THRESHOLD else warnings).append(entry)
            elif score < base_score:
                lowered.append(
                    f"  {rel}:{line}  {name}()  fell from {base_score} to {score}")
        elif score > FAIL_THRESHOLD:
            failures.append(
                (rel, line, f"{name}()  new function scores {score}"))

    stale = sorted(k for k in baseline if k not in current)

    if lowered:
        print(f"{len(lowered)} function(s) improved - baseline left as-is, "
              "run --update-baseline to record the improvement:")
        for line in lowered:
            print(line)

    if stale and not args.changed:
        print(f"{len(stale)} baseline entries no longer matched (renamed or "
              "removed) - harmless, --update-baseline will drop them.")

    if warnings:
        print(f"\nWARNING: {len(warnings)} function(s) rose, still at or under "
              f"{FAIL_THRESHOLD}:")
        report(warnings, "warning")

    if failures:
        print(f"\nFAIL: {len(failures)} function(s) above {FAIL_THRESHOLD} "
              "grew or are new:")
        report(failures, "error")
        return 1

    print(f"\nPASS: {len(current)} function(s) checked, none above "
          f"{FAIL_THRESHOLD} grew.")
    return 0


def report(entries, level):
    """Print each entry, and as a GitHub annotation on that line in CI."""
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for rel, line, text in entries:
        print(f"  {rel}:{line}  {text}")
        if in_ci:
            print(f"::{level} file={rel},line={line}::{text}")


if __name__ == "__main__":
    sys.exit(main())

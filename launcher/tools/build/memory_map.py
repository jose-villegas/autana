#!/usr/bin/env python3
"""Account for internal memory and enforce budgets at IRAM placement sites.

python launcher/tools/build/memory_map.py --source-only [--root ROOT]
python launcher/tools/build/memory_map.py --check [--require-pin] BUILD...
python launcher/tools/build/memory_map.py BUILD... --update-budgets (all pinned variants)
python launcher/tools/build/memory_map.py BUILD... --write
python launcher/tools/build/memory_map.py BUILD... --tables DIR
python launcher/tools/build/memory_map.py BUILD...  (print documentation tables)
Documentation modes require a release build.
Scratch experiments: launcher/tools/build/iram_what_if.py --help
"""
import argparse
import csv
from bisect import bisect_left
import fnmatch
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

VARIANTS = ("release", "dev", "diag")
MAIN_VARIANT = VARIANTS[0]
# GNU ld zeros DWARF addresses for code removed by section garbage collection.
DWARF_DISCARDED_PC = 0
DWARF_ZERO_BASED_FILES_VERSION = 5
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools/render"))
sys.path.insert(0, str(ROOT / "launcher/tools/perf"))
sys.path.insert(0, str(ROOT / "scripts/gates"))
from check_doc_citations import shown_link
from capture import build_id
from code_layout import LayoutError, find_tool, run, symbols
from doc_tables import markdown, parse_table, collapsed
import svg_bars
from compile_db import compile_flags
from generated_blocks import apply_tables, block_body
from byte_sizes import MB_BYTES, size_label, total_label
from svg_bars import IDF_FILL, OURS_FILL, SLACK_FILL, DRAM_FILL, HEAP_FILL, RUNTIME_FILL
sys.path.insert(0, str(ROOT / "launcher/tools/device"))
from device_profile import load, require
from espressif import idf_commit, idf_drift, idf_pin, idf_python
from layout_pad import placed_sections
sys.path.insert(0, str(ROOT / "scripts/gates"))
from c_comments import scan
from c_constants import ConstantIndex

VARIANT_PATTERN = "|".join(map(re.escape, VARIANTS))
BUDGET = re.compile(r"IRAM budget: ((?:(?:" + VARIANT_PATTERN + r") )?\d+ B(?:, (?:(?:" + VARIANT_PATTERN + r") )?\d+ B)*)")
ATTRIBUTE = re.compile(r"\b(?:\w*IRAM_ATTR|\w*IRAM\w*_ATTR)\b|__attribute__\s*\(\(\s*section\s*\(\s*\"\.iram[^\"]*\"")
DEFINE = re.compile(r"^#define\s+(\w+)\s+(.+)$", re.M)
PLACEMENT = re.compile(r"\((?:noflash\w*|iram\w*)\)")
CONFIG_PLACEMENT = re.compile(r"CONFIG_\w*(?:(?:IN_IRAM|PLACE_\w*INTO_IRAM)\w*=y|PLACE_\w*INTO_FLASH=n)")
CLONE_SUFFIX = re.compile(r"(?:[.$][a-z_]+[.$]\d+|[.$]cold)+$")
BLOCK = "internal-memory-map"
TIERS_BLOCK = "memory-tiers"
HEADROOM_BLOCK = "internal-memory-headroom"
# The generated memory doc links the ESP32-S3 datasheet as any document does.
CHIP_DATASHEET = "espressif-esp32-s3-datasheet"
TIER_POLICY = (
    ("Internal SRAM", "stacks, ordinary mutable statics, DMA gather and bounce buffers, hot working data", "budget static storage and the largest allocation together"),
    ("PSRAM", "system buffers (`MEMORY_PSRAM`) and the visit TLSF heap (`MEMORY_APP`), including arena chunks (`app/app_arena.h`)", "keep frequently accessed working data internal where it fits"),
    ("Flash", "executable code, ordinary `static const` tables and mapped assets", "account for cache misses on bulk or scattered reads"),
)
CHARTS = {"pool": "docs/memory/images/internal-pool.svg", "components": "docs/memory/images/iram-components.svg"}
RUNTIME_HEAP = "docs/memory/data/runtime-heap.txt"
RUNTIME_LABEL = "In use at runtime (floor)"
DIFFERENCES_HEADING = "### Differs between variants"
COMPONENT_TOP_COUNT = 8
POOL_LEGEND_SPACING = 320
REGENERATE = "python launcher/tools/build/memory_map.py launcher/build launcher/build.dev launcher/build.diag --write"
UPDATE_BUDGETS = REGENERATE.rsplit(" ", 1)[0] + " --update-budgets"


LDGEN_ENTRIES = r"""
import json, os, re, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ldgen.fragments import Mapping, parse_fragment_file
from ldgen.sdkconfig import SDKConfig
args = json.loads(sys.argv[2])
os.environ.update(json.loads(Path(args["env-file"]).read_text(encoding="utf-8")))
config = SDKConfig(args["kconfig"], args["config"])
entries = set()
for path in args["fragments"]:
    for fragment in parse_fragment_file(path, config).fragments:
        if isinstance(fragment, Mapping):
            for obj, symbol, scheme in fragment.entries:
                if symbol and re.fullmatch(r"noflash\w*|iram\w*", scheme):
                    entries.add((fragment.archive, obj + ".*", symbol))
print(json.dumps(sorted(entries)))
"""


@dataclass
class Site:
    path: str
    line: int
    owner: str
    reason: str
    budget: int | dict | None
    archive: str
    entries: list | bool
    uses: list = field(default_factory=list)
    required: list = field(default_factory=list)

    @property
    def label(self):
        return f"{self.path}:{self.line}"


@dataclass
class Input:
    archive: str
    object: str
    symbol: str
    size: int
    literal: bool = False
    output: str = ".iram0.text"
    address: int | None = None


def preceding_comment(lines, index):
    end = index
    while index and lines[index - 1].lstrip().startswith("#"):
        index -= 1
    return " ".join(re.sub(r"^\s*#\s?", "", line).strip() for line in lines[index:end])


def components(root, metadata=None):
    root = root.resolve()
    if metadata is None:
        launcher = root / "launcher"
        cmake = (launcher / "CMakeLists.txt").read_text(encoding="utf-8")
        declarations = re.findall(r"\bset\s*\(\s*EXTRA_COMPONENT_DIRS\b\s*([^)]*)\)", cmake, re.I)
        if len(declarations) > 1 or re.search(r"\blist\s*\(\s*APPEND\s+EXTRA_COMPONENT_DIRS\b", cmake, re.I):
            raise ValueError("unsupported repeated EXTRA_COMPONENT_DIRS declaration")
        extras = declarations[0] if declarations else None
        parents = [launcher / "components"]
        if extras:
            for entry in re.findall(r'"([^";]+)"|([^\s";]+)', extras):
                value = next(part for part in entry if part).replace("${CMAKE_CURRENT_LIST_DIR}", str(launcher))
                if "$" in value:
                    raise ValueError(f"unsupported EXTRA_COMPONENT_DIRS: {value}")
                parents.append(launcher / value)
        paths = [launcher / "main"] + [path for parent in parents for path in sorted(parent.glob("*")) if path.is_dir()]
        return {"lib" + path.name + ".a": path.resolve() for path in paths if path.resolve().is_relative_to(root)}
    return {"lib" + name + ".a": Path(path).resolve()
            for name, path in zip(metadata["build_components"], metadata["build_component_paths"])
            if name and Path(path).resolve().is_relative_to(root)
            and "managed_components" not in Path(path).parts}


def parse_budget(reason):
    match = BUDGET.search(reason)
    if not match:
        return None
    clause = match.group(1)
    forms = {len(part.split()) for part in clause.split(", ")}
    if len(forms) > 1:
        raise ValueError("mixed plain and per-variant IRAM budget syntax")
    if clause[0].isdigit():
        return int(clause.split()[0])
    entries = re.findall(r"(" + VARIANT_PATTERN + r") (\d+) B", clause)
    if len(dict(entries)) != len(entries):
        raise ValueError("duplicate IRAM budget variant")
    return {name: int(value) for name, value in entries}


def sites(root, owned=None):
    found = []
    owned = components(root) if owned is None else owned
    paths = sorted({p for base in owned.values() for p in base.rglob("*") if p.suffix in {".c", ".h", ".lf"}})
    paths += sorted((root / "launcher").glob("sdkconfig.defaults*"))
    attribute_aliases = set()
    alias_sites = {}
    alias_uses = []
    budget_aliases = set()
    sources = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        comments = {comment.line + len(comment.raw_lines) - 1: comment.text
                    for comment in scan(path, text)} if path.suffix in {".c", ".h"} else {}
        sources.append((path, lines, comments))
        if path.suffix in {".c", ".h"}:
            for index, line in enumerate(lines):
                define = DEFINE.match(line)
                if define and ATTRIBUTE.search(define.group(2)):
                    alias = define.group(1)
                    attribute_aliases.add(alias)
                    if BUDGET.search(comments.get(index, "")):
                        budget_aliases.add(alias)
    for path, lines, comments in sources:
        name = path.relative_to(root).as_posix()
        owner = "/".join(name.split("/")[:4]) + "/" if "/apps/" in name else "engine"
        for index, line in enumerate(lines):
            if path.suffix in {".c", ".h"}:
                define = DEFINE.match(line)
                budget_alias = define and define.group(1) in budget_aliases
                if line.lstrip().startswith(("//", "/*", "*", "#")) and not budget_alias:
                    continue
                attributed = ATTRIBUTE.search(line) or any(re.search(r"\b" + re.escape(alias) + r"\b", line)
                                                            for alias in attribute_aliases)
                if not attributed and "IRAM budget:" not in comments.get(index, ""):
                    continue
                archive = next(archive for archive, directory in owned.items() if path.resolve().is_relative_to(directory.resolve()))
                if budget_alias:
                    entries = []
                else:
                    declaration = " ".join(lines[index:index + 5]).split(";", 1)[0]
                    declaration = re.sub(r"__attribute__\s*\(\(.*?\)\)", "", declaration)
                    function = re.search(r"\b(\w+)\s*\([^;{}]*\)\s*\{", declaration)
                    if not function:
                        if not attributed:
                            continue
                        raise ValueError(f"{name}:{index + 1}: unsupported IRAM declaration")
                    entries = [(path.stem, function.group(1))]
                    aliases = [alias for alias in attribute_aliases if re.search(r"\b" + re.escape(alias) + r"\b", line)]
                    if aliases:
                        alias_uses.append((aliases, name, index + 1, archive, entries))
                        if any(alias in budget_aliases for alias in aliases):
                            continue
                kind = "c"
            elif path.suffix == ".lf":
                if not re.match(r"\[mapping:", line):
                    continue
                stop = next((i for i in range(index + 1, len(lines)) if lines[i].startswith("[")), len(lines))
                body = "\n".join(entry for entry in lines[index:stop] if not entry.lstrip().startswith("#"))
                if not PLACEMENT.search(body):
                    continue
                archive = re.search(r"archive:\s*(\S+)", body).group(1)
                entries = True
                kind = "hash"
            else:
                if not CONFIG_PLACEMENT.fullmatch(line):
                    continue
                archive, entries, kind = "", [], "hash"
            reason = comments.get(index, "") if kind == "c" else preceding_comment(lines, index)
            if not reason:
                raise ValueError(f"{name}:{index + 1}: missing IRAM reason")
            budget = parse_budget(reason)
            if entries and budget is None:
                raise ValueError(f"{name}:{index + 1}: missing IRAM budget")
            reason = BUDGET.sub("", reason).strip()
            if not re.search(r"[A-Za-z][^.?!]*[.?!]", reason) or len(re.findall(r"[A-Za-z]+", reason)) < 2 or re.search(r"\b(?:TODO|TBD|FIXME)\b", reason, re.I):
                raise ValueError(f"{name}:{index + 1}: missing IRAM reason beyond budget")
            site = Site(name, index + 1, owner, reason, budget, archive, entries)
            if kind == "c" and entries and attributed:
                site.required.extend((obj, symbol, name, index + 1) for obj, symbol in entries)
            found.append(site)
            if path.suffix in {".c", ".h"} and budget_alias:
                alias_sites[define.group(1)] = site
    for aliases, name, line, archive, entries in alias_uses:
        for alias in aliases:
            site = alias_sites.get(alias)
            if site and site.archive == archive:
                site.entries.extend(entry for entry in entries if entry not in site.entries)
                site.uses.append((name, line))
                site.required.extend((obj, symbol, name, line) for obj, symbol in entries
                                     if (obj, symbol, name, line) not in site.required)
    return found


def commit_drift(commit, pinned_commit):
    """How a build's ESP-IDF commit differs from the pinned one, or "" when it is the pin."""
    return "; ".join(idf_drift({"commit": commit}, {"commit": pinned_commit}))


def clone_base(symbol):
    return CLONE_SUFFIX.sub("", symbol)


def matches_entry(item, archive, obj, symbol):
    return (fnmatch.fnmatch(item.archive, archive)
            and fnmatch.fnmatch(item.object.removesuffix(".obj").removesuffix(".o").removesuffix(".c"), obj)
            and fnmatch.fnmatch(clone_base(item.symbol), symbol))


def matches_site(item, site):
    return any(matches_entry(item, site.archive, obj, symbol) for obj, symbol in site.entries)


def required_copies(site, required, inputs, inlines):
    """Find the emitted copies and inline ranges for one required IRAM entry."""
    obj, symbol, path, _ = required
    copies = [item for item in inputs if not item.literal and matches_entry(item, site.archive, obj, symbol)]
    instances = [row for row in inlines
                 if (row[0] == path or row[0].endswith("/" + path)) and clone_base(row[1]) == symbol]
    return copies, instances


def ninja_rule(ninja, output):
    """Return the indented bindings of the Ninja rule producing output."""
    rule = re.search(r"^build " + re.escape(output) + r"(?= |:)[^\n]*\n((?:[ \t]+[^\n]*\n?)*)", ninja, re.M)
    if rule is None:
        raise ValueError(f"build.ninja has no rule for {output}")
    return rule[1]


def iram_entries(build, ninja=None):
    if ninja is None:
        ninja = (build / "build.ninja").read_text(encoding="utf-8")
    rule = ninja_rule(ninja, "esp-idf/esp_system/ld/sections.ld")
    binding = re.search(r"^  COMMAND = (.+)$", rule, re.M)
    if binding is None:
        raise ValueError("ldgen rule lacks a COMMAND binding")
    command = binding[1].replace("$:", ":").replace("$ ", " ").replace("$$", "$")
    if ".bat" in command:
        batch = re.match(r'"([^"\n]+\.bat)"|([^\s]+\.bat)', command)
        command = (build / next(value for value in batch.groups() if value)).read_text(encoding="utf-8")
    arguments = {key: value.strip('"') for key, value in re.findall(
        r'--(kconfig|config|env-file|fragments-list-file|fragments-list)\s+("[^"\n]*"|[^\s]+)', command)}
    if "fragments-list-file" in arguments:  # newer ldgen.cmake: one fragment path per line in a file
        listed = (build / arguments.pop("fragments-list-file")).read_text(encoding="utf-8")
        arguments["fragments"] = [line.strip() for line in listed.splitlines() if line.strip()]
    elif "fragments-list" in arguments:
        arguments["fragments"] = arguments.pop("fragments-list").split(";")
    if set(arguments) != {"kconfig", "config", "env-file", "fragments"}:
        raise ValueError("ldgen rule lacks configuration or fragment inputs")
    script = re.search(r'("[^"\n]*ldgen\.py"|[^\s"]*ldgen\.py)', command).group(1).strip('"')
    return json.loads(run(idf_python(), "-c", LDGEN_ENTRIES, str(Path(script).parent), json.dumps(arguments)))


def inline_instances(elf, sections):
    """Read every emitted inline range from the build ELF with pyelftools."""
    from elftools.elf.elffile import ELFFile
    from elftools.dwarf.descriptions import describe_form_class

    result = []
    with elf.open("rb") as stream:
        dwarf = ELFFile(stream).get_dwarf_info()
        if not dwarf.has_debug_info:
            raise ValueError(f"{elf}: DWARF debug info required for inline placement")
        for cu in dwarf.iter_CUs():
            base = cu.get_top_DIE().attributes.get("DW_AT_low_pc")
            for die in cu.iter_DIEs():
                if die.tag != "DW_TAG_inlined_subroutine":
                    continue
                origin = die.get_DIE_from_attribute("DW_AT_abstract_origin")
                while "DW_AT_abstract_origin" in origin.attributes:
                    origin = origin.get_DIE_from_attribute("DW_AT_abstract_origin")
                if "DW_AT_name" not in origin.attributes or "DW_AT_decl_file" not in origin.attributes:
                    continue
                name = origin.attributes["DW_AT_name"].value.decode()
                index = origin.attributes["DW_AT_decl_file"].value
                lines = dwarf.line_program_for_CU(origin.cu)
                files = lines["file_entry"]
                zero_based = origin.cu["version"] >= DWARF_ZERO_BASED_FILES_VERSION
                entry = files[index if zero_based else index - 1]
                source = Path(entry.name.decode())
                directory = entry.dir_index
                if zero_based or directory:
                    source = Path(lines["include_directory"][directory if zero_based else directory - 1].decode()) / source
                comp_dir = origin.cu.get_top_DIE().attributes.get("DW_AT_comp_dir")
                if comp_dir:
                    source = Path(comp_dir.value.decode()) / source
                ranges = []
                attrs = die.attributes
                if "DW_AT_ranges" in attrs:
                    address = base.value if base else 0
                    for entry in dwarf.range_lists().get_range_list_at_offset(attrs["DW_AT_ranges"].value, cu):
                        if hasattr(entry, "base_address"):
                            address = entry.base_address
                        else:
                            offset = 0 if entry.is_absolute else address
                            ranges.append((offset + entry.begin_offset, offset + entry.end_offset))
                elif "DW_AT_low_pc" in attrs:
                    low = attrs["DW_AT_low_pc"].value
                    high = attrs["DW_AT_high_pc"]
                    ranges.append((low, high.value + (low if describe_form_class(high.form) == "constant" else 0)))
                result.extend(inline_rows(source.resolve().as_posix(), name, ranges, sections))
    return result


def inline_rows(source, name, ranges, sections):
    for low, high in ranges:
        if low == DWARF_DISCARDED_PC or high <= low:
            continue
        section = next((key for key, (start, size) in sections.items()
                        if start <= low and high <= start + size), "outside linked sections")
        yield source, name, section, low, high


def check(placements, inputs, variant, owned, active, idf_commit=None, pinned_commit=None, exact=True, linker_entries=(), inlines=(), inspect_inline=True):
    errors = []
    drift = commit_drift(idf_commit, pinned_commit) if idf_commit is not None else None
    used = Counter()
    names = {}
    for item in inputs:
        base = clone_base(item.symbol)
        if item.output.startswith(".iram") or base == item.symbol:
            continue
        for archive, obj, symbol in linker_entries:
            if base == symbol and fnmatch.fnmatch(item.archive, archive) and fnmatch.fnmatch(item.object, obj):
                fix = ("mark it IRAM_ATTR in source so its clones are placed with it" if item.archive in owned else
                       "map the whole object or move the caller-facing entry; a linker mapping cannot name clones")
                message = f"ldgen: {archive}:{obj}:{symbol}: clone {item.symbol} is in {item.output}; {fix}"
                if message not in errors:
                    errors.append(message)
    for item in inputs:
        if not item.output.startswith(".iram"):
            continue
        matches = [site for site in placements if matches_site(item, site)]
        if len(matches) > 1:
            # A function attribute and a mapping may describe the same code; the function owns its budget.
            matches = sorted(matches, key=lambda site: site.path.endswith(".lf"))[:1]
        if not matches:
            if item.archive in owned and item.size:
                errors.append(f"{item.archive}({item.object}): {item.symbol}: IRAM symbol has no site")
            continue
        site = matches[0]
        used[site.label] += item.size
        names.setdefault(site.label, set()).add(item.symbol)
    report = []
    for site in placements:
        size = used[site.label]
        if site.budget is None:
            continue
        enabled = active(site)
        if not enabled:
            if size:
                errors.append(f"{site.label}: compiled-out site owns {size} B")
        else:
            for required in site.required:
                _, symbol, _, _ = required
                copies, instances = required_copies(site, required, inputs, inlines)
                if not copies and not instances and inspect_inline:
                    errors.append(f"{site.label}: {symbol}: no emitted copy or inline instance")
                outside = sorted({item.output for item in copies if not item.output.startswith(".iram")})
                if outside:
                    errors.append(f"{site.label}: {symbol}: out-of-line copy in {', '.join(outside)}; "
                                  "check compiler clones and linker mappings")
                for source, name, section, low, high in instances:
                    if not section.startswith(".iram"):
                        errors.append(f"{site.label}: {symbol}: inlined copy in {section} "
                                      f"[{low:#x}, {high:#x}); keep it out of line with noinline")
            if not size and not site.required:
                errors.append(f"{site.label}: placed nothing in this build")
            if exact:
                budget = site.budget
                if isinstance(budget, dict):
                    if variant not in budget:
                        errors.append(f"{site.label}: missing {variant} IRAM budget")
                        continue
                    budget = budget[variant]
                if size != budget:
                    message = f"{site.label}: measured {size} B, budget {budget} B; set the budget to {size} B"
                    if drift:
                        print(f"NOTE IDF drift: {drift}: {message}")
                    else:
                        errors.append(f"{message}; run `{UPDATE_BUDGETS}`")
        report.append((site, size, sorted(names.get(site.label, []))))
    if errors:
        raise ValueError("\n".join(errors))
    return report

def preprocessed_lines(build, root, paths=None):
    alive = set()
    commands = json.loads((build / "compile_commands.json").read_text(encoding="utf-8"))
    for entry in commands:
        source = Path(entry["file"])
        if not source.is_absolute():
            source = Path(entry["directory"]) / source
        source = source.resolve()
        if not source.is_relative_to(root) or (paths is not None and source not in paths):
            continue
        command = compile_flags(entry)
        # No stdin: one inherited from a parent without a usable handle fails the start on Windows.
        done = subprocess.run([*command, "-E", entry["file"]], cwd=entry["directory"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
        if done.returncode != 0:
            # The caller reports stderr's last line: name the file and the exit code there, as a
            # compiler that dies without a word (seen on Windows) would leave nothing to go on.
            said = (done.stderr.strip().splitlines() or ["no stderr"])[-1]
            raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout,
                                                f"{entry['file']}: preprocessor exit {done.returncode:#x}: {said}")
        output = done.stdout
        path, number = None, 0
        for line in output.splitlines():
            marker = re.match(r'^# (\d+) "([^"]+)"', line)
            if marker:
                number = int(marker[1])
                path = Path(marker[2])
                if not path.is_absolute():
                    path = Path(entry["directory"]) / path
                path = path.resolve()
            else:
                if path and line.strip():
                    alive.add((path, number))
                number += 1
    return alive


def fragment_entries(site, root, config):
    lines = (root / site.path).read_text(encoding="utf-8").splitlines()
    stack, entries = [], []
    for line in lines[site.line:]:
        if line.startswith("["):
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        branch = re.fullmatch(r"\s*(if|elif) (\w+) = (y|n):", line)
        otherwise = line.strip() == "else:"
        while stack and (indent < stack[-1][0] or (indent == stack[-1][0] and not (otherwise or branch and branch[1] == "elif"))):
            stack.pop()
        if branch:
            kind, name, value = branch.groups()
            condition = config.get("CONFIG_" + name, "n") == value
            if kind == "if":
                stack.append([indent, condition, condition])
            elif stack and stack[-1][0] == indent:
                stack[-1][1] = condition and not stack[-1][2]
                stack[-1][2] |= condition
            else:
                raise ValueError(f"{site.label}: elif without if")
        elif otherwise:
            if not stack or stack[-1][0] != indent:
                raise ValueError(f"{site.label}: else without if")
            stack[-1][1] = not stack[-1][2]
            stack[-1][2] = True
        elif re.match(r"\s*(?:if|elif)\b", line):
            raise ValueError(f"{site.label}: unsupported linker condition: {line.strip()}")
        elif PLACEMENT.search(line) and all(enabled for _, enabled, _ in stack):
            selector = line.strip().split()[0].split(":")
            entries.append((selector[0], selector[1] if len(selector) == 2 else "*"))
    return entries


def build_sites(root, build):
    placements = sites(root, build["owned"])
    # A budgeted macro lives at its uses. Only a queried header line needs every translation unit.
    locations = {site.label: site.uses or [(site.path, site.line)] for site in placements}
    paths = {root / path for lines in locations.values() for path, _ in lines if path.endswith((".c", ".h"))}
    alive = preprocessed_lines(build["build"], root, None if any(p.suffix == ".h" for p in paths) else paths)
    enabled = {}
    for site in placements:
        site.required = [entry for entry in site.required if (root / entry[2], entry[3]) in alive]
        if site.path.endswith(".lf"):
            site.entries = fragment_entries(site, root, build["config"])
            enabled[site.label] = bool(site.entries)
        else:
            enabled[site.label] = any((root / path, line) in alive for path, line in locations[site.label])
    return placements, lambda site: enabled[site.label]


def configuration(text):
    values = dict(re.findall(r"^(CONFIG_\w+)=(.*)$", text, re.M))
    values.update({name: "n" for name in re.findall(r"^# (CONFIG_\w+) is not set$", text, re.M)})
    return values


def rounding(script, end):
    region = re.search(r"\.iram0\.text_end(?:\s*\([^)]*\))?\s*:[^{]*\{([^}]*)\}", script)
    if not region:
        raise ValueError("linker script has no IRAM text_end region")
    split = region.group(1)
    alignment = re.search(r"\.\s*=\s*ALIGN\(([^)]+)\)", split)
    if not alignment:
        raise ValueError("linker script has no IRAM split alignment")
    def value(expression):
        try:
            return int(expression.strip(), 0)
        except ValueError:
            definition = re.search(r"\b" + re.escape(expression.strip()) + r"\s*=\s*(0x[\da-fA-F]+|\d+)\s*;", script)
            if not definition:
                raise ValueError(f"unresolved linker alignment: {expression}")
            return int(definition.group(1), 0)
    granularity = value(alignment.group(1))
    pad = re.search(r"\.\s*\+=\s*([^;]+);", split[:alignment.start()])
    prefetch = value(pad.group(1)) if pad else 0
    return granularity, prefetch, ((end + prefetch + granularity - 1) // granularity) * granularity - end


def map_inputs(text, elf_symbols):
    section = ""
    pending = ""
    inputs = []
    sections = {}
    constants = {}
    literals = []
    iram_names = {}
    addresses = sorted(elf_symbols)
    for line in text.splitlines():
        wrapped = re.match(r"^(\.\S+)\s*$", line)
        if wrapped:
            section = wrapped.group(1)
            pending = section
            continue
        output = re.match(r"^(\.\S+)\s+(0x[\da-f]+)\s+(0x[\da-f]+)", line)
        if output:
            section, address, size = output.groups()
            sections[section] = (int(address, 16), int(size, 16))
        if pending == section:
            output = re.match(r"\s+(0x[\da-f]+)\s+(0x[\da-f]+)\s*$", line)
            if output:
                sections[section] = tuple(int(value, 16) for value in output.groups())
        constant = re.match(r"\s+(0x[\da-f]+)\s+(_\w+)\s*=", line)
        if constant:
            constants[constant.group(2)] = int(constant.group(1), 16)
    for output, input_section, address, size, origin in placed_sections(text.splitlines()):
        if not output or not (output.startswith(".iram") or input_section.startswith((".text.", ".literal.", ".iram"))):
            continue
        match = re.search(r"([^/\\\s]+\.a)\(([^)]+)\)", origin)
        if not match:
            continue
        archive, obj = match.groups()
        if not size:
            continue
        if input_section.startswith(".iram") and input_section.endswith(".literal"):
            literals.append((archive, obj, input_section.removesuffix(".literal"), size, output))
            continue
        if input_section.startswith((".text.", ".literal.")):
            symbol = input_section.split(".", 2)[2]
            inputs.append(Input(archive, obj, symbol, size, input_section.startswith(".literal."), output, address))
        else:
            members = [(start, name, count) for start in addresses[bisect_left(addresses, address):bisect_left(addresses, address + size)]
                       for name, count in [elf_symbols[start]] if count and not name.startswith("$")]
            if members and len({clone_base(name) for _, name, _ in members}) == 1:
                iram_names[(archive, obj, input_section)] = members[0][1]
            if len(members) == 1:
                start, name, _ = members[0]
                inputs.append(Input(archive, obj, name, size, output=output, address=start))
            elif members:
                total = sum(count for _, _, count in members)
                for number, (start, name, count) in enumerate(members):
                    inputs.append(Input(archive, obj, name, count + (size - total if number == 0 else 0), output=output, address=start))
            else:
                inputs.append(Input(archive, obj, input_section, size, output=output))
    for archive, obj, key, size, output in literals:
        inputs.append(Input(archive, obj, iram_names.get((archive, obj, key), key + ".literal"), size, True, output))
    return inputs, sections, constants


def build_variant(build):
    build_id = (build / "build_id.txt").read_text(encoding="utf-8").strip()
    variant = build_id.rsplit("-", 1)[-1]
    if variant not in VARIANTS:
        raise ValueError(f"unknown build variant: {build_id}")
    return build_id, variant


def read_link(build, root=ROOT, *, inspect_inline=False):
    """Read the linked image inputs shared by the layout and placement checks."""
    build = build.resolve()
    metadata = json.loads((build / "project_description.json").read_text(encoding="utf-8"))
    elf = build / metadata["app_elf"]
    records = symbols(find_tool("nm"), elf, records=True)
    elf_symbols = {record.address: (record.name, record.size) for record in records if record.size is not None}
    mapfile = elf.with_suffix(".map")
    maptext = mapfile.read_text(encoding="utf-8")
    placed_inputs, sections, constants = map_inputs(maptext, elf_symbols)
    inputs = [item for item in placed_inputs if item.output.startswith(".iram")]
    scripts = build / "esp-idf/esp_system/ld"
    script = "\n".join((scripts / name).read_text(encoding="utf-8") for name in ("sections.ld", "memory.ld"))
    # The map evaluates linker constants even when their definitions use arithmetic.
    script += "\n" + "\n".join(f"{key} = {value};" for key, value in constants.items())
    end = sections[".iram0.text"][0] + sections[".iram0.text"][1]
    align, pad, slack = rounding(script, end)
    config = configuration((build / "sdkconfig").read_text(encoding="utf-8"))
    regions = {name: (int(address, 16), int(size, 16)) for name, address, size in
               re.findall(r"^(iram0_0_seg|dram0_0_seg)\s+(0x[\da-f]+)\s+(0x[\da-f]+)", maptext, re.M)}
    build_id, variant = build_variant(build)
    ninja = (build / "build.ninja").read_text(encoding="utf-8")
    return dict(build=build, elf=elf, maptext=maptext, ninja=ninja, records=records, metadata=metadata,
                owned=components(root, metadata), build_id=build_id, variant=variant,
                idf_commit=idf_commit(metadata["idf_path"]), inputs=inputs,
                placed_inputs=placed_inputs, linker_entries=iram_entries(build, ninja),
                inlines=inline_instances(elf, sections) if inspect_inline else (),
                sections=sections, constants=constants, align=align, pad=pad, slack=slack,
                config=config, regions=regions)


def read_build(build, root=ROOT, *, inspect_inline=False):
    link = read_link(build, root, inspect_inline=inspect_inline)
    link["size"] = json.loads(run(idf_python(), str(Path(link["metadata"]["idf_path"]) / "tools/idf_size.py"),
                                  "--format", "json2", str(link["elf"].with_suffix(".map"))))
    return link


def update_budgets(root, builds):
    labels = [build["variant"] for build in builds]
    if len(labels) != len(set(labels)):
        raise ValueError("duplicate budget build variant")
    missing = [variant for variant in VARIANTS if variant not in labels]
    if missing:
        raise ValueError("budget update missing variants: " + ", ".join(missing))
    pin = idf_pin(root)
    for build in builds:
        drift = commit_drift(build["idf_commit"], pin["commit"])
        if drift:
            raise ValueError(f"cannot update budgets: {drift}")
    measured, files = {}, {}
    for build in builds:
        for site, size, _ in build["report"]:
            if size or (build.get("active") and build["active"](site)):
                measured.setdefault((site.path, site.line), {})[build["variant"]] = size
    for (name, line), sizes in sorted(measured.items()):
        if name not in files:
            files[name] = ((root / name).read_bytes().decode("utf-8"), [])
        text, edits = files[name]
        prefix = "".join(text.splitlines(keepends=True)[:line - 1])
        matches = list(BUDGET.finditer(prefix))
        values = set(sizes.values())
        clause = str(next(iter(values))) + " B" if len(values) == 1 else ", ".join(
            f"{variant} {sizes[variant]} B" for variant in VARIANTS if variant in sizes)
        previous = matches[-1].group(1)
        print(f"{name}:{line}: {previous} -> {clause}")
        edits.append((matches[-1].start(1), matches[-1].end(1), clause))
    for name, (text, edits) in files.items():
        for start, end, clause in sorted(edits, reverse=True):
            text = text[:start] + clause + text[end:]
        (root / name).write_bytes(text.encode("utf-8"))
    print(f"Updated IRAM budgets: {len(measured)} active sites")


def iram_bytes(sections):
    """IRAM a build links, from linked sections by name; .iram0.text_end is
    only the alignment the split rounds up to."""
    return sum(size for name, (_, size) in sections.items() if name.startswith(".iram") and name != ".iram0.text_end")


def pool_range(start, size, heap_start):
    return size, start + size - heap_start


def dram_bytes(sections):
    """Linked DRAM data, excluding the alias reservation for IRAM."""
    return sum(size for name, (_, size) in sections.items()
               if name.startswith(".dram") and name != ".dram0.dummy")


def parse_runtime_heap(text):
    """Capture blocks contain the JSON object printed by autana heap --json."""
    captures = {}
    for block in re.split(r"\n\s*\n", text.strip()):
        build = build_id(block)
        variant = build.rsplit("-", 1)[-1]
        if variant not in VARIANTS or variant in captures:
            raise ValueError(f"runtime heap: invalid or duplicate build {build}")
        current = captures[variant] = dict(build_id=build, phases={})
        lines = block.splitlines()
        if lines[0] != f"BUILD_ID={build}":
            raise ValueError("runtime heap: build id must start the block")
        for line in lines[1:]:
            unmeasured = re.fullmatch(r"unmeasured: (\S.*)", line)
            if unmeasured and not current["phases"] and "unmeasured" not in current:
                current["unmeasured"] = unmeasured[1]
                continue
            phase = re.fullmatch(r"phase=(boot|app:.+?) (\{.*\})", line)
            if "unmeasured" in current or not phase or phase[1] in current["phases"]:
                raise ValueError(f"runtime heap build {build}: invalid phase: {line}")
            reading = json.loads(phase[2])
            # autana heap --json adds the low-water mark since boot as "min".
            if (not {"free", "largest", "total"} <= set(reading) <= {"free", "largest", "total", "min"}
                    or any(type(value) is not int or value < 0 for value in reading.values())):
                raise ValueError(f"runtime heap build {build}: invalid reading: {phase[2]}")
            if not reading["largest"] <= reading["free"] <= reading["total"]:
                raise ValueError(f"runtime heap build {build}: require largest <= free <= total")
            current["phases"][phase[1]] = reading
    missing = set(VARIANTS) - captures.keys()
    if missing:
        raise ValueError("runtime heap: missing variants: " + ", ".join(sorted(missing)))
    if any("boot" not in capture["phases"] and "unmeasured" not in capture for capture in captures.values()):
        raise ValueError("runtime heap: every captured variant requires a boot phase or an unmeasured reason")
    return captures


def read_runtime_heap(root):
    return parse_runtime_heap((root / RUNTIME_HEAP).read_text(encoding="utf-8"))


def runtime_floor(capture):
    """The phase with the least free heap, or None for a build the capture could not measure."""
    if "unmeasured" in capture:
        return None
    apps = [(phase, reading) for phase, reading in capture["phases"].items() if phase.startswith("app:")]
    return min(apps or [("boot", capture["phases"]["boot"])], key=lambda item: item[1]["free"])


def iram_headroom(slack, pad):
    # The prefetch pad must remain after added instructions to keep the split fixed.
    return max(0, slack - pad)


def runtime_note(capture, build_id):
    floor = runtime_floor(capture)
    if floor is None:
        return "not measured at runtime: " + capture["unmeasured"]
    phase, _ = floor
    # Engine docs name no app; the capture file keeps which one it was.
    note = "after boot" if phase == "boot" else "after opening the app that leaves the least"
    if capture["build_id"] != build_id:
        note += f"; capture from build {capture['build_id']}"
    return note


def runtime_headline(variant, capture, pool, slack, build_id, heap):
    floor = runtime_floor(capture)
    if floor is None:
        return (f"{variant}: {size_label(heap)} linked internal heap ({runtime_note(capture, build_id)}) "
                f"of the {size_label(pool)} shared pool; IRAM can grow {slack} B before it costs heap.")
    _, reading = floor
    above = reading["total"] - heap
    if above < 0:
        raise ValueError(f"{variant}: runtime total is smaller than linked heap")
    return (f"{variant}: {size_label(reading['free'])} free of its {size_label(reading['total'])} internal heap at its floor "
            f"({runtime_note(capture, build_id)}), largest block {size_label(reading['largest'])}, "
            f"{size_label(heap)} of that heap is linked in the {size_label(pool)} pool and "
            f"{size_label(above)} lies outside it, added by ESP-IDF at runtime. IRAM can grow {slack} B before it costs heap.")


def render_tiers(builds, root, runtime=None):
    runtime = read_runtime_heap(root) if runtime is None else runtime
    builds = sorted(builds, key=lambda build: VARIANTS.index(build["variant"]))
    release = next(build for build in builds if build["variant"] == MAIN_VARIANT)
    paths = ("launcher/main/app/app_arena.h", "launcher/main/gfx/gfx.h")
    texts = {path: (root / path).read_text(encoding="utf-8") for path in paths}
    values = {record.name: value for record, value in ConstantIndex(texts).visible(texts)}
    reserve = values["APP_ARENA_SYSTEM_RESERVE_BYTES"]
    framebuffer = values["GFX_FRAMEBUFFER_BYTES"]
    profile = load(profile_dir=root / "launcher/tools/device/device_profiles")
    sram = require(profile, "DP_SRAM_BYTES", int)
    psram = require(profile, "DP_PSRAM_BYTES", int)
    pools, heaps = [], []
    for build in builds:
        size, heap = pool_range(*build["regions"]["dram0_0_seg"], build["constants"]["_heap_start"])
        pools.append(f"{build['variant']} {size_label(size)} ({size} B)")
        floor = runtime_floor(runtime[build["variant"]])
        heaps.append(f"{build['variant']} {size_label(heap)} linked, " +
                     (f"{size_label(floor[1]['total'])} at runtime, {size_label(floor[1]['free'])} free at floor" if floor else "not measured at runtime"))
    shared = release["regions"]["dram0_0_seg"][1]
    pool = f"{size_label(shared)} ({shared} B)" if all(build["regions"]["dram0_0_seg"][1] == shared for build in builds) else "; ".join(pools)
    config = release["config"]
    flash = config["CONFIG_ESPTOOLPY_FLASHSIZE"].strip('"')
    partition_path = root / "launcher" / config["CONFIG_PARTITION_TABLE_CUSTOM_FILENAME"].strip('"')
    with partition_path.open(encoding="utf-8", newline="") as source:
        partitions = {row[0].strip(): (row[1].strip(), int(row[4].strip(), 0))
                      for row in csv.reader(line for line in source if line.strip() and not line.lstrip().startswith("#"))}
    app = sum(size for kind, size in partitions.values() if kind == "app")
    assets = partitions["assets"][1]
    chip = shown_link(root, CHIP_DATASHEET)
    sizes = (
        f"{size_label(sram)} chip total {chip}; {pool} shared IRAM/DRAM pool; "
        f"[internal heap](../memory/images/internal-pool.svg) {'; '.join(heaps)}",
        f"{size_label(psram)} total {chip}; {size_label(reserve)} system reserve, the {size_label(framebuffer)} full framebuffer among it; "
        f"{size_label(psram - reserve)} at most for the app region, taken at boot (IDF use reduces it)",
        f"{size_label(int(flash.removesuffix('MB')) * MB_BYTES)} total; {size_label(app)} app partition; {size_label(assets)} assets partition",
    )
    rows = [(tier, size, placement, rule) for (tier, placement, rule), size in zip(TIER_POLICY, sizes)]
    return (f"> Generated by: `{REGENERATE}`\n\n" + markdown(["Tier", "Size", "Current placement", "Rule"], rows)
            + "\nKB = 1024 B; MB = 1024 KB. Linked is the heap range the link leaves; at runtime is the heap the board reports, which also spans SRAM outside the linked pool that ESP-IDF adds at runtime (the ROM-reserved area above the pool, among others); free at floor is the lowest free-heap reading after boot and after opening each app (a reading, not the heap's low-water mark), from [runtime-heap.txt](../memory/data/runtime-heap.txt).\n"
            + "Reserve and framebuffer sizes come from source headers, flash size from the build's sdkconfig and partitions from the partition table it names, chip totals from the device profile (datasheet), and pool/heap from the build.\n")


def render_headroom(builds, runtime=None, root=ROOT):
    """One sentence per build on how much room is left, for the top of the map's document."""
    runtime = read_runtime_heap(root) if runtime is None else runtime
    builds = sorted(builds, key=lambda b: VARIANTS.index(b["variant"]))
    lines = [f"> Generated by: `{REGENERATE}`", ""]
    for build in builds:
        lines.extend([runtime_headline(build["variant"], runtime[build["variant"]],
                                       build["regions"]["dram0_0_seg"][1],
                                       iram_headroom(build["slack"], build["pad"]), build["build_id"],
                                       pool_range(*build["regions"]["dram0_0_seg"], build["constants"]["_heap_start"])[1]), ""])
    return "\n".join(lines)


def render(builds, root=ROOT):
    builds = sorted(builds, key=lambda b: VARIANTS.index(b["variant"]))
    labels = [b["variant"] for b in builds]
    headers = [f"{b['build_id']} (IDF {b['idf_commit'][:12]})" for b in builds]
    release = next((build for label, build in zip(labels, builds) if label == MAIN_VARIANT), None)
    if release is None:
        raise ValueError(f"documentation tables require a {MAIN_VARIANT} build")
    lines = [f"> Generated by: `{REGENERATE}`", "", "Bytes from each build's ELF, link map, sdkconfig and ESP-IDF size JSON. Heap is a link-time range, not runtime free memory.", ""]
    pin = idf_pin()
    for commit in dict.fromkeys(b["idf_commit"] for b in builds if commit_drift(b["idf_commit"], pin["commit"])):
        lines.extend([f"Built on IDF {commit[:12]}; launcher/idf-pin.json pins {pin['commit'][:12]}, so measured bytes can differ from the budgets.", ""])
    rows = []
    for name in ("iram0_0_seg", "dram0_0_seg"):
        rows.append((name + " shared alias", *(f"{hex(b['regions'][name][0])}–{hex(sum(b['regions'][name]))} ({b['regions'][name][1]} B)" for b in builds)))
    rows.append(("DIRAM used (idf_size)", *(next(region['used'] for region in b['size']['layout'] if region['name'] == 'DIRAM') for b in builds)))
    keys = sorted({name for b in builds for name in b["sections"] if name.startswith((".iram", ".dram"))})
    for key in keys:
        rows.append((key, *(b["sections"].get(key, (0, 0))[1] for b in builds)))
    for label, field in (("Split granularity", "align"), ("Prefetch pad", "pad"), ("Slack including pad", "slack")):
        rows.append((label, *(b[field] for b in builds)))
    for key in ("_iram_end", "_data_start", "_bss_start", "_bss_end", "_heap_start", "_heap_low_start"):
        if any(key in b["constants"] for b in builds):
            rows.append((key, *(hex(b["constants"][key]) if key in b["constants"] else "absent" for b in builds)))
    lines += ["Builds: " + "; ".join(headers), "", collapsed("Regions and boundaries", markdown(["Region / boundary", *labels], rows)), "Split follows `CONFIG_ESP_SYSTEM_MEMPROT_FEATURE`; alignment and prefetch padding are read from the linked scripts and map.", ""]
    components = [Counter() for _ in builds]
    for b, counts in zip(builds, components):
        for item in b["inputs"]:
            counts[item.archive] += item.size
    names = sorted(set().union(*components), key=lambda name: (-max(c[name] for c in components), name))
    placements = [Counter() for _ in builds]
    for build, counts in zip(builds, placements):
        for item in build["inputs"]:
            placement = "our sites" if item.archive == "libmain.a" or any(
                matches_site(item, site) for site, _, _ in build["report"]) else "IDF"
            counts[(item.archive, placement)] += item.size
        ours = sum(size for (_, placement), size in counts.items() if placement == "our sites")
        if ours != sum(size for _, size, _ in build["report"]):
            raise ValueError(f"{build['variant']}: our sites component bytes differ from site table")
    component_rows = [(name, placement, *(c[(name, placement)] for c in placements))
                      for name in names for placement in ("our sites", "IDF")
                      if any(c[(name, placement)] for c in placements)]
    component_rows.append(("Linker fill / split slack", "unattributed", *(iram_bytes(b["sections"]) - sum(c.values()) for b, c in zip(builds, components))))
    lines += [collapsed("IRAM components by placement", markdown(["IRAM component", "Placement", *labels], component_rows))]
    reports = [b["report"] for b in builds]
    rows = []
    site_labels = sorted({site.label for report in reports for site, _, _ in report})
    for label in site_labels:
        records = [next((record for record in report if record[0].label == label), None) for report in reports]
        site = next(record[0] for record in records if record)
        budget = ", ".join(f"{name} {value}" for name, value in site.budget.items()) if isinstance(site.budget, dict) else site.budget
        rows.append((site.owner, site.label, ", ".join(sorted({name for record in records if record for name in record[2]})),
                     *(record[1] if record else "not built" for record in records), budget, site.reason))
    show_owner = any(row[0] != "engine" for row in rows)
    if not show_owner:
        rows = [row[1:] for row in rows]
    lines += [markdown([*(["Owner"] if show_owner else []), "Placement site", "Symbols", *labels, "Budget B", "Reason"], rows)]
    differences = []
    for name in names:
        counts = [c[name] for c in components]
        if len(set(counts)) == 1:
            continue
        groups = [Counter() for _ in builds]
        for b, group in zip(builds, groups):
            for item in b["inputs"]:
                if item.archive == name and not item.literal:
                    group[(item.object, item.symbol)] += item.size
        changed = sorted(symbol for symbol in set().union(*groups) if len({g[symbol] for g in groups}) > 1)
        for obj, symbol in changed:
            print(f"{name}:{obj}:{symbol}: " + ", ".join(f"{label} {group[(obj, symbol)]} B" for label, group in zip(labels, groups)))
        exclusive = []
        for index, group in enumerate(groups):
            unique = [symbol for symbol in group if all(not other[symbol] for j, other in enumerate(groups) if j != index)]
            exclusive.append(", ".join(f"{obj}:{symbol} ({group[(obj, symbol)]} B)" for obj, symbol in sorted(unique, key=lambda symbol: (-group[symbol], symbol))))
        differences.append((name, *counts, *exclusive))
    lines += [DIFFERENCES_HEADING, "", "Exclusive symbols are absent from IRAM in every other listed variant. The console reports the full symbol-level diff.", "",
              collapsed("Variant differences", markdown(["Component", *labels, *(label + " only" for label in labels)], differences))]
    return "\n".join(lines)


def chart(kind, body, runtime=None, root=ROOT):
    if kind not in CHARTS:
        raise ValueError(f"unknown chart kind: {kind}")
    headers, components = parse_table(body, "IRAM component", ("Placement",))
    variants = [variant for variant in VARIANTS if variant in headers]
    _, regions = parse_table(body, "Region / boundary", variants)
    _, sites_table = parse_table(body, "Placement site", variants)
    region_rows = {row["Region / boundary"]: row for row in regions}
    def region(name, variant):
        if name not in region_rows:
            raise ValueError(f"Region / boundary: missing row {name}")
        return region_rows[name][variant]
    def number(value):
        return 0 if value == "not built" else int(value)
    ours = {}
    for variant in variants:
        ours[variant] = sum(number(row[variant]) for row in components if row["Placement"] == "our sites")
        if ours[variant] != sum(number(row[variant]) for row in sites_table):
            raise ValueError(f"{variant}: our sites component bytes differ from site table")
    def alias(name, variant):
        value = region(name + " shared alias", variant)
        match = re.fullmatch(r"(0x[0-9a-f]+)–(0x[0-9a-f]+) \((\d+) B\)", value)
        if not match:
            raise ValueError(f"invalid shared alias: {value}")
        start, end, size = match.groups()
        if int(end, 16) - int(start, 16) != int(size):
            raise ValueError(f"inconsistent shared alias: {value}")
        return start, end, int(size)
    command = chart_command(kind)
    if kind == "pool":
        runtime = read_runtime_heap(root) if runtime is None else runtime
        build_ids = {variant: match[1] for variant in variants
                     for match in [re.search(r"(?:Builds: |; )([^ ;]+-" + re.escape(variant) + r") \(IDF ", body)] if match}
        if len(build_ids) != len(variants):
            raise ValueError("pool chart: missing build ids")
        rows, scales, overlays, totals = [], [], [], []
        legend = [("ESP-IDF IRAM", IDF_FILL), ("IRAM we place", OURS_FILL),
                  ("Split slack incl. pad", SLACK_FILL), ("DRAM data + BSS", DRAM_FILL),
                  ("Internal heap", HEAP_FILL)]
        for variant in variants:
            start, end, size = alias("dram0_0_seg", variant)
            iram = iram_bytes({name: (0, int(region(name, variant))) for name in region_rows if name.startswith(".iram")})
            slack = int(region("Slack including pad", variant))
            data_start, heap_start = (int(region(name, variant), 16) for name in ("_data_start", "_heap_start"))
            if iram + slack != data_start - int(start, 16):
                raise ValueError(f"{variant}: IRAM and split slack do not end at _data_start")
            sections = {name: (0, int(region(name, variant))) for name in region_rows if name.startswith(".dram")}
            # Alignment gaps belong to the static DRAM range.
            dram = heap_start - data_start
            if dram < dram_bytes(sections):
                raise ValueError(f"{variant}: linked DRAM sections exceed the static range")
            _, heap = pool_range(int(start, 16), size, heap_start)
            counts = (iram - ours[variant], ours[variant], slack, dram, heap)
            if sum(counts) != size:
                raise ValueError(f"{variant}: pool segments do not sum to shared alias")
            capture = runtime[variant]
            floor = runtime_floor(capture)
            total = floor[1]["total"] if floor else heap
            above = total - heap
            if above < 0:
                raise ValueError(f"{variant}: runtime total is smaller than linked heap")
            segments = [(label, count, fill) for (label, fill), count in zip(legend, counts)]
            if floor:
                segments.append(("Heap outside the linked pool", above, HEAP_FILL))
            left = iram_headroom(slack, int(region("Prefetch pad", variant)))
            step = int(region("Split granularity", variant))
            headroom = f"free {size_label(floor[1]['free'])}" if floor else f"linked heap {size_label(heap)}"
            rows.append((variant, segments,
                         (f"free {size_label(floor[1]['free'])}, largest {size_label(floor[1]['largest'])} of {size_label(total)} internal heap" if floor
                          else f"linked heap {size_label(heap)} (not measured at runtime)"),
                         (runtime_note(capture, build_ids[variant]),
                          f"IRAM left before the next {step} B split step: {left} B; past it, every byte comes from the heap ({headroom})")))
            overlays.append([(RUNTIME_LABEL, heap_start - int(start, 16), total - floor[1]["free"], RUNTIME_FILL, "in use", "free")] if floor else [])
            scales.append(size + above)
            if floor:
                totals.append(total)
        start, end, _ = alias("dram0_0_seg", variants[0])
        iram_start, _, _ = alias("iram0_0_seg", variants[0])
        return svg_bars.bars(command, "Shared internal memory pool", "Measured free floor and largest block; linked ranges in address order", rows, max(scales),
                             (f"IRAM alias starts at {iram_start}; axis shows the DRAM alias", "1 KB = 1024 B"), [*legend, (RUNTIME_LABEL, RUNTIME_FILL)],
                             (start, f"measured heap total {size_label(max(totals))}" if totals else end),
                             inside=True, overlays=overlays, headline=True, legend_spacing=POOL_LEGEND_SPACING,
                             ticks=((int(end, 16) - int(start, 16), f"pool end {end}, {size_label(int(end, 16) - int(start, 16))}"),))
    def idf_parts(variant):
        """ESP-IDF-placed bytes by archive, and the unattributed linker fill."""
        parts, fill = Counter(), None
        for row in components:
            if row["Placement"] == "IDF":
                parts[row["IRAM component"]] += int(row[variant])
            elif row["IRAM component"] == "Linker fill / split slack":
                fill = int(row[variant]) - int(region("Slack including pad", variant))
        if fill is None:
            raise ValueError("IRAM component: missing row Linker fill / split slack")
        return parts, fill
    idf, fill = idf_parts(MAIN_VARIANT)
    ordered = sorted(idf.items(), key=lambda item: (-item[1], item[0]))
    selected = [(name.removeprefix('lib').removesuffix('.a'), count) for name, count in ordered[:COMPONENT_TOP_COUNT]]
    selected.extend([("other", sum(count for _, count in ordered[COMPONENT_TOP_COUNT:])), ("Linker fill", fill)])
    total = sum(count for _, count in selected)
    rows = [(label, [(label, count, IDF_FILL)], f"{count} B, {count / total:.1%}") for label, count in selected]
    totals = [f"{variant} {total_label(sum(parts.values()) + rest)}" for variant in variants for parts, rest in [idf_parts(variant)]]
    return svg_bars.bars(command, f"ESP-IDF IRAM by component — {MAIN_VARIANT}",
                         f"Shares of {total_label(total)} ESP-IDF IRAM incl. linker fill; top {COMPONENT_TOP_COUNT} archives, the rest summed as other", rows,
                         max(count for _, count in selected), ("ESP-IDF IRAM incl. linker fill: " + "; ".join(totals),
                                                               "Unattributed linker fill excludes split slack and prefetch pad."))


def chart_command(kind):
    return f"python launcher/tools/build/memory_map.py --chart {kind} {CHARTS[kind]}"


def write_chart(kind, body, output, root=ROOT):
    svg_bars.write(output, chart(kind, body, root=root))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", nargs="*", type=Path)
    parser.add_argument("--root", type=Path, default=ROOT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--source-only", action="store_true")
    modes.add_argument("--write", action="store_true")
    modes.add_argument("--tables", type=Path)
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--update-budgets", action="store_true")
    modes.add_argument("--chart", nargs=2, metavar=("KIND", "OUT"))
    parser.add_argument("--require-pin", action="store_true", help="fail when a build differs from the pinned IDF commit")
    args = parser.parse_args()
    try:
        if args.chart:
            kind, out = args.chart
            write_chart(kind, block_body(args.root, BLOCK), out, root=args.root)
            return 0
        if args.source_only:
            placements = sites(args.root)
            if not placements:
                raise ValueError("no IRAM placement sites")
            print(f"IRAM source gate: {len(placements)} sites checked (launcher/CMakeLists.txt and IDF project component discovery)")
            return 0
        if not args.builds:
            parser.error("build directories required unless --source-only")
        builds = [read_build(build, args.root, inspect_inline=args.check or args.update_budgets) for build in args.builds]
        pin = idf_pin(args.root)
        errors = []
        for build in builds:
            try:
                placements, active = build_sites(args.root.resolve(), build)
                build["active"] = active
                drift = commit_drift(build["idf_commit"], pin["commit"])
                if args.require_pin and drift:
                    errors.append(f"{build['variant']}: IDF drift: {drift}")
                build["report"] = check(placements, build["placed_inputs"], build["variant"], build["owned"], active, build["idf_commit"], pin["commit"], exact=not args.update_budgets, linker_entries=build["linker_entries"], inlines=build.get("inlines", ()), inspect_inline=args.check or args.update_budgets)
                if args.check and not build["report"]:
                    raise ValueError("no budgeted IRAM sites")
            except ValueError as error:
                errors.append(f"{build['variant']}: {error}")
                continue
            if args.update_budgets:
                continue
            for site, size, names in build["report"]:
                print(f"{build['variant']}: {site.owner} {site.label}: {size} B" +
                      (" (note: compiled out)" if not active(site) else ""))
            print(f"PASS IRAM {build['variant']}: {len(build['report'])} sites checked")
        if errors:
            raise ValueError("\n".join(errors))
        if args.update_budgets:
            update_budgets(args.root, builds)
            return 0
        if args.check:
            return 0
        body = render(builds, root=args.root)
        blocks = {BLOCK: body, TIERS_BLOCK: render_tiers(builds, args.root), HEADROOM_BLOCK: render_headroom(builds, root=args.root)}
        if args.write:
            with tempfile.TemporaryDirectory() as directory:
                tables = Path(directory)
                for name, text in blocks.items():
                    (tables / (name + ".md")).write_text(text, encoding="utf-8")
                apply_tables(args.root, tables)
            for kind, name in CHARTS.items():
                write_chart(kind, body, args.root / name, root=args.root)
        elif args.tables:
            args.tables.mkdir(parents=True, exist_ok=True)
            for name, text in blocks.items():
                (args.tables / (name + ".md")).write_text(text, encoding="utf-8")
            for kind, name in CHARTS.items():
                write_chart(kind, body, args.tables / name, root=args.root)
        else:
            print("\n".join(blocks.values()))
        return 0
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "compiler command failed").strip().splitlines()[-1]
        print(f"FAIL IRAM: {detail}", file=sys.stderr)
        return 1
    except (ValueError, OSError, LayoutError, subprocess.SubprocessError) as error:
        print(f"FAIL IRAM: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

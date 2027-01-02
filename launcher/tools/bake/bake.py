#!/usr/bin/env python3
"""Cached bakes: the content a pack needs, named by a digest of what makes them.

    python launcher/tools/bake/bake.py list [PATH ...] [--missing] [--kind mesh|reference|fit|levels|texture|colours|sound]
    python launcher/tools/bake/bake.py bake [PATH ...] [--kind KIND ...] [--only OUTPUT ...] [--again] [--out DIR]
                                            [--from-run N ...]
    python launcher/tools/bake/bake.py lock [PATH ...] [--from-run N ... [--partial] | --seed] [--cache DIR]
    python launcher/tools/bake/bake.py check [PATH ...]
    python launcher/tools/bake/bake.py fetch [PATH ...] [--cache DIR] [--offline]
    python launcher/tools/bake/bake.py path OUTPUT [--cache DIR] [--offline]
    python launcher/tools/bake/bake.py publish

PATH is what build_pack.py takes; with none, launcher/main is searched. A
bake's key is a SHA-256 of its kind, its recipe (the parsed import and
renderer settings and the scene inputs its look reads), its sources (an LFS
pointer's oid stands for the file, so no source is downloaded) and the code
of the tool that makes it. LOCK, written only by this tool, records for
each key the SHA-256 of the bytes made for it.
A mesh bake traces rays on the CPU and makes other bytes on another CPU model; a reference set traces on
the CUDA GPU and makes other bytes on another GPU model. So the Bakes workflow makes them all on one
self-hosted runner (docs/assets/Bakes.md); a run records each row's host and CPU vendor, and the GPU of a
bake made on one, and a rerun adopts only what an earlier attempt made on a matching host.

A fitted renderer has a CPU start (`<entry>.start.bundle`), a GPU reference set
(`<entry>.reference.tar.xz`, reference_set.pack_references), a GPU fit without rest levels
(`<entry>.fit.bundle`), CPU levels (`<entry>.levels.bundle`) and CPU colours (`<entry>.bundle`). Each later key
names its inputs' locked bytes; only the final bundle enters a pack. The reference set is keyed on what it reads
(reference_set.ReferenceInputs), not on the start, so fits that share those inputs share it. A fit reads
only locked bytes, so it makes the same bytes on any GPU in the pinned environment.
A renderer with `textures` adds a CPU texture bake (`<entry>.texture.pack`, r3d/texture/) whose key
names its mesh's locked bytes (a fitted renderer's levels), or those `bake` made of it in the same command; its
entries join that mesh's pack. A fitted renderer's colours are solved with its texture drawn, so their key names both.

`list` prints every bake with its key, or with `--missing` those a run must make: LOCK has no row for it, or a
seeded one. `bake` makes each of them into the cache (produce.py), and with `--out` also copies each one there as it is made, the folder a CI
run uploads, so a run cut short still uploads what it finished; `--from-run N` first takes run N's uploads made on a
host like this one into the cache, so a rerun makes only what is left; `--only` limits it to the named outputs and
`--again` re-makes them even when locked, a fit from fresh references, to compare a new make with the lock
(the lock keeps its row). `lock` drops the rows nothing needs, writes the rows it has and then fails naming the bakes still
without one, or with `--partial` only names them;
`--from-run N` adds the rows CI run N made, from its uploads; a run still going is refused unless `lock` runs
in it. It is the only way a new bake row is written. Sound bakes use the CPU Bakes run. It repeats, so the meshes of a Bakes run
and the fits of a Bakes GPU run lock together, so every locked file can be published; `--seed`
locks the keys LOCK lacks, keeping every row it has: a new key takes the bytes
of the stale row for the same output when there is one, else the tree's file,
and each new row is marked `seeded`: its bytes
were carried over, not made by the code its key names. `check` fails when LOCK lacks a
needed key or holds one nothing needs.

`fetch` puts every
locked file in the cache, from the release when it is not there; `--offline`
never downloads; `path` fetches one bake by its output's name (`NAME.glb`)
and prints where it is, for a tool that reads it. `publish`, on main in CI only, uploads each locked file the
release lacks, taking a row's file from the run that made it. The cache is %LOCALAPPDATA%/autana/bakes, else
$XDG_CACHE_HOME/autana/bakes, else ~/.cache/autana/bakes, shared by every
clone. Standard library only; Python 3.12 or later.
"""

import argparse
import ast
import bisect
import concurrent.futures
import contextvars
import dataclasses
import fnmatch
import functools
import hashlib
from importlib import import_module, util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import tomllib
from types import SimpleNamespace
import urllib.error
import urllib.request
import zipfile
from http import HTTPStatus

TOOLS = pathlib.Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(REPO / "scripts/gates"))
sys.path.insert(0, str(REPO / "scripts/lib"))
from autana_config import user_cache_dir
from http_get import get, transient

from build import packages  # noqa: E402
from build.c_enum import read_enum  # noqa: E402
from build.c_header import read_define  # noqa: E402
from bake import code_units, tool_cache  # noqa: E402
from c_lexer import c_code  # noqa: E402
from r3d.mesh_bundle import SUFFIX as BUNDLE_SUFFIX
from r3d.worker_pool import worker_pool  # noqa: E402
from r3d.import_settings import (  # noqa: E402
    BLEND_SUFFIX, SettingsError, content_checksum, far_skin_region, flight_camera, seal_camera, source_digest,
)

LOCK = REPO / "launcher" / "bakes.lock"
# The git index an unpacked build_pack.py --export carries (r3d/tool_export.py).
INDEX = REPO / "launcher" / "tools" / "git-index.txt"
RELEASE_TAG = "bakes"
RELEASE_URL = f"https://github.com/jose-villegas/autana/releases/download/{RELEASE_TAG}/"
API_URL = "https://api.github.com/repos/jose-villegas/autana"
# A fit's start, the mesh its fit begins from.
START_MARKER = ".start"
START_SUFFIX = START_MARKER + BUNDLE_SUFFIX
FIT_MARKER = ".fit"
LEVELS_MARKER = ".levels"
# A fit's reference set, packed (reference_set.pack_references).
REFERENCE_MARKER = ".reference"
REFERENCE_SUFFIX = ".tar.xz"
DOWNLOAD_TIMEOUT_S = 60
# A rename into the cache another process holds open is retried this often, waiting a growing step.
PLACE_ATTEMPTS = 8
PLACE_WAIT_S = 0.05
RUN_ARTIFACTS = "bakes-*"
CACHE_VARIABLE = "AUTANA_BAKE_CACHE"
# A lock row's fields, in file order: "host" is the system and machine a run made the bytes on, since a
# bake is reproducible only on one kind of host, and "gpu" the GPU a bake made on one ran on (a fit, a reference
# set traced on CUDA); a seeded row has neither.
ROW_FIELDS = ("output", "source", "key", "sha256", "size", "run", "host", "gpu", "seeded")
# What a seeded row carries over from the row whose bytes it takes: the bytes and where they were made.
CARRIED_FIELDS = ("output", "source", "sha256", "size", "run", "host", "gpu")
CPUINFO = pathlib.Path("/proc/cpuinfo")
NVIDIA_SMI_NAME = ("nvidia-smi", "--query-gpu=name", "--format=csv,noheader")
NVIDIA_SMI_DRIVER = ("nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
GPU_QUERY_TIMEOUT_S = 10
# Each stage's entry scripts. Its code is their import closure (see stage_files), the C and the
# submodules its files compile, and the requirements beside them. An entry named `file.py:function` keys only
# the code that function and the closure's import-time statements reach (see stage_units).
# Both the import and hidden-card references choose cards on the same probes.
CARD_PROBES = ("r3d/reference_set.py:probe_views", "r3d/reference_set.py:probe_face")
CARD_ALLOCATION = "r3d/mesh_import.py:allocated_geometry"
STAGES = {
    "poses": ("anim/track_host.py", "anim/keys_file.py", "anim/tracks_asset.py"),
    "mesh": ("r3d/mesh_import.py:write_baked", *CARD_PROBES),
    # The parts of a mesh bake a stopped run keeps (r3d/bake_stages.py), each made from the ones before it.
    "mesh_simplified": ("r3d/mesh_import.py:simplified_source", *CARD_PROBES),
    "mesh_far_level": ("r3d/mesh_import.py:bake_far_level", *CARD_PROBES),
    "reference": ("r3d/reference_set.py:prepare_references", "r3d/reference_set.py:pack_references",
                  "r3d/reference_set.py:reference_inputs", "r3d/reference_set.py:canonical",
                  "r3d/reference_set.py:poses_text", "r3d/reference_render.py:render_sets",
                  "r3d/reference_render.py:reference_variant", CARD_ALLOCATION),
    # One traced pose of a reference set (produce.PoseStore): the source it is traced from and its trace and files.
    "reference_pose": ("r3d/reference_render.py:reference_source", "r3d/reference_render.py:REFERENCE_NORMALS",
                       "r3d/reference_render.py:write_pose", CARD_ALLOCATION, *CARD_PROBES),
    # The same without the card choice, whose effect on one pose is the hidden faces its rays cross.
    "traced_pose": ("r3d/reference_render.py:loaded", "r3d/reference_render.py:traceable",
                    "r3d/reference_render.py:reference_variant",
                    "r3d/reference_render.py:crossed_faces", "r3d/reference_render.py:REFERENCE_NORMALS",
                    "r3d/reference_render.py:write_pose"),
    "fit": ("r3d/fit/stage.py:fit", "r3d/reference_set.py:unpack_references"),
    # Part of a levels bake where <scene>.weld.toml names the renderer: it has no file or lock row of its own.
    "weld": ("r3d/lod/colour_steps.py:welded_fit",),
    "levels": ("r3d/lod/levels_stage.py:levels",),
    "colours": ("r3d/colours/colours_stage.py:colours", "r3d/reference_set.py:unpack_references"),
    "blend": ("gltf/blend_skin_to_glb.py",),
    "sound": ("audio/sound_import.py",),
    "texture": ("r3d/texture/texture_stage.py:texture",),
    "sh_probes": ("r3d/sh_probe_bake.py:bake",),
}
BLEND_EXPORT = "gltf/blend_skin_to_glb.py"
GLB_SUFFIX = ".glb"
# The order kinds are made in: a mesh reads the export of its .blend, a fit its start and reference set.
KINDS = ("blend", "mesh", "reference", "fit", "levels", "texture", "colours", "sound", "sh_probes")
# The kinds whose key names the locked bytes of a bake before them, so a run makes them after it.
FOLLOWING_KINDS = ("levels", "texture", "colours")
# A textured renderer's texture bake: its materials' LTEX entries and its mesh's LUVS (r3d/texture/), as a pack.
TEXTURE_SUFFIX = ".texture.pack"
WAITS = {"levels": "waits for its fit", "texture": "waits for its mesh", "colours": "waits for its levels and texture"}
# What a fit whose key waits for its inputs asks for, when the same run would make it.
BAKE_INPUTS_FIRST = "bake its start and reference set first: bake.py bake --kind mesh, then --kind reference"
SOUND_SUFFIX = ".sond"


def entry_file(entry):
    return (TOOLS / entry.partition(":")[0]).resolve()


ENTRIES = {entry_file(entry) for entries in STAGES.values() for entry in entries}
REQUIREMENTS_NAME = "requirements.txt"
REQUIREMENTS_GLOB = "requirements*.txt"
C_SUFFIXES = (".c", ".cc", ".cpp", ".h", ".hpp")
# Token kinds that carry no code: a comment or blank-line edit does not rebake.
SKIPPED_TOKENS = {"COMMENT", "NL", "ENCODING"}
SHAPE_TOKENS = {"NEWLINE", "INDENT", "DEDENT"}
QUOTED_INCLUDE = re.compile(rb'^\s*#\s*include\s*"([^"]+)"', re.MULTILINE)
INCLUDE_LINE = re.compile(rb'^[ \t]*#[ \t]*include\b[^\n]*\n?', re.MULTILINE)
# What a module-level constant may be built from when it is read without running the module.
CONSTANT_NAMES = {"pathlib": pathlib, "Path": pathlib.Path, "os": os, "str": str, "sorted": sorted, "tuple": tuple, "list": list}


class RowsUnavailable(SettingsError):
    """A camera path's held-out rows cannot be sampled on this host (no host sampler)."""


class BakeMissing(Exception):
    """One or more bakes are not available; the message names each."""


class BakeUnlocked(BakeMissing):
    """Every bake that is not available waits for LOCK to get a row for its key."""


@dataclasses.dataclass(frozen=True)
class Bake:
    output: str            # the file it makes: "<id>.bundle"
    source: pathlib.Path   # the file that asks for it
    holder: str            # the scene object, or the import variant, it is made for
    kind: str              # one of KINDS
    key: str               # SHA-256 hex of everything that determines it
    suffix: str
    tree: pathlib.Path     # the path its import or scene names: how build_pack matches it to an entry
    job: object = dataclasses.field(default=None, compare=False, repr=False)
    scene: object = dataclasses.field(default=None, compare=False, repr=False)
    stages: dict = dataclasses.field(default=None, compare=False, repr=False)
    packed: bool = dataclasses.field(default=True, compare=False)  # a pack holds it: not an export, a fit's start or its levels
    start: object = dataclasses.field(default=None, compare=False, repr=False)  # a fit's or its reference set's start Bake
    reference: object = dataclasses.field(default=None, compare=False, repr=False)  # a fit's reference set Bake
    texture: object = dataclasses.field(default=None, compare=False, repr=False)  # the texture Bake colours draw with


def default_cache():
    """AUTANA_BAKE_CACHE when a process sets it (a build with a cache of its own), else the user cache."""
    if os.environ.get(CACHE_VARIABLE):
        return pathlib.Path(os.environ[CACHE_VARIABLE])
    return user_cache_dir() / "bakes"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def git_lines(*args):
    """git's lines for `args`; in a tree unpacked from build_pack.py --export, which is no checkout,
    the same lines read from the index it carries (INDEX): `ls-files -s`, `ls-files *.py` and
    `ls-files -- FOLDER`, the three this tool asks."""
    if (REPO / ".git").exists() or not INDEX.is_file():
        return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL).stdout.splitlines()
    rows = INDEX.read_text(encoding="utf-8").splitlines()
    paths = [row.partition("\t")[2] for row in rows]
    if args == ("ls-files", "-s"):
        return rows
    if args == ("ls-files", "*.py"):
        return [path for path in paths if path.endswith(".py")]
    if args[:2] == ("ls-files", "--") and len(args) == 3:
        return [path for path in paths if path.startswith(args[2].rstrip("/") + "/")]
    raise SettingsError(f"git {' '.join(args)}: {relative(INDEX)} answers only the index's listings")


@functools.cache
def submodules():
    """{path: pinned commit} of every submodule .gitmodules names, from the index: no checkout
    needed. A submodule the index lacks fails, since its code would drop out of every key."""
    found = {}
    for line in git_lines("ls-files", "-s"):
        meta, _, path = line.partition("\t")
        mode, commit = meta.split()[:2]
        if mode == "160000":
            found[(REPO / path).resolve()] = commit
    named = [line.split("=", 1)[1].strip() for line in (REPO / ".gitmodules").read_text(encoding="utf-8").splitlines()
             if line.strip().startswith("path")]
    lost = [path for path in named if (REPO / path).resolve() not in found]
    if lost:
        raise SettingsError(f"the checkout is incomplete: .gitmodules names {', '.join(lost)}, the index has "
                            "no gitlink; keys made from it would leave that code out, so none are made")
    return found


@functools.cache
def tracked_modules():
    """The names a tracked .py file or package can be imported as: an import of one of them that
    no root holds is code this tool could not place, not a third-party package."""
    names = set()
    for line in git_lines("ls-files", "*.py"):
        path = pathlib.PurePosixPath(line)
        names.add(path.parent.name if path.name == "__init__.py" else path.stem)
    return names


def module_facts(path):
    """A module's tree, the module-level constants that can be read without running it, and the
    directories it puts on sys.path."""
    return _module_facts(path, path.read_bytes())


@functools.cache
def _module_facts(path, source):
    tree = ast.parse(source, str(path))
    constants = {**CONSTANT_NAMES, "__file__": str(path)}
    added = []
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            try:
                constants[targets[0].id] = eval(compile(ast.Expression(node.value), str(path), "eval"),
                                                {"__builtins__": {}}, constants)
            except Exception:  # a constant that needs the module to run names no file
                pass
        call = node.value if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) else None
        if call is not None and ast.unparse(call.func) in ("sys.path.insert", "sys.path.append"):
            try:
                added.append(pathlib.Path(eval(compile(ast.Expression(call.args[-1]), str(path), "eval"),
                                               {"__builtins__": {}}, constants)).resolve())
            except Exception as error:
                raise SettingsError(f"{path}: cannot read the directory {ast.unparse(call)} adds, so what "
                                    f"it imports through it cannot be keyed ({error})") from None
    return tree, constants, tuple(added)


module_facts.cache_clear = _module_facts.cache_clear


def module_file(name, package, level, roots):
    """The file `import name` loads from `package` at relative `level`, searched in `roots` for an
    absolute import, or None when no root holds it."""
    return find_module(name, package if level else "", level, tuple(roots))


_request = contextvars.ContextVar("bake_request", default=None)


def batch(function):
    """Keep path and stage lookups local to a single outer library call."""
    @functools.wraps(function)
    def run(*args, **kwargs):
        if _request.get() is not None or tool_cache.enabled:
            return function(*args, **kwargs)
        token = _request.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _request.reset(token)
    return run


def command_cache(function):
    cached = functools.cache(function)

    @batch
    @functools.wraps(function)
    def lookup(*args, **kwargs):
        if tool_cache.enabled:
            return cached(*args, **kwargs)
        request = _request.get()
        if function not in request:
            request[function] = functools.cache(function)
        return request[function](*args, **kwargs)

    lookup.cache_clear = cached.cache_clear
    return lookup


@command_cache
def find_module(name, package, level, roots):
    parts = name.split(".") if name else []
    if level:
        bases = [TOOLS.joinpath(*package.split(".")[:len(package.split(".")) - level + 1])]
    else:
        bases = roots
    for base in bases:
        for path in (base.joinpath(*parts).with_suffix(".py") if parts else None, base.joinpath(*parts) / "__init__.py"):
            if path is not None and path.is_file():
                return path.resolve()
    return None


@functools.cache
def imports_bake(tree):
    return any(isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] == "bake"
               for node in code_units.walked_nodes(tree))


@functools.cache
def imported_names(tree):
    """(name, level) of every import in a module, the module itself and each name taken from it."""
    return tuple(_imported_names(tree))


def _imported_names(tree):
    for node in code_units.walked_nodes(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, 0) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield node.module or "", node.level
            yield from (((node.module + "." if node.module else "") + alias.name, node.level) for alias in node.names)


@batch
def closure(entries, stop=(), consumers=False, roots=()):
    """The entries' import closure, including packages, under TOOLS, `roots` (the folders of entries run as
    scripts) or sys.path roots the code adds. A file in `stop`, any file under bake/, and, unless `consumers`,
    a file that imports this tool (it consumes bakes, so it makes none) are neither counted nor followed.
    Unplaced tracked imports fail."""
    roots = [TOOLS, *roots]
    while True:
        known = len(roots)
        found, pending, unplaced = set(), [(TOOLS / entry).resolve() for entry in entries], []
        while pending:
            path = pending.pop()
            if path in found or path in stop:
                continue
            tree, _, added = module_facts(path)
            if path.is_relative_to(TOOLS / "bake") or (not consumers and imports_bake(tree) and path not in ENTRIES):
                continue
            found.add(path)
            roots += [directory for directory in added if directory not in roots]
            package = ".".join(path.relative_to(TOOLS).parts[:-1]) if path.is_relative_to(TOOLS) else ""
            for depth in range(len(package.split(".")) if package else 0):
                init = TOOLS.joinpath(*package.split(".")[:depth + 1], "__init__.py")
                if init.is_file():
                    pending.append(init.resolve())
            for name, level in imported_names(tree):
                target = module_file(name, package, level, roots)
                if target is not None:
                    pending.append(target)
                elif level == 0 and name and name.split(".")[0] not in sys.stdlib_module_names:
                    unplaced.append((path, name.split(".")[0]))
        if len(roots) == known:
            break
    lost = sorted({(relative(path), name) for path, name in unplaced
                   if name in tracked_modules() and module_file(name, "", 0, roots) is None})
    if lost:
        raise SettingsError("imports of tracked modules bake.py cannot place, so their code would be left "
                            "out of the key (only top-level sys.path calls are read): "
                            + ", ".join(f"{name} in {path}" for path, name in lost))
    return sorted(found)


def plumbing_lines(tree):
    """The lines of a module's import statements and sys.path edits: where its code lives, not what it
    computes. The files they reach are in the stage by content, so a move that rewrites them keys the same."""
    lines = set()
    for node in code_units.walked_nodes(tree):
        plumbing = isinstance(node, (ast.Import, ast.ImportFrom))
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            plumbing = ast.unparse(node.value.func) in ("sys.path.insert", "sys.path.append")
        if plumbing:
            lines.update(range(node.lineno, node.end_lineno + 1))
    return lines


def string_statement_spans(tree):
    """Spans of statements that are only a string, which compute nothing."""
    return [((node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset))
            for node in code_units.walked_nodes(tree) if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)]


def line_tokens(path):
    """(line, kind, text) of a file's tokens that carry code: no comments, docstrings, blank lines or import
    plumbing."""
    source = path.read_bytes()
    return _line_tokens(source, _module_facts(path, source)[0])


@functools.cache
def _line_tokens(data, tree):
    skipped = plumbing_lines(tree)
    strings = string_statement_spans(tree)
    kept = []
    with io.BytesIO(data) as source:
        for token in tokenize.tokenize(source.readline):
            kind = tokenize.tok_name[token.type]
            if kind in SKIPPED_TOKENS or token.start[0] in skipped:
                continue
            if any(start <= token.start < end for start, end in strings):
                continue
            kept.append((token.start[0], kind, "" if kind in SHAPE_TOKENS else token.string))
    return tuple(kept)


def code_tokens(path, lines=None, skip=(), tokens=None):
    """A file's tokens, or those of lines `lines` (first, last) outside the `skip` spans, without comments,
    docstrings, blank lines, layout or import plumbing: the same on every Python from 3.12, and wherever the
    file lives. `tokens` is the file's line_tokens when the caller has them."""
    if tokens is None:
        tokens = line_tokens(path)
    if lines is not None:
        first, last = lines
        tokens = tokens[bisect.bisect_left(tokens, (first,)):bisect.bisect_left(tokens, (last + 1,))]
    return _code_tokens(tokens, tuple(skip))


@functools.cache
def _code_tokens(tokens, skip):
    kept = []
    for line, kind, text in tokens:
        if skip and any(a <= line <= b for a, b in skip):
            continue
        if kind == "NEWLINE" and (not kept or kept[-1][0] in SHAPE_TOKENS):
            continue
        kept.append([kind, text])
    return kept


def c_content(path):
    """C content without includes, comments or blank lines, with outside-literal spacing normalized.
    Literal bytes and directive newlines count; the included headers count separately."""
    data = INCLUDE_LINE.sub(b"", pathlib.Path(path).read_bytes())
    content = c_code(data.decode("utf-8", errors="surrogateescape"))
    return hashlib.sha256(content.encode("utf-8", errors="surrogateescape")).hexdigest()


@command_cache
def stage_files(stage):
    """The files whose code makes `stage`'s output: its entries' closure, stopping at another stage's
    entry script, whose key or output the stage already names."""
    own = {entry_file(entry) for entry in STAGES[stage]}
    return closure(sorted({str(path.relative_to(TOOLS)) for path in own}), ENTRIES - own)


@command_cache
def stage_units(stage):
    """The units (code_units.Unit) of `stage`'s files its entry functions reach, and the names the walk could
    not place (each counts its whole module)."""
    return _stage_units(STAGES[stage], tuple((path, module_facts(path)[0]) for path in stage_files(stage)))


@functools.lru_cache(maxsize=len(STAGES))
def _stage_units(stage_entries, modules):
    paths = dict(modules)
    roots = [TOOLS, *dict.fromkeys(directory for path in paths for directory in module_facts(path)[2])]

    def find(path, name, level):
        package = ".".join(path.relative_to(TOOLS).parts[:-1]) if path.is_relative_to(TOOLS) else ""
        return module_file(name, package, level, roots)

    walk = code_units.Walk(paths, find, paths.__getitem__)
    entries = [(entry_file(entry), entry.partition(":")[2]) for entry in stage_entries]
    return walk.units(entries), walk.unresolved


def c_includes(sources, include_dirs):
    """`sources` and every header they reach by #include "...", found beside the includer or in
    `include_dirs`, as the compiler searches; <...> system headers are not followed."""
    found, pending = set(), [pathlib.Path(path).resolve() for path in sources]
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found.add(path)
        for name in QUOTED_INCLUDE.findall(path.read_bytes()):
            for base in (path.parent, *include_dirs):
                header = (base / name.decode()).resolve()
                if header.is_file():
                    pending.append(header)
                    break
    return sorted(found)


def path_constants(value):
    if isinstance(value, pathlib.Path):
        return [value.resolve()]
    if isinstance(value, (tuple, list)):
        return [path for item in value for path in path_constants(item)]
    return []


def input_module(path):
    """Load a module that declares a data input hook."""
    if path.is_relative_to(TOOLS):
        name = path.relative_to(TOOLS).with_suffix("").parts
        return import_module(".".join(name[:-1] if name[-1] == "__init__" else name))
    spec = util.spec_from_file_location(path.stem, path)
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def header_calls(tree):
    return tuple(node for node in code_units.walked_nodes(tree) if isinstance(node, ast.Call)
                 and code_units.reads_header(node))


@command_cache
def header_defines(header, header_text):
    """A named math constant can depend on other headers, so share values only within the request."""
    values = {}
    for name in re.findall(r"^#define\s+(\w+)\s+[^\n]+", header_text, re.MULTILINE):
        try:
            values[name] = read_define(header, name)
        except RuntimeError:
            pass
    return values


def native_inputs(files, units=None):
    """Data inputs from hooks callable as bake_inputs() and what the stage compiles. With `units`, the stage's
    (stage_units), a header whose constants none of them reads does not count.

    Each module-level path constant naming a C file counts with the
    quoted headers it reaches, and one inside a submodule counts as that submodule's pinned commit, so
    a clone that never checked the submodule out keys it the same."""
    pinned, sources, keyed = submodules(), [], {}

    def holder(item):
        return next((root for root in pinned if item == root or item.is_relative_to(root)), None)

    defines, enums = {}, {}
    for path in files:
        tree, constants, _ = module_facts(path)
        hook = next((node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "bake_inputs"), None)
        if hook is not None:
            args = hook.args
            if len(args.posonlyargs) + len(args.args) == len(args.defaults) and None not in args.kw_defaults:
                keyed[relative(path)] = digest(input_module(path).bake_inputs())
        headers = set()
        for node in header_calls(tree):
            try:
                header = pathlib.Path(eval(compile(ast.Expression(node.args[0]), str(path), "eval"),
                                           {"__builtins__": {}}, constants)).resolve()
            except (NameError, TypeError, ValueError, IndexError):
                continue
            headers.add(header)
            if units is not None and not any(unit.path == path and unit.lines[0][0] <= node.lineno <= unit.lines[0][1]
                                             for unit in units):
                continue
            if node.func.id == "read_enum":
                name = (node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                        else None)
                by_name = enums.setdefault(header, {})
                if name not in by_name:
                    by_name[name] = read_enum(header, name)
                continue
            if header not in defines:
                try:
                    header_text = header.read_text(encoding="utf-8")
                except OSError as error:
                    raise SettingsError(f"{path}:{node.lineno}: cannot resolve read_define header: {error}") from error
                defines[header] = header_defines(header, header_text)
        for value in constants.values():
            for item in path_constants(value):
                if holder(item) is not None:
                    keyed[relative(holder(item))] = pinned[holder(item)]
                elif item not in headers and item.suffix in C_SUFFIXES and item.is_file():
                    sources.append(item)
    # Literal defines and enums are data inputs; their include chains are not compiled by the stage.
    for header, values in defines.items():
        keyed[relative(header)] = digest(sorted(values.items()))
    for header, values in enums.items():
        key = relative(header)
        keyed[key] = digest([keyed.get(key), sorted((name or "", members) for name, members in values.items())])
    for item in c_includes(sources, packages.include_roots()):
        if holder(item) is not None:
            keyed[relative(holder(item))] = pinned[holder(item)]
        else:
            keyed[relative(item)] = c_content(item)
    return keyed


def requirement_lines(path):
    lines = (line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def package_name(text):
    return re.split(r"[=<>!~\[@; ]", text, maxsplit=1)[0].lower().replace("-", "_").replace(".", "_")


@command_cache
def requirement_pins(stage):
    """(file, line) of every requirement a stage's key counts (see pinned_requirements)."""
    return pinned_requirements(stage_files(stage))


@functools.cache
def tracked_requirements():
    """The requirements*.txt files git tracks under TOOLS: a scratch copy of the tree in an ignored folder
    holds others, which no key counts."""
    return [REPO / line for line in git_lines("ls-files", "--", relative(TOOLS))
            if fnmatch.fnmatch(pathlib.PurePosixPath(line).name, REQUIREMENTS_GLOB)]


def pinned_requirements(paths):
    """(file, line) of each line of the requirements.txt beside one of `paths`, and of each line of any
    tracked requirements*.txt under TOOLS naming a package one of them imports (the fit's GPU packages, for one)."""
    imported = {package_name(name.split(".")[0]) for path in paths
                for name, level in imported_names(module_facts(path)[0]) if level == 0 and name}
    pins = set()
    for near in {path.parent / REQUIREMENTS_NAME for path in paths}:
        if near.is_file():
            pins.update((relative(near), line) for line in requirement_lines(near))
    for listed in tracked_requirements():
        pins.update((relative(listed), line) for line in requirement_lines(listed) if package_name(line) in imported)
    return tuple(sorted(pins))


def units_digests(units):
    """A digest per file of its units' tokens in file order, so moving one statement past another counts."""
    files, read = {}, {}
    for unit in units:
        if unit.path not in read:
            read[unit.path] = line_tokens(unit.path)
        files.setdefault(unit.path, []).extend(code_tokens(unit.path, *unit.lines, read[unit.path]))
    return [digest(tokens) for tokens in files.values() if tokens]


@batch
def tool_digests():
    """tool_digest of every stage, by stage name."""
    return {stage: tool_digest(stage) for stage in STAGES}


class ToolDigests:
    """Look up stages on demand and share source hashes within one bakes_in call."""

    def __init__(self):
        self.sources = {}

    def __getitem__(self, stage):
        return tool_digest(stage)


@command_cache
def tool_digest(stage):
    cache = tool_cache.current() if tool_cache.enabled else None
    return cache.lookup(stage, compute_tool_digest) if cache else compute_tool_digest(stage)


def compute_tool_digest(stage):
    """The code of a stage by content alone: its files' tokens and the C they compile as a sorted list of
    digests, no paths, so a move or rename keys the same; plus the submodules it builds and the
    requirements it counts."""
    paths = stage_files(stage)
    units = stage_units(stage)[0] if all(":" in entry for entry in STAGES[stage]) else None
    native = native_inputs(paths, units)
    pinned = {path: commit for path, commit in native.items() if (REPO / path).resolve() in submodules()}
    contents = [digest(code_tokens(path)) for path in paths] if units is None else units_digests(units)
    contents += [value for path, value in native.items() if path not in pinned]
    return digest([sorted(contents), pinned, [list(pin) for pin in requirement_pins(stage)]])


def canonical(value):
    from r3d.reference_set import canonical as parsed

    return parsed(value)


class Poses:
    """Memoize sampled camera rows for the scoring cache."""
    def __init__(self):
        self.rows = {}
        self.missing = {}

    def digest(self, flight, camera, score, tools, unavailable):
        """The digest of the sampled held-out rows, or None without a host sampler."""
        from anim import tracks_asset
        from anim.track_host import TrackHostError
        from r3d.reference_set import held_out_rows

        animation, node = flight
        clip = hashlib.sha256(tracks_asset.bake(animation)).hexdigest()
        key = digest([clip, node, canonical(score), camera.half_fov_short_tan, camera.near_z, tools["poses"]])
        if key not in self.rows and key not in self.missing:
            try:
                self.rows[key] = digest(held_out_rows(flight, camera, score))
            except TrackHostError:
                self.missing[key] = (f"poses clip {relative(animation)}, node {node}, "
                                     f"every_ms {score.every_ms}, size {score.size} is not available")
        if key in self.missing:
            unavailable.add(key)
        return self.rows.get(key)

    def reason(self, keys):
        return "; ".join(self.missing[key] for key in sorted(keys))


def camera_inputs(scene):
    """The camera lens recipe; sampled-poses digests are supplied by Poses."""
    camera = scene.camera.components["camera"]
    return {"lens": {name: canonical(value) for name, value in vars(camera).items()}}


def is_blend(settings):
    return settings.source["path"].suffix.lower() == BLEND_SUFFIX


def source_hash(settings, tools):
    """Only file contents and names are shared. Export clips belong to each import."""
    path = settings.source["path"]
    sources = getattr(tools, "sources", {})
    if path not in sources:
        sources[path] = content_checksum(path).decode() if is_blend(settings) else source_digest(settings)
    return sources[path]


def blend_key(settings, tools):
    """The key of a .blend source's export: the file, the actions it exports and the exporter."""
    return digest(["blend", source_hash(settings, tools), settings.source.get("clips"), tools["blend"]])


def import_recipe(settings, tools):
    """An import's settings without paths and its sources by content: a credit line or a moved file does not
    rebake, and a .blend counts by its export's key. Its `fit` counts only in the keys that read it."""
    recipe = {name: canonical(value) for name, value in vars(settings).items()
              if name not in ("path", "source", "out_dir", "mesh_dir", "named", "variants", "fit")
              and (name != "walls" or value is not None)}
    return recipe, {"blend": blend_key(settings, tools)} if is_blend(settings) else source_hash(settings, tools)


def mesh_recipe(job, scene, tools):
    """What a lit or albedo mesh is made from, without its fit and without paths."""
    settings, sources = import_recipe(job.settings, tools)
    renderer = {name: canonical(value) for name, value in vars(job.renderer).items() if name not in ("settings", "fit")}
    recipe = {"settings": settings, "renderer": renderer, "sources": sources}
    recipe["renderer_id"] = job.asset_name
    if job.bake is not None:
        recipe["scene"] = {"lights": canonical(scene.lights), "tonemap_white": scene.tonemap_white,
                           "bake": canonical(job.bake), "indirect": canonical(scene.indirect) if job.bake.indirect else None}
    region = far_skin_region(job.settings, scene)
    if region is not None:
        recipe["far_skins"] = {"region": canonical(region)}
    simplify = job.settings.simplify
    visibility = job.bake is not None and job.renderer.visibility is not None
    probes = getattr(getattr(job.settings, "fit", None), "probes", None)
    if probes is not None:
        # Cards, pictures, walls and bodies are chosen on the probes, and so is every simplified import's plane.
        recipe["probes"] = canonical(probes)
    if job.settings.cards is not None:
        recipe["card_fit_reserve"] = job.renderer.fit is not None
    measured_size = canonical(getattr(getattr(job.renderer.fit, "score", None), "size", None))
    if job.settings.pictures or job.settings.walls or job.settings.bodies:
        recipe["picture_size"] = measured_size
    elif simplify and scene is not None and scene.region is not None:
        recipe["switch_size"] = measured_size  # the picture an impostor's switch is measured in
    if visibility or ((job.settings.cards is not None or job.settings.pictures or job.settings.walls
                        or job.settings.bodies or simplify)
                      and scene is not None and scene.camera is not None):
        recipe["camera"] = camera_inputs(scene)
        recipe["region"] = canonical(scene.region)
    return recipe


def mesh_stage_key(bake, stage, tools):
    """What a stage a stopped mesh bake keeps is made from: the recipe and the code of it and the stages before it.
    `geometry` has every step before the file in it, so it goes by the bake's own key."""
    if stage == "geometry":
        return bake.key
    code = [tools["mesh_simplified"], *([tools["mesh_far_level"]] if stage == "far_level" else [])]
    return digest(["mesh stage", stage, mesh_recipe(bake.job, bake.scene, tools), code])


def record_recipe(record, settings, tools):
    """A stage's record (r3d/fit/inputs.py) by value, with the import's sources by content."""
    return {"record": canonical(record), "sources": import_recipe(settings, tools)[1]}


def reference_recipe(inputs, tools):
    """The probe reference render inputs."""
    recipe = {}
    for field in dataclasses.fields(inputs):
        value = getattr(inputs, field.name)
        if field.name == "settings":
            recipe["settings"], recipe["sources"] = import_recipe(value, tools)
        elif field.name == "camera":
            recipe["camera"] = camera_inputs(inputs.scene())
        else:
            recipe[field.name] = canonical(value)
    return recipe


def pose_recipe(recipe):
    """What one traced pose reads besides its own pose text."""
    if recipe.get("triangle_budget") is not None:
        return recipe
    return {name: value for name, value in recipe.items() if name != "probes"}


# What decides which faces the cards hide, and nothing else a traced pose reads.
CARD_CHOICE = ("triangle_budget", "triangle_ceiling", "visibility", "probes", "score_size")
CARD_CHOICE_SETTINGS = ("bodies", "cards", "pictures", "simplify", "walls")


def traced_recipe(recipe):
    """What one traced pose reads besides its own pose text and the hidden faces its rays cross."""
    kept = {name: value for name, value in recipe.items() if name not in CARD_CHOICE}
    kept["settings"] = {name: value for name, value in recipe["settings"].items() if name not in CARD_CHOICE_SETTINGS}
    return kept


def stage_keys(job, scene, tools, starts=None, textures=None, weld=False):
    """A mesh key or the start, reference, fit and levels keys of a fitted renderer. `starts` maps
    dependency keys to locked byte digests; each later key waits while its inputs' bytes are unknown.
    References name their own inputs, so fits with different starts may share them. The levels of a mesh with
    `textures` (r3d/texture/texture_settings) read those and the import's sources, and with weld the weld's code.
    What a fit and its levels read of the scene is their record (r3d/fit/inputs.py), never the scene itself."""
    start = digest(["mesh", mesh_recipe(job, scene, tools), tools["mesh"]])
    keys = {"mesh": start}
    textured = bool(getattr(textures, "materials", None))
    if job.renderer.fit is not None:
        from r3d.fit.inputs import fit_inputs, source_inputs
        from r3d.reference_set import reference_inputs

        inputs = reference_inputs(job, scene)
        recipe = reference_recipe(inputs, tools)
        reference = digest(["reference", recipe, tools["reference"]])
        traced = pose_recipe(recipe)
        reference_pose = digest(["reference pose", traced, tools["reference_pose"]])
        traced_pose = digest(["traced pose", traced_recipe(recipe), tools["traced_pose"]])
        start_sha256 = None if starts is None or start is None else starts.get(start)
        reference_sha256 = None if starts is None else starts.get(reference)
        # Different limits and probe cameras can yield identical input bytes, so the record counts beside them.
        fit = None if start_sha256 is None or reference_sha256 is None else digest(
            ["fit", reference_sha256, start_sha256, record_recipe(fit_inputs(job, scene), job.settings, tools), tools["fit"]])
        fit_sha256 = None if starts is None or fit is None else starts.get(fit)
        levels = None if fit_sha256 is None else digest(
            ["levels", fit_sha256, start_sha256, (job.settings.lod, job.settings.meshlet_triangles), seal_camera(scene),
             tools["levels"], *([canonical(textures), record_recipe(source_inputs(job.settings), job.settings, tools)]
                                if textured else []),
             *([["weld", tools["weld"]]] if weld else [])])
        keys = {"start": start, "start_sha256": start_sha256, "reference": reference, "reference_pose": reference_pose,
                "traced_pose": traced_pose,
                "reference_sha256": reference_sha256, "fit": fit, "fit_sha256": fit_sha256, "levels": levels,
                "textures": textures, "weld": weld}
    return keys


def held_out_key(job, scene, tools, poses=None, *, camera_flight=None):
    """The scoring cache's key of the camera path views `job`'s fit is scored on; no locked stage reads it.
    `poses` (a Poses) memoizes the sampled rows. Raises SettingsError without a camera path, RowsUnavailable when
    its rows cannot be sampled on this host."""
    from r3d.reference_set import reference_inputs

    camera_flight = flight_camera(scene) if camera_flight is None else camera_flight
    if job.renderer.fit is None or camera_flight is None:
        raise SettingsError("held-out scoring requires a fitted renderer and a camera path")
    camera, flight = camera_flight
    missing = set()
    poses = Poses() if poses is None else poses
    rows = poses.digest(flight, camera.components["camera"], job.renderer.fit.score, tools, missing)
    if missing:
        raise RowsUnavailable(poses.reason(missing))
    traced = pose_recipe(reference_recipe(reference_inputs(job, scene), tools))
    return digest(["held_out", traced, rows, tools["reference"]])


def bakes(paths=None, starts=None):
    """Every bake the packs under `paths` (build_pack.py's default search when None) hold, in pack and entry
    order."""
    from r3d.build_pack import DEFAULT_SEARCH, pack_jobs

    return bakes_in(*pack_jobs(paths or [DEFAULT_SEARCH]), starts)


def blend_export(settings, tools):
    """The blend stage record shared by cache producers and pack consumers."""
    blend = settings.source["path"]
    key = blend_key(settings, tools)
    return Bake(output=blend.with_suffix(GLB_SUFFIX).name, source=settings.path,
                holder=blend.name, kind="blend", key=key, suffix=GLB_SUFFIX,
                tree=blend.with_suffix(GLB_SUFFIX), job=settings, stages={"blend": key},
                packed=False)


def locked_starts(lock, *made):
    """{key: sha256} of the start bytes a fit's key names: the lock's row, except that a run's make replaces a
    seeded one, as lock_rows writes it."""
    starts = {key: row["sha256"] for key, row in lock.items()}
    for rows in made:
        for key, row in rows.items():
            if key not in lock or lock[key].get("seeded"):
                starts[key] = row["sha256"]
    return starts


def texture_bake(mesh, entry, textures, starts, tools):
    """The texture bake of packed mesh bake `mesh`, entry `entry`, drawing `textures` (r3d/texture/texture_settings):
    its key names the mesh's locked bytes, the textures and the import's sources."""
    from r3d.fit.inputs import texture_inputs

    job = mesh.job
    mesh_sha256 = None if mesh.key is None else starts.get(mesh.key)
    key = None if mesh_sha256 is None else digest(
        ["texture", mesh_sha256, canonical(textures), record_recipe(texture_inputs(job), job.settings, tools), tools["texture"]])
    return Bake(output=f"{entry}{TEXTURE_SUFFIX}", source=mesh.source, holder=mesh.holder, kind="texture", key=key,
                suffix=TEXTURE_SUFFIX, tree=mesh.tree.with_name(f"{entry}{TEXTURE_SUFFIX}"), job=job,
                scene=mesh.scene, stages={"start": mesh.key, "start_sha256": mesh_sha256, "texture": key, "textures": textures},
                start=mesh)


def colours_bake(levels, reference, texture, output, starts, tools):
    """The colours bake of the levels bake `levels`, the bundle a pack holds: its key names the locked bytes of the
    levels, of the reference set and of the texture bake (None for a renderer without textures)."""
    inputs = {"levels": levels, "reference": reference, **({"texture": texture} if texture is not None else {})}
    stages = {name: item.key for name, item in inputs.items()}
    stages |= {f"{name}_sha256": None if item.key is None else starts.get(item.key) for name, item in inputs.items()}
    known = [stages[f"{name}_sha256"] for name in inputs]
    key = None if None in known else digest(["colours", known, tools["colours"]])
    return dataclasses.replace(levels, output=output, kind="colours", key=key, stages={**stages, "colours": key},
                               packed=True, start=levels, reference=reference, texture=texture)


def drawn_kind(job):
    """The kind of the bake whose bundle a pack draws for the renderer of `job`."""
    return "colours" if job.renderer.fit else "mesh"


@batch
def bakes_in(packs, jobs, starts=None):
    """The bakes of build_pack.pack_jobs()'s packs. A fit's start is a mesh bake of its own and its reference set
    a reference bake, which no pack holds; the fit's key reads their bytes from `starts` ({key: sha256}, the
    lock's when None)."""
    from audio import sound_asset
    from r3d.lod.weld_settings import welds
    from r3d.texture.texture_settings import renderer_textures

    if starts is None:
        starts = locked_starts(read_lock())
    tools = ToolDigests()
    found, exports, fit_starts, references, probes = [], {}, {}, {}, {}
    for name, entries in sorted(packs.items()):
        for entry, source in sorted(entries.items()):
            if source.name.endswith(sound_asset.SUFFIX):
                try:
                    audio, fmt, loop = sound_asset.load_source(source)
                except sound_asset.SoundError as error:
                    raise SettingsError(str(error)) from error
                key = digest(["sound", {"source": audio.name, "format": fmt, "loop": loop},
                              content_checksum(audio).decode(), tools["sound"]])
                found.append(Bake(output=f"{entry}{SOUND_SUFFIX}", source=source, holder=entry,
                                  kind="sound", key=key, suffix=SOUND_SUFFIX, tree=source))
                continue
            if source.resolve() not in jobs:
                continue
            job, scene, asker = jobs[source.resolve()]
            if is_blend(job.settings):
                export = blend_export(job.settings, tools)
                exports.setdefault(export.key, export)
            from r3d.sh_probe_settings import load as load_sh_probes, recipe, SUFFIX

            asks_probes = scene is not None and load_sh_probes(scene.path) is not None
            if asks_probes and not any(item.bake and item.bake.indirect for item in scene.renderers):
                raise SettingsError(f"{scene.path}: SH probes need a baked renderer that takes bounced light")
            if asks_probes and job.bake and job.bake.indirect:
                from r3d.scene_name import scene_id

                probe_recipe = recipe(job, scene, import_recipe(job.settings, tools)[1])
                probe_key = digest(["sh_probes", probe_recipe, tools["sh_probes"]])
                probe_output = scene_id(scene.path) + SUFFIX
                if scene.path in probes and probes[scene.path].key != probe_key:
                    raise SettingsError(f"{scene.path}: scene has conflicting SH probe requests")
                probes.setdefault(scene.path, Bake(
                    output=probe_output, source=asker, holder=job.settings.path.stem, kind="sh_probes",
                    key=probe_key, suffix=SUFFIX, tree=scene.path.with_name(probe_output),
                    job=job, scene=scene, packed=True))
            holder = job.object.name if job.object is not None else job.renderer.variant.name
            textures = renderer_textures(asker, holder) if job.object is not None else None
            if textures is None and job.object is not None and (job.settings.pictures or job.settings.walls
                                                               or job.settings.bodies):
                textures = SimpleNamespace(materials=[], size=0, fill=None)
            weld = job.object is not None and welds(asker, holder)
            keys = stage_keys(job, scene, tools, starts, textures, weld)
            kind = "fit" if "fit" in keys else "mesh"
            start = None
            suffix = source.suffix
            start_suffix = START_MARKER + suffix
            if kind == "fit":
                start = fit_starts.setdefault(keys["start"], Bake(
                    output=f"{entry}{start_suffix}", source=asker, holder=holder, kind="mesh", key=keys["start"],
                    suffix=suffix, tree=source.with_name(f"{entry}{start_suffix}"), job=job, scene=scene,
                    stages={"mesh": keys["start"]}, packed=False))
            if kind == "fit":
                reference = references.setdefault(keys["reference"], Bake(
                    output=f"{entry}{REFERENCE_MARKER}{REFERENCE_SUFFIX}", source=asker, holder=holder,
                    kind="reference", key=keys["reference"], suffix=REFERENCE_SUFFIX,
                    tree=source.with_name(f"{entry}{REFERENCE_MARKER}{REFERENCE_SUFFIX}"), job=job, scene=scene,
                    stages={"reference": keys["reference"], "reference_pose": keys["reference_pose"],
                            "traced_pose": keys["traced_pose"]},
                    start=start, packed=False))
                fitted = Bake(output=f"{entry}{FIT_MARKER}{suffix}", source=asker, holder=holder, kind="fit",
                              key=keys["fit"], suffix=suffix, tree=source.with_name(f"{entry}{FIT_MARKER}{suffix}"),
                              job=job, scene=scene, stages=keys, start=start, reference=reference, packed=False)
                found.append(fitted)
                start = fitted
                kind = "levels"
            fitted = kind == "levels"
            # A fitted renderer's levels keep the path of the mesh the pack draws: a texture joins its mesh by it.
            mesh = Bake(output=f"{entry}{LEVELS_MARKER if fitted else ''}{suffix}", source=asker, holder=holder, kind=kind,
                        key=keys[kind], suffix=suffix, tree=source, job=job, scene=scene, stages=keys, start=start,
                        packed=not fitted)
            found.append(mesh)
            texture = None if textures is None else texture_bake(mesh, entry, textures, starts, tools)
            if texture is not None:
                found.append(texture)
            if fitted:
                found.append(colours_bake(mesh, reference, texture, f"{entry}{suffix}", starts, tools))
    return list(exports.values()) + list(fit_starts.values()) + list(references.values()) + list(probes.values()) + found


def relative(path):
    path = pathlib.Path(path).resolve()
    return path.relative_to(REPO).as_posix() if path.is_relative_to(REPO) else str(path)


def read_lock(path=LOCK):
    """Locked bakes as {key: row}, empty when the lock is absent."""
    if not path.is_file():
        return {}
    with path.open("rb") as source:
        rows = tomllib.load(source)
    return {row["key"]: row for row in rows.get("bake", [])}


def toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value) if isinstance(value, str) else str(value)


def write_lock(rows, path=LOCK):
    """LOCK from `rows`, one table per key sorted by output then key."""
    lines = ["# Written by launcher/tools/bake/bake.py: the bytes made for each bake's key. Do not edit.", ""]
    for row in sorted(rows, key=lambda row: (row["output"], row["key"])):
        lines.append("[[bake]]")
        lines += [f"{name} = {toml_value(row[name])}" for name in ROW_FIELDS
                  if name in row]
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def file_sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def cached(row, suffix, cache):
    return pathlib.Path(cache) / f"{row['sha256']}{suffix}"


def place(data, target, sha256=None):
    """Writes `data` to `target` by rename, so no reader ever sees half a file. Builds run side by side
    share the cache: on Windows a rename onto a file another process has open is refused, so when the
    target already holds these bytes the write is done, and otherwise it is retried briefly. The
    scratch file never stays behind."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as scratch:
        scratch.write(data)
    try:
        for attempt in range(PLACE_ATTEMPTS):
            try:
                os.replace(scratch.name, target)
                return target
            except PermissionError:
                if target.is_file() and (sha256 or hashlib.sha256(data).hexdigest()) == file_sha256(target):
                    return target
                time.sleep(PLACE_WAIT_S * (attempt + 1))
        raise BakeMissing(f"{target}: another process holds it; the write was refused {PLACE_ATTEMPTS} times")
    finally:
        if os.path.exists(scratch.name):
            os.unlink(scratch.name)


def store(path, row, suffix, cache):
    """Copies `path` into the cache under its locked SHA-256, by rename, so a cut copy leaves nothing."""
    target = cached(row, suffix, cache)
    if target.is_file() and file_sha256(target) == row["sha256"]:
        return target
    return place(pathlib.Path(path).read_bytes(), target, row["sha256"])


def describe(bake, why, again):
    return (f"  {bake.output}  key {bake.key}  asked for by {relative(bake.source)} ({bake.holder})\n"
            f"    {why}\n    {again}")


def unlocked(bake):
    """Why LOCK has no row for `bake`."""
    if bake.key is None:
        names = {"levels": ("fit",), "texture": ("start",), "colours": ("levels", "reference", "texture")}.get(
            bake.kind, ("start", "reference"))
        waiting = " and ".join(f"{name} {bake.stages[name]}" for name in names
                               if name in bake.stages and bake.stages.get(f"{name}_sha256") is None)
        verb = "is" if " and " not in waiting else "are"
        return f"its {waiting} {verb} not locked, so its key, which names those bytes, is not known yet"
    return f"{relative(LOCK)} has no row for this key: its recipe, a source or its tool changed"


# A branch push only checks the lock; the bakes run when the branch requests them (.github/workflows/bakes.yml).
REQUEST = "gh workflow run bakes.yml --ref {branch}"


def request_bakes(branch="<branch>"):
    """What to run on a branch whose lock lacks a row the Bakes run makes."""
    return (f"when it is this branch's turn to lock, request the Bakes run ({REQUEST.format(branch=branch)}); "
            "then bake.py lock --from-run N with that run")


def bake_again(bake):
    if bake.key is None and bake.kind == "levels":
        return "lock its fit first: bake.py lock --from-run N with the Bakes GPU run that made it"
    if bake.key is None and bake.kind == "texture":
        return "lock its mesh first: bake.py lock --from-run N with the run that made it"
    if bake.key is None and bake.kind == "colours":
        return "lock its levels and texture first: bake.py lock --from-run N with the run that made them"
    if bake.key is None:
        return ("lock its start and reference set first: bake.py lock --from-run N with the Bakes run that made "
                "them, then run the Bakes GPU workflow on this branch")
    if bake.kind == "blend":
        return "an export needs Blender: " + request_bakes()
    if bake.kind == "fit":
        return ("a fit needs the CUDA GPU: run the Bakes GPU workflow on this branch, then "
                "bake.py lock --from-run N with that run")
    return request_bakes()


def lock_after(env):
    """The line `check` ends on in a Bakes run: lock this run, or on a branch push, which bakes nothing, request one."""
    run = env.get("GITHUB_RUN_ID")
    if not run:
        return ""
    if env.get("GITHUB_EVENT_NAME") == "push" and env.get("GITHUB_REF") != "refs/heads/main":
        return f"\nThis push bakes nothing: {request_bakes(env.get('GITHUB_REF_NAME', '<branch>'))}, and commit {relative(LOCK)}."
    return f"\nThis run made the bakes: bake.py lock --from-run {run}, then commit {relative(LOCK)}."


def download(row, suffix, cache):
    """The locked file from the release into the cache, or None when the release has no such file."""
    name = f"{row['sha256']}{suffix}"
    try:
        data = get(RELEASE_URL + name, timeout=DOWNLOAD_TIMEOUT_S)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            return None
        raise
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise BakeMissing(f"{RELEASE_URL}{name} does not have the SHA-256 its name and the lock give")
    return place(data, cached(row, suffix, cache), row["sha256"])


def locked_fit(scene_path, object_name):
    """The fit bake of the renderer `object_name` in the scene at `scene_path`, keyed by the lock."""
    return locked_bake(scene_path, object_name, "fit")


def locked_bake(scene_path, object_name, kind):
    """The renderer's bake of the given kind, keyed by the lock."""
    found = bakes([scene_path], locked_starts(read_lock()))
    return next(item for item in found if item.kind == kind and item.job.object.name == object_name)


def fetch(bake, cache=None):
    """One bake's file in `cache` (the default cache when None), fetched as fetch_all does."""
    return fetch_all([bake], read_lock(), cache or default_cache())[bake]


def fetch_all(found, lock, cache, offline=False):
    """{bake: its file in the cache}; raises BakeMissing naming every bake that is not available,
    BakeUnlocked when each of them only lacks its LOCK row."""
    paths, missing, without_row = {}, [], 0
    for bake in found:
        row = lock.get(bake.key)
        if row is None:
            missing.append(describe(bake, unlocked(bake), bake_again(bake)))
            without_row += 1
            continue
        path = cached(row, bake.suffix, cache)
        if path.is_file() and file_sha256(path) == row["sha256"]:
            paths[bake] = path
            continue
        path, where = None, "offline" if offline else "not on the release"
        if not offline:
            try:
                path = download(row, bake.suffix, cache)
            except (urllib.error.URLError, TimeoutError) as error:
                path, where = None, f"the release could not be reached ({error}); a cold cache needs the network"
            if path is None and "run" in row:
                path, why = from_run(row, bake.suffix, cache)
                where = f"not on the release, and run {row['run']}'s uploads could not supply it ({why})"
        if path is None:
            missing.append(describe(bake, f"locked as {row['sha256']}, not in {cache} and {where}",
                                    "run bake.py fetch online, or wait for main to publish it"))
            continue
        paths[bake] = path
    if missing:
        count = "1 bake is" if len(missing) == 1 else f"{len(missing)} bakes are"
        error = BakeUnlocked if without_row == len(missing) else BakeMissing
        raise error(f"{count} not available:\n" + "\n".join(missing))
    return paths


def check(found, lock):
    """The problems of LOCK against the bakes `found` need: a key missing, or a key nothing needs."""
    needed = {bake.key for bake in found}
    problems = [describe(bake, unlocked(bake), bake_again(bake)) for bake in found if bake.key not in lock]
    problems += [f"  {row['output']}  key {key}: locked, but nothing needs it; run bake.py lock"
                 for key, row in sorted(lock.items()) if key not in needed]
    return problems


def seed(found, cache, lock=None, made=None):
    """Rows marked seeded, whose bytes are carried over, not made by the code their key names; a run
    that makes the key again writes a row without the mark. A key `lock` holds a made row for keeps
    it, as with a run's make. A re-keyed output carries the bytes of the row `lock` holds for it
    under its old key, so what a run made outlives the re-key: it keeps the run that made the bytes,
    whose uploads supply them until main publishes them.
    Otherwise the bytes are the tree's own file, or once the tree has none the seeded row's."""
    lock = lock or {}
    needed = {bake.key for bake in found}
    previous = {row["output"]: row for key, row in lock.items() if key not in needed}
    rows, missing = [], []
    for bake in found:
        if bake.key is None and bake.kind in FOLLOWING_KINDS:
            # Its key names the bytes of a bake before it: the CPU run makes it once this seed locks that one.
            print(f"skipped {bake.output}: {unlocked(bake)}")
            continue
        if bake.key is None:
            missing.append(describe(bake, unlocked(bake), bake_again(bake)))
            continue
        held = lock.get(bake.key) or (made or {}).get(bake.key)
        if held is not None and not held.get("seeded"):
            rows.append({name: held[name] for name in ROW_FIELDS if name in held})
            continue
        carried = previous.get(bake.output) if held is None else (None if bake.tree.is_file() else held)
        if carried is not None:
            fetch_all([bake], {bake.key: carried}, cache)
            rows.append({**{name: carried[name] for name in CARRIED_FIELDS if name in carried},
                         "key": bake.key, "seeded": True})
            continue
        if not bake.tree.is_file():
            missing.append(describe(bake, f"{relative(bake.tree)} is not in the tree to seed from", bake_again(bake)))
            continue
        data = bake.tree.read_bytes()
        row = {"output": bake.output, "source": relative(bake.source), "key": bake.key,
               "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "seeded": True}
        store(bake.tree, row, bake.suffix, cache)
        rows.append(row)
    if missing:
        raise BakeMissing("cannot seed:\n" + "\n".join(missing))
    return rows


def seed_chain(paths, starts, cache, lock=None, made=None):
    """seed() in rounds: a fit's key names its start's bytes and a levels bake's its fit's, so each round's
    rows key the next. Fails as seed() does once a round keys nothing new."""
    while True:
        found = bakes(paths, starts)
        rows = seed([bake for bake in found if bake.key is not None], cache, lock, made)
        keyed = {row["key"]: row["sha256"] for row in rows}
        if all(bake.key is not None for bake in found) or keyed.keys() <= starts.keys():
            return seed(found, cache, lock, made)
        starts = {**starts, **keyed}


def from_run(row, suffix, cache):
    """(the locked file from the CI run that made it, before main publishes it, or None; why not)."""
    from bake import produce

    try:
        with tempfile.TemporaryDirectory() as folder:
            produce.import_run(run_files(row["run"], pathlib.Path(folder)), row["run"], cache)
    except (OSError, urllib.error.URLError, subprocess.CalledProcessError, BakeMissing, zipfile.BadZipFile) as error:
        reason = "; ".join([f"{type(error).__name__}: {error}", *getattr(error, "__notes__", ())])
        return None, reason
    path = cached(row, suffix, cache)
    if not path.is_file():
        return None, "its uploads hold no file for this key"
    if file_sha256(path) != row["sha256"]:
        return None, "its file for this key has other bytes than the lock's"
    return path, None


def github_token():
    """GH_TOKEN or GITHUB_TOKEN as CI sets them, else the signed-in gh's; None without either."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    if shutil.which("gh"):
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return None


class KeepRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def archive_pending(error):
    """Whether an artifact archive's download may still succeed: GitHub answers 404 for a while after
    the artifact is listed, before its archive can be fetched."""
    return transient(error) or (isinstance(error, urllib.error.HTTPError) and error.code == HTTPStatus.NOT_FOUND)


def github_get(url, token, retryable=transient):
    """GET with the token; a redirect (an artifact's storage link, signed already) is followed
    without it, since the storage refuses a request that carries one. `retryable` says which
    failures get's bounded backoff repeats."""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                   "Accept": "application/vnd.github+json"})
    try:
        return get(request, timeout=DOWNLOAD_TIMEOUT_S, opener=urllib.request.build_opener(KeepRedirect),
                   retryable=retryable)
    except urllib.error.HTTPError as error:
        location = error.headers.get("Location")
        error.close()
        if error.code not in (301, 302, 303, 307, 308) or not location:
            raise
    return get(location, timeout=DOWNLOAD_TIMEOUT_S, retryable=retryable)


def run_files(run, folder):
    """Downloads what CI run `run` uploaded (its bakes-* artifacts) into `folder`, with the standard
    library and GitHub's API, so a runner without gh can too; artifacts need a token even when public."""
    token = run_token(run)
    listing = json.loads(github_get(f"{API_URL}/actions/runs/{run}/artifacts?per_page=100", token))
    for artifact in listing["artifacts"]:
        if fnmatch.fnmatch(artifact["name"], RUN_ARTIFACTS) and not artifact["expired"]:
            data = github_get(artifact["archive_download_url"], token, retryable=archive_pending)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                archive.extractall(pathlib.Path(folder) / artifact["name"])
    return folder


def cpu_vendor():
    """The CPU vendor /proc/cpuinfo names (AuthenticAMD, GenuineIntel), None where there is none."""
    try:
        lines = CPUINFO.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("vendor_id"):
            return line.split(":", 1)[1].strip()
    return None


def gpu_name():
    """The first GPU nvidia-smi names (NVIDIA GeForce RTX 2060), None where there is none."""
    return first_gpu(NVIDIA_SMI_NAME)


def gpu_driver():
    """The first GPU's driver version as nvidia-smi gives it (581.57), None where there is none."""
    return first_gpu(NVIDIA_SMI_DRIVER)


def first_gpu(query):
    """The first line nvidia-smi answers `query` with, None without nvidia-smi or an answer."""
    try:
        lines = subprocess.run(query, capture_output=True, text=True, timeout=GPU_QUERY_TIMEOUT_S,
                               stdin=subprocess.DEVNULL).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return lines[0].strip() if lines and lines[0].strip() else None


def from_made(bake, lock, made):
    """Whether `bake`'s row comes from a run's make: the lock has none for it, or only a seeded one."""
    held = lock.get(bake.key)
    return bake.key in (made or {}) and (held is None or bool(held.get("seeded")))


def run_token(run):
    """The GitHub token reading CI run `run` needs; raises naming the run without one."""
    token = github_token()
    if token is None:
        raise BakeMissing(f"reading run {run} needs a GitHub token: GH_TOKEN, or gh signed in")
    return token


def run_status(run):
    """CI run `run`'s status as GitHub's API gives it: `completed` once finished, else queued, in_progress, waiting ..."""
    return json.loads(github_get(f"{API_URL}/actions/runs/{run}", run_token(run)))["status"]


def refuse_unfinished(runs):
    """Raises naming each run in `runs` that has not finished. The run this process runs in (GITHUB_RUN_ID) is
    exempt: its CPU job locks its own bakes on its runner and never pushes that lock. Any other run still going has
    uploaded only part of its bakes, so a lock taken from it would lack the rest."""
    current = os.environ.get("GITHUB_RUN_ID")
    going = [f"run {run} is {status}" for run in runs
             if str(run) != current and (status := run_status(run)) != "completed"]
    if going:
        raise BakeMissing("; ".join(going) + ": lock from a run once it has finished")


def runs_made(runs, cache):
    """{key: row} of what each CI run in `runs` uploaded, its files put in the cache. A key two runs made with the
    same bytes keeps the first run's row; with different bytes it fails, naming both, so the author lists one run."""
    from bake import produce

    made = {}
    for run in runs:
        with tempfile.TemporaryDirectory() as folder:
            for key, row in produce.import_run(run_files(run, pathlib.Path(folder)), run, cache).items():
                first = made.setdefault(key, row)
                if first["sha256"] != row["sha256"]:
                    raise BakeMissing(f"{row['output']} key {key}: run {first['run']} made sha256 {first['sha256']}, "
                                      f"run {run} made {row['sha256']}; lock from only the run whose bytes you want")
    return made


def lock_rows(found, lock, made=None, missing=None):
    """Rows for the bakes `found` need: the lock's own, else those in `made`; raises naming the rest, or
    with a `missing` list collects them there and returns the rows it has."""
    rows, collect = [], missing is not None
    missing = [] if missing is None else missing
    for bake in found:
        row = lock.get(bake.key)
        if row is None or from_made(bake, lock, made):
            row = (made or {}).get(bake.key)  # a run's make replaces a seeded row, never a made one
        if row is None:
            why = unlocked(bake) if bake.key is None else "no CI run has made this key"
            missing.append(describe(bake, why, bake_again(bake)))
            continue
        # The output is this tree's: a key names no file, so a renamed output keeps its row.
        rows.append({**{name: row[name] for name in ROW_FIELDS if name in row}, "output": bake.output})
    if missing and not collect:
        raise BakeMissing("cannot lock:\n" + "\n".join(missing))
    return rows


def release_assets():
    out = subprocess.run(["gh", "release", "view", RELEASE_TAG, "--json", "assets"], capture_output=True, text=True)
    if out.returncode:
        return None
    return {asset["name"] for asset in json.loads(out.stdout)["assets"]}


def publish(found, lock, cache):
    """Uploads each locked file the release lacks, from the cache or the tree, checked against the lock.
    A bake LOCK has no row for is reported and skipped: there are no bytes to publish for it."""
    if os.environ.get("GITHUB_REF") != "refs/heads/main" or not os.environ.get("GITHUB_ACTIONS"):
        raise BakeMissing("publish runs only in the Bakes workflow on main")
    for problem in check(found, lock):
        print(f"not published:\n{problem}")
    found = [bake for bake in found if bake.key in lock]
    assets = release_assets()
    if assets is None:
        subprocess.run(["gh", "release", "create", RELEASE_TAG, "--prerelease", "--title", "Cached bakes",
                        "--notes", "Files named by SHA-256, locked by launcher/bakes.lock. Written by CI only."],
                       check=True)
        assets = set()
    for bake in found:
        row = lock[bake.key]
        name = f"{row['sha256']}{bake.suffix}"
        if name in assets:
            continue
        path = cached(row, bake.suffix, cache)
        if not (path.is_file() and file_sha256(path) == row["sha256"]) and "run" in row:
            from bake import produce

            with tempfile.TemporaryDirectory() as folder:
                produce.import_run(run_files(row["run"], pathlib.Path(folder)), row["run"], cache)
        if not (path.is_file() and file_sha256(path) == row["sha256"]):
            if not (bake.tree.is_file() and file_sha256(bake.tree) == row["sha256"]):
                raise BakeMissing(describe(bake, f"locked as {row['sha256']}, but neither run {row.get('run')} nor "
                                           "the tree has those bytes", "lock it again from a run that made it"))
            path = store(bake.tree, row, bake.suffix, cache)
        subprocess.run(["gh", "release", "upload", RELEASE_TAG, str(path)], check=True)
        assets.add(name)
        print(f"published {name} ({bake.output})")


def _mesh_rows(found, cache, lock, blender, again, keep):
    """Make each mesh key once, preserving the callers' order for rows and fit starts. keep(row) takes each row the
    moment it is had, and on a worker's failure every row the workers still running finish."""
    from bake import produce
    from r3d import process_budget as budget

    unique = {}
    for item in found:
        if item.key is None:
            raise BakeMissing(describe(item, unlocked(item), BAKE_INPUTS_FIRST))
        unique.setdefault(item.key, item)
    rows = {key: row for key in unique if not again and (row := produce.made(key, cache))}
    for row in rows.values():
        keep(row)
    pending = [item for key, item in unique.items() if key not in rows]
    if pending:
        cores = budget.cores_available()
        try:
            capacity = budget.worker_capacity(budget.available_bytes(gpu=False), budget.BAKE_BYTES, budget.FLOORS, cores)
            reason = "memory" if capacity < cores else "cores"
        except (OSError, KeyError, ValueError) as error:
            capacity, reason = 1, f"memory unavailable: {error}"
        workers = max(1, min(capacity, len(pending)))
        print(f"mesh workers: {workers} ({reason}; {len(pending)} unique meshes)")
        if workers == 1:
            for item in pending:
                rows[item.key] = keep(produce.produce(item, cache, lock, blender))
        else:
            executor = worker_pool(workers)
            active = {}
            remaining = iter(pending)
            try:
                while True:
                    while len(active) < workers and (item := next(remaining, None)) is not None:
                        active[executor.submit(produce.produce, item, cache, lock, blender)] = item.key
                    if not active:
                        break
                    done, _ = concurrent.futures.wait(active, return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        rows[active.pop(future)] = keep(future.result())
            finally:
                for future in active:
                    future.cancel()
                executor.shutdown(wait=True, cancel_futures=True)
                for future in active:
                    if not future.cancelled() and future.exception() is None:
                        keep(future.result())
    return [rows[item.key] for item in found]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("list", "bake", "lock", "check", "fetch", "path", "publish", "tool"))
    parser.add_argument("paths", nargs="*", help="what build_pack.py takes; launcher/main when omitted")
    parser.add_argument("--cache", help="the cache directory; the user cache when omitted")
    parser.add_argument("--seed", action="store_true", help="lock: lock the tree's own files")
    parser.add_argument("--from-run", type=int, action="append", metavar="N",
                        help="lock: add the rows finished CI run N made; bake: reuse those made on a host like this; repeatable")
    parser.add_argument("--kind", choices=KINDS, action="append", help="list, bake: only this kind; repeatable")
    parser.add_argument("--partial", action="store_true", help="lock: name the bakes still to lock without failing")
    parser.add_argument("--blender", help="bake: the Blender to export with; `blender` on PATH when omitted")
    parser.add_argument("--missing", action="store_true", help="list: only the bakes LOCK has no row for, or only a seeded one")
    parser.add_argument("--out", help="bake: also copy what was made here, for a CI run to upload")
    parser.add_argument("--only", action="append", metavar="OUTPUT", help="bake: only this output; repeatable")
    parser.add_argument("--again", action="store_true", help="bake: make them even when locked, and compare")
    parser.add_argument("--offline", action="store_true", help="fetch: never download")
    args = parser.parse_intermixed_args(argv)  # paths may follow options, as a shell user types them
    from r3d.build_pack import DEFAULT_SEARCH
    from process_tree import progressed

    cache = pathlib.Path(args.cache) if args.cache else default_cache()

    def of_kind(kind):
        return not args.kind or kind in args.kind
    try:
        if args.command == "tool":
            for stage in args.paths:
                if stage not in STAGES:
                    parser.error(f"tool: no stage {stage!r}; stages: {', '.join(STAGES)}")
                print(tool_digest(stage))
            return 0
        paths = args.paths or [DEFAULT_SEARCH]
        lock = read_lock()
        # The keys a run made: a seeded row's bytes were carried over, so a run makes its key again.
        made_keys = {key for key, row in lock.items() if not row.get("seeded")}
        if args.command == "lock" and args.from_run:
            refuse_unfinished(args.from_run)
        made = runs_made(args.from_run, cache) if args.command == "lock" and args.from_run else {}
        starts = locked_starts(lock, made)
        found = [] if args.command == "path" else bakes(paths, starts)
        if args.command == "list":
            for bake in found:
                if (args.missing and bake.key in made_keys) or not of_kind(bake.kind):
                    continue
                print(f"{bake.output}\t{bake.kind}\t{bake.key or WAITS.get(bake.kind, 'waits for its start and reference set')}\t{relative(bake.source)}")
        elif args.command == "bake":
            from bake import produce

            produce.prune_references(cache)
            # A run made again renders each reference set it reads once more, in a folder of its own.
            fresh_references = tempfile.TemporaryDirectory(prefix="references-again-") if args.again else None

            unknown = sorted(set(args.only or ()) - {bake.output for bake in found})
            if unknown:
                parser.error(f"--only: no bake makes {', '.join(unknown)}")
            # A named output of another kind would make a run that bakes nothing and still passes.
            other = sorted(bake.output for bake in found
                           if bake.output in (args.only or ()) and not of_kind(bake.kind))
            if other:
                parser.error(f"--only: {', '.join(other)} not of --kind {', '.join(args.kind)}")

            def to_make(bake, kind):
                return (bake.kind == kind and of_kind(kind) and (args.again or bake.key not in made_keys)
                        and not (args.only and bake.output not in args.only))

            for run in args.from_run or ():
                # Each upload apart: two attempts of one run may have made one key on different hosts.
                with tempfile.TemporaryDirectory() as folder:
                    reused = [row for upload in sorted(run_files(run, pathlib.Path(folder)).iterdir(),
                                                         key=lambda upload: (produce.attempt(upload), upload))
                              for row in produce.adopt(produce.import_run(upload, run, cache).values(), cache)]
                print(f"run {run}: {len(reused)} bakes made on a host like this one are taken as made here")

            def keep(row):
                if args.out:
                    produce.export(row, cache, pathlib.Path(args.out))
                progressed()
                return row

            rows, made_starts = [], {}
            for kind in KINDS:
                if not of_kind(kind):
                    continue
                if kind in ("fit", *FOLLOWING_KINDS) and made_starts:
                    # A fit's key names its start's bytes: the lock's, else those this run just made, which
                    # also replace a seeded row's carried-over bytes (locked_starts).
                    found = bakes(paths, locked_starts(lock, made_starts))
                selected = [bake for bake in found if to_make(bake, kind)]
                if kind == "mesh":
                    made_rows = _mesh_rows(selected, cache, lock, args.blender, args.again, keep)
                    made_starts.update({bake.key: row for bake, row in zip(selected, made_rows)})
                    rows.extend(made_rows)
                else:
                    for bake in selected:
                        if bake.key is None and bake.kind in FOLLOWING_KINDS:
                            # Its input comes from another run (levels: a GPU fit): this run makes it once that is locked.
                            print(f"skipped {bake.output}: {unlocked(bake)}")
                            continue
                        if bake.key is None:
                            raise BakeMissing(describe(bake, unlocked(bake), BAKE_INPUTS_FIRST))
                        row = keep((None if args.again else produce.made(bake.key, cache)) or produce.produce(
                            bake, cache, lock, args.blender,
                            fresh_references and fresh_references.name))
                        rows.append(row)
                        made_starts[bake.key] = row
            differ = []
            for row in rows:
                locked = lock.get(row["key"])
                versus = "" if locked is None else (
                    "; the same bytes as the lock" if locked["sha256"] == row["sha256"]
                    else f"; differs from the lock's {locked['sha256']}, which keeps its row")
                if locked is not None and not locked.get("seeded") and locked["sha256"] != row["sha256"]:
                    differ.append(f"  {row['output']}  key {row['key']}: made {row['sha256']}, locked {locked['sha256']}")
                print(f"made {row['output']}  key {row['key']}  sha256 {row['sha256']}{versus}")
            if args.again and differ:
                raise BakeMissing("made again with other bytes than the lock's:\n" + "\n".join(differ))
        elif args.command == "lock":
            if args.seed:
                rows = seed_chain(paths, starts, cache, lock, made)
            else:
                # A fit waits for its start's row: what is made locks now, and the rest is named.
                missing = []
                rows = lock_rows(found, lock, made, missing)
            write_lock(rows, path=LOCK)
            print(f"locked {len(rows)} bakes in {relative(LOCK)}")
            if not args.seed and missing:
                if not args.partial:
                    raise BakeMissing("still to lock:\n" + "\n".join(missing))
                print("still to lock:\n" + "\n".join(missing))
        elif args.command == "check":
            problems = check(found, lock)
            if problems:
                after = lock_after(os.environ)
                raise BakeMissing(f"{relative(LOCK)} is out of date:\n" + "\n".join(problems) + after)
            seeded = sorted(row["output"] for row in lock.values() if row.get("seeded"))
            if seeded:
                print(f"{len(seeded)} of {len(lock)} rows are seeded: bytes carried over (from an older key or the tree), not made by "
                      "the code their keys name; a CI run that makes a key again clears it: " + ", ".join(seeded))
        elif args.command == "path":
            if len(args.paths) != 1:
                parser.error("path takes one output name")
            named = [bake for bake in bakes([DEFAULT_SEARCH], starts) if bake.output == args.paths[0]]
            if not named:
                parser.error(f"path: no bake makes {args.paths[0]}")
            print(fetch_all(named, lock, cache, args.offline)[named[0]])
        elif args.command == "fetch":
            for bake, path in fetch_all(found, lock, cache, args.offline).items():
                print(f"{bake.output}\t{path}")
        else:
            publish(found, lock, cache)
    except (BakeMissing, SettingsError) as error:
        print(f"bake.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    tool_cache.enabled = True
    sys.exit(main())

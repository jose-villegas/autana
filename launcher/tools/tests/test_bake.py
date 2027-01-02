"""Cached bakes (bake/bake.py): what a key counts and ignores, how stages chain,
the lock file, and that packs built from the cache are the tree's packs byte
for byte. build_pack.py's tree path has its own suite, test_asset_pack.py."""

import contextlib
import copy
import dataclasses
import functools
import hashlib
import io
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
import urllib.error
import zipfile
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]


def tool_path(path):
    """A closure file's path from launcher/tools; files the closure reaches outside it (scripts/lib) start with ../."""
    return pathlib.Path(os.path.relpath(path, TOOLS)).as_posix()


sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))

from bake import bake, produce  # noqa: E402
import http_get  # noqa: E402
from r3d import build_pack  # noqa: E402
from r3d.import_settings import flight_camera, load_scene  # noqa: E402
from test_r3d_import import (FIT, HEAD, PROBES, REGION, SIMPLIFY, VARIANT, VARIANT_OUTPUT, camera, renderer, sun_object,  # noqa: E402
                             write_import, write_scene)
from anim_probe import build_sampler_once  # noqa: E402


def setUpModule():
    # Reuse the sampler for sealed starts and held-out scores.
    build_sampler_once()


TOOL_KEYS = {stage: stage * 8 for stage in bake.STAGES}
START_SHA256 = "5" * 64
# The bytes a lock row and a run's make give one start, told apart by their first digit.
LOCKED_SHA256 = "1" * 64
MADE_SHA256 = "2" * 64
SEEDED_SHA256 = "3" * 64
FIT_SHA256 = "4" * 64
REFERENCE_SHA256 = "5" * 64
RUN = 9
FIT_STEPS = 20  # the steps FIT sets


class AnyStart(dict):
    """Starts that all have the bytes `sha256`, whatever their key."""

    def __init__(self, sha256=START_SHA256):
        super().__init__()
        self.sha256 = sha256

    def get(self, key, default=None):
        return self.sha256


def fitted_job():
    """A fitted renderer of the tree and its scene."""
    for path in sorted(build_pack.input_files([build_pack.DEFAULT_SEARCH])):
        if path.name.endswith(build_pack.SCENE):
            scene = load_scene(path)
            for job in scene.renderers:
                if job.renderer.fit is not None:
                    return job, scene
    raise unittest.SkipTest("no fitted renderer in the tree")


def bake_of(key, tree, kind="mesh"):
    return bake.Bake(output="one.bundle", source=tree, holder="one", kind=kind, key=key, suffix=bake.BUNDLE_SUFFIX,
                     tree=tree)


def mesh_process_stub(item, cache, lock=None, blender=None, fresh_references=None):
    cache = pathlib.Path(cache)
    if item.holder == "fail":
        (cache / "failed").touch()
        raise bake.BakeMissing("mesh worker failed")
    if item.holder == "settings":
        raise bake.SettingsError("mesh settings failed")
    if item.holder == "after-fail":
        # Finishes well after its sibling failed, so only the keep after the pool's shutdown can export it.
        deadline = time.monotonic() + 15
        while not (cache / "failed").exists():
            if time.monotonic() >= deadline:
                raise bake.BakeMissing("the failing mesh never ran")
            time.sleep(0.01)
        time.sleep(1)
    if item.holder == "wait":
        deadline = time.monotonic() + 15
        while not (cache / "later.done").exists():
            if time.monotonic() >= deadline:
                raise bake.BakeMissing("later mesh did not finish first")
            time.sleep(0.01)
    payload = cache / f"{item.key}.payload"
    with payload.open("x" if item.holder == "once" else "w") as stream:
        stream.write(str(os.getpid()))
    row = produce.record(item, payload, cache)
    (cache / f"{item.holder}.done").touch()
    return row


class MeshCommandTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = pathlib.Path(self.directory.name)
        self.found = [dataclasses.replace(bake_of(str(index), self.root),
                                         output=f"{index}.bundle", holder=str(index)) for index in range(4)]

    def command(self, capacity=2, again=True, memory_error=False):
        from r3d import process_budget as budget
        out, err = io.StringIO(), io.StringIO()
        rows = []
        free = tuple(floor + capacity * cost for floor, cost in zip(budget.FLOORS, budget.BAKE_BYTES))
        with mock.patch.object(bake, "bakes", return_value=self.found), \
                mock.patch.object(bake, "read_lock", return_value={}), \
                mock.patch.object(budget, "available_bytes", side_effect=OSError("no procfs") if memory_error else None,
                                  return_value=free), \
                mock.patch.object(budget, "cores_available", return_value=4), \
                mock.patch.object(bake, "cpu_vendor", return_value=None), \
                mock.patch.object(produce, "produce", mesh_process_stub), \
                mock.patch.object(produce, "export", side_effect=lambda row, *_: rows.append(row)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bake.main(["bake", "--kind", "mesh", "--cache", str(self.root), "--out", str(self.root / "out"),
                              *(["--again"] if again else [])])
        return types.SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), rows=rows)

    def test_parallel_processes_preserve_found_and_printed_order(self):
        self.found[0] = dataclasses.replace(self.found[0], holder="wait")
        self.found[1] = dataclasses.replace(self.found[1], holder="later")
        done = self.command()
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(sorted(row["output"] for row in done.rows), sorted(item.output for item in self.found))
        self.assertEqual([line.split()[1] for line in done.out.splitlines() if line.startswith("made ")],
                         [item.output for item in self.found])
        pids = {bake.cached(row, row["suffix"], self.root).read_text() for row in done.rows}
        self.assertGreater(len(pids), 1)
        self.assertNotIn(str(os.getpid()), pids)
        self.assertIn("mesh workers: 2 (memory", done.out)

    def test_capacity_one_runs_serially(self):
        done = self.command(capacity=1)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual({bake.cached(row, row["suffix"], self.root).read_text() for row in done.rows},
                         {str(os.getpid())})
        self.assertIn("mesh workers: 1 (memory", done.out)

    def test_missing_memory_uses_one_worker(self):
        done = self.command(memory_error=True)
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("mesh workers: 1 (memory unavailable", done.out)

    def test_core_limit_is_reported(self):
        done = self.command(capacity=10)
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("mesh workers: 4 (cores", done.out)

    def test_worker_errors_preserve_command_messages(self):
        for holder, message in (("fail", "mesh worker failed"), ("settings", "mesh settings failed")):
            with self.subTest(holder=holder):
                self.found[0] = dataclasses.replace(self.found[0], holder=holder)
                done = self.command()
                self.assertEqual(done.code, 1)
                self.assertIn(f"bake.py: {message}", done.err)
                self.assertNotIn(self.found[0].output, [row["output"] for row in done.rows])

    def test_a_failed_worker_stops_new_meshes_and_every_finished_one_is_exported(self):
        self.found[2] = dataclasses.replace(self.found[2], holder="fail")
        for capacity in (1, 2):
            with self.subTest(capacity=capacity):
                done = self.command(capacity=capacity)
                self.assertEqual(done.code, 1)
                exported = sorted(row["output"] for row in done.rows)
                made = {path.stem for path in self.root.glob("*.done")}
                self.assertEqual(exported, sorted(item.output for item in self.found if item.holder in made))
                self.assertIn(self.found[0].output, exported)
                if capacity == 1:
                    self.assertEqual(exported, [item.output for item in self.found[:2]])
                for path in self.root.glob("*.done"):
                    path.unlink()

    def test_a_mesh_still_running_when_its_sibling_fails_is_exported_when_it_finishes(self):
        self.found[0] = dataclasses.replace(self.found[0], holder="after-fail")
        self.found[1] = dataclasses.replace(self.found[1], holder="fail")
        done = self.command(capacity=2)
        self.assertEqual(done.code, 1)
        self.assertEqual([row["output"] for row in done.rows], [self.found[0].output])
        self.assertFalse(list(self.root.glob("[23].done")), "no new mesh starts after the failure")

    def test_duplicate_keys_are_produced_once_even_with_again(self):
        self.found[0] = dataclasses.replace(self.found[0], holder="once")
        self.found = [self.found[0], self.found[1], self.found[0]]
        done = self.command()
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(sorted(row["output"] for row in done.rows), sorted({item.output for item in self.found}))
        self.assertEqual(len(list(self.root.glob("*.payload"))), 2)

    def test_cached_rows_need_no_workers(self):
        self.assertEqual(self.command(capacity=1).code, 0)
        payloads = {path: path.stat().st_mtime_ns for path in self.root.glob("*.payload")}
        done = self.command(again=False)
        self.assertEqual({path: path.stat().st_mtime_ns for path in payloads}, payloads)
        self.assertEqual(done.code, 0, done.err)
        self.assertNotIn("mesh workers:", done.out)
        self.assertEqual(sorted(row["output"] for row in done.rows), sorted(item.output for item in self.found))


class TokenTests(unittest.TestCase):
    def tokens(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "m.py"
            path.write_text(text, encoding="utf-8")
            return bake.code_tokens(path)

    def test_comments_blank_lines_and_indent_width_do_not_change_the_code(self):
        code = self.tokens("def f(x):\n    return x + 1\n")
        self.assertEqual(code, self.tokens("# what f is\ndef f(x):  # one more\n\n\n  return x  +  1\n"))

    def test_string_statements_do_not_change_the_code(self):
        cases = (
            ('x = 1\n', '"""Module."""\nx = 1\n', '"""Changed."""\nx = 1\n'),
            ('class C:\n    x = 1\n', 'class C:\n    """Class."""\n    x = 1\n',
             'class C:\n    """Changed."""\n    x = 1\n'),
            ('def f():\n    return 1\n', 'def f():\n    """Function."""\n    return 1\n',
             'def f():\n    """Changed."""\n    return 1\n'),
            ('async def f():\n    return 1\n', 'async def f():\n    """Async."""\n    return 1\n',
             'async def f():\n    """Changed."""\n    return 1\n'),
            ('x = 1\n', 'x = 1\n"Bare string."\n', 'x = 1\n"Changed."\n'),
            ('class E(Exception): """x"""\n', 'class E(Exception): """y"""\n',
             'class E(Exception): """Changed."""\n'),
            ('def f():\n    return 1\n', 'def f():\n    (\n        "Multiline"\n        " string"\n    )\n    return 1\n',
             'def f():\n    (\n        "Changed"\n        " string"\n    )\n    return 1\n'),
        )
        for plain, documented, changed in cases:
            with self.subTest(source=documented):
                self.assertEqual(self.tokens(plain), self.tokens(documented))
                self.assertEqual(self.tokens(documented), self.tokens(changed))

    def test_statement_boundaries_change_the_code(self):
        self.assertNotEqual(self.tokens("f\n(x)\n"), self.tokens("f(x)\n"))

    def test_non_string_constant_statements_stay_in_the_code(self):
        for expression in ('b"x"', '0', '...'):
            with self.subTest(expression=expression):
                self.assertNotEqual(self.tokens("x = 1\n"), self.tokens(expression + "\nx = 1\n"))

    def test_changed_expressions_and_expression_strings_change_the_code(self):
        for plain, edited in (('x = 1\n', 'x = 2\n'), ('f("a")\n', 'f("b")\n'),
                              ('x = f"a"\n', 'x = f"b"\n'), ('x = b"a"\n', 'x = b"b"\n')):
            with self.subTest(source=plain):
                self.assertNotEqual(self.tokens(plain), self.tokens(edited))

    def test_a_changed_constant_name_or_string_does(self):
        code = self.tokens('SCALE = 8\nNAME = "a"\nf(SCALE)\n')
        for edit in ('SCALE = 9\nNAME = "a"\nf(SCALE)\n', 'SCALE = 8\nNAME = "b"\nf(SCALE)\n',
                     'SCALE = 8\nNAME = "a"\ng(SCALE)\n'):
            self.assertNotEqual(code, self.tokens(edit), edit)

    def test_imports_and_sys_path_edits_are_where_code_lives_not_what_it_computes(self):
        code = self.tokens('import sys\nsys.path.insert(0, "a")\nfrom pkg.helper import f\nprint(f(1))\n')
        moved = self.tokens('import sys\nsys.path.insert(0, "b/c")\nfrom other.place.helper import (\n    f)\nprint(f(1))\n')
        self.assertEqual(code, moved)
        self.assertNotEqual(code, self.tokens('import sys\nfrom pkg.helper import f\nprint(f(2))\n'))


class ContentKeyTests(unittest.TestCase):
    def test_a_c_file_keys_without_its_include_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "a.c").write_bytes(b'#include "util/scalar/mathf.h"\nint f(void) { return 1; }\n')
            (root / "b.c").write_bytes(b'  #  include "core/mathf.h"\n#include <stdint.h>\nint f(void) { return 1; }\n')
            (root / "c.c").write_bytes(b'#include "core/mathf.h"\nint f(void) { return 2; }\n')
            self.assertEqual(bake.c_content(root / "a.c"), bake.c_content(root / "b.c"))
            self.assertNotEqual(bake.c_content(root / "a.c"), bake.c_content(root / "c.c"))

    def content(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "scratch.c"
            path.write_bytes(text)
            return bake.c_content(path)

    def test_c_comments_layout_code_and_literals(self):
        cases = (
            (b'int a; /* x */\n', b'int a; /* y\n z */\n'),
            (b'int a; // x\n', b'int a; // y\n'),
            (b'int a; // x\\\n continued\nint b;\n', b'int a; // y\\\n changed\nint b;\n'),
            (b'#define A 1 /* x */\n', b'#define A 1 /* y */\n'),
            (b'int a;\n', b'// added\n\n  int  a;\t\n/* more */\n'),
            (b'a/**/b\n', b'a b\n'),
            (b"#error don't\n/* x */\nint a;\n", b"#error don't\n/* y */\nint a;\n"),
            (b"c = '/'; q = '\"'; /* x */\n", b"c = '/'; q = '\"'; /* y */\n"),
            (b"c = '*'; q = '\"'; // x\n", b"c = '*'; q = '\"'; // y\n"),
        )
        changed = (
            (b'char *s = "/* a */";\n', b'char *s = "/* b */";\n'),
            (b'char *s = "// a";\n', b'char *s = "// b";\n'),
            (b'int a;\n', b'int b;\n'),
            (b'#define A 1\nint x;\n', b'#define A 1 int x;\n'),
            (b'char *s = "a  b";\n', b'char *s = "a b";\n'),
            (b"c = '/'/* x */;\n", b"c = '-'/* x */;\n"),
            (b"int n = 1'000; int x;\n", b"int n = 1'000; int y;\n"),
            (b'#define A 1\\\n + 2\n', b'#define A 1 + 2\n'),
        )
        for equal, pairs in ((True, cases), (False, changed)):
            for plain, edited in pairs:
                with self.subTest(source=plain):
                    self.assertEqual(equal, self.content(plain) == self.content(edited))

    def test_c_quote_types_and_escapes_preserve_literal_bytes(self):
        for plain, edited in (
            (br'"a\" /* p */ b"', br'"a\" /* q */ b"'),
            (b'"it\'s /* p */"', b'"it\'s /* q */"'),
        ):
            with self.subTest(source=plain):
                self.assertNotEqual(self.content(plain), self.content(edited))

    def test_c_spliced_literal_comment_bytes_change_key(self):
        plain = b'"p\\\n/* p */";\n/* r */\n'
        edited = plain.replace(b"/* p */", b"/* q */")
        self.assertNotEqual(self.content(plain), self.content(edited))

    def test_c_literal_at_line_start_retains_newline(self):
        plain = b'#define M \\\n"a"\nint x;\n'
        joined = b'#define M \\\n"a" int x;\n'
        self.assertNotEqual(self.content(plain), self.content(joined))

    def test_c_char_quotes_do_not_hide_comments_or_next_line_code(self):
        for literal in (b"'\"'", br"'\''", b"'/'", b"'*'"):
            with self.subTest(literal=literal):
                plain = b"c = " + literal + b"; /* p */\nint a;\n"
                edited = b"c = " + literal + b"; /* q */\nint a;\n"
                code = b"c = " + literal + b"; /* q */\nint b;\n"
                self.assertEqual(self.content(plain), self.content(edited))
                self.assertNotEqual(self.content(plain), self.content(code))

    def test_c_line_boundaries_count(self):
        self.assertNotEqual(self.content(b"#define A 1\n  int x;\n"),
                            self.content(b"#define A 1 int x;\n"))

    def test_c_nonfinal_line_trailing_comments_and_spaces_do_not_count(self):
        plain = self.content(b"int a;\nint b;\n")
        for edited in (b"int a; // x\nint b;\n", b"int a;  \t\nint b;\n"):
            with self.subTest(source=edited):
                self.assertEqual(plain, self.content(edited))

    def test_c_later_line_indentation_and_leading_comments_do_not_count(self):
        plain = self.content(b"int a;\nint b;\n")
        for edited in (b"int a;\n  int b;\n", b"int a;\n/* x */int b;\n"):
            with self.subTest(source=edited):
                self.assertEqual(plain, self.content(edited))

    def test_c_non_utf8_bytes_round_trip_and_carriage_returns_count(self):
        text = b'char *s = "\xff";\n'
        self.assertEqual(self.content(text), hashlib.sha256(text).hexdigest())
        self.assertNotEqual(self.content(b"int a;\r\n"), self.content(b"int a;\n"))

    def test_scratch_stage_keys_ignore_documentation_and_count_each_files_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            entry, source, header = (root / name for name in ("entry.py", "scratch.c", "scratch.h"))
            originals = {
                entry: 'import pathlib\nSOURCE = pathlib.Path(__file__).parent / "scratch.c"\nVALUE = 1\n',
                source: '#include "scratch.h"\nint x = 1;\n',
                header: '#define A 1\n',
            }

            def key():
                bake.module_facts.cache_clear()
                paths = bake.closure([entry])
                contents = [bake.digest(bake.code_tokens(path)) for path in paths]
                contents.extend(bake.native_inputs(paths).values())
                # Mirrors tool_digest's combination of code, versions and references.
                return bake.digest([sorted(contents), {}, []])

            try:
                for path, text in originals.items():
                    path.write_bytes(text.encode())
                original = key()
                for path, text in originals.items():
                    with self.subTest(file=path.name):
                        documentation = '"""Documentation."""\n# comment\n' if path == entry else '/* documentation */\n// comment\n'
                        path.write_bytes((documentation + text).encode())
                        self.assertEqual(original, key())
                        path.write_bytes(text.replace('1', '2').encode())
                        self.assertNotEqual(original, key())
                        path.write_bytes(text.encode())
            finally:
                bake.module_facts.cache_clear()

    def test_a_moved_module_keys_the_same_and_an_edited_one_does_not(self):
        def key(layout, value="1"):
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                helper, line = layout
                (root / helper).parent.mkdir(parents=True, exist_ok=True)
                (root / helper).write_text(f"VALUE = {value}\n")
                (root / "entry.py").write_text(f"import pathlib\nimport sys\n{line}\nprint(VALUE)\n")
                bake.module_facts.cache_clear()
                return sorted(bake.digest(bake.code_tokens(path)) for path in bake.closure([root / "entry.py"]))

        here = ("helpers/values.py", 'sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "helpers"))\n'
                                     "from values import VALUE")
        there = ("lib/deep/values.py", 'sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib" / "deep"))\n'
                                       "from values import VALUE")
        try:
            self.assertEqual(key(here), key(there))
            self.assertNotEqual(key(here), key(here, value="2"))
        finally:
            bake.module_facts.cache_clear()


class NativeTests(unittest.TestCase):
    def test_c_includes_follows_quoted_headers_beside_the_file_and_in_the_include_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "inc" / "sub").mkdir(parents=True)
            (root / "a.c").write_text('#include "near.h"\n#include "sub/far.h"\n#include <stdio.h>\n')
            (root / "near.h").write_text("")
            (root / "inc" / "sub" / "far.h").write_text('  #  include "deep.h"\n')
            (root / "inc" / "sub" / "deep.h").write_text("")
            found = {path.relative_to(root.resolve()).as_posix() for path in bake.c_includes([root / "a.c"], (root / "inc",))}
        self.assertEqual(found, {"a.c", "near.h", "inc/sub/far.h", "inc/sub/deep.h"})

    def test_define_values_are_keyed_without_compiling_their_include_graph(self):
        for reader, expression in (("read_define", 'read_define(OWNER, "GAMMA")'),
                                   ("read_defines", 'read_defines(OWNER, "", ("GAMMA",))')):
            with self.subTest(reader=reader), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                header = root / "owner.h"
                included = root / "runtime.h"
                included.write_text("#define UNUSED 1\n")
                header.write_text('#include "runtime.h"\n#define GAMMA 2.2F\n')
                module = root / "entry.py"
                module.write_text(f'from pathlib import Path\nfrom build.c_header import {reader}\n'
                                  'OWNER = Path(__file__).with_name("owner.h")\n'
                                  f'GAMMA = {expression}\n')
                try:
                    before = bake.native_inputs([module])
                    self.assertEqual(set(before), {bake.relative(header)})
                    included.write_text("#define UNUSED 2\n")
                    self.assertEqual(bake.native_inputs([module]), before)
                    header.write_text('#include "runtime.h"\n#define GAMMA 2.4F\n')
                    self.assertNotEqual(bake.native_inputs([module]), before)
                finally:
                    bake.module_facts.cache_clear()

    def test_all_literal_defines_key_even_comprehension_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            header, module = root / "owner.h", root / "entry.py"
            header.write_text('#define MODE 1U\n#define OTHER 2U\n')
            module.write_text('from pathlib import Path\nOWNER = Path(__file__).with_name("owner.h")\n'
                              'MODES = {n: read_define(OWNER, n) for n in ("MODE",)}\n')
            before = bake.native_inputs([module])
            header.write_text('#define MODE 1U // unrelated comment\n#define OTHER 2U\n')
            self.assertEqual(before, bake.native_inputs([module]))
            for text in ('#define MODE 3U\n#define OTHER 2U\n', '#define MODE 1U\n#define OTHER 4U\n'):
                header.write_text(text)
                self.assertNotEqual(before, bake.native_inputs([module]))

    def test_variable_headers_are_ignored_and_missing_paths_are_loud(self):
        with tempfile.TemporaryDirectory() as directory:
            module = pathlib.Path(directory) / "entry.py"
            module.write_text('VALUE = read_define(unknown_header, "MODE")\n'
                              'def read_values(header):\n'
                              '    return read_defines(header, "ITEM_", ("COUNT",))\n')
            self.assertEqual(bake.native_inputs([module]), {})
            self.assertEqual(bake.native_inputs([TOOLS / "build/c_header.py"]), {})
            missing = pathlib.Path(directory) / "missing.py"
            missing.write_text('from pathlib import Path\nOWNER = Path(__file__).with_name("missing.h")\n'
                               'VALUE = read_define(OWNER, "MODE")\n')
            with self.assertRaisesRegex(bake.SettingsError, r'missing.py:3: cannot resolve read_define header'):
                bake.native_inputs([missing])

    def test_the_pose_samplers_c_and_headers_are_in_the_poses_stage(self):
        names = bake.native_inputs(bake.stage_files("poses"))
        self.assertTrue({"launcher/tools/anim/track_host.c", "launcher/main/anim/anim_track.h",
                         "launcher/main/anim/anim_tracks_format.h",
                         "launcher/packages/math/include/math/scalar/mathf.h"} <= set(names))

    def test_a_compiled_submodule_counts_as_its_pinned_commit(self):
        names = bake.native_inputs(bake.stage_files("mesh"))
        pinned = {bake.relative(path): commit for path, commit in bake.submodules().items()}
        for submodule in ("third_party/upstream/meshoptimizer", "third_party/upstream/ufbx"):
            self.assertEqual(names[submodule], pinned[submodule])
        self.assertIn("launcher/tools/fbx/ufbx_glue.c", names)


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name).resolve()
        (self.root / "helpers").mkdir()
        (self.root / "helpers" / "packing.py").write_text("STEP = 8\n")
        bake.module_facts.cache_clear()

    def tearDown(self):
        bake.module_facts.cache_clear()
        self.directory.cleanup()

    def entry(self, text):
        path = self.root / "entry.py"
        path.write_text(text)
        return path

    def test_a_module_reached_through_sys_path_is_counted(self):
        entry = self.entry('import pathlib\nimport sys\nimport numpy\n'
                           'sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "helpers"))\n'
                           'import packing\n')
        self.assertEqual(bake.closure([entry]), sorted([entry, self.root / "helpers" / "packing.py"]))

    def test_a_tracked_module_no_root_holds_fails_naming_it(self):
        entry = self.entry("import gfx_color\n")
        with self.assertRaisesRegex(bake.SettingsError, "gfx_color in .*entry.py"):
            bake.closure([entry])

    def test_a_module_that_imports_this_tool_is_not_followed(self):
        (self.root / "helpers" / "consumer.py").write_text("from bake import bake\n")
        entry = self.entry('import pathlib\nimport sys\n'
                           'sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "helpers"))\n'
                           'import consumer\n')
        self.assertEqual(bake.closure([entry]), [entry])

    def test_consumers_are_followed_when_asked_and_a_from_pathlib_root_is_read(self):
        (self.root / "helpers" / "consumer.py").write_text("from bake import bake\nimport packing\n")
        entry = self.entry('from pathlib import Path\nimport sys\n'
                           'sys.path.insert(0, str(Path(__file__).resolve().parent / "helpers"))\n'
                           'import consumer\n')
        helpers = self.root / "helpers"
        self.assertEqual(bake.closure([entry], consumers=True),
                         sorted([entry, helpers / "consumer.py", helpers / "packing.py"]))


class StageTests(unittest.TestCase):
    def test_digest_follows_same_process_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory).resolve()
            entry, helper, native = (root / name for name in ("entry.py", "helper.py", "native.c"))
            entry.write_text('import pathlib\nfrom helper import value\n'
                             'SOURCE = pathlib.Path(__file__).parent / "native.c"\n'
                             'def main():\n    return value() + 1\n')
            helper.write_text("def value():\n    return 1\n")
            native.write_text("int value = 1;\n")
            with mock.patch.object(bake, "TOOLS", root), \
                    mock.patch.object(bake, "tracked_requirements", return_value=[]), \
                    mock.patch.dict(bake.STAGES, {"scratch": ("entry.py:main",)}):
                original = bake.tool_digest("scratch")
                for path in (entry, helper, native):
                    with self.subTest(path=path):
                        before = path.read_bytes()
                        stamp = path.stat()
                        path.write_bytes(before.replace(b"1", b"2"))
                        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                        try:
                            self.assertNotEqual(bake.tool_digest("scratch"), original)
                        finally:
                            path.write_bytes(before)
                        self.assertEqual(bake.tool_digest("scratch"), original)

    def test_only_requested_stages_are_hashed(self):
        entries = {"mesh": pathlib.Path("cut.mesh")}
        with mock.patch.object(bake, "tool_digest", side_effect=TOOL_KEYS.__getitem__) as hashed:
            self.assertEqual(bake.bakes_in({"cut": entries}, {}, starts={}), [])
            hashed.assert_not_called()
            entries["tap"] = TOOLS.parent / "main/engine/sounds/tap.sound.toml"
            sound, = bake.bakes_in({"cut": entries}, {}, starts={})
            self.assertEqual(sound.kind, "sound")
            hashed.assert_called_once_with("sound")

    def names(self, stage):
        return {tool_path(path) for path in bake.stage_files(stage)}

    def test_reference_closure_measures_card_allocations(self):
        self.assertTrue({"r3d/reference_render.py", "r3d/mesh_source.py"} <= self.names("reference"))
        for stage in ('mesh', 'reference', 'reference_pose'):
            units, _ = bake.stage_units(stage)
            reached = {name for unit in units for name in unit.names}
            self.assertTrue({'allocated_geometry', 'price_cards', 'group_savings', 'probe_views', 'returned_floor'}
                            <= reached, stage)

    def test_reference_reproduces_the_card_allocation_limits(self):
        from r3d.reference_set import reference_inputs

        job, scene = fitted_job()
        job.settings.cards = types.SimpleNamespace()
        inputs = reference_inputs(job, scene)
        self.assertIsNotNone(inputs.job().renderer.fit)
        self.assertEqual(inputs.job().renderer.variant.ceiling, job.renderer.variant.ceiling)
        before = bake.stage_keys(job, scene, TOOL_KEYS)
        job.renderer.variant.ceiling = (job.renderer.variant.ceiling or job.renderer.variant.triangles) + 1
        after = bake.stage_keys(job, scene, TOOL_KEYS)
        for stage in ('reference', 'reference_pose'):
            self.assertNotEqual(before[stage], after[stage])

    def test_a_reference_judges_pictures_and_bodies_at_the_size_its_mesh_is_scored_in(self):
        from r3d.reference_set import reference_inputs
        from r3d.source.selection import drawn_focal

        job, scene = fitted_job()
        job.settings.cards = types.SimpleNamespace()
        focals, keys = [], []
        for size in ((184, 224), (368, 448)):
            sized = copy.deepcopy(job)
            sized.renderer.fit.score.size = size
            inputs = reference_inputs(sized, scene)
            self.assertEqual(drawn_focal(inputs.job(), inputs.scene()), drawn_focal(sized, scene))
            focals.append(drawn_focal(sized, scene))
            keys.append(bake.stage_keys(sized, scene, TOOL_KEYS))
        self.assertNotEqual(*focals)
        for stage in ("reference", "reference_pose"):
            self.assertNotEqual(keys[0][stage], keys[1][stage], stage)
        self.assertEqual(keys[0]["traced_pose"], keys[1]["traced_pose"], "a pose is found by the faces its rays cross")

    def test_a_stage_counts_its_entries_and_what_they_import(self):
        self.assertTrue({"r3d/mesh_import.py", "r3d/light.py", "r3d/__init__.py"} <= self.names("mesh"))
        self.assertTrue({"r3d/appearance_simplify.py", "r3d/fit/stage.py", "r3d/fit/copies.py"} <= self.names("fit"))
        # The reference stage's entry is named by the fit's key through the reference key, so the fit stops there.
        self.assertNotIn("r3d/fitted_variant.py", self.names("fit"))

    def test_cards_code_keys_mesh_and_reference_stages(self):
        expected = {"r3d/cards/choose.py": "probe_weights", "r3d/cards/bake.py": "bake_pixels",
                    "r3d/cards/emit.py": "make_shape", "r3d/cards/decide.py": "carded",
                    "r3d/cards/pages.py": "pack_pages", "r3d/thin.py": "dense_aggregates"}
        for stage in ("mesh", "reference", "reference_pose"):
            self.assertTrue(set(expected) <= self.names(stage), stage)
            units, _ = bake.stage_units(stage)
            reached = {(tool_path(unit.path), name) for unit in units for name in unit.names}
            for path, name in expected.items():
                self.assertIn((path, name), reached, stage)

    def test_a_traced_pose_keys_the_source_it_is_traced_from_and_the_files_it_writes(self):
        # A pose store serves a pose under this key, so what chooses its source (hidden cards, the variant) and its
        # files (normals) must move it, not only the set's key.
        units, _ = bake.stage_units("reference_pose")
        reached = {name for unit in units if unit.path.name == "reference_render.py" for name in unit.names}
        self.assertTrue({"reference_source", "lit_source", "reference_variant", "REFERENCE_NORMALS", "write_pose"}
                        <= reached, reached)

    def test_a_card_price_keeps_the_traced_poses_and_a_source_change_does_not(self):
        units, _ = bake.stage_units("traced_pose")
        reached = {name for unit in units for name in unit.names}
        self.assertTrue({"load_source", "unique_source", "traceable", "crossed_faces", "write_pose"} <= reached)
        choice = {"select_source", "price_cards", "group_savings", "returned_floor", "make_strip", "find_units"}
        self.assertFalse(choice & reached, "the choice of cards keys no traced pose")
        chosen, _ = bake.stage_units("reference_pose")
        self.assertLessEqual(choice, {name for unit in chosen for name in unit.names})

        job, scene = fitted_job()
        before = bake.stage_keys(job, scene, TOOL_KEYS)
        cheaper = copy.deepcopy(job)
        cheaper.renderer.variant.triangles += 1
        cheaper.settings.cards = types.SimpleNamespace(never=("leaf",))
        after = bake.stage_keys(cheaper, scene, TOOL_KEYS)
        self.assertNotEqual(after["reference_pose"], before["reference_pose"])
        self.assertEqual(after["traced_pose"], before["traced_pose"])
        flatter = copy.deepcopy(job)
        flatter.settings.pictures, flatter.settings.bodies = True, True
        flatter.settings.walls = SimpleNamespace(texel=4.5)
        after = bake.stage_keys(flatter, scene, TOOL_KEYS)
        self.assertNotEqual(after["reference_pose"], before["reference_pose"])
        self.assertEqual(after["traced_pose"], before["traced_pose"], "pictures, walls and bodies only choose what hides")
        resampled = copy.deepcopy(job)
        resampled.renderer.fit.samples += 1
        self.assertNotEqual(bake.stage_keys(resampled, scene, TOOL_KEYS)["traced_pose"], before["traced_pose"])
        with mock.patch.object(bake, "source_digest", return_value="another source"):
            self.assertNotEqual(bake.stage_keys(job, scene, TOOL_KEYS)["traced_pose"], before["traced_pose"])

    def test_modules_reached_through_sys_path_are_in_the_stages_that_import_them(self):
        for stage in ("mesh", "reference", "fit"):
            self.assertIn("device/gfx_color.py", self.names(stage), stage)
        for stage in ("reference", "fit"):
            self.assertIn("render/colour_maths.py", self.names(stage), stage)

    def test_the_render_comparison_tool_is_in_no_stage(self):
        for stage in bake.STAGES:
            self.assertNotIn("render/render_compare.py", self.names(stage), stage)

    def test_a_stage_stops_at_another_stages_entry_and_at_what_consumes_bakes(self):
        self.assertFalse({"r3d/fitted_variant.py", "r3d/appearance_simplify.py", "r3d/reference_render.py"}
                         & self.names("mesh"))
        self.assertNotIn("r3d/appearance_simplify.py", self.names("reference"))
        self.assertNotIn("r3d/mesh_import.py", self.names("fit"))
        for stage in bake.STAGES:
            self.assertFalse(any(name.startswith("bake/") for name in self.names(stage)), stage)
            self.assertNotIn("r3d/build_pack.py", self.names(stage), stage)

    def test_pictures_key_the_start_on_what_judges_them(self):
        job, scene = fitted_job()
        job.settings.simplify.seal_seams, job.settings.cards, job.renderer.visibility = False, None, None
        job.settings.pictures, job.settings.walls, job.settings.bodies = False, None, False

        def start(job, scene):
            return bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())["start"]

        nearer = copy.deepcopy(scene)
        nearer.camera.components["camera"].half_fov_short_tan *= 2
        probes = copy.deepcopy(job)
        probes.settings.fit.probes.face = 7
        plain = start(job, scene)
        self.assertNotEqual(plain, start(probes, scene), "a simplified start chooses its planes on the probes")
        self.assertNotEqual(plain, start(job, nearer), "a simplified start is checked from the camera")
        for item in (job, probes):
            item.settings.pictures = True
        self.assertEqual(len({plain, start(job, scene), start(job, nearer), start(probes, scene)}), 4)
        for item in (job, probes):
            item.settings.pictures, item.settings.walls = False, None
        self.assertEqual(plain, start(job, scene), "walls left off change no key")
        for item in (job, probes):
            item.settings.walls = SimpleNamespace(texel=4.5)
        self.assertEqual(len({plain, start(job, scene), start(job, nearer), start(probes, scene)}), 4)
        for item in (job, probes):
            item.settings.walls, item.settings.bodies = None, True
        self.assertEqual(len({plain, start(job, scene), start(job, nearer), start(probes, scene)}), 4)

    def test_a_fit_edit_rekeys_the_fit_alone(self):
        job, scene = fitted_job()
        keys = bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())
        fit = copy.deepcopy(job)
        fit.renderer.fit.steps += 1
        refit = bake.stage_keys(fit, scene, TOOL_KEYS, AnyStart())
        self.assertEqual((keys["start"], keys["reference"]), (refit["start"], refit["reference"]))
        self.assertNotEqual(keys["fit"], refit["fit"])
        retool = bake.stage_keys(job, scene, {**TOOL_KEYS, "fit": "changed"}, AnyStart())
        self.assertEqual((keys["start"], keys["reference"]), (retool["start"], retool["reference"]))
        self.assertNotEqual(keys["fit"], retool["fit"])

    def test_the_references_do_not_read_the_start(self):
        """References share across start budgets when card selection is off."""
        job, scene = fitted_job()
        job.settings.cards = None
        keys = bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())
        other = copy.deepcopy(job)
        other.renderer.variant.triangles += 1
        other.renderer.shading = "changed"
        moved = bake.stage_keys(other, scene, TOOL_KEYS, AnyStart())
        self.assertNotEqual(keys["start"], moved["start"])
        self.assertEqual(keys["reference"], moved["reference"])
        rebaked = bake.stage_keys(job, scene, {**TOOL_KEYS, "mesh": "changed"}, AnyStart())
        self.assertNotEqual(keys["start"], rebaked["start"])
        self.assertEqual((keys["reference"], keys["fit"]), (rebaked["reference"], rebaked["fit"]))
        job.settings.cards = other.settings.cards = types.SimpleNamespace()
        self.assertNotEqual(bake.stage_keys(job, scene, TOOL_KEYS)["reference"],
                            bake.stage_keys(other, scene, TOOL_KEYS)["reference"])

    def test_the_fit_is_keyed_on_its_starts_bytes_and_unknown_without_them(self):
        job, scene = fitted_job()
        keys = bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())
        self.assertNotEqual(keys["fit"], bake.stage_keys(job, scene, TOOL_KEYS, AnyStart("f" * 64))["fit"])
        self.assertIsNone(bake.stage_keys(job, scene, TOOL_KEYS)["fit"])

    def test_fit_keys_the_ceiling_and_seal_camera_with_identical_input_bytes(self):
        job, scene = fitted_job()
        starts = AnyStart()
        keys = bake.stage_keys(job, scene, TOOL_KEYS, starts)
        self.assertIsNotNone(keys["fit"])
        raised = copy.deepcopy(job)
        raised.renderer.variant.ceiling = (job.renderer.variant.ceiling or job.renderer.variant.triangles) + 1
        moved = copy.deepcopy(scene)
        moved.region = ((-1, -1, -1), (1, 1, 1))
        self.assertNotEqual(keys["reference"], bake.stage_keys(job, moved, TOOL_KEYS, starts)["reference"])
        nearer = copy.deepcopy(scene)
        nearer.camera.components["camera"].near_z /= 2
        for field, variant, camera_scene in (("ceiling", raised, scene), ("region", job, moved),
                                                ("near_z", job, nearer)):
            with self.subTest(field=field):
                changed = bake.stage_keys(variant, camera_scene, TOOL_KEYS, starts)
                for digest in ("start_sha256", "reference_sha256"):
                    self.assertEqual(changed[digest], keys[digest])
                self.assertIsNotNone(changed["fit"])
                self.assertNotEqual(changed["fit"], keys["fit"])

    def test_levels_key_the_camera_region_with_fixed_fit_bytes(self):
        job, scene = fitted_job()
        moved = copy.deepcopy(scene)
        moved.region = ((-1, -1, -1), (1, 1, 1))
        starts = AnyStart()
        before = bake.stage_keys(job, scene, TOOL_KEYS, starts)
        digest = bake.digest
        from r3d.reference_set import reference_inputs

        # Only the levels stage should see the changed region.
        with mock.patch("r3d.reference_set.reference_inputs", return_value=reference_inputs(job, scene)), \
                mock.patch.object(bake, "mesh_recipe", return_value=bake.mesh_recipe(job, scene, TOOL_KEYS)), \
                mock.patch.object(bake, "digest", side_effect=lambda recipe: before["fit"]
                                  if recipe[0] == "fit" else digest(recipe)):
            after = bake.stage_keys(job, moved, TOOL_KEYS, starts)
        self.assertEqual({key: value for key, value in before.items() if key != "levels"},
                         {key: value for key, value in after.items() if key != "levels"})
        self.assertNotEqual(before["levels"], after["levels"])

    def test_a_fit_waits_for_reference_bytes_and_counts_them_independently_of_its_start(self):
        job, scene = fitted_job()
        keys = bake.stage_keys(job, scene, TOOL_KEYS)
        starts = {keys["start"]: START_SHA256}
        self.assertIsNone(bake.stage_keys(job, scene, TOOL_KEYS, starts)["fit"])
        locked = bake.stage_keys(job, scene, TOOL_KEYS, {**starts, keys["reference"]: REFERENCE_SHA256})
        changed = bake.stage_keys(job, scene, TOOL_KEYS, {**starts, keys["reference"]: MADE_SHA256})
        self.assertEqual(locked["start_sha256"], changed["start_sha256"])
        self.assertNotEqual(locked["fit"], changed["fit"])

    def test_the_reference_key_counts_every_field_its_render_reads(self):
        from r3d.fitted_variant import ReferenceInputs, reference_inputs

        with tempfile.TemporaryDirectory() as directory:
            scene = load_scene(write_fitted_tree(pathlib.Path(directory)))
            inputs = reference_inputs(scene.renderers[0], scene)
            fields = {field.name for field in dataclasses.fields(ReferenceInputs)}
            recipe = bake.reference_recipe(inputs, TOOL_KEYS)
            self.assertEqual(set(recipe) - {"sources"}, fields)
            brighter = dataclasses.replace(inputs, tonemap_white=inputs.tonemap_white * 2)
            self.assertNotEqual(bake.digest(recipe), bake.digest(bake.reference_recipe(brighter, TOOL_KEYS)))

    def test_a_fit_brings_its_start_as_a_mesh_bake_no_pack_holds(self):
        found = bake.bakes([build_pack.DEFAULT_SEARCH])
        fits = [item for item in found if item.kind == "fit"]
        if not fits:
            self.skipTest("no fitted renderer in the tree")
        starts = {item.key: item for item in found if not item.packed and item.kind == "mesh"}
        for fit in fits:
            self.assertIn(fit.stages["start"], starts)
            self.assertEqual(starts[fit.stages["start"]].output,
                             fit.output.removesuffix(bake.FIT_MARKER + fit.suffix) + bake.START_MARKER + fit.suffix)


def write_fitted_tree(root, names=("fit",), visibility=REGION, extra=""):
    """A scene placing one fitted renderer per name, all of one import, so they share a start, then `extra`
    objects. Their recipes differ in their steps, so each fit is a bake of its own."""
    write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + PROBES + VARIANT)
    objects = "".join(
        renderer(name=name, extra='variant = "mesh"\nbake = true\n' + visibility
                 + FIT.replace(f"steps = {FIT_STEPS}", f"steps = {FIT_STEPS + index}"))
        for index, name in enumerate(names))
    return write_scene(root, objects + extra + sun_object() + camera(path=True), HEAD)


def row_of(item, sha256, **fields):
    """The row a run or the lock holds for `item`."""
    return {"output": item.output, "source": "scene.scene.toml", "key": item.key, "sha256": sha256, "size": 1,
            "suffix": bake.BUNDLE_SUFFIX, **fields}


class FittedBakeCase(unittest.TestCase):
    """A temporary tree with fitted renderers, and the commands and keys over it."""

    names = ("fit",)
    extra = ""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.cache = self.root / "cache"
        self.scene_path = write_fitted_tree(self.root, self.names, extra=self.extra)
        # Each listing needs fresh scene and lock inputs, but the tools stay fixed until cache_clear().
        digest = bake.tool_digest
        self.enterContext(mock.patch.object(bake, "tool_digest", functools.cache(lambda stage: digest(stage))))
        found = self.bakes({})
        self.start = next(item for item in found if item.kind == "mesh" and not item.packed)
        self.reference = next(item for item in found if item.kind == "reference")

    def tearDown(self):
        self.directory.cleanup()

    def bakes(self, starts):
        return bake.bakes([self.root], starts)

    def fits(self, sha256):
        """The fits of the tree when its start has the bytes `sha256`."""
        starts = {key: row["sha256"] for key, row in self.locked(sha256).items()}
        return [item for item in self.bakes(starts) if item.kind == "fit"]

    def fit(self, sha256):
        return self.fits(sha256)[0]

    def level(self, sha256):
        fit = self.fit(sha256)
        starts = {self.start.key: sha256, self.reference.key: REFERENCE_SHA256, fit.key: FIT_SHA256}
        return next(item for item in self.bakes(starts)
                    if item.kind == "levels")

    def colour(self, sha256):
        """The colours bake over the fit and levels of that start."""
        starts = {self.start.key: sha256, self.reference.key: REFERENCE_SHA256, self.fit(sha256).key: FIT_SHA256,
                  self.level(sha256).key: FIT_SHA256}
        return next(item for item in self.bakes(starts) if item.kind == "colours")

    def fitted_keys(self, sha256):
        return [item.key for item in (self.fit(sha256), self.level(sha256), self.colour(sha256))]

    def command(self, argv, lock, made=None, cpu=None, status="completed"):
        """Runs bake.py main over the tree with the lock, the runs' makes and status and this host's CPU vendor given
        and produce.produce stubbed: a start is made with MADE_SHA256, a fit with FIT_SHA256. Returns what it did."""
        written, produced, fresh = [], [], []

        def stub(item, cache, lock=None, blender=None, fresh_references=None):
            produced.append(item)
            fresh.append(fresh_references)
            return row_of(item, {"mesh": MADE_SHA256, "reference": REFERENCE_SHA256}.get(item.kind, FIT_SHA256))

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(bake, "read_lock",
                               return_value=lock), \
                mock.patch.object(bake, "write_lock", side_effect=lambda rows, **kwargs: written.append(rows)), \
                mock.patch.object(bake, "runs_made", return_value=made or {}), \
                mock.patch.object(bake, "run_status", return_value=status) as asked, \
                mock.patch.object(bake, "cpu_vendor", return_value=cpu), \
                mock.patch.object(produce, "produce", side_effect=stub), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bake.main([*argv, str(self.root), "--cache", str(self.cache)])
        rows = written[0] if written else []
        return types.SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), produced=produced, fresh=fresh,
                                     rows={row["output"]: row for row in rows}, written=bool(written),
                                     status_asked=asked.call_count)

    def locked(self, sha256, **fields):
        """The lock holding each start with the bytes `sha256` and each reference set with REFERENCE_SHA256."""
        found = self.bakes({})
        return {**{item.key: row_of(item, REFERENCE_SHA256) for item in found if item.kind == "reference"},
                **{item.key: row_of(item, sha256, **fields) for item in found if item.kind == "mesh"}}


class CarvedBakeTests(FittedBakeCase):
    names = ("fit", "other")

    def test_each_carved_renderer_has_its_own_bundle_start_and_byte_keyed_fit(self):
        path = self.root / "mesh.import.toml"
        path.write_text(path.read_text() + '\n[[objects.meshes]]\nmatch = { material = "m" }\n')
        found = self.bakes(AnyStart())
        starts = [item for item in found if item.kind == "mesh"]
        fits = [item for item in found if item.kind == "fit"]
        self.assertEqual(len(starts), len(self.names))
        self.assertEqual(len({item.key for item in starts}), len(self.names))
        self.assertTrue(all(item.output.endswith('.start.bundle') for item in starts))
        self.assertTrue(all(item.output.endswith('.bundle') for item in fits))
        changed = [item for item in self.bakes(AnyStart(MADE_SHA256)) if item.kind == "fit"]
        self.assertTrue(set(item.key for item in fits).isdisjoint(item.key for item in changed))

    def test_renderers_with_the_same_reference_inputs_share_one_bake_and_output(self):
        found = self.bakes(AnyStart())
        fits = [item for item in found if item.kind == "fit"]
        references = [item for item in found if item.kind == "reference"]
        self.assertEqual(len(fits), len(self.names))
        self.assertEqual(references, [self.reference])
        self.assertTrue(all(item.reference is references[0] for item in fits))
        self.assertEqual(references[0].suffix, bake.REFERENCE_SUFFIX)
        self.assertFalse(references[0].packed)


class FittedBakeTests(FittedBakeCase):
    """The bake, lock and list commands over a tree with one fitted renderer, and the keys it gives."""

    def lock_from_run(self, lock):
        """`lock --from-run` where a run made the start with MADE_SHA256 and the fit of every start there
        could be: the rows it writes."""
        made = {self.start.key: row_of(self.start, MADE_SHA256, run=RUN),
                self.reference.key: row_of(self.reference, REFERENCE_SHA256, run=RUN)}
        for sha256 in (LOCKED_SHA256, SEEDED_SHA256, MADE_SHA256):
            made[self.fit(sha256).key] = row_of(self.fit(sha256), FIT_SHA256, run=RUN)
            made[self.level(sha256).key] = row_of(self.level(sha256), FIT_SHA256, run=RUN)
            made[self.colour(sha256).key] = row_of(self.colour(sha256), FIT_SHA256, run=RUN)
        return self.command(["lock", "--from-run", str(RUN)], lock, made)

    def test_produce_fit_fetches_the_locked_start_and_unpacks_the_locked_reference(self):
        from r3d import reference_set
        from r3d.fit.inputs import fit_inputs
        from test_r3d_reference import write_reference_tree

        source = self.root / "references"
        source.mkdir()
        expected = write_reference_tree(source)
        reference = self.root / self.reference.output
        reference.write_bytes(reference_set.pack_references(source, reference_set.fit_sets()))
        start = self.root / self.start.output
        start.write_bytes(b"locked start bundle")
        lock = {item.key: produce.record(item, path, self.cache)
                for item, path in ((self.start, start), (self.reference, reference))}
        fit = next(item for item in self.bakes(bake.locked_starts(lock)) if item.kind == "fit")
        # Local makes differ, so only the lock supplies the bytes the fit names.
        for item, path in ((self.start, start), (self.reference, reference)):
            path.write_bytes(b"other locally made bytes")
            produce.record(item, path, self.cache)

        def fit_stage(record, work, *, target, inputs, start):
            self.assertEqual(record, fit_inputs(fit.job, fit.scene))
            self.assertEqual(start.read_bytes(), b"locked start bundle")
            self.assertEqual({path.relative_to(inputs).as_posix(): path.read_bytes()
                              for path in inputs.rglob("*") if path.is_file()}, expected)
            target.write_bytes(b"fitted bundle")

        with mock.patch("r3d.fit.stage.fit", side_effect=fit_stage) as stage:
            row = produce.produce_fit(fit, self.cache, lock)
        stage.assert_called_once()
        self.assertEqual(bake.cached(row, fit.suffix, self.cache).read_bytes(), b"fitted bundle")

    def test_a_seeded_start_is_replaced_by_the_runs_make_in_the_key_of_its_fit(self):
        done = self.lock_from_run(self.locked(SEEDED_SHA256, seeded=True))
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.rows[self.start.output]["sha256"], MADE_SHA256)
        self.assertEqual(done.rows[self.fit(MADE_SHA256).output]["key"], self.fit(MADE_SHA256).key)

    def test_a_made_start_in_the_lock_wins_over_the_runs_in_the_key_of_its_fit(self):
        done = self.lock_from_run(self.locked(LOCKED_SHA256, run=RUN - 1))
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.rows[self.start.output]["sha256"], LOCKED_SHA256)
        self.assertEqual(done.rows[self.fit(LOCKED_SHA256).output]["key"], self.fit(LOCKED_SHA256).key)

    def test_a_start_only_the_run_made_keys_its_fit_as_the_lock_writes_it(self):
        done = self.lock_from_run({})
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.rows[self.start.output]["sha256"], MADE_SHA256)
        self.assertEqual(done.rows[self.fit(MADE_SHA256).output]["key"], self.fit(MADE_SHA256).key)

    def test_a_run_that_made_the_start_but_not_the_fit_locks_the_start_and_fails_naming_the_fit(self):
        made = {self.start.key: row_of(self.start, MADE_SHA256, run=RUN)}
        done = self.command(["lock", "--from-run", str(RUN)], {}, made)
        self.assertEqual(list(done.rows), [self.start.output])
        self.assertEqual(done.code, 1)
        self.assertIn(self.fit(MADE_SHA256).output, done.err)

    def test_a_partial_lock_writes_the_rows_it_has_and_names_the_rest_without_failing(self):
        made = {self.start.key: row_of(self.start, MADE_SHA256, run=RUN)}
        done = self.command(["lock", "--from-run", str(RUN), "--partial"], {}, made)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(list(done.rows), [self.start.output])
        self.assertIn("still to lock", done.out)
        self.assertIn(self.fit(MADE_SHA256).output, done.out)

    def test_a_lock_from_a_run_still_going_fails_naming_it_and_writes_nothing(self):
        made = {self.start.key: row_of(self.start, MADE_SHA256, run=RUN)}
        for status in ("queued", "in_progress"):
            done = self.command(["lock", "--from-run", str(RUN), "--partial"], {}, made, status=status)
            self.assertEqual(done.code, 1)
            self.assertIn(f"run {RUN} is {status}", done.err)
            self.assertFalse(done.written)

    def test_a_lock_without_a_run_asks_no_status(self):
        done = self.command(["lock", "--partial"], self.locked(LOCKED_SHA256, run=RUN), status="in_progress")
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.status_asked, 0)

    def test_kinds_repeat_and_levels_key_on_the_fit_the_same_command_made(self):
        done = self.command(["bake", "--kind", "fit", "--kind", "levels"], self.locked(LOCKED_SHA256, run=RUN))
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual([item.key for item in done.produced], [self.fit(LOCKED_SHA256).key, self.level(LOCKED_SHA256).key])

    def test_a_texture_keys_on_the_levels_the_same_command_made_and_waits_without_them(self):
        """A texture's key names its packed mesh's bytes: levels made just before it in one command give them."""
        fit = self.fit(LOCKED_SHA256)
        lock = {**self.locked(LOCKED_SHA256, run=RUN), fit.key: row_of(fit, FIT_SHA256, run=RUN)}
        with mock.patch("r3d.texture.texture_settings.renderer_textures", return_value={"size": 1}):
            alone = self.command(["bake", "--kind", "texture"], lock)
            chained = self.command(["bake", "--kind", "levels", "--kind", "texture"], lock)
        self.assertEqual(alone.code, 0, alone.err)
        self.assertEqual(alone.produced, [])
        self.assertIn("skipped", alone.out)
        self.assertEqual(chained.code, 0, chained.err)
        self.assertEqual([item.kind for item in chained.produced], ["levels", "texture"])
        self.assertEqual(chained.produced[1].stages["start_sha256"], FIT_SHA256)

    def test_colours_key_on_the_levels_reference_and_texture_bytes_and_wait_for_each(self):
        fit, level, colour = self.fit(LOCKED_SHA256), self.level(LOCKED_SHA256), self.colour(LOCKED_SHA256)
        known = {self.start.key: LOCKED_SHA256, self.reference.key: REFERENCE_SHA256, fit.key: FIT_SHA256,
                 level.key: FIT_SHA256}

        def colours(starts):
            return next(item for item in self.bakes(starts) if item.kind == "colours")

        self.assertEqual((colour.packed, level.packed), (True, False))
        self.assertEqual(colour.output, level.output.replace(bake.LEVELS_MARKER, ""))
        self.assertNotEqual(colours({**known, level.key: MADE_SHA256}).key, colour.key)
        self.assertIsNone(colours({key: value for key, value in known.items() if key != level.key}).key)
        with mock.patch("r3d.texture.texture_settings.renderer_textures", return_value={"size": 1}):
            waiting = colours(known)
            self.assertIsNone(waiting.key)
            self.assertIn(f"its texture {waiting.texture.key} is not locked", bake.unlocked(waiting))
            self.assertEqual(waiting.texture.stages["start_sha256"], FIT_SHA256, "the texture is keyed on the levels")
            textured = [colours({**known, waiting.texture.key: sha256}).key for sha256 in (MADE_SHA256, LOCKED_SHA256)]
        self.assertEqual(len({*textured, colour.key}), 3)

    def test_levels_key_on_the_textures_only_where_they_name_a_material(self):
        fit = self.fit(LOCKED_SHA256)
        known = {self.start.key: LOCKED_SHA256, self.reference.key: REFERENCE_SHA256, fit.key: FIT_SHA256}

        def level(fill, materials=("Brick",)):
            textures = SimpleNamespace(materials=list(materials), size=64, fill=fill)
            with mock.patch("r3d.texture.texture_settings.renderer_textures", return_value=textures):
                return next(item for item in self.bakes(known) if item.kind == "levels")

        plain, filled = level(16.0, ()), level(8.0)
        self.assertEqual(plain.key, self.level(LOCKED_SHA256).key)
        self.assertEqual(len({plain.key, filled.key, level(4.0).key}), 3)
        self.assertEqual(filled.stages["textures"].fill, 8.0)

    def test_an_import_with_pictures_bakes_their_pages_without_a_textures_file(self):
        self.assertNotIn("texture", [item.kind for item in self.bakes({})])
        path = next(self.root.rglob("*.import.toml"))
        path.write_text(path.read_text().replace("[geometry]\n", "[geometry]\npictures = true\n", 1))
        items = {item.kind: item for item in self.bakes({})}
        self.assertEqual(items["texture"].stages["textures"].materials, [])
        self.assertIs(items["colours"].texture, items["texture"])

    def test_a_lock_row_whose_output_was_renamed_takes_the_new_name_and_keeps_its_bytes(self):
        level = self.level(LOCKED_SHA256)
        row = {**row_of(level, FIT_SHA256, run=RUN), "output": "before.bundle"}
        written, = bake.lock_rows([level], {level.key: row})
        self.assertEqual((written["output"], written["sha256"], written["run"]), (level.output, FIT_SHA256, RUN))

    def test_the_colours_stage_reads_the_locked_levels_texture_and_unpacked_references(self):
        from r3d import reference_set
        from test_r3d_reference import write_reference_tree

        source = self.root / "references"
        source.mkdir()
        expected = write_reference_tree(source)
        data = {"levels": b"levels", "texture": b"texture",
                "reference": reference_set.pack_references(source, reference_set.fit_sets())}
        paths = {name: self.root / name for name in data}
        for name, path in paths.items():
            path.write_bytes(data[name])

        def stage(levels, references, texture):
            self.assertEqual({path.relative_to(references).as_posix(): path.read_bytes()
                              for path in references.rglob("*") if path.is_file()}, expected)
            return levels + b"|" + (texture or b"none")

        for texture, made in ((object(), b"levels|texture"), (None, b"levels|none")):
            item = dataclasses.replace(self.colour(LOCKED_SHA256), texture=texture)
            with mock.patch("r3d.colours.colours_stage.colours", side_effect=stage), \
                    mock.patch.object(produce, "input_file", side_effect=lambda _bake, _cache, _lock, name: paths[name]):
                row = produce.produce_colours(item, self.cache, {})
            self.assertEqual(bake.cached(row, item.suffix, self.cache).read_bytes(), made)

    def test_a_start_made_by_the_mesh_pass_keys_its_fit_in_the_fit_pass(self):
        done = self.bake_keys_fit_on(["bake"], {}, MADE_SHA256)
        fitted = next(item for item in done.produced if item.kind == "fit")
        self.assertEqual(fitted.stages["reference_sha256"], REFERENCE_SHA256)

    def test_the_locks_start_bytes_win_over_bytes_made_again_here_in_the_key_of_its_fit(self):
        """--again makes a locked start once more, with other bytes; its fit is still keyed on the lock's, and the
        run fails naming the start."""
        done = self.bake_keys_fit_on(["bake", "--again"], self.locked(LOCKED_SHA256, run=RUN), LOCKED_SHA256, code=1)
        self.assertIn(self.start.output, done.err)
        self.assertIn("made again with other bytes", done.err)
        self.assertIn(f"sha256 {MADE_SHA256}", done.out)

    def test_making_again_with_the_locked_bytes_succeeds(self):
        done = self.command(["bake", "--again"], self.locked(MADE_SHA256, run=RUN))
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("the same bytes as the lock", done.out)

    def test_a_seeded_start_made_again_here_keys_its_fit_on_the_bytes_made(self):
        """A seeded row's bytes were carried over, not made by its key's code: the start made here replaces them."""
        self.bake_keys_fit_on(["bake", "--again"], self.locked(SEEDED_SHA256, seeded=True), MADE_SHA256)

    def bake_keys_fit_on(self, args, locked, sha256, code=0):
        """ARGS over LOCKED make the start and reference set, then a fit and level keyed on start bytes SHA256."""
        done = self.command(args, locked)
        self.assertEqual(done.code, code, done.err)
        self.assertEqual([item.key for item in done.produced],
                         [self.start.key, self.reference.key, *self.fitted_keys(sha256)])
        return done

    def test_a_bake_prunes_first_and_only_a_run_made_again_renders_fresh_references(self):
        with mock.patch.object(produce, "prune_references") as prune:
            plain = self.command(["bake"], self.locked(LOCKED_SHA256, run=RUN))
            again = self.command(["bake", "--again"], self.locked(LOCKED_SHA256, run=RUN))
        self.assertEqual([call.args for call in prune.call_args_list], [(self.cache,), (self.cache,)])
        def references(done):
            return [fresh for item, fresh in zip(done.produced, done.fresh) if item.kind == "reference"]

        self.assertEqual(references(plain), [])
        self.assertEqual(len(references(again)), 1)
        self.assertIsNotNone(references(again)[0], "a run made again gives its reference sets a folder of its own")

    def test_a_locked_start_is_not_made_and_keys_its_fit(self):
        done = self.command(["bake"], self.locked(LOCKED_SHA256, run=RUN))
        self.assertEqual([item.key for item in done.produced], self.fitted_keys(LOCKED_SHA256))

    def test_a_fit_whose_start_is_neither_locked_nor_made_raises_naming_it_and_makes_nothing(self):
        fit_output = self.fit(MADE_SHA256).output
        for argv in (["bake", "--kind", "fit"], ["bake", "--only", fit_output]):
            with self.subTest(argv=argv):
                done = self.command(argv, {})
                self.assertEqual(done.code, 1)
                self.assertIn(fit_output, done.err)
                self.assertIn("are not locked", done.err)
                self.assertEqual(done.produced, [])

    def test_levels_whose_fit_is_not_locked_are_skipped_naming_the_fit_and_the_run_goes_on(self):
        """The CPU run bakes --kind levels before any GPU run made the fit: it must not fail."""
        done = self.command(["bake", "--kind", "levels"], self.locked(LOCKED_SHA256, run=RUN))
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.produced, [])
        self.assertIn(f"skipped {self.level(LOCKED_SHA256).output}", done.out)
        self.assertIn(self.fit(LOCKED_SHA256).key, done.out)

    def test_list_says_a_fit_waits_for_its_start_until_the_start_is_locked(self):
        waiting = self.command(["list"], {})
        lines = {line.split("\t")[0]: line for line in waiting.out.splitlines()}
        self.assertIn("waits for its start", lines[self.fit(MADE_SHA256).output])
        self.assertNotIn("waits for its start", lines[self.start.output])
        ready = self.command(["list"], self.locked(LOCKED_SHA256, run=RUN))
        line = next(line for line in ready.out.splitlines() if line.startswith(self.fit(LOCKED_SHA256).output))
        self.assertIn(self.fit(LOCKED_SHA256).key, line)

    def test_a_fits_key_is_unknown_without_its_starts_sha_and_changes_with_it(self):
        self.assertIsNone(self.fit(None).key)
        self.assertIsNotNone(self.fit(LOCKED_SHA256).key)
        self.assertNotEqual(self.fit(LOCKED_SHA256).key, self.fit(MADE_SHA256).key)

class PosesTests(FittedBakeCase):
    def setUp(self):
        super().setUp()
        self.scene = load_scene(self.scene_path)
        self.job = self.scene.renderers[0]

    def keys(self, job=None):
        return bake.stage_keys(job or self.job, self.scene, TOOL_KEYS, AnyStart())

    def held_out(self, rows):
        tools = {**TOOL_KEYS, "poses": bake.tool_digest("poses")}
        return bake.held_out_key(self.job, self.scene, tools, rows)

    def test_camera_placement_does_not_change_bake_keys(self):
        before = self.bakes(AnyStart())
        text = self.scene_path.read_text(encoding="utf-8")
        stationary = 'name = "camera"\n'
        moved = stationary + "position = [1.0, 2.0, 3.0]\nrotation = [10.0, 30.0, 0.0]\n"
        self.assertIn(stationary, text)
        self.scene_path.write_text(text.replace(stationary, moved), encoding="utf-8")
        after = self.bakes(AnyStart())
        self.assertTrue(all(item.key is not None for item in before))
        self.assertEqual([(item.output, item.key) for item in before], [(item.output, item.key) for item in after])

    def test_scene_editor_is_outside_all_bake_tools(self):
        for stage in bake.STAGES:
            with self.subTest(stage=stage):
                self.assertNotIn("scene/scene_edit.py", {tool_path(path) for path in bake.stage_files(stage)})

    def test_sampler_closure_is_outside_consumers(self):
        # build/packages.py finds the built board, whose panel the mesh stage's impostor switch is measured at
        # (r3d/cards/switch_inputs.py), so only the sampler's own modules stay outside.
        excluded = {"anim/keys_file.py", "anim/scene_fields.py", "anim/track_host.py", "anim/tracks_asset.py"}
        for stage in ("mesh", "reference", "fit"):
            files = bake.stage_files(stage)
            self.assertFalse(excluded & {tool_path(path) for path in files})
            # A header read only for its defines is keyed by them, as data; what the stage compiles is keyed by content.
            compiled = [path for path, key in bake.native_inputs(files).items()
                        if (bake.REPO / path).is_file() and key == bake.c_content(bake.REPO / path)]
            self.assertFalse(any(path.startswith(("launcher/main/anim/", "launcher/main/asset/",
                                                 "launcher/packages/math/"))
                                 or path == "launcher/tools/anim/track_host.c" for path in compiled))

    def test_second_module_declares_bake_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "other_binding.py"
            data = path.with_suffix(".txt")
            data.write_text("first", encoding="utf-8")
            path.write_text("from pathlib import Path\n"
                            "def bake_inputs():\n"
                            "    return Path(__file__).with_suffix('.txt').read_text(encoding='utf-8')\n",
                            encoding="utf-8")
            self.assertEqual(bake.native_inputs([path])[bake.relative(path)], bake.digest("first"))
            data.write_text("second", encoding="utf-8")
            self.assertEqual(bake.native_inputs([path])[bake.relative(path)], bake.digest("second"))

    def test_track_entry_tag_is_a_native_input(self):
        from anim import tracks_asset

        path = TOOLS / "anim/tracks_asset.py"
        before = bake.native_inputs([path])
        with mock.patch.object(tracks_asset, "TYPE", b"TEST"):
            after = bake.native_inputs([path])
        self.assertNotEqual(before.get(bake.relative(path)), after.get(bake.relative(path)))

    def test_bake_inputs_with_required_arguments_is_not_a_hook(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "other_binding.py"
            path.write_text("def bake_inputs(found, lock):\n    return found, lock\n", encoding="utf-8")
            self.assertNotIn(bake.relative(path), bake.native_inputs([path]))

    def test_scene_writer_is_outside_consumers(self):
        for stage in ("mesh", "reference", "fit"):
            with self.subTest(stage=stage):
                files = bake.stage_files(stage)
                self.assertNotIn("r3d/scene_asset.py",
                                 {tool_path(path) for path in files})

    def test_encoder_padding_changes_the_rows_cache_key_but_keeps_the_held_out_key(self):
        from anim import tracks_asset

        before_rows, after_rows = bake.Poses(), bake.Poses()
        before = self.held_out(before_rows)
        original = tracks_asset.encode
        with mock.patch.object(tracks_asset, "encode", side_effect=lambda *args, **kwargs:
                               original(*args, **kwargs) + bytes(1)):
            after = self.held_out(after_rows)
        self.assertNotEqual(set(before_rows.rows), set(after_rows.rows))
        self.assertEqual(sorted(before_rows.rows.values()),
                         sorted(after_rows.rows.values()))
        self.assertEqual(before, after)

    def test_native_refactor_changes_the_rows_cache_key_but_keeps_the_held_out_key(self):
        from anim import track_host

        before_rows, after_rows = bake.Poses(), bake.Poses()
        before = self.held_out(before_rows)
        with tempfile.TemporaryDirectory() as directory:
            scratch = pathlib.Path(directory) / "track_host.c"
            original = TOOLS / "anim/track_host.c"
            code = original.read_text().replace("return 0;", "return (0);")
            self.assertNotEqual(code, original.read_text())
            scratch.write_text(code)
            sources = tuple(scratch if path == original else path for path in track_host.SOURCES)
            native = bake.native_inputs
            def changed(files, units=None):
                result = native(files, units)
                if any(path.name == "track_host.py" for path in files):
                    result[bake.relative(original)] = bake.c_content(scratch)
                return result
            with mock.patch.object(track_host, "SOURCES", sources), mock.patch.object(bake, "native_inputs", side_effect=changed):
                bake.tool_digest.cache_clear()
                try:
                    after = self.held_out(after_rows)
                finally:
                    bake.tool_digest.cache_clear()
        self.assertNotEqual(set(before_rows.rows), set(after_rows.rows))
        self.assertEqual(sorted(before_rows.rows.values()),
                         sorted(after_rows.rows.values()))
        self.assertEqual(before, after)

    def test_bistro_path_changes_only_the_held_out_key(self):
        from anim import tracks_asset

        scene = load_scene(TOOLS.parent / "demo/bistro/bistro.scene.toml")
        job = next(job for job in scene.renderers if job.renderer.fit is not None)
        _, (animation, _) = flight_camera(scene)
        clip = tracks_asset.bake(animation)
        encoded = clip
        rows = [(float(index),) * 6 for index in range(6)]

        def sample(animation, node, every_ms, width, height, lens, near):
            return width, height, lens, near, rows[:]

        with mock.patch("r3d.poses.sample_camera_rows", side_effect=sample), mock.patch.object(
            tracks_asset, "bake", side_effect=lambda _: encoded
        ):
            before = bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())
            scored = bake.held_out_key(job, scene, TOOL_KEYS)
            encoded = clip + b"changed"
            rows[0] = (10.0,) * 6
            self.assertEqual(bake.held_out_key(job, scene, TOOL_KEYS), scored, "the time-zero pose is not scored")
            encoded = clip + b"held out"
            rows[5] = (11.0,) * 6
            self.assertNotEqual(bake.held_out_key(job, scene, TOOL_KEYS), scored)
            after = bake.stage_keys(job, scene, TOOL_KEYS, AnyStart())

        for stage in ("start", "reference", "reference_pose", "fit", "levels"):
            self.assertIsNotNone(before[stage], stage)
        self.assertEqual(after, before)

    def test_a_simplified_start_is_keyed_by_the_camera_without_the_path(self):
        from anim_probe import write_camera_clip

        self.job.renderer.visibility = None
        self.job.settings.simplify.seal_seams = False
        before = self.keys()
        self.scene.camera.components["camera"].near_z += 1.0
        self.assertNotEqual(before["start"], self.keys()["start"], "the probes stand by the camera's near plane")
        before = self.keys()
        write_camera_clip(self.root, reach=2.0)
        self.assertEqual(before["start"], self.keys()["start"], "openings are looked for from probes in the region")

    def test_a_sealed_albedo_mesh_is_keyed_by_the_camera_too(self):
        self.job.bake = None
        self.job.settings.simplify.seal_seams = True
        before = bake.mesh_recipe(self.job, self.scene, TOOL_KEYS)
        self.scene.region = ((-1, -1, -1), (1, 1, 1))
        moved = bake.mesh_recipe(self.job, self.scene, TOOL_KEYS)
        self.assertNotEqual(before, moved)
        self.scene.camera.components["camera"].near_z += 1.0
        self.assertNotEqual(moved, bake.mesh_recipe(self.job, self.scene, TOOL_KEYS),
                            "the seal's probes stand by the camera whether the mesh is lit or not")

    def test_a_start_that_measures_impostors_is_keyed_by_the_picture_they_are_measured_in(self):
        self.job.settings.pictures = False
        self.job.renderer.fit.score = types.SimpleNamespace(size=(368, 448))

        def starts():
            keys = []
            for size in ((368, 448), (184, 224)):
                self.job.renderer.fit.score.size = size
                keys.append(bake.mesh_recipe(self.job, self.scene, TOOL_KEYS))
            return keys

        self.scene.region = None
        self.assertEqual(*starts(), "without a camera region no switch is measured")
        self.scene.region = ((-1, -1, -1), (1, 1, 1))
        self.assertNotEqual(*starts())

    def test_a_double_sided_mesh_is_keyed_by_the_camera_region_alone(self):
        self.job.renderer.visibility = None
        self.job.settings.simplify = None

        def start_after(change):
            before = self.keys()["start"]
            change()
            return before, self.keys()["start"]

        def move_region():
            low, high = self.scene.region
            self.scene.region = (low, tuple(value + 1.0 for value in high))

        def move_lens():
            self.scene.camera.components["camera"].near_z += 1.0

        self.scene.region = ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
        self.job.settings.double_sided = set()
        before, after = start_after(move_region)
        self.assertEqual(before, after, "a mesh with no double_sided material reads no region")
        self.job.settings.double_sided = {"m"}
        before, after = start_after(move_region)
        self.assertNotEqual(before, after, "a closed double_sided shell keeps the skin the camera region faces")
        before, after = start_after(move_lens)
        self.assertEqual(before, after, "the far skins read the region, not the lens")

    def test_bad_clip_naming_fails_load(self):
        from anim import clip_name

        for name, value in (("SUFFIX", ".broken.toml"), ("clip_id", mock.Mock(side_effect=ValueError("broken clip id")))):
            with self.subTest(name=name), mock.patch.object(clip_name, name, value):
                with self.assertRaises((ValueError, bake.SettingsError)):
                    load_scene(self.scene_path)

    def test_missing_clip_is_not_a_sampler_failure(self):
        _, (animation, _) = flight_camera(self.scene)
        animation.unlink()
        with self.assertRaises((FileNotFoundError, bake.SettingsError)):
            self.held_out(bake.Poses())

    def test_region_visibility_ignores_clip_changes(self):
        from anim_probe import write_camera_clip

        self.job.renderer.fit = None
        before = self.keys()
        write_camera_clip(self.root, reach=2.0)
        self.assertEqual(before, self.keys())


class CpuVendorTests(FittedBakeCase):
    """A run records the CPU vendor it made each row on, for a rerun's adoption; one runner makes every traced bake,
    so neither `bake` nor `lock` checks it, and the lock holds no vendor."""

    AMD, INTEL = "AuthenticAMD", "GenuineIntel"

    def made(self, start_cpu):
        """A run's makes: the start mesh and reference set on `start_cpu`, its fit and levels."""
        made = {item.key: row_of(item, sha256, run=RUN, cpu_vendor=start_cpu)
                for item, sha256 in ((self.start, MADE_SHA256), (self.reference, REFERENCE_SHA256))}
        fit = self.fit(MADE_SHA256)
        made[fit.key] = row_of(fit, FIT_SHA256, run=RUN)
        made[self.level(MADE_SHA256).key] = row_of(self.level(MADE_SHA256), FIT_SHA256, run=RUN)
        made[self.colour(MADE_SHA256).key] = row_of(self.colour(MADE_SHA256), FIT_SHA256, run=RUN)
        return made

    def test_a_run_on_either_vendor_locks_and_the_rows_name_none(self):
        for cpu in (self.AMD, self.INTEL):
            with self.subTest(cpu=cpu):
                done = self.command(["lock", "--from-run", str(RUN)], {}, self.made(cpu))
                self.assertEqual(done.code, 0, done.err)
                self.assertEqual(done.rows[self.start.output]["sha256"], MADE_SHA256)
                self.assertEqual(done.rows[self.reference.output]["sha256"], REFERENCE_SHA256)
                self.assertNotIn("cpu_vendor", done.rows[self.start.output])

    def test_baking_meshes_to_upload_makes_them_on_either_vendor(self):
        for cpu in (self.AMD, self.INTEL):
            with self.subTest(cpu=cpu), mock.patch.object(produce, "export"):
                done = self.command(["bake", "--kind", "mesh", "--out", str(self.root / "upload")], {}, cpu=cpu)
                self.assertEqual(done.code, 0, done.err)
                self.assertEqual([item.output for item in done.produced], [self.start.output])

    def test_the_vendor_is_read_from_cpuinfo_and_recorded_with_a_make(self):
        cpuinfo = self.root / "cpuinfo"
        cpuinfo.write_text("processor\t: 0\nvendor_id\t: AuthenticAMD\ncpu family\t: 25\n")
        tree = self.root / "one.bundle"
        tree.write_bytes(b"LMSH baked")
        with mock.patch.object(bake, "CPUINFO", cpuinfo):
            self.assertEqual(bake.cpu_vendor(), self.AMD)
            self.assertEqual(produce.record(bake_of("k" * 64, tree), tree, self.cache)["cpu_vendor"], self.AMD)
        with mock.patch.object(bake, "CPUINFO", self.root / "absent"):
            self.assertIsNone(bake.cpu_vendor())
            self.assertNotIn("cpu_vendor", produce.record(bake_of("j" * 64, tree), tree, self.cache))

    def test_a_lock_names_no_vendor(self):
        path = self.root / "bakes.lock"
        path.write_text('mesh_cpu_vendor = "AuthenticAMD"\n')
        self.assertEqual(bake.read_lock(path), {})
        bake.write_lock([row_of(self.start, MADE_SHA256, run=RUN)], path)
        self.assertNotIn("vendor", path.read_text())


def adopted_keys(case, rows, sha256, suffix):
    """The keys produce.adopt takes into case.cache from `rows` ({name: a row's host fields}, keyed by the name),
    on an AuthenticAMD host with case.GPU."""
    rows = [{"key": name * 8, "sha256": sha256, "suffix": suffix, **fields} for name, fields in rows.items()]
    with mock.patch.object(bake, "cpu_vendor", return_value="AuthenticAMD"), \
            mock.patch.object(bake, "gpu_name", return_value=case.GPU):
        return [row["key"] for row in produce.adopt(rows, case.cache)]


class GpuRowTests(FittedBakeCase):
    """A GPU bake's bytes differ between GPU models: a make on the GPU, a fit or a reference set traced on CUDA,
    names its GPU, and its lock row keeps it."""

    GPU = "NVIDIA GeForce RTX 5080 Laptop GPU"

    def test_the_gpu_is_read_from_nvidia_smi_and_recorded_only_with_a_make_on_the_gpu(self):
        tree = self.root / "one.bundle"
        tree.write_bytes(b"fit baked")
        with mock.patch.object(bake, "NVIDIA_SMI_NAME", (sys.executable, "-c", f"print({self.GPU!r}); print('x')")):
            self.assertEqual(bake.gpu_name(), self.GPU)
            self.assertEqual(produce.record(bake_of("k" * 64, tree, kind="fit"), tree, self.cache, on_gpu=True)["gpu"],
                             self.GPU)
            self.assertNotIn("gpu", produce.record(bake_of("j" * 64, tree), tree, self.cache))
        for absent in ((str(self.root / "no-nvidia-smi"),), (sys.executable, "-c", "pass")):
            with self.subTest(absent=absent), mock.patch.object(bake, "NVIDIA_SMI_NAME", absent):
                self.assertIsNone(bake.gpu_name())
                self.assertNotIn("gpu", produce.record(bake_of("i" * 64, tree, kind="fit"), tree, self.cache,
                                                       on_gpu=True))

    def test_the_driver_is_read_from_nvidia_smi(self):
        with mock.patch.object(bake, "NVIDIA_SMI_DRIVER", (sys.executable, "-c", "print('581.57'); print('x')")):
            self.assertEqual(bake.gpu_driver(), "581.57")
        with mock.patch.object(bake, "NVIDIA_SMI_DRIVER", (str(self.root / "no-nvidia-smi"),)):
            self.assertIsNone(bake.gpu_driver())

    def test_a_reference_set_and_its_poses_are_kept_apart_per_variant_gpu_and_driver(self):
        machines = [("cuda_ad_rgb", self.GPU, "581.57"), ("llvm_ad_rgb", self.GPU, "581.57"),
                    ("cuda_ad_rgb", "NVIDIA GeForce RTX 2060", "581.57"), ("cuda_ad_rgb", self.GPU, "590.10")]
        folders, stores = set(), set()
        for variant, gpu, driver in machines:
            module = types.SimpleNamespace(reference_variant=lambda variant=variant: variant)
            with mock.patch.dict(sys.modules, {"r3d.reference_render": module}), \
                    mock.patch.object(bake, "gpu_name", return_value=gpu), \
                    mock.patch.object(bake, "gpu_driver", return_value=driver), \
                    mock.patch.object(produce, "keyed_folder", side_effect=lambda folder, make: folders.add(folder)), \
                    mock.patch.object(produce, "read_references"):
                produce.reference_set("r" * 64, None, None, self.cache)
                stores.add(produce.PoseStore(self.cache, "p" * 64).key)
        self.assertEqual((len(folders), len(stores)), (len(machines), len(machines)))

    def test_a_fit_and_a_reference_set_name_the_gpu_and_a_reference_set_bakes_only_on_cuda(self):
        start = self.root / "start.bundle"
        start.write_bytes(b"start")
        item = dataclasses.replace(bake_of("r" * 64, self.root / "set.tar.xz", kind="reference"), stages={})
        fit = dataclasses.replace(bake_of("f" * 64, self.root / "fit.bundle", kind="fit"), stages={},
                                  scene=types.SimpleNamespace(path=self.root))

        def fit_stub(*args, target, **kwargs):
            target.write_bytes(b"fit")

        for variant, baked in (("cuda_ad_rgb", True), ("llvm_ad_rgb", False)):
            modules = {"r3d.reference_render": types.SimpleNamespace(reference_variant=lambda variant=variant: variant),
                       "r3d.reference_set": types.SimpleNamespace(reference_inputs=mock.MagicMock(),
                                                                  pack_references=lambda *args: b"packed",
                                                                  unpack_references=lambda *args: None),
                       "r3d.fit.inputs": types.SimpleNamespace(fit_inputs=mock.Mock()),
                       "r3d.fit.stage": types.SimpleNamespace(fit=fit_stub)}
            with self.subTest(variant=variant), mock.patch.dict(sys.modules, modules), \
                    mock.patch.object(bake, "gpu_name", return_value=self.GPU), \
                    mock.patch.object(produce, "reference_set", return_value=self.root), \
                    mock.patch.object(produce, "input_file", return_value=start):
                if baked:
                    self.assertEqual(produce.produce_reference(item, self.cache, {}, None)["gpu"], self.GPU)
                else:
                    with self.assertRaisesRegex(bake.SettingsError, "cuda_ad_rgb only.*optix_env"):
                        produce.produce_reference(item, self.cache, {}, None)
                self.assertEqual(produce.produce_fit(fit, self.cache, {})["gpu"], self.GPU)

    def test_a_reference_set_hides_the_cards_its_start_chose(self):
        from r3d import mesh_bundle

        tree = self.root / "start.bundle"
        tree.write_bytes(b"start")
        start = bake_of("s" * 64, tree)
        item = dataclasses.replace(bake_of("r" * 64, self.root / "set.tar.xz", kind="reference"), start=start)
        copies = [{"mesh": "leaf", "match": {"material": "leaf"}},
                  {"mesh": "tree" + mesh_bundle.FAR_SUFFIX, "match": {"objects": ["tree"]}}]
        self.assertIsNone(produce.start_cards(item, self.cache, {}), "no start yet")
        self.assertIsNone(produce.start_cards(dataclasses.replace(item, start=None), self.cache, {}))
        row = {"key": start.key, "seeded": True}
        self.assertIsNone(produce.start_cards(item, self.cache, {start.key: row}), "older code may have made its bytes")
        produce.record(start, tree, self.cache)
        with mock.patch.object(mesh_bundle, "decode", side_effect=lambda data: (data, copies)), \
                mock.patch.object(mesh_bundle, "masked_copies", side_effect=lambda entries, rows: rows):
            self.assertEqual(produce.start_cards(item, self.cache, {start.key: row}), ({"material": "leaf"},))

    def test_a_held_out_set_hides_the_cards_it_is_given(self):
        job, scene = fitted_job()
        cards, rendered = ({"material": "leaf"},), []
        modules = {"r3d.reference_render": types.SimpleNamespace(
            render_sets=lambda *args, hidden_cards=None, **options: rendered.append(hidden_cards))}
        with mock.patch.dict(sys.modules, modules), \
                mock.patch.object(bake, "held_out_key", return_value="h" * 64), \
                mock.patch.object(bake, "stage_keys", return_value={"reference_pose": "p", "traced_pose": "t"}), \
                mock.patch.object(produce, "trace_machine", return_value=[]), \
                mock.patch.object(produce, "read_references"), \
                mock.patch("r3d.reference_set.held_out_rows", return_value=(1, 1, 1.0, 1.0, [])):
            produce.held_out_set(job, scene, self.cache, {}, camera_flight=(scene.camera, None), hidden_cards=cards)
        self.assertEqual(rendered, [cards])

    def test_a_rerun_adopts_a_gpu_row_only_on_the_same_gpu_and_a_cpu_row_on_any(self):
        here = {"host": f"{platform.system()} {platform.machine()}", "cpu_vendor": "AuthenticAMD"}
        rows = {"same": {**here, "gpu": self.GPU}, "other": {**here, "gpu": "NVIDIA GeForce RTX 2060"},
                "cpu": here}
        self.assertEqual(sorted(adopted_keys(self, rows, REFERENCE_SHA256, bake.REFERENCE_SUFFIX)),
                         ["cpu" * 8, "same" * 8])

    def test_a_locked_fit_keeps_the_gpu_its_run_made_it_on(self):
        fit = self.fit(MADE_SHA256)
        made = {self.start.key: row_of(self.start, MADE_SHA256, run=RUN, cpu_vendor="AuthenticAMD"),
                self.reference.key: row_of(self.reference, REFERENCE_SHA256, run=RUN, cpu_vendor="AuthenticAMD"),
                fit.key: row_of(fit, FIT_SHA256, run=RUN, gpu=self.GPU),
                self.level(MADE_SHA256).key: row_of(self.level(MADE_SHA256), FIT_SHA256, run=RUN),
                self.colour(MADE_SHA256).key: row_of(self.colour(MADE_SHA256), FIT_SHA256, run=RUN)}
        done = self.command(["lock", "--from-run", str(RUN)], {}, made)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.rows[fit.output]["gpu"], self.GPU)
        self.assertNotIn("gpu", done.rows[self.start.output])
        path = self.root / "bakes.lock"
        bake.write_lock(list(done.rows.values()), path)
        self.assertIn(f'gpu = "{self.GPU}"', path.read_text(encoding="utf-8"))


class KeptWorkTests(FittedBakeCase):
    """A run that fails after making some fits uploads each one it finished, and a rerun makes only the rest:
    from this cache, or on a cold one from the run's uploads made on a host like this one."""

    names = ("first", "second", "third")
    GPU = "NVIDIA GeForce RTX 2060"

    def setUp(self):
        super().setUp()
        self.lock = self.locked(LOCKED_SHA256, run=RUN)
        self.outputs = [item.output for item in self.fits(LOCKED_SHA256)]
        self.out = self.root / "upload"

    def bake(self, cache, fail=None, from_run=None, gpu=GPU):
        """`bake --kind fit --out` into `cache`; making the fit `fail` raises as a lost lock stops the bake.
        Returns its exit code and the outputs it made."""
        produced = []

        def stub(item, cache, lock=None, blender=None, fresh_references=None):
            if item.output == fail:
                raise bake.BakeMissing("the heavy lock was lost")
            produced.append(item.output)
            path = self.root / item.output
            path.write_text(item.key, encoding="utf-8")
            return produce.record(item, path, cache, on_gpu=True)

        argv = ["bake", "--kind", "fit", str(self.root), "--cache", str(cache), "--out", str(self.out)]
        with mock.patch.object(bake, "read_lock", return_value=self.lock), \
                mock.patch.object(bake, "cpu_vendor", return_value="AuthenticAMD"), \
                mock.patch.object(bake, "gpu_name", return_value=gpu), \
                mock.patch.object(bake, "run_files", side_effect=lambda run, folder: self.uploads[run]), \
                mock.patch.object(produce, "produce", side_effect=stub), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = bake.main(argv + (["--from-run", str(from_run)] if from_run else []))
        return code, produced

    def uploaded(self):
        return sorted(row["output"] for row in produce.import_run(self.out, RUN, self.root / "lock-cache").values())

    def failed_run(self, attempt=1, cache=None, gpu=GPU):
        """Attempt `attempt` of run RUN, which made two fits and failed making the third; its upload is kept
        as run_files gives it, one folder per artifact."""
        code, produced = self.bake(cache or self.cache, fail=self.outputs[2], gpu=gpu,
                                   from_run=RUN if attempt > 1 else None)
        self.assertEqual(code, 1)
        self.assertEqual(produced, self.outputs[:2])
        self.uploads = {RUN: self.root / "run-upload"}
        shutil.copytree(self.out, self.uploads[RUN] / f"bakes-gpu-{attempt}")
        shutil.rmtree(self.out)

    def test_a_run_that_fails_after_two_fits_uploads_both(self):
        self.failed_run()
        self.assertEqual(sorted(row["output"] for row in
                                produce.import_run(self.uploads[RUN], RUN, self.root / "lock-cache").values()),
                         sorted(self.outputs[:2]))

    def test_a_rerun_takes_its_hosts_fits_though_a_later_attempt_made_them_on_another_gpu(self):
        self.failed_run()
        other = "NVIDIA GeForce RTX 5080 Laptop GPU"
        self.failed_run(attempt=2, cache=self.root / "other", gpu=other)
        code, produced = self.bake(self.root / "cold", from_run=RUN)
        self.assertEqual(code, 0)
        self.assertEqual(produced, self.outputs[2:])

    def test_a_rerun_on_the_same_cache_makes_only_the_unfinished_fit_and_uploads_all_three(self):
        self.failed_run()
        code, produced = self.bake(self.cache)
        self.assertEqual(code, 0)
        self.assertEqual(produced, self.outputs[2:])
        self.assertEqual(self.uploaded(), sorted(self.outputs))

    def test_a_rerun_on_a_cold_cache_takes_the_runs_uploads_and_makes_only_the_rest(self):
        self.failed_run()
        code, produced = self.bake(self.root / "cold", from_run=RUN)
        self.assertEqual(code, 0)
        self.assertEqual(produced, self.outputs[2:])
        self.assertEqual(self.uploaded(), sorted(self.outputs))

    def test_a_rerun_on_another_gpu_model_or_none_remakes_every_fit(self):
        self.failed_run()
        for gpu in ("NVIDIA GeForce RTX 5080 Laptop GPU", None):
            with self.subTest(gpu=gpu):
                code, produced = self.bake(self.root / f"cold-{gpu}", from_run=RUN, gpu=gpu)
                self.assertEqual(code, 0)
                self.assertEqual(produced, self.outputs)

    def test_a_mesh_or_export_is_adopted_only_from_the_same_host_and_cpu_vendor(self):
        here = {"host": f"{platform.system()} {platform.machine()}", "cpu_vendor": "AuthenticAMD"}
        rows = {"like": here, "vendor": {**here, "cpu_vendor": "GenuineIntel"},
                "host": {**here, "host": "Windows AMD64" if platform.system() != "Windows" else "Linux x86_64"},
                "unnamed": {"host": here["host"]}}
        self.assertEqual(adopted_keys(self, rows, FIT_SHA256, bake.BUNDLE_SUFFIX), ["like" * 8])
        self.assertEqual(sorted(path.stem for path in (self.cache / produce.KEY_INDEX).glob("*.json")), ["like" * 8])

    def test_a_bake_killed_mid_fit_leaves_every_finished_fit_uploadable(self):
        """A lost heavy lock stops the bake's whole process tree (device.run_to_end): no handler of its own runs."""
        script = textwrap.dedent("""
            import json, pathlib, sys, time
            from unittest import mock
            sys.path.insert(0, sys.argv[1])
            from bake import bake, produce
            root, lock_sha, last = pathlib.Path(sys.argv[2]), sys.argv[3], sys.argv[4]
            digests = json.loads(sys.argv[6])
            lock = {}

            def stub(item, cache, lock=None, blender=None, fresh_references=None):
                if item.output == last:
                    (root / "started").touch()
                    time.sleep(600)
                path = root / item.output
                path.write_text(item.key, encoding="utf-8")
                return produce.record(item, path, cache)

            with (mock.patch.object(bake, "tool_digest", side_effect=digests.__getitem__),
                  mock.patch.object(bake, "read_lock", return_value=lock),
                  mock.patch.object(bake, "gpu_name", return_value=None),
                  mock.patch.object(produce, "produce", side_effect=stub)):
                lock.update({item.key: {"output": item.output, "key": item.key, "sha256": lock_sha, "run": 1}
                             for item in bake.bakes([root]) if item.kind in ("mesh", "reference")})
                bake.main(["bake", "--kind", "fit", str(root), "--cache", str(root / "cache"), "--out", sys.argv[5]])
            """)
        # The deadline belongs to the fit interruption, with the fixture's tool hashes already available.
        digests = json.dumps({stage: bake.tool_digest(stage) for stage in bake.STAGES})
        process = subprocess.Popen([sys.executable, "-c", script, str(TOOLS), str(self.root), LOCKED_SHA256,
                                    self.outputs[2], str(self.out), digests],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 60
            while not (self.root / "started").exists():
                self.assertIsNone(process.poll(), "the bake ended before its last fit")
                self.assertLess(time.monotonic(), deadline, "the last fit never started")
                time.sleep(0.05)
        finally:
            process.kill()
            process.wait()
        self.assertEqual(self.uploaded(), sorted(self.outputs[:2]))


class OnlyTests(FittedBakeCase):
    def test_an_output_of_another_kind_is_refused_before_making_anything(self):
        def refuse(parser, message):
            raise ValueError(message)
        with mock.patch.object(bake.argparse.ArgumentParser, "error", refuse), \
                self.assertRaisesRegex(ValueError, f"{re.escape(self.start.output)} not of --kind fit"):
            self.command(["bake", "--kind", "fit", "--only", self.start.output], {})


class EntryStartTests(FittedBakeCase):
    """Two fitted renderers of one import."""

    names = ("first", "second")

    def test_distinct_bundle_entry_ids_make_distinct_start_bakes(self):
        found = self.bakes({})
        fits = [item for item in found if item.kind == "fit"]
        starts = [item for item in found if item.kind == "mesh"]
        self.assertEqual(len(fits), len(self.names))
        self.assertEqual(len(starts), len(self.names))
        self.assertEqual({item.stages["start"] for item in fits}, {start.key for start in starts})
        self.assertEqual({item.start for item in fits}, set(starts))

    def test_a_fits_start_is_an_unpacked_mesh_bake_named_for_its_entry(self):
        fit = self.fits(MADE_SHA256)[0]
        self.assertFalse(fit.packed)
        self.assertFalse(self.start.packed)
        self.assertEqual(self.start.output, fit.output.removesuffix(bake.FIT_MARKER + bake.BUNDLE_SUFFIX) + bake.START_SUFFIX)
        self.assertEqual(self.start.kind, "mesh")


class LockTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.cache = self.root / "cache"
        self.tree = self.root / "one.bundle"
        self.tree.write_bytes(b"LMSH baked")
        self.row = {"output": "one.bundle", "source": "a.scene.toml", "key": "k" * 64,
                    "sha256": hashlib.sha256(b"LMSH baked").hexdigest(), "size": 10}

    def tearDown(self):
        self.directory.cleanup()

    def test_the_lock_reads_back_what_was_written(self):
        path = self.root / "bakes.lock"
        bake.write_lock([self.row, {**self.row, "key": "j" * 64, "run": 7}], path)
        self.assertEqual(bake.read_lock(path), {"k" * 64: self.row, "j" * 64: {**self.row, "key": "j" * 64, "run": 7}})

    def test_a_seeded_row_reads_back_seeded(self):
        path = self.root / "bakes.lock"
        bake.write_lock([{**self.row, "seeded": True}], path)
        self.assertIn("seeded = true", path.read_text())
        self.assertIs(bake.read_lock(path)["k" * 64]["seeded"], True)

    def test_seeding_marks_every_row_and_a_runs_row_carries_no_mark(self):
        found = [bake_of("k" * 64, self.tree)]
        self.assertTrue(all(row["seeded"] for row in bake.seed(found, self.cache)))
        made = {"k" * 64: {**self.row, "run": 9}}
        self.assertNotIn("seeded", bake.lock_rows(found, {}, made)[0])

    def test_seeding_keeps_a_made_row_and_reseeds_a_seeded_one(self):
        found = [bake_of("k" * 64, self.tree)]
        made = {**self.row, "sha256": "f" * 64, "run": 4, "host": "Linux x86_64"}
        self.assertEqual(bake.seed(found, self.cache, {"k" * 64: made}), [made])
        stale = {**self.row, "sha256": "f" * 64, "seeded": True}
        self.assertEqual(bake.seed(found, self.cache, {"k" * 64: stale})[0]["sha256"], self.row["sha256"])

    def test_a_runs_make_replaces_a_seeded_row_but_never_a_made_one(self):
        found = [bake_of("k" * 64, self.tree)]
        made = {"k" * 64: {**self.row, "sha256": "f" * 64, "run": 9}}
        seeded = bake.lock_rows(found, {"k" * 64: {**self.row, "seeded": True}}, made)[0]
        self.assertEqual((seeded["run"], seeded["sha256"]), (9, "f" * 64))
        self.assertNotIn("seeded", seeded)
        kept = bake.lock_rows(found, {"k" * 64: {**self.row, "run": 4}}, made)[0]
        self.assertEqual((kept["run"], kept["sha256"]), (4, self.row["sha256"]))

    def waiting_fit(self):
        """A fit whose start, key "k" * 64, the lock does not have yet: its own key is unknown."""
        return bake.Bake(output="two.bundle", source=self.tree, holder="two", kind="fit", key=None,
                         suffix=bake.BUNDLE_SUFFIX, tree=self.root / "two.bundle",
                         stages={"start": "k" * 64, "reference": "r" * 64, "reference_sha256": REFERENCE_SHA256})

    def test_a_run_locks_a_start_while_its_fit_waits_naming_the_fit(self):
        start = bake_of("k" * 64, self.tree)
        missing = []
        rows = bake.lock_rows([start, self.waiting_fit()], {}, {"k" * 64: {**self.row, "run": 9}}, missing)
        self.assertEqual([row["key"] for row in rows], ["k" * 64])
        self.assertEqual(len(missing), 1)
        self.assertIn("two.bundle", missing[0])
        self.assertIn("is not locked", missing[0])
        with self.assertRaisesRegex(bake.BakeMissing, "two.bundle"):
            bake.lock_rows([start, self.waiting_fit()], {}, {"k" * 64: {**self.row, "run": 9}})

    def test_a_waiting_fit_is_never_seeded(self):
        with self.assertRaisesRegex(bake.BakeMissing, "(?s)two.bundle.*is not locked"):
            bake.seed([self.waiting_fit()], self.cache, {"j" * 64: {**self.row, "output": "two.bundle", "key": "j" * 64}})

    def test_seeding_skips_levels_whose_fit_it_is_seeding_and_locks_the_rest(self):
        """A seed carries a re-keyed fit over; its levels' key names those bytes, so the CPU run makes them after."""
        levels = bake.Bake(output="two.levels.bundle", source=self.tree, holder="two", kind="levels", key=None,
                           suffix=bake.BUNDLE_SUFFIX, tree=self.root / "two.levels.bundle", stages={"fit": "f" * 64})
        with contextlib.redirect_stdout(io.StringIO()) as said:
            rows = bake.seed([bake_of("k" * 64, self.tree), levels], self.cache, {}, {"k" * 64: {**self.row, "run": 9}})
        self.assertEqual([row["key"] for row in rows], ["k" * 64])
        self.assertIn("skipped two.levels.bundle: its fit " + "f" * 64 + " is not locked", said.getvalue())

    def test_a_fits_start_takes_the_locked_bytes_over_a_runs(self):
        made = {"k" * 64: {**self.row, "sha256": "f" * 64}}
        self.assertEqual(bake.locked_starts({"k" * 64: self.row}, made), {"k" * 64: self.row["sha256"]})
        self.assertEqual(bake.locked_starts({}, made), {"k" * 64: "f" * 64})

    def test_a_fit_fetches_the_start_its_key_names_and_fails_without_it(self):
        start = bake_of("k" * 64, self.tree)
        fit = bake.Bake(output="two.bundle", source=self.tree, holder="two", kind="fit", key="f" * 64,
                        suffix=bake.BUNDLE_SUFFIX, tree=self.root / "two.bundle",
                        stages={"start": "k" * 64, "start_sha256": self.row["sha256"]}, start=start)
        bake.store(self.tree, self.row, bake.BUNDLE_SUFFIX, self.cache)
        path = produce.input_file(fit, self.cache, {"k" * 64: self.row})
        self.assertEqual(path.read_bytes(), self.tree.read_bytes())
        other = {"k" * 64: {**self.row, "sha256": "e" * 64}}
        for lock, cache in (({}, self.root / "empty"), (other, self.root / "empty")):
            with self.assertRaisesRegex(bake.BakeMissing, "two.bundle: its start k+ with sha256 .* is neither locked"):
                produce.input_file(fit, cache, lock)

    def fit_of_start_made_here(self, start_sha256):
        """A fit naming `start_sha256`, whose start this cache made (no lock row) with the bytes of the tree's file."""
        start = bake_of("k" * 64, self.tree)
        produce.record(start, self.tree, self.cache)
        return bake.Bake(output="two.bundle", source=self.tree, holder="two", kind="fit", key="f" * 64,
                         suffix=bake.BUNDLE_SUFFIX, tree=self.root / "two.bundle",
                         stages={"start": "k" * 64, "start_sha256": start_sha256}, start=start)

    def test_a_start_made_in_this_cache_with_the_named_sha_is_used_without_a_lock_row(self):
        fit = self.fit_of_start_made_here(self.row["sha256"])
        self.assertEqual(produce.input_file(fit, self.cache, {}).read_bytes(), self.tree.read_bytes())

    def test_a_start_made_in_this_cache_with_another_sha_is_refused(self):
        fit = self.fit_of_start_made_here("e" * 64)
        with self.assertRaisesRegex(bake.BakeMissing, "two.bundle: its start k+ with sha256 e+ is neither locked"):
            produce.input_file(fit, self.cache, {})

    def test_one_seed_from_a_run_locks_the_start_and_carries_the_fits_bytes(self):
        start = bake_of("k" * 64, self.tree)
        fit = bake.Bake(output="two.bundle", source=self.tree, holder="two", kind="fit", key="n" * 64,
                        suffix=bake.BUNDLE_SUFFIX, tree=self.root / "two.bundle", stages={"start": "k" * 64})
        old_fit = {**self.row, "output": "two.bundle", "key": "o" * 64, "run": 3}
        bake.store(self.tree, old_fit, bake.BUNDLE_SUFFIX, self.cache)
        rows = bake.seed([start, fit], self.cache, {"o" * 64: old_fit}, {"k" * 64: {**self.row, "run": 9}})
        self.assertEqual([(row["key"], row.get("seeded", False)) for row in rows],
                         [("k" * 64, False), ("n" * 64, True)])

    def test_seeding_fills_only_the_keys_the_lock_lacks(self):
        other = self.root / "two.bundle"
        other.write_bytes(b"LMSH other")
        found = [bake_of("k" * 64, self.tree), bake_of("n" * 64, other)]
        written = []
        with mock.patch.object(bake, "bakes", return_value=found), \
                mock.patch.object(bake, "read_lock", return_value={"k" * 64: {**self.row, "run": 5}}), \
                mock.patch.object(bake, "write_lock", side_effect=lambda rows, **kwargs: written.append(rows)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bake.main(["lock", "--seed", "--cache", str(self.cache)]), 0)
        rows = {row["key"]: row for row in written[0]}
        self.assertEqual(rows["k" * 64]["run"], 5)
        self.assertNotIn("seeded", rows["k" * 64])
        self.assertIs(rows["n" * 64]["seeded"], True)

    def seed_chain(self, lock):
        """`lock --seed` over a start, its fit and the fit's levels, each keyed once the one before is known."""
        names = ("one.bundle", "two.bundle", "three.bundle")

        def found(paths, starts=None):
            chain, before = [], None
            for kind, key, name in zip(("mesh", "fit", "levels"), ("k" * 64, "n" * 64, "m" * 64), names):
                known = before is None or before in starts
                chain.append(bake.Bake(output=name, source=self.tree, holder=name, kind=kind, key=key if known else None,
                                       suffix=bake.BUNDLE_SUFFIX, tree=self.root / name))
                before = key if known else None
            return chain

        written, errors = [], io.StringIO()
        with mock.patch.object(bake, "bakes", side_effect=found),                 mock.patch.object(bake, "read_lock", return_value=lock),                 mock.patch.object(bake, "write_lock", side_effect=lambda rows, **kwargs: written.append(rows)),                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            status = bake.main(["lock", "--seed", "--cache", str(self.cache)])
        return status, {row["key"]: row for rows in written for row in rows}, errors.getvalue()

    def test_one_seed_carries_a_rekeyed_start_its_fit_and_its_levels(self):
        stale = {}
        for old, name in zip(("o" * 64, "p" * 64, "q" * 64), ("one.bundle", "two.bundle", "three.bundle")):
            stale[old] = {**self.row, "output": name, "key": old}
            bake.store(self.tree, stale[old], bake.BUNDLE_SUFFIX, self.cache)
        status, rows, _ = self.seed_chain(stale)
        self.assertEqual(status, 0)
        self.assertEqual(sorted(rows), ["k" * 64, "m" * 64, "n" * 64])
        self.assertTrue(all(row["seeded"] for row in rows.values()))

    def test_a_seed_with_no_bytes_to_carry_names_the_bake_and_writes_nothing(self):
        status, rows, errors = self.seed_chain({})
        self.assertNotEqual(status, 0)
        self.assertEqual(rows, {})
        self.assertRegex(errors, "(?s)cannot seed.*three.bundle  key")

    def test_a_file_not_yet_published_comes_from_the_run_that_made_it(self):
        upload = self.root / "upload"
        (upload / "bakes-cpu" / "files").mkdir(parents=True)
        (upload / "bakes-cpu" / "keys").mkdir()
        (upload / "bakes-cpu" / "files" / f"{self.row['sha256']}.bundle").write_bytes(b"LMSH baked")
        (upload / "bakes-cpu" / "keys" / f"{self.row['key']}.json").write_text(
            json.dumps({**self.row, "suffix": bake.BUNDLE_SUFFIX}))
        gone = urllib.error.HTTPError("url", 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=gone), \
                mock.patch.object(bake, "run_files", return_value=upload) as run:
            paths = bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: {**self.row, "run": 12}}, self.cache)
        self.assertEqual(run.call_args.args[0], 12)
        self.assertEqual(next(iter(paths.values())).read_bytes(), b"LMSH baked")

    def test_a_runs_uploads_are_read_through_the_api_without_gh(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("files/a.bundle", b"mesh")
        listing = {"artifacts": [{"name": "bakes-cpu", "expired": False, "archive_download_url": "zip"},
                                 {"name": "other", "expired": False, "archive_download_url": "never"}]}
        replies = {"zip": archive.getvalue()}
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t"}), \
                mock.patch.object(bake, "github_get", side_effect=lambda url, token, **_: replies.get(url, json.dumps(listing).encode())) as get:
            bake.run_files(7, self.root / "run")
        self.assertEqual((self.root / "run" / "bakes-cpu" / "files" / "a.bundle").read_bytes(), b"mesh")
        self.assertNotIn("never", [call.args[0] for call in get.call_args_list])

    ARCHIVE = "https://api.github.com/repos/o/r/actions/artifacts/1/zip"

    @staticmethod
    def zipped():
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("files/a.bundle", b"mesh")
        return archive.getvalue()

    def read_archive(self, replies):
        """run_files over one listed artifact whose archive answers `replies` in turn (a status code
        or zipped()'s bytes); returns the archive's URL opens and the sleeps between them."""
        listing = json.dumps({"artifacts": [{"name": "bakes-cpu", "expired": False, "archive_download_url": self.ARCHIVE}]})
        pending = iter(replies)
        opens = []

        def urlopen(director, request, timeout):
            if request.full_url != self.ARCHIVE:
                return io.BytesIO(listing.encode())
            opens.append(request.full_url)
            reply = next(pending)
            if isinstance(reply, int):
                raise urllib.error.HTTPError(self.ARCHIVE, reply, "Not Found", {}, None)
            return io.BytesIO(reply)

        with mock.patch.dict("os.environ", {"GH_TOKEN": "t"}), \
                mock.patch("urllib.request.OpenerDirector.open", autospec=True, side_effect=urlopen), \
                mock.patch("time.sleep") as sleep:
            bake.run_files(7, self.root / "run")
        return opens, sleep.call_count

    def test_an_archive_that_404s_right_after_upload_is_fetched_once_it_is_ready(self):
        opens, sleeps = self.read_archive([HTTPStatus.NOT_FOUND, self.zipped()])
        self.assertEqual(len(opens), 2)
        self.assertEqual(sleeps, 1)
        self.assertEqual((self.root / "run" / "bakes-cpu" / "files" / "a.bundle").read_bytes(), b"mesh")

    def test_an_archive_that_keeps_404ing_fails_loudly_after_the_bounded_retries(self):
        with self.assertRaises(urllib.error.HTTPError) as failed:
            self.read_archive([HTTPStatus.NOT_FOUND] * http_get.GET_ATTEMPTS)
        self.assertEqual(failed.exception.code, HTTPStatus.NOT_FOUND)
        self.assertIn(f"failed after {http_get.GET_ATTEMPTS} attempts", "".join(failed.exception.__notes__))

    def test_a_404_elsewhere_is_not_retried(self):
        gone = urllib.error.HTTPError("url", HTTPStatus.NOT_FOUND, "Not Found", {}, None)
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t"}), \
                mock.patch("urllib.request.OpenerDirector.open", side_effect=gone) as opened, \
                mock.patch("time.sleep"), self.assertRaises(urllib.error.HTTPError):
            bake.run_status(7)
        self.assertEqual(opened.call_count, 1)

    def test_a_runs_status_is_read_through_the_api(self):
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t"}), \
                mock.patch.object(bake, "github_get", return_value=json.dumps({"status": "queued"}).encode()) as get:
            self.assertEqual(bake.run_status(7), "queued")
        self.assertEqual(get.call_args.args, (f"{bake.API_URL}/actions/runs/7", "t"))

    def test_each_unfinished_run_is_named_and_a_finished_one_is_not(self):
        statuses = {41: "completed", 42: "in_progress", 43: "waiting"}
        with mock.patch.object(bake, "run_status", side_effect=statuses.get):
            with self.assertRaises(bake.BakeMissing) as refused:
                bake.refuse_unfinished([41, 42, 43])
            bake.refuse_unfinished([41])
        self.assertIn("run 42 is in_progress", str(refused.exception))
        self.assertIn("run 43 is waiting", str(refused.exception))
        self.assertNotIn("run 41", str(refused.exception))

    def test_the_run_a_ci_job_runs_in_locks_its_own_bakes_while_it_goes(self):
        # The Bakes CPU job locks from its own run on the runner, never pushing that lock.
        with mock.patch.dict("os.environ", {"GITHUB_RUN_ID": "42"}), \
                mock.patch.object(bake, "run_status", return_value="in_progress") as status:
            bake.refuse_unfinished([42])
            with self.assertRaisesRegex(bake.BakeMissing, "run 43 is in_progress"):
                bake.refuse_unfinished([42, 43])
        self.assertEqual([call.args for call in status.call_args_list], [(43,)])

    def test_a_status_read_without_a_token_fails_naming_the_run(self):
        with mock.patch.object(bake, "github_token", return_value=None), \
                self.assertRaisesRegex(bake.BakeMissing, "run 7"):
            bake.run_status(7)

    def test_a_refused_rename_onto_the_same_bytes_is_done_and_leaves_no_scratch(self):
        target = self.cache / "a.bundle"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"same")
        with mock.patch("os.replace", side_effect=PermissionError("held")):
            self.assertEqual(bake.place(b"same", target), target)
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), ["a.bundle"])

    def test_a_refused_rename_onto_other_bytes_retries_then_fails_naming_it(self):
        target = self.cache / "a.bundle"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"other")
        with mock.patch("os.replace", side_effect=PermissionError("held")) as rename, \
                mock.patch("time.sleep"), self.assertRaisesRegex(bake.BakeMissing, "a.bundle: another process holds it"):
            bake.place(b"new", target)
        self.assertEqual(rename.call_count, bake.PLACE_ATTEMPTS)
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), ["a.bundle"])

    def test_a_process_can_have_a_cache_of_its_own(self):
        with mock.patch.dict("os.environ", {bake.CACHE_VARIABLE: str(self.cache)}):
            self.assertEqual(bake.default_cache(), self.cache)

    def test_a_rekeyed_output_keeps_the_bytes_its_stale_row_locked_and_the_run_that_made_them(self):
        refit = b"LMSH refit"
        stale = {**self.row, "key": "o" * 64, "sha256": hashlib.sha256(refit).hexdigest(), "size": len(refit), "run": 5}
        bake.place(refit, bake.cached(stale, bake.BUNDLE_SUFFIX, self.cache))
        found = [bake_of("k" * 64, self.tree)]
        written = []
        with mock.patch.object(bake, "bakes", return_value=found), \
                mock.patch.object(bake, "read_lock", return_value={"o" * 64: stale}), \
                mock.patch.object(bake, "write_lock", side_effect=lambda rows, **kwargs: written.append(rows)), \
                mock.patch("urllib.request.urlopen") as network, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bake.main(["lock", "--seed", "--cache", str(self.cache)]), 0)
        network.assert_not_called()
        self.assertEqual(written[0], [{"output": "one.bundle", "source": "a.scene.toml", "key": "k" * 64,
                                       "sha256": stale["sha256"], "size": len(refit), "run": 5, "seeded": True}])

    def test_a_seeded_row_is_missing_so_a_run_makes_its_key_again(self):
        found = [bake_of("k" * 64, self.tree), bake_of("j" * 64, self.root / "two.bundle")]
        lock = {"k" * 64: {**self.row, "seeded": True}, "j" * 64: {**self.row, "key": "j" * 64, "run": 4}}
        with mock.patch.object(bake, "bakes", return_value=found), \
                mock.patch.object(bake, "read_lock", return_value=lock), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bake.main(["list", "--missing"]), 0)
        self.assertEqual([line.split("\t")[2] for line in out.getvalue().splitlines()], ["k" * 64])

    def test_check_says_which_rows_are_seeded(self):
        found = [bake_of("k" * 64, self.tree)]
        with mock.patch.object(bake, "bakes", return_value=found), \
                mock.patch.object(bake, "read_lock", return_value={"k" * 64: {**self.row, "seeded": True}}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bake.main(["check"]), 0)
        self.assertIn("1 of 1 rows are seeded", out.getvalue())
        self.assertIn("one.bundle", out.getvalue())

    def test_check_names_a_missing_key_and_an_unneeded_one(self):
        problems = bake.check([bake_of("n" * 64, self.tree)], {"k" * 64: self.row})
        self.assertEqual(len(problems), 2)
        self.assertIn("n" * 64, problems[0])
        self.assertIn("nothing needs it", problems[1])

    def test_a_path_that_is_not_there_is_said_in_one_line(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as said:
            self.assertEqual(bake.main(["check", str(self.root / "absent")]), 1)
        self.assertIn("no such file or folder", said.getvalue())

    def test_a_branch_push_names_the_run_to_request_and_a_bake_run_names_itself(self):
        found = [bake_of("n" * 64, self.tree)]
        cases = {
            "push to a branch": ({"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/feature/x",
                                  "GITHUB_REF_NAME": "feature/x"}, "gh workflow run bakes.yml --ref feature/x"),
            "requested on a branch": ({"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/feature/x",
                                       "GITHUB_REF_NAME": "feature/x"}, "bake.py lock --from-run 7, then commit"),
            "push to main": ({"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main",
                              "GITHUB_REF_NAME": "main"}, "bake.py lock --from-run 7, then commit"),
        }
        for case, (env, says) in cases.items():
            with self.subTest(case), \
                    mock.patch.dict("os.environ", {"GITHUB_RUN_ID": "7", **env}), \
                    mock.patch.object(bake, "bakes", return_value=found), \
                    mock.patch.object(bake, "read_lock", return_value={}), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(bake.main(["check"]), 1)
                self.assertIn(says, err.getvalue())

    def test_a_cached_file_with_the_locked_bytes_is_used_without_the_network(self):
        bake.store(self.tree, self.row, bake.BUNDLE_SUFFIX, self.cache)
        with mock.patch("urllib.request.urlopen") as network:
            paths = bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache)
        network.assert_not_called()
        self.assertEqual(next(iter(paths.values())).read_bytes(), b"LMSH baked")

    def test_a_download_is_checked_against_the_lock(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"LMSH other"
        with mock.patch("urllib.request.urlopen", return_value=response), \
                self.assertRaisesRegex(bake.BakeMissing, "does not have the SHA-256"):
            bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache)
        self.assertEqual(list(self.cache.glob("*")), [])

    def test_a_good_download_lands_in_the_cache(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"LMSH baked"
        with mock.patch("urllib.request.urlopen", return_value=response):
            paths = bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache)
        self.assertEqual(next(iter(paths.values())), self.cache / f"{self.row['sha256']}.bundle")

    def test_every_missing_bake_is_named_with_its_key_source_and_way_out(self):
        gone = urllib.error.HTTPError("url", 404, "Not Found", {}, None)
        found = [bake_of("k" * 64, self.tree), bake_of("n" * 64, self.tree, "fit")]
        with mock.patch("urllib.request.urlopen", side_effect=gone), \
                self.assertRaises(bake.BakeMissing) as raised:
            bake.fetch_all(found, {"k" * 64: self.row}, self.cache)
        message = str(raised.exception)
        self.assertIn("2 bakes are not available", message)
        self.assertIn("k" * 64, message)
        self.assertIn("not on the release", message)
        self.assertIn("n" * 64, message)
        self.assertIn("CUDA GPU", message)

    def test_offline_never_downloads(self):
        with mock.patch("urllib.request.urlopen") as network, self.assertRaisesRegex(bake.BakeMissing, "offline"):
            bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache, offline=True)
        network.assert_not_called()

    def test_bakes_that_only_lack_lock_rows_are_unlocked_and_any_other_miss_is_not(self):
        unlocked = [bake_of("n" * 64, self.tree)]
        with self.assertRaises(bake.BakeUnlocked):
            bake.fetch_all(unlocked, {"k" * 64: self.row}, self.cache, offline=True)
        with self.assertRaises(bake.BakeMissing) as raised:
            bake.fetch_all(unlocked + [bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache, offline=True)
        self.assertNotIsInstance(raised.exception, bake.BakeUnlocked)

    def test_a_cached_file_with_other_bytes_is_not_used(self):
        self.cache.mkdir()
        (self.cache / f"{self.row['sha256']}.bundle").write_bytes(b"stale")
        with self.assertRaisesRegex(bake.BakeMissing, "offline"):
            bake.fetch_all([bake_of("k" * 64, self.tree)], {"k" * 64: self.row}, self.cache, offline=True)

    def test_publish_runs_only_on_main_in_ci(self):
        with mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "", "GITHUB_REF": "refs/heads/main"}), \
                self.assertRaisesRegex(bake.BakeMissing, "only in the Bakes workflow on main"):
            bake.publish([], {}, self.cache)


class RequirementTests(unittest.TestCase):
    def pins(self, stage):
        return {line.split("==")[0] for _, line in bake.requirement_pins(stage)}

    def test_the_gpu_packages_key_the_fit_alone(self):
        self.assertTrue({"torch", "nvdiffrast"} <= self.pins("fit"))
        self.assertFalse({"torch", "nvdiffrast"} & (self.pins("mesh") | self.pins("reference")))

    def test_the_requirements_beside_a_stage_file_key_it(self):
        self.assertTrue({"numpy", "mitsuba", "pillow"} <= self.pins("mesh"))

    def test_an_untracked_requirements_file_keys_nothing(self):
        (bake.TOOLS / "results").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=bake.TOOLS / "results") as directory:
            copy = pathlib.Path(directory) / "requirements.txt"
            copy.write_text("numpy==0.0.1\n")
            pins = bake.pinned_requirements(bake.stage_files("mesh"))
        self.assertTrue(pins)
        self.assertNotIn(bake.relative(copy), {path for path, _ in pins})

    def test_a_package_that_differs_from_its_pin_refuses_to_bake(self):
        with mock.patch("importlib.metadata.version", return_value="0.0.1"), \
                self.assertRaisesRegex(produce.EnvironmentMismatch, "numpy: .* pins 2.*has 0.0.1"):
            produce.check_environment(("mesh",))

    def test_a_submodule_the_index_lacks_fails(self):
        bake.submodules.cache_clear()
        try:
            with mock.patch.object(bake, "git_lines", return_value=[]), \
                    self.assertRaisesRegex(bake.SettingsError, "checkout is incomplete: .gitmodules names .*"
                                                                "meshoptimizer.*the index has no gitlink"):
                bake.submodules()
        finally:
            bake.submodules.cache_clear()


class ProduceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.cache = self.root / "cache"
        (self.root / "tree").mkdir()
        write_import(self.root / "tree")
        self.found = bake.bakes([self.root / "tree"])

    def tearDown(self):
        self.directory.cleanup()

    def produce(self):
        with mock.patch.object(produce, "check_environment"):
            return produce.produce(self.found[0], self.cache)

    def test_a_mesh_is_made_into_the_cache_and_indexed_by_its_key(self):
        row = self.produce()
        self.assertEqual(produce.made(self.found[0].key, self.cache), row)
        self.assertEqual(bake.file_sha256(bake.cached(row, bake.BUNDLE_SUFFIX, self.cache)), row["sha256"])
        self.assertFalse(list((self.root / "tree").glob("*.bundle")), "the tree is never written")
        self.assertEqual(row["host"], f"{platform.system()} {platform.machine()}")
        self.assertEqual(bake.lock_rows(self.found, {}, {row["key"]: {**row, "run": 3}})[0]["host"], row["host"])

    def test_a_locally_made_bake_cannot_be_locked(self):
        self.produce()
        with self.assertRaisesRegex(bake.BakeMissing, "no CI run has made this key"):
            bake.lock_rows(self.found, {})

    def test_a_runs_uploads_lock_with_the_run_and_are_checked(self):
        row = self.produce()
        out = self.root / "upload"
        produce.export(row, self.cache, out)
        made = produce.import_run(out, 41, self.root / "other")
        self.assertEqual(bake.lock_rows(self.found, {}, made)[0]["run"], 41)
        (out / "files" / f"{row['sha256']}.bundle").write_bytes(b"other")
        with self.assertRaisesRegex(bake.BakeMissing, "run 41"):
            produce.import_run(out, 41, self.root / "third")

    def test_two_runs_lock_together(self):
        """A Bakes run's meshes and a Bakes GPU run's fits: neither run alone has every key, both together do."""
        row = self.produce()
        uploads = {41: self.root / "run41", 42: self.root / "run42"}
        produce.export(row, self.cache, uploads[41])
        other = {**row, "key": "k" * 64}
        produce.export(row, self.cache, uploads[42])
        (uploads[42] / produce.KEY_INDEX / f"{row['key']}.json").unlink()
        (uploads[42] / produce.KEY_INDEX / f"{other['key']}.json").write_text(json.dumps(other), encoding="utf-8")
        found = [self.found[0], bake_of(other["key"], self.root / "tree")]
        with mock.patch.object(bake, "run_files", side_effect=lambda run, folder: uploads[run]):
            for alone in (41, 42):
                with self.assertRaisesRegex(bake.BakeMissing, "no CI run has made this key"):
                    bake.lock_rows(found, {}, bake.runs_made([alone], self.root / f"c{alone}"))
            rows = bake.lock_rows(found, {}, bake.runs_made([41, 42], self.root / "both"))
        self.assertEqual([row["run"] for row in rows], [41, 42])

    def test_a_key_two_attempts_of_one_run_made_differently_locks_with_the_later_attempts_bytes(self):
        row = self.produce()
        upload = self.root / "run41"
        later = {**row, "sha256": hashlib.sha256(b"later").hexdigest()}
        for attempt, made in ((10, later), (2, row)):
            produce.export(row, self.cache, upload / f"bakes-cpu-{attempt}")
            if made is later:
                artifact = upload / f"bakes-cpu-{attempt}"
                (artifact / "files" / f"{later['sha256']}.bundle").write_bytes(b"later")
                (artifact / produce.KEY_INDEX / f"{row['key']}.json").write_text(json.dumps(later), encoding="utf-8")
        with mock.patch.object(bake, "run_files", side_effect=lambda run, folder: upload):
            made = bake.runs_made([41], self.root / "attempts")
        self.assertEqual(made[row["key"]]["sha256"], later["sha256"])

    def test_two_runs_that_made_one_key_differently_fail_naming_both(self):
        row = self.produce()
        uploads = {41: self.root / "run41", 42: self.root / "run42", 43: self.root / "run43"}
        for upload in uploads.values():
            produce.export(row, self.cache, upload)
        other = {**row, "sha256": hashlib.sha256(b"other").hexdigest()}
        (uploads[42] / "files" / f"{other['sha256']}.bundle").write_bytes(b"other")
        (uploads[42] / produce.KEY_INDEX / f"{row['key']}.json").write_text(json.dumps(other), encoding="utf-8")
        with mock.patch.object(bake, "run_files", side_effect=lambda run, folder: uploads[run]):
            with self.assertRaises(bake.BakeMissing) as failed:
                bake.runs_made([41, 42], self.root / "differ")
            same = bake.runs_made([41, 43], self.root / "same")
        for named in (row["key"], "run 41", "run 42", row["sha256"], other["sha256"]):
            self.assertIn(named, str(failed.exception))
        self.assertEqual(same[row["key"]]["run"], 41)

    def test_a_keyed_folder_is_made_once_and_a_cut_make_leaves_nothing_done(self):
        folder = self.cache / produce.REFERENCES / ("k" * 64)
        made = []

        def make(partial):
            made.append(partial)
            (partial / "frame.png").write_bytes(b"frame")

        def cut(partial):
            (partial / "half.png").write_bytes(b"half")
            raise RuntimeError("cut")

        with self.assertRaisesRegex(RuntimeError, "cut"):
            produce.keyed_folder(folder, cut)
        self.assertFalse(folder.exists(), "a cut make is never taken for done")
        self.assertEqual(produce.keyed_folder(folder, make), folder)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), [produce.DONE, "frame.png"])
        self.assertEqual(produce.keyed_folder(folder, make), folder)
        self.assertEqual(len(made), 1, "a done folder is not made again")
        self.assertFalse(made[0].exists(), "the partial folder was renamed into place")

    def test_a_run_made_again_renders_each_reference_set_once_and_logs_which(self):
        renders, told = [], []

        def prepare(inputs, partial, store=None, progress=None, *, hidden_cards=None):
            renders.append(inputs)
            progress()  # one traced pose, with or without a pose store
            (partial / "frame.png").write_bytes(b"frame")

        def read(fresh=None):
            produce.reference_set("k" * 64, "job", None, self.cache, fresh)

        with mock.patch("r3d.reference_set.reference_inputs", side_effect=lambda job, scene: job), \
             mock.patch("r3d.reference_set.prepare_references", side_effect=prepare), \
             mock.patch.object(produce, "trace_machine", return_value=["cuda_ad_rgb", "GPU", "1.0"]), \
             mock.patch("process_tree.progressed", side_effect=lambda: told.append(1)), \
             contextlib.redirect_stdout(io.StringIO()) as printed:
            read()
            read()
            shared = produce.reference_folder(self.cache, "k" * 64) / produce.DONE
            made_at = shared.stat().st_mtime_ns
            read(self.root / "again")
            read(self.root / "again")
        self.assertEqual(len(renders), 2, "a set is rendered when missing, and once more in a run made again")
        self.assertEqual(len(told), 2, "each traced pose of a set without a pose store tells the stage's guard")
        self.assertEqual(shared.stat().st_mtime_ns, made_at, "a run made again leaves the shared set alone")
        self.assertTrue((self.root / "again" / ("k" * 64) / produce.DONE).is_file())
        self.assertEqual(printed.getvalue().splitlines(),
                         [f"reference {'k' * 64}: {how}" for how in ("rendered", "reused", "rendered", "reused")])

    def test_reference_sets_unread_for_the_keep_days_are_pruned_and_a_read_keeps_one(self):
        references = self.cache / produce.REFERENCES
        now = time.time()
        stale = now - (produce.REFERENCE_KEEP_DAYS + 1) * produce.DAY_S
        recent = now - (produce.REFERENCE_KEEP_DAYS - 1) * produce.DAY_S
        for name, age in {"old": stale, "old" + produce.PRUNED: stale, "read": stale, "new": recent,
                          "cut.partial": stale}.items():
            (references / name).mkdir(parents=True)
            os.utime(references / name, (age, age))
        produce.read_references(references / "read")
        produce.read_references(references / "absent")
        poses = self.cache / produce.REFERENCE_POSES
        for name, age in {"stale-pose": stale, "recent-pose": recent}.items():
            (poses / name).mkdir(parents=True)
            os.utime(poses / name, (age, age))
        produce.prune_references(self.cache, now)
        self.assertEqual(sorted(path.name for path in references.iterdir()), ["new", "read"])
        self.assertEqual([path.name for path in poses.iterdir()], ["recent-pose"], "a traced pose ages like a set")

    def test_publish_takes_a_rows_file_from_its_run(self):
        row = self.produce()
        out = self.root / "upload"
        produce.export(row, self.cache, out)
        lock = {row["key"]: {**row, "run": 41}}
        uploads = []

        def gh(args, **_):
            if args[:3] == ["gh", "release", "upload"]:
                uploads.append(pathlib.Path(args[-1]).read_bytes())
            return mock.Mock(returncode=0)

        with mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main"}), \
                mock.patch.object(bake, "release_assets", return_value=set()), \
                mock.patch.object(bake, "run_files", side_effect=lambda run, folder: out), \
                mock.patch("subprocess.run", side_effect=gh):
            bake.publish(self.found, lock, self.root / "empty")
        self.assertEqual([hashlib.sha256(data).hexdigest() for data in uploads], [row["sha256"]])


class BlendTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        (self.root / "rig.blend").write_bytes(b"BLENDER-v502 one")
        self.write('clips = ["walk", "run"]\n')

    def tearDown(self):
        self.directory.cleanup()

    def write(self, clips):
        (self.root / "rig.import.toml").write_text(
            f'[source]\npath = "rig.blend"\ncredit = "c"\n{clips}[output]\nname = "rig"\n')

    def found(self):
        return {found.kind: found for found in bake.bakes([self.root / "rig.import.toml"])}

    def test_the_export_comes_before_the_mesh_that_reads_it(self):
        self.assertEqual([found.kind for found in bake.bakes([self.root / "rig.import.toml"])], ["blend", "mesh"])
        self.assertEqual(self.found()["blend"].output, "rig.glb")

    def test_the_blend_its_clips_and_the_exporter_key_the_export_and_the_mesh(self):
        before = self.found()
        self.write('clips = ["walk"]\n')
        clips = self.found()
        (self.root / "rig.blend").write_bytes(b"BLENDER-v502 two")
        blend = self.found()
        for kind in ("blend", "mesh"):
            self.assertEqual(len({before[kind].key, clips[kind].key, blend[kind].key}), 3, kind)

    def test_clips_belong_to_a_blend_source(self):
        (self.root / "m.glb").write_bytes(b"glTF")
        (self.root / "rig.import.toml").write_text(
            '[source]\npath = "m.glb"\ncredit = "c"\nclips = ["walk"]\n[output]\nname = "m"\n')
        with self.assertRaisesRegex(bake.SettingsError, "source.clips"):
            bake.bakes([self.root / "rig.import.toml"])

    def test_the_importer_refuses_a_blend_it_was_not_handed_an_export_of(self):
        from r3d.import_settings import load_import_settings
        from r3d.mesh_import import load_source

        with self.assertRaisesRegex(bake.SettingsError, "exported by .*bake.py"):
            load_source(load_import_settings(self.root / "rig.import.toml"))

    def test_the_export_runs_blender_with_the_clips_and_records_its_bytes(self):
        export = self.found()["blend"]

        def blender(command, **_):
            pathlib.Path(command[command.index("--") + 2]).write_bytes(b"glTF export")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("subprocess.run", side_effect=blender) as run:
            row = produce.produce(export, self.root / "cache", blender="blender")
        command = run.call_args.args[0]
        self.assertEqual(command[:5], ["blender", "--background", "--factory-startup", "--python",
                                       str(bake.TOOLS / bake.BLEND_EXPORT)])
        self.assertEqual(command[-2:], ["--clips", "walk,run"])
        self.assertEqual(row["sha256"], hashlib.sha256(b"glTF export").hexdigest())

    def test_a_failed_export_fails_with_blenders_output(self):
        export = self.found()["blend"]
        failed = mock.Mock(returncode=1, stdout="", stderr="needs Blender 5.2.2, this is 4.2.0")
        with mock.patch("subprocess.run", return_value=failed), \
                self.assertRaisesRegex(bake.BakeMissing, "needs Blender 5.2.2"):
            produce.produce(export, self.root / "cache", blender="blender")


def filled_cache(directory, test):
    """The tree's packed bakes and exports in `directory`, with an in-memory lock fixture for sound
    rows CI has not locked yet. The tracked lock is never written."""
    every = bake.bakes([build_pack.DEFAULT_SEARCH])
    found = [item for item in every if item.packed]
    lock = bake.read_lock()
    for item in found:
        if item.kind == "sound" and item.key not in lock:
            lock[item.key] = produce.made(item.key, bake.default_cache()) or produce.produce(item, bake.default_cache())
    replacement = mock.patch.object(bake, "read_lock", return_value=lock)
    replacement.start()
    test.addCleanup(replacement.stop)
    for path in bake.fetch_all(found + [item for item in every if item.kind == "blend"], lock,
                               bake.default_cache()).values():
        shutil.copyfile(path, pathlib.Path(directory) / path.name)
    return found, lock


def first_mesh(found):
    """The first packed mesh bundle: a pack also holds bakes of other kinds, such as a scene's probe grid."""
    return next(item for item in found if item.output.endswith(bake.BUNDLE_SUFFIX))


@bake.batch
def current_lock(path):
    """Writes the lock the tree's own keys need to `path`, every row with a placeholder digest: what the
    key tests read instead of the repo's lock, which a re-keying change leaves stale until it is re-locked."""
    # A bake keys only once the bakes it follows are locked: placeholder rows, one pass per link of the chain.
    starts = {}
    while True:
        found = bake.bakes([build_pack.DEFAULT_SEARCH], starts)
        keyed = {item.key: "0" * 64 for item in found if item.key}
        if keyed.keys() <= starts.keys():
            break
        starts.update(keyed)
    made = {item.key: {"output": item.output, "source": bake.relative(item.source), "key": item.key,
                       "sha256": "0" * 64, "size": 0, "run": 1} for item in found}
    bake.write_lock(bake.lock_rows(found, {}, made), path)


class StdlibKeysTests(unittest.TestCase):
    def test_list_and_check_need_no_numpy_or_path_poses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            blocker = root / "numpy"
            blocker.mkdir()
            (blocker / "__init__.py").write_text('raise ImportError("numpy blocked for key test")\n')
            missing = root / "missing.lock"
            missing.write_text("")
            current = root / "current.lock"
            current_lock(current)
            environment = {**os.environ, "PYTHONPATH": str(root)}
            for lock in (current, missing):
                for command in ("list", "check"):
                    with self.subTest(lock=lock.name, command=command):
                        script = (
                            "import pathlib, sys; "
                            "sys.path.insert(0, sys.argv[1]); "
                            "from bake import bake; "
                            "bake.LOCK = pathlib.Path(sys.argv[2]); "
                            "bake.read_lock.__defaults__ = (bake.LOCK,); "
                            "raise SystemExit(bake.main([sys.argv[3]]))"
                        )
                        result = subprocess.run([sys.executable, "-c", script, str(TOOLS), str(lock), command],
                                                env=environment, capture_output=True, text=True)
                        output = result.stdout + result.stderr
                        self.assertNotIn("numpy blocked", output)
                        self.assertNotIn("Traceback", output)
                        if command == "list":
                            self.assertEqual(result.returncode, 0, output)
                        else:
                            self.assertIn(result.returncode, (0, 1), output)
                            self.assertNotIn("  poses ", output)

    def test_list_lock_hit_imports_neither_poses_nor_track_host(self):
        script = (
            "import pathlib, sys; sys.path.insert(0, sys.argv[1]); "
            "sys.modules['r3d.poses'] = None; sys.modules['anim.track_host'] = None; "
            "from bake import bake; "
            "bake.LOCK = pathlib.Path(sys.argv[2]); "
            "bake.read_lock.__defaults__ = (bake.LOCK,); "
            "raise SystemExit(bake.main(['list']))"
        )
        with tempfile.TemporaryDirectory() as directory:
            lock = pathlib.Path(directory) / "current.lock"
            current_lock(lock)
            result = subprocess.run([sys.executable, "-c", script, str(TOOLS), str(lock)],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class TreeTests(unittest.TestCase):
    def test_packs_build_offline_from_a_filled_cache_as_they_do_online(self):
        with tempfile.TemporaryDirectory() as directory:
            filled_cache(directory, self)
            with mock.patch("urllib.request.urlopen") as network:
                offline = build_pack.pack_bytes([build_pack.DEFAULT_SEARCH], cache=pathlib.Path(directory), offline=True)
            network.assert_not_called()
        self.assertEqual(offline, build_pack.pack_bytes([build_pack.DEFAULT_SEARCH]))

    def test_a_mesh_no_bake_keys_fails_instead_of_taking_another_file(self):
        with tempfile.TemporaryDirectory() as directory:
            found, lock = filled_cache(directory, self)
            dropped = first_mesh(found)
            with mock.patch.object(bake, "bakes_in", return_value=[item for item in found if item is not dropped]), \
                    self.assertRaisesRegex(bake.BakeMissing, "no bake keys these meshes") as raised:
                build_pack.pack_bytes([build_pack.DEFAULT_SEARCH], cache=pathlib.Path(directory), offline=True)
        self.assertIn(dropped.output.removesuffix(bake.BUNDLE_SUFFIX), str(raised.exception))

    def test_a_mesh_outside_the_repository_is_its_own_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            found, lock = filled_cache(root, self)
            some_mesh = bake.cached(lock[first_mesh(found).key], bake.BUNDLE_SUFFIX, root).read_bytes()
            (root / "tree").mkdir()
            imported = write_import(root / "tree")
            for entries in build_pack.pack_files([imported]).values():
                for mesh in entries.values():
                    mesh.write_bytes(some_mesh)
            with mock.patch("urllib.request.urlopen") as network:
                packs = build_pack.pack_bytes([imported], cache=root / "empty", offline=True)
            network.assert_not_called()
        self.assertEqual(list(packs), [imported.name.removesuffix(build_pack.IMPORT)])

    def test_a_replaced_mesh_is_never_fetched(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = pathlib.Path(directory)
            found, lock = filled_cache(cache, self)
            scratch = first_mesh(found)
            mesh = cache / "scratch.bundle"
            mesh.write_bytes(bake.cached(lock[scratch.key], bake.BUNDLE_SUFFIX, cache).read_bytes())
            name = scratch.output.removesuffix(bake.BUNDLE_SUFFIX)
            rows = {key: row for key, row in lock.items() if key != scratch.key}
            with mock.patch.object(bake, "read_lock", side_effect=lambda **kw: (rows, {}) if kw.get("table", "bake") is None else rows), \
                    mock.patch("urllib.request.urlopen") as network:
                packs = build_pack.pack_bytes([build_pack.DEFAULT_SEARCH], [f"{name}={mesh}"], cache=cache, offline=True)
            network.assert_not_called()
        self.assertEqual(packs, build_pack.pack_bytes([build_pack.DEFAULT_SEARCH]))

    def test_every_key_is_unique(self):
        keys = [found.key for found in bake.bakes([build_pack.DEFAULT_SEARCH]) if found.key is not None]
        self.assertEqual(len(keys), len(set(keys)))

    def test_a_cold_build_fails_naming_each_bake(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()) as err:
            code = build_pack.main(["-o", directory, "--bake-cache", str(pathlib.Path(directory) / "cache"),
                                    "--offline"])
        self.assertEqual(code, 2)
        for found in bake.bakes([build_pack.DEFAULT_SEARCH]):
            if found.packed:  # a pack holds no export and no fit's start
                self.assertIn(found.output, err.getvalue())


class SkipUnlockedTests(unittest.TestCase):
    """build_pack.py --skip-unlocked: what test/run_tests.sh builds on a branch waiting on the lock."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.cache, self.out, self.listed = self.root / "cache", self.root / "packs", self.root / "unlocked.txt"
        self.cache.mkdir()
        self.found, self.lock = filled_cache(self.cache, self)
        self.packs = build_pack.pack_files([build_pack.DEFAULT_SEARCH])
        self.waiting = self.found[0]
        entry = self.waiting.output.removesuffix(self.waiting.suffix)
        self.holder = next(name for name, entries in self.packs.items() if entry in entries)

    def build(self, rows, *flags):
        args = ["-o", str(self.out), "--bake-cache", str(self.cache), "--offline", *flags]
        with mock.patch.object(bake, "read_lock", side_effect=lambda **kw: (rows, {}) if kw.get("table", "bake") is None else rows), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            return build_pack.main(args), err.getvalue()

    def written(self):
        return sorted(path.name.removesuffix(build_pack.PACK_SUFFIX) for path in self.out.glob("*" + build_pack.PACK_SUFFIX))

    def test_a_tree_with_every_row_writes_every_pack_and_names_none(self):
        code, err = self.build(self.lock, "--skip-unlocked", str(self.listed))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.written(), sorted(self.packs))
        self.assertEqual(self.listed.read_text(), "")

    def test_a_pack_whose_bake_lacks_its_lock_row_is_left_out_and_named(self):
        rows = {key: row for key, row in self.lock.items() if key != self.waiting.key}
        code, err = self.build(rows, "--skip-unlocked", str(self.listed))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.written(), sorted(name for name in self.packs if name != self.holder))
        self.assertEqual(self.listed.read_text(), f"{self.holder}\n")

    def test_without_the_flag_a_missing_lock_row_still_fails(self):
        rows = {key: row for key, row in self.lock.items() if key != self.waiting.key}
        code, err = self.build(rows)
        self.assertEqual(code, 2)
        self.assertIn(self.waiting.output, err)
        self.assertIn("has no row for this key", err)

    def test_a_locked_bake_the_cache_cannot_give_still_fails_with_the_flag(self):
        bake.cached(self.lock[self.waiting.key], self.waiting.suffix, self.cache).unlink()
        code, err = self.build(self.lock, "--skip-unlocked", str(self.listed))
        self.assertEqual(code, 2)
        self.assertIn(self.waiting.output, err)
        self.assertIn("offline", err)
        self.assertFalse(self.listed.exists())

    def test_one_pack_waiting_and_another_broken_still_fails_naming_the_broken_one(self):
        broken = next(found for found in self.found
                      if found.packed and found.output.removesuffix(found.suffix) not in self.packs[self.holder])
        bake.cached(self.lock[broken.key], broken.suffix, self.cache).unlink()
        rows = {key: row for key, row in self.lock.items() if key != self.waiting.key}
        code, err = self.build(rows, "--skip-unlocked", str(self.listed))
        self.assertEqual(code, 2)
        self.assertIn(broken.output, err)
        self.assertNotIn(self.waiting.output, err)
        self.assertFalse(self.listed.exists())


if __name__ == "__main__":
    unittest.main()

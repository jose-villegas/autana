"""Small source and map fixtures for the internal-memory gate."""
import sys
import contextlib
import io
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))
import memory_map as memory
import compile_db
import espressif
from doc_tables import markdown
import iram_what_if as probe
import json
import subprocess
import os
import copy
import shutil

RUNTIME_HEAP_FIXTURE = Path(__file__).parent / 'fixtures/runtime-heap.txt'


def patch_runtime_heap(test):
    """read_runtime_heap answers the fixture capture for the rest of `test`."""
    test.enterContext(patch.object(memory, 'read_runtime_heap',
                                   return_value=memory.parse_runtime_heap(RUNTIME_HEAP_FIXTURE.read_text())))


class MemoryMapTests(unittest.TestCase):
    def setUp(self):
        patch_runtime_heap(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "launcher/main").mkdir(parents=True)
        (self.root / "launcher/CMakeLists.txt").write_text('set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/packages")\n')

    def source(self, text, name="launcher/main/foo.c"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return memory.sites(self.root)

    def check(self, placements, inputs, config=None, active=None, variant="release", inlines=()):
        config = config or {}
        for site in placements:
            if site.path.endswith(".lf") and isinstance(site.entries, bool):
                site.entries = memory.fragment_entries(site, self.root, config)
        return memory.check(placements, inputs, variant, memory.components(self.root), active or (lambda site: True), inlines=inlines)

    def test_missing_comment(self):
        with self.assertRaisesRegex(ValueError, "reason"):
            self.source("static void IRAM_ATTR foo(void) {}")

    def test_missing_budget(self):
        with self.assertRaisesRegex(ValueError, "budget"):
            self.source("/* Cache-off caller. */\nstatic void IRAM_ATTR foo(void) {}")

    def test_attribute_alias(self):
        found = self.source("#define HOT_CODE IRAM_ATTR\n/* Cache-off caller. IRAM budget: 4 B */\nstatic void HOT_CODE foo(void) {}")
        self.assertEqual(found[0].entries, [("foo", "foo")])

    def test_attribute_alias_define_site(self):
        sites = self.source("/* Cache latency. IRAM budget: release 8 B, dev 12 B, diag 12 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE bar(void) {}")
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].line, 2)
        self.assertEqual(sites[0].entries, [("foo", "foo"), ("foo", "bar")])
        build = dict(build=self.root, owned=memory.components(self.root), config={})
        for alive, expected in (({(self.root / "launcher/main/foo.c", 3)}, True), (set(), False)):
            with patch.object(memory, "preprocessed_lines", return_value=alive):
                placements, active = memory.build_sites(self.root, build)
                self.assertEqual(active(placements[0]), expected)
                self.assertEqual([entry[1] for entry in placements[0].required], ["foo"] if expected else [])
        for variant, size in (("release", 4), ("dev", 6), ("diag", 6)):
            self.assertEqual(self.check(sites, [memory.Input("libmain.a", "foo.c.obj", name, size)
                                              for name in ("foo", "bar")], variant=variant)[0][1], size * 2)

    def test_attributed_function_inlined_into_flash(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE bar(void) {}")
        inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", 4),
                  memory.Input("libmain.a", "foo.c.obj", "caller", 8, output=".flash.text")]
        for emitted in (False, True):
            copies = inputs + ([memory.Input("libmain.a", "foo.c.obj", "bar", 0)] if emitted else [])
            with self.subTest(emitted=emitted), self.assertRaisesRegex(ValueError, "bar: inlined copy.*flash"):
                self.check(sites, copies, inlines=[("launcher/main/foo.c", "bar", ".flash.text", 0x42000000, 0x42000008)])

    def test_attributed_function_inlined_only_into_iram(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE bar(void) {}")
        inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", 4)]
        self.assertEqual(self.check(sites, inputs, inlines=[("launcher/main/foo.c", "bar", ".iram0.text", 0x40380000, 0x40380004)])[0][1], 4)

    def test_inline_only_site_has_no_out_of_line_budget(self):
        sites = self.source("/* Cache latency. IRAM budget: 0 B */\nstatic void IRAM_ATTR foo(void) {}")
        self.assertEqual(self.check(sites, [], inlines=[("launcher/main/foo.c", "foo", ".iram0.text", 0x40380000, 0x40380004)])[0][1], 0)

    def test_discarded_inline_ranges_have_no_instance(self):
        ranges = [(memory.DWARF_DISCARDED_PC, 3), (0x40380000, 0x40380004)]
        rows = list(memory.inline_rows("launcher/main/foo.c", "foo", ranges,
                                       {".debug_info": (0, 8), ".iram0.text": (0x40380000, 4)}))
        self.assertEqual(rows, [("launcher/main/foo.c", "foo", ".iram0.text", 0x40380000, 0x40380004)])

    def test_attributed_out_of_line_copy_must_be_in_iram(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        with self.assertRaisesRegex(ValueError, "out-of-line copy.*flash"):
            self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo", 4, output=".flash.text")])
        literals = [memory.Input("libmain.a", "foo.c.obj", "foo", 4, literal=True)]
        with self.assertRaisesRegex(ValueError, "no emitted copy"):
            self.check(sites, literals)

    def test_compiled_out_alias_use_needs_no_symbol(self):
        self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE bar(void) {}")
        build = dict(build=self.root, owned=memory.components(self.root), config={})
        with patch.object(memory, "preprocessed_lines", return_value={(self.root / "launcher/main/foo.c", 3)}):
            sites, active = memory.build_sites(self.root, build)
        inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", 4)]
        self.assertEqual(memory.check(sites, inputs, "release", build["owned"], active)[0][1], 4)

    def check_cli(self, arguments, sites, build=None, active=None):
        capture = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(sys, "argv", ["memory_map.py", "--check", *arguments]))
            stack.enter_context(patch.object(memory, "build_sites", return_value=(sites, active or (lambda site: True))))
            stack.enter_context(patch.object(memory, "idf_pin", return_value={"commit": "pin"}))
            if build is not None:
                stack.enter_context(patch.object(memory, "read_build", return_value=build))
            stack.enter_context(contextlib.redirect_stdout(capture))
            stack.enter_context(contextlib.redirect_stderr(capture))
            return memory.main(), capture

    def fixture_elf(self, version=5, debug=True):
        from elftools.elf.elffile import ELFFile

        fixture = Path(__file__).parent / "fixtures/inline-dwarf" / f"inline-{version}.elf"
        elf = self.root / "inline.elf"
        data = fixture.read_bytes()
        if not debug:
            data = data.replace(b".debug_info\0", b".no_debug_x\0")
        elf.write_bytes(data)
        with elf.open("rb") as stream:
            image = ELFFile(stream)
            sections = {section.name: (section["sh_addr"], section["sh_size"]) for section in image.iter_sections()}
        return self.root / "launcher/main/inline.h", elf, sections

    def test_inline_instances_compiler_dwarf(self):
        from elftools.elf.elffile import ELFFile

        for version in (4, 5):
            with self.subTest(version=version):
                _, elf, sections = self.fixture_elf(version)
                rows = memory.inline_instances(elf, sections)
                source = (Path.cwd() / "launcher/main/inline.h").resolve().as_posix()
                start, _ = sections[".text"]
                self.assertEqual(sorted(rows), sorted([
                    (source, "foo", ".text", start + 4, start + 12),
                    (source, "foo", ".text", start + 16, start + 22),
                    (source, "bar", ".text", start + 36, start + 39),
                ]))
                with elf.open("rb") as stream:
                    dwarf = ELFFile(stream).get_dwarf_info()
                    instances = [die for cu in dwarf.iter_CUs() for die in cu.iter_DIEs()
                                 if die.tag == "DW_TAG_inlined_subroutine"]
                    self.assertEqual(len(instances), 2)
                    self.assertTrue(any("DW_AT_low_pc" in die.attributes and "DW_AT_high_pc" in die.attributes
                                        for die in instances))
                    self.assertTrue(any("DW_AT_ranges" in die.attributes for die in instances))

    def inline_build(self, debug=True):
        header, elf, sections = self.fixture_elf(debug=debug)
        start, size = sections[".text"]
        build = self.root / "build"
        build.mkdir()
        (build / "project_description.json").write_text(json.dumps({"app_elf": str(elf), "idf_path": str(self.root / "idf"), "build_components": [], "build_component_paths": []}))
        (build / "build_id.txt").write_text("123456abcdef-release\n")
        (build / "sdkconfig").write_text("")
        elf.with_suffix(".map").write_text(
            "iram0_0_seg 0x40380000 0x400\ndram0_0_seg 0x3fc80000 0x400\n"
            f".iram0.text 0x40380000 0x0\n.flash.text {start:#x} {size:#x}\n")
        ld = build / "esp-idf/esp_system/ld"
        ld.mkdir(parents=True)
        (ld / "sections.ld").write_text(".iram0.text_end : { . = ALIGN(256); }")
        (ld / "memory.ld").write_text("")
        (build / "build.ninja").touch()
        for name, value in (("symbols", []), ("find_tool", "nm"), ("run", json.dumps({"layout": []})),
                            ("idf_commit", "pin"), ("iram_entries", [])):
            self.enterContext(patch.object(memory, name, return_value=value))
        return header, elf, build

    def test_check_cli_reads_inline_dwarf(self):
        header, elf, build = self.inline_build()
        header.write_text("/* Cache latency. IRAM budget: 0 B */\nstatic void IRAM_ATTR foo(void) {}")
        sites = memory.sites(self.root)
        for section, expected in ((".flash.text", 1), (".iram0.text", 0)):
            with self.subTest(section=section):
                text = elf.with_suffix(".map").read_text()
                if section == ".iram0.text":
                    text = text.replace(".flash.text", ".iram0.text")
                    elf.with_suffix(".map").write_text(text)
                status, output = self.check_cli(["--root", str(self.root), str(build)], sites)
                self.assertEqual(status, expected)
                self.assertIn("foo: inlined copy in .flash.text" if expected else "PASS IRAM release", output.getvalue())

    def test_read_build_dwarf_only_when_requested(self):
        _, _, build = self.inline_build(debug=False)
        with patch.object(memory, "inline_instances", wraps=memory.inline_instances) as walk:
            memory.read_build(build, self.root)
            walk.assert_not_called()
        output = io.StringIO()
        with patch.object(sys, "argv", ["memory_map.py", "--check", "--root", str(self.root), str(build)]), contextlib.redirect_stderr(output):
            self.assertEqual(memory.main(), 1)
        self.assertIn("DWARF debug info required for inline placement", output.getvalue())

    def test_document_modes_do_not_request_dwarf(self):
        sites = self.source("/* Cache latency. IRAM budget: 0 B */\nstatic void IRAM_ATTR foo(void) {}")
        build = dict(variant="release", idf_commit="pin", owned={}, placed_inputs=[], linker_entries=[])
        for mode in ([], ["--write"], ["--tables", str(self.root / "tables")], ["--source-only"]):
            with self.subTest(mode=mode), patch.object(sys, "argv", ["memory_map.py", *mode, "fixture"]), patch.object(memory, "read_build", return_value=build) as read, patch.object(memory, "build_sites", return_value=(sites, lambda site: True)), patch.object(memory, "idf_pin", return_value={"commit": "pin"}), patch.object(memory, "sites", return_value=sites), patch.object(memory, "render", return_value=""), patch.object(memory, "render_tiers", return_value=""), patch.object(memory, "render_headroom", return_value=""), patch.object(memory, "apply_tables"), patch.object(memory, "write_chart"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(memory.main(), 0)
                if mode == ["--source-only"]:
                    read.assert_not_called()
                else:
                    self.assertFalse(read.call_args.kwargs["inspect_inline"])

    def test_inline_rows_boundaries(self):
        rows = list(memory.inline_rows("foo.c", "foo", [(12, 17), (12, 12), (12, 16)], {".iram0.text": (8, 8)}))
        self.assertEqual([row[2:] for row in rows], [("outside linked sections", 12, 17), (".iram0.text", 12, 16)])

    def test_inline_matching_reports_only_flash_instance(self):
        for path in ("launcher/main/foo.c", "launcher/main/foo.h"):
            with self.subTest(path=path):
                sites = self.source("/* Cache latency. IRAM budget: 0 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE bar(void) {}", path)
                rows = [(path, "foo", ".iram0.text", 8, 12), (path, "bar", ".iram0.text", 12, 16),
                        ("other/foo.c", "foo", ".flash.text", 20, 24),
                        ("launcher/main/xfoo.c", "foo", ".flash.text", 24, 28)]
                self.check(sites, [], inlines=rows)
                rows.append((path, "foo", ".flash.text", 28, 32))
                with self.assertRaises(ValueError) as caught:
                    self.check(sites, [], inlines=rows)
                self.assertEqual(str(caught.exception).count("inlined copy"), 1)
                self.assertIn("[0x1c, 0x20)", str(caught.exception))
                self.assertNotIn("bar:", str(caught.exception))
                (self.root / path).unlink()

    def test_inline_only_budget_round_trip_and_label(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        builds = []
        for variant in memory.VARIANTS:
            active = lambda site, variant=variant: variant != "diag"
            rows = [(sites[0].path, "foo", ".iram0.text", 8, 12)] if active(sites[0]) else []
            inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", 8)] if variant == "dev" else []
            report = memory.check(sites, inputs, variant, {}, active, exact=False, inlines=rows)
            builds.append(dict(variant=variant, idf_commit="pin", report=report, active=active,
                               owned={}, placed_inputs=inputs, linker_entries=[], inlines=rows))
        with patch.object(memory, "idf_pin", return_value={"commit": "pin"}), contextlib.redirect_stdout(io.StringIO()):
            memory.update_budgets(self.root, builds)
        sites = memory.sites(self.root)
        self.assertEqual(sites[0].budget, {"release": 0, "dev": 8})
        # The compiled-out variant must not acquire a budget entry.
        self.assertNotIn("diag", (self.root / sites[0].path).read_text())
        for build in builds:
            status, capture = self.check_cli(["fixture"], sites, build, build["active"])
            self.assertEqual(status, 0)
            self.assertEqual("(note: compiled out)" in capture.getvalue(), build["variant"] == "diag")

    def test_active_attribute_must_emit_code(self):
        sites = self.source("/* Cache latency. IRAM budget: 0 B */\nstatic void IRAM_ATTR foo(void) {}")
        with self.assertRaisesRegex(ValueError, "foo: no emitted copy or inline instance"):
            self.check(sites, [])
        self.assertEqual(self.check(sites, [], active=lambda site: False)[0][1], 0)

    def test_clone_attributed_to_base_site(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        for suffix in ("$isra$0", "$constprop$0", "$part$0", "$cold", "$constprop$0$isra$0",
                       ".isra.0", ".constprop.0", ".part.0", ".cold", ".constprop.0.isra.0"):
            with self.subTest(suffix=suffix):
                report = self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo" + suffix, 4)])
                self.assertEqual(report[0][1:], (4, ["foo" + suffix]))
                with self.assertRaisesRegex(ValueError, "no site"):
                    self.check(sites, [memory.Input("libmain.a", "other.c.obj", "foo" + suffix, 4)])

        sites = self.source("/* Cache latency. IRAM budget: 8 B */\nstatic void IRAM_ATTR foo(void) {}")
        text = ".iram0.text 0x40380000 0x8\n .iram1.0.literal 0x40380000 0x4 main/libmain.a(foo.c.obj)\n .iram1.0 0x40380004 0x4 main/libmain.a(foo.c.obj)\n"
        inputs, _, _ = memory.map_inputs(text, {0x40380004: ("foo", 2), 0x40380006: ("foo$part$0", 2)})
        self.assertEqual(self.check(sites, inputs)[0][1], 8)

    def fragment_build(self, mappings, batch=False, listed=False):
        fragment = self.root / "linker fragment.lf"
        fragment.write_text(json.dumps(mappings), encoding="utf-8")
        package = self.root / "tools/ldgen/ldgen"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text("")
        (package / "fragments.py").write_text("import json\nfrom pathlib import Path\nfrom types import SimpleNamespace\nclass Mapping:\n def __init__(self, record):\n  self.archive, self.entries = record\ndef parse_fragment_file(path, config):\n return SimpleNamespace(fragments=[Mapping(r) for r in json.loads(Path(path).read_text())])\n")
        (package / "sdkconfig.py").write_text("import os\nfrom pathlib import Path\nclass SDKConfig:\n def __init__(self, kconfig, config):\n  assert Path(kconfig).read_text() == 'fixture kconfig'\n  assert Path(config).read_text() == 'fixture config'\n  assert os.environ['LDGEN_FIXTURE'] == 'loaded'\n")
        (self.root / "Kconfig").write_text("fixture kconfig")
        (self.root / "sdkconfig").write_text("fixture config")
        (self.root / "config.env").write_text(json.dumps({"LDGEN_FIXTURE": "loaded"}))
        fragments = f'--fragments-list "{fragment}"'
        if listed:
            (self.root / "ldgen_fragments").write_text(f"{fragment}\n", encoding="utf-8")
            fragments = f'--fragments-list-file "{self.root / "ldgen_fragments"}"'
        command = (f'python "{package.parent / "ldgen.py"}" {fragments} '
                   f'--config "{self.root / "sdkconfig"}" --kconfig "{self.root / "Kconfig"}" --env-file "{self.root / "config.env"}"')
        if batch:
            (self.root / "ldgen.bat").write_text(command)
            command = "ldgen.bat"
        command = command.replace("$", "$$").replace(":", "$:")
        (self.root / "build.ninja").write_text(f"build esp-idf/esp_system/ld/sections.ld : CUSTOM_COMMAND\n  COMMAND = {command}\n", encoding="utf-8")
        return self.root

    def test_ldgen_fragment_entries(self):
        mappings = [["libidf.a", [["foo", "foo", "noflash"], ["foo", "foo", "noflash_text"],
                                 ["all", None, "noflash"], ["ignored", "ignored", "default"], ["bar", "bar", "iram"]]]]
        for batch, listed in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(batch=batch, listed=listed), patch.object(memory, "idf_python", return_value=sys.executable):
                entries = memory.iram_entries(self.fragment_build(mappings, batch, listed))
                self.assertEqual(entries, [["libidf.a", "bar.*", "bar"], ["libidf.a", "foo.*", "foo"]])
                inputs = [memory.Input("libidf.a", "foo.c.obj", "foo$part$12", 4, output=".flash.text")]
                with self.assertRaisesRegex(ValueError, r"ldgen: libidf.a:foo.\*:foo:.*map the whole object.*cannot name clones"):
                    memory.check([], inputs, "release", {}, lambda site: True, linker_entries=entries)

    def test_ldgen_requires_fragment_inputs(self):
        cases = (
            ("", r"has no rule for esp-idf/esp_system/ld/sections\.ld"),
            ("build esp-idf/esp_system/ld/sections.ld : CUSTOM_COMMAND\n  COMMAND = python ldgen.py\n", "ldgen"),
        )
        for text, message in cases:
            (self.root / "build.ninja").write_text(text)
            with self.assertRaisesRegex(ValueError, message):
                memory.iram_entries(self.root)

    def test_missing_base_clone_in_flash(self):
        build = self.fragment_build([["libidf.a", [["foo", "foo", "noflash"]]]])
        inputs, _, _ = memory.map_inputs(".flash.text 0x42000000 0x4\n .text.foo.isra.0 0x42000000 0x4 main/libidf.a(foo.c.obj)\n", {})
        with patch.object(memory, "idf_python", return_value=sys.executable), self.assertRaisesRegex(ValueError, "clone foo.isra.0 is in .flash.text"):
            memory.check([], inputs, "release", {}, lambda site: True, linker_entries=memory.iram_entries(build))

    def test_owned_clone_escape_hint(self):
        with self.assertRaisesRegex(ValueError, "mark it IRAM_ATTR in source so its clones are placed with it"):
            memory.check([], [memory.Input("libmain.a", "foo.c.obj", "foo.isra.0", 4, output=".flash.text")],
                         "release", {"libmain.a"}, lambda site: True, linker_entries=[("libmain.a", "foo.*", "foo")])

    def test_other_archive_and_object_clones_are_not_escapes(self):
        for archive, obj in (("libother.a", "foo.c.obj"), ("libmain.a", "other.c.obj")):
            with self.subTest(archive=archive, obj=obj):
                self.assertEqual(memory.check([], [memory.Input(archive, obj, "foo.isra.0", 4, output=".flash.text")],
                                              "release", {}, lambda site: True, linker_entries=[("libmain.a", "foo.*", "foo")]), [])

    def test_base_function_in_flash_is_not_clone_escape(self):
        self.assertEqual(memory.check([], [memory.Input("libmain.a", "foo.c.obj", "foo", 4, output=".flash.text")],
                                      "release", {}, lambda site: True, linker_entries=[("libmain.a", "foo.*", "foo")]), [])

    def test_check_cli_clone_escape_and_flash_budget(self):
        sites = self.source("/* Cache latency. IRAM budget: 8 B */\nstatic void IRAM_ATTR foo(void) {}")
        for output, status in ((".flash.text", 1), (".iram0.text", 0)):
            with self.subTest(output=output):
                text = (".iram0.text 0x40380000 0x8\n .text.foo 0x40380000 0x4 main/libmain.a(foo.c.obj)\n"
                        f"{output} 0x42000000 0x4\n .text.foo.isra.0\n  0x42000000 0x4 main/libmain.a(foo.c.obj)\n"
                        ".flash.text 0x42000004 0x40\n .text.unrelated 0x42000004 0x40 main/libmain.a(foo.c.obj)\n")
                placed, _, _ = memory.map_inputs(text, {})
                build = dict(variant="release", idf_commit="pin", owned=memory.components(self.root),
                             inputs=[item for item in placed if item.output.startswith(".iram")], placed_inputs=placed,
                             linker_entries=[("libmain.a", "foo.*", "foo")])
                actual, capture = self.check_cli(["fixture"], sites, build)
                self.assertEqual(actual, status)
                self.assertIn("clone foo.isra.0 is in .flash.text" if status else "8 B", capture.getvalue())

    def test_clone_suffix_shape(self):
        for suffix in (".const_prop.123", "$const_prop$123", ".part.10.cold"):
            self.assertEqual(memory.clone_base("foo" + suffix), "foo")
        for name in ("foo.isra.0_tail", "foo.isra.", "foo.isra.x", "foo.cold_tail", "foo.part.0.bar"):
            self.assertEqual(memory.clone_base(name), name)

    def test_map_outputs_and_admitted_sections(self):
        for output in (".flash.text", ".rtc.text", ".other"):
            text = (f"{output} 0x42000000 0x30\n"
                    " .literal.foo 0x42000000 0x4 main/libmain.a(foo.c.obj)\n"
                    " .iram1.0.literal 0x42000004 0x4 main/libmain.a(foo.c.obj)\n"
                    " .iram1.0 0x42000008 0x8 main/libmain.a(foo.c.obj)\n"
                    " .iram2.0 0x42000010 0x4 main/libmain.a(foo.c.obj)\n"
                    " .data.foo 0x42000014 0x4 main/libmain.a(foo.c.obj)\n"
                    " .text.foo 0x42000018 0x0 main/libmain.a(foo.c.obj)\n"
                    " .text.bar 0x42000018 0x4 standalone.obj\n")
            inputs, _, _ = memory.map_inputs(text, {0x42000008: ("foo", 4), 0x4200000c: ("foo$part$12", 4)})
            self.assertEqual([(i.symbol, i.size, i.literal, i.output) for i in inputs],
                             [("foo", 4, True, output), ("foo", 4, False, output),
                              ("foo$part$12", 4, False, output), (".iram2.0", 4, False, output), ("foo", 4, True, output)])

    def test_literal_name_for_unrelated_members(self):
        text = ".iram0.text 0x40380000 0xc\n .iram1.0.literal 0x40380000 0x4 main/libmain.a(foo.c.obj)\n .iram1.0 0x40380004 0x8 main/libmain.a(foo.c.obj)\n"
        inputs, _, _ = memory.map_inputs(text, {0x40380004: ("foo", 4), 0x40380008: ("bar", 4)})
        self.assertEqual(inputs[-1].symbol, ".iram1.0.literal")

    def test_single_member_in_non_iram_output(self):
        inputs, _, _ = memory.map_inputs(".flash.text 0x42000000 0x4\n .iram1.0 0x42000000 0x4 main/libmain.a(foo.c.obj)\n", {0x42000000: ("foo$part$0", 4)})
        self.assertEqual([(i.symbol, i.output) for i in inputs], [("foo$part$0", ".flash.text")])

    def test_iram_output_admits_unspecialized_input(self):
        inputs, _, _ = memory.map_inputs(".iram0.text 0x40380000 0x4\n .custom 0x40380000 0x4 main/libmain.a(foo.c.obj)\n", {})
        self.assertEqual([(i.symbol, i.size) for i in inputs], [(".custom", 4)])

    def test_alias_use_with_budgeted_and_unbudgeted_aliases(self):
        found = self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\n#define OTHER_CODE IRAM_ATTR\nstatic void HOT_CODE OTHER_CODE foo(void) {}")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].entries, [("foo", "foo")])

    def test_alias_uses_activity_archive_and_dedup(self):
        self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\nstatic void HOT_CODE foo(void) {}\nstatic void HOT_CODE foo(void) {}")
        self.source("static void HOT_CODE outside(void) {}", "launcher/components/other/other.c")
        found = memory.sites(self.root)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].entries, [("foo", "foo")])
        build = dict(build=self.root, owned=memory.components(self.root), config={})
        for lines, expected in (([3], True), ([4], True), ([], False)):
            with patch.object(memory, "preprocessed_lines", return_value={(self.root / "launcher/main/foo.c", line) for line in lines}):
                placements, active = memory.build_sites(self.root, build)
                self.assertEqual(active(placements[0]), expected)
                self.assertEqual([entry[1] for entry in placements[0].required], ["foo"] if expected else [])

    def test_header_alias_only_preprocesses_its_users(self):
        self.source("/* Cache latency. IRAM budget: 4 B */\n#define HOT_CODE IRAM_ATTR\n", "launcher/main/hot.h")
        self.source("void HOT_CODE foo(void) {}")
        self.source("void HOT_CODE bar(void) {}", "launcher/main/bar.c")
        main = self.root / "launcher/main"
        build = {"build": self.root, "owned": memory.components(self.root), "config": {}}
        with patch.object(memory, "preprocessed_lines", return_value={(main / "bar.c", 1)}) as preprocess:
            placements, active = memory.build_sites(self.root, build)
        preprocess.assert_called_once_with(self.root, self.root, {main / "foo.c", main / "bar.c"})
        self.assertTrue(active(placements[0]))
        self.assertEqual([entry[1] for entry in placements[0].required], ["bar"])

    def test_alias_detection_requires_attribute_and_word_boundary(self):
        found = self.source("#define HOT_CODE IRAM_ATTR\n/* Ordinary macro. IRAM budget: 4 B */\n#define NOT_CODE ordinary\nstatic void NOT_CODE ignored(void) {}\nstatic void HOT_CODE_SUFFIX unrelated(void) {}\n/* Cache latency. IRAM budget: 4 B */\nstatic void HOT_CODE foo(void) {}")
        self.assertEqual([(site.line, site.entries) for site in found], [(7, [("foo", "foo")])])

    def test_budget_comment_owns_unattributed_function(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void foo(void) {}")
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].entries, [("foo", "foo")])
        self.assertEqual(sites[0].reason, "Cache-off caller.")
        report = self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo", 4)])
        self.assertEqual(report[0][1:], (4, ["foo"]))

    def test_budget_comment_without_iram_fails_budget(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void foo(void) {}")
        with self.assertRaisesRegex(ValueError, "measured 0 B, budget 4 B"):
            self.check(sites, [])

    def test_over_budget(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        with self.assertRaisesRegex(ValueError, "set the budget"):
            self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo", 8)], {})

    def test_unowned_symbol(self):
        with self.assertRaisesRegex(ValueError, "no site"):
            self.check([], [memory.Input("libmain.a", "foo.c.obj", "foo", 8)], {})

    def test_mapping_covers_entries(self):
        sites = self.source("# Cache latency. IRAM budget: 12 B\n[mapping:hot]\narchive: libmain.a\nentries:\n    foo:foo (noflash)\n    bar:bar (noflash_text)\n", "launcher/main/linker.lf")
        report = self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo", 4),
                                     memory.Input("libmain.a", "bar.c.obj", "bar", 8)], {})
        self.assertEqual(report[0][1], 12)

    def test_app_owner(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}",
                            "launcher/main/apps/demo/foo.c")
        self.assertEqual(sites[0].owner, "launcher/main/apps/demo/")

    def test_exact_budget(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        for size in (3, 4, 5):
            with self.subTest(size=size):
                inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", size)]
                if size == 4:
                    self.assertEqual(self.check(sites, inputs)[0][1], size)
                else:
                    with self.assertRaisesRegex(ValueError, f"set the budget to {size} B"):
                        self.check(sites, inputs)

    def test_alignment(self):
        for granularity, prefetch, end, expected in ((64, 0, 65, 63), (256, 16, 255, 257)):
            script = f".iram0.text_end : {{ . += {prefetch}; . = ALIGN({granularity}); }}"
            self.assertEqual(memory.rounding(script, end), (granularity, prefetch, expected))
        self.assertEqual(memory.rounding("a = 64; p = 16; .iram0.text_end : { . += p; . = ALIGN(a); }", 63), (64, 16, 65))

    def test_markdown_escaping(self):
        self.assertEqual(markdown(["site", "reason"], [("a|b", "line\nbreak")]),
                         "| site | reason |\n|---|---|\n| a\\|b | line break |\n")

    def test_literal_pool_belongs_to_attribute_function(self):
        text = ".iram0.text 0x40380000 0x20\n .iram1.0.literal\n  0x40380000 0x4 main/libmain.a(foo.c.obj)\n .iram1.0\n  0x40380004 0x8 main/libmain.a(foo.c.obj)\n"
        inputs, _, _ = memory.map_inputs(text, {0x40380004: ("foo", 8)})
        self.assertEqual([(item.symbol, item.size) for item in inputs], [("foo", 8), ("foo", 4)])

    def test_wrapped_output_section(self):
        _, sections, _ = memory.map_inputs(".iram0.text_end\n  0x40380101 0xff\n", {})
        self.assertEqual(sections[".iram0.text_end"], (0x40380101, 255))

    def build(self, config, size, variant="release"):
        placements = self.source("/* Cache-off caller. IRAM budget: release 4 B, dev 8 B, diag 8 B */\nstatic void IRAM_ATTR foo(void) {}", "launcher/main/apps/demo/nested/foo.c")
        inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", size)]
        return dict(variant=variant, build_id="abcdef123456-" + variant, idf_commit="fixture-idf", config=config, inputs=inputs, owned=memory.components(self.root), report=self.check(placements, inputs, config, variant=variant),
                    sections={".iram0.text": (0x40380000, size), ".dram0.data": (0x3fc80100, 16), ".dram0.bss": (0x3fc80110, 16)},
                    align=256, pad=16, slack=256-size, constants={"_heap_start": 0x3fc80120},
                    regions={"iram0_0_seg": (0x40380000, 1024), "dram0_0_seg": (0x3fc80000, 1024)},
                    size={"layout": [{"name": "DIRAM", "used": size+32}]})

    def test_generated_block_stable(self):
        release, dev = self.build({"CONFIG_LAUNCHER_RELEASE": "y"}, 4), self.build({"CONFIG_LAUNCHER_DEVELOPMENT": "y"}, 8, variant="dev")
        second = memory.Site("launcher/main/bar.c", 2, "engine", "Interrupt latency.", {"release": 4, "dev": 8}, "libmain.a", [("bar", "bar")])
        for build, count in ((release, 4), (dev, 8)):
            build["inputs"] += [memory.Input("libmain.a", "bar.c.obj", "bar", count), memory.Input("libfixed.a", "same.c.obj", "same", 4)]
            build["report"].append((second, count, ["bar"]))
        extra = memory.Site("launcher/main/extra.c", 2, "engine", "Development latency.", 4, "libmain.a", [("extra", "extra")])
        dev["inputs"] += [memory.Input("libmain.a", "extra.c.obj", "extra", 4), memory.Input("libextra.a", "data.c.obj", "literal_only", 4, True)]
        dev["report"].append((extra, 4, ["extra"]))
        body = memory.render([dev, release])
        self.assertEqual(body, memory.render([release, dev]))
        self.assertIn("| Slack including pad | 252 | 248 |", body)
        self.assertIn("| launcher/main/apps/demo/ |", body)
        self.assertIn("| 4 | 8 | release 4, dev 8, diag 8 | Cache-off caller. |", body)
        self.assertIn("| libmain.a | our sites | 8 | 20 |", body)
        self.assertIn("| libfixed.a | IDF | 4 | 4 |", body)
        self.assertIn("| Linker fill / split slack | unattributed | -8 | -20 |", body)
        self.assertIn("| extra | not built | 4 |", body)
        differs = body.split(memory.DIFFERENCES_HEADING)[1]
        self.assertNotIn("libfixed.a", differs)
        self.assertNotIn("literal_only", differs)
        self.assertIn("extra.c.obj:extra (4 B)", differs)
        row = next(line for line in differs.splitlines() if line.startswith("| libmain.a |"))
        self.assertEqual(row.split("|")[-3:-1], ["  ", " extra.c.obj:extra (4 B) "])
        self.assertIn("Built on IDF fixture-idf; launcher/idf-pin.json pins " + memory.idf_pin()["commit"][:12], body)
        with patch.object(memory, "idf_pin", return_value={"commit": "fixture-idf"}):
            self.assertNotIn("measured bytes can differ", memory.render([release, dev]))
        self.assertEqual(body.count("abcdef123456-release"), 1)
        self.assertIn("IDF fixture-idf", body)
        self.assertIn("\u2013", body)
        self.assertNotIn('```mermaid', body)
        release["sections"][".iram0.text_end"] = (0, 100)
        self.assertIn("| Linker fill / split slack | unattributed | -8 | -20 |", memory.render([release, dev]))
        del release["sections"][".iram0.text_end"]
        for build in (release, dev):
            build["inputs"].reverse()
            build["report"].reverse()
        self.assertEqual(body, memory.render([dev, release]))
        self.assertNotIn("ESP-IDF IRAM options", body)
        fixture = self.root / "fixture.json"
        builds = [release, dev]
        for build in builds:
            build["inputs"] = [vars(item) for item in build["inputs"]]
            build["report"] = [(vars(site), size, names) for site, size, names in build["report"]]
            build["owned"] = list(build["owned"])
        fixture.write_text(json.dumps(builds))
        program = """import json, sys
from pathlib import Path
sys.modules["elftools"] = None
sys.path.insert(0, sys.argv[1])
import memory_map as m
builds=json.load(open(sys.argv[2]))
for b in builds:
 b['inputs']=[m.Input(**i) for i in b['inputs']]
 b['report']=[(m.Site(**s),size,names) for s,size,names in b['report']]
print(m.render(builds))
"""
        outputs = [subprocess.check_output([sys.executable, "-c", program, str(memory.ROOT / "launcher/tools/build"), str(fixture)],
                                           stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                           env=dict(os.environ, PYTHONHASHSEED=seed)) for seed in ("1", "53")]
        self.assertEqual(outputs[0], outputs[1])

    def test_documentation_needs_release_build(self):
        build = self.build({"CONFIG_LAUNCHER_DEVELOPMENT": "y"}, 8, variant="dev")
        with self.assertRaisesRegex(ValueError, "release build"):
            memory.render([build])

    def test_render_app_and_engine(self):
        build = self.build({"CONFIG_LAUNCHER_RELEASE": "y"}, 4)
        sites = self.source("/* Interrupt latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR bar(void) {}", "launcher/main/bar.c")
        build["inputs"].append(memory.Input("libmain.a", "bar.c.obj", "bar", 4))
        build["report"] = self.check(sites, build["inputs"], build["config"])
        body = memory.render([build])
        self.assertIn("| engine | launcher/main/bar.c:2 | bar | 4 | 4 | Interrupt latency. |", body)
        self.assertIn("| launcher/main/apps/demo/ | launcher/main/apps/demo/nested/foo.c:2 | foo | 4 |", body)

    def test_fresh_scratch_snapshot(self):
        import scratch
        source = self.root / "source"
        source.mkdir()
        (source / "file.c").write_text("first")
        for args in (["init", "-q"], ["add", "file.c"],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--no-verify", "-m", "first"]):
            subprocess.run(["git", "-C", str(source), *args], stdin=subprocess.DEVNULL,
                           capture_output=True, check=True)
        work = self.root / "work"
        with patch.object(scratch, "tracked_files", return_value=["file.c"]):
            tree = scratch.scratch_tree(work, source)
            listed = subprocess.run(["git", "-C", str(tree), "ls-files", "-s"], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, check=True)
            self.assertIn("	file.c", listed.stdout)
            (tree / "obsolete").write_text("old")
            (source / "file.c").write_text("current")
            with self.assertRaisesRegex(ValueError, "already exists"):
                scratch.scratch_tree(work, source)
            scratch.scratch_tree(work, source, fresh=True)
        self.assertEqual((tree / "file.c").read_text(), "current")
        self.assertFalse((tree / "obsolete").exists())

    def test_ownership_metadata(self):
        names = ["main", "esp32_s3_touch_amoled_1_8", "math", "managed"]
        paths = [self.root / "launcher/main", self.root / "launcher/components/esp32_s3_touch_amoled_1_8", self.root / "launcher/packages/math", self.root / "launcher/managed_components/managed"]
        metadata = {"build_components": names + ["external"], "build_component_paths": list(map(str, paths + [self.root.parent / "outside"]))}
        (self.root / "project_description.json").write_text(json.dumps(metadata))
        owned = memory.components(self.root, json.loads((self.root / "project_description.json").read_text()))
        self.assertEqual(set(owned), {"libmain.a", "libmath.a", "libesp32_s3_touch_amoled_1_8.a"})
        for archive in owned:
            with self.assertRaisesRegex(ValueError, "no site"):
                memory.check([], [memory.Input(archive, "foo.c.obj", "foo", 1)], "release", owned, lambda site: True)
            self.assertEqual(memory.check([], [memory.Input(archive, "foo.c.obj", "foo", 0)], "release", owned, lambda site: True), [])
        self.assertEqual(memory.check([], [memory.Input("libmanaged.a", "foo.c.obj", "foo", 1)], "release", owned, lambda site: True), [])

    def test_archive_and_object_must_match(self):
        sites = self.source("/* Cache-off caller. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        for item in (memory.Input("libmain.a", "other.c.obj", "foo", 4), memory.Input("libmath.a", "foo.c.obj", "foo", 4)):
            with self.assertRaisesRegex(ValueError, "no site"):
                memory.check(sites, [item], "release", {"libmain.a", "libmath.a"}, lambda site: True)

    def test_comment_must_be_adjacent(self):
        for gap in ("\n", "int other;\n"):
            for name, content in (("launcher/main/foo.c", "/* Cache-off caller. IRAM budget: 4 B */\n"+gap+"static void IRAM_ATTR foo(void) {}"),
                                  ("launcher/main/linker.lf", "# Cache latency. IRAM budget: 4 B\n"+gap+"[mapping:hot]\narchive: libmain.a\nentries:\n    foo:foo (noflash)")):
                with self.subTest(name=name, gap=gap), self.assertRaisesRegex(ValueError, "reason"):
                    self.source(content, name)
                (self.root / name).unlink()

    def test_reason_is_a_sentence(self):
        for reason in ("IRAM budget: 4 B", "TODO. IRAM budget: 4 B", "Cache latency IRAM budget: 4 B", "Cache latency TODO pending. IRAM budget: 4 B", "Cache latency FIXME pending. IRAM budget: 4 B"):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, "reason"):
                self.source(f"/* {reason} */\nstatic void IRAM_ATTR foo(void) {{}}")
        (self.root / "launcher/main/foo.c").unlink()
        for comment in ("", "# TODO.\n"):
            with self.assertRaisesRegex(ValueError, "reason"):
                self.source(comment+"CONFIG_HEAP_PLACE_FUNCTION_INTO_FLASH=n", "launcher/sdkconfig.defaults")
        self.assertIsNone(self.source("# Cache latency.\nCONFIG_HEAP_PLACE_FUNCTION_INTO_FLASH=n", "launcher/sdkconfig.defaults")[0].budget)

    def test_attribute_wins(self):
        attr = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")[0]
        mapping = memory.Site("linker.lf", 1, "engine", "Cache latency.", 8, "libmain.a", [("*", "*")])
        report = self.check([mapping, attr], [memory.Input("libmain.a", "foo.c.obj", "foo", 4), memory.Input("libmain.a", "bar.c.obj", "bar", 8)])
        self.assertEqual([record[1] for record in report], [8, 4])

    def test_budget_parse(self):
        self.assertEqual(memory.parse_budget("Cache latency. IRAM budget: release 4 B, dev 8 B, diag 8 B"), {"release": 4, "dev": 8, "diag": 8})
        self.assertEqual(memory.parse_budget("Cache latency. IRAM budget: 4 B"), 4)
        self.assertIsNone(memory.parse_budget("Cache latency."))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            memory.parse_budget("IRAM budget: release 4 B, release 8 B")

    def test_zero_budget_is_not_missing(self):
        sites = self.source("/* Cache latency. IRAM budget: 0 B */\nstatic void IRAM_ATTR foo(void) {}")
        self.assertEqual(sites[0].budget, 0)
        self.assertEqual(self.check(sites, [], active=lambda site: False)[0][1], 0)
        with self.assertRaisesRegex(ValueError, "no emitted copy"):
            self.check(sites, [])

    def test_symbol_reader_preserves_duplicate_names(self):
        import code_layout
        with patch.object(code_layout, "run", return_value="40380000 00000004 t same\n40380004 00000008 t same\n4038000c 00000004 t other\n"):
            self.assertEqual(code_layout.symbols("nm", "elf"), {0x40380000: ("same", 4), 0x40380004: ("same", 8), 0x4038000c: ("other", 4)})
            self.assertEqual(len(code_layout.symbols("nm", "elf", ["same"])), 2)

    def test_empty_iram_checks_fail(self):
        build = dict(variant="dev", idf_commit="test", owned={}, placed_inputs=[], linker_entries=[])
        self.enterContext(patch.object(memory, "sites", return_value=[]))
        self.enterContext(patch.object(memory, "read_build", return_value=build))
        self.enterContext(patch.object(memory, "build_sites", return_value=([], lambda site: True)))
        self.enterContext(patch.object(memory, "idf_pin", return_value={"commit": "test"}))
        for args in (["--source-only"], ["--check", "fixture"]):
            with self.subTest(args=args), patch.object(sys, "argv", ["memory_map.py", *args]):
                self.assertEqual(memory.main(), 1)

    def test_check_cli_reports_app_and_engine_without_rendering(self):
        import contextlib
        import io
        app = memory.Site("launcher/main/apps/demo/nested/foo.c", 1, "launcher/main/apps/demo/", "Cache latency.", 4, "libmain.a", [("foo", "foo")])
        engine = memory.Site("launcher/main/bar.c", 1, "engine", "Cache latency.", 8, "libmain.a", [("bar", "bar")])
        build = {"variant": "dev", "idf_commit": "fixture", "config": {"CONFIG_LAUNCHER_DEVELOPMENT": "y"}, "owned": {"libmain.a"}, "inputs": [memory.Input("libmain.a", "foo.c.obj", "foo", 4), memory.Input("libmain.a", "bar.c.obj", "bar", 8)]}
        build.update(placed_inputs=build["inputs"], linker_entries=[])
        output = io.StringIO()
        with patch.object(sys, "argv", ["memory_map.py", "--check", "fixture"]), patch.object(memory, "read_build", return_value=build), patch.object(memory, "build_sites", return_value=([app, engine], lambda site: True)), patch.object(memory, "render", side_effect=AssertionError("check rendered tables")), patch.object(memory, "idf_pin", return_value={"commit": "fixture"}), contextlib.redirect_stdout(output):
            self.assertEqual(memory.main(), 0)
        self.assertIn("dev: launcher/main/apps/demo/", output.getvalue())
        self.assertIn("dev: engine", output.getvalue())

    def test_layout_error_is_one_line(self):
        import contextlib
        import io
        output = io.StringIO()
        with patch.object(sys, "argv", ["memory_map.py", "--check", "fixture"]), patch.object(memory, "read_build", side_effect=memory.LayoutError("missing nm")), contextlib.redirect_stderr(output):
            self.assertEqual(memory.main(), 1)
        self.assertEqual(output.getvalue(), "FAIL IRAM: missing nm\n")

    def test_map_function_sections_and_duplicate_names(self):
        text = ".iram0.text 0x40380000 0x20\n .text.foo 0x40380000 0x4 main/libmain.a(foo.c.obj)\n .literal.foo 0x40380004 0x4 main/libmain.a(foo.c.obj)\n .iram1.0 0x40380008 0x10 main/libmain.a(bar.c.obj)\n"
        inputs, _, _ = memory.map_inputs(text, {0x40380008:("same",4),0x4038000c:("same",8)})
        self.assertEqual([(i.symbol,i.size) for i in inputs], [("foo",4),("foo",4),("same",8),("same",8)])

    def test_non_iram_mapping(self):
        self.assertEqual(self.source("[mapping:patch]\narchive: libmain.a\nentries:\n    * (patchable_entries)", "launcher/main/linker.lf"), [])
        self.assertEqual(self.source("[mapping:patch]\narchive: libmain.a\nentries:\n    # foo:foo (noflash)\n    * (patchable_entries)", "launcher/main/linker.lf"), [])

    def test_preprocessor_guards(self):
        compiler = shutil.which("gcc") or shutil.which("clang")
        if compiler is None:
            self.skipTest("no host compiler")
        source = self.root / "launcher/main/foo.c"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("#define IRAM_ATTR __attribute__((section(\".iram1\")))\n#ifndef CONFIG_FEATURE\n/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}\n#elif CONFIG_OTHER\n/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR bar(void) {}\n#else\n/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR baz(void) {}\n#endif\n")
        for defines, expected in (([],"foo"),(["-DCONFIG_FEATURE=1", "-DCONFIG_OTHER=1"],"bar"),(["-DCONFIG_FEATURE=1"],"baz")):
            command = {"file":str(source), "directory":str(self.root), "arguments":[compiler,*defines,"-c",str(source),"-o","unused.o"]}
            (self.root / "compile_commands.json").write_text(json.dumps([command]))
            alive=memory.preprocessed_lines(self.root, self.root)
            sites=memory.sites(self.root)
            present=[s.entries[0][1] for s in sites if (source,s.line) in alive]
            self.assertEqual(present,[expected])
            active=lambda site:(source,site.line) in alive
            inputs=[memory.Input("libmain.a","foo.c.obj",expected,4)]
            self.assertEqual([size for _,size,_ in self.check(sites,inputs,active=active)].count(4),1)

    def test_a_silent_preprocessor_failure_names_its_file_and_exit_code(self):
        source = self.root / "launcher/main/foo.c"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("int foo;\n")
        silent = self.root / "silent_compiler.py"
        silent.write_text("import sys\nsys.exit(3)\n")
        command = {"file": str(source), "directory": str(self.root), "arguments": [sys.executable, str(silent), "-c", str(source)]}
        (self.root / "compile_commands.json").write_text(json.dumps([command]))
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            memory.preprocessed_lines(self.root, self.root)
        said = failed.exception.stderr.strip().splitlines()[-1]
        self.assertIn(str(source), said)
        self.assertIn("exit 0x3", said)
        self.assertIn("no stderr", said)

    def test_fragment_conditionals(self):
        sites=self.source("# Cache latency. IRAM budget: 4 B\n[mapping:hot]\narchive: libmain.a\nentries:\n    if FEATURE = y:\n        foo:foo (noflash)\n    if FEATURE = n:\n        bar:bar (noflash)\n", "launcher/main/linker.lf")
        self.assertEqual(memory.fragment_entries(sites[0],self.root,{}),[("bar","bar")])
        self.assertEqual(memory.fragment_entries(sites[0],self.root,{"CONFIG_FEATURE":"y"}),[("foo","foo")])

    def test_nested_fragment_branches(self):
        sites = self.source("# Cache latency. IRAM budget: 4 B\n[mapping:hot]\narchive: libmain.a\nentries:\n    if FEATURE = y:\n        if OTHER = y:\n            foo:foo (noflash)\n        else:\n            bar:bar (noflash)\n    elif ALTERNATIVE = y:\n        baz:baz (noflash)\n    else:\n        fallback:fallback (noflash)\n", "launcher/main/linker.lf")
        for config, symbol in (({}, "fallback"), ({"CONFIG_ALTERNATIVE": "y"}, "baz"), ({"CONFIG_FEATURE": "y"}, "bar"), ({"CONFIG_FEATURE": "y", "CONFIG_OTHER": "y"}, "foo")):
            self.assertEqual(memory.fragment_entries(sites[0], self.root, config), [(symbol, symbol)])

    def test_fragment_conditions_in_build_gate(self):
        self.source("# Cache latency. IRAM budget: 4 B\n[mapping:hot]\narchive: libmain.a\nentries:\n    if FEATURE = y:\n        foo:foo (noflash)\n", "launcher/main/linker.lf")
        (self.root / "compile_commands.json").write_text("[]")
        for config, inputs, expected in (({}, [], 0), ({"CONFIG_FEATURE": "y"}, [memory.Input("libmain.a", "foo.c.obj", "foo", 4)], 4)):
            build = {"build": self.root, "config": config, "owned": memory.components(self.root)}
            placements, active = memory.build_sites(self.root, build)
            self.assertEqual(memory.check(placements, inputs, "release", build["owned"], active)[0][1], expected)

    def test_variant_budget_missing(self):
        site=memory.Site("foo.c",1,"engine","Cache latency.",{"release":4},"libmain.a",[("foo","foo")])
        with self.assertRaisesRegex(ValueError,"missing dev"):
            self.check([site],[memory.Input("libmain.a","foo.c.obj","foo",4)], variant="dev")

    def test_probe_selection_and_identity(self):
        self.assertIn("silent-assertions",probe.experiments("release"))
        self.assertNotIn("silent-assertions",probe.experiments("dev"))
        self.assertEqual(probe.experiments("diag",["ringbuf-to-flash","i2c-isr"]),["ringbuf-to-flash"])
        with self.assertRaisesRegex(ValueError,"unknown"):
            probe.experiments("release",["unknown"])
        baselines = [{"build_id": "id-a-release", "idf_commit": "local-idf", "sections": {}}]
        body = probe.render_results(baselines, [("release", "a", 4, 0, 0, "reason")])
        self.assertEqual(body.count("id-a-release"), 1)
        self.assertIn("local-idf", body)
        self.assertNotIn("| dev |", body)

    def test_probe_jobs_must_be_positive(self):
        import contextlib
        import io
        with patch.object(sys, "argv", ["iram_what_if.py", "fixture", "--work", str(self.root), "--jobs", "0"]), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            probe.main()
        self.assertEqual(error.exception.code, 2)

    def test_mixed_budget_is_rejected(self):
        for clause in ("4 B, dev 8 B", "release 4 B, 8 B"):
            with self.subTest(clause=clause), self.assertRaisesRegex(ValueError, "mixed"):
                memory.parse_budget("IRAM budget: " + clause)

    def test_all_budget_mismatches_are_reported(self):
        sites = [memory.Site("a.c", 1, "engine", "Cache latency.", 4, "libmain.a", [("a", "a")]),
                 memory.Site("b.c", 1, "engine", "Cache latency.", 8, "libmain.a", [("b", "b")])]
        with self.assertRaises(ValueError) as error:
            self.check(sites, [memory.Input("libmain.a", "a.c.obj", "a", 3), memory.Input("libmain.a", "b.c.obj", "b", 7)])
        self.assertIn("set the budget to 3 B", str(error.exception))
        self.assertIn("set the budget to 7 B", str(error.exception))

    def test_probe_config_rewrite(self):
        original = "CONFIG_A=y\n# CONFIG_B is not set\nCONFIG_C=y\n"
        rewritten = probe.rewrite_config(original, {"CONFIG_A": "n", "CONFIG_B": "y"})
        self.assertEqual(memory.configuration(rewritten), {"CONFIG_A": "n", "CONFIG_B": "y", "CONFIG_C": "y"})
        self.assertEqual(rewritten.count("CONFIG_A"), 1)
        self.assertEqual(rewritten.count("CONFIG_B"), 1)

    def test_probe_row_excludes_split_aliases_and_checks_config(self):
        baseline = {"sections": {".iram0.text": (0, 12), ".iram0.text_end": (0, 400), ".dram0.data": (0, 8), ".dram0.dummy": (0, 900)}, "constants": {"_heap_start": 100}}
        measured = {"sections": {".iram0.text": (0, 8), ".iram0.text_end": (0, 800), ".dram0.data": (0, 4), ".dram0.dummy": (0, 300)}, "constants": {"_heap_start": 90}, "config": dict(probe.OPTIONS["ringbuf-to-flash"]["config"])}
        self.assertEqual(probe.result_row("ringbuf-to-flash", baseline, measured)[1:4], (4, 4, -10))
        measured["config"] = {}
        self.assertEqual(probe.result_row("ringbuf-to-flash", baseline, measured)[1], "config rejected")

    def test_inactive_site_cannot_own_bytes(self):
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        with self.assertRaisesRegex(ValueError, "compiled-out site owns 4 B"):
            self.check(sites, [memory.Input("libmain.a", "foo.c.obj", "foo", 4)], active=lambda site: False)

    def test_drift_only_relaxes_budget_equality(self):
        import contextlib
        import io
        sites = self.source("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}")
        inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", 8)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            memory.check(sites, inputs, "release", memory.components(self.root), lambda site: True, "local-commit", "pinned-commit")
        self.assertIn("commit local-commit here, pinned-commit pinned", output.getvalue())
        with self.assertRaisesRegex(ValueError, "set the budget to 8 B"):
            memory.check(sites, inputs, "release", memory.components(self.root), lambda site: True, "pinned-commit", "pinned-commit")
        with self.assertRaisesRegex(ValueError, "no site"):
            memory.check([], inputs, "release", memory.components(self.root), lambda site: True, "local-commit", "pinned-commit")
        with self.assertRaisesRegex(ValueError, "compiled-out"):
            memory.check(sites, inputs, "release", memory.components(self.root), lambda site: False, "local-commit", "pinned-commit")

    def test_rounding_ignores_other_sections(self):
        script = ".text : { . = ALIGN(4096); } .iram0.text_end : { . += 16; . = ALIGN(256); } .data : { . = ALIGN(64); }"
        self.assertEqual(memory.rounding(script, 255), (256, 16, 257))
        self.assertEqual(memory.rounding(script.replace("text_end :", "text_end (NOLOAD) :"), 255), (256, 16, 257))
        with self.assertRaisesRegex(ValueError, "alignment"):
            memory.rounding(".iram0.text_end : { . += 16; } .data : { . = ALIGN(64); }", 255)

    def test_mapping_symbols_are_not_functions(self):
        text = ".iram0.text 0x40380000 0x8\n .iram1.0 0x40380000 0x8 main/libmain.a(foo.c.obj)\n"
        inputs, _, _ = memory.map_inputs(text, {0x40380000: ("$x", 4), 0x40380004: ("foo", 4)})
        self.assertEqual([(item.symbol, item.size) for item in inputs], [("foo", 8)])

    def test_unsupported_attribute_declaration(self):
        with self.assertRaisesRegex(ValueError, "unsupported IRAM declaration"):
            self.source("/* Cache latency. IRAM budget: 4 B */\nvoid IRAM_ATTR foo(void);\nvoid unrelated(void) {}")

    def test_config_placement_requires_full_line(self):
        path = "launcher/sdkconfig.defaults"
        for suffix in ("garbage", " # trailing"):
            self.assertEqual(self.source("CONFIG_SPI_MASTER_IN_IRAM=y" + suffix, path), [])
        with self.assertRaisesRegex(ValueError, "reason"):
            self.source("CONFIG_SPI_MASTER_IN_IRAM=y", path)

    def test_fragment_rejects_invalid_branches_and_comments(self):
        prefix = "# Cache latency. IRAM budget: 4 B\n[mapping:hot]\narchive: libmain.a\nentries:\n"
        for body, error in (("    elif FEATURE = y:\n", "elif without if"), ("    else:\n", "else without if"), ("    if FEATURE != y:\n", "unsupported")):
            sites = self.source(prefix + body + "        foo:foo (noflash)\n", "launcher/main/linker.lf")
            with self.assertRaisesRegex(ValueError, error):
                memory.fragment_entries(sites[0], self.root, {})
        sites = self.source(prefix + "    if FEATURE = y:\n        foo:foo (noflash)\n    elif OTHER = y:\n        bar:bar (noflash)\n    # hidden:hidden (noflash)\n", "launcher/main/linker.lf")
        self.assertEqual(memory.fragment_entries(sites[0], self.root, {"CONFIG_FEATURE": "y", "CONFIG_OTHER": "y"}), [("foo", "foo")])

    def test_compile_flags_arguments_and_real_command(self):
        import compile_db
        source = "src/foo.c"
        expected = ["gcc", '-DIDF_VER="v5.5.5-496-gc197d718"', "-Iinclude"]
        arguments = [*expected, "-c", source, "-o", "foo.o", "-MF", "foo.d", "-MT", "target", "-MQ", "quoted", "-MD", "-MMD", "-MP"]
        self.assertEqual(compile_db.compile_flags({"file": source, "arguments": arguments}), expected)
        for platform in ("posix", "nt"):
            command = r'gcc -DIDF_VER=\"v5.5.5-496-gc197d718\" -Iinclude -c src/foo.c -o foo.o -MF foo.d -MT target -MQ quoted -MD -MMD -MP'
            with patch.object(compile_db.os, "name", platform):
                self.assertEqual(compile_db.compile_flags({"file": source, "command": command}), expected)
        self.assertEqual(compile_db.compile_flags({"file": r"src\foo.c", "arguments": ["gcc", "-c", "src/foo.c", "-o", "foo.o"]}), ["gcc"])

    def test_scratch_tree_rejects_unsafe_destination(self):
        import scratch
        work = self.root / "work"
        tree = work / "tree"
        tree.mkdir(parents=True)
        outside = self.root / "outside"
        original = Path.resolve
        with patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaisesRegex(ValueError, "outside the scratch directory"):
                scratch.scratch_tree(work, self.root, fresh=True)
        with patch.object(Path, "resolve", lambda path: outside if path == tree else original(path)):
            with self.assertRaisesRegex(ValueError, "outside the scratch directory"):
                scratch.scratch_tree(work, self.root, fresh=True)
        self.assertTrue(tree.exists())

    def test_fragment_experiments_preserve_required_placements(self):
        original = "foo (noflash)\nbar (noflash_text)\nbaz (iram)\n"
        self.assertEqual(probe.scratch_fragment("noflash-text", original, self.root, {}), "foo (noflash_text)\nbar (noflash_text)\nbaz (iram)\n")
        self.assertEqual(probe.OPTIONS["freertos-non-isr"]["config"], {"CONFIG_FREERTOS_IN_IRAM": "n"})
        fragment = probe.scratch_fragment("freertos-non-isr", "", self.root, {})
        for symbol in probe.PRESENT_QUEUE_CALLS:
            self.assertIn(f"queue:{symbol} (noflash_text)", fragment)
        self.assertNotIn("(default)", fragment)
        baseline = {"inputs": [memory.Input("libesp_hal_mspi.a", "spi_flash_hal_gpspi.c.obj", "gpspi_fn", 4),
                               memory.Input("libhal.a", "spi_flash_hal_gpspi.c.obj", "old_fn", 4),
                               memory.Input("libhal.a", "spi_flash_hal.c.obj", "unrelated", 4)]}
        fragment = probe.scratch_fragment("gpspi-flash-hal", "", self.root, baseline)
        for archive, symbol in (("libesp_hal_mspi.a", "gpspi_fn"), ("libhal.a", "old_fn")):
            block = fragment[fragment.index(f"archive: {archive}"):]
            self.assertIn(f"spi_flash_hal_gpspi:{symbol} (default)", block.split("[mapping:")[0])
        self.assertNotIn("unrelated", fragment)
        # Nothing placed: no mapping, which the linker-fragment parser would reject when empty.
        self.assertEqual(probe.scratch_fragment("gpspi-flash-hal", "kept", self.root, {"inputs": []}), "kept")

    def test_build_sites_header_and_c_guards(self):
        compiler = shutil.which("gcc") or shutil.which("clang")
        if compiler is None:
            self.skipTest("no host compiler")
        main = self.root / "launcher/main"
        header = main / "hot.h"
        header.write_text('#define IRAM_ATTR __attribute__((section(".iram1")))\n/* Header cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR header_hot(void) {}\n')
        source = main / "foo.c"
        source.write_text('#include "hot.h"\n#if FEATURE\n/* Enabled cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR live(void) {}\n#endif\n#if OTHER\n/* Disabled cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR dead(void) {}\n#endif\n')
        build = {"build": self.root, "config": {}, "owned": memory.components(self.root)}
        for included in (True, False):
            if not included:
                source.write_text(source.read_text().replace('#include "hot.h"', '#define IRAM_ATTR'))
            entry = {"file": "launcher/main/foo.c", "directory": str(self.root), "arguments": [compiler, "-DFEATURE=1", "-Ilauncher/main", "-c", "launcher/main/foo.c", "-o", "unused.o"]}
            (self.root / "compile_commands.json").write_text(json.dumps([entry]))
            placements, active = memory.build_sites(self.root, build)
            self.assertEqual({site.entries[0][1]: active(site) for site in placements}, {"header_hot": included, "live": True, "dead": False})

    def test_read_build_uses_metadata_and_existing_identity(self):
        build = self.root / "build"
        build.mkdir()
        metadata = {"app_elf": "launcher.elf", "idf_path": str(self.root / "idf"), "build_components": ["chosen", "external"], "build_component_paths": [str(self.root / "launcher/components/chosen"), str(self.root.parent / "outside")]}
        (build / "project_description.json").write_text(json.dumps(metadata))
        (build / "build_id.txt").write_text("123456abcdef-diag\n")
        (build / "sdkconfig").write_text("CONFIG_LAUNCHER_SELFTEST=y\n")
        (build / "launcher.map").write_text("iram0_0_seg 0x40380000 0x400\ndram0_0_seg 0x3fc80000 0x400\n.iram0.text 0x40380000 0x4\n .text.foo 0x40380000 0x4 main/libchosen.a(foo.c.obj)\n.flash.text 0x42000000 0x4\n .text.foo.part.0 0x42000000 0x4 main/libchosen.a(foo.c.obj)\n")
        ld = build / "esp-idf/esp_system/ld"
        ld.mkdir(parents=True)
        (ld / "sections.ld").write_text(".iram0.text_end : { . = ALIGN(256); }")
        (ld / "memory.ld").write_text("")
        fragment = build / "linker.lf"
        fragment.write_text("[mapping:hot]\narchive: libchosen.a\nentries:\n    foo:foo (noflash)\n")
        (build / "build.ninja").write_text("build esp-idf/esp_system/ld/sections.ld : CUSTOM_COMMAND linker.lf\n  COMMAND = python idf/tools/ldgen/ldgen.py --config sdkconfig --kconfig Kconfig --env-file config.env --fragments-list linker.lf\n")
        with patch.object(memory, "inline_instances", return_value=[]), patch.object(memory, "symbols", return_value=[]), patch.object(memory, "find_tool", return_value="nm"), patch.object(memory, "run", side_effect=[json.dumps([["libchosen.a", "foo.*", "foo"]]), json.dumps({"layout": []})]), patch.object(memory, "idf_commit", return_value="idf-commit"):
            measured = memory.read_build(build, self.root)
        self.assertEqual(measured["owned"], {"libchosen.a": self.root / "launcher/components/chosen"})
        self.assertEqual(measured["build_id"], "123456abcdef-diag")
        self.assertEqual(measured["variant"], "diag")
        self.assertEqual(measured["idf_commit"], "idf-commit")
        self.assertEqual([i.output for i in measured["inputs"]], [".iram0.text"])
        self.assertEqual([i.output for i in measured["placed_inputs"]], [".iram0.text", ".flash.text"])
        self.assertEqual(measured["linker_entries"], [["libchosen.a", "foo.*", "foo"]])

    def test_probe_baseline_is_built_even_without_selected_experiments(self):
        from types import SimpleNamespace
        project = self.root / "project"
        launcher = project / "launcher"
        (launcher / "main").mkdir(parents=True)
        (launcher / "main/linker.lf").write_text("original fragment")
        (launcher / "sdkconfig.defaults").write_text("CONFIG_OTHER=y\n")
        (self.root / "sdkconfig").write_text("CONFIG_OTHER=y\n")
        template = {"build": self.root, "metadata": {"idf_path": "idf"}, "variant": "dev"}
        baseline = {"build_id": "fresh-dev", "idf_commit": "local", "sections": {".iram0.text": (0, 12)}, "constants": {"_heap_start": 100}}
        with patch.object(probe.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, patch.object(probe, "read_build", return_value=baseline) as read:
            result, rows = probe.what_if(template, self.root, project, ["i2c-isr"])
        self.assertIs(result, baseline)
        self.assertEqual(rows, [])
        self.assertEqual(run.call_count, 1)
        read.assert_called_once_with((launcher / "build.memory").resolve(), project)
        self.assertEqual((launcher / "main/linker.lf").read_text(), "original fragment")
        measured = dict(baseline, sections={".iram0.text": (0, 8)}, config=probe.OPTIONS["ringbuf-to-flash"]["config"])
        with patch.object(probe.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, patch.object(probe, "read_build", side_effect=[baseline, measured]):
            result, rows = probe.what_if(template, self.root, project, ["ringbuf-to-flash"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(rows[0][2:5], (4, 0, 0))

    def test_probe_invocations_render_only_their_own_rows(self):
        import contextlib
        import io
        build = self.root / "build"
        build.mkdir()
        (build / "project_description.json").write_text(json.dumps({"idf_path": "idf"}))
        (build / "build_id.txt").write_text("old-release")
        baseline = {"build_id": "new-release", "idf_commit": "local", "sections": {}}
        for name in ("first", "second"):
            with patch.object(sys, "argv", ["iram_what_if.py", str(build), "--work", str(self.root)]), patch.object(probe, "scratch_tree", return_value=self.root) as snapshot, patch.object(probe.shutil, "copytree"), patch.object(probe, "what_if", return_value=(baseline, [("release", name, 4, 0, 0, "reason")])), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(), 0)
            snapshot.assert_called_once_with(self.root, probe.ROOT, fresh=True)
            body = (self.root / (probe.WHAT_IF_BLOCK + ".md")).read_text()
            self.assertIn("new-release", body)
            self.assertNotIn("old-release", body)
            self.assertIn("| " + name + " |", body)
            if name == "second":
                self.assertNotIn("| first |", body)

    def test_source_discovery_follows_cmake_and_excludes_external_components(self):
        component = self.root / "launcher/custom/chosen"
        component.mkdir(parents=True)
        (component / "foo.c").write_text("/* Cache latency. IRAM budget: 4 B */\nvoid IRAM_ATTR foo(void) {}")
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside) / "external"
            external.mkdir()
            (self.root / "launcher/CMakeLists.txt").write_text('set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/custom" "' + outside.replace("\\", "/") + '")')
            self.assertEqual(set(memory.components(self.root)), {"libmain.a", "libchosen.a"})
            self.assertEqual(memory.sites(self.root)[0].path, "launcher/custom/chosen/foo.c")

    def test_scratch_refuses_broken_symlink(self):
        import scratch
        tree = self.root / "tree"
        with patch.object(Path, "is_symlink", lambda path: path == tree), patch.object(scratch, "tracked_files", return_value=[]):
            with self.assertRaisesRegex(ValueError, "outside the scratch directory"):
                scratch.scratch_tree(self.root, self.root, fresh=True)

    def budget_builds(self):
        (self.root / "launcher/idf-pin.json").write_text(json.dumps({"commit": "pinned"}))
        sites = self.source("/* Keep the exact reason. IRAM budget: 1 B */\nvoid IRAM_ATTR foo(void) {}\n/* Development interrupt latency. IRAM budget: release 1 B, dev 2 B, diag 2 B */\nvoid IRAM_ATTR bar(void) {}")
        builds = []
        for variant, size in (("release", 4), ("dev", 8), ("diag", 8)):
            inputs = [memory.Input("libmain.a", "foo.c.obj", "foo", size)]
            if variant != "release":
                inputs.append(memory.Input("libmain.a", "foo.c.obj", "bar", 7))
            builds.append({"variant": variant, "idf_commit": "pinned", "inputs": inputs,
                           "owned": memory.components(self.root), "report": [(sites[0], size, ["foo"]), (sites[1], 0 if variant == "release" else 7, ["bar"])]})
        return builds

    def test_update_budget_includes_active_inline_only_variant(self):
        builds = self.budget_builds()
        for build in builds:
            build["active"] = lambda site: True
        site = builds[0]["report"][0][0]
        builds[0]["report"][0] = (site, 0, [])
        memory.update_budgets(self.root, builds)
        self.assertEqual(memory.sites(self.root)[0].budget, {"release": 0, "dev": 8, "diag": 8})

    def test_update_budgets_rewrites_clauses_then_exact_check_passes(self):
        builds = self.budget_builds()
        memory.update_budgets(self.root, builds)
        expected = "/* Keep the exact reason. IRAM budget: release 4 B, dev 8 B, diag 8 B */\nvoid IRAM_ATTR foo(void) {}\n/* Development interrupt latency. IRAM budget: 7 B */\nvoid IRAM_ATTR bar(void) {}"
        self.assertEqual((self.root / "launcher/main/foo.c").read_text(), expected)
        for build in builds:
            sites = memory.sites(self.root)
            active = lambda site: site.entries[0][1] == "foo" or build["variant"] != "release"
            report = memory.check(sites, build["inputs"], build["variant"], build["owned"], active)
            self.assertEqual([size for _, size, _ in report], [record[1] for record in build["report"]])
        before = (self.root / "launcher/main/foo.c").read_bytes()
        memory.update_budgets(self.root, builds)
        self.assertEqual((self.root / "launcher/main/foo.c").read_bytes(), before)

    def test_update_budgets_preserves_linker_fragment_reasons(self):
        builds = self.budget_builds()
        original = "# Keep dispatch cache independent. IRAM budget: 1 B\n[mapping:hot]\narchive: libdriver.a\nentries:\n    driver:dispatch (noflash)\n"
        site = next(site for site in self.source(original, "launcher/main/linker.lf") if site.path.endswith(".lf"))
        for build in builds:
            build["report"].append((site, 3, ["dispatch"]))
        memory.update_budgets(self.root, builds)
        self.assertEqual((self.root / site.path).read_text(), original.replace("IRAM budget: 1 B", "IRAM budget: 3 B"))

    def test_update_budgets_refuses_unpinned_or_partial_builds_before_writing(self):
        builds = self.budget_builds()
        source = self.root / "launcher/main/foo.c"
        before = source.read_bytes()
        for records, error in ((builds[:1], "missing.*dev.*diag"), (builds + [builds[0]], "duplicate")):
            with self.assertRaisesRegex(ValueError, error):
                memory.update_budgets(self.root, records)
            self.assertEqual(source.read_bytes(), before)
        builds[-1]["idf_commit"] = "local"
        with self.assertRaisesRegex(ValueError, "local.*pinned"):
            memory.update_budgets(self.root, builds)
        self.assertEqual(source.read_bytes(), before)

    def test_update_budgets_cli_uses_accounting_and_preserves_crlf(self):
        import contextlib
        import io
        builds = self.budget_builds()
        source = self.root / "launcher/main/foo.c"
        source.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertNotIn(b"\r\r\n", source.read_bytes())
        for build in builds:
            build.update(placed_inputs=build["inputs"], linker_entries=[])
        def build_sites(root, build):
            return memory.sites(root), lambda site: site.entries[0][1] == "foo" or build["variant"] != "release"
        arguments = ["memory_map.py", "--root", str(self.root), "--update-budgets", "release", "dev", "diag"]
        with patch.object(sys, "argv", arguments), patch.object(memory, "read_build", side_effect=lambda path, root, **kwargs: next(b for b in builds if b["variant"] == str(path))), patch.object(memory, "build_sites", side_effect=build_sites), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(memory.main(), 0)
        content = source.read_bytes()
        self.assertEqual(content.count(b"\n"), content.count(b"\r\n"))
        with patch.object(sys, "argv", [arguments[0], "--root", str(self.root), "--check", *arguments[-3:]]), patch.object(memory, "read_build", side_effect=lambda path, root, **kwargs: next(b for b in builds if b["variant"] == str(path))), patch.object(memory, "build_sites", side_effect=build_sites), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(memory.main(), 0)

    def test_cli_exit_status(self):
        script=str(memory.ROOT / "launcher/tools/build/memory_map.py")
        for content, expected in (("static void IRAM_ATTR foo(void) {}",1),("/* Cache latency. IRAM budget: 4 B */\nstatic void IRAM_ATTR foo(void) {}",0)):
            path=self.root / "launcher/main/foo.c"
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(content)
            done=subprocess.run([sys.executable,script,"--source-only","--root",str(self.root)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True)
            self.assertEqual(done.returncode,expected,done.stderr)



class GateRegressions(unittest.TestCase):
    def setUp(self):
        patch_runtime_heap(self)

    def test_compile_source_spellings(self):
        for source in ("arbitrary.c", "C:/w/dir/arbitrary.c", r"C:\w\dir\arbitrary.c", "c:/w/dir/arbitrary.c"):
            with self.subTest(source=source):
                entry = {"file": "C:/w/dir/arbitrary.c", "directory": "C:/w/dir",
                         "arguments": ["cc", "-DKEEP=y", "-c", source, "-o", "out.o", "-MF", "out.d", "-MT", "target", "-MQ", "quoted"]}
                self.assertEqual(compile_db.compile_flags(entry), ["cc", "-DKEEP=y"])
                entry.pop("arguments")
                entry["command"] = f'cc -DKEEP=y -c "{source}" -o out.o -MF out.d -MT target -MQ quoted'
                self.assertEqual(compile_db.compile_flags(entry), ["cc", "-DKEEP=y"])

    def test_windows_response_and_quotes(self):
        with patch.object(compile_db.os, "name", "nt"):
            entry = {"file": "C:/w dir/foo.c", "directory": "C:/w dir",
                     "command": '"cc.exe" @"file.rsp" "-Iinclude path" -c "foo.c" -o "out.o"'}
            self.assertEqual(compile_db.compile_flags(entry), ["cc.exe", "@file.rsp", "-Iinclude path"])

    def test_main_pin_controls_exactness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "launcher").mkdir()
            pin = root / "launcher/idf-pin.json"
            site = memory.Site("foo.c", 1, "engine", "Cache latency.", 4, "libmain.a", [("foo", "foo")])
            build = dict(variant="release", idf_commit="measured", owned={"libmain.a"},
                         inputs=[memory.Input("libmain.a", "foo.c.obj", "foo", 8)])
            build.update(placed_inputs=build["inputs"], linker_entries=[])
            for commit, flags, status in (("measured", [], 1), ("other", [], 0), ("other", ["--require-pin"], 1)):
                pin.write_text(json.dumps({"commit": commit}))
                output = io.StringIO()
                with patch.object(sys, "argv", ["memory_map.py", "fixture", "--root", str(root), "--check", *flags]), patch.object(memory, "read_build", return_value=build), patch.object(memory, "build_sites", return_value=([site], lambda site: True)), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    self.assertEqual(memory.main(), status)
                if status == 0:
                    self.assertIn("NOTE IDF drift: commit measured here, other pinned", output.getvalue())

    def test_unknown_build_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            for suffix in (*memory.VARIANTS, "unexpected"):
                (build / "build_id.txt").write_text("identity-" + suffix)
                if suffix in memory.VARIANTS:
                    self.assertEqual(memory.build_variant(build), ("identity-" + suffix, suffix))
                else:
                    with self.assertRaisesRegex(ValueError, "unknown build variant"):
                        memory.build_variant(build)

    def test_all_build_problems_are_reported(self):
        site = memory.Site("foo.c", 1, "engine", "Cache latency.", {"release": 4}, "libmain.a", [("foo", "foo")])
        builds = [dict(variant=variant, idf_commit="pinned", owned={"libmain.a"},
                       inputs=[memory.Input("libmain.a", "foo.c.obj", "foo", 8), memory.Input("libmain.a", "other.c.obj", "other", 2)])
                  for variant in memory.VARIANTS]
        for build in builds:
            build.update(placed_inputs=build["inputs"], linker_entries=[])
        output = io.StringIO()
        with patch.object(sys, "argv", ["memory_map.py", "--check", *memory.VARIANTS]), patch.object(memory, "idf_pin", return_value={"commit": "pinned"}), patch.object(memory, "read_build", side_effect=builds), patch.object(memory, "build_sites", return_value=([site], lambda site: True)), contextlib.redirect_stderr(output):
            self.assertEqual(memory.main(), 1)
        for variant in memory.VARIANTS:
            self.assertIn(variant + ":", output.getvalue())
        self.assertEqual(output.getvalue().count("no site"), len(memory.VARIANTS))
        self.assertIn("set the budget to 8 B", output.getvalue())
        for variant in memory.VARIANTS[1:]:
            self.assertIn("missing " + variant, output.getvalue())

    def test_live_empty_site_fails_under_drift(self):
        site = memory.Site("foo.c", 1, "engine", "Cache latency.", 4, "libmain.a", [("foo", "foo")])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "placed nothing"):
            memory.check([site], [], "release", {"libmain.a"}, lambda site: True, "local", "pin")

    def test_source_component_declarations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            component = root / "launcher/custom/chosen"
            component.mkdir(parents=True)
            (component / "foo.c").write_text("/* Cache latency. IRAM budget: 4 B */\nvoid IRAM_ATTR foo(void) {}")
            cmake = root / "launcher/CMakeLists.txt"
            cmake.write_text("set(EXTRA_COMPONENT_DIRS ${CMAKE_CURRENT_LIST_DIR}/custom)\n")
            self.assertEqual(memory.sites(root)[0].path, "launcher/custom/chosen/foo.c")
            for extra in ("set(EXTRA_COMPONENT_DIRS custom)", "set(EXTRA_COMPONENT_DIRS)", "list(APPEND EXTRA_COMPONENT_DIRS custom)"):
                cmake.write_text("set(EXTRA_COMPONENT_DIRS custom)\n" + extra)
                with self.assertRaisesRegex(ValueError, "EXTRA_COMPONENT_DIRS"):
                    memory.components(root)
            cmake.write_text("set(EXTRA_COMPONENT_DIRS ${UNSUPPORTED}/custom)")
            with self.assertRaisesRegex(ValueError, "unsupported EXTRA_COMPONENT_DIRS"):
                memory.components(root)

    def test_stack_jobs_reuse_filtered_flags(self):
        sys.path.insert(0, str(memory.ROOT / "launcher/tools/quality"))
        import stack_chain_gate
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "foo.c"
            source.write_text("void root(void) {}")
            db = root / "compile_commands.json"
            db.write_text(json.dumps([{"directory": str(root), "file": str(source), "output": "foo.o",
                                       "arguments": ["cc", "-DKEEP=y", "-c", "foo.c", "-o", "foo.o", "-MF", "foo.d", "-MT", "target", "-MQ", "quoted"]}]))
            jobs = stack_chain_gate.app_jobs(str(db), str(root))
            self.assertEqual(jobs, [(["cc", "-DKEEP=y"], str(root), str(source).replace("\\", "/"),
                                     os.path.join(str(root), "foo.ci"))])

    def test_default_pin_reader(self):
        expected = json.loads((memory.ROOT / "launcher/idf-pin.json").read_text())
        self.assertEqual(espressif.idf_pin(), expected)

    def test_probe_config_prefix_and_bss(self):
        rewritten = probe.rewrite_config("CONFIG_A=y\nCONFIG_AB=y\n", {"CONFIG_A": "n"})
        self.assertEqual(memory.configuration(rewritten), {"CONFIG_A": "n", "CONFIG_AB": "y"})
        baseline = dict(sections={".dram0.data": (0, 8), ".dram0.bss": (0, 16)}, constants={"_heap_start": 100})
        measured = dict(sections={".dram0.data": (0, 4), ".dram0.bss": (0, 8)}, constants={"_heap_start": 88}, config=probe.OPTIONS["ringbuf-to-flash"]["config"])
        self.assertEqual(probe.result_row("ringbuf-to-flash", baseline, measured)[2:4], (12, -12))

    def test_probe_main_two_variant_baselines_and_failures(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = root / "launcher"
            (launcher / "main").mkdir(parents=True)
            defaults = launcher / "sdkconfig.defaults"
            fragment = launcher / "main/linker.lf"
            original_defaults = "CONFIG_A=y\nCONFIG_AB=y\n"
            original_fragment = "original (noflash)"
            defaults.write_text(original_defaults)
            fragment.write_text(original_fragment)
            builds = []
            for variant in ("release", "dev"):
                build = root / variant
                build.mkdir()
                (build / "build_id.txt").write_text("template-" + variant)
                (build / "project_description.json").write_text(json.dumps({"idf_path": "idf"}))
                (build / "sdkconfig").write_text("CONFIG_A=y\nCONFIG_AB=y\nCONFIG_LAUNCHER_SELFTEST=y\n")
                builds.append(str(build))
            options = {"first": {"variants": ("release",), "config": {"CONFIG_A": "n"}},
                       "second": {"variants": ("release", "dev"), "config": {"CONFIG_A": "n"}}}
            def measured(variant, size):
                return dict(build_id="fresh-" + variant, idf_commit="local", inputs=[],
                            sections={".iram0.text": (0, size)}, constants={"_heap_start": 100}, config={"CONFIG_A": "n"})
            snapshots = []
            def run(command, **kwargs):
                snapshots.append((command[-1], defaults.read_text(), fragment.read_text()))
                return SimpleNamespace(returncode=1 if len(snapshots) == 2 else 0)
            argv = ["iram_what_if.py", *builds, "--work", str(root)]
            with patch.object(sys, "argv", argv), patch.dict(probe.OPTIONS, options, clear=True), patch.object(probe, "scratch_tree", return_value=root), patch.object(probe.shutil, "copytree"), patch.object(probe.subprocess, "run", side_effect=run), patch.object(probe, "read_build", side_effect=[measured("release", 20), measured("release", 12), measured("dev", 40), measured("dev", 24)]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(), 0)
            body = (root / (probe.WHAT_IF_BLOCK + ".md")).read_text()
            self.assertIn("| release | first | build failed |", body)
            self.assertIn("| release | second | 8 |", body)
            self.assertIn("| dev | second | 16 |", body)
            self.assertNotIn("| dev | first |", body)
            self.assertIn("Baseline builds: fresh-release (IDF local, IRAM 20 B); fresh-dev (IDF local, IRAM 40 B)", body)
            self.assertEqual([snapshot[0] for snapshot in snapshots], ["release", "release", "release", "dev", "dev"])
            for index in (0, 3):
                self.assertEqual(snapshots[index][1:], (original_defaults, original_fragment))
            for index in (1, 2, 4):
                self.assertEqual(snapshots[index][1], "CONFIG_AB=y\n")
            self.assertEqual(defaults.read_text(), original_defaults)
            self.assertEqual(fragment.read_text(), original_fragment)
            with patch.object(sys, "argv", argv), patch.dict(probe.OPTIONS, options, clear=True), patch.object(probe, "scratch_tree", return_value=root), patch.object(probe.shutil, "copytree"), patch.object(probe.subprocess, "run", return_value=SimpleNamespace(returncode=1)), patch.object(probe, "read_build") as read, contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(probe.main(), 1)
                read.assert_not_called()
            self.assertIn("baseline build failed", output.getvalue())

    def test_doc_stages_tables_keep_their_previous_text(self):
        import test_doc_stages
        calls = []
        def compare(headers, rows):
            rows = list(rows)
            text = memory.markdown(headers, rows)
            expected = "\n".join(["| " + " | ".join(headers) + " |",
                                  "|" + "|".join("---" for _ in headers) + "|",
                                  *("| " + " | ".join(map(str, row)) + " |" for row in rows)]) + "\n"
            self.assertEqual(text, expected)
            calls.append(text)
            return text
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_doc_stages.DocStagesTests)
        with patch.object(test_doc_stages.stages, "markdown", side_effect=compare):
            result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
        self.assertTrue(result.wasSuccessful(), result.errors or result.failures)
        self.assertTrue(calls)


if __name__ == "__main__":
    unittest.main()

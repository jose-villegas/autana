"""Formatting and asset gates exercised in isolated scratch trees."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[3]
from gate_tree import ShellGateTestCase


class ShellGateTests(ShellGateTestCase):
    def run_shell(self, path, *args):
        return subprocess.run([self.shell, str(path), *map(str, args)],
                              capture_output=True, text=True, timeout=60)

    def format_gate(self, resolver):
        gates = self.root / 'scripts/gates'
        lib = self.root / 'scripts/lib'
        gates.mkdir(parents=True)
        lib.mkdir()
        gate = gates / 'check-format.sh'
        shutil.copyfile(ROOT / 'scripts/gates/check-format.sh', gate)
        shutil.copyfile(ROOT / 'scripts/lib/python.sh', lib / 'python.sh')
        shutil.copyfile(ROOT / 'scripts/lib/python-min-version', lib / 'python-min-version')
        (lib / 'pinned_tool.py').write_text(resolver)
        return gate

    def formatter(self):
        binary = self.root / 'clang-format'
        self.calls = self.root / 'formatter.calls'
        binary.write_text(
            '#!/bin/sh\n'
            'printf "%s\\n" "$@" >> "' + self.calls.as_posix() + '"\n'
            'case "$1" in\n'
            '    --dry-run) [ "$2" = --Werror ] || exit 9; shift 2;\n'
            '        [ "$(cat "$1")" = "int main(void) { return 0; }" ] ;;\n'
            '    -i) printf "int main(void) { return 0; }\\n" > "$2" ;;\n'
            '    *) exit 9 ;;\n'
            'esac\n')
        binary.chmod(0o755)
        return binary.as_posix()

    @unittest.skipUnless(shutil.which('dash') and shutil.which('shellcheck'), 'needs dash and shellcheck')
    def test_shell_scripts_of_the_repository_it_runs_in_are_parsed_by_their_shebang(self):
        def git(*args):
            subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True)
        git('init', '-q')
        # No .sh: a script is what its first line says.
        (self.root / 'tool').write_text('#!/bin/sh\necho ok\n', newline='\n')
        (self.root / 'notes.txt').write_text('if [ x\n', newline='\n')
        git('add', '.')
        gate = (ROOT / 'scripts/gates/check-shell-scripts.sh').as_posix()
        def run():
            return subprocess.run([self.shell, '-c', f'cd "{self.root.as_posix()}" && bash "{gate}"'],
                                  capture_output=True, text=True, timeout=120)
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('dash -n tool ... ok', result.stdout)
        self.assertNotIn('notes.txt', result.stdout)
        # bash syntax a POSIX shell refuses.
        (self.root / 'tool').write_text('#!/bin/sh\nwords=(a b)\n', newline='\n')
        git('add', 'tool')
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('dash -n tool ... FAILED', result.stdout)

    def test_release_symbols_need_nm_output_and_reject_suite_symbols(self):
        gate = ROOT / 'launcher/tools/build/check_release_symbols.sh'
        nm = self.root / 'nm'
        nm.write_text('#!/bin/sh\nprintf "%s\\n" "$SYMBOL"\n', newline='\n')
        nm.chmod(0o755)
        elf = self.root / 'launcher.elf'
        elf.touch()
        for row, status in [('42000000 T suite_probe', 1), ('42000000 T app_main', 0), ('', 2)]:
            with self.subTest(row=row):
                result = subprocess.run([self.shell, str(gate), str(elf)], capture_output=True, text=True,
                                        env=dict(os.environ, NM=nm.as_posix(), SYMBOL=row))
                self.assertEqual(result.returncode, status, result.stderr)
                if not row:
                    self.assertIn('no defined symbols', result.stderr)

    def test_full_format_list_requires_eligible_sources(self):
        self.git('init', '-q')
        gate = ROOT / 'scripts/gates/format-file-list.sh'
        (self.root / 'notes.txt').touch()
        self.git('add', '.')
        result = subprocess.run([self.shell, str(gate)], cwd=self.root, capture_output=True, text=True)
        self.assertIn('nothing to check', result.stderr)
        self.assertNotEqual(result.returncode, 0)
        subprocess.run([self.shell, str(gate), 'notes.txt'], cwd=self.root, check=True)
        (self.root / 'source.c').write_text('int x;\n')
        self.git('add', '.')
        self.assertEqual(subprocess.check_output([self.shell, str(gate)], cwd=self.root, text=True), 'source.c\n')

    def test_empty_script_scans(self):
        self.git('init', '-q')
        # On Windows a bare bash can be WSL's.
        bash = self.shell if os.name == 'nt' else 'bash'
        for script, shell in [('exec-bits', self.shell), ('shell-scripts', bash)]:
            with self.subTest(script=script):
                gate = ROOT / f'scripts/gates/check-{script}.sh'
                result = subprocess.run([shell, str(gate)], cwd=self.root, capture_output=True, text=True)
                self.assertIn('nothing to check', result.stderr)
                self.assertNotEqual(result.returncode, 0)
        (self.root / 'bad').write_text('#!/bin/sh\n')
        self.git('add', '--chmod=-x', 'bad')
        result = subprocess.run([self.shell, str(ROOT / 'scripts/gates/check-exec-bits.sh')],
                                cwd=self.root, capture_output=True, text=True)
        self.assertIn('bad', result.stderr)
        self.assertNotEqual(result.returncode, 0)

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_full_markdown_scans_need_a_document_but_no_formula_or_diagram(self):
        self.git('init', '-q')
        (self.root / 'guide.md').write_text('Plain text')
        for tracked in (False, True):
            if tracked:
                self.git('add', '.')
            for script in ('math', 'mermaid'):
                with self.subTest(script=script, tracked=tracked):
                    gate = ROOT / f'scripts/gates/check-{script}.mjs'
                    if script == 'math' and not (gate.parent / 'node_modules/mathjax-full').exists():
                        continue
                    result = subprocess.run(['node', str(gate)], cwd=self.root, capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, tracked, result.stderr)
                    if not tracked:
                        self.assertIn('No tracked Markdown', result.stderr)

    def test_crlf_resolution_broken_clean_and_format(self):
        binary = self.formatter()
        gate = self.format_gate('import sys\nsys.stdout.buffer.write(' +
            repr(('19\r\n' + binary + '\r\n').encode()) + ')\n')
        shutil.copyfile(ROOT / '.clang-format', self.root / '.clang-format')
        source = self.root / 'scratch.c'
        source.write_text('int main(){return 0;}\n')
        result = self.run_shell(gate, '--check', source)
        self.assertNotEqual(result.returncode, 0)
        result = self.run_shell(gate, source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('clang-format 19:', result.stdout)
        self.assertNotIn('\r', result.stdout)
        result = self.run_shell(gate, '--check', source)
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self.calls.read_text().splitlines(), [
            '--dry-run', '--Werror', str(source), '-i', str(source),
            '--dry-run', '--Werror', str(source)])

    def test_failed_resolution_exits_before_formatting(self):
        binary = self.formatter()
        gate = self.format_gate('import sys\nprint("19")\nprint(' + repr(binary) + ')\nsys.exit(1)\n')
        source = self.root / 'scratch.c'
        source.write_text('int main(){return 0;}\n')
        before = source.read_bytes()
        result = self.run_shell(gate, source)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(source.read_bytes(), before)
        self.assertNotIn('Formatted', result.stdout)
        self.assertFalse(self.calls.exists())

    def asset_gate(self, conversion):
        tests = self.root / 'render/tests'
        tests.mkdir(parents=True)
        gate = tests / 'check_scene_assets.sh'
        shutil.copyfile(ROOT / 'launcher/tools/render/tests/check_scene_assets.sh', gate)
        renderer = self.root / 'renderer.sh'
        renderer.write_text('#!/bin/sh\nif [ -n "${AUTANA_ASSET_DIR:-}" ]; then\n'
            '    [ -d "$AUTANA_ASSET_DIR" ] || exit 8\n'
            '    [ -z "$(ls -A "$AUTANA_ASSET_DIR")" ] || exit 8\n'
            '    exit 1\nfi\nexit 0\n')
        renderer.chmod(0o755)
        (tests.parent / 'render_scene.sh').write_text(
            'render_scene_build() {\n'
            '    [ "$scene_assets" != main/gfx ] || return 1\n'
            f'    scene_out_dir="{self.root.as_posix()}/out"\n'
            f'    _rs_bin="{renderer.as_posix()}"\n'
            '    mkdir -p "$scene_out_dir/assets"\n'
            '    touch "$scene_out_dir/assets/fixture.apak"\n}\n'
            'to_native() { ' + conversion + '; }\n')
        return gate

    def test_asset_override_uses_an_empty_folder(self):
        result = self.run_shell(self.asset_gate('printf "%s\\n" "$1"'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('not found', result.stderr)

    def test_asset_conversion_failure_fails_the_gate(self):
        result = self.run_shell(self.asset_gate('return 7'))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('ok scene assets: AUTANA_ASSET_DIR', result.stdout)
        self.assertNotIn('ok scene assets: a folder with no asset roots', result.stdout)

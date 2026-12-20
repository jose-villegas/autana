"""The pre-push bake gate checks the lock of each pushed commit, not of the checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracked import tracked_files
from gate_tree import ShellGateTestCase
import check_bakes_push

ZERO = '0' * 40
GATE = 'scripts/gates/check-bakes-push.sh'
HOOK = 'scripts/git-hooks/pre-push'
TOOL = 'launcher/tools/bake/bake.py'
SCENE = 'launcher/demo/street/street.scene.toml'
LOCK = 'launcher/bakes.lock'
# Stands for bake.py: the lock must hold the scene's text. It prints what it
# judged, and fails unless git lists this commit's files there.
STUB = f'''import os, pathlib, subprocess, sys
root = pathlib.Path(__file__).resolve().parents[3]
assert sys.argv[1:] == ["check"], sys.argv
assert "GIT_DIR" not in os.environ
index = subprocess.run(["git", "-C", str(root), "ls-files", "-s"], check=True, capture_output=True, text=True).stdout
assert "\\t{SCENE}\\n" in index and "160000 " in index, index
key = (root / "{SCENE}").read_text().strip()
print("CHECKED", key)
if (root / "{LOCK}").read_text().strip() != key:
    sys.exit(f"bake.py: {LOCK} is out of date:\\n  street.fit.bundle key {{key}}: run the Bakes GPU workflow")
'''


class BakesPushTests(ShellGateTestCase):
    def setUp(self):
        super().setUp()
        for path in tracked_files(ROOT, ('scripts/gates/*.py', 'scripts/gates/*.sh', 'scripts/lib',
                                         'scripts/git-hooks', '.python-version',
                                         'launcher/tools/render/generated_blocks.py',
                                         'launcher/tools/render/doc_tables.py',
                                         'launcher/tools/render/markdown_fences.py',
                                         'launcher/tools/docs/figure_index.py')):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, self.root / path)
        self.git('init', '-q')
        for name, value in (('user.name', 'Test'), ('user.email', 'test@example.invalid'),
                            ('gc.auto', '0'), ('maintenance.auto', 'false'), ('core.hooksPath', '')):
            self.git('config', name, value)
        self.git('add', '.')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{"1" * 40},third_party/library')
        self.base = self.commit({TOOL: STUB, SCENE: 'one\n', LOCK: 'one\n', 'note.txt': 'base\n'})

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def commit(self, files):
        for path, text in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, newline='\n')
            self.git('add', path)
        self.git('commit', '-qm', 'change')
        return self.git('rev-parse', 'HEAD')

    def push(self, *updates, script=GATE, env=None, acknowledge=None):
        env = dict(env or os.environ)
        env.pop(check_bakes_push.ACKNOWLEDGE, None)
        if acknowledge is not None:
            env[check_bakes_push.ACKNOWLEDGE] = acknowledge
        lines = ''.join(f'refs/heads/{name} {local} refs/heads/{name} {remote}\n'
                        for name, local, remote in updates)
        result = subprocess.run([self.shell, (self.root / script).as_posix()], cwd=self.root,
                                input=lines.encode(), capture_output=True, timeout=120, env=env)
        result.stdout, result.stderr = result.stdout.decode(), result.stderr.decode()
        return result

    def assert_passes(self, result, *checked):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([line.split()[1] for line in result.stdout.splitlines() if line.startswith('CHECKED')],
                         list(checked), result.stdout + result.stderr)

    def test_a_locked_scene_or_tool_change_is_checked_and_passes(self):
        scene = self.commit({SCENE: 'two\n', LOCK: 'two\n'})
        self.assert_passes(self.push(('feature/x', scene, self.base)), 'two')
        tool = self.commit({'launcher/tools/r3d/simplify.py': 'pass\n'})
        self.assert_passes(self.push(('feature/x', tool, scene)), 'two')

    def test_other_changes_are_not_checked(self):
        # The lock is stale here, so a check would fail.
        stale = self.commit({SCENE: 'two\n'})
        note = self.commit({'note.txt': 'edited\n', 'launcher/toolset/readme.txt': 'x\n', 'street.toml': 'x\n'})
        self.assert_passes(self.push(('feature/x', note, stale)))

    def test_a_re_keyed_bake_refuses_the_push_and_names_it(self):
        stale = self.commit({SCENE: 'two\n'})
        for script in (GATE, HOOK):
            with self.subTest(script=script):
                result = self.push(('feature/x', stale, self.base), script=script)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('street.fit.bundle key two: run the Bakes GPU workflow', result.stderr)
                self.assertIn('feature/x', result.stderr)
                self.assertIn(f'{check_bakes_push.ACKNOWLEDGE}={stale} git push', result.stderr)
                self.assertNotIn('--no-verify', result.stderr)

    def test_the_pushed_commit_is_judged_not_the_checkout(self):
        stale = self.commit({SCENE: 'two\n'})
        fixed = self.commit({LOCK: 'two\n'})
        self.assertNotEqual(self.push(('feature/x', stale, self.base)).returncode, 0)
        (self.root / LOCK).write_text('uncommitted\n')
        self.assert_passes(self.push(('feature/x', fixed, self.base)), 'two')

    def test_every_pushed_ref_is_judged_and_one_commit_once(self):
        good = self.commit({SCENE: 'two\n', LOCK: 'two\n'})
        bad = self.commit({SCENE: 'three\n'})
        worse = self.commit({SCENE: 'four\n'})
        self.assert_passes(self.push(('feature/a', good, self.base), ('feature/b', good, self.base)), 'two')
        result = self.push(('feature/bad', bad, good), ('feature/good', good, self.base), ('feature/worse', worse, good))
        self.assertNotEqual(result.returncode, 0)
        for key in ('two', 'three', 'four'):
            self.assertIn(f'CHECKED {key}', result.stdout)
        self.assertIn('feature/bad', result.stderr)
        self.assertIn('feature/worse', result.stderr)
        self.assertNotIn('feature/good', result.stderr)

    def test_a_deleted_ref_is_not_judged(self):
        self.commit({SCENE: 'two\n'})
        self.assert_passes(self.push(('feature/x', ZERO, self.base)))
        good = self.commit({LOCK: 'two\n'})
        self.assert_passes(self.push(('feature/x', ZERO, self.base), ('feature/y', good, self.base)), 'two')

    def test_a_new_branch_counts_from_the_default_branch(self):
        self.git('update-ref', 'refs/remotes/origin/trunk', self.base)
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
        note = self.commit({'note.txt': 'edited\n'})
        self.assert_passes(self.push(('feature/x', note, ZERO)))
        stale = self.commit({SCENE: 'two\n'})
        self.assertNotEqual(self.push(('feature/x', stale, ZERO)).returncode, 0)

    def test_a_path_outside_ascii_is_matched(self):
        start = self.base
        for path in ('launcher/tools/caf\u00e9.py', 'launcher/demo/caf\u00e9.scene.toml'):
            with self.subTest(path=path):
                target = self.commit({path: 'test\n'})
                self.assert_passes(self.push(('feature/x', target, start)), 'one')
                start = target

    def test_an_acknowledged_commit_is_checked_reported_and_passes(self):
        stale = self.commit({SCENE: 'two\n'})
        for script in (GATE, HOOK):
            with self.subTest(script=script):
                result = self.push(('feature/x', stale, self.base), script=script, acknowledge=stale)
                self.assert_passes(result, 'two')
                self.assertIn('street.fit.bundle key two', result.stderr)
                self.assertIn('acknowledged', result.stderr)

    def test_an_acknowledgement_covers_its_own_commit_only(self):
        meant = self.commit({SCENE: 'two\n'})
        other = self.commit({SCENE: 'three\n'})
        result = self.push(('feature/meant', meant, self.base), ('feature/other', other, self.base), acknowledge=meant)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('CHECKED two', result.stdout)
        self.assertIn('CHECKED three', result.stdout)
        self.assertIn(f'{check_bakes_push.ACKNOWLEDGE}={other} git push', result.stderr)
        self.assertNotIn(f'{check_bakes_push.ACKNOWLEDGE}={meant} git push', result.stderr)

    def test_an_acknowledgement_that_names_no_checked_commit_refuses_the_push(self):
        stale = self.commit({SCENE: 'two\n'})
        good = self.commit({LOCK: 'two\n'})
        note = self.commit({'note.txt': 'edited\n'})
        for name, update, acknowledged in (
                ('another commit', (stale, self.base), self.base),
                ('a short name', (stale, self.base), stale[:12]),
                ('upper case', (stale, self.base), stale.upper() + ' '),
                ('a ref', (stale, self.base), 'HEAD'),
                ('a current push', (good, self.base), stale),
                ('a push that checks nothing', (note, good), note),
                ('a deletion', (ZERO, stale), stale)):
            with self.subTest(name):
                result = self.push(('feature/x', *update), acknowledge=acknowledged)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(check_bakes_push.ACKNOWLEDGE, result.stderr)
        # Set but empty, as a failed $(git rev-parse ...) leaves it, acknowledges nothing.
        self.assertNotEqual(self.push(('feature/x', stale, self.base), acknowledge='').returncode, 0)
        self.assert_passes(self.push(('feature/x', good, self.base), acknowledge=''), 'two')

    def test_an_acknowledgement_does_not_cover_a_check_that_did_not_finish(self):
        broken = self.commit({TOOL: 'raise RuntimeError("no keys")\n'})
        result = self.push(('feature/x', broken, self.base), acknowledge=broken)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('RuntimeError: no keys', result.stderr)
        self.assertNotIn('git push', result.stderr)

    def test_an_acknowledgement_does_not_cover_an_unreadable_range(self):
        stale = self.commit({SCENE: 'two\n'})
        result = self.push(('feature/x', stale, self.base), ('feature/y', stale, '2' * 40), acknowledge=stale)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Cannot inspect pushed range', result.stderr)

    def test_an_acknowledged_push_still_meets_every_other_check(self):
        stale = self.commit({SCENE: 'two\n'})
        acknowledged = ('feature/x', stale, self.base)
        result = self.push(acknowledged, ('Bad_Name', stale, self.base), script=HOOK, acknowledge=stale)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid branch name 'Bad_Name'", result.stderr)
        # The marked host tests run for another ref's source, and refuse.
        source = self.commit({'sample.c': 'int sample;\n', 'tests.py': 'import sys\nsys.exit("HOST TESTS RAN")\n',
                              '.github/workflows/tests.yml': json.dumps({'jobs': {'host': {'steps': [
                                  {'run': 'python3 tests.py', 'env': {'PUSH_TEST_GATE': 'true'}}]}}})})
        result = self.push(acknowledged, ('feature/c', source, stale), script=HOOK, acknowledge=stale)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HOST TESTS RAN', result.stderr)

    def test_the_stale_lock_text_is_the_one_the_bake_tool_prints(self):
        self.assertIn(check_bakes_push.OUT_OF_DATE, (ROOT / TOOL).read_text(encoding='utf-8'))

    def test_a_path_outside_ascii_is_unpacked_by_its_name(self):
        tool = STUB + 'assert (root / "docs/caf\\u00e9.txt").is_file(), sorted((root / "docs").iterdir())\n'
        named = self.commit({TOOL: tool, 'docs/caf\u00e9.txt': 'x\n'})
        self.assert_passes(self.push(('feature/x', named, self.base)), 'one')

    def test_a_removed_scene_is_checked(self):
        self.git('rm', '-q', SCENE)
        removed = self.commit({'note.txt': 'edited\n'})
        result = self.push(('feature/x', removed, self.base))
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_an_unreadable_range_refuses_the_push(self):
        result = self.push(('feature/x', self.base, '2' * 40))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Cannot inspect pushed range', result.stderr)

    def test_a_repository_without_the_bake_tool_is_not_checked(self):
        self.git('rm', '-q', TOOL)
        consumer = self.commit({SCENE: 'two\n'})
        self.assert_passes(self.push(('feature/x', consumer, self.base)))

    def test_the_hooks_own_repository_does_not_reach_the_check(self):
        good = self.commit({SCENE: 'two\n', LOCK: 'two\n'})
        git_dir = self.git('rev-parse', '--absolute-git-dir')
        result = self.push(('feature/x', good, self.base), script=HOOK, env={**os.environ, 'GIT_DIR': git_dir})
        self.assert_passes(result, 'two')


if __name__ == '__main__':
    unittest.main()

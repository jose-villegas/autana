"""The PR description scaffold fills what the diff shows and its check catches what is left."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / 'gates' / 'tests'))
import pr_body  # noqa: E402
from gate_tree import git  # noqa: E402


def mermaid_runs():
    node = shutil.which('node')
    return node is not None and subprocess.run(
        [node, str(pr_body.MERMAID_GATE), '--probe'], capture_output=True).returncode == 0


def math_runs():
    """check-math.mjs has its dependencies; CI installs them, so there a gap fails instead."""
    node = shutil.which('node')
    return bool(os.environ.get('CI')) or node is not None and (pr_body.REPO / 'scripts' / 'gates' / 'node_modules' / 'markdown-it').is_dir()


class Repo:
    """A scratch repository with `base` holding OLD_FILES and HEAD the edits."""

    def __init__(self, old, new, renames=()):
        self.dir = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.dir.name)
        git(self.path, 'init', '-q', '-b', 'feature/x')
        for name, text in old.items():
            self.write(name, text)
        git(self.path, 'add', '-A')
        git(self.path, 'commit', '-q', '-m', 'base', '--allow-empty')
        git(self.path, 'tag', 'base')
        for old_name, new_name in renames:
            (self.path / new_name).parent.mkdir(parents=True, exist_ok=True)
            git(self.path, 'mv', old_name, new_name)
        for name, text in new.items():
            if text is None:
                (self.path / name).unlink()
            else:
                self.write(name, text)
        git(self.path, 'add', '-A')
        git(self.path, 'commit', '-q', '-m', 'head')

    def write(self, name, text):
        (self.path / name).parent.mkdir(parents=True, exist_ok=True)
        (self.path / name).write_text(text, encoding='utf-8')

    def __enter__(self):
        self.patch = mock.patch.object(pr_body, 'REPO', self.path)
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()
        self.dir.cleanup()


class GroupTests(unittest.TestCase):
    def test_few_files_are_their_own_rows(self):
        self.assertEqual(list(pr_body.group(['a/b/c.c', 'd.md'])), ['`a/b/c.c`', '`d.md`'])

    def test_rows_never_exceed_the_limit(self):
        paths = [f'top{t}/mid{m}/f{f}.c' for t in range(3) for m in range(5) for f in range(4)]
        rows = pr_body.group(paths)
        self.assertLessEqual(len(rows), pr_body.MAX_ROWS)
        self.assertEqual(sorted(p for members in rows.values() for p in members), sorted(paths))

    def test_the_largest_directory_is_split_first(self):
        paths = [f'big/sub{s}/f{f}.c' for s in range(3) for f in range(5)] + ['small/a.c', 'small/b.c']
        self.assertEqual(list(pr_body.group(paths)), [
            '`big/sub0/` (5 files)', '`big/sub1/` (5 files)', '`big/sub2/` (5 files)',
            '`small/` (2 files)'])


class ScaffoldTests(unittest.TestCase):
    def test_change_fills_rows_lines_and_ticket(self):
        with Repo({'src/a.c': 'one\n'}, {'src/a.c': 'one\ntwo\n', 'docs/n.md': 'x\n'}):
            body = pr_body.scaffold('change', 'cvpg', 'base', None)
        self.assertIn('| `docs/n.md` | <!-- fill --> | <!-- fill --> |', body)
        self.assertIn('| `src/a.c` |', body)
        self.assertIn('**Lines:** +2 / −0 (net +2)', body)
        self.assertTrue(body.rstrip().endswith('Ticket: cvpg'))
        self.assertNotIn('<!-- block', body)

    def test_out_writes_utf8_whatever_the_shell(self):
        with Repo({'a.c': 'x\n'}, {'a.c': 'y\n'}) as repo:
            out = repo.path / 'body.md'
            self.assertEqual(pr_body.main(['new', '--ticket', 'autana-cvpg', '--base', 'base', '-o', str(out)]), 0)
            body = out.read_text(encoding='utf-8')
        self.assertIn('**Lines:** +1 / −1 (net +0)', body)
        self.assertTrue(body.rstrip().endswith('Ticket: cvpg'))

    def test_move_lists_renames_by_directory(self):
        old = {f'old/f{i}.c': f'body {i}\n' * 20 for i in range(3)}
        with Repo(old, {}, renames=[(f'old/f{i}.c', f'new/f{i}.c') for i in range(3)]):
            body = pr_body.scaffold('move', 'cvpg', 'base', None)
        self.assertIn('| `old/` (3 files) | `new/` |', body)
        self.assertIn('**Lines:** +0 / −0 (net +0)', body)

    def test_docs_counts_lines_and_words_on_both_sides(self):
        with Repo({'a.md': 'one two\nthree\n', 'gone.md': 'x\n'},
                  {'a.md': 'one\n', 'new.md': 'a b c\n', 'gone.md': None}):
            body = pr_body.scaffold('docs', 'cvpg', 'base', None)
        self.assertIn('| `a.md` | 2 lines, 3 words | 1 lines, 1 words |', body)
        self.assertIn('| `new.md` | — | 1 lines, 3 words |', body)
        self.assertIn('| `gone.md` | 1 lines, 1 words | — |', body)

    def test_perf_tabulates_comparison_rows(self):
        comparison = {'label_a': 'main', 'label_b': 'pr', 'incomplete': False, 'rows': {
            'r3d/frame': {'a': 1000.0, 'b': 900.0, 'ratio': 0.9, 'verdict': 'improved'},
            'sand/step': {'a': 50.0, 'b': None, 'ratio': None, 'verdict': 'not measured'}}}
        with Repo({'a.c': 'x\n'}, {'a.c': 'y\n'}) as repo:
            (repo.path / 'out').mkdir()
            (repo.path / 'out' / 'comparison.json').write_text(json.dumps(comparison))
            body = pr_body.scaffold('perf', 'cvpg', 'base', repo.path / 'out')
        self.assertIn('| Row | main us | pr us | Change | Verdict |', body)
        self.assertIn('| `r3d/frame` | 1000 | 900 | -10.0% | improved |', body)
        self.assertIn('| `sand/step` | 50 | n/a | n/a | not measured |', body)


SLUG = 'owner/repo'


def raw(rev, path):
    return f'https://github.com/{SLUG}/blob/{rev}/{path}?raw=true'


class ImageTests(unittest.TestCase):
    def test_a_changed_image_shows_before_and_after(self):
        with Repo({'docs/shots/a.png': 'old\n'}, {'docs/shots/a.png': 'new\n'}), \
                mock.patch.object(pr_body, 'repo_slug', return_value=SLUG):
            body = pr_body.scaffold('change', 'cvpg', 'base', None)
            base = pr_body.git('rev-parse', 'base').strip()
            head = pr_body.git('rev-parse', 'HEAD').strip()
        self.assertIn('| Before | After |', body)
        self.assertIn(f'| ![a.png]({raw(base, "docs/shots/a.png")}) | ![a.png]({raw(head, "docs/shots/a.png")}) |', body)

    def test_an_added_image_shows_alone(self):
        with Repo({'a.c': 'x\n'}, {'docs/shots/b.png': 'new\n'}), \
                mock.patch.object(pr_body, 'repo_slug', return_value=SLUG):
            body = pr_body.scaffold('change', 'cvpg', 'base', None)
            head = pr_body.git('rev-parse', 'HEAD').strip()
        self.assertIn(f'![b.png]({raw(head, "docs/shots/b.png")})', body)
        self.assertNotIn('\n| Before | After |', body)

    def test_a_branch_without_images_adds_none(self):
        with Repo({'a.c': 'x\n'}, {'a.c': 'y\n'}):
            body = pr_body.scaffold('change', 'cvpg', 'base', None)
        self.assertNotIn('![', body)

    def test_changed_images_without_one_in_the_body_fail(self):
        text = 'Redraws the panel.\n\nTicket: cvpg\n'
        with Repo({'docs/shots/a.png': 'old\n'}, {'docs/shots/a.png': 'new\n'}):
            problems = pr_body.check(text, base='base')
            self.assertTrue(any(p.startswith('images:') for p in problems), problems)
            shown = text.replace('panel.', 'panel.\n\n![a](https://example.com/a.png)')
            self.assertEqual(pr_body.check(shown, base='base'), [])

    def test_an_image_github_does_not_draw_does_not_count(self):
        with Repo({'docs/shots/a.png': 'old\n'}, {'docs/shots/a.png': 'new\n'}):
            for hidden in ('<!-- ![a](u) -->', '```\n![a](u)\n```'):
                problems = pr_body.check(f'Redraws.\n\n{hidden}\n\nTicket: cvpg\n', base='base')
                self.assertTrue(any(p.startswith('images:') for p in problems), hidden)
            for drawn in ('![a][shot]\n\n[shot]: u', '<details><summary>Shot</summary>\n\n![a](u)\n</details>'):
                self.assertEqual(pr_body.check(f'Redraws.\n\n{drawn}\n\nTicket: cvpg\n', base='base'), [], drawn)

    def test_upper_case_and_renamed_into_images_count(self):
        with Repo({'notes/a.txt': 'shot\n' * 20}, {'docs/B.PNG': 'new\n'},
                  renames=[('notes/a.txt', 'docs/a.png')]):
            _, files = pr_body.changed_files('base')
        self.assertEqual(sorted(pr_body.image_changes(files)), [(None, 'docs/B.PNG'), (None, 'docs/a.png')])

    def test_images_past_the_limit_fold_into_details(self):
        new = {f'docs/{i}.png': f'{i}\n' for i in range(pr_body.MAX_IMAGES + 2)}
        with Repo({'a.c': 'x\n'}, new), mock.patch.object(pr_body, 'repo_slug', return_value=SLUG):
            body = pr_body.scaffold('change', 'cvpg', 'base', None)
        self.assertEqual(body.count('!['), pr_body.MAX_IMAGES)
        self.assertIn('<details><summary>2 more changed images</summary>', body)

    def test_without_a_base_images_are_not_asked_for(self):
        with Repo({'docs/shots/a.png': 'old\n'}, {'docs/shots/a.png': 'new\n'}):
            self.assertEqual(pr_body.check('Redraws the panel.\n\nTicket: cvpg\n'), [])


class ProseTests(unittest.TestCase):
    def test_tables_code_images_and_details_are_not_prose(self):
        body = ('One two three.\n\n| a b c | d e f |\n|---|---|\n\n```sh\nx y z\n```\n\n'
                '![alt text](u)\n\n<details><summary>Runs</summary>\n\nmany words here\n</details>\n\n'
                '<!-- a comment -->\n\nTicket: cvpg\n')
        self.assertEqual(pr_body.prose_words(body), 3)

    def test_shapes_github_folds_or_draws_as_code_are_not_prose(self):
        shapes = {
            'details open': '<details open><summary>Runs</summary>\n\nfour words in here\n</details>',
            'nested details': '<details>\n<details>inner words</details>\nouter tail words\n</details>',
            'tilde fence': '~~~\nx y z\n~~~',
            'long fence': '````md\n```\nx y z\n```\n````',
            'pipe-less table': 'a b | c d\n--- | ---\ne f | g h',
            'reference definition': '![shot][s]\n\n[s]: https://example.com/s.png',
        }
        for name, shape in shapes.items():
            self.assertEqual(pr_body.prose_words(f'One.\n\n{shape}\n\nTicket: cvpg\n'), 1, name)

    def test_a_paragraph_glued_to_a_table_is_prose(self):
        body = 'One two three.\n| a b | c d |\n|---|---|\n| e f | g h |\n\nTicket: cvpg\n'
        self.assertEqual(pr_body.prose_words(body), 3)

    def test_prose_over_the_limit_fails(self):
        long = ' '.join(['word'] * (pr_body.MAX_PROSE_WORDS + 1))
        problems = pr_body.check(f'{long}\n\nTicket: cvpg\n')
        self.assertTrue(any(p.startswith('prose:') for p in problems), problems)
        folded = f'Short.\n\n<details><summary>Evidence</summary>\n\n{long}\n</details>\n\nTicket: cvpg\n'
        self.assertEqual(pr_body.check(folded), [])


class TicketTests(unittest.TestCase):
    def test_branch_segment_the_backlog_knows(self):
        known = {'ks4hn': '[{"id": "autana-ks4hn"}]'}

        def bd(command, **_):
            segment = command[2]
            return subprocess.CompletedProcess(command, 0 if segment in known else 1,
                                               known.get(segment, ''), '')

        with mock.patch.object(pr_body, 'git', return_value='feature/ks4hn-hash\n'), \
                mock.patch.object(pr_body.shutil, 'which', return_value='bd'), \
                mock.patch.object(pr_body.subprocess, 'run', side_effect=bd):
            self.assertEqual(pr_body.ticket_from_branch(), 'ks4hn')

    def test_no_backlog_means_no_guess(self):
        with mock.patch.object(pr_body, 'git', return_value='feature/ks4hn-hash\n'), \
                mock.patch.object(pr_body.shutil, 'which', return_value=None):
            self.assertIsNone(pr_body.ticket_from_branch())


class CheckTests(unittest.TestCase):
    def test_a_filled_body_passes(self):
        self.assertEqual(pr_body.check('Does a thing.\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\nTicket: cvpg\n'), [])

    def test_template_as_is_fails_on_every_marker_and_the_ticket(self):
        problems = pr_body.check(pr_body.TEMPLATE.read_text(encoding='utf-8'))
        self.assertEqual(sum('unfilled marker' in p for p in problems), 5)
        self.assertTrue(any(p.startswith('ticket:') for p in problems))

    @unittest.skipUnless(mermaid_runs(), 'no mermaid-cli to render with')
    def test_a_broken_diagram_fails(self):
        good = 'Text.\n\n```mermaid\nflowchart LR\n  a --> b\n```\n\nTicket: cvpg\n'
        self.assertEqual(pr_body.check(good), [])
        problems = pr_body.check(good.replace('a --> b', 'a --> (('))
        self.assertTrue(any(p.startswith('mermaid:') for p in problems), problems)

    @unittest.skipUnless(math_runs(), 'no markdown-it and MathJax to parse with')
    def test_a_code_fence_that_never_closes_fails(self):
        # #1523's body after a text replace joined its diagram's last line to the next paragraph.
        good = 'Text.\n\n```c\nint x;\n```\n\nMore text.\n\nTicket: cvpg\n'
        self.assertEqual(pr_body.check(good), [])
        problems = pr_body.check(good.replace('int x;\n```\n\n', 'int x;'))
        self.assertTrue(any(p.startswith('markdown:') and 'never closes' in p for p in problems), problems)

    @unittest.skipUnless(math_runs(), 'no markdown-it and MathJax to parse with')
    def test_a_formula_github_cannot_render_fails(self):
        good = 'Cost grows as $O(n^2)$ here.\n\nTicket: cvpg\n'
        self.assertEqual(pr_body.check(good), [])
        for broken in ('$\\frac{1}{$', '$\\notamacro x$', '$\\operatorname{f}$'):
            problems = pr_body.check(good.replace('$O(n^2)$', broken))
            self.assertTrue(any(p.startswith('markdown:') for p in problems), (broken, problems))


if __name__ == '__main__':
    unittest.main()

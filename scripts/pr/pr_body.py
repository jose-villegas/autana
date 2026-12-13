"""Scaffold and check a pull request description.

  pr_body.py new [--kind change|move|perf|docs] [--ticket ID] [--base REF] [--perf DIR] [-o FILE]
  pr_body.py check BODY_FILE [--base REF]

`new` prints .github/pull_request_template.md with its block slot replaced by
the kind's table and its Ticket line filled. Everything the branch already
shows is derived: the changed parts from the diff against the merge base of
--base (default origin/main), renames, line counts, document sizes, the images
it adds or changes (before and after) and, for perf, the rows of
perf_compare's comparison.json in --perf DIR. The ticket is --ticket, else the
first segment of the branch name that the backlog (`bd`) knows. What the diff
cannot say is left as a `<!-- fill -->` marker.

`check` passes when no marker is left, the prose stays within MAX_PROSE_WORDS,
the Ticket line passes scripts/gates/check-pr-ticket.sh, every code fence
closes and every formula renders under scripts/gates/check-math.mjs, and every
mermaid block renders under scripts/gates/check-mermaid.mjs, and a branch that
adds or changes an image since --base (default origin/main) shows one. CI runs it on the
description as GitHub holds it.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
PERF_TOOLS = REPO / 'launcher' / 'tools' / 'perf'
TEMPLATE = REPO / '.github' / 'pull_request_template.md'
TICKET_GATE = REPO / 'scripts' / 'gates' / 'check-pr-ticket.sh'
MERMAID_GATE = REPO / 'scripts' / 'gates' / 'check-mermaid.mjs'
MATH_GATE = REPO / 'scripts' / 'gates' / 'check-math.mjs'
KINDS = ('change', 'move', 'perf', 'docs')
# Above this many rows a table stops being read at a glance, so changed files
# are grouped by ever shorter directory prefixes until the rows fit.
MAX_ROWS = 8
# A description is read in under a minute. Its prose gets half of that, at about
# 240 words a minute; its tables and images get the other half. Code, comments
# and <details> are not read on the way through, so they do not count.
MAX_PROSE_WORDS = 120
# Changed images past this many are folded into a list, so the page stays short.
MAX_IMAGES = 4
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
IMAGE = re.compile(r'!\[[^\]]*\](\([^)]+\)|\[[^\]]*\])|<img\b', re.I)
COMMENT = re.compile(r'<!--.*?-->', re.S)
# A fence closes on the same character, at least as many times.
FENCE = re.compile(r'^ {0,3}((`|~)\2{2,}).*?^ {0,3}\1\2*[ \t]*$', re.S | re.M)
DETAILS_TAG = re.compile(r'<(/?)details\b[^>]*>', re.I)
TABLE_RULE = re.compile(r'^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$')
LINK_DEFINITION = re.compile(r'^\[[^\]]+\]:\s*\S+')
FILL = '<!-- fill -->'
MARKER = re.compile(r'<!-- (fill|block)\b')
BLOCK_LINE = re.compile(r'^<!-- block\b.*-->$', re.M)
TICKET_LINE = re.compile(r'^Ticket:.*$', re.M)


def git(*args):
    return subprocess.run(['git', *args], cwd=REPO, check=True, capture_output=True,
                          text=True, encoding='utf-8').stdout


def changed_files(base):
    """(added, deleted, old path, new path, status letter) per file between the
    merge base and HEAD. --raw gives the status, --numstat the counts, in the
    same order."""
    merge_base = git('merge-base', base, 'HEAD').strip()
    fields = git('diff', '--raw', '--numstat', '-z', '-M', merge_base, 'HEAD').split('\0')
    statuses = []
    index = 0
    while fields[index].startswith(':'):
        statuses.append(fields[index].split()[-1][0])
        index += 3 if statuses[-1] == 'R' else 2
    files = []
    for status in statuses:
        added, deleted, path = fields[index].split('\t')
        index += 1
        if path:
            old = new = path
        else:
            old, new = fields[index], fields[index + 1]
            index += 2
        files.append((0 if added == '-' else int(added), 0 if deleted == '-' else int(deleted),
                      old, new, status))
    return merge_base, files


def prefix(path, depth):
    """The row a path falls in when rows reach `depth` directories: a directory, or the file."""
    parts = PurePosixPath(path).parts
    return parts[:depth] if len(parts) > depth else parts


def group(paths):
    """Map each row label to its paths: top-level directories first, then the
    largest row is split into its subdirectories while the rows fit MAX_ROWS."""
    rows = {}
    for path in paths:
        rows.setdefault((prefix(path, 1), 1), []).append(path)
    while True:
        open_rows = [key for key in rows
                     if any(len(PurePosixPath(path).parts) > key[1] for path in rows[key])]
        if not open_rows:
            break
        # Rows tied for largest split together, so equal parts get equal detail.
        largest = max(len(rows[key]) for key in open_rows)
        split = [key for key in open_rows if len(rows[key]) == largest]
        children = {}
        for key in split:
            for path in rows[key]:
                children.setdefault((prefix(path, key[1] + 1), key[1] + 1), []).append(path)
        if len(rows) - len(split) + len(children) > MAX_ROWS:
            break
        for key in split:
            del rows[key]
        rows.update(children)
    labels = {}
    for (parts, _), members in sorted(rows.items()):
        if len(members) == 1:
            labels[f'`{members[0]}`'] = members
        else:
            labels[f'`{"/".join(parts)}/` ({len(members)} files)'] = members
    return labels


def lines_row(files):
    added = sum(f[0] for f in files)
    deleted = sum(f[1] for f in files)
    return f'**Lines:** +{added} / −{deleted} (net {added - deleted:+d})'


def change_table(files):
    rows = ['| Piece | Before | After |', '|---|---|---|']
    rows += [f'| {label} | {FILL} | {FILL} |' for label in group([f[3] for f in files])]
    return rows


def move_table(files):
    moved = [f for f in files if f[4] == 'R']
    pairs = {}
    for _, _, old, new, _ in moved:
        key = (str(PurePosixPath(old).parent), str(PurePosixPath(new).parent))
        pairs.setdefault(key, []).append((old, new))
    rows = ['| From | To |', '|---|---|']
    for (old_dir, new_dir), members in sorted(pairs.items()):
        if len(members) == 1:
            rows.append(f'| `{members[0][0]}` | `{members[0][1]}` |')
        else:
            rows.append(f'| `{old_dir}/` ({len(members)} files) | `{new_dir}/` |')
    rest = [f for f in files if f[4] != 'R']
    return rows + ([''] + change_table(rest) if rest else [])


def size(rev, path):
    shown = subprocess.run(['git', 'show', f'{rev}:{path}'], cwd=REPO, capture_output=True,
                           text=True, encoding='utf-8')
    if shown.returncode:
        return '—'
    return f'{len(shown.stdout.splitlines())} lines, {len(shown.stdout.split()):,} words'


def docs_table(merge_base, files):
    rows = ['| File | Before | After |', '|---|---|---|']
    for _, _, old, new, _ in files:
        if new.endswith('.md'):
            label = f'`{new}`' if old == new else f'`{new}` (was `{old}`)'
            rows.append(f'| {label} | {size(merge_base, old)} | {size("HEAD", new)} |')
    rest = [f for f in files if not f[3].endswith('.md')]
    return rows + ([''] + change_table(rest) if rest else [])


def perf_table(perf_dir):
    # perf_compare owns comparison.json; imported only here, since it brings the board tooling.
    sys.path.insert(0, str(PERF_TOOLS))
    import perf_compare
    comparison = json.loads((Path(perf_dir) / 'comparison.json').read_text(encoding='utf-8'))
    return perf_compare.pr_table(comparison) + [
        '', '| Goal | Old | New |', '|---|---:|---:|', f'| {FILL} | {FILL} | {FILL} |']


def is_image(path):
    return path.lower().endswith(IMAGE_SUFFIXES)


def image_changes(files):
    """(old path or None, new path) for each image the files add or change."""
    return [(old if status != 'A' and is_image(old) else None, new)
            for _, _, old, new, status in files if status in 'AMR' and is_image(new)]


def repo_slug():
    """owner/name of the origin remote on GitHub."""
    url = git('remote', 'get-url', 'origin').strip()
    return re.sub(r'\.git$', '', re.split(r'github\.com[:/]', url)[-1])


def image_block(merge_base, files):
    images = image_changes(files)
    if not images:
        return []
    slug = repo_slug()
    head = git('rev-parse', 'HEAD').strip()

    def shown(rev, path):
        return f'![{PurePosixPath(path).name}](https://github.com/{slug}/blob/{rev}/{path}?raw=true)'

    first, rest = images[:MAX_IMAGES], images[MAX_IMAGES:]
    changed = [(old, new) for old, new in first if old]
    blocks = [['| Before | After |', '|---|---|'] + [
        f'| {shown(merge_base, old)} | {shown(head, new)} |' for old, new in changed]] if changed else []
    blocks += [[shown(head, new)] for old, new in first if not old]
    if rest:
        blocks.append([f'<details><summary>{len(rest)} more changed images</summary>', '',
                       ', '.join(f'`{new}`' for _, new in rest), '', '</details>'])
    lines = []
    for block in blocks:
        lines += ([''] if lines else []) + block
    return lines


def ticket_from_branch():
    branch = git('rev-parse', '--abbrev-ref', 'HEAD').strip()
    bd = shutil.which('bd')
    if bd is None:
        return None
    for segment in re.split(r'[/-]', branch):
        shown = subprocess.run([bd, 'show', segment, '--json'], capture_output=True, text=True,
                               encoding='utf-8')
        if shown.returncode:
            continue
        try:
            issues = json.loads(shown.stdout)
        except json.JSONDecodeError:
            continue
        issue = issues[0] if isinstance(issues, list) and issues else issues
        if isinstance(issue, dict) and issue.get('id') in (segment, f'autana-{segment}'):
            return segment
    return None


def scaffold(kind, ticket, base, perf_dir):
    merge_base, files = changed_files(base)
    if kind == 'move':
        block = move_table(files)
    elif kind == 'docs':
        block = docs_table(merge_base, files)
    elif kind == 'perf':
        block = perf_table(perf_dir) + [''] + change_table(files)
    else:
        block = change_table(files)
    block += ['', lines_row(files)]
    images = image_block(merge_base, files)
    if images:
        block += [''] + images
    body = TEMPLATE.read_text(encoding='utf-8')
    body = BLOCK_LINE.sub(lambda _: '\n'.join(block), body, count=1)
    return TICKET_LINE.sub(lambda _: f'Ticket: {ticket}', body, count=1)


def run_gate(command, body, label):
    program = shutil.which(command[0])
    if program is None:
        return [f'{label}: `{command[0]}` is not on PATH, so this check cannot run']
    result = subprocess.run([program, *command[1:]], input=body, capture_output=True, text=True, encoding='utf-8')
    if result.returncode == 0:
        return []
    # The gates print what failed on stdout and a missing dependency on stderr.
    return [f'{label}: {(result.stdout + result.stderr).strip()}']


def without_details(text):
    """text with every <details> block cut out, nested ones whole."""
    kept, depth, start = [], 0, 0
    for tag in DETAILS_TAG.finditer(text):
        if not tag.group(1):
            if depth == 0:
                kept.append(text[start:tag.start()])
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                start = tag.end()
    if depth == 0:
        kept.append(text[start:])
    return ''.join(kept)


def shown_text(body):
    """What GitHub draws as text: no comments and no code."""
    return FENCE.sub('', COMMENT.sub('', body))


def prose_words(body):
    """Words a reader must read: lines outside tables, code, images, comments and <details>."""
    words = 0
    for block in re.split(r'\n\s*\n', without_details(shown_text(body))):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        # A table may follow a paragraph with no blank line: it starts at the
        # header just above its rule, and the lines before that stay prose.
        rule = next((index for index, line in enumerate(lines)
                     if '|' in line and TABLE_RULE.match(line)), None)
        if rule is not None:
            lines = lines[:max(rule - 1, 0)]
        words += sum(len(line.split()) for line in lines
                     if not line.startswith(('|', 'Ticket:')) and not IMAGE.fullmatch(line)
                     and not LINK_DEFINITION.match(line))
    return words


def check(body, base=None):
    """Problems with a description, empty when it is ready. With base, a branch
    that adds or changes an image must show one."""
    problems = [f'line {number}: unfilled marker: {line.strip()}'
                for number, line in enumerate(body.splitlines(), 1) if MARKER.search(line)]
    words = prose_words(body)
    if words > MAX_PROSE_WORDS:
        problems.append(f'prose: {words} words outside tables, code, images and <details> '
                        f'(limit {MAX_PROSE_WORDS}); fold evidence into a <details> block')
    if base and image_changes(changed_files(base)[1]) and not IMAGE.search(shown_text(body)):
        problems.append('images: the branch adds or changes images but the description shows none; '
                        '`pr_body.py new` writes their before/after table')
    problems += run_gate(['sh', str(TICKET_GATE)], body, 'ticket')
    problems += run_gate(['node', str(MATH_GATE), '--stdin', 'PR description'], body, 'markdown')
    # Passes a body without diagrams before it looks for a mermaid-cli.
    problems += run_gate(['node', str(MERMAID_GATE), '--stdin', 'PR description'], body, 'mermaid')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    new = commands.add_parser('new', help='print a scaffolded description')
    new.add_argument('--kind', choices=KINDS, default='change')
    new.add_argument('--ticket', help='backlog id; default: from the branch name')
    new.add_argument('--base', default='origin/main')
    new.add_argument('--perf', metavar='DIR', help="perf_compare's --out directory (kind perf)")
    new.add_argument('--out', '-o', type=Path, help='write the description here as UTF-8; default: stdout')
    checked = commands.add_parser('check', help='fail on markers, a bad Ticket line, too much prose, missing images, an unclosed fence or a broken formula or diagram')
    checked.add_argument('body', type=Path)
    checked.add_argument('--base', default='origin/main',
                         help='require an image when the branch adds or changes one since its merge base with this (default origin/main)')
    args = parser.parse_args(argv)

    if args.command == 'check':
        # utf-8-sig: Windows PowerShell 5.1 writes a byte order mark.
        problems = check(args.body.read_text(encoding='utf-8-sig'), args.base)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0

    if args.kind == 'perf' and not args.perf:
        parser.error('--kind perf needs --perf DIR')
    ticket = args.ticket or ticket_from_branch()
    if not ticket:
        parser.error('no backlog id found in the branch name; pass --ticket')
    ticket = ticket.removeprefix('autana-')
    body = scaffold(args.kind, ticket, args.base, args.perf)
    if args.out:
        args.out.write_text(body, encoding='utf-8')
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stdout.write(body)
    return 0


if __name__ == '__main__':
    sys.exit(main())

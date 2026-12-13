# Pull request descriptions

A description is read in under a minute: a paragraph saying what changes and why, one table, a screenshot of anything a person sees change, a diagram only when there is a sequence or dependency, and a last line `Ticket: <id>` naming the backlog ticket. Evidence a reviewer may want but a reader does not, such as run ids, sweeps and mutant results, goes in a `<details>` block. [`.github/pull_request_template.md`](../../.github/pull_request_template.md) holds that layout, and the GitHub form opens with it.

`scripts/pr/pr_body.py new` prints the template with its table filled from the branch, so only the paragraph, the table cells and the diagram are left to write:

```sh
python scripts/pr/pr_body.py new --kind change -o body.md
python scripts/pr/pr_body.py check body.md && gh pr create --body-file body.md
```

| Kind | For | Table it fills |
|---|---|---|
| `change` (default) | features, fixes, tooling, bakes | `Piece \| Before \| After`, a row per changed area |
| `move` | renames, splits, moves | `From \| To` from git's rename detection, then `change` rows for the rest |
| `perf` | timing work and goal changes | perf_compare's rows from `--perf <its --out dir>`, a `Goal \| Old \| New` row, then `change` rows |
| `docs` | documentation | `File \| Before \| After` in lines and words, then `change` rows for the rest |

- **Rows:** changed files are grouped by top-level directory, and the largest groups are split into subdirectories while the table stays within `MAX_ROWS` rows (set in `scripts/pr/pr_body.py`).
- **Lines:** every kind ends its table with the added, removed and net line counts against the merge base of `--base` (default `origin/main`).
- **Ticket:** `--ticket <id>`, else the first segment of the branch name (`feature/ks4hn-hash` → `ks4hn`) that `bd show` finds. Without either, `new` stops and asks for `--ticket`.
- **Images:** each image the branch adds or changes (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, any case) is shown, a changed one as a `Before | After` row from the merge base and `HEAD`; past `MAX_IMAGES` the rest are listed in a `<details>` block. The links point at the commits on GitHub, so they show once the branch is pushed. Move each next to the sentence it illustrates.
- **Unfilled parts** stay as HTML comments starting with `fill`, which GitHub renders as nothing; a leftover `block` comment also fails `check`.

`check` fails on what GitHub would show broken, or too long to read in a minute:

| Fails on | Found by |
|---|---|
| a marker left in | `pr_body.py` |
| more than `MAX_PROSE_WORDS` words outside tables, code, images, comments and `<details>` (half a minute of reading) | `pr_body.py` |
| a branch that adds or changes an image since `--base` (default `origin/main`) but draws none outside comments and code | `pr_body.py` |
| a Ticket line it rejects | [`scripts/gates/check-pr-ticket.sh`](../../scripts/gates/check-pr-ticket.sh) |
| a code fence that never closes, so the rest shows as code | [`check-math.mjs`](Math-Formulas.md) |
| a formula GitHub's MathJax cannot render | [`check-math.mjs`](Math-Formulas.md) |
| a ```` ```mermaid ```` block that does not render | [`check-mermaid.mjs`](Mermaid-Diagrams.md) |

It needs Node and `npm ci --prefix scripts/gates`, and for a diagram `npm ci --prefix scripts/gates/mermaid`; a missing one fails the check. The PR ticket job in `.github/workflows/branch-name.yml` runs `check` on the description as GitHub holds it, again after every edit.

## Run the pull request's gates locally

The runner reads the gate commands from `.github/workflows`, in workflow and
step order. List them first, then save a separate log for each step:

```sh
python scripts/ci/local_gates.py list
python scripts/ci/local_gates.py run --out build/local-gates --base origin/main
python scripts/ci/local_gates.py run --out build/local-gates --tier rel,dev,diag
```

| Tier | Selection |
|---|---|
| `host` | Default when `--tier` is omitted; includes container gates using the local ESP-IDF environment |
| `rel`, `dev`, `diag` | Selected with `--tier`; builds the variant before its gates |
| `qemu` | Selected with `--tier qemu`; needs the patched emulator |

`--tier` selects exactly the listed tiers. Builds run incrementally. Each
job's `RUNNER_TEMP` is removed when the run ends, as on a hosted runner; only
the step logs stay under `--out`.
Unselected tiers print `NOT RUN` and never count as passing. Steps use their
workflow shell. ESP-IDF gates need the pinned local toolchain.

The exclusion reasons live in `OUT_OF_SCOPE` in
[`local_gates.py`](../../scripts/ci/local_gates.py). Host-wide installs are
printed and skipped; checkout-local dependency installs run.

With `GH_TOKEN` or `gh auth token`, CI's input manifests select affected jobs.
Changes include the working tree and untracked files from the merge-base.
`--base` takes a remote branch such as `origin/main`. Missing manifests or
credentials run the jobs and print why.

A failing gate or an unmapped workflow step returns failure. If a command or
Python module is missing, the runner prints skipped install commands from
that job beside the failing log path.

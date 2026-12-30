# Generated Files

Some files in this repository are written by a script rather than by hand:
C headers (icon tables, palettes, curves, baked layouts) and SVG charts. Each
one is checked in beside the code or document that reads it, and opens with
a banner saying so and giving the command that writes it:

```c fragment
/*
 * GENERATED FILE - do not edit.
 *
 *     python tools/gen/gen_zeta_curve.py > main/boot/boot_anim_curve.h
 */
```

`scripts/gates/check_generated_files.py` reruns every banner's command and
fails if the output is not byte for byte the file in the tree. CI runs it on
every pull request, in the Comment Rules workflow. Run it yourself before you
push a change to a generator or to one of its inputs:

```sh
python scripts/gates/check_generated_files.py
python scripts/gates/check_generated_files.py launcher/main/boot/boot_anim_curve.h
```

It prints `ok` or `FAIL` per file, and for a file that differs, the first
lines of the difference. To fix one, run the command in its banner and
commit the result.

The [generators' README](../../launcher/tools/gen/README.md) and each app's
`tools/README.md` hold a table of their generated files, each one's
generator, the folder it runs in and its command, written from the banners.
`--check-table` fails when a table is stale, running no banner; each table's
marker names it, so the generated-document gate runs it. Add `--write-table`
to rewrite them whenever a banner is added, changed or removed.

## What the gate reads from a banner

- **Which files are generated.** Every file git tracks with
  `GENERATED FILE - do not edit.` in its first five lines. There is no list
  to keep up to date: add the banner and the file is checked.
- **The command.** The first non-blank line after the marker, written the
  way you would type it. A script ending in `.py` runs under the Python
  that runs the gate, and one ending in `.sh` under `sh`, so the same banner
  works on Windows and Linux. In an XML comment banner (an SVG), where
  `--` is not allowed, the hyphens are written `&#45;` and the gate
  decodes character references before running it.
- **Where it runs.** From the nearest folder above the file that holds the
  command's script. Most banners are written from `launcher/`.
- **Where the output goes.** The command names the file itself, either as
  `> path` at the end (the gate reads standard output) or as an argument
  (the gate substitutes a path in a temporary folder). The tracked file is
  never written. A Windows console's CRLF line endings count as LF, as git
  stores them.

## When a file cannot be regenerated

The gate fails a banner whose command cannot run from the repository: an
input written as a `<placeholder>`, a script that is not there, or a
command that does not name the file it is in as its output. A file built
once from something the repository does not keep, such as a device
screenshot, is a committed fixture instead: its comment says where it came
from, and it carries no banner.

The formatter, the comment-length rule and the style audit skip every file
the banner marks, since the generator, not a person, decides their form.

## Measurements in a document

A measurement is written by a script, from data the repository keeps, into a
marked block
([`generated_blocks.py`](../../launcher/tools/render/generated_blocks.py)).
The text around it says what to look at and repeats no number, so it stays
true when the block is refreshed.

[`check_doc_measurements.py`](../../scripts/gates/check_doc_measurements.py)
fails a pull request that types one into a line it adds:

| Typed | Why it fails |
|---|---|
| A time or a frame rate with a fraction | Constants are whole; a fraction was measured |
| A time, a frame rate or a size after "about", "~" or the like | It is an estimate |
| A board's name | The capture names the board |

Code spans, fences and lines that only moved are not read. A measurement typed
as a whole number passes, because it reads like a constant: a reviewer has to
catch it. `--all` lists what is already on the pages.

## Usage examples

[`examples_doc.py`](../../launcher/tools/gen/examples_doc.py) embeds every tracked
`.c` or `.toml` file below an `<area>_examples` folder in a matching code
fence. The document declares `<area>-<name>-example`, using the file stem
for `<name>` and hyphens for its underscores and dots.

| Source | Block |
|---|---|
| `input_examples/touch.c` | `input-touch-example` |
| `ui_examples/screens/settings.c` | `ui-settings-example` |
| `anim_examples/path.keys.toml` | `anim-path-keys-example` |

```sh
python launcher/tools/gen/examples_doc.py
python launcher/tools/gen/examples_doc.py --check
```

The check rejects stale bodies, missing owners, duplicate names, and blocks
naming its check command that have no example file.
Each block names this check command for `check_doc_generated.py` to run in CI.

`declaration-<function>` copies the prototype from its tracked header under
`launcher/` (`_` becomes `-`), in a C fence with its layout and no doc comment.
The check names functions declared in zero or several headers.

A `c`, `h` or `cpp` fence outside a generated block is marked `` ```c fragment ``; otherwise embed an example
file or a declaration block. `--check` rejects an unmarked one.

"""Help text laid out for an 80-column terminal the way `adb help` lays
out its own: lowercase `section:` titles, entries one space in, and each
entry's text in a column, or under the entry when the entry is too wide."""

import textwrap

WIDTH = 80
INDENT = " "
# The widest entry whose text still fits beside it, one space before
# the text.
COLUMN = 24
# Where an entry's text starts when the entry is wider than COLUMN.
BELOW = " " * 5


def wrap(text, first, rest):
    """`text` wrapped to WIDTH, the first line led by `first`, the others
    by `rest`. Words stay whole, so `--flag` and `<path:line>` never split."""
    return textwrap.wrap(text, WIDTH, initial_indent=first, subsequent_indent=rest,
                         break_on_hyphens=False, break_long_words=False)


def rows(pairs):
    """(entry, text) pairs: the text beside its entry, wrapped under its own
    column; past COLUMN, the entry on its own lines (wrapped under its
    arguments) and the text below it."""
    beside = " " * (len(INDENT) + COLUMN + 1)
    lines = []
    for entry, text in pairs:
        if len(entry) <= COLUMN:
            lines += wrap(text, f"{INDENT}{entry:<{COLUMN}} ", beside) if text else [INDENT + entry]
            continue
        lines += wrap(entry, INDENT, INDENT + " " * (len(entry.split()[0]) + 1))
        lines += wrap(text, BELOW, BELOW)
    return lines


def section(title, pairs):
    """A `title:` line, then its rows."""
    return [f"{title}:", *rows(pairs)]

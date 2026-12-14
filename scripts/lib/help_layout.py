"""Help text laid out for an 80-column terminal: wrapped paragraphs and
two-column rows whose text hangs under its own column."""

import textwrap

WIDTH = 80
# The gap between a row's term and its text.
GAP = 2


def wrap(text, first, rest):
    """`text` wrapped to WIDTH, the first line led by `first`, the others
    by `rest`. Words stay whole, so `--flag` and `<path:line>` never split."""
    return textwrap.wrap(text, WIDTH, initial_indent=first, subsequent_indent=rest,
                         break_on_hyphens=False, break_long_words=False)


def rows(pairs, indent="  "):
    """(term, text) pairs as two columns, the text wrapped under its own
    column; the column is as wide as the widest term."""
    column = max(len(term) for term, _ in pairs)
    hang = " " * (len(indent) + column + GAP)
    return [line for term, text in pairs
            for line in wrap(text, f"{indent}{term:<{column}}{' ' * GAP}", hang)]

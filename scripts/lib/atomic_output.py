"""Publish complete files by renaming a sibling on the same filesystem."""
from contextlib import contextmanager
import os
from pathlib import Path
import uuid


@contextmanager
def atomic_output(path, *, binary=False, newline=None):
    """Yield a UTF-8 or binary stream and replace path only on successful close."""
    path = Path(path)
    partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    stream = partial.open("xb") if binary else partial.open("x", encoding="utf-8", newline=newline)
    try:
        with stream:
            yield stream
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

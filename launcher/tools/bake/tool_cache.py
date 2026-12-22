"""Command-line cache for stage digests. Hash the search trees, including
untracked files: a new module or header can win a lookup before an old one.
The index supplies tracked names and submodule commits in checkouts and exports.
"""

import functools
import hashlib
import json
import os
import subprocess
import sys


ROOTS = ("launcher/tools", "launcher/main", "launcher/packages", "launcher/components",
         "scripts/lib", "scripts/gates")
SUFFIXES = (".py", ".h", ".hpp", ".c", ".cc", ".cpp", ".inc", ".txt", ".toml", ".json", ".projbuild")
enabled = False


def fail(error):
    raise error


def fingerprint(root, index):
    from bake.bake import digest

    modules = root / ".gitmodules"
    files = {str(modules): hashlib.sha256(modules.read_bytes()).hexdigest()}
    for folder in ROOTS:
        base = root / folder
        if not base.exists():
            continue
        for directory, dirs, names in os.walk(base, onerror=fail):
            dirs[:] = [name for name in dirs if name not in ("__pycache__", "node_modules")]
            for name in dirs:
                path = os.path.join(directory, name)
                if os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path)):
                    raise OSError("linked tool directory")
            for name in names:
                if name.lower().endswith(SUFFIXES):
                    path = os.path.join(directory, name)
                    if os.path.islink(path):
                        raise OSError("linked tool file")
                    with open(path, "rb") as source:
                        files[path] = hashlib.file_digest(source, "sha256").hexdigest()
    tracked = [line if line.startswith("160000 ") else line.partition("\t")[2] for line in index]
    return digest([sys.version, sys.platform, str(root), tracked, files]), files.keys()


def read_record(path):
    from bake.bake import digest

    try:
        row = json.loads(path.read_bytes())
        if isinstance(row, dict) and row.pop("checksum", None) == digest(row):
            return row
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def write_record(path, row):
    from bake.bake import BakeMissing, digest, place

    try:
        place(json.dumps(dict(row, checksum=digest(row))).encode(), path)
    except (OSError, BakeMissing):
        pass  # A read-only cache costs a rebuild.


class ToolCache:
    def __init__(self, root, cache, index):
        self.folder = cache
        self.key, self.files = fingerprint(root, index)

    def lookup(self, stage, compute):
        path = self.folder / (stage + ".json")
        row = read_record(path)
        if row.get("key") == self.key and row.get("stage") == stage and isinstance(row.get("value"), str):
            return row["value"]
        value = compute(stage)
        write_record(path, dict(key=self.key, stage=stage, value=value))
        return value


@functools.cache
def current():
    from bake.bake import REPO, digest, git_lines, user_cache_dir

    try:
        folder = user_cache_dir() / "tool-digests" / digest(str(REPO))
        return ToolCache(REPO, folder, git_lines("ls-files", "-s"))
    except (OSError, subprocess.CalledProcessError):
        return None

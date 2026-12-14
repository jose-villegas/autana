"""The tools as one archive that runs outside a git checkout (build_pack.py
--export): the files of this checkout the pack tools and their readers read
when they run, as git tracks them at its commit, picked by where they live:

  launcher/tools     the tools' code, the C they compile and the requirements
                     beside them (bake keys read all three), tests left out
  launcher/main      the C sources and headers whose defines and enums the
                     writers read, and its board, render and Kconfig settings
  launcher/packages  the shared C packages' sources and headers
  launcher/components  the board's headers
  scripts/lib, scripts/gates  the Python the tools import from there
  launcher/bakes.lock, .gitmodules, scripts/lib/python-min-version

Beside them, INDEX holds `git ls-files -s`: an unpacked archive is no git
checkout, and bake.py reads the index from it there. tomlkit, which
scene/scene_edit.py imports, is carried beside that script at the version
scene/requirements.txt pins, with its licence, from the Python running this,
which must have that version. An ARCHIVE ending in .zip is a zip, any other a
gzipped tarball; entries are sorted and dated alike, so one commit writes
the same bytes.
"""

import gzip
import importlib.metadata
import io
import pathlib
import subprocess
import tarfile
import zipfile

from bake import bake

REPO = bake.REPO
INDEX = bake.INDEX.relative_to(REPO).as_posix()
TOOLS_SUFFIXES = {".py", ".c", ".cpp", ".h", ".hpp", ".txt", ".toml", ".json"}
MAIN_SUFFIXES = {".c", ".h", ".toml", ".projbuild"}
C_SUFFIXES = {".c", ".h"}
SCRIPT_FOLDERS = ("scripts/lib/", "scripts/gates/")
SINGLE_FILES = {bake.LOCK.relative_to(REPO).as_posix(), ".gitmodules", "scripts/lib/python-min-version"}
SCENE_TOOLS = "launcher/tools/scene"
CARRIED_PACKAGE = "tomlkit"
LICENCE = f"{SCENE_TOOLS}/{CARRIED_PACKAGE}.LICENSE"
# A zip's earliest date; a tarball's entries and its gzip header carry 0.
ZIP_DATE = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644


class ExportError(Exception):
    """The archive cannot be written; the message says why."""


def git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True,
                          stdin=subprocess.DEVNULL).stdout


def carried(path):
    """Whether the tracked file `path` (relative, with /) is one the tools read."""
    parts = pathlib.PurePosixPath(path)
    if path.startswith("launcher/tools/"):
        return parts.suffix in TOOLS_SUFFIXES and "tests" not in parts.parts
    if path.startswith("launcher/main/"):
        return parts.suffix in MAIN_SUFFIXES
    if path.startswith("launcher/packages/"):
        return parts.suffix in C_SUFFIXES
    if path.startswith("launcher/components/"):
        return parts.suffix == ".h"
    if path.startswith(SCRIPT_FOLDERS):
        return parts.suffix == ".py" and f"{parts.parent}/" in SCRIPT_FOLDERS
    return path in SINGLE_FILES


def pinned(requirements, name):
    """The exact version `requirements` pins `name` at."""
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith(name + "=="):
            return line.split("==", 1)[1].strip()
    raise ExportError(f"{requirements} pins no {name}==VERSION")


def carried_package():
    """{archive path: bytes} of tomlkit at its pin, and its licence."""
    want = pinned(REPO / SCENE_TOOLS / "requirements.txt", CARRIED_PACKAGE)
    try:
        dist = importlib.metadata.distribution(CARRIED_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        dist = None
    if dist is None or dist.version != want:
        have = dist.version if dist else "none"
        raise ExportError(f"this Python has {CARRIED_PACKAGE} {have}, {SCENE_TOOLS}/requirements.txt pins {want}")
    files = {}
    for item in dist.files or ():
        name = str(item).replace("\\", "/")
        if name.startswith(CARRIED_PACKAGE + "/") and name.endswith(".py"):
            files[f"{SCENE_TOOLS}/{name}"] = item.locate().read_bytes()
        elif name.rsplit("/", 1)[-1] == "LICENSE":
            files[LICENCE] = item.locate().read_bytes()
    if LICENCE not in files:
        raise ExportError(f"{CARRIED_PACKAGE} {want} carries no LICENSE")
    return files


def entries():
    """{archive path: bytes} of everything the archive holds."""
    files = {}
    for path in git("ls-files", "-z").decode("utf-8").split("\0"):
        if path and carried(path) and (REPO / path).is_file():
            files[path] = (REPO / path).read_bytes()
    files[INDEX] = git("ls-files", "-s")
    files.update(carried_package())
    return files


def write(archive, files):
    """`files` as `archive`; an unchanged archive is left as it is, its date too."""
    archive = pathlib.Path(archive)
    archive.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as packed:
            for name in sorted(files):
                info = zipfile.ZipInfo(name, ZIP_DATE)
                info.external_attr = FILE_MODE << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                packed.writestr(info, files[name])
    else:
        with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as zipped, \
                tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as packed:
            for name in sorted(files):
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(files[name]), FILE_MODE, 0
                packed.addfile(info, io.BytesIO(files[name]))
    data = buffer.getvalue()
    if not (archive.is_file() and archive.read_bytes() == data):
        partial = archive.with_name(archive.name + ".partial")
        partial.write_bytes(data)
        partial.replace(archive)
    return len(files), sum(map(len, files.values())), len(data)


def export(archive):
    """Writes the archive; (files, their bytes, the archive's bytes)."""
    return write(archive, entries())

#!/usr/bin/env python3
"""Publish a release build and the page that flashes it.

Copies the images the build's flash_args lists, the same list `autana flash`
writes, and describes them in manifest.json: name, path, offset and MD5. Each
commit's images get their own folder, so a cached manifest never meets
another build's files.

Usage: publish.py BUILD_DIR COMMIT SUBJECT OUT_DIR
"""
import hashlib
import json
import pathlib
import shutil
import sys

HERE = pathlib.Path(__file__).parent


def parts(build_dir):
    """(offset, file) for each image flash_args lists."""
    for line in (build_dir / "flash_args").read_text(encoding="utf-8").splitlines():
        if line.startswith("0x"):
            offset, name = line.split()
            yield int(offset, 16), build_dir / name


def publish(build_dir, commit, subject, out):
    folder = out / commit[:9]
    folder.mkdir(parents=True)
    manifest = {"commit": commit, "subject": subject, "parts": []}
    for offset, source in sorted(parts(build_dir)):
        shutil.copyfile(source, folder / source.name)
        manifest["parts"].append({"name": source.name, "path": f"{folder.name}/{source.name}", "offset": offset,
                                  "md5": hashlib.md5(source.read_bytes()).hexdigest()})
    if not manifest["parts"]:
        raise SystemExit(f"{build_dir}/flash_args lists no images")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    for name in ("index.html", "page.bundle.js"):
        shutil.copyfile(HERE / name, out / name)


if __name__ == "__main__":
    build_dir, commit, subject, out = sys.argv[1:]
    publish(pathlib.Path(build_dir), commit, subject, pathlib.Path(out))

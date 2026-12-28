"""Reuse a single scene's completed pack. Discovery runs every time to check
folder manifests, checkout boundaries and the files the scene resolves to.
Record reads during assembly, including clips' sources and fetched bakes.
"""

import contextlib
import functools
import hashlib
import os
import sys

from bake import bake, tool_cache
from r3d import scene_name, sh_probe_settings
from r3d.lod import weld_settings
from r3d.texture import texture_settings


RECORD = ".pack-inputs.json"
active = None


def checksum(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def opened(event, args):
    if active is not None and event == "open":
        name, mode, _ = args
        if isinstance(name, str) and mode and "r" in mode and not name.endswith(".pyc"):
            active.observe(name)


@functools.cache
def install():
    sys.addaudithook(opened)


class SceneRecord:
    def __init__(self, out, scene, tools, key):
        self.out = out
        self.scene = scene
        self.path = out / RECORD
        self.tools = tools
        self.key = [tools.key, key]
        self.inputs = {}
        self.valid = True
        self.reading = False

    @contextlib.contextmanager
    def recording(self):
        global active
        install()
        active = self
        try:
            yield
        finally:
            active = None

    def observe(self, name):
        if self.reading or not self.valid:
            return
        self.reading = True
        try:
            name = os.path.abspath(name)
            if name in self.tools.files or os.path.dirname(name) == str(self.tools.folder):
                return
            if name not in self.inputs:
                self.inputs[name] = checksum(name)
        except (OSError, ValueError):
            self.valid = False
        finally:
            self.reading = False

    def matches(self, packs, jobs, locked, suffix):
        # Optional readers can return without opening a file.
        probes = self.scene.with_name(scene_name.scene_id(self.scene) + sh_probe_settings.REQUEST_SUFFIX)
        optional = [bake.LOCK, probes, texture_settings.settings_path(self.scene),
                    weld_settings.settings_path(self.scene)]
        sources = [[name, entry, str(path)] for name, entries in packs.items() for entry, path in entries.items()]
        meshes = [[str(path), str(job.settings.source["path"]), path in locked]
                  for path, (job, _, _) in jobs.items()]
        self.key = bake.digest([self.key, sources, meshes, [path.is_file() for path in optional], self.inputs])
        self.reading = True
        try:
            row = tool_cache.read_record(self.path)
            if (self.valid and row.get("key") == self.key
                    and row["outputs"] == {p.name: checksum(p) for p in self.out.glob("*" + suffix)}
                    and all(checksum(path) == value for path, value in row["inputs"].items())):
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        finally:
            self.reading = False
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            self.valid = False
        return False

    def finish(self, packs, suffix):
        if not self.valid or str(self.scene) not in self.inputs:
            return
        outputs = {name + suffix: hashlib.sha256(data).hexdigest() for name, data in packs.items()}
        tool_cache.write_record(self.path, dict(key=self.key, inputs=self.inputs, outputs=outputs))

"""build_pack.py --formats: every versioned entry format the pack tool writes,
at the version it writes, read from each writer's VERSIONS."""

import json
import pathlib
import subprocess
import sys
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from build.c_header import read_define  # noqa: E402

# Run in a fresh Python, as build_pack.py runs: loads it and prints, for each
# entry type a module under the tools declares (TYPE), whether a module with
# that TYPE declares VERSIONS, and each module whose VERSION is not among its
# VERSIONS.
DECLARED = """
import json, pathlib, sys
tools = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(tools))
from r3d import build_pack
writers = [m for m in list(sys.modules.values())
           if getattr(m, "__file__", None) and pathlib.Path(m.__file__).resolve().is_relative_to(tools)
           and hasattr(m, "TYPE")]
types = {}
for m in writers:
    types[m.TYPE.decode()] = types.get(m.TYPE.decode(), False) or hasattr(m, "VERSIONS")
print(json.dumps({"types": types,
                  "stray": sorted(m.__name__ for m in writers
                                  if hasattr(m, "VERSION") and m.VERSION not in getattr(m, "VERSIONS", {}).values())}))
"""

# Run in a fresh Python: records each NAME_VERSION a module reads through the
# header readers (build.c_header, build.c_enum) while build_pack.py loads, and
# prints, per module, the ones its VERSIONS leaves out. NAME_AT_VERSION is
# where an entry keeps its version.
UNNAMED = """
import inspect, json, sys
sys.path.insert(0, sys.argv[1])
from build import c_enum, c_header
readers = (vars(c_header), vars(c_enum))
read, by = c_header.read_define, {}
def recording(header, name):
    if name.endswith("_VERSION") and not name.endswith("_AT_VERSION"):
        caller = next(f for f in inspect.stack(0)[1:] if not any(f.frame.f_globals is r for r in readers))
        by.setdefault(caller.frame.f_globals["__name__"], set()).add(name)
    return read(header, name)
c_header.read_define = recording
from r3d import build_pack
print(json.dumps({module: sorted(names - set(getattr(sys.modules[module], "VERSIONS", {})))
                  for module, names in by.items()}))
"""


def run(*args):
    """The JSON a fresh Python prints for `args`."""
    return json.loads(subprocess.run([sys.executable, *args], capture_output=True, text=True, check=True).stdout)


class FormatsTests(unittest.TestCase):
    def test_names_the_pack_formats_at_their_readers_versions(self):
        formats = run(str(TOOLS / "r3d/build_pack.py"), "--formats")
        for name, header in (("ASSET_PACK_VERSION", "asset/asset_pack.h"),
                             ("ASSET_DIRECTORY_VERSION", "asset/asset_directory_format.h"),
                             ("SCENE_ASSET_VERSION", "scene/scene_format.h"),
                             ("ANIM_SKELETON_VERSION", "anim/anim_skeleton_format.h")):
            self.assertEqual(formats.get(name), read_define(TOOLS.parent / "main" / header, name), name)
        # A recording's format, which the pack tool never writes.
        self.assertNotIn("FRAME_RECORD_VERSION", formats)

    def test_every_entry_type_declares_its_versions(self):
        # A writer with a literal VERSION, or none, declares no VERSIONS; LMSH declares an empty one.
        declared = run("-c", DECLARED, str(TOOLS))
        self.assertEqual({kind for kind, has in declared["types"].items() if not has}, set())
        self.assertEqual(declared["stray"], [])

    def test_every_version_a_writer_reads_is_in_its_versions(self):
        unnamed = {module: names for module, names in run("-c", UNNAMED, str(TOOLS)).items() if names}
        self.assertEqual(unnamed, {})


if __name__ == "__main__":
    unittest.main()

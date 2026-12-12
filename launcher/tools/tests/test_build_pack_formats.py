"""build_pack.py --formats: every versioned entry format the pack tool writes,
at the version it writes, as each writer's read_version kept it."""

import json
import pathlib
import subprocess
import sys
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from build.c_header import read_define  # noqa: E402

# Run in a fresh Python, as build_pack.py runs: records each NAME_VERSION read
# from a header while build_pack.py loads, and prints those read_version did
# not keep, read with read_define instead. NAME_AT_VERSION is where an entry
# keeps its version.
UNKEPT = """
import json, sys
sys.path.insert(0, sys.argv[1])
from build import c_header
read, versions = c_header.read_define, set()
def recording(header, name):
    if name.endswith("_VERSION") and not name.endswith("_AT_VERSION"):
        versions.add(name)
    return read(header, name)
c_header.read_define = recording
from r3d import build_pack
print(json.dumps(sorted(versions - set(c_header.WRITTEN_VERSIONS))))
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

    def test_every_version_read_is_kept(self):
        self.assertEqual(run("-c", UNKEPT, str(TOOLS)), [])

if __name__ == "__main__":
    unittest.main()

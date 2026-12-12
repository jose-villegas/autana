"""build_pack.py --formats: every entry format the pack tool writes, at the
version it writes, read from each writer's VERSIONS."""

import json
import pathlib
import struct
import subprocess
import sys
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from build.c_header import read_define  # noqa: E402
from asset import table_asset  # noqa: E402
from asset.asset_pack import parse_pack  # noqa: E402
from gfx import image_asset  # noqa: E402
from r3d import build_pack  # noqa: E402

# Run in a fresh Python: records each NAME_VERSION a module reads through
# build.c_header while build_pack.py loads, and prints, per module, the ones
# its VERSIONS leaves out. NAME_AT_VERSION is where an entry keeps its version.
UNNAMED = """
import inspect, json, sys
sys.path.insert(0, sys.argv[1])
from build import c_header
read, by = c_header.read_define, {}
def recording(header, name):
    if name.endswith("_VERSION") and not name.endswith("_AT_VERSION"):
        caller = next(f for f in inspect.stack()[1:] if not f.frame.f_globals.get("__name__", "").startswith("build."))
        by.setdefault(caller.frame.f_globals["__name__"], set()).add(name)
    return read(header, name)
c_header.read_define = recording
from r3d import build_pack
print(json.dumps({module: sorted(names - set(getattr(sys.modules[module], "VERSIONS", {})))
                  for module, names in by.items()}))
"""


def written():
    """What `build_pack.py --formats` prints."""
    run = subprocess.run([sys.executable, str(TOOLS / "r3d/build_pack.py"), "--formats"],
                         capture_output=True, text=True, check=True)
    return json.loads(run.stdout)


class FormatsTests(unittest.TestCase):
    def test_names_the_pack_formats_at_their_readers_versions(self):
        formats = written()
        for name, header in (("ASSET_PACK_VERSION", "asset/asset_pack.h"),
                             ("ASSET_DIRECTORY_VERSION", "asset/asset_directory_format.h"),
                             ("SCENE_ASSET_VERSION", "scene/scene_format.h"),
                             ("ANIM_SKELETON_VERSION", "anim/anim_skeleton_format.h")):
            self.assertEqual(formats.get(name), read_define(TOOLS.parent / "main" / header, name), name)
        # A recording's format, which the pack tool never writes.
        self.assertNotIn("FRAME_RECORD_VERSION", formats)

    def test_a_built_pack_stores_the_versions_it_names(self):
        formats = written()
        # Two of the engine pack's sources that need no bake: a curve's table and a sprite.
        engine = TOOLS.parent / "main/engine"
        pack = build_pack.pack_bytes([engine / "ridge/ridge.curve.toml", engine / "skins/home_tile.image.toml"])["engine"]
        self.assertEqual(struct.unpack_from("<I", pack, 4)[0], formats["ASSET_PACK_VERSION"])
        # Each keeps its version in its first two bytes.
        versioned = {image_asset.SPRITE_TYPE: "DRAW_SPRITE_VERSION", table_asset.TYPE: "ASSET_TABLE_VERSION"}
        seen = set()
        for name, (kind, data) in parse_pack(pack).items():
            if kind in versioned:
                seen.add(kind)
                self.assertEqual(struct.unpack_from("<H", data, 0)[0], formats[versioned[kind]], name)
        self.assertEqual(seen, set(versioned))

    def test_every_version_a_writer_reads_is_in_its_versions(self):
        run = subprocess.run([sys.executable, "-c", UNNAMED, str(TOOLS)], capture_output=True, text=True,
                             check=True)
        unnamed = {module: names for module, names in json.loads(run.stdout).items() if names}
        self.assertEqual(unnamed, {})


if __name__ == "__main__":
    unittest.main()

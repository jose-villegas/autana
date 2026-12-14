"""build_pack.py --export: the tools' files as one archive that runs outside a
git checkout and keys bakes as the checkout does; and a scene in another
autana checkout, packed by this checkout's tools, takes its bakes from this
checkout's lock, by key, or fails naming what is not locked."""

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

TOOLS = pathlib.Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[1]
sys.path.insert(0, str(TOOLS))

from bake import bake  # noqa: E402
from r3d import build_pack  # noqa: E402

BUILD_PACK = pathlib.Path("launcher/tools/r3d/build_pack.py")
WATER = REPO / "launcher/demo/water"
# Run in a fresh Python inside a tree: the digests of the tool code each bake stage keys.
DIGESTS = """
import json, sys
sys.path.insert(0, sys.argv[1])
from bake import bake
print(json.dumps(bake.tool_digests(), sort_keys=True))
"""


def python(*args, cwd=None):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, check=True, cwd=cwd).stdout


def export(archive):
    python(str(REPO / BUILD_PACK), "--export", str(archive))
    return archive.read_bytes()


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = pathlib.Path(tempfile.mkdtemp(prefix="tool_export_"))
        cls.archive = cls.scratch / "autana.zip"
        cls.bytes = export(cls.archive)
        cls.tree = cls.scratch / "tree"
        with zipfile.ZipFile(cls.archive) as archive:
            archive.extractall(cls.tree)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.scratch, ignore_errors=True)

    def test_the_same_commit_exports_the_same_bytes(self):
        self.assertEqual(export(self.scratch / "again.zip"), self.bytes)

    def test_runs_outside_git(self):
        self.assertFalse((self.tree / ".git").exists())
        self.assertEqual(json.loads(python(str(self.tree / BUILD_PACK), "--formats")),
                         json.loads(python(str(REPO / BUILD_PACK), "--formats")))

    def test_keys_bakes_as_the_checkout_does(self):
        self.assertEqual(json.loads(python("-c", DIGESTS, str(self.tree / "launcher/tools"))),
                         json.loads(python("-c", DIGESTS, str(TOOLS))))

    def test_carries_tomlkit_at_its_pin_with_its_licence(self):
        scene = self.tree / "launcher/tools/scene"
        self.assertTrue((scene / "tomlkit.LICENSE").is_file())
        # -S: no site-packages, so the tomlkit imported is the one carried.
        self.assertIn("usage: scene_edit.py", python("-S", str(scene / "scene_edit.py"), "--help"))


class OtherCheckoutTests(unittest.TestCase):
    """The water scene copied into another checkout: a folder with launcher/bakes.lock."""

    def setUp(self):
        self.other = pathlib.Path(tempfile.mkdtemp(prefix="other_checkout_"))
        (self.other / "launcher").mkdir()
        (self.other / "launcher/bakes.lock").write_text("", encoding="utf-8")
        self.water = self.other / "launcher/demo/water"
        shutil.copytree(WATER, self.water)
        self.scene = self.water / "water.scene.toml"

    def tearDown(self):
        shutil.rmtree(self.other, ignore_errors=True)

    def test_its_bakes_are_this_checkouts_locked_ones(self):
        packs, jobs = build_pack.pack_jobs([self.scene])
        found = bake.bakes_in(packs, build_pack.locked_jobs(jobs))
        self.assertTrue(found, "no bake asked for")
        lock = bake.read_lock()
        self.assertEqual([item.output for item in found if item.key not in lock], [])

    def test_a_changed_source_fails_naming_it_and_its_bake(self):
        imported = self.water / "tank.import.toml"
        imported.write_text(imported.read_text(encoding="utf-8").replace("16384", "8192"), encoding="utf-8")
        with self.assertRaises(bake.BakeUnlocked) as raised:
            build_pack.pack_bytes([self.scene], offline=True)
        self.assertIn("tank.bundle", str(raised.exception))
        self.assertIn(self.scene.as_posix().lower(), str(raised.exception).replace("\\", "/").lower())


if __name__ == "__main__":
    unittest.main()

"""Runs render_lab_render_host.sh for the tests in this folder and names the renderer it builds."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from render_host_build import SCRIPT, build_render_lab_host


def run(out, *args, overrides=None):
    """Render the fixture views without checking compiler-specific pixel pins."""
    env = dict(os.environ, scene_baseline=str(out / "no-baseline.txt"))
    env.update(overrides or {})
    shell = shutil.which("sh") or shutil.which("bash")
    result = subprocess.run([shell, SCRIPT, "-o", out, *args], capture_output=True, text=True, timeout=900, env=env)
    return result, out / ("render_lab_render.exe" if os.name == "nt" else "render_lab_render")


class BuiltRenderer(unittest.TestCase):
    """A test class that builds the renderer once into a temporary folder named from `prefix`, removed after."""
    prefix = "render_lab_"

    @classmethod
    def setUpClass(cls):
        cls.out = pathlib.Path(tempfile.mkdtemp(prefix=cls.prefix))
        cls.binary = build_render_lab_host(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def render(self, *args):
        """The renderer's run with `args`; the test fails when the build gave none or the run exits non-zero."""
        self.assertTrue(self.binary.exists())
        result = subprocess.run([str(self.binary), *args], capture_output=True, text=True, timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return result

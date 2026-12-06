"""The engine viewer and this app draw the same authored scene at the same pose."""
import pathlib
import subprocess
import tempfile
import tomllib
import unittest

from PIL import Image
import host_render
from render.host_build import build_host

ROOT = pathlib.Path(__file__).resolve().parents[6]
VIEWER = ROOT / "launcher/tools/render/scenes/scene_viewer_render_host.sh"
SCENE = ROOT / "launcher/demo/sponza/sponza.scene.toml"


def baked_object():
    """The scene's one fitted renderer, the bake the app draws."""
    objects = tomllib.loads(SCENE.read_text())["objects"]
    return next(item["name"] for item in objects if "fit" in item.get("mesh_renderer", {}))


class SceneViewerEquivalence(unittest.TestCase):
    def test_viewer_matches_the_app_pixel_for_pixel(self):
        with tempfile.TemporaryDirectory(prefix="viewer_equivalence_") as directory:
            out = pathlib.Path(directory)
            app = host_render.build_render_lab_host(out / "app")
            viewer = build_host(VIEWER, out / "viewer", "--asset-file", SCENE)
            for frames, dt, quarter, view in ((2, 16, 1, "shaded"), (5, 100, 0, "depth")):
                with self.subTest(frames=frames, dt=dt, quarter=quarter, view=view):
                    common = ["--frames", str(frames), "--dt", str(dt), "--quarter", str(quarter), "--view", view]
                    # The app draws curves (render_lab.curves defaults to on); the engine's default does not.
                    viewer_options = ["--scene", "sponza", "--object", baked_object(), "--curves", "on"]
                    for binary, options, target in ((app, ["--scene", "sponza", "--no-hud"], "app.bmp"),
                                                    (viewer, viewer_options, "viewer.bmp")):
                        rendered = subprocess.run([str(binary), *options, *common, "-o", str(out / target)],
                                                  capture_output=True, text=True, timeout=120)
                        self.assertEqual(rendered.returncode, 0, rendered.stderr[-3000:])
                    with Image.open(out / "app.bmp") as expected, Image.open(out / "viewer.bmp") as actual:
                        self.assertEqual(actual.size, expected.size)
                        self.assertEqual(actual.tobytes(), expected.tobytes())

"""render_lab.framegen reaches only the scenes that declare generates_frames.

    python -m unittest discover -s launcher/main/apps/render_lab/tools/tests -p test_framegen_scenes.py

Builds the host renderer once and draws each scene's first frames with
render_lab.framegen off and on. A scene that does not declare
generates_frames (the water, the capybara) must draw the same frames either
way; a baked scene must not, since every second frame there is generated.
A run that does not name the tunable draws every frame.
"""
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[4] / "tools" / "render"))
import host_render  # noqa: E402

try:
    from check_avi import read_video
except ImportError:  # pragma: no cover - the tool tests' environment has it
    read_video = None

FRAMES = 12
DT_MS = 33
UNSUPPORTED = ("water", "capybara")
SUPPORTED = "bistro"


@unittest.skipIf(read_video is None, "Pillow and numpy are not installed")
class FrameGenerationScenes(host_render.BuiltRenderer):
    prefix = "framegen_scenes_"

    def frames(self, scene, generating):
        video = self.out / f"{scene}-{generating}.avi"
        tune = [] if generating is None else ["--tune", f"render_lab.framegen={generating}"]
        self.render("--quarter", "0", "--no-hud", "--scene", scene, "--frames", str(FRAMES), "--dt", str(DT_MS),
                    *tune, "-o", str(self.out / f"{scene}-{generating}.bmp"),
                    "--video", str(video))
        return [frame.tobytes() for frame in read_video(video)[1]]

    def generated(self, scene):
        """The frames that differ between render_lab.framegen off and on."""
        return [i for i, (off, on) in enumerate(zip(self.frames(scene, 0), self.frames(scene, 1))) if off != on]

    def test_a_scene_with_its_own_motion_draws_every_frame(self):
        for scene in UNSUPPORTED:
            with self.subTest(scene=scene):
                self.assertEqual([], self.generated(scene), f"{scene} generated these frames")

    def test_a_baked_scene_generates_frames(self):
        self.assertTrue(self.generated(SUPPORTED), f"{SUPPORTED} generated no frame")

    def test_a_run_that_does_not_ask_draws_every_frame(self):
        self.assertTrue(self.frames(SUPPORTED, None) == self.frames(SUPPORTED, 0), "a frame was generated")


if __name__ == "__main__":
    unittest.main()

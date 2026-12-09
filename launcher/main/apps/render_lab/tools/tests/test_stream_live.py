"""A recorded scene whose meshes and texturing it builds, fed to the stream provider live: a frame drawn
after each piece, as a viewer of a board's stream draws it. Under AddressSanitizer (Linux) each feed
moves the stream's bytes, so a draw that reads where they were stops the probe."""
import os
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from host_render import BuiltRenderer  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[6]
PROBE_PROJECT = ROOT / "launcher/tools/render/stream/tests"
SCENE = "stress-textured"
FRAMES = 40
# A read of a board's link: one piece holds a few frames, so each feed grows the bytes.
PIECE = 4096
ASAN = sys.platform.startswith("linux")


class StreamLive(BuiltRenderer):
    prefix = "stream_live_"

    def test_built_texturing_survives_each_feed(self):
        stream = self.out / (SCENE + ".frec")
        self.render("--quarter", "1", "--no-hud", "--scene", SCENE, "--frames", str(FRAMES),
                    "--record", str(stream), "-o", str(self.out / "recorded.bmp"))
        build = self.out / "probe"
        for command in (["cmake", "-S", str(PROBE_PROJECT), "-B", str(build), f"-DSTREAM_FEED_ASAN={'ON' if ASAN else 'OFF'}"],
                        ["cmake", "--build", str(build), "--target", "stream_feed_probe", "--parallel"]):
            run = subprocess.run(command, capture_output=True, text=True, timeout=900)
            self.assertEqual(run.returncode, 0, (run.stdout + run.stderr)[-2000:])
        probe = build / ("stream_feed_probe.exe" if os.name == "nt" else "stream_feed_probe")
        env = dict(os.environ, AUTANA_ASSET_DIR=str(self.out / "assets"))
        run = subprocess.run([str(probe), "--live", str(stream), str(PIECE), str(self.out / "live.bmp")],
                             capture_output=True, text=True, env=env, timeout=900)
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])
        self.assertIn(f"LIVE {FRAMES} {FRAMES} ", run.stdout)


if __name__ == "__main__":
    unittest.main()

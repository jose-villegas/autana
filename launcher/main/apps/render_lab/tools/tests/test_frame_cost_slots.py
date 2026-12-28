"""Every render_lab scene's frame fits the frame-cost table.

    python -m unittest discover -s launcher/main/apps/render_lab/tools/tests -p test_frame_cost_slots.py

A bracket past FRAME_COST_SLOTS is dropped, and the nightly's table tools
refuse the capture. Each scene plays as the board's perf suites play it
(lab_test_enter()): HUD off, every frame drawn whole, the perf-scope brackets
counted.
"""
import os
import pathlib
import re
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import host_render  # noqa: E402

FRAMES = 4
REPORT = re.compile(r"^FRAME_COST (.*\| total .*)$", re.M)
NO_SLOT = re.compile(r"^FRAME_COST no slot for (\S+)$", re.M)


class FrameCostSlots(host_render.BuiltRenderer):
    prefix = "frame_cost_slots_"

    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(os.environ, AUTANA_FRAME_COST="1"):
            super().setUpClass()

    def scenes(self):
        """Every scene key, from the renderer's refusal of an unknown one."""
        refused = subprocess.run([str(self.binary), "--scene", "no-such-scene"], capture_output=True, text=True, timeout=60)
        return refused.stderr.splitlines()[0].partition("--scene is one of ")[2].split()

    def test_no_scene_opens_more_brackets_than_the_table_holds(self):
        scenes = self.scenes()
        self.assertIn("water", scenes)
        for scene in scenes:
            with self.subTest(scene=scene):
                run = self.render("--no-hud", "--scene", scene, "--frames", str(FRAMES),
                                  "--tune", "render.partial_redraw=0", "-o", str(self.out / "frame.bmp"))
                report = REPORT.search(run.stderr)
                self.assertIsNotNone(report, run.stderr[-2000:])
                self.assertIn("r3d.cull ", report[1])
                self.assertNotIn(" dropped", report[1], "no slot for " + ", ".join(sorted(set(NO_SLOT.findall(run.stderr)))))


if __name__ == "__main__":
    unittest.main()

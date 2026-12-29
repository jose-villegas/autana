"""dynres_replay reads, refits and replays a capture holding a scenario the mesh scenes' model misses."""
import contextlib
import io
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import dynres_replay as replay

CC = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
LADDER = [(368, 448), (368, 336), (368, 298), (368, 224), (184, 224), (184, 179), (184, 149), (184, 112)]
FRAMES = 40
UPSCALE_US = 3000
OUTSIDE_US = 2000  # what a whole frame pays outside its draw and upscale


def steps_lines(name, extra_us=0, pixel_us=9000, triangles=lambda frame: 2000 + 50 * frame):
    """One scenario's capture at every step, priced by the model's own four terms; split into two lines as the board does."""
    lines = []
    for step, (width, height) in enumerate(LADDER):
        rows, pixels = height / LADDER[0][1], width * height / (LADDER[0][0] * LADDER[0][1])
        fields = []
        for frame in range(FRAMES):
            count = triangles(frame)
            draw = round(5000 + extra_us + 2 * count + 3 * count * rows + pixel_us * pixels)
            fields.append(f"{draw + UPSCALE_US + OUTSIDE_US}:{draw}:{UPSCALE_US}:{count}")
        half = FRAMES // 2
        lines += [f"I (1) render_lab_profile: dynres_steps: {name} step={step} {width}x{height} dt=50ms first={first} "
                  f"n={half} {' '.join(fields[first:first + half])} quarter=portrait" for first in (0, half)]
    return "\n".join(lines) + "\n"


MESHES = steps_lines("rising") + steps_lines("falling", triangles=lambda frame: 5000 - 40 * frame)
PIXEL_HEAVY = steps_lines("pixel_heavy", extra_us=8000, pixel_us=15000, triangles=lambda frame: 900 + 10 * frame)


@unittest.skipUnless(CC, "needs a C compiler")
class DynresReplayTests(unittest.TestCase):
    def report(self, capture):
        """What the command prints and the tables it writes."""
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "steps.log").write_text(capture, encoding="utf-8")
            out = io.StringIO()
            with patch.object(sys, "argv", ["dynres_replay.py", str(root / "steps.log"), "--cc", CC,
                                            "--lead", "rising", "--tables", str(root)]), \
                    contextlib.redirect_stdout(out):
                replay.main()
            return out.getvalue(), *((root / name).read_text(encoding="utf-8")
                                     for name in ("dynres-steps.md", "dynres-flight.md"))

    @staticmethod
    def misses(text):
        """{scenario: (shared, alone)} in percent."""
        rows = text.split(replay.OWN_FIT_HEAD)[1].split("\n\n")[0].strip().splitlines()
        cells = [[cell.strip() for cell in row.strip("|").split("|")] for row in rows]
        return {name: (float(shared.rstrip("%")), float(alone.rstrip("%"))) for name, shared, alone in cells}

    def test_a_pixel_heavy_capture_is_refitted_replayed_and_tabled(self):
        text, steps, flight = self.report(MESHES + PIXEL_HEAVY)
        self.assertIn("\npixel_heavy: fixed at 184x224", text)
        self.assertNotIn("pixel_heavy: not captured at every step", text)
        for table in (steps, flight):
            self.assertEqual([row.split("|")[1].strip() for row in table.splitlines()[2:5]],
                             ["rising", "falling", "pixel_heavy"])

    def test_a_scenario_the_shared_model_misses_fits_alone(self):
        shared, alone = self.misses(self.report(MESHES + PIXEL_HEAVY)[0])["pixel_heavy"]
        self.assertGreater(shared, 5)
        self.assertLess(alone, 0.5)

    def test_scenarios_one_model_prices_need_none_of_their_own(self):
        for shared, alone in self.misses(self.report(MESHES)[0]).values():
            self.assertLess(shared, 0.5)
            self.assertLess(alone, 0.5)


if __name__ == "__main__":
    unittest.main()

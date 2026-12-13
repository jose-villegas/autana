"""Frame generation score CSV and report coverage."""

import csv
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    from r3d.framegen import framegen_report, framegen_score
    from render.render_compare import ReferenceStats
except ImportError:
    framegen_score = None


@unittest.skipIf(framegen_score is None, "render report dependencies are not installed")
class FramegenScoresTest(unittest.TestCase):
    def test_cli_writes_first_scored_frame(self):
        stats = ReferenceStats(mean_delta_e=2.0, p95_delta_e=3.0, ssim_luma=0.8,
                               blurred_delta_e=1.0, mean_flip=0.1)
        with tempfile.TemporaryDirectory() as directory:
            output = pathlib.Path(directory) / "scores.csv"
            args = ["framegen_score", "--renderer", "renderer", "--scene", "scene",
                    "--scene-file", "scene.toml", "--camera", "path", "--size", "16x16",
                    "--csv", str(output)]
            poses = [None] * (1 + max(framegen_score.AHEAD) + framegen_score.FRAME_POSE_LAG)
            with (patch.object(sys, "argv", args),
                  patch.object(framegen_score, "camera_poses", return_value=(0.6, poses)),
                  patch.object(framegen_score, "render_path"),
                  patch.object(framegen_score, "score", return_value=[((5.0, 1.0, 2.0, 9.0, 8.0), "previous", stats)])):
                framegen_score.main()
            with output.open(newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), len(framegen_score.AHEAD))
            self.assertEqual(rows[0]["fill"], "previous")
            self.assertEqual(float(rows[0]["mean_delta_e"]), stats.mean_delta_e)
            self.assertEqual(float(rows[0]["mean_flip"]), stats.mean_flip)
            self.assertEqual(float(rows[0]["crack_luma_closed"]), 8.0)

    def test_mixed_csvs_use_only_the_new_ssim(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy, current = (pathlib.Path(directory) / name for name in ("legacy.csv", "current.csv"))
            header = "scene,width,height,frame,ahead,fill,holes_pct,pinholes_pct,mean_delta_e,"
            fills = ("row", "previous", "repeat")
            for path, field, value in ((legacy, "ssim", 0.1), (current, "ssim_luma", 0.8)):
                path.write_text(header + field + "\n" + "".join(
                    f"scene,16,16,0,1,{fill},5,1,2,{value}\n" for fill in fills))
            table = framegen_report.scores_table(framegen_report.grouped(framegen_report.read_rows([legacy, current])))
            self.assertIn("0.8000 / 0.8000 / 0.8000", table)
            legacy_table = framegen_report.scores_table(framegen_report.grouped(framegen_report.read_rows([legacy])))
            self.assertTrue(legacy_table.splitlines()[-1].endswith(" - / - / - |"))

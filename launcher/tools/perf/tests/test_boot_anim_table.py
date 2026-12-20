"""The boot animation report as a perf_compare table, on a kept board capture and on synthetic ones."""
import contextlib
import io
from pathlib import Path
import re
import shlex
import tempfile
import unittest

from test_perf_compare import FakeAutana, arguments
import perf_compare as tool
from layout_measure import make_table, parse_report

ROOT = Path(__file__).resolve().parents[4]
CAPTURE = ROOT / "docs/render/data/layout-boot-board.log"
TABLE = "python3 launcher/tools/boot_anim/report_boot_anim_perf.py @CAPTURE@ @TABLE@"
SUITE = "run_boot_anim_perf_suite"
FULL_PHASES = ("Total", "Image", "Present", "Draw", "Wait", "Send")
AVERAGE_PHASES = ("Clear", "Floor", "Axes", "Curve", "Zeros", "Title")


def checkpoint(label, mode, averages, missing=()):
    """One checkpoint's log lines, every phase at 1 us but for `averages`."""
    lines = [f"boot_anim_perf: === BOOT_ANIM PERF {label} (now_ms=1, 2 samples, mode={mode}) ==="]
    for phase in FULL_PHASES + AVERAGE_PHASES:
        average = averages.get(phase, 1)
        if phase in missing:
            continue
        lines.append(f"boot_anim_perf: {phase}: " + (
            f"min={average}us max={average + 9}us avg={average}us med={average + 1}us p95={average + 8}us"
            if phase in FULL_PHASES else f"avg={average}us"))
    return "\n".join(lines) + "\n"


class BootAnimTableTests(unittest.TestCase):
    def rows(self, capture, options=""):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
            path = Path(root) / "capture.log"
            path.write_text(capture, encoding="utf-8")
            return parse_report(make_table(TABLE + options, path, Path(root) / "table.md"))

    def test_a_board_capture_gives_each_checkpoint_and_layout_its_total(self):
        text = CAPTURE.read_text(encoding="utf-8", errors="replace")
        expected = {f"{label}/{mode}/Total": int(mean) for label, mode, mean in re.findall(
            r"BOOT_ANIM PERF (\S+) \([^)]*mode=(\w+)\) ===\n[^\n]*Total:[^\n]* avg=(\d+)us", text)}
        self.assertEqual(len(expected), text.count("=== BOOT_ANIM PERF "))
        self.assertEqual(self.rows(text), expected)

    def test_rows_name_their_checkpoint_layout_and_phase(self):
        capture = checkpoint("curve", "FULL_FB", {"Total": 300, "Draw": 120, "Clear": 7}) + \
            checkpoint("curve", "DOUBLE_FB", {"Total": 200, "Draw": 90, "Clear": 0})
        self.assertEqual(self.rows(capture), {"curve/FULL_FB/Total": 300, "curve/DOUBLE_FB/Total": 200})
        self.assertEqual(self.rows(capture, " --phase Draw --phase Clear"),
                         {"curve/FULL_FB/Draw": 120, "curve/DOUBLE_FB/Draw": 90,
                          "curve/FULL_FB/Clear": 7, "curve/DOUBLE_FB/Clear": 0})

    def test_a_capture_cut_off_inside_a_checkpoint_gives_no_table(self):
        with self.assertRaisesRegex(RuntimeError, "missing Send"):
            self.rows(checkpoint("curve", "FULL_FB", {}, missing=("Send",)))

    def test_perf_compare_decides_every_row_of_the_board_capture(self):
        capture = CAPTURE.read_bytes()

        class BootAutana(FakeAutana):
            def __call__(self, command, log, timeout):
                code, lines, wall = super().__call__(command, log, timeout)
                for _, line in lines:
                    if line.startswith("report: "):
                        Path(line.removeprefix("report: ")).with_suffix(".log").write_bytes(capture)
                return code, lines, wall

        with tempfile.TemporaryDirectory() as root:
            args = arguments(root, 4)
            args.autana = shlex.quote((Path(__file__).parent / "fixtures/job_autana.py").resolve().as_posix())
            args.suite = [(SUITE, "-", TABLE)]
            with contextlib.redirect_stdout(io.StringIO()):
                payload = tool.measure(args, BootAutana(root))
        self.assertEqual(len(payload["rows"]), capture.count(b"=== BOOT_ANIM PERF "))
        self.assertEqual({row["verdict"] for row in payload["rows"].values()}, {"no change"})
        self.assertFalse(payload["incomplete"])


if __name__ == "__main__":
    unittest.main()

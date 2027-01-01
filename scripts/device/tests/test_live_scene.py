"""Exercise upload replies through the same exchange interface as the CLI."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "launcher/tools/device"))
import live_scene
from asset import asset_pack
from r3d import scene_asset


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "fixture.apak"
        fixture = scene_asset.VERSION_FIELD.pack(scene_asset.VERSION)
        path.write_bytes(asset_pack.build_pack([("box", scene_asset.TYPE, fixture)]))
        self.args = SimpleNamespace(pack=path, scene="box", camera=None)

    def viewer(self, *answers):
        replies = iter(answers)

        def exchange(_connection, line, _prefix, _stops, _timeout):
            self.sent.append(line)
            answer = next(replies)
            return ([answer], True, False) if answer else ([], False, False)

        return live_scene.Viewer(None, exchange)

    def status(self):
        return f"LIVE_STATUS 1 {asset_pack.VERSION} {scene_asset.VERSION} 98304 1 4 1024"

    def test_refused_offer_names_the_reason_and_does_not_abort(self):
        viewer = self.viewer(self.status(), "LIVE_REFUSED 7 BUSY the%20box")
        with self.assertRaisesRegex(RuntimeError, r"BEGIN: BUSY \(the box\)"):
            viewer.upload(self.args, 7)
        self.assertEqual(len(self.sent), 2)

    def test_wrong_ack_offset_aborts_before_check(self):
        viewer = self.viewer(self.status(), "LIVE_BEGUN 7", "LIVE_ACK 7 0", "LIVE_ABORTED 7")
        with self.assertRaisesRegex(RuntimeError, "acknowledged offset 0"):
            viewer.upload(self.args, 7)
        self.assertEqual(self.sent[-1], "LIVE ABORT 7")
        self.assertFalse(any(line.startswith("LIVE CHECK") for line in self.sent))

    def test_no_block_reply_aborts_and_reports_the_original_error(self):
        viewer = self.viewer(self.status(), "LIVE_BEGUN 7", None, None)
        with self.assertRaisesRegex(RuntimeError, "BLOCK: no complete reply"):
            viewer.upload(self.args, 7)
        self.assertEqual(self.sent[-1], "LIVE ABORT 7")

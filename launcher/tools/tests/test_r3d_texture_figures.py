"""Checks which reference picture texture_figures.py sets beside a path frame: the held-out pose the viewer draws
that frame at, one path step after the frame's index."""

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "r3d" / "texture"))

try:
    import texture_figures
except ImportError:
    texture_figures = None

ROOT = TOOLS.parents[1]
sys.path.insert(0, str(ROOT / "launcher/demo"))


@unittest.skipIf(texture_figures is None, "needs NumPy and Pillow")
class SquareBoxTests(unittest.TestCase):
    """Every divide sheet square is one cell: a cluster of any shape crops as a square inside the picture."""
    PICTURE = (240, 320)

    @staticmethod
    def cluster(x0, y0, x1, y1):
        return SimpleNamespace(x0=x0, y0=y0, x1=x1, y1=y1)

    def test_a_tall_cluster_crops_a_square_centred_on_it(self):
        self.assertEqual(texture_figures.square_box(self.cluster(100, 100, 110, 140), self.PICTURE),
                         (85, 100, 125, 140))

    def test_a_cluster_at_the_edge_is_moved_inside_the_picture(self):
        self.assertEqual(texture_figures.square_box(self.cluster(230, 300, 240, 320), self.PICTURE),
                         (220, 300, 240, 320))

    def test_a_wide_cluster_crops_a_square_centred_on_it(self):
        self.assertEqual(texture_figures.square_box(self.cluster(100, 100, 140, 110), self.PICTURE),
                         (100, 85, 140, 125))

    def test_a_cluster_larger_than_the_picture_crops_the_picture_s_shorter_side(self):
        self.assertEqual(texture_figures.square_box(self.cluster(0, 0, 240, 320), self.PICTURE), (0, 40, 240, 280))


@unittest.skipIf(texture_figures is None, "needs NumPy and Pillow")
class ReferenceMemberTests(unittest.TestCase):
    FIT = SimpleNamespace(score=SimpleNamespace(every_ms=5000))

    def test_frame_n_is_the_pose_one_step_later(self):
        self.assertEqual(texture_figures.reference_member(self.FIT, 4, 1000), "reference_held_out/0000.png")
        self.assertEqual(texture_figures.reference_member(self.FIT, 9, 1000), "reference_held_out/0001.png")

    def test_a_frame_outside_the_held_out_set_is_refused(self):
        with self.assertRaises(SystemExit):
            texture_figures.reference_member(self.FIT, 5, 1000)

    def test_every_textured_sheet_pairs_its_frames_with_held_out_poses(self):
        import textured_figures
        for sheet in textured_figures.SHEETS:
            scene = texture_figures.load_scene(ROOT / sheet[sheet.index("--scene") + 1])
            fit = texture_figures.placed_variant(scene, sheet[sheet.index("--object") + 1]).renderer.fit
            dt = int(sheet[sheet.index("--dt") + 1])
            for flag in ("--frame", "--far-frame"):
                if flag in sheet:
                    with self.subTest(sheet=sheet[sheet.index("--image") + 1], flag=flag):
                        texture_figures.reference_member(fit, int(sheet[sheet.index(flag) + 1]), dt)


@unittest.skipIf(texture_figures is None, "needs NumPy and Pillow")
class MainRefusalTests(unittest.TestCase):
    FIT = SimpleNamespace(score=SimpleNamespace(every_ms=5000))
    BASE = ["--scene", "s.toml", "--object", "o", "--dt", "1000", "--title", "t",
            "--image", "a.png", "--out", "out"]
    FAR = ["--far-frame", "9", "--far-image", "far.png", "--far-title", "far"]

    def refused(self, args):
        """Runs main() with the viewer and every subprocess mocked; returns the mocks, the call count of each."""
        with mock.patch.object(texture_figures, "load_scene"), mock.patch.object(
            texture_figures, "placed_variant", return_value=SimpleNamespace(renderer=SimpleNamespace(fit=self.FIT))),                 mock.patch.object(texture_figures, "draw") as draw,                 mock.patch.object(texture_figures, "run") as run,                 mock.patch.object(texture_figures, "reference") as reference:
            with self.assertRaises(SystemExit):
                texture_figures.main(args)
        self.assertEqual(0, draw.call_count + run.call_count + reference.call_count)

    def test_a_partial_set_of_the_far_flags_is_refused(self):
        for given in range(0, 6, 2):
            for flags in ([self.FAR[given:given + 2]], [self.FAR[:given] + self.FAR[given + 2:]]):
                with self.subTest(flags=flags):
                    self.refused(["--frame", "0", *self.BASE, *flags[0]])

    def test_an_unsampled_frame_is_refused_before_any_draw(self):
        self.refused(["--frame", "0", *self.BASE])

    def test_an_unsampled_far_frame_is_refused_before_any_draw(self):
        self.refused(["--frame", "4", *self.BASE, "--far-frame", "0", "--far-image", "f.png", "--far-title", "f"])

    def held_out(self):
        """The scene, its variant and the held-out set, stubbed."""
        from bake import bake, produce

        for owner, name, value in ((bake, "locked_fit", None), (produce, "start_cards", ("card",))):
            stub = mock.patch.object(owner, name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        job = SimpleNamespace(renderer=SimpleNamespace(fit=self.FIT), object=SimpleNamespace(name="painting"))
        return (mock.patch.object(texture_figures, "load_scene"),
                mock.patch.object(texture_figures, "placed_variant", return_value=job),
                mock.patch.object(produce, "held_out_set", return_value=pathlib.Path("held-out")))

    def test_a_held_out_frame_with_all_three_far_flags_is_drawn(self):
        scene, variant, held_out = self.held_out()
        with (
            scene,
            variant,
            held_out,
            mock.patch.object(texture_figures, "draw", side_effect=RuntimeError("drawn")) as draw,
        ):
            with self.assertRaises(RuntimeError):
                texture_figures.main(["--frame", "4", *self.BASE, *self.FAR])
        self.assertEqual(1, draw.call_count)

    def test_the_reference_picture_comes_from_the_held_out_set(self):
        scene, variant, held_out = self.held_out()
        with (
            scene,
            variant,
            held_out as traced,
            mock.patch.object(texture_figures, "draw"),
            mock.patch.object(texture_figures.Image, "open"),
            mock.patch.object(texture_figures, "reference", side_effect=RuntimeError("read")) as reference,
        ):
            with self.assertRaises(RuntimeError):
                texture_figures.main(["--frame", "4", *self.BASE])
        self.assertEqual(pathlib.Path("held-out"), reference.call_args.args[0])
        self.assertEqual({"hidden_cards": ("card",)}, traced.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()

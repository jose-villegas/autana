"""save_animation picks the format by name; a WebP keeps true colour and whole-ms delays, is lossy only where that is
smaller and not noticeable, and the same frames give the same bytes everywhere. clip joins AVIs through black."""
import hashlib
import io
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image, features

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from docs import figure_index, figures, plot_style  # noqa: E402
from render import avi_to_mp4  # noqa: E402
from render.compare_images import compare, load_frames  # noqa: E402
from test_render_compare import avi_bytes  # noqa: E402

PINNED_WEBP = "1.6.0"  # what the pinned Pillow (launcher/tools/render/requirements.txt) carries
SIDE = 48


def noisy(count):
    """Frames lossless coding is poor at: a drifting gradient under fixed-seed noise."""
    noise = np.random.default_rng(7)
    ramp = np.add.outer(np.arange(SIDE), np.arange(SIDE))
    return [np.stack([(ramp + 9 * index + noise.integers(0, 24, (SIDE, SIDE))) % 200 + 20] * 3, -1).astype(np.uint8)
            for index in range(count)]


def flat(count):
    """Frames lossless coding is best at: a block stepping over one colour."""
    frames = np.full((count, SIDE, SIDE, 3), (13, 77, 201), np.uint8)
    for index in range(count):
        frames[index, 4:12, 4 * index:4 * index + 8] = (250, 128, 3)
    return list(frames)


def solid(level, side=8):
    return np.full((side, side, 3), level, np.uint8)


def is_lossless(path):
    return b"VP8L" in path.read_bytes()


class Folder(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = pathlib.Path(directory.name)

    def avi(self, name, frames, dt_ms=100):
        path = self.folder / name
        height, width = frames[0].shape[:2]
        path.write_bytes(avi_bytes(width, height, frames, dt_ms))
        return path


class FormatTests(Folder):
    def test_the_suffix_picks_the_format(self):
        for name, wanted in (("a.gif", "GIF"), ("deep/a.webp", "WEBP")):
            figures.save_animation(flat(3), self.folder / name, 100)
            with Image.open(self.folder / name) as image:
                self.assertEqual((image.format, image.n_frames, image.info["loop"]), (wanted, 3, 0))

    def test_another_suffix_is_refused_and_writes_nothing(self):
        with self.assertRaisesRegex(ValueError, "a .gif or a .webp"):
            figures.save_animation(flat(2), self.folder / "a.png", 100)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_webp_keeps_whole_milliseconds_where_a_gif_keeps_centiseconds(self):
        frames = flat(4)
        figures.save_animation(frames, self.folder / "a.webp", 1000 / 15)
        figures.save_animation(frames, self.folder / "a.gif", 1000 / 15)
        self.assertEqual(figures.animation_delays(self.folder / "a.webp"), [67, 66, 67, 67])
        self.assertEqual(figures.animation_delays(self.folder / "a.gif"), [70, 60, 70, 70])

    def test_a_webp_takes_exactly_one_of_frame_ms_and_delays(self):
        for wrong in ({}, {"frame_ms": 50, "delays": [50, 50]}, {"delays": [50]}):
            with self.assertRaises(ValueError):
                figures.save_animation(flat(2), self.folder / "a.webp", **wrong)


class QualityTests(Folder):
    def test_noise_is_lossy_and_within_the_noticeable_distance(self):
        frames, out = noisy(4), self.folder / "a.webp"
        figures.save_animation(frames, out, 100)
        self.assertFalse(is_lossless(out))
        apart = figures.worst_frame_distance(np.stack(frames), [100] * 4, out)
        self.assertGreater(apart, 0)
        self.assertLessEqual(apart, figures.JUST_NOTICEABLE)

    def test_a_lossy_copy_past_the_noticeable_distance_is_not_kept(self):
        with mock.patch.object(figures, "JUST_NOTICEABLE", 0.0):
            figures.save_animation(noisy(4), self.folder / "a.webp", 100)
        self.assertTrue(is_lossless(self.folder / "a.webp"))

    def test_flat_colour_is_lossless_because_that_is_smaller(self):
        frames, out = flat(6), self.folder / "a.webp"
        figures.save_animation(frames, out, 100)
        self.assertTrue(is_lossless(out))
        self.assertIsNone(compare(load_frames(out), [Image.fromarray(frame) for frame in frames]))

    def test_lossless_rules_lossy_out(self):
        frames, out = noisy(3), self.folder / "a.webp"
        figures.save_animation(frames, out, 100, lossless=True)
        self.assertIsNone(compare(load_frames(out), [Image.fromarray(frame) for frame in frames]))

    def test_a_plot_is_lossless(self):
        fig, axis = plot_style.subplots(1, 1, (2, 2))
        with mock.patch.object(figures, "save_animation") as saved:
            plot_style.save_animation(fig, lambda index: axis.plot([0, index]), 2, self.folder / "a.webp", 10)
        self.assertIs(saved.call_args.kwargs["lossless"], True)

    def test_the_distance_pairs_frames_by_time_when_the_encoder_merged_some(self):
        frames = [solid(20), solid(20), solid(20), solid(200)]
        data = figures.webp_bytes([Image.fromarray(frame) for frame in frames], [50] * 4, lossless=True)
        self.assertEqual(figures.animation_delays(io.BytesIO(data)), [150, 50])
        self.assertEqual(figures.worst_frame_distance(np.stack(frames), [50] * 4, io.BytesIO(data)), 0)
        self.assertGreater(figures.worst_frame_distance(np.stack(frames[::-1]), [50] * 4, io.BytesIO(data)), 0.1)


class StableBytesTests(Folder):
    @unittest.skipUnless(features.version("webp") == PINNED_WEBP, "another libwebp writes other bytes")
    def test_both_modes_give_the_same_bytes_on_every_machine(self):
        for frames, wanted in (
                (noisy(4), "52f45d90263960531a5929215fdb2112225ecfaf1db4a5d1ebc1a65acacadb3a"),
                (flat(6), "c6ec2055f6ca19fdac94fbad74db72950d6dc57365e984937f6ab279c83ec62a")):
            figures.save_animation(frames, self.folder / "a.webp", 100)
            self.assertEqual(hashlib.sha256((self.folder / "a.webp").read_bytes()).hexdigest(), wanted)


class JoinTests(Folder):
    def test_a_fade_goes_through_black_at_the_named_cut_only(self):
        parts = [[solid(200)] * 10, [solid(100)] * 10]
        shown = [int(frame[0, 0, 0]) for frame in figures.join(parts, 10, (2,))]
        self.assertEqual(shown, [0, 66, 133] + [200] * 7 + [100] * 7 + [66, 33, 0])

    def test_no_fade_leaves_every_frame(self):
        parts = [[solid(200)] * 3, [solid(100)] * 2]
        self.assertEqual([int(frame[0, 0, 0]) for frame in figures.join(parts, 10)], [200] * 3 + [100] * 2)

    def test_a_fade_after_a_part_that_is_not_there_is_refused(self):
        for number in (0, 3):
            with self.assertRaisesRegex(ValueError, "of 2"):
                figures.join([[solid(1)], [solid(2)]], 10, (number,))

    def test_the_source_frames_are_not_dimmed(self):
        frame = solid(200)
        figures.join([[frame] * 6], 10, (1,))
        self.assertEqual(int(frame[0, 0, 0]), 200)

    def test_the_command_joins_avis_of_different_rates(self):
        first = self.avi("one.avi", [solid(40 + index) for index in range(10)], 50)
        second = self.avi("two.avi", [solid(140 + index) for index in range(10)], 100)
        out = self.folder / "a.webp"
        with mock.patch.object(figures, "save_animation") as saved:
            figures.main(["clip", str(first), str(second), str(out), "--fps", "10", "--fade", "2"])
        frames, path, frame_ms = saved.call_args.args
        self.assertEqual((len(frames), path, frame_ms), (15, out, 100))
        self.assertEqual([int(frame[0, 0, 0]) for frame in frames[3:12]],
                         [46, 48, 140, 141, 142, 143, 144, 145, 146])

    def test_a_cut_is_of_the_named_part_alone(self):
        first = self.avi("one.avi", [solid(40 + index) for index in range(10)])
        second = self.avi("two.avi", [solid(140 + index) for index in range(4)])
        command = ["clip", str(first), str(second), str(self.folder / "a.webp"), "--fps", "10", "--cut"]
        with mock.patch.object(figures, "save_animation") as saved:
            figures.main([*command, "1", "3", "6"])
        self.assertEqual([int(frame[0, 0, 0]) for frame in saved.call_args.args[0]], [43, 44, 45, 140, 141, 142, 143])
        with self.assertRaisesRegex(ValueError, "of 2"):
            figures.main([*command, "3", "0", "1"])


class PixelsTests(Folder):
    def test_one_pixel_is_kept_of_each_drawn_block(self):
        drawn = np.random.default_rng(1).integers(0, 256, (4, 6, 3), np.uint8)
        self.assertTrue(np.array_equal(figures.rendered_pixels(drawn.repeat(2, 0).repeat(2, 1), 2), drawn))

    def test_a_mixed_block_or_an_odd_size_is_refused(self):
        mixed = np.zeros((4, 4, 3), np.uint8)
        mixed[1, 1] = 9
        for frame in (mixed, np.zeros((5, 4, 3), np.uint8)):
            with self.assertRaisesRegex(ValueError, "whole 2x2"):
                figures.rendered_pixels(frame, 2)

    def test_the_command_writes_the_drawn_size(self):
        avi = self.avi("a.avi", [frame.repeat(2, 0).repeat(2, 1) for frame in flat(3)])
        figures.main(["clip", str(avi), str(self.folder / "a.webp"), "--fps", "10", "--pixels", "2"])
        with Image.open(self.folder / "a.webp") as image:
            self.assertEqual(image.size, (SIDE, SIDE))


class VideoTests(Folder):
    def test_every_frame_goes_to_the_encoder_at_the_avis_rate(self):
        avi = self.avi("a.avi", flat(3), 50)
        with mock.patch.object(avi_to_mp4, "VideoWriter") as writer:
            avi_to_mp4.main([str(avi), str(self.folder / "deep/a.mp4")])
        writer.assert_called_once_with(self.folder / "deep/a.mp4", 20)
        self.assertEqual(writer.return_value.add.call_count, 3)
        writer.return_value.close.assert_called_once_with(abort=False)

    def test_a_failed_frame_aborts_the_video(self):
        avi = self.avi("a.avi", flat(3), 50)
        with mock.patch.object(avi_to_mp4, "VideoWriter") as writer:
            writer.return_value.add.side_effect = OSError("disk full")
            with self.assertRaisesRegex(OSError, "disk full"):
                avi_to_mp4.convert(avi, self.folder / "a.mp4")
        writer.return_value.close.assert_called_once_with(abort=True)


class ShrinkTests(Folder):
    def test_a_webps_copy_is_a_webp_as_narrow_and_as_long_as_asked(self):
        source, out = self.folder / "a.webp", self.folder / "small.webp"
        figures.save_animation(flat(10), source, 1000 / 15)
        figures.shrink_animation(source, out, 24, 200)
        delays = figures.animation_delays(out)
        self.assertEqual(sum(delays), sum(figures.animation_delays(source)))
        self.assertGreaterEqual(min(delays), 200)
        with Image.open(out) as image:
            self.assertEqual((image.format, image.size), ("WEBP", (24, 24)))

    def test_the_index_shows_a_webp_by_its_copy(self):
        self.assertIn(".webp", figure_index.PICTURES)
        cell = figure_index.picture("docs/images/overview/a.webp", None)
        self.assertIn('href="../images/overview/a.webp"', cell)
        self.assertIn('src="figure-thumbnails/overview/a.webp"', cell)


if __name__ == "__main__":
    unittest.main()

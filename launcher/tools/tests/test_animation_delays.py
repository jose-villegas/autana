"""save_animation writes the frame delays it is given, and shrink_animation merges short frames and keeps the length."""
import pathlib
import sys
import unittest

import numpy as np
from PIL import Image, ImageColor, ImageSequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from docs import figures  # noqa: E402
import test_figures  # noqa: E402

# Consecutive frames differ, so Pillow does not merge two into one on saving.
COLOURS = ("red", "green", "blue", "white", "black", "yellow")


def clip_of(path, delays, size=(40, 20)):
    figures.save_animation([Image.new("RGB", size, COLOURS[index]) for index in range(len(delays))], path,
                           delays=delays)


def shown_colours(path):
    """The COLOURS entry nearest every frame's top-left pixel, for a shrunk copy is lossy."""
    with Image.open(path) as clip:
        pixels = [frame.convert("RGB").getpixel((0, 0)) for frame in ImageSequence.Iterator(clip)]
    return [min(COLOURS, key=lambda name: sum((a - b) ** 2 for a, b in zip(ImageColor.getrgb(name), pixel)))
            for pixel in pixels]


class Folder(test_figures.Folder):
    def shrunk(self, delays, min_ms, width=160, size=(40, 20)):
        clip_of(self.folder / "in.webp", delays, size)
        figures.shrink_animation(self.folder / "in.webp", self.folder / "out.webp", width, min_ms)
        return self.folder / "out.webp"


class SaveDelaysTests(Folder):
    def frames(self, count):
        return [Image.new("RGB", (4, 4), COLOURS[index]) for index in range(count)]

    def test_delays_are_written_exactly_whatever_sequence_holds_them(self):
        for kind in (list, tuple, np.array):
            with self.subTest(kind=kind.__name__):
                out = self.folder / "a.webp"
                figures.save_animation(self.frames(3), out, delays=kind([30, 70, 120]))
                self.assertEqual(figures.animation_delays(out), [30, 70, 120])

    def test_frame_ms_and_delays_together_are_refused(self):
        with self.assertRaisesRegex(ValueError, "not both or neither"):
            figures.save_animation(self.frames(2), self.folder / "a.webp", 100, delays=[100, 100])
        self.assertFalse((self.folder / "a.webp").exists())

    def test_neither_frame_ms_nor_delays_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not both or neither"):
            figures.save_animation(self.frames(2), self.folder / "a.webp")

    def test_a_delay_count_that_is_not_the_frame_count_is_refused(self):
        for delays in ([100], [100, 100, 100]):
            with self.subTest(count=len(delays)):
                with self.assertRaisesRegex(ValueError, f"{len(delays)} delays for 2 frames"):
                    figures.save_animation(self.frames(2), self.folder / "a.webp", delays=delays)


class ShrinkTests(Folder):
    def test_a_frame_exactly_at_the_minimum_stands_alone(self):
        out = self.shrunk([200, 300, 300], 200)
        self.assertEqual(figures.animation_delays(out), [200, 300, 300])

    def test_a_frame_just_under_the_minimum_absorbs_the_next(self):
        out = self.shrunk([190, 100, 300, 300], 200)
        self.assertEqual(figures.animation_delays(out), [290, 300, 300])
        source = shown_colours(self.folder / "in.webp")
        self.assertEqual(shown_colours(out), [source[0], source[2], source[3]])

    def test_a_short_last_frame_folds_into_the_one_before(self):
        out = self.shrunk([300, 400, 100], 200)
        self.assertEqual(figures.animation_delays(out), [300, 500])
        source = shown_colours(self.folder / "in.webp")
        self.assertEqual(shown_colours(out), source[:2])

    def test_a_copy_left_with_one_frame_is_a_still(self):
        for delays in ([300, 100], [100]):
            with self.subTest(delays=delays):
                out = self.shrunk(delays, 200)
                self.assertEqual(figures.animation_delays(out), [0])
                self.assertEqual(shown_colours(out), shown_colours(self.folder / "in.webp")[:1])

    def test_unequal_delays_keep_their_total(self):
        delays = [150, 50, 50, 300, 300]
        out = self.shrunk(delays, 200)
        self.assertEqual(figures.animation_delays(out), [200, 350, 300])
        self.assertEqual(sum(figures.animation_delays(out)), sum(delays))

    def test_a_wide_animation_is_scaled_to_the_width_and_keeps_its_shape(self):
        out = self.shrunk([300, 300], 200, width=160, size=(320, 80))
        with Image.open(out) as clip:
            self.assertEqual(clip.size, (160, 40))

    def test_an_animation_narrower_than_the_width_is_not_upscaled(self):
        out = self.shrunk([300, 300], 200, width=160, size=(40, 20))
        with Image.open(out) as clip:
            self.assertEqual(clip.size, (40, 20))


if __name__ == "__main__":
    unittest.main()

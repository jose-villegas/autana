"""plot_style saves figures and lossless animations and closes what it opens."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from docs import plot_style

from PIL import Image


class SaveTests(unittest.TestCase):
    def test_save_makes_the_folder_and_closes_the_figure(self):
        fig, _ = plot_style.subplots(1, 1, (2, 2))
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "deep" / "chart.png"
            plot_style.save(fig, path)
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
        self.assertNotIn(fig.number, plot_style.plt.get_fignums())

    def test_an_animation_keeps_its_frames_and_closes_the_figure(self):
        frames = 5
        fig, axis = plot_style.subplots(1, 1, (2, 2))
        line, = axis.plot([], [], color=plot_style.SLOTS[0])
        axis.set(xlim=(0, frames), ylim=(0, frames))
        seen = []

        def draw(index):
            seen.append(index)
            line.set_data([0, index + 1], [0, index + 1])

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "deep" / "chart.webp"
            plot_style.save_animation(fig, draw, frames, path, fps=10)
            with Image.open(path) as clip:
                self.assertEqual((clip.n_frames, clip.info["loop"]), (frames, 0))
                self.assertEqual(clip.convert("RGB").getpixel((0, 0)), (255, 255, 255))
            first = path.read_bytes()
            self.assertNotIn(fig.number, plot_style.plt.get_fignums())
            fig, axis = plot_style.subplots(1, 1, (2, 2))
            line, = axis.plot([], [], color=plot_style.SLOTS[0])
            axis.set(xlim=(0, frames), ylim=(0, frames))
            plot_style.save_animation(fig, draw, frames, path, fps=10)
            self.assertEqual(first, path.read_bytes())
        self.assertEqual(seen[:frames], list(range(frames)))
        self.assertNotIn(fig.number, plot_style.plt.get_fignums())


if __name__ == "__main__":
    unittest.main()

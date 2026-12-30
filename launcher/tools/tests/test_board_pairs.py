"""board_pairs.py: the blocks it writes from a capture of two arms, and the captures it refuses."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/demo"))
import board_pairs  # noqa: E402

LINE = "I (1) render_lab_profile: dynres_steps: {scene} step=4 184x224 dt=50ms first={first} n={n} {frames} quarter=portrait"
CHUNK = 32
VIEW_FRAMES = 40


def run(arm, scenes):
    """One run of `arm`: {scene: [(microseconds, triangles)]} as the board logs it."""
    lines = [f"arm: {arm}"]
    for scene, frames in scenes.items():
        for first in range(0, len(frames), CHUNK):
            part = frames[first:first + CHUNK]
            lines.append(LINE.format(scene=scene, first=first, n=len(part),
                                     frames=" ".join(f"{us}:1:1:{count}" for us, count in part)))
    return "\n".join(lines) + "\n"


def flights(us):
    return {scene: [(us, 100)] * 50 for scene in board_pairs.SCENES}


class LightDitherTests(unittest.TestCase):
    def test_both_settings_and_the_noise_are_given(self):
        text = "".join(run(arm, flights(us)) for arm, us in (("on", 60000), ("off", 58000), ("on", 60100), ("off", 58020)))
        said = board_pairs.light_dither(text).splitlines()
        self.assertEqual(len(said), len(board_pairs.SCENES))
        self.assertIn("60,050 us a frame on, 58,010 us off; two runs of one setting are up to 100 us apart.", said[0])


class FlatteningTests(unittest.TestCase):
    def street(self, us, moving=9999999):
        """Each view still at `us` more for each view, its first and last frames, between two views, at `moving`."""
        frames = []
        for view in range(len(board_pairs.SPOTS)):
            still = [(us + 1000 * view, 500 + view)] * VIEW_FRAMES
            still[:9], still[35:] = [(moving, 7)] * 9, [(moving, 7)] * (VIEW_FRAMES - 35)
            frames += still
        return {"bistro-textures": frames[:-1]}

    def test_a_view_counts_its_still_frames_alone(self):
        text = "".join(run(arm, self.street(us)) for arm, us in
                       (("without", 60000), ("with", 50000), ("without", 61000), ("with", 51000)))
        views = board_pairs.held_views(text)
        self.assertEqual(views["balcony"], {"without": (500, 60.5), "with": (500, 50.5)})
        self.assertEqual(views["sign"], {"without": (502, 62.5), "with": (502, 52.5)})


class CaptureTests(unittest.TestCase):
    def refused(self, text, why):
        with self.assertRaisesRegex(ValueError, why):
            board_pairs.read(text, ("on", "off"))

    def test_a_flight_the_harness_ran_again_counts_once(self):
        """The first test after a boot runs twice when its first run left heap in use, and the second is judged."""
        again = run("on", flights(7000)) + run("on", flights(1000)).split("\n", 1)[1]
        runs = board_pairs.read(again + "".join(run(arm, flights(1000)) for arm in ("off", "on", "off")), ("on", "off"))
        self.assertEqual(runs["on"][0], {scene: [(1.0, 100)] * 50 for scene in board_pairs.SCENES})

    def test_a_capture_short_of_a_run_or_of_frames_is_refused(self):
        runs = [run(arm, flights(1)) for arm in ("on", "off", "on", "off")]
        self.assertEqual(set(board_pairs.read("".join(runs), ("on", "off"))), {"on", "off"})
        self.refused("".join(runs[:3]), "the runs are")
        self.refused("".join(runs).replace("first=32", "first=31", 1), "misses frames")
        self.refused("".join(runs).replace("n=32", "n=33", 1), "broken line")
        short = {scene: frames[:-1] for scene, frames in flights(1).items()}
        self.refused("".join([*runs[:3], run("off", short)]), "different frames")


if __name__ == "__main__":
    unittest.main()

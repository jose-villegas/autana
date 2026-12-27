"""Checks what a stopped mesh bake keeps: which stages it takes again, and that device objects survive the file."""

import pathlib
import pickle
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.bake_stages import Stages  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

FLOOR = np.array([[0, 0, 0], [4, 0, 0], [0, 0, 4], [4, 0, 4]], float), np.array([[0, 2, 1], [1, 2, 3]])


class StagesTests(unittest.TestCase):
    def setUp(self):
        self.folder = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "stages"

    def make(self, value):
        self.made.append(value)
        return value

    def kept(self, key, value, *, stage="a", part="", keep_after=0.0):
        self.made = []
        result = Stages(self.folder, lambda stage: key + stage, keep_after).kept(stage, lambda: self.make(value), part)
        return result, bool(self.made)

    def test_a_stage_is_made_once_for_a_key_and_part(self):
        self.assertEqual(self.kept("k", 1), (1, True))
        self.assertEqual(self.kept("k", 2), (1, False))
        self.assertEqual(self.kept("other", 3), (3, True))
        self.assertEqual(self.kept("k", 4, part=7), (4, True))
        self.assertEqual(self.kept("k", 5, stage="b"), (5, True))

    def test_a_quick_stage_is_not_kept_and_its_key_never_made(self):
        stages = Stages(self.folder, lambda stage: self.fail("the key of a quick stage was made"), 60.0)
        self.assertEqual(stages.kept("a", lambda: 1), 1)
        self.assertFalse(self.folder.exists())

    def test_a_save_cut_short_is_not_taken(self):
        with self.assertRaises(Exception):
            self.kept("k", lambda: None)  # A function defined here cannot be saved.
        self.assertEqual(self.kept("k", 1), (1, True))

    def test_a_made_file_leaves_no_stage(self):
        self.kept("k", 1)
        Stages(self.folder, str).clear()
        self.assertEqual(self.kept("k", 2), (2, True))


@needs_llvm
class DeviceObjectTests(unittest.TestCase):
    def test_a_ray_query_and_its_hit_filter_answer_the_same_after_loading(self):
        from r3d.light import AlphaTest
        from r3d.ray_query import RayQuery

        points, tris = FLOOR
        source = SimpleNamespace(p=points, tri_v=tris, tri_m=np.zeros(2, int), textures=[None])
        query = RayQuery(points, tris, hit_filter=AlphaTest(source, None, np.array([False, True])))
        origins = np.array([[1., 1., 1.], [3., 1., 3.]])
        down = np.tile([0., -1., 0.], (2, 1))
        before = query.first_hits(origins, down)
        after = pickle.loads(pickle.dumps(query)).first_hits(origins, down)
        self.assertEqual(before[0].tolist(), [True, False])
        for old, new in zip(before, after):
            np.testing.assert_array_equal(old, new)

    def test_bounced_light_is_the_same_after_loading(self):
        from tests.soup import path_light

        light = path_light()
        at = np.array([[0., 1., 0.], [2., 0., 0.]]), np.array([[1., 0., 0.], [0., 1., 0.]])
        before = light.bounce(*at, 1e-3)
        self.assertGreater(before.max(), 0)
        np.testing.assert_array_equal(before, pickle.loads(pickle.dumps(light)).bounce(*at, 1e-3))


if __name__ == "__main__":
    unittest.main()
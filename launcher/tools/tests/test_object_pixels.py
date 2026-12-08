"""object_pixels.py: per-object pixel counts and the objects one capture erases."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'render'))
import object_pixels  # noqa: E402

MAIN = {(0, 'chair'): 40, (0, 'wall'): 900, (1, 'chair'): 12, (1, 'table'): 30, (1, 'sign'): 5}
BRANCH = {(0, 'chair'): 40, (0, 'wall'): 880, (1, 'table'): 3, (1, 'card'): 9}


class ObjectPixelsTests(unittest.TestCase):
    def test_erased_takes_the_path_as_its_unit_and_names_the_busiest_frame(self):
        # The chair draws nothing in frame 1, but it draws along the path: only the sign is erased.
        self.assertEqual(object_pixels.erased(MAIN, BRANCH), [(5, 'sign', 1)])

    def test_reduced_lists_objects_under_the_share_of_their_path_pixels(self):
        self.assertEqual(object_pixels.reduced(MAIN, BRANCH, 0.5), [(0.1, 30, 3, 'table', 1)])

    def test_compare_fails_on_an_erased_object_and_passes_without_one(self):
        with tempfile.TemporaryDirectory() as root:
            paths = {name: str(pathlib.Path(root, f'{name}.csv')) for name in ('main', 'branch')}
            object_pixels.write_counts(paths['main'], MAIN)
            object_pixels.write_counts(paths['branch'], BRANCH)
            self.assertEqual(object_pixels.read_counts(paths['main']), MAIN)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                failed = object_pixels.main(['compare', paths['main'], paths['branch'], '--reduced', '0.5'])
                passed = object_pixels.main(['compare', paths['branch'], paths['branch']])
        self.assertEqual((failed, passed), (1, 0))
        self.assertIn('sign: A 5 px, most at frame 1', out.getvalue())
        self.assertIn('table: 0.10, A 30 px, B 3 px, most at frame 1', out.getvalue())

if __name__ == '__main__':
    unittest.main()

"""Publication and cleanup of files written through atomic_output."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_output import atomic_output


class AtomicOutput(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "result"

    def test_text_published_only_after_close(self):
        with atomic_output(self.target, newline="\n") as out:
            out.write("café\n")
            out.flush()
            self.assertFalse(self.target.exists())
        self.assertTrue(out.closed)
        self.assertEqual(self.target.read_bytes(), "café\n".encode())
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_binary_replaces_existing_file(self):
        self.target.write_bytes(b"old")
        with atomic_output(self.target, binary=True) as out:
            out.write(b"\xff\x00\n")
            self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(self.target.read_bytes(), b"\xff\x00\n")

    def test_interruption_removes_partial(self):
        with self.assertRaises(KeyboardInterrupt):
            with atomic_output(self.target) as out:
                out.write("unfinished")
                raise KeyboardInterrupt
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_exception_keeps_existing_file(self):
        self.target.write_bytes(b"old")
        with self.assertRaises(ValueError):
            with atomic_output(self.target) as out:
                out.write("unfinished")
                raise ValueError
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_replace_failure_cleans_up(self):
        self.target.write_bytes(b"old")
        with mock.patch("os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            with atomic_output(self.target) as out:
                out.write("new")
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_overlapping_writers_publish_independently(self):
        with atomic_output(self.target) as first:
            first.write("first")
            with atomic_output(self.target) as second:
                self.assertNotEqual(first.name, second.name)
                second.write("second")
            self.assertEqual(self.target.read_bytes(), b"second")
        self.assertEqual(self.target.read_bytes(), b"first")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

"""flattening_start.py: what it swaps in the simplifier still exists there and takes the settled error past any limit."""
import inspect
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "launcher/demo/bistro"), str(ROOT / "launcher/tools")]
import flattening_start  # noqa: E402
from r3d import simplify  # noqa: E402
from r3d.objects import allocate  # noqa: E402


class SettledTests(unittest.TestCase):
    def test_every_part_takes_the_settled_error_and_no_limit_refuses_it(self):
        parts = [types.SimpleNamespace(name=name) for name in ("wall", "hedge")]
        error, within, room = flattening_start.settled()
        with error, within, room, mock.patch.object(allocate, "piece_count", lambda part, *at: (part.name, *at)):
            shared = allocate.allocate(parts, 1, 1, (0, 0), None, allocate.Splits())
            allocate.check(10**9, 10**9, 1, 1)
        settled = flattening_start.ERROR, flattening_start.FLOOR_SHARE
        self.assertEqual((shared.error, shared.floor_share), settled)
        self.assertEqual(shared.counts, {name: (name, *settled) for name in ("wall", "hedge")})
        with self.assertRaises(allocate.BudgetError):
            allocate.check(10**9, 10**9, 1, 1)

    def test_openings_close_with_the_settled_room(self):
        self.assertEqual(list(inspect.signature(simplify._seal_between).parameters)[3], "room")
        with mock.patch.object(simplify, "_seal_between") as close:
            _, _, room = flattening_start.settled()
            with room:
                simplify._seal_between("probes", "passes", 1.0, "own room", "fits")
        self.assertEqual(tuple(close.call_args.args[3]), flattening_start.ROOM)


if __name__ == "__main__":
    unittest.main()

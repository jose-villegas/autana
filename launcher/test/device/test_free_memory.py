"""Free internal memory with the shell up, against what a skin with its light table takes."""
import re

import pytest

from console_pytest import REPLY_TIMEOUT_S

# Internal bytes on a diagnostics build: a held skin in suite_scene.c, and the table light_table_join() adds to it.
HELD_SKIN_BYTES = 18792
LIGHT_TABLE_BYTES = 1024
# Free bytes outside the largest block came to 148 there.
MARGIN_BYTES = 256
FLOOR_BYTES = HELD_SKIN_BYTES + LIGHT_TABLE_BYTES + MARGIN_BYTES


def test_the_shell_leaves_room_for_a_lit_skin(console):
    dut = console.dut
    if hasattr(dut, "qemu"):
        pytest.skip("the floor was measured on a board")
    console.exchange("HOME", r"HOME_OK[^\r\n]*")
    # The first job starts core 1's worker, which keeps its stack from then on; drawing a skin starts it too.
    dut.write("RUNSUITE suite_job")
    dut.expect(rb"RUNSUITE_COMPLETE name=suite_job found=1[^\r\n]*", timeout=REPLY_TIMEOUT_S)
    reply = console.exchange("HEAP", r"HEAP free=\d+ [^\r\n]*")
    free = int(re.match(r"HEAP free=(\d+)", reply)[1])
    assert free >= FLOOR_BYTES, f"{FLOOR_BYTES - free} bytes short of {FLOOR_BYTES}: {reply}"

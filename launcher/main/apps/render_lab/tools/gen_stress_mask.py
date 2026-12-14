"""Generate the stress foliage LTEX from its perforated disc and the shared MASK1 mip rule."""

import sys
from pathlib import Path

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parents[2] / "tools"))

from build.c_header import read_define
from r3d.texture import texture_asset

STRESS = APP / "stress"
SIZE_LOG2 = read_define(STRESS / "stress_preset.h", "STRESS_MASK_SIZE_LOG2")
TINT = 128
ROW_BYTES = 16
DISC = """
............########............
.........###.###.######.........
.......##########.##.####.......
......#.##..##############......
.....###.#############.####.....
....########################....
...##..#####.################...
..###.########################..
..###.###########.###.##.####...
.#.##########.###.###.#########.
.###########.##################.
.#####.#################.##.###.
#####.####.#############.#######
.############.###.#######..#####
##########.########..###########
#####.#########.################
##############.##.#######.##.###
##########.################.####
########.#.############.######.#
#########################.######
..##.################.#########.
.##############################.
.#######.#########.##########.#.
..######.#####.###############..
..####################.###.###..
...####.###########.##.######...
....#.##.########.#####.####....
.....########.##.######.###.....
.......####.#####..#######......
.......############.#####.......
.........#.###.########.........
............#######.............
""".split()


def main():
    bits = np.array([list(row) for row in DISC]) == "#"
    if bits.shape != (1 << SIZE_LOG2,) * 2:
        raise ValueError("stress disc must fill the preset's texture")
    page = texture_asset.mask_texture(bits, SIZE_LOG2 - texture_asset.MASK1_SIZE_LOG2_MIN + 1)
    page.tint = (TINT,) * texture_asset.TINT_RGB
    data = texture_asset.pack_ltex(page)
    lines = ["/* GENERATED FILE - do not edit.",
             " * python tools/gen_stress_mask.py > stress/stress_mask_generated.h",
             " */",
             "#pragma once", "", "#include <stdint.h>", "", "static const uint8_t stress_mask_ltex[] = {"]
    for start in range(0, len(data), ROW_BYTES):
        lines.append("    " + ", ".join(f"0x{value:02x}" for value in data[start:start + ROW_BYTES]) + ",")
    lines.append("};")
    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode())


if __name__ == "__main__":
    main()

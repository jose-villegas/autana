"""Generate the stress foliage and railing LTEX entries: the foliage card's perforated disc and a railing's rails
and bars, each through the shared MASK1 mip rule."""

import sys
from pathlib import Path

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parents[2] / "tools"))

from build.c_header import read_define
from r3d.texture import texture_asset

STRESS = APP / "stress"
HEADER = STRESS / "stress_preset.h"
SIZE_LOG2 = read_define(HEADER, "STRESS_MASK_SIZE_LOG2")
RAILING = {name: read_define(HEADER, f"STRESS_RAILING_{name}") for name in ("BARS", "PITCH", "INSET", "RAIL")}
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


def railing_parts():
    """The railing's rails, top then bottom, then its bars, each (x0, y0, x1, y1) in texels, ends excluded."""
    side = 1 << SIZE_LOG2
    inset, rail, pitch, bars = RAILING["INSET"], RAILING["RAIL"], RAILING["PITCH"], RAILING["BARS"]
    last = inset + pitch * (bars - 1)
    if last >= side - inset:
        raise ValueError("stress railing bars must fit inside the texture")
    bottom = side - inset - rail
    rails = [(inset, top, last + 1, top + rail) for top in (inset, bottom)]
    return rails + [(x, inset + rail, x + 1, bottom) for x in range(inset, last + 1, pitch)]


def railing():
    """The railing mask: the texels its parts cover."""
    bits = np.zeros((1 << SIZE_LOG2,) * 2, bool)
    for x0, y0, x1, y1 in railing_parts():
        bits[y0:y1, x0:x1] = True
    return bits


def ltex(bits):
    if bits.shape != (1 << SIZE_LOG2,) * 2:
        raise ValueError("stress mask must fill the preset's texture")
    page = texture_asset.mask_texture(bits, SIZE_LOG2 - texture_asset.MASK1_SIZE_LOG2_MIN + 1)
    page.tint = (TINT,) * texture_asset.TINT_RGB
    return texture_asset.pack_ltex(page)


def array(name, data):
    lines = ["", f"static const uint8_t {name}[] = {{"]
    for start in range(0, len(data), ROW_BYTES):
        lines.append("    " + ", ".join(f"0x{value:02x}" for value in data[start:start + ROW_BYTES]) + ",")
    return lines + ["};"]


def main():
    lines = ["/* GENERATED FILE - do not edit.",
             " * python tools/gen_stress_mask.py > stress/stress_mask_generated.h",
             " */",
             "#pragma once", "", "#include <stdint.h>"]
    lines += array("stress_mask_ltex", ltex(np.array([list(row) for row in DISC]) == "#"))
    lines += array("stress_railing_ltex", ltex(railing()))
    lines += ["", "/* The railing's rails and bars, x0, y0, x1, y1 in texels, ends excluded: the bars twin draws each. */",
              "static const uint8_t stress_railing_parts[][4] = {"]
    lines += ["    {" + ", ".join(str(v) for v in part) + "}," for part in railing_parts()]
    lines += ["};"]
    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode())


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Sample a device screenshot into a sand-grid header.

Usage: python gen_captured_slope.py <screenshot.png> > captured_slope_data.h

The screenshot is the raw 368x448 framebuffer at NORMAL quality (4px cells,
a 92x112 grid), in the sim's own coordinate frame - no shell rotation. Each
cell's centre pixel is sampled and classified by colour, then the 92x112
result is upscaled 2x (nearest, each source cell becomes a 2x2 block) to the
184x224 grid the perf suite's own scenes use.

Colour thresholds, read off this scene's own histogram (only these three
classes appear in it):
  - empty: every channel below 20 (the background sits at (8, 12, 16))
  - water: blue-dominant (B > R) - covers every blue shade and the white
    foam flecks on a wave crest, which still carry B slightly above R
  - sand:  everything else (red-dominant, R >= B)

stdlib only - no Pillow. PNG must be 8-bit RGB (colour type 2), no
interlacing, which is what the capture tool writes.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
from gfx.image_io import read_png  # noqa: E402

CELL_PX = 4
DEST_SCALE = 2
MAT_SAND = 1
MAT_WATER = 2
MASS_MAX = 15


def cell_make(material, variant):
    return ((material & 0xF) << 4) | (variant & 0xF)


EMPTY = 0
SAND = cell_make(MAT_SAND, 0)
WATER = cell_make(MAT_WATER, MASS_MAX)


def classify(r, g, b):
    if r < 20 and g < 20 and b < 20:
        return EMPTY
    if b > r:
        return WATER
    return SAND


def main():
    if len(sys.argv) != 2:
        sys.stderr.write(__doc__)
        sys.exit(1)

    png_path = sys.argv[1]
    image = read_png(Path(png_path).read_bytes(), rgb_only=True)
    w, h = image.width, image.height
    if w % CELL_PX != 0 or h % CELL_PX != 0:
        raise ValueError("panel size must be a multiple of %d" % CELL_PX)
    src_w, src_h = w // CELL_PX, h // CELL_PX

    grid = [EMPTY] * (src_w * src_h)
    for cy in range(src_h):
        for cx in range(src_w):
            sx = cx * CELL_PX + CELL_PX // 2
            sy = cy * CELL_PX + CELL_PX // 2
            grid[cy * src_w + cx] = classify(*image.pixel(sx, sy))

    dest_w, dest_h = src_w * DEST_SCALE, src_h * DEST_SCALE
    dest = [EMPTY] * (dest_w * dest_h)
    for cy in range(src_h):
        for cx in range(src_w):
            v = grid[cy * src_w + cx]
            for oy in range(DEST_SCALE):
                for ox in range(DEST_SCALE):
                    dx = cx * DEST_SCALE + ox
                    dy = cy * DEST_SCALE + oy
                    dest[dy * dest_w + dx] = v

    out = sys.stdout
    out.write(
        "/*\n"
        " * A perf-suite fixture: a device screenshot of a sand pile against a\n"
        " * diagonal water surface, sampled into the suite's grid by\n"
        " * tools/gen_captured_slope.py. The screenshot is not in the repository,\n"
        " * so this table is the scene's source; a new scenario is a new capture.\n"
        " */\n"
    )
    out.write("#pragma once\n\n")
    out.write("#include <stdint.h>\n\n")
    out.write("#define CAPTURED_SLOPE_W %d\n" % dest_w)
    out.write("#define CAPTURED_SLOPE_H %d\n\n" % dest_h)
    out.write("/* One row of the grid per line. */\n/* clang-format off */\n")
    out.write("static const uint8_t captured_slope_cells[CAPTURED_SLOPE_W * CAPTURED_SLOPE_H] = {\n")
    for y in range(dest_h):
        row = dest[y * dest_w : (y + 1) * dest_w]
        out.write("    " + ",".join(str(v) for v in row) + ",\n")
    out.write("};\n/* clang-format on */\n")


if __name__ == "__main__":
    main()

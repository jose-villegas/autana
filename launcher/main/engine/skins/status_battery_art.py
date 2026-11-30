"""Draw the nine-slice battery outline beside this script."""

import pathlib
import re
import tomllib

from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
STYLE = HERE.parents[1] / "ui" / "controls" / "ui_style.h"
SOURCE_SIZE = (16, 16)
TERMINAL_HEIGHT = 4


def main():
    """Keep the baked rim in the same ink as the packless outline."""
    desc = tomllib.loads((HERE / "status_battery.image.toml").read_text())
    left, top, right, bottom = desc["border"]
    ink = re.search(r"^#define UI_SHELL_TEXT\s+0x([0-9A-Fa-f]{6})$", STYLE.read_text(), re.M)[1]
    image = Image.new("RGBA", SOURCE_SIZE)
    draw = ImageDraw.Draw(image)
    width, height = SOURCE_SIZE
    body_right = width - (right - left)
    draw.rectangle((0, 0, body_right - 1, height - 1), fill=f"#{ink}")
    draw.rectangle((left, top, body_right - left - 1, height - bottom - 1), fill=(0, 0, 0, 0))
    terminal_y = (height - TERMINAL_HEIGHT) // 2
    draw.rectangle((body_right, terminal_y, width - 1, terminal_y + TERMINAL_HEIGHT - 1), fill=f"#{ink}")
    image.save(HERE / desc["source"])


if __name__ == "__main__":
    main()

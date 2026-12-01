"""Generate the status bar's nine-slice battery artwork.

Run `python launcher/main/engine/skins/status_battery_art.py` from the repo root.
"""

import pathlib
import sys
import tomllib

from PIL import Image, ImageDraw

LAUNCHER = pathlib.Path(__file__).resolve().parents[3]
ENTRY = pathlib.Path(__file__).with_name("status_battery.image.toml")
sys.path.insert(0, str(LAUNCHER / "tools"))

from build.c_header import read_define  # noqa: E402

RIM = 2
TERMINAL_HEIGHT = 4
INNER_WIDTH, INNER_HEIGHT = 32, 16


def main():
    values = tomllib.loads(ENTRY.read_text(encoding="utf-8"))
    left, top, right, bottom = values["border"]
    fill_gap = left - RIM
    terminal_width = right - left
    cavity_width = INNER_WIDTH + 2 * fill_gap
    body_width = cavity_width + 2 * RIM
    height = INNER_HEIGHT + top + bottom
    width = body_width + terminal_width
    terminal_y = (height - TERMINAL_HEIGHT) // 2
    shell_text = read_define(LAUNCHER / "main/ui/controls/ui_style.h", "UI_SHELL_TEXT")
    ink = tuple(shell_text.to_bytes(3, "big"))

    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, body_width - 1, height - 1), fill=ink)
    draw.rectangle((RIM, RIM, body_width - RIM - 1, height - RIM - 1), fill=(0, 0, 0, 0))
    draw.rectangle((body_width, terminal_y, width - 1, terminal_y + TERMINAL_HEIGHT - 1), fill=ink)
    image.save(ENTRY.with_name(values["source"]))


if __name__ == "__main__":
    main()

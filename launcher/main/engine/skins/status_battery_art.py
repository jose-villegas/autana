"""Generate the status bar's nine-slice battery artwork.

Run `python launcher/main/engine/skins/status_battery_art.py` from the repo root.
Rewrites the PNG and the border in status_battery.image.toml.
"""

import pathlib
import tomllib

from PIL import Image, ImageDraw

ART = pathlib.Path(__file__).with_name("status_battery.image.toml")


def main():
    text = ART.read_text(encoding="utf-8")
    values = tomllib.loads(text)
    art = values["art"]
    ink = art["ink"]
    rim = art["rim"]
    inset = rim + art["fill_gap"]
    inner_width, inner_height = art["inner_size"]
    body_width = inner_width + 2 * inset
    height = inner_height + 2 * inset
    terminal_width, terminal_height = art["terminal_size"]
    width = body_width + terminal_width
    terminal_y = (height - terminal_height) // 2

    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, body_width - 1, height - 1), fill=ink)
    draw.rectangle((rim, rim, body_width - rim - 1, height - rim - 1), fill=(0, 0, 0, 0))
    draw.rectangle((body_width, terminal_y, width - 1, terminal_y + terminal_height - 1), fill=ink)
    image.save(ART.with_name(values["source"]))

    lines = text.splitlines()
    border_line = next(i for i, line in enumerate(lines) if line.partition("=")[0].strip() == "border")
    lines[border_line] = f"border = [{inset}, {inset}, {inset + terminal_width}, {inset}]"
    ART.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

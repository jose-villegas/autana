"""The screenshot wire protocol and decoder: a pure library, imported by
scripts/device/device.py's own `screenshot` subcommand (autana's `autana
screenshot`) so there is exactly one decoder to drift out of sync with the
device. Opening the port is the caller's job (see device.py's own capture,
which does it under the device lock), so this module never touches one
itself.

Sends the trigger word over the console UART (see main/console/console.c)
and reads the response back out of the same stream idf_monitor would
otherwise be showing as logs: a SCREENSHOT_BEGIN line announcing the byte
count, one SCREENSHOT_DATA: line per base64-encoded chunk, one
SCREENSHOT_STATE: line of plain-text JSON (device state at that same frame:
sensors, memory, clock; see console_screenshot_dump()'s own comment in
main/shell/console/console_screenshot.c for the field list), and a
SCREENSHOT_END line, or, in place of all of those, one
SCREENSHOT_REFUSED: line giving the reason, which ends the run at once
rather than at the timeout. Anything else on the wire, ordinary
ESP_LOG output in particular, is ignored rather than treated as an
error, since the device keeps logging normally while it streams.

The device streams a bottom-up BMP. gfx.image_io converts its rows to PNG
in memory under ESP-IDF's Python without Pillow. write_capture() writes a
same-named .json beside the .png if a SCREENSHOT_STATE: line arrived.
"""

import base64
import json
import os
import re
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/lib"))

import board_serial  # noqa: E402
from gfx.image_io import encode_png, read_bmp, read_png  # noqa: E402
from build.c_header import read_define  # noqa: E402

# autana runs this and asks the device, never launcher/main, so the size comes from the vendor
# BSP's header; board_panel.c asserts board.toml's [panel] equals it.
DISPLAY_HEADER = (Path(__file__).resolve().parents[2] / "components" / "esp32_s3_touch_amoled_1_8"
                  / "include" / "bsp" / "display.h")
PANEL_WIDTH = read_define(DISPLAY_HEADER, "BSP_LCD_H_RES")
PANEL_HEIGHT = read_define(DISPLAY_HEADER, "BSP_LCD_V_RES")

BEGIN_RE = re.compile(r"^SCREENSHOT_BEGIN size=(\d+)$")
DATA_PREFIX = "SCREENSHOT_DATA:"
STATE_PREFIX = "SCREENSHOT_STATE:"
REFUSED_PREFIX = "SCREENSHOT_REFUSED:"
END_LINE = "SCREENSHOT_END"

TRIGGER = b"SCREENSHOT\n"


class ScreenshotRefused(RuntimeError):
    """The device answered with a SCREENSHOT_REFUSED: line; its own message
    is this exception's, e.g. "band mode, and no room in PSRAM..."."""


def bmp_bytes_to_png(bmp: bytes) -> bytes:
    image = read_bmp(bmp)
    return encode_png(image.width, image.height, image.rows)


# The turn a screenshot gets when no view is asked for: landscape, the same
# turn whichever way the board is held.
DEFAULT_TURN_QUARTER = 3


def panel_point(x, y, quarter, width=PANEL_WIDTH, height=PANEL_HEIGHT):
    """The panel pixel that turn_png(png, quarter) moved to (x, y), for a
    width x height panel image: turn_png's inverse, for one point. The
    panel's frame is the one the framebuffer's bytes and the touch points
    TAP, PRESS and DRAG take are in, whichever way the board is held.
    ValueError when (x, y) lies outside the turned image."""
    quarter %= 4
    shown_width, shown_height = (height, width) if quarter % 2 else (width, height)
    if not (0 <= x < shown_width and 0 <= y < shown_height):
        raise ValueError(f"({x}, {y}) is outside the {shown_width} x {shown_height} screenshot")
    if quarter == 1:
        return y, height - 1 - x
    if quarter == 2:
        return width - 1 - x, height - 1 - y
    if quarter == 3:
        return width - 1 - y, x
    return x, y


def turn_png(png: bytes, quarter: int) -> bytes:
    """Turn an RGB PNG made by bmp_bytes_to_png() clockwise by `quarter`."""
    quarter %= 4
    if quarter == 0:
        return png

    image = read_png(png, rgb_only=True, unfiltered=True)
    width, height = image.width, image.height
    rows = turn_rgb_rows(image.rows, width, height, quarter)
    out_width, out_height = (height, width) if quarter % 2 else (width, height)
    return encode_png(out_width, out_height, rows)


def turn_rgb_rows(rows, width, height, quarter=DEFAULT_TURN_QUARTER):
    """RGB rows turned clockwise, shared by screenshots and panel video."""
    quarter %= 4
    if quarter == 1:
        rows = [b"".join(rows[height - 1 - x][y * 3:y * 3 + 3] for x in range(height))
                for y in range(width)]
    elif quarter == 2:
        rows = [b"".join(row[x * 3:x * 3 + 3] for x in range(width - 1, -1, -1))
                for row in reversed(rows)]
    elif quarter == 3:
        rows = [b"".join(rows[x][(width - 1 - y) * 3:(width - y) * 3] for x in range(height))
                for y in range(width)]

    return rows


def read_screenshot(port, timeout, on_status=None):
    """Trigger one capture on an already-open connection and return
    (png_bytes, state_json_or_None).

    `port` is only read from and written to - opening it (including the
    DTR/RTS setup that keeps the board from resetting, see device.py's
    open_serial()) and closing it stay the caller's, since a capture is one
    thing to do on a connection already open under whatever the caller's own
    reason for holding it is (a bare port here, the device lock there).
    Raises ScreenshotRefused if the device refuses, RuntimeError if a
    complete capture never arrives within `timeout`. `on_status(message)` is
    called with each progress line, defaulting to nothing.
    """
    if on_status is None:
        def on_status(message):
            pass

    deadline = time.monotonic() + timeout
    buffer = ""
    total_size = None
    chunks = []
    received_b64_chars = 0
    state_json = None

    # Printed immediately, before anything blocks: without this, a slow but
    # perfectly healthy capture prints nothing at all until it either
    # finishes or times out, and looks identical to a genuine hang for the
    # whole timeout in between.
    on_status(f"sent trigger, waiting for the device (up to {timeout:g}s for a full frame)...")
    last_progress = time.monotonic()

    port.reset_input_buffer()
    port.write(TRIGGER)
    last_trigger_sent = time.monotonic()

    while True:
        # Before the read, and judged after it: a host that stalls still
        # takes in what is waiting before it gives up or asks again.
        now = time.monotonic()
        chunk = board_serial.read_ready(port)
        if chunk:
            buffer += chunk.decode("utf-8", errors="replace")

        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.rstrip("\r")

            if line.startswith(REFUSED_PREFIX):
                raise ScreenshotRefused(line[len(REFUSED_PREFIX):].strip())

            if total_size is None:
                m = BEGIN_RE.match(line)
                if m:
                    total_size = int(m.group(1))
                    on_status(f"  capturing {total_size} bytes...")
                continue

            if line == END_LINE:
                data = base64.b64decode("".join(chunks))
                if len(data) != total_size:
                    on_status(f"warning: decoded {len(data)} bytes but the device "
                             f"announced {total_size}")
                return bmp_bytes_to_png(data), state_json

            if line.startswith(STATE_PREFIX):
                state_json = line[len(STATE_PREFIX):]
                continue

            if line.startswith(DATA_PREFIX):
                encoded = line[len(DATA_PREFIX):]
                chunks.append(encoded)
                received_b64_chars += len(encoded)
            # anything else on the wire is ordinary log output - ignored

        if now >= deadline:
            break

        # Resend the trigger periodically until SCREENSHOT_BEGIN shows up. A
        # single lost byte is easy to hit right after flashing: flashing
        # resets the board, and if this runs before the firmware has gotten
        # through POST and the boot animation to install its UART listener,
        # the one-shot trigger arrives before anything is reading for it and
        # is gone for good - otherwise indistinguishable from a genuine hang,
        # since the firmware comes up moments later in a perfectly normal,
        # listening state that will happily answer the NEXT one.
        if total_size is None and now - last_trigger_sent >= 5.0:
            on_status("  ... no response yet, resending trigger (the device may still be booting)")
            port.write(TRIGGER)
            last_trigger_sent = now

        if now - last_progress >= 3.0:
            if total_size is None:
                on_status("  ... still waiting for SCREENSHOT_BEGIN (nothing recognizable seen yet)")
            else:
                received_bytes = received_b64_chars * 3 // 4
                pct = min(100, received_bytes * 100 // max(total_size, 1))
                on_status(f"  ... {pct}% ({received_bytes}/{total_size} bytes)")
            last_progress = now

    if total_size is None:
        raise RuntimeError(
            f"timed out after {timeout:g}s without a complete capture. never saw a "
            "SCREENSHOT_BEGIN line - is the firmware built with the screenshot listener "
            "(shell/console/console_screenshot.c), and is it actually running (not stuck in the boot "
            "animation or a crash loop)?")
    raise RuntimeError(
        f"timed out after {timeout:g}s without a complete capture. saw SCREENSHOT_BEGIN "
        f"size={total_size} but never SCREENSHOT_END - the transfer started but did not finish.")


def write_capture(out, png, state_json, image_turn_quarter=None):
    """png/.json beside each other, `out`'s extension replaced with .png.
    Returns (png_path, state_path_or_None); a state_json that fails to parse as JSON
    is still written, raw, to state_path - this both validates the device's
    own formatting (screenshot.c's snprintf() is hand-rolled, not a JSON
    library - see suite_device_state.c for what IS verified, on a host, ahead
    of ever reaching real hardware) and pretty-prints it for a human reading
    the file afterward.
    """
    png_path = os.path.splitext(out)[0] + ".png"
    with open(png_path, "wb") as f:
        f.write(png)

    if state_json is None:
        return png_path, None

    state_path = os.path.splitext(out)[0] + ".json"
    try:
        parsed = json.loads(state_json)
        if image_turn_quarter is not None:
            parsed["image_turn_quarter"] = image_turn_quarter
        with open(state_path, "w") as f:
            json.dump(parsed, f, indent=2)
            f.write("\n")
    except json.JSONDecodeError:
        with open(state_path, "w") as f:
            f.write(state_json + "\n")
    return png_path, state_path

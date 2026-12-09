"""The panel size, LOD tolerance and hysteresis an impostor's switch is measured at, part of the bake key as
values. The board is read inside bake_inputs(), so importing this module needs no built board config."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "device"))

from board import load_board  # noqa: E402
from render.settings import settings_toml  # noqa: E402

LOD_TOLERANCE_SETTING = "lod.tolerance_px"
LOD_HYSTERESIS_SETTING = "lod.hysteresis_px"


def bake_inputs():
    """Render defaults that determine whether a prototype can use an impostor."""
    panel = load_board()["panel"]
    return ((panel["width"], panel["height"]), settings_toml.default_value(LOD_TOLERANCE_SETTING),
            settings_toml.default_value(LOD_HYSTERESIS_SETTING))

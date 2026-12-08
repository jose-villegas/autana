"""The render defaults an impostor's switch is measured at. It imports nothing heavy, so the bake key reads it
without the baker's dependencies."""

import device.board as board
from render.settings import settings_toml

LOD_TOLERANCE_SETTING = "lod.tolerance_px"


def bake_inputs():
    """Render defaults that determine whether a prototype can use an impostor."""
    return (board.PANEL_WIDTH, board.PANEL_HEIGHT), settings_toml.default_value(LOD_TOLERANCE_SETTING)

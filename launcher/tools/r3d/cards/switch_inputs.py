"""The panel size and LOD tolerance an impostor's switch is measured at, part of the bake key as values. The board
module is imported inside bake_inputs(), so importing this module needs no built board config."""

from render.settings import settings_toml

LOD_TOLERANCE_SETTING = "lod.tolerance_px"


def bake_inputs():
    """Render defaults that determine whether a prototype can use an impostor."""
    import device.board as board

    return (board.PANEL_WIDTH, board.PANEL_HEIGHT), settings_toml.default_value(LOD_TOLERANCE_SETTING)

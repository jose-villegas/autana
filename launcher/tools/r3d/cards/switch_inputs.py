"""The render defaults an impostor's switch is measured at. The bake key counts them as values: the board is read
inside the hook, so the code that finds the built board stays out of the mesh stage's code."""

from render.settings import settings_toml

LOD_TOLERANCE_SETTING = "lod.tolerance_px"


def bake_inputs():
    """Render defaults that determine whether a prototype can use an impostor."""
    import device.board as board

    return (board.PANEL_WIDTH, board.PANEL_HEIGHT), settings_toml.default_value(LOD_TOLERANCE_SETTING)

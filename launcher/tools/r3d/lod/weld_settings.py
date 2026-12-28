"""Which fitted renderers of a scene weld their small colour steps before their levels (colour_steps.py):
`<scene>.weld.toml` beside `<scene>.scene.toml`.

    objects = ["atrium_fitted_full"]  # scene objects with a fitted mesh_renderer

A renderer it does not name, and every other bake of one it does, keeps its key."""
import pathlib
import tomllib

from r3d.import_settings import check_keys, strings
from r3d.scene_name import scene_id

SUFFIX = ".weld.toml"


def settings_path(scene_path):
    scene_path = pathlib.Path(scene_path)
    return scene_path.with_name(scene_id(scene_path) + SUFFIX)


def welds(scene_path, object_name):
    """Whether scene object `object_name` in the scene at `scene_path` welds its colour steps."""
    path = settings_path(scene_path)
    if not path.is_file():
        return False
    table = tomllib.loads(path.read_text(encoding="utf-8"))
    check_keys(table, ("objects",), str(path))
    return object_name in strings(table["objects"], f"{path.name}: objects")
"""Which baked renderers of a scene draw textured (render/texture/): `<scene>.textures.toml` beside
`<scene>.scene.toml`, one row per renderer, named by its scene object.

    [[renderers]]
    object = "street_fitted_full"     # a scene object with a baked mesh_renderer
    materials = ["Brick_*"]           # source materials, matched as objects.meshes match them
    size = 64                         # each texture's side in texels, level 0
    fill = 8.0                        # optional: how far off its source's texels, in texels, a triangle still draws
                                      # textured; FILL_SHARE of the size without it

The levels and the texture bake read this file, so a scene's other bakes keep their keys when it changes."""
import functools
import pathlib
import tomllib
from types import SimpleNamespace

from r3d.import_settings import SettingsError, check_keys, count, number, strings, text
from r3d.texture.texture_asset import size_log2_of

SCENE_SUFFIX = ".scene.toml"
SUFFIX = ".textures.toml"
# Share of a texture's side a triangle's UVs may lie from its source's, the median over source_charts.py's SAMPLES, for
# it to draw textured where its renderer sets no `fill`: close up a shifted pattern shows less than a plain patch.
FILL_SHARE = 0.25


def settings_path(scene_path):
    scene_path = pathlib.Path(scene_path)
    return scene_path.with_name(scene_path.name.removesuffix(SCENE_SUFFIX) + SUFFIX)


@functools.cache
def load(path):
    """{object name: SimpleNamespace(materials, size, fill)} of the textures file at `path`, empty without one."""
    path = pathlib.Path(path)
    if not path.is_file():
        return {}
    table = tomllib.loads(path.read_text(encoding="utf-8"))
    check_keys(table, ("renderers",), str(path))
    rows = {}
    for index, row in enumerate(table["renderers"]):
        where = f"{path.name}: renderers[{index}]"
        check_keys(row, ("object", "materials", "size"), where, ("fill",))
        name = text(row["object"], f"{where}.object")
        textures = SimpleNamespace(materials=strings(row["materials"], f"{where}.materials"),
                                   size=count(row["size"], f"{where}.size"),
                                   fill=number(row.get("fill", row["size"] * FILL_SHARE), f"{where}.fill"))
        if textures.fill <= 0:
            raise SettingsError(f"{where}.fill must be above 0")
        if not textures.materials:
            raise SettingsError(f"{where}.materials must name a material")
        try:
            size_log2_of(textures.size)
        except ValueError as error:
            raise SettingsError(f"{where}.size: {error}") from error
        if name in rows:
            raise SettingsError(f"{where}.object {name!r} is named twice")
        rows[name] = textures
    return rows


def renderer_textures(scene_path, object_name):
    """The textures of scene object `object_name` in the scene at `scene_path`, or None when it draws plain."""
    return load(settings_path(scene_path).resolve()).get(object_name)

"""The engine sources a host tool links to run a scene's animation and skin systems without drawing, and the one
scene entry such a tool loads."""
import pathlib
from types import SimpleNamespace

from r3d import scene_asset
from render.engine_sources import engine_sources

MAIN = pathlib.Path(__file__).resolve().parents[2] / "main"
SUPPORT, FLAGS = engine_sources("scene")
SOURCES = [*SUPPORT, pathlib.Path(__file__).with_name("scene_draw_stand_ins.c"), *[MAIN / name for name in (
    "anim/anim_track.c", "anim/anim_tracks.c", "anim/anim_binding.c", "anim/anim_skeleton.c",
    "anim/pose/anim_pose.c", "anim/playback/anim_playhead.c", "render/r3d_skin.c",
    "render/probe/sh_probes.c", "render/contact/contact_mask.c", "render/curve/r3d_curve_lod.c",
    "render/curve/r3d_curve_asset.c",
    "render/skin/r3d_skinning.c", "render/skin/r3d_skin_light.c", "render/r3d_lit_mesh.c",
    "anim/playback/anim_layer.c", "render/render_view.c", "render/batch/r3d_batch.c",
    "render/texture/r3d_texture.c", "render/texture/r3d_texture_tint.c")],
    # Every scene source but the draw and the shell half, which the stand-ins replace.
    *sorted(path for path in (MAIN / "scene").rglob("*.c") if path.name not in ("scene_draw.c", "scene_shell.c")),
    MAIN.parent / "packages/math/src/linear/quatf.c", MAIN.parent / "packages/math/src/sh/sh1.c",
    MAIN.parent / "packages/hash/src/name_hash.c", MAIN.parent / "packages/kinematics/src/rig/rig.c",
    MAIN.parent / "packages/kinematics/src/hinge/hinge.c"]
SCENE_ID = "scene"
ENTITY_NAME = "subject"


def one_entity_scene(mesh_id=None):
    """SCNE bytes of one entity, ENTITY_NAME at the origin, drawing mesh_id when given."""
    subject = SimpleNamespace(name=ENTITY_NAME, components={"mesh_renderer": None} if mesh_id else {},
                              position=(0, 0, 0),
                              matrix=((1, 0, 0), (0, 1, 0), (0, 0, 1)))
    renderers = [SimpleNamespace(object=subject, asset_name=mesh_id, renderer=None)] if mesh_id else []
    return scene_asset.encode(SimpleNamespace(objects=[subject], renderers=renderers))

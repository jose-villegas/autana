#!/usr/bin/env python3
"""A test scene baked by the scene entry's writer, and the pack the host C
suite suite_scene.c reads to hold the firmware's reader to it.

    python launcher/tools/tests/scene_probe.py -o PACK

The pack holds SCNE "probe_scene", baked by scene_asset.bake() from the scene
file probe_scene.scene.toml written here (its stem is the id), and the TRCK "probe" its camera flies (anim_probe.py's
clip, node "lamp"). The suite adds meshes of its own for the two renderers,
"red" and "green", and checks the loaded scene against what SCENE below says. The scene
is invented here, so nothing depends on one an app ships.
"""

import argparse
import pathlib
import sys
import tempfile

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))

from anim import keys_file, scene_fields, tracks_asset  # noqa: E402
from anim_probe import probe_entry, probe_glb  # noqa: E402
from asset.asset_pack import DEFAULT_ALIGN, build_pack  # noqa: E402
from r3d import scene_asset, scene_name  # noqa: E402
from test_r3d_import import NO_LEVELS, write_import
from types import SimpleNamespace
from unittest import mock
from skin_probe import rig, POSITIONS, POSITION_SCALE
from test_engine_frame import mesh_entry, write_mesh
from r3d import mesh_asset, skin_asset
from anim import skeleton_asset
from asset.engine_frame import to_engine

# What suite_scene.c checks: the placed renderer comes first, so an array
# reversed or shifted is caught; it is turned a quarter about y and scaled
# unevenly, so its matrix is not its own transpose and differs from its
# position.
SCENE = """
[[objects]]
name = "red"
position = [1.0, 2.0, 3.0]
rotation = [0.0, 90.0, 0.0]
scale = [2.0, 4.0, 0.5]
[objects.mesh_renderer]
mesh = "red.import.toml"

[[objects]]
name = "camera"
[objects.camera]
half_fov_short_tan = 0.75
near_z = 1.5
background = 0x336699
[objects.director]
timeline = "probe"
wrap = "loop"
play = true
bind = { lamp = "camera" }

[[objects]]
name = "green"
[objects.mesh_renderer]
mesh = "green.import.toml"
"""


def camera_entry():
    tracks, duration = tracks_asset.decode(probe_entry())
    tracks = [t for t in tracks if t["path"] == "lamp" and t["component"] == tracks_asset.TRANSFORM]
    return tracks_asset.encode(tracks, duration)


def authored_entries(root):
    source = write_import(root, 'rig.import.toml', source='[source]\npath = "rig.glb"\ncredit = "test"\n',
                          body=NO_LEVELS)
    write_import(root, 'backdrop.import.toml', output='[output]\nname = "backdrop"\n')
    objects = ['[[objects]]\nname = "backdrop"\n[objects.mesh_renderer]\nmesh = "backdrop.import.toml"\n']
    for name, clip in (("first", "idle"), ("second", "walk")):
        objects.append(f'[[objects]]\nname = "{name}"\n[objects.skinned_renderer]\nmesh = "rig.import.toml"\n'
                       f'[objects.animator]\nclips = ["{clip}"]\ndefault_clip = "{clip}"\n')
    for name in ('sun', 'fill'):
        objects.append(f'[[objects]]\nname = "{name}"\n[objects.light]\ntype = "directional"\n'
                       'color = [0.8, 0.7, 0.6]\nintensity = 1.5\n')
    path = root / 'authored.scene.toml'
    path.write_text('tonemap_white = 0.5\n[ambient]\ncolor = [0.1, 0.2, 0.3]\nintensity = 0.4\n' + ''.join(objects))
    document, binary = rig()
    with mock.patch('r3d.skin_pack.load_rig', return_value=(source, document, binary, 5)):
        scene = scene_asset.bake(path)
    keys = root / "blocks.keys.toml"
    keys.write_text("""animation = "blocks"
duration = 1.5
[[tracks]]
track = "performer"
field = "clip"
blocks = [{t = 0, clip = "idle"}, {t = 1.0025, clip = "walk", blend_ms = 250}]
""")
    (root / "blocks.glb").write_bytes(keys_file.load_glb_bytes(keys))
    timeline = root / "blocks.anim.toml"
    timeline.write_text('source = "blocks.glb"\nanimation = "blocks"\n')
    with_blocks = root / "keys_blocks.scene.toml"
    with_blocks.write_text(path.read_text().replace('clips = ["idle"]', 'clips = ["idle", "walk"]')
                           .replace('[objects.animator]', '[objects.director]\ntimeline = "blocks"\n'
                                    'bind = { performer = "first" }\n[objects.animator]', 1))
    with mock.patch('r3d.skin_pack.load_rig', return_value=(source, document, binary, 5)):
        scene_with_blocks = scene_asset.bake(with_blocks)
    positions = [skin_asset.quantize_position(p, POSITION_SCALE) for p in POSITIONS]
    mesh = bytearray(mesh_entry(points=positions))
    header = list(mesh_asset.BLOB_HEADER.unpack_from(mesh))
    padding = -header[9] % DEFAULT_ALIGN
    mesh[header[9]:header[9]] = bytes(padding)
    header[9] += padding
    mesh.extend(bytes(-len(mesh) % DEFAULT_ALIGN))
    header[4], header[6], header[7] = POSITION_SCALE, len(mesh), header[5]
    mesh_asset.BLOB_HEADER.pack_into(mesh, 0, *header)
    mesh.extend(bytes([64, 128, 192]) * len(positions))
    name, skeleton, skin = skin_asset.bake(document, binary, 5, mesh)
    clip = tracks_asset.encode(*tracks_asset.clip_tracks(document, binary, document['animations'][0]))
    entries = [('authored', scene_asset.TYPE, scene), ('backdrop', mesh_asset.TYPE, bytes(mesh)),
               (name, skeleton_asset.TYPE, skeleton),
               ('idle', tracks_asset.TYPE, clip), ('walk', tracks_asset.TYPE, clip)]
    entries.extend([("keys_blocks", scene_asset.TYPE, scene_with_blocks),
                    ("blocks", tracks_asset.TYPE, tracks_asset.bake(timeline))])
    # Both skinned objects place the one import, so they share its mesh and skin.
    entries.extend([('mesh', mesh_asset.TYPE, bytes(mesh)), ('mesh.skin', skin_asset.TYPE, skin)])
    return [(name, kind, to_engine(kind, data)) for name, kind, data in entries]


def motion_entry(root):
    fields = '''[objects.position_constraint]
sources = [{ target = "red" }, { target = "green", weight = 0.25 }]
binding_mode = "lock_to_target_with_world_up"
translation_offset = [1, 2, 3]
weight = 0.5
[objects.aim_constraint]
sources = [{ target = "green" }]
aim_vector = [4, 5, 6]
world_up_type = "object_rotation_up"
world_up_object = "camera"
[objects.hinge]
axis = [0, 1, 0]
min = -0.75
max = 0.75
angle = 0.25

'''
    path = root / "motion.scene.toml"
    path.write_text(SCENE.replace('[[objects]]\nname = "green"', fields + '[[objects]]\nname = "green"'))
    return "motion", scene_asset.TYPE, scene_asset.bake(path)


def live_guard_entries(root):
    scene = root / "live_guard.scene.toml"
    scene.write_text("""
[[objects]]
name = "camera"
[objects.camera]
half_fov_short_tan = 1.0
near_z = 0.1
[objects.director]
timeline = "live_tracks"
bind = { camera = "camera", cube = "cube" }

[[objects]]
name = "cube"
[objects.mesh_renderer]
mesh = "backdrop.import.toml"

[[objects]]
name = "follower"
[objects.position_constraint]
sources = [{ target = "cube" }]

[[objects]]
name = "second"

[[objects]]
name = "child"
parent = "second"

[[objects]]
name = "door"
[objects.hinge]
axis = [0, 1, 0]
min = -1.0
max = 1.0
""")
    (root / "live_tracks.anim.toml").write_text('source = "probe.glb"\nanimation = "clip"\n')
    tracks = []
    for path, component, field, value in (
        ("camera", scene_fields.TRANSFORM, "position", (0.0, 0.0, 0.0)),
        ("camera", scene_fields.CAMERA, "near_z", (0.1,)),
        ("cube", scene_fields.ENTITY, "enabled", (1.0,)),
    ):
        value_type, step = scene_fields.fields()[component, field]
        tracks.append(dict(name=f"{path}.{field}", path=path, component=component, field=field, type=value_type,
                           times=[0.0], values=[value], interpolation="STEP" if step else "LINEAR", quaternion=False))
    guard = scene_asset.bake(scene)
    on = tracks_asset.encode(tracks, 1000)
    (root / "live_off.anim.toml").write_text('source = "probe.glb"\nanimation = "clip"\n')
    scene.write_text(scene.read_text().replace('timeline = "live_tracks"', 'timeline = "live_off"'))
    tracks[-1]["values"] = [(0.0,)]
    return [("live-guard", scene_asset.TYPE, guard), ("live_tracks", tracks_asset.TYPE, on),
            ("live-blank", scene_asset.TYPE, scene_asset.bake(scene)),
            ("live_off", tracks_asset.TYPE, tracks_asset.encode(tracks, 1000))]


def probe_pack():
    with tempfile.TemporaryDirectory() as directory:
        root = pathlib.Path(directory)
        for mesh in ("red", "green"):
            write_import(root, f"{mesh}.import.toml", output=f'[output]\nname = "{mesh}"\n')
        (root / "probe.glb").write_bytes(probe_glb())
        (root / "probe.anim.toml").write_text('source = "probe.glb"\nanimation = "clip"\n')
        scene = root / "probe_scene.scene.toml"
        scene.write_text(SCENE)
        entry = scene_asset.bake(scene)
        scene_id = scene_name.scene_id(scene)
        authored = authored_entries(root)
        motion = motion_entry(root)
        live_guard = live_guard_entries(root)
    return build_pack([(scene_id, scene_asset.TYPE, entry), ("probe", tracks_asset.TYPE, camera_entry()), motion,
                       *authored, *live_guard])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-o", "--out", required=True, help="the pack to write")
    args = parser.parse_args(argv)
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(probe_pack())
    return 0


if __name__ == "__main__":
    sys.exit(main())

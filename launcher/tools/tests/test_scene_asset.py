"""The scene entry (r3d/scene_asset.py): what it writes reads back as the
scene file says, what it refuses to read, and the pack build_pack makes of a
scene. The firmware's reader of the same bytes is suite_scene.c."""

import importlib.util
import os
import pathlib
import math
import re
import struct
import sys
import tempfile
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))

from anim import keys_file, scene_fields, tracks_asset  # noqa: E402
from gltf import gltf_read  # noqa: E402
from anim_probe import write_camera_clip  # noqa: E402
from asset.asset_pack import NAME_BYTES, parse_pack  # noqa: E402
from r3d import build_pack, scene_asset  # noqa: E402
from asset.engine_frame import to_engine  # noqa: E402
from r3d.batch.copy_batches import f32  # noqa: E402
from build.c_enum import tag_value  # noqa: E402
from build.name_hash import NONE as HASH_NONE, name_hash  # noqa: E402
from test_engine_frame import mesh_entry, write_mesh  # noqa: E402
from build.c_header import read_define  # noqa: E402
from r3d.import_settings import SettingsError, flight_clip, load_scene  # noqa: E402
from r3d.mesh_asset import TYPE as LIT_MESH  # noqa: E402
from r3d.scene_asset import CAMERA, HEADER, NAME, RENDERER, TRANSFORM, SceneError  # noqa: E402
from unittest import mock
from skin_probe import rig
from test_r3d_import import HEAD, NO_LEVELS, renderer, sun_object, write_import  # noqa: E402

def lens(path=None, extra="", name="camera", role="camera"):
    """A camera object, with an optional director on the named clip."""
    flight = (f'[objects.director]\ntimeline = "{path.removesuffix(".anim.toml")}"\n'
              f'wrap = "loop"\nplay = true\nbind = {{ {role} = "{name}" }}\n') if path else ""
    return (f'[[objects]]\nname = "{name}"\n[objects.camera]\nhalf_fov_short_tan = 0.6\nnear_z = 1.5\n'
            + extra + flight)


class SceneFiles(unittest.TestCase):
    """Two imports with their meshes, and a clip in clips/, in a scratch folder."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        for mesh in ("a", "b"):
            write_import(self.root, f"{mesh}.import.toml", output=f'[output]\nname = "{mesh}"\n')
            write_mesh(self.root / f"{mesh}.bundle")
        (self.root / "clips").mkdir()
        write_camera_clip(self.root / "clips")

    def tearDown(self):
        self.temp.cleanup()

    def scene(self, objects, head="", name="hall.scene.toml"):
        path = self.root / name
        path.write_text(head + objects)
        return path

    def entry(self, objects, head=""):
        return scene_asset.bake(self.scene(objects, head))


class SceneReuseTests(SceneFiles):
    def setUp(self):
        super().setUp()
        self.path = self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml"))
        self.out = self.root / "out"
        self.tools = mock.Mock(key="tools", files=set(), folder=self.root / "tools")
        for patch in (mock.patch.object(build_pack.bake.tool_cache, "enabled", True),
                      mock.patch.object(build_pack.bake.tool_cache, "current", return_value=self.tools)):
            patch.start()
            self.addCleanup(patch.stop)

    def build(self, *args, reuse=False):
        with mock.patch.object(build_pack, "write_packs", wraps=build_pack.write_packs) as write:
            status = build_pack.main([str(self.path), "-o", str(self.out), *args])
            self.assertEqual(status, 0)
            self.assertEqual(write.call_count, int(not reuse))

    def test_reads_and_outputs_are_checked_by_content(self):
        self.build()
        self.build(reuse=True)
        for path in (self.path, self.root / "a.import.toml", self.root / "clips/fly.anim.toml"):
            with self.subTest(path=path):
                path.write_bytes(path.read_bytes() + b"\n")
                self.build()
                self.build(reuse=True)
        bundle = self.root / "a.bundle"
        old = bundle.stat()
        write_mesh(bundle, (9, 3, -7))
        os.utime(bundle, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.build()
        pack = self.out / "hall.apak"
        data = pack.read_bytes()
        pack.write_bytes(bytes(len(data)))
        self.build()
        self.assertEqual(pack.read_bytes(), data)
        pack.unlink()
        self.build()
        self.tools.key = "edited"
        self.build()
        self.build("--host-provenance")
        self.build("--host-provenance", reuse=True)

    def test_missing_corrupt_or_unexpected_output_rebuilds(self):
        self.build()
        record, = self.out.glob("*.json")
        record.unlink()
        self.build()
        record.write_bytes(b"{")
        self.build()
        extra = self.out / "extra.apak"
        extra.touch()
        self.build()
        self.assertFalse(extra.exists())
        self.build(reuse=True)

    def test_new_checkout_lock_and_changed_locked_inputs(self):
        bake = build_pack.bake
        read = bake.read_lock
        lock = self.root / "launcher/bakes.lock"
        lock.parent.mkdir()
        flags = ("--offline", "--bake-cache", str(self.root))
        with mock.patch.object(bake, "tool_digest", return_value="tool"), \
                mock.patch.object(bake, "read_lock", side_effect=lambda: read(lock)):
            self.build(*flags)
            lock.touch()
            mesh, = bake.bakes([self.path])
            data = self.root / "a.bundle"
            row = dict(output=mesh.output, key=mesh.key, sha256=bake.file_sha256(data))
            bake.write_lock([row], lock)
            cached = bake.cached(row, mesh.suffix, self.root)
            cached.write_bytes(data.read_bytes())
            self.build(*flags)
            self.build(*flags, reuse=True)
            for path in (cached, lock, self.root / "m.obj"):
                with self.subTest(path=path):
                    original = path.read_bytes()
                    path.write_bytes(b"")
                    self.assertEqual(build_pack.main([str(self.path), "-o", str(self.out), *flags]), 2)
                    path.write_bytes(original)
                    self.build(*flags)
            (self.root / "hall.probes.toml").write_text("bad = true\n")
            self.assertEqual(build_pack.main([str(self.path), "-o", str(self.out), *flags]), build_pack.REFUSED_STATUS)

    def test_new_folder_pack_and_render_settings(self):
        self.build()
        settings = self.root / "app.render.toml"
        settings.write_text("cull = false\n")
        (self.root / "app.pack.toml").write_text('render = "app.render.toml"\n')
        build_pack.folder_packs.cache_clear()
        self.build()
        self.assertTrue((self.out / "app.apak").is_file())
        settings.write_text("cull = true\n")
        self.build()
        self.build(reuse=True)

    def test_cancelled_rebuild_cannot_reuse_old_record(self):
        self.build()
        original = self.path.read_bytes()
        self.path.write_bytes(original + b"\n")
        with mock.patch.object(build_pack, "write_packs", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.build()
        self.path.write_bytes(original)
        self.build()
        self.build(reuse=True)


class SceneDirectorTests(SceneFiles):
    def test_components_are_the_only_object_model(self):
        path = self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml"))
        scene = load_scene(path)
        self.assertIs(scene.camera, scene.objects[1])
        self.assertEqual(list(scene.camera.components), ["camera", "director"])
        for attr in ("kind", "component", "director"):
            self.assertFalse(hasattr(scene.camera, attr), attr)
        self.assertFalse(hasattr(scene.camera.components["camera"], "path"))

    def test_flight_clip_resolves_a_role_and_child(self):
        path = self.scene(renderer("a.import.toml", name="rig") + lens("clips/fly.anim.toml", role="view")
                          .replace('view = "camera"', 'view = "rig"'))
        scene = load_scene(path)
        # Camera rows in SCNE are roots. Exercise the path resolver with a child camera in memory.
        scene.camera.parent = "rig"
        clip = write_camera_clip(self.root / "clips", node="view/camera")
        self.assertEqual(flight_clip(scene, scene.camera), (clip, "view/camera"))

    def test_flight_clip_resolves_a_role_named_view(self):
        scene = load_scene(self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml", role="view")))
        clip = write_camera_clip(self.root / "clips", node="view")
        self.assertEqual(flight_clip(scene, scene.camera), (clip, "view"))

    def test_flight_camera_reuses_the_selected_clip(self):
        from r3d.import_settings import flight_camera
        from r3d.poses import path_poses

        scene = load_scene(self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml")))
        animation = write_camera_clip(self.root / "clips", node="camera")
        size = (24, 32)
        every_ms = 250
        component = scene.camera.components["camera"]
        with (patch.object(tracks_asset, "bake", wraps=tracks_asset.bake) as bake,
              patch("r3d.poses.sample_camera_path") as sample):
            selected = flight_camera(scene)
            self.assertEqual(selected, (scene.camera, (animation, "camera")))
            self.assertIs(path_poses(selected, size, every_ms), sample.return_value)
        bake.assert_called_once_with(animation)
        sample.assert_called_once_with(animation, "camera", every_ms, *size,
                                       component.half_fov_short_tan, component.near_z)

    def test_flight_clip_refuses_two_directors_and_names_both(self):
        second = ('[[objects]]\nname = "other"\n[objects.director]\ntimeline = "clips/fly"\n'
                  'bind = { camera = "camera" }\n')
        scene = load_scene(self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml") + second))
        with self.assertRaisesRegex(SettingsError, "directors camera and other"):
            flight_clip(scene, scene.camera)

    def test_director_clip_travels_in_the_scene_pack(self):
        path = self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml"))
        pack = parse_pack(build_pack.pack_bytes([path])["hall"])
        self.assertEqual(pack["fly"][0], tracks_asset.TYPE)
        decoded = scene_asset.decode(pack["hall"][1])
        self.assertEqual(decoded["directors"], [dict(entity=1, clip="fly", wrap=scene_asset.WRAPS["loop"],
                                                     binding_first=0, binding_count=1, play=True)])
        self.assertEqual(decoded["director_bindings"], [dict(track=name_hash("camera"), entity=1)])

    def test_director_constraint_and_hinge_round_trip(self):
        camera = lens("clips/fly.anim.toml") + """[objects.position_constraint]
binding_mode = "lock_to_target_with_world_up"
translation_offset = [0, 60, 180]
weight = 0.5
sources = [{ target = "camera" }, { target = "camera", weight = 0 }]
[objects.aim_constraint]
world_up_type = "object_rotation_up"
world_up_object = "camera"
rotation_offset = [0, 90, 0]
sources = [{ target = "camera", weight = 0.25 }]
[objects.hinge]
axis = [1, 0, 0]
min = -1.25
max = 1.25
angle = 0.25
"""
        entry = self.entry(renderer("a.import.toml") + camera)
        decoded = scene_asset.decode(entry)
        self.assertEqual(decoded["directors"][0]["wrap"], scene_asset.WRAPS["loop"])
        self.assertEqual(decoded["position_constraints"], [dict(entity=1,
            binding_mode=scene_asset.BINDS["lock_to_target_with_world_up"],
            source_count=2, source_first=0, translation_offset=(0, 60, 180), weight=0.5)])
        self.assertEqual(decoded["sources"], [dict(target=name_hash("camera"), weight=weight)
                                             for weight in (1, 0, 0.25)])
        aim, = decoded["aim_constraints"]
        self.assertEqual(aim["world_up_object"], 1)
        self.assertEqual(aim["world_up_type"], scene_asset.WORLD_UP["object_rotation_up"])
        self.assertEqual(aim["source_first"], 2)
        self.assertEqual(aim["aim_vector"], (0, 0, -1))
        self.assertEqual(aim["up_vector"], (0, 1, 0))
        self.assertEqual(aim["world_up_vector"], (0, 1, 0))
        self.assertEqual(aim["weight"], 1)
        self.assertAlmostEqual(aim["rotation_offset"][1], math.sqrt(0.5))
        self.assertAlmostEqual(aim["rotation_offset"][3], math.sqrt(0.5))
        packed = scene_asset.decode(to_engine(scene_asset.TYPE, entry))
        self.assertEqual(packed["position_constraints"][0]["translation_offset"], (0, 60, -180))
        self.assertEqual(packed["aim_constraints"][0]["aim_vector"], (0, 0, 1))
        self.assertEqual(packed["aim_constraints"][0]["rotation_offset"][1], -aim["rotation_offset"][1])
        self.assertEqual(packed["hinges"], [decoded["hinges"][0] | {"axis": (-1, 0, 0)}])

    def test_writer_refuses_invalid_aim_direction_and_offset(self):
        aim = '[objects.aim_constraint]\nsources = [{target = "camera"}]\n'
        camera = renderer("a.import.toml") + lens() + aim + 'world_up_type = "vector"\n'
        for field in ("aim_vector", "up_vector", "world_up_vector"):
            with self.subTest(field=field), self.assertRaisesRegex((SceneError, SettingsError), field):
                self.entry(camera + f"{field} = [0, 0, 0]\n")
        with mock.patch.object(scene_asset.copy_batches, "quaternion", return_value=(0, 0, 0, 2)):
            with self.assertRaisesRegex(SceneError, "rotation_offset"):
                self.entry(camera)

    def test_decoder_refuses_bad_motion_rows(self):
        camera = lens("clips/fly.anim.toml") + ('[objects.position_constraint]\nsources = [{target = "camera"}]\n'
                           '[objects.aim_constraint]\nsources = [{target = "camera"}]\n'
                           '[objects.hinge]\naxis = [0, 1, 0]\nmin = 0\nmax = 0\n')
        entry = self.entry(renderer("a.import.toml") + camera)
        timeline, position, aim, hinge = (scene_asset.PARTS.index(part) for part in
                                          ("directors", "position_constraints", "aim_constraints", "hinges"))
        offsets = 1 + len(scene_asset.PARTS)
        header = HEADER.unpack_from(entry)
        timeline_start = header[offsets + timeline]
        hinge_start = header[offsets + hinge]
        director_at = lambda field: timeline_start + scene_asset.read_define(
            scene_asset.OWNER, "SCENE_ASSET_DIRECTOR_AT_" + field)
        for at, value, message in ((director_at("PAD"), 1, "padding"),
                                   (director_at("WRAP"), 255, "wrap"),
                                   (director_at("FLAGS"), 255, "flags")):
            with self.subTest(message=message), self.assertRaisesRegex(SceneError, message):
                broken = bytearray(entry)
                broken[at] = value
                scene_asset.decode(broken)
        for part in (timeline, position, aim, hinge):
            with self.subTest(part=part), self.assertRaisesRegex(SceneError, "at most one|duplicate"):
                start = header[offsets + part]
                stride = scene_asset.ROWS[part].size
                updated = list(header)
                updated[1 + part] = 2
                updated[offsets + part] = len(entry)
                broken = bytearray(entry + entry[start:start + stride] * 2)
                HEADER.pack_into(broken, 0, *updated)
                scene_asset.decode(broken)
        with self.assertRaisesRegex(SceneError, "unit axis"):
            broken = bytearray(entry)
            scene_asset.HINGE.pack_into(broken, hinge_start, 1, 0, 0, 0, 0, 0, 0, 0)
            scene_asset.decode(broken)
        with self.assertRaisesRegex(SceneError, "shorter than a header"):
            scene_asset.decode(entry[:HEADER.size - 1])

    def test_invalid_director_settings(self):
        base = 'timeline = "clips/fly"\nbind = {camera = "camera"}\n'
        for body, message in (("", "director.timeline"), ("timeline = 3", "director.bind"),
                              (base.replace("clips/fly", "absent"), "absent.anim.toml"),
                              (base + 'wrap = "restart"', "director.wrap"),
                              (base + "play = 1", "director.play"),
                              (base.replace('= "camera"', '= "missing"'), "missing object")):
            with self.subTest(body=body), self.assertRaisesRegex(SceneError, message):
                self.entry(renderer("a.import.toml") + lens() + "[objects.director]\n" + body + "\n")

    def test_invalid_object_settings(self):
        settings = {
            "position_constraint": {
                'sources = []': "sources",
                'sources = [{ target = "" }]': "target",
                'sources = [{ target = "missing" }]': "target",
                'sources = [{ target = "camera", weight = 2 }]': "weight",
                'sources = [{ target = "camera" }]\nbinding_mode = "surface"': "binding_mode",
                'sources = [{ target = "camera" }]\ntranslation_offset = [0, nan, 0]': "translation_offset",
                'sources = [{ target = "camera" }]\nweight = -0.5': "weight",
            },
            "aim_constraint": {
                'sources = [{ target = "camera" }]\naim_vector = [0, 0, 0]': "aim_vector",
                'sources = [{ target = "camera" }]\nup_vector = [0, 0, 0]': "up_vector",
                'sources = [{ target = "camera" }]\nworld_up_type = "object_up"': "world_up_object",
                'sources = [{ target = "camera" }]\nworld_up_object = "camera"': "world_up_object",
            },
            "hinge": {
                'axis = [0, 0, 2]\nmin = 0\nmax = 1': "axis",
                'axis = [0, 0, 1]\nmin = 2\nmax = 1': "min",
                'axis = [0, 0, 1]\nmin = 0\nmax = 1\nangle = inf': "angle",
                'axis = [0, 0, 1]\nmin = 0': "max",
            },
        }
        for table, cases in settings.items():
            for body, message in cases.items():
                with self.subTest(table=table, body=body), self.assertRaisesRegex(SceneError, message):
                    self.entry(renderer("a.import.toml") + lens() + f"[objects.{table}]\n{body}\n")


class SceneFarTests(SceneFiles):
    def expanded(self, far=True):
        scene = load_scene(self.scene(renderer("a.import.toml")))
        copies = [
            dict(name=f"{shape}{index}", mesh=shape, matrix=build_pack.IDENTITY,
                 position=[float(index), 0.0, 0.0], colour_set=index,
                 **(dict(far=f"{shape}~far", far_error=0.25) if far else {}))
            for shape in ("shape-a", "shape-b") for index in range(2)]
        return scene, copies

    def test_expanded_copies_add_far_renderers_only_when_named(self):
        for far in (False, True):
            with self.subTest(far=far):
                scene, copies = self.expanded(far)
                expanded = build_pack.expand_copies(scene, {"a": copies})
                self.assertEqual(len(expanded.renderers), 5 if far else 3)
                decoded = scene_asset.decode(scene_asset.encode(expanded))
                for batch in decoded["batches"]:
                    geometry = decoded["renderers"][batch["renderer"]]
                    if far:
                        alternate = decoded["renderers"][batch["far_renderer"]]
                        self.assertEqual(alternate, dict(mesh=geometry["mesh"] + "~far",
                                                         entity=geometry["entity"], colour_set=0,
                                                         backdrop=False))
                        self.assertEqual(batch["far_error"], 0.25)
                    else:
                        self.assertIsNone(batch["far_renderer"])
                        self.assertEqual(batch["far_error"], 0.0)

    def test_a_contact_shadow_on_a_mesh_drawn_by_several_renderers_is_refused(self):
        scene, copies = self.expanded()
        item = scene.renderers[0]
        item.object.components["contact_shadow"] = SimpleNamespace(shape="blob", strength=0.5)
        for named, rest in (({"a": copies}, {}), ({}, {"a": ["a~1"]})):
            with self.subTest(copies=bool(named)), \
                    self.assertRaisesRegex(SettingsError, f"{item.object.name!r}.contact_shadow.*parts or copies"):
                build_pack.expand_copies(scene, named, rest)
        self.assertEqual(len(build_pack.expand_copies(scene, {"a": []}, {"a": []}).renderers), 1)

    def test_shape_rows_agree_on_far_mesh_and_positive_f32_error(self):
        for change in (dict(far=""), dict(far="other"), dict(far_error=0.5),
                       dict(far_error=0.0), dict(far_error=-0.25), dict(far_error=math.inf),
                       dict(far_error=math.nan), dict(far_error=1e-100), dict(far_error=1e100)):
            with self.subTest(change=change):
                scene, copies = self.expanded()
                copies[1].update(change)
                with self.assertRaisesRegex(ValueError, "far"):
                    scene_asset.encode(build_pack.expand_copies(scene, {"a": copies}))

    def test_bad_far_rows_are_refused(self):
        scene, copies = self.expanded()
        entry = scene_asset.encode(build_pack.expand_copies(scene, {"a": copies}))
        decoded = scene_asset.decode(entry)
        batches = decoded["batches"]
        for part, row, field, fmt, value in (
                ("batches", 0, 12, "H", len(batches)),
                ("batches", 1, 12, "H", 0),
                ("batches", 1, 12, "H", scene_asset.FAR_NONE),
                ("batches", 0, 14, "H", 1),
                ("fars", 0, 0, "H", len(decoded["renderers"])),
                ("fars", 0, 0, "H", batches[0]["renderer"]),
                ("fars", 0, 0, "H", batches[1]["renderer"]),
                ("fars", 1, 0, "H", batches[0]["far_renderer"]),
                ("fars", 0, 2, "H", 1),
                ("fars", 0, 4, "f", 0.0),
                ("fars", 0, 4, "f", -0.25),
                ("fars", 0, 4, "f", math.inf),
                ("fars", 0, 4, "f", math.nan)):
            with self.subTest(part=part, row=row, field=field, value=value):
                broken = bytearray(entry)
                part_index = scene_asset.PARTS.index(part)
                at = HEADER.unpack_from(entry)[1 + len(scene_asset.PARTS) + part_index]
                struct.pack_into("<" + fmt, broken, at + row * scene_asset.ROWS[part_index].size + field, value)
                with self.assertRaisesRegex(SceneError, "far|reserved"):
                    scene_asset.decode(broken)

    def test_far_mesh_needs_a_set_per_copy_and_each_referenced_set(self):
        scene, copies = self.expanded()
        entry = scene_asset.encode(build_pack.expand_copies(scene, {"a": copies}))
        sufficient = {"shape-a~far": 2, "shape-b~far": 2}
        scene_asset.decode(entry, colour_set_counts=sufficient)
        for mesh in sufficient:
            with self.subTest(mesh=mesh), self.assertRaisesRegex(SceneError, "far.*colour sets"):
                scene_asset.decode(entry, colour_set_counts=sufficient | {mesh: 1})
        broken = bytearray(entry)
        part = scene_asset.PARTS.index("places")
        at = HEADER.unpack_from(entry)[1 + len(scene_asset.PARTS) + part]
        place = scene_asset.ROWS[part]
        *offset, _ = place.unpack_from(entry, at)
        place.pack_into(broken, at, *offset, sufficient["shape-a~far"])
        with self.assertRaisesRegex(SceneError, "far.*colour sets"):
            scene_asset.decode(broken, colour_set_counts=sufficient)

    def test_v6_is_refused_with_the_version_message(self):
        with self.assertRaisesRegex(SceneError, f"version 6, this reads {scene_asset.VERSION}"):
            scene_asset.decode(struct.pack("<H", 6))


class SceneEntryTests(SceneFiles):
    def test_header_size_mismatch_raises_scene_error(self):
        owner_size = HEADER.size + 1
        with self.assertRaises(SceneError) as raised:
            scene_asset.check_header(owner_size)
        for value in (str(HEADER.size), str(owner_size), str(scene_asset.OWNER)):
            self.assertIn(value, str(raised.exception))

    def test_host_scene_with_a_mesh_encodes_a_renderer_row(self):
        from scene import scene_host
        entry = scene_host.one_entity_scene("mesh")
        self.assertGreater(len(entry), len(scene_host.one_entity_scene()))

    def test_skinned_renderer_forwards_cache_and_offline(self):
        import_file = write_import(self.root, "rig.import.toml", source='[source]\npath = "rig.glb"\ncredit = "test"\n',
                                   body=NO_LEVELS)
        objects = renderer("rig.import.toml").replace("mesh_renderer", "skinned_renderer")
        scene = load_scene(self.scene(objects))
        document, binary = rig()
        cache = self.root / "cache"
        with mock.patch("r3d.skin_pack.load_rig", return_value=(import_file, document, binary, 5)) as load:
            scene_asset.encode(scene, cache, True)
            load.assert_called_once_with(scene.renderers[0].settings, cache, True)

    def test_multiple_cameras_and_their_clips_share_the_scene_pack(self):
        write_camera_clip(self.root / "clips", "tour")
        second = lens("clips/tour.anim.toml", name="tour")
        path = self.scene(renderer("a.import.toml") + renderer("b.import.toml") + lens("clips/fly.anim.toml") + second)
        loaded = load_scene(path)
        self.assertEqual(loaded.camera.name, "camera")
        decoded = scene_asset.decode(scene_asset.bake(path))
        self.assertEqual(decoded["clips"], [])
        self.assertEqual(decoded["animators"], [])
        self.assertEqual(decoded["directors"], [dict(entity=entity, clip=clip, binding_count=1,
            binding_first=first, wrap=scene_asset.WRAPS["loop"], play=True)
            for entity, first, clip in ((2, 0, "fly"), (3, 1, "tour"))])
        self.assertEqual([decoded["entities"][c["entity"]]["name"] for c in decoded["cameras"]], ["camera", "tour"])
        packs = build_pack.pack_bytes([self.root])
        self.assertEqual(list(packs), ["hall"])
        self.assertEqual(set(parse_pack(packs["hall"])), {"hall", "a", "b", "fly", "tour"})

    def test_skinned_renderer_and_animator_are_authored(self):
        import_file = write_import(self.root, "rig.import.toml", source='[source]\npath = "rig.glb"\ncredit = "test"\n',
                                   body=NO_LEVELS)
        objects = (renderer("rig.import.toml").replace("mesh_renderer", "skinned_renderer")
                   + '[objects.animator]\nclips = ["move"]\ndefault_clip = "move"\nwrap = "clamp"\n' + sun_object().replace('color = [1.0, 1.0, 1.0]', 'color = [0.25, 0.5, 0.75]')
                   .replace('intensity = 1.0', 'intensity = 2.5'))
        document, binary = rig()
        with mock.patch("r3d.skin_pack.load_rig", return_value=(import_file, document, binary, 5)):
            entry = self.entry(objects, 'tonemap_white = 0.3\n[ambient]\ncolor = [0.4, 0.5, 0.6]\nintensity = 0.2\n')
            decoded = scene_asset.decode(entry)
        self.assertEqual(decoded["renderers"], [])
        self.assertEqual(decoded["skinned_renderers"][0], dict(entity=0, mesh="mesh", skin="mesh.skin", skeleton="armature"))
        self.assertEqual(decoded["animators"][0]["wrap"], scene_asset.WRAPS["clamp"])
        self.assertEqual(decoded["clips"], ["move"])
        self.assertEqual(decoded["lights"][0], dict(entity=1, kind=scene_asset.DIRECTIONAL, mode=scene_asset.LIGHT_MODE_BYTES["realtime"],
                         color=[0.25, 0.5, 0.75], intensity=2.5))
        self.assertEqual(decoded["settings"], dict(ambient_color=[f32(v) for v in (0.4, 0.5, 0.6)],
                         ambient_intensity=f32(0.2), tonemap_white=f32(0.3)))
        with self.assertRaisesRegex(SettingsError, "bake is not a known setting"):
            load_scene(self.scene(objects.replace('mesh = "rig.import.toml"', 'mesh = "rig.import.toml"\nbake = false')))
        for value in ("default_clip = \"missing\"", "wrap = \"unknown\""):
            setting = "default_clip" if value.startswith("default") else "wrap"
            bad = objects.replace('default_clip = "move"' if setting == "default_clip" else 'wrap = "clamp"', value)
            with self.assertRaisesRegex(SettingsError, setting):
                load_scene(self.scene(bad))

    def test_contact_shadow_is_authored_on_either_renderer(self):
        from r3d.import_settings import CONTACT_SHAPES, CONTACT_STRENGTH
        from r3d.scene_rows import CONTACT_SHAPES as SHAPE_CODES

        self.assertEqual(CONTACT_STRENGTH, read_define(scene_asset.OWNER.with_name("scene.h"), "SCENE_CONTACT_STRENGTH_DEFAULT"))
        self.assertEqual(CONTACT_SHAPES, tuple(SHAPE_CODES))
        import_file = write_import(self.root, "rig.import.toml", source='[source]\npath = "rig.glb"\ncredit = "test"\n',
                                   body=NO_LEVELS)
        static = renderer("a.import.toml")
        skin = renderer("rig.import.toml").replace("mesh_renderer", "skinned_renderer")
        document, binary = rig()

        def rows(objects):
            with mock.patch("r3d.skin_pack.load_rig", return_value=(import_file, document, binary, 5)):
                entry = self.entry(objects)
            decoded = scene_asset.decode(entry)
            return entry, (decoded["renderers"] + decoded["skinned_renderers"])[0]

        shadow = "[objects.contact_shadow]\n"
        for objects, shape, strength in ((static, "blob", None), (static, "silhouette", 0.29), (skin, "feet", 1),
                                         (skin, "silhouette", 0.1), (skin, "blob", 0.01)):
            with self.subTest(objects=objects, shape=shape, strength=strength):
                field = "" if strength is None else f"strength = {strength}\n"
                _, row = rows(objects + shadow + f'shape = "{shape}"\n' + field)
                self.assertEqual(row["contact_shadow"], dict(shape=shape, strength=strength or CONTACT_STRENGTH))
        for objects in (static, skin):
            plain, row = rows(objects)
            self.assertNotIn("contact_shadow", row)
            self.assertEqual(plain, rows(objects + shadow + 'shape = "blob"\nstrength = 0.0\n')[0])

    def test_contact_shadow_refusals_name_the_object(self):
        static = renderer("a.import.toml", name="crate")
        shadow = "[objects.contact_shadow]\n"
        for objects, message in ((static + shadow + 'shape = "disc"\n', "shape must be one of blob, feet, silhouette"),
                                 (static + shadow + "strength = 0.5\n", "shape is required"),
                                 (static + shadow + 'shape = "feet"\n', "feet requires a skinned_renderer"),
                                 (static + shadow + 'shape = "blob"\nstrength = 1.01\n', "strength must be between 0 and 1"),
                                 (static + shadow + 'shape = "blob"\nstrength = -0.01\n', "strength must be between 0 and 1"),
                                 (static + shadow + 'shape = "blob"\nstrength = 0.125\n', "strength must be a whole percent"),
                                 (static + '[[objects]]\nname = "crate"\n'.replace("crate", "empty") + shadow + 'shape = "blob"\n',
                                  "requires a mesh_renderer or skinned_renderer")):
            name = "empty" if "empty" in objects else "crate"
            with self.subTest(message=message), self.assertRaisesRegex(SettingsError, f"'{name}'.*{message}"):
                load_scene(self.scene(objects))

    def test_import_refusals_name_the_rule(self):
        import_file = write_import(self.root, "rig.import.toml",
            source='[source]\npath = "rig.blend"\ncredit = "test"\nclips = ["idle", "walk"]\n')
        skin = renderer("rig.import.toml").replace("mesh_renderer", "skinned_renderer")
        cases = [(skin + sun_object().replace('color = [1.0, 1.0, 1.0]', 'color = [1.1, 0.5, 0.5]'), '', 'color'),
                 (skin + sun_object().replace('intensity = 1.0', 'intensity = -1.0'), '', 'intensity'),
                 (skin, 'tonemap_white = -1.0\n', 'tonemap_white'),
                 (skin, '[sky]\ncolor = [1.0, 1.0, 1.0]\nintensity = 1.0\nrays = 1\n', 'only baked renderers'),
                 (renderer("a.import.toml") + '[objects.animator]\nclips = ["idle"]\n', '', 'requires a skinned_renderer'),
                 (skin + '[objects.animator]\nclips = ["missing"]\n', '', 'unique import source.clips'),
                 (skin + '[objects.animator]\nclips = ["idle", "idle"]\n', '', 'unique import source.clips')]
        for objects, head, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(SettingsError, message):
                load_scene(self.scene(objects, head))
        import_file.write_text(import_file.read_text().replace('["idle", "walk"]', '["idle", "idle"]'))
        with self.assertRaisesRegex(SettingsError, "duplicate clip names"):
            load_scene(self.scene(skin))

    def test_directors_on_one_clip_share_the_pack_entry(self):
        self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml")
                   + lens("clips/fly.anim.toml", name="other"))
        pack = parse_pack(build_pack.pack_bytes([self.root])["hall"])
        self.assertEqual(pack["fly"], (tracks_asset.TYPE,
            to_engine(tracks_asset.TYPE, tracks_asset.bake(self.root / "clips/fly.anim.toml"))))
        decoded = scene_asset.decode(pack["hall"][1])
        self.assertEqual([row["clip"] for row in decoded["directors"]], ["fly", "fly"])
        self.assertEqual([row["entity"] for row in decoded["director_bindings"]], [1, 2])

    def test_skin_import_modes_and_named_refusal(self):
        from r3d.import_settings import load_import_settings
        for mode in ("direct", "renormalised", "table"):
            path = write_import(self.root, body=f'[skin]\nlighting = "{mode}"\n')
            self.assertEqual(load_import_settings(path).skin_lighting, mode)
        path = write_import(self.root, body='[skin]\nlighting = "unknown"\n')
        with self.assertRaisesRegex(SettingsError, "mesh.import.toml.*direct, renormalised, table"):
            load_import_settings(path)

    def test_a_region_on_a_secondary_camera_is_refused(self):
        second = lens(extra='region = { min = [-1, -1, -1], max = [1, 1, 1] }\n').replace('name = "camera"', 'name = "tour"')
        with self.assertRaisesRegex(SettingsError, "first camera"):
            load_scene(self.scene(renderer("a.import.toml") + lens() + second))

    def test_entities_renderers_and_the_camera_read_back_in_file_order(self):
        # The first entity is the only one that moved, so an array reversed or shifted is caught.
        moved = renderer("a.import.toml", transform="position = [1.0, 2.0, 3.0]\nscale = [2.0, 2.0, 0.5]\n")
        flying = lens("clips/fly.anim.toml", "background = 0x336699\n")
        scene = scene_asset.decode(self.entry(moved + renderer("b.import.toml") + flying))
        self.assertEqual([e["name"] for e in scene["entities"]], ["a", "b", "camera"])
        self.assertEqual(scene["entities"][0]["matrix"], [[2.0, 0.0, 0.0], [0.0, 2.0, 0.0], [0.0, 0.0, 0.5]])
        self.assertEqual(scene["entities"][0]["position"], [1.0, 2.0, 3.0])
        self.assertEqual([e["position"] for e in scene["entities"][1:]], [[0.0, 0.0, 0.0]] * 2)
        self.assertEqual(scene["renderers"], [
            {"entity": 0, "mesh": "a", "colour_set": scene_asset.COLOUR_SET_OWN, "backdrop": False},
            {"entity": 1, "mesh": "b", "colour_set": scene_asset.COLOUR_SET_OWN, "backdrop": False}])
        self.assertEqual(scene["cameras"], [{"entity": 2, "half_fov_short_tan": f32(0.6), "near_z": 1.5,
                                             "clear_rgb": 0x336699}])

    def test_authored_colour_set_is_encoded_and_checks_its_range(self):
        scene = scene_asset.decode(self.entry(renderer("a.import.toml", extra="colour_set = 7\n")))
        self.assertEqual(scene["renderers"][0]["colour_set"], 7)
        own = scene_asset.decode(self.entry(renderer("a.import.toml", extra=f"colour_set = {scene_asset.COLOUR_SET_OWN}\n")))
        self.assertEqual(own["renderers"][0]["colour_set"], scene_asset.COLOUR_SET_OWN)
        for value in ("-1", str(scene_asset.COLOUR_SET_OWN + 1), "true", "1.5", '\"own\"'):
            with self.subTest(value=value), self.assertRaises(SettingsError):
                load_scene(self.scene(renderer("a.import.toml", extra=f"colour_set = {value}\n")))

    def test_a_backdrop_renderer_is_flagged_and_the_key_takes_only_a_boolean(self):
        scene = scene_asset.decode(self.entry(renderer("a.import.toml", extra="backdrop = true\n")
                                              + renderer("b.import.toml", extra="backdrop = false\n")))
        self.assertEqual([row["backdrop"] for row in scene["renderers"]], [True, False])
        for value in ("1", '"yes"'):
            with self.subTest(value=value), self.assertRaises(SettingsError):
                load_scene(self.scene(renderer("a.import.toml", extra=f"backdrop = {value}\n")))

    def test_a_camera_without_a_path_has_no_clip_and_clears_to_black(self):
        scene = scene_asset.decode(self.entry(renderer("a.import.toml") + lens()))
        self.assertEqual(scene["animators"], [])
        self.assertEqual(scene["settings"], dict(ambient_color=list(scene_asset.DEFAULT_COLOR),
                         ambient_intensity=scene_asset.AMBIENT_NONE, tonemap_white=scene_asset.TONEMAP_NONE))
        self.assertEqual(scene["cameras"][0]["clear_rgb"], 0)

    def test_a_placement_is_baked_as_rotation_times_scale(self):
        quarter = "rotation = [0.0, 90.0, 0.0]\nscale = [1.0, 2.0, 3.0]\n"
        matrix = scene_asset.decode(self.entry(renderer("a.import.toml", transform=quarter)))["entities"][0]["matrix"]
        for row, want in zip(matrix, ((0.0, 0.0, 3.0), (0.0, 2.0, 0.0), (-1.0, 0.0, 0.0))):
            self.assertTrue(all(abs(a - b) < 1e-6 for a, b in zip(row, want)), matrix)

    def test_light_modes_use_the_existing_pack_byte(self):
        for mode in scene_asset.LIGHT_MODES:
            objects = (renderer("a.import.toml", extra="bake = true\n")
                       + sun_object().replace('type = "directional"', f'type = "directional"\nmode = "{mode}"')
                       + lens())
            entry = self.entry(objects, HEAD)
            decoded = scene_asset.decode(entry)
            self.assertEqual(decoded["lights"][0]["mode"], scene_asset.LIGHT_MODE_BYTES[mode])
            self.assertEqual(scene_asset.LIGHT.size, 20)

    def test_a_light_is_an_entity_with_its_authored_values(self):
        objects = (renderer("a.import.toml", extra="bake = true\n") + sun_object()
                   + renderer("b.import.toml", extra="bake = true\n") + lens())
        scene = scene_asset.decode(self.entry(objects, HEAD))
        self.assertEqual([e["name"] for e in scene["entities"]], ["a", "sun", "b", "camera"])
        self.assertEqual(scene["renderers"], [{"entity": 0, "mesh": "hall.a", "colour_set": scene_asset.COLOUR_SET_OWN, "backdrop": False},
                                              {"entity": 2, "mesh": "hall.b", "colour_set": scene_asset.COLOUR_SET_OWN, "backdrop": False}])

    def test_the_entry_holds_only_what_the_device_reads(self):
        objects = renderer("a.import.toml", extra="bake = true\n") + sun_object() + lens()
        entry = self.entry(objects, HEAD)
        parents = -(-3 * scene_asset.PARENT.size // scene_asset.ALIGN) * scene_asset.ALIGN
        size = (HEADER.size + 3 * (NAME.size + TRANSFORM.size) + -(-RENDERER.size // scene_asset.ALIGN) * scene_asset.ALIGN + CAMERA.size + scene_asset.LIGHT.size
                + scene_asset.SETTINGS.size + parents)
        self.assertEqual(len(entry), size)
        self.assertIn(b"sun", entry)

    def test_the_same_scene_bakes_the_same_bytes(self):
        objects = renderer("a.import.toml") + lens("clips/fly.anim.toml")
        self.assertEqual(self.entry(objects), self.entry(objects))

    def test_a_camera_path_names_an_existing_anim_file_and_a_valid_node(self):
        for path, pattern in (("clips/gone.anim.toml", "is not an .anim.toml file"),
                              ("clips/probe.glb", "is not an .anim.toml file")):
            with self.subTest(path=path), self.assertRaisesRegex(SettingsError, pattern):
                load_scene(self.scene(renderer("a.import.toml") + lens(path)))
        node = "n" * (NAME_BYTES - 1)
        long_node = lens("clips/fly.anim.toml", role=node)
        scene = load_scene(self.scene(renderer("a.import.toml") + long_node))
        self.assertEqual(list(scene.camera.components["director"].bind), [node])
        with self.assertRaisesRegex(SettingsError, "at most"):
            load_scene(self.scene(renderer("a.import.toml") +
                       lens("clips/fly.anim.toml", role="n" * NAME_BYTES)))
        with self.assertRaisesRegex(SettingsError, "letters, digits and _"):
            load_scene(self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml", role='"no-good"')))

    def test_a_clip_id_must_fit_a_pack_name(self):
        for stem, refused in (("c" * 31, False), ("c" * 32, True)):
            write_camera_clip(self.root / "clips", stem)
            path = self.scene(renderer("a.import.toml") + lens(f"clips/{stem}.anim.toml"))
            with self.subTest(length=len(stem)):
                if refused:
                    with self.assertRaisesRegex(SettingsError, "exceeds the pack's 31-byte limit"):
                        load_scene(path)
                else:
                    self.assertEqual(load_scene(path).camera.components["director"].clip, stem)

    def test_a_name_too_long_for_its_field_is_refused_by_the_writer_itself(self):
        scene = load_scene(self.scene(renderer("a.import.toml")))
        scene.renderers[0].asset_name = "m" * 32
        with self.assertRaisesRegex(SceneError, "31-byte field"):
            scene_asset.encode(scene)

    def test_each_name_row_stores_its_name_hash(self):
        entry = self.entry(renderer("a.import.toml") + renderer("b.import.toml") + lens())
        names_at = HEADER.unpack_from(entry)[1 + len(scene_asset.PARTS)]
        for index, name in enumerate(("a", "b", "camera")):
            hashed, raw = NAME.unpack_from(entry, names_at + index * NAME.size)
            self.assertEqual((hashed, raw.rstrip(b"\0")), (name_hash(name), name.encode()))
        self.assertEqual([(e["name"], e["name_hash"]) for e in scene_asset.decode(entry)["entities"]],
                         [(name, name_hash(name)) for name in ("a", "b", "camera")])

    def test_names_that_share_a_hash_or_hash_to_none_are_refused(self):
        self.assertEqual(name_hash("costarring"), name_hash("liquid"))
        objects = renderer("a.import.toml", name="costarring") + renderer("b.import.toml", name="liquid")
        with self.assertRaisesRegex(SceneError, "'costarring' and 'liquid' share a name hash"):
            self.entry(objects)
        self.assertEqual(name_hash("akhnp9x"), HASH_NONE)
        with self.assertRaisesRegex(SceneError, "'akhnp9x' hashes to NONE"):
            self.entry(renderer("a.import.toml", name="akhnp9x"))

    def test_an_object_name_must_fit_the_entry(self):
        with self.assertRaisesRegex(SettingsError, "letters, digits and _"):
            load_scene(self.scene(renderer("a.import.toml", name="not a name")))
        with self.assertRaisesRegex(SettingsError, "at most 31"):
            load_scene(self.scene(renderer("a.import.toml", name="n" * 32)))


def authored_entry():
    parts = [
        NAME.pack(name_hash("first"), b"first") + NAME.pack(name_hash("second"), b"second"),
        TRANSFORM.pack(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0) * 2,
        RENDERER.pack(0, 0, scene_asset.BACKDROP, b"mesh"),
        CAMERA.pack(1, 0, 0.5, 0.1, 0),
        b"".join(scene_asset.LIGHT.pack(e, scene_asset.DIRECTIONAL, 0, 0.8, 0.7, 0.6, 1.5) for e in range(2)),
        b"".join(scene_asset.SKINNED_RENDERER.pack(e, 0, b"mesh", b"mesh.skin", b"rig") for e in range(2)),
        b"".join(scene_asset.ANIMATOR.pack(e, 1, e, 0, scene_asset.WRAPS["loop"], 0) for e in range(2)),
        scene_asset.CLIP.pack(b"idle") + scene_asset.CLIP.pack(b"walk"),
        scene_asset.SETTINGS.pack(0.1, 0.2, 0.3, 0.4, 0.5),
        scene_asset.PARENT.pack(scene_asset.PARENT_ROOT) * 2]
    parts += [b""] * (len(scene_asset.PARTS) - len(parts))  # no batches
    counts = [len(part) // row.size for part, row in zip(parts, scene_asset.ROWS)]
    parts = [part + bytes(-len(part) % scene_asset.ALIGN) for part in parts]
    offsets, at = [], HEADER.size
    for part in parts:
        offsets.append(at)
        at += len(part)
    return bytearray(HEADER.pack(scene_asset.VERSION, *counts, *offsets) + b"".join(parts))


class SceneEntryRefusalTests(unittest.TestCase):
    def test_aim_world_up_vector_depends_on_mode(self):
        for mode in scene_asset.WORLD_UP:
            ref = 1 if mode in scene_asset.WORLD_UP_OBJECT_TYPES else scene_asset.WORLD_UP_OBJECT_NONE
            for vector in ((0, 0, 0), (float("nan"), 0, 0)):
                with self.subTest(mode=mode, vector=vector):
                    row = (scene_asset.WORLD_UP[mode], 1, 0, ref, 1,
                           0, 0, 1, 0, 1, 0, *vector, 0, 0, 0, 1)
                    if mode in ("vector", "object_rotation_up"):
                        with self.assertRaisesRegex(SceneError, "world_up_vector|nonfinite"):
                            scene_asset.decode_constraint("aim_constraints", row, 2, 1)
                    else:
                        scene_asset.decode_constraint("aim_constraints", row, 2, 1)

    def test_aim_rotation_offset_unit_tolerance(self):
        tolerance = scene_asset.AIM_ROTATION_TOLERANCE
        for multiple in (0.5, 2.0):
            with self.subTest(multiple=multiple):
                row = (scene_asset.WORLD_UP["vector"], 1, 0, scene_asset.WORLD_UP_OBJECT_NONE, 1,
                       0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, math.sqrt(1 + multiple * tolerance))
                if multiple <= 1:
                    scene_asset.decode_constraint("aim_constraints", row, 2, 1)
                else:
                    with self.assertRaisesRegex(SceneError, "rotation_offset must be a unit quaternion"):
                        scene_asset.decode_constraint("aim_constraints", row, 2, 1)

    def test_overlapping_sections_are_refused(self):
        entry = authored_entry()
        count = len(scene_asset.PARTS)
        offsets = 1 + count
        settings = scene_asset.PARTS.index("settings")
        transforms = scene_asset.PARTS.index("transforms")
        header = list(HEADER.unpack_from(entry))
        header[offsets + settings] = header[offsets + transforms]
        HEADER.pack_into(entry, 0, *header)
        with self.assertRaisesRegex(SceneError, "overlap"):
            scene_asset.decode(entry)

    def test_hinge_axis_matches_float32_tolerance(self):
        axis = (0.9999856352806091, 0.011344963684678078, 0)
        with self.assertRaisesRegex(SceneError, "unit axis"):
            scene_asset.decode_hinge((0, *axis, 0, 0, 0))

    def test_authored_rows_round_trip(self):
        decoded = scene_asset.decode(authored_entry())
        self.assertEqual(decoded["clips"], ["idle", "walk"])
        self.assertEqual(decoded["skinned_renderers"][1], dict(entity=1, mesh="mesh", skin="mesh.skin", skeleton="rig"))
        self.assertEqual(decoded["animators"][1], dict(entity=1, clip_count=1, first_clip=1, default_clip=0,
                                                      wrap=scene_asset.WRAPS["loop"]))
        self.assertAlmostEqual(decoded["settings"]["tonemap_white"], 0.5)
        self.assertEqual(decoded["renderers"], [dict(entity=0, mesh="mesh", colour_set=0, backdrop=True)])

    def test_a_stored_name_hash_must_be_the_names_and_not_none(self):
        names_at = HEADER.unpack_from(authored_entry())[1 + len(scene_asset.PARTS)]
        for what, at, value in (("another hash", names_at, struct.pack("<I", name_hash("first") ^ 1)),
                                ("another name", names_at + struct.calcsize("<I"), b"girst"),
                                ("none", names_at + NAME.size, NAME.pack(HASH_NONE, b"akhnp9x"))):
            entry = authored_entry()
            entry[at:at + len(value)] = value
            with self.subTest(what), self.assertRaisesRegex(SceneError, "stored name hash"):
                scene_asset.decode(entry)

    def test_v1_and_truncation_are_refused(self):
        entry = authored_entry()
        struct.pack_into("<H", entry, 0, 1)
        with self.assertRaisesRegex(SceneError, "version 1"):
            scene_asset.decode(entry)
        with self.assertRaises(SceneError):
            scene_asset.decode(authored_entry()[:HEADER.size - 1])

    def test_every_authored_refusal(self):
        original = authored_entry()
        offsets = HEADER.unpack_from(original)[1 + len(scene_asset.PARTS):]
        cases = [("lights", 2, "B", 0), ("lights", 2, "B", 2), ("lights", 2, "B", 255), ("lights", 3, "B", max(scene_asset.LIGHT_MODE_BYTES.values()) + 1),
                 ("animators", 4, "<I", 2), ("animators", 4, "<I", (1 << 32) - 1), ("animators", 8, "<H", 1),
                 ("animators", 10, "B", 2), ("animators", 10, "B", 255), ("animators", 11, "B", 1),
                 ("skinned_renderers", 2, "<H", 1), ("cameras", 2, "<H", 1)]
        for part in ("lights", "animators", "skinned_renderers"):
            row = scene_asset.ROWS[scene_asset.PARTS.index(part)]
            cases.append((part, row.size, "<H", 0))
            cases.append((part, 0, "<H", 2))
        for value in (-0.1, 1.1, math.nan, math.inf):
            for component in range(3):
                cases.append(("lights", 4 + component * 4, "<f", value))
                cases.append(("settings", component * 4, "<f", value))
        for value in (-1, math.nan, math.inf):
            cases.extend((part, offset, "<f", value) for part, offset in
                         (("lights", 16), ("settings", 12), ("settings", 16)))
        flags_at = struct.calcsize("<HH")
        for flags in (scene_asset.BACKDROP << 1, 0x8000):
            with self.subTest(flags=flags), self.assertRaisesRegex(SceneError, "unknown flags"):
                entry = bytearray(original)
                struct.pack_into("<H", entry, offsets[scene_asset.PARTS.index("renderers")] + flags_at, flags)
                scene_asset.decode(entry)
        for part, offset, fmt, value in cases:
            message = (part + ": entity" if fmt == "<H" and offset in (0, scene_asset.ROWS[scene_asset.PARTS.index(part)].size)
                       else "animator: invalid" if part == "animators"
                       else "light: invalid" if part == "lights"
                       else "settings: invalid" if part == "settings" else part + ": padding")
            with self.subTest(part=part, offset=offset, value=value), self.assertRaisesRegex(SceneError, message):
                entry = bytearray(original)
                struct.pack_into(fmt, entry, offsets[scene_asset.PARTS.index(part)] + offset, value)
                scene_asset.decode(entry)
        entry = bytearray(original)
        animator_at = offsets[scene_asset.PARTS.index("animators")]
        struct.pack_into("<H", entry, animator_at + 8, scene_asset.DEFAULT_CLIP_NONE)
        self.assertEqual(scene_asset.decode(entry)["animators"][0]["default_clip"], scene_asset.DEFAULT_CLIP_NONE)


    def test_counts_and_skin_ids_are_strict(self):
        original = authored_entry()
        for part, counts in (("transforms", (1, 3)), ("parents", (1, 3)), ("settings", (0, 2))):
            for count in counts:
                entry = bytearray(original)
                struct.pack_into("<H", entry, 2 + 2 * scene_asset.PARTS.index(part), count)
                with self.subTest(part=part, count=count), self.assertRaisesRegex(SceneError, "must match names"):
                    scene_asset.decode(entry)
        parents = HEADER.unpack_from(original)[1 + len(scene_asset.PARTS) + scene_asset.PARTS.index("parents")]
        for row, parent, message in ((0, 0, "not listed before it"), (0, 1, "not listed before it"),
                                     (1, 1, "not listed before it"), (1, 0, "skinned_renderers: entity 1 has a parent")):
            entry = bytearray(original)
            struct.pack_into("<H", entry, parents + row * scene_asset.PARENT.size, parent)
            with self.subTest(row=row, parent=parent), self.assertRaisesRegex(SceneError, message):
                scene_asset.decode(entry)
        skin = HEADER.unpack_from(original)[1 + len(scene_asset.PARTS) + scene_asset.PARTS.index("skinned_renderers")]
        for field, name in enumerate(("mesh", "skin", "skeleton")):
            for raw in (b"x" * NAME_BYTES, bytes(NAME_BYTES)):
                entry = bytearray(original)
                at = skin + 4 + field * NAME_BYTES
                entry[at:at + NAME_BYTES] = raw
                with self.subTest(name=name, raw=raw), self.assertRaisesRegex(SceneError, name + " id is not NUL"):
                    scene_asset.decode(entry)


class SceneParentTests(unittest.TestCase):
    """An object's `parent` names an entity listed before it; cameras, lights and skins stay roots."""

    @staticmethod
    def objects(*rows):
        return [SceneParentTests.placed(name, kind, parent, ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
                for name, kind, parent in rows]

    def test_a_parent_listed_first_round_trips(self):
        objects = self.objects(("variant", "empty", None), ("copy", "mesh_renderer", "variant"))
        entry = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        self.assertEqual([e["parent"] for e in scene_asset.decode(entry)["entities"]], [None, 0])

    @staticmethod
    def placed(name, kind, parent, matrix, position=(0, 0, 0)):
        return SimpleNamespace(name=name, components={} if kind == "empty" else {kind: None},
                               parent=parent, position=position, matrix=matrix)

    def test_a_parents_uneven_scale_folds_into_its_children(self):
        objects = [self.placed("variant", "empty", None, ((2, 0, 0), (0, 1, 0), (0, 0, 1))),
                   self.placed("copy", "mesh_renderer", "variant", ((1, 0, 0), (0, 0, -1), (0, 1, 0)), (1, 1, 0))]
        entities = scene_asset.decode(scene_asset.encode(SimpleNamespace(objects=objects, renderers=[])))["entities"]
        self.assertEqual(entities[0]["matrix"], [[1, 0, 0], [0, 1, 0], [0, 0, 1]])
        self.assertEqual(entities[1]["matrix"], [[2, 0, 0], [0, 0, -1], [0, 1, 0]])
        self.assertEqual(entities[1]["position"], [2, 1, 0])

    def test_an_uneven_parent_that_draws_or_would_shear_is_refused(self):
        turned = math.sqrt(0.5)
        stretched = ((2, 0, 0), (0, 1, 0), (0, 0, 1))
        for parent_kind, child_matrix, message in (
                ("mesh_renderer", ((1, 0, 0), (0, 1, 0), (0, 0, 1)), "a parent that draws"),
                ("empty", ((turned, -turned, 0), (turned, turned, 0), (0, 0, 1)), "would shear")):
            objects = [self.placed("variant", parent_kind, None, stretched),
                       self.placed("copy", "empty", "variant", child_matrix)]
            renderers = [SimpleNamespace(object=objects[0], asset_name="m")] if parent_kind == "mesh_renderer" else []
            with self.subTest(message=message), self.assertRaisesRegex(SceneError, message):
                scene_asset.encode(SimpleNamespace(objects=objects, renderers=renderers))

    def test_the_reader_refuses_an_uneven_parent(self):
        objects = self.objects(("variant", "empty", None), ("copy", "empty", "variant"))
        entry = bytearray(scene_asset.encode(SimpleNamespace(objects=objects, renderers=[])))
        transforms = HEADER.unpack_from(entry)[1 + len(scene_asset.PARTS) + scene_asset.PARTS.index("transforms")]
        struct.pack_into("<f", entry, transforms, 2.0)
        with self.assertRaisesRegex(SceneError, "scale is not even"):
            scene_asset.decode(entry)

    def test_the_padding_after_an_odd_count_of_parents_is_zero(self):
        entry = bytearray(scene_asset.encode(SimpleNamespace(objects=self.objects(("one", "empty", None)), renderers=[])))
        self.assertEqual(len(entry) % scene_asset.ALIGN, 0)
        entry[-1] = 1
        with self.assertRaisesRegex(SceneError, "padding after the parents"):
            scene_asset.decode(entry)

    def test_a_parent_after_its_child_or_on_a_camera_is_refused(self):
        for rows, message in (((("copy", "empty", "variant"), ("variant", "empty", None)), "listed before it"),
                              ((("variant", "empty", None), ("sun", "light", "variant")), "a light has no parent"),
                              ((("copy", "empty", "copy"),), "listed before it"),
                              ((("copy", "empty", "gone"),), "listed before it"),
                              ((("variant", "empty", None), ("eye", "camera", "variant")), "a camera has no parent")):
            with self.subTest(rows=rows), self.assertRaisesRegex(SceneError, message):
                scene_asset.encode(SimpleNamespace(objects=self.objects(*rows), renderers=[]))


class ClipScaleTests(unittest.TestCase):
    @staticmethod
    def scene(parent_name="parent", animator=0, first_clip=0):
        return {"entities": [{"name": parent_name, "name_hash": name_hash(parent_name), "parent": None},
                             {"name": "leaf", "name_hash": name_hash("leaf"), "parent": 0}],
                "animators": [{"entity": animator, "first_clip": first_clip, "clip_count": 1}],
                "clips": ["grow"]}

    @staticmethod
    def track(path="parent", **changes):
        return {"path": path, "component": tracks_asset.TRANSFORM, "field": "scale",
                "root": tracks_asset.ROOT_SCENE, "type": tracks_asset.VALUE_VEC3,
                "name": "scale", "quaternion": False, "interpolation": "LINEAR",
                "times": [0.25, 1.5], "values": [(1, 1, 1), (1, 2, 1)], **changes}

    def test_named_target_uses_runtime_name_hash(self):
        self.assertEqual(name_hash("liquid"), name_hash("costarring"))
        with self.assertRaisesRegex(SceneError, "scale is not even at 1.5s"):
            scene_asset.check_clip_scales(self.scene("costarring"), {"grow": [self.track("liquid")]})

    def test_childless_animator_can_name_a_parent(self):
        with self.assertRaisesRegex(SceneError, "scale is not even at 1.5s"):
            scene_asset.check_clip_scales(self.scene(animator=1), {"grow": [self.track()]})

    def test_self_on_childless_animator_ignores_other_parents(self):
        scene_asset.check_clip_scales(self.scene(animator=1), {"grow": [self.track(".")]})

    def test_named_childless_target_passes(self):
        scene_asset.check_clip_scales(self.scene(), {"grow": [self.track("leaf")]})

    def test_self_on_parent_refuses_uneven_scale(self):
        with self.assertRaisesRegex(SceneError, "scale is not even at 1.5s"):
            scene_asset.check_clip_scales(self.scene(), {"grow": [self.track(".")]})

    def test_even_scale_passes(self):
        scene_asset.check_clip_scales(self.scene(), {"grow": [self.track(values=[(1, 1, 1), (2, 2, 2)])]})

    def test_cubic_checks_each_keys_tangents_and_value(self):
        for row, time in enumerate((0.25, 0.25, 0.25, 1.5, 1.5, 1.5)):
            values = [(0, 0, 0), (1, 1, 1), (0, 0, 0)] * 2
            values[row] = (1, 2, 1)
            track = self.track(interpolation="CUBICSPLINE", values=values)
            with self.subTest(row=row), self.assertRaisesRegex(SceneError, re.escape(f"scale is not even at {time:g}s") + "$"):
                scene_asset.check_clip_scales(self.scene(), {"grow": [track]})

    def test_clip_outside_animator_slice_passes(self):
        scene = self.scene(first_clip=1)
        scene["clips"] = ["grow", "rest"]
        scene_asset.check_clip_scales(scene, {"grow": [self.track()]})

    def test_clip_inside_animator_slice_refuses(self):
        scene = self.scene(first_clip=1)
        scene["clips"] = ["rest", "grow", "rest"]
        with self.assertRaisesRegex(SceneError, "scale is not even at 1.5s"):
            scene_asset.check_clip_scales(scene, {"grow": [self.track()]})

    def test_position_track_is_not_checked(self):
        scene_asset.check_clip_scales(self.scene(), {"grow": [self.track(field="position")]})

    def test_other_component_is_not_checked(self):
        scene_asset.check_clip_scales(self.scene(), {"grow": [self.track(component=tracks_asset.CAMERA)]})

    def test_skeleton_track_is_not_checked(self):
        scene_asset.check_clip_scales(self.scene(), {"grow": [self.track(root=tracks_asset.ROOT_SKELETON)]})

    def test_absent_clip_passes(self):
        scene_asset.check_clip_scales(self.scene(), {})

    def test_pack_checks_mirrored_scene_and_clip_entries(self):
        objects = SceneParentTests.objects(("parent", "empty", None), ("leaf", "empty", "parent"))
        objects[0].components["animator"] = SimpleNamespace(clips=["grow"], default_clip=None, wrap="loop")
        scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        track = {"path": ".", "component": tracks_asset.TRANSFORM, "field": "scale",
                 "type": tracks_asset.VALUE_VEC3, "name": "scale", "quaternion": False,
                 "interpolation": "LINEAR", "times": [0.0, 1.0], "values": [(1, 1, 1), (1, 2, 1)]}
        clip = tracks_asset.encode([track], 1000)
        rows = [("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene)),
                ("grow", tracks_asset.TYPE, to_engine(tracks_asset.TYPE, clip))]
        with self.assertRaisesRegex(SettingsError, "room.*grow.*parent.*1"):
            build_pack.validate_scene_tracks(rows)

    def test_negative_scale_tangents_use_absolute_magnitude(self):
        self.assertTrue(scene_asset.scale_is_even((-1, -1, -1)))
        self.assertTrue(scene_asset.scale_is_even((-1, -1 + scene_asset.SCALE_TOLERANCE / 2, -1)))
        self.assertFalse(scene_asset.scale_is_even((-1, -2, -1)))


class ScenePackTests(SceneFiles):
    """build_pack: a scene's pack holds its entry, its meshes and its camera's clip."""

    def constraint_pack(self, target, field, value, *, director=True):
        objects = SceneParentTests.objects(("owner", "empty", None), ("parent", "empty", None),
                                           ("source", "empty", "parent"))
        clip = "move"
        objects[0].components["position_constraint"] = SimpleNamespace(
            sources=[SimpleNamespace(target="source", weight=1)], binding_mode="world_space",
            translation_offset=[0, 0, 0], weight=1)
        if director:
            objects[0].components["director"] = SimpleNamespace(
                clip=clip, bind={target: target}, wrap="loop", play=False)
        else:
            objects[0].components["animator"] = SimpleNamespace(clips=[clip], default_clip=None, wrap="loop")
        scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        track = dict(track=target, field=field, interp="step", keys=[dict(t=0, v=value)])
        doc, binary = gltf_read.parse_glb(keys_file.build(dict(animation=clip, duration=1, tracks=[track])))
        entry = tracks_asset.encode(*tracks_asset.clip_tracks(doc, binary, doc["animations"][0]))
        build_pack.validate_scene_tracks([("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene)),
                                          (clip, tracks_asset.TYPE, to_engine(tracks_asset.TYPE, entry))])

    def test_pack_refuses_writer_on_constrained_field(self):
        with self.assertRaisesRegex(SettingsError, r"owner.*position.*constraint"):
            self.constraint_pack("owner", "TRNS.position", [1, 0, 0])

    def test_pack_refuses_property_animator_on_constraint_input_path(self):
        with self.assertRaisesRegex(SettingsError, r"parent.*position.*constraint input"):
            self.constraint_pack("parent", "TRNS.position", [1, 0, 0], director=False)

    def test_pack_refuses_constraint_chain_through_source_parent(self):
        objects = SceneParentTests.objects(("owner", "empty", None), ("parent", "empty", None),
                                           ("source", "empty", "parent"), ("anchor", "empty", None))
        for obj, target in zip(objects, ("source", "anchor")):
            obj.components["position_constraint"] = SimpleNamespace(
                sources=[SimpleNamespace(target=target, weight=1)], binding_mode="world_space",
                translation_offset=[0, 0, 0], weight=1)
        scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        rows = [("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene))]
        with self.assertRaisesRegex(SettingsError, r"parent.*driven by a constraint"):
            build_pack.validate_scene_tracks(rows)

    def test_pack_refuses_weight_field_past_constraint_sources(self):
        self.constraint_pack("owner", "CPOS.weight0", 1)
        with self.assertRaisesRegex(SettingsError, r"weight1.*source"):
            self.constraint_pack("owner", "CPOS.weight1", 1)

    def test_pack_refuses_weight_keys_outside_constraint_range(self):
        for weight in (-0.25, 1.25):
            with self.subTest(weight=weight), self.assertRaisesRegex(SettingsError, r"weight0.*range"):
                self.constraint_pack("owner", "CPOS.weight0", weight)

    def test_pack_writer_policy_follows_the_column(self):
        clip = "move"
        objects = SceneParentTests.objects(("prop", "empty", None), ("source", "empty", None))
        objects[0].components["animator"] = SimpleNamespace(clips=[clip], default_clip=None, wrap="loop")
        objects[0].components["position_constraint"] = SimpleNamespace(
            sources=[SimpleNamespace(target="source", weight=1)], binding_mode="world_space",
            translation_offset=[0, 0, 0], weight=1)
        scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        track = dict(track="prop", field="CPOS.weight", interp="step", keys=[dict(t=0, v=1)])
        doc, binary = gltf_read.parse_glb(keys_file.build(dict(animation=clip, duration=1, tracks=[track])))
        entry = tracks_asset.encode(*tracks_asset.clip_tracks(doc, binary, doc["animations"][0]))
        rows = [("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene)),
                (clip, tracks_asset.TYPE, to_engine(tracks_asset.TYPE, entry))]
        with self.assertRaisesRegex(SettingsError, "room: clip move: .*needs a director"):
            build_pack.validate_scene_tracks(rows)

        with self.change_component_column("CPOS", "DIRECTOR_ONLY", "ANY_WRITER"):
            build_pack.validate_scene_tracks(rows)

    @contextmanager
    def change_component_column(self, component, old, new):
        header = scene_fields.MAIN / "scene/scene_internal.h"
        read_text = pathlib.Path.read_text

        def change_column(path, *args, **kwargs):
            source = read_text(path, *args, **kwargs)
            if path == header:
                source, count = re.subn(rf"(X\({component},[^\n]*?, ){old}, ", rf"\g<1>{new}, ", source)
                self.assertEqual(count, 1)
            return source

        spec = importlib.util.spec_from_file_location("unrestricted_scene_fields", scene_fields.__file__)
        fields = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fields)
        with (patch.object(pathlib.Path, "read_text", change_column),
              patch.object(scene_asset, "scene_fields", fields)):
            yield

    def hinge_enabled_pack(self, field, *, hinge=True, director=True, interpolation="STEP", times=(0.0,),
                           wrong_type=False, duplicate=False, unknown=False):
        objects = SceneParentTests.objects(("prop", "empty", None))
        components = objects[0].components
        clip = "move"
        if hinge:
            components["hinge"] = SimpleNamespace(axis=(0, 0, 1), min=-1, max=1, angle=0)
        roles = {"prop": "prop"}
        if duplicate:
            roles["alias"] = "prop"
        if director:
            components["director"] = SimpleNamespace(clip=clip, bind=roles, wrap="loop", play=False)
        else:
            components["animator"] = SimpleNamespace(clips=[clip], default_clip=None, wrap="loop")
        scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
        tag, name = field.split(".")
        component = tag_value(tag)
        fields = scene_fields.fields()
        if unknown:
            fields = fields | {(component, name): (scene_fields.VALUE_FLOAT, False)}
        value_type, _ = fields[component, name]
        if wrong_type:
            value_type = scene_fields.VALUE_VEC3
        value = (0, 0, 0, 1) if value_type == scene_fields.VALUE_QUAT else (2,) * scene_fields.WIDTHS[value_type]
        track = dict(path="prop", component=component, field=name, type=value_type, name=field,
                     quaternion=value_type == scene_fields.VALUE_QUAT, interpolation=interpolation, times=list(times),
                     values=[value] * len(times))
        tracks = [track, dict(track, path="alias")] if duplicate else [track]
        with patch.object(scene_fields, "fields", return_value=fields):
            entry = tracks_asset.encode(tracks, tracks_asset.MS_PER_S)
        build_pack.validate_scene_tracks([("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene)),
                                          (clip, tracks_asset.TYPE, entry)])

    def test_hinge_and_enabled_writer_policy_follows_the_column(self):
        for field in ("HNGE.angle", "ENTY.enabled"):
            with self.subTest(field=field):
                self.hinge_enabled_pack(field)
                with self.assertRaisesRegex(SettingsError, "needs a director"):
                    self.hinge_enabled_pack(field, director=False)
                with self.change_component_column(field.split(".")[0], "DIRECTOR_ONLY", "ANY_WRITER"):
                    self.hinge_enabled_pack(field, director=False)

    def test_pack_refuses_hinge_track_without_hinge(self):
        with self.assertRaisesRegex(SettingsError, r"HNGE.angle.*hinge"):
            self.hinge_enabled_pack("HNGE.angle", hinge=False)

    def test_pack_refuses_writers_on_hinged_transform(self):
        for director in (False, True):
            for field in ("TRNS.position", "TRNS.rotation"):
                with self.subTest(director=director, field=field), self.assertRaisesRegex(SettingsError, "hinge"):
                    self.hinge_enabled_pack(field, director=director)

    def test_pack_refuses_wrong_hinge_and_enabled_value_types(self):
        for component, field in (("HNGE", "angle"), ("ENTY", "enabled")):
            with self.subTest(component=component):
                with self.assertRaisesRegex(SettingsError, "invalid field or value type"):
                    self.hinge_enabled_pack(f"{component}.{field}", wrong_type=True)

    def test_pack_refuses_wrong_transform_value_type(self):
        with self.assertRaisesRegex(SettingsError, "invalid field or value type"):
            self.hinge_enabled_pack("TRNS.rotation", hinge=False, wrong_type=True)

    def test_pack_refuses_unknown_scene_field(self):
        with self.assertRaisesRegex(SettingsError, "invalid field or value type"):
            self.hinge_enabled_pack("TRNS.unknown", hinge=False, unknown=True)

    def test_enabled_key_timing_follows_the_sample_column(self):
        with self.change_component_column("ENTY", "BLOCK", "FIELD"):
            self.hinge_enabled_pack("ENTY.enabled", times=(0.0, 0.0004))

    def test_pack_refuses_lens_track_without_camera(self):
        field = f"{tracks_asset.tag_text(scene_fields.CAMERA)}.{tracks_asset.YFOV_FIELD}"
        with self.assertRaisesRegex(SettingsError, "needs a target with.*camera"):
            self.hinge_enabled_pack(field, hinge=False)

    def test_pack_refuses_duplicate_enabled_tracks(self):
        with self.assertRaisesRegex(SettingsError, "multiple writers"):
            self.hinge_enabled_pack("ENTY.enabled", duplicate=True)

    def test_pack_refuses_enabled_linear_keys(self):
        with self.assertRaisesRegex(SettingsError, "requires step"):
            self.hinge_enabled_pack("ENTY.enabled", interpolation="LINEAR")

    def test_pack_refuses_enabled_keys_sharing_a_millisecond(self):
        with self.assertRaisesRegex(SettingsError, "share a millisecond"):
            self.hinge_enabled_pack("ENTY.enabled", times=(0.0, 0.0004))

    def test_pack_refuses_enabled_keys_outside_duration(self):
        for time in (-0.0004, 1.001):
            with self.subTest(time=time), self.assertRaisesRegex(SettingsError, "outside the duration"):
                self.hinge_enabled_pack("ENTY.enabled", times=(time,))

    def test_pack_refuses_hinge_on_constraint_owner_or_input(self):
        for hinged in ("owner", "owner_parent", "source", "source_parent"):
            with self.subTest(hinged=hinged):
                objects = SceneParentTests.objects(("owner_parent", "empty", None),
                                                   ("owner", "empty", "owner_parent"),
                                                   ("source_parent", "empty", None),
                                                   ("source", "empty", "source_parent"))
                by_name = {obj.name: obj.components for obj in objects}
                by_name["owner"]["position_constraint"] = SimpleNamespace(
                    sources=[SimpleNamespace(target="source", weight=1)], binding_mode="world_space",
                    translation_offset=[0, 0, 0], weight=1)
                by_name[hinged]["hinge"] = SimpleNamespace(axis=(0, 0, 1), min=-1, max=1, angle=0)
                scene = scene_asset.encode(SimpleNamespace(objects=objects, renderers=[]))
                with self.assertRaisesRegex(SettingsError, rf"{hinged}: constraint .* has a hinge"):
                    build_pack.validate_scene_tracks([("room", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene))])

    def animator_scene_rows(self):
        source = write_import(self.root, "rig.import.toml", source='[source]\npath = "rig.glb"\ncredit = "test"\n',
                              body=NO_LEVELS)
        actor = (renderer("rig.import.toml", name="actor").replace("mesh_renderer", "skinned_renderer")
                 + '[objects.animator]\nclips = ["move"]\n')
        camera = lens("clips/fly.anim.toml", role="performer").replace('performer = "camera"', 'performer = "actor"')
        document, binary = rig()
        with mock.patch("r3d.skin_pack.load_rig", return_value=(source, document, binary, 5)):
            scene = self.entry(actor + camera)
        return [("hall", scene_asset.TYPE, to_engine(scene_asset.TYPE, scene))]

    def test_pack_refuses_linear_animator_control(self):
        rows = self.animator_scene_rows()
        track = dict(path="performer", component=scene_fields.ANIMATOR, field=tracks_asset.SPEED_FIELD,
                     type=scene_fields.VALUE_FLOAT, name="speed", quaternion=False, interpolation="LINEAR",
                     times=[0.0, 0.5], values=[(1.0,), (2.0,)])
        clip = tracks_asset.encode([track], tracks_asset.MS_PER_S)
        with self.assertRaisesRegex(SettingsError, "requires step interpolation"):
            build_pack.validate_scene_tracks(rows + [("fly", tracks_asset.TYPE, clip)])

    def test_pack_checks_clip_names_against_the_target_animator(self):
        rows = self.animator_scene_rows()
        for selected in ("move", "missing"):
            with self.subTest(selected=selected):
                track = dict(track="performer", field="clip", blocks=[dict(t=0, clip=selected)])
                doc, binary = gltf_read.parse_glb(keys_file.build(dict(animation="fly", duration=1, tracks=[track])))
                clip = tracks_asset.encode(*tracks_asset.clip_tracks(doc, binary, doc["animations"][0]))
                entries = rows + [("fly", tracks_asset.TYPE, to_engine(tracks_asset.TYPE, clip))]
                if selected == "move":
                    build_pack.validate_scene_tracks(entries)
                else:
                    with self.assertRaisesRegex(SettingsError, r"hall.*fly.*performer:ANMR\.clip.*actor"):
                        build_pack.validate_scene_tracks(entries)

    def test_pack_refuses_animator_role_on_unskinned_entity(self):
        self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml", role="performer"))
        track = dict(track="performer", field="clip", blocks=[dict(t=0, clip="idle")])
        doc, binary = gltf_read.parse_glb(keys_file.build(dict(animation="fly", duration=1, tracks=[track])))
        clip = tracks_asset.encode(*tracks_asset.clip_tracks(doc, binary, doc["animations"][0]))
        with mock.patch.object(tracks_asset, "bake", return_value=clip):
            with self.assertRaisesRegex(SettingsError, r"hall.*fly.*performer:ANMR\.clip.*skinned_renderer"):
                build_pack.pack_bytes([self.root])

    def test_the_pack_holds_the_entry_every_mesh_and_the_clip_which_makes_no_pack_of_its_own(self):
        path = self.scene(renderer("a.import.toml") + renderer("b.import.toml") + lens("clips/fly.anim.toml"))
        packs = {name: parse_pack(pack) for name, pack in build_pack.pack_bytes([self.root]).items()}
        self.assertEqual(sorted(packs), ["hall"])
        hall = packs["hall"]
        self.assertEqual(hall["hall"], (scene_asset.TYPE, to_engine(scene_asset.TYPE, scene_asset.bake(path))))
        self.assertEqual({name: kind for name, (kind, _) in hall.items()},
                         {"hall": scene_asset.TYPE, "a": LIT_MESH, "b": LIT_MESH, "fly": tracks_asset.TYPE})
        self.assertEqual(hall["fly"][1], to_engine(tracks_asset.TYPE, tracks_asset.bake(self.root / "clips/fly.anim.toml")))

    def pack_with_parent_scale(self, values):
        child = renderer("b.import.toml", name="leaf").replace(
            '[objects.mesh_renderer]', 'parent = "parent"\n[objects.mesh_renderer]')
        self.scene(renderer("a.import.toml", name="parent") + child + lens("clips/fly.anim.toml")
                   .replace('bind = { camera = "camera" }', 'bind = { parent = "parent" }'))
        clip = tracks_asset.encode([ClipScaleTests.track(values=values)], 1500)
        with mock.patch.object(tracks_asset, "bake", return_value=clip):
            return build_pack.pack_bytes([self.root])

    def test_pack_refuses_two_writers_resolved_through_children(self):
        second = ('[[objects]]\nname = "other"\n[objects.director]\ntimeline = "clips/fly"\n'
                  'bind = { lead = "rig" }\n')
        child = '[[objects]]\nname = "leaf"\nparent = "rig"\n'
        first = lens("clips/fly.anim.toml", role="lead").replace('lead = "camera"', 'lead = "rig"')
        self.scene(renderer("a.import.toml", name="rig") + child + first + second)
        write_camera_clip(self.root / "clips", node="lead/leaf")
        with self.assertRaisesRegex(SettingsError, r"hall.*leaf\.position"):
            build_pack.pack_bytes([self.root])

    def test_pack_refuses_uneven_parent_scale_clip(self):
        with self.assertRaisesRegex(SettingsError, "hall.*fly.*parent.*scale is not even at 1.5s"):
            self.pack_with_parent_scale([(1, 1, 1), (1, 2, 1)])

    def test_pack_accepts_even_parent_scale_clip(self):
        packs = self.pack_with_parent_scale([(1, 1, 1), (2, 2, 2)])
        self.assertIn("fly", parse_pack(packs["hall"]))

    def test_replace_takes_only_a_mesh(self):
        self.scene(renderer("a.import.toml") + lens("clips/fly.anim.toml"))
        write_mesh(self.root / "scratch.bundle", (9, 3, -7), name="a")
        packs = build_pack.pack_bytes([self.root], [f"a={self.root / 'scratch.bundle'}"])
        self.assertEqual(parse_pack(packs["hall"])["a"], (LIT_MESH, to_engine(LIT_MESH, mesh_entry((9, 3, -7)))))
        for entry in ("hall", "fly"):
            with self.subTest(entry=entry), self.assertRaisesRegex(build_pack.ArgumentError, "no such mesh"):
                build_pack.pack_bytes([self.root], [f"{entry}={self.root / 'scratch.bundle'}"])

    def test_a_scene_and_its_clip_cannot_share_an_id_and_the_refusal_names_both_files(self):
        write_camera_clip(self.root / "clips", "hall")
        self.scene(renderer("a.import.toml") + lens("clips/hall.anim.toml"))
        with self.assertRaisesRegex(SettingsError, r"hall\.scene\.toml and .*hall\.anim\.toml both make entry 'hall'"):
            build_pack.pack_files([self.root])

    def test_two_scenes_flying_one_clip_are_refused_until_shared_packs_exist(self):
        flying = renderer("a.import.toml", name="x") + lens("clips/fly.anim.toml")
        self.scene(flying, name="one.scene.toml")
        self.scene(flying.replace('mesh = "a.import.toml"', 'mesh = "b.import.toml"'), name="two.scene.toml")
        with self.assertRaisesRegex(SettingsError, "'fly' is named by packs"):
            build_pack.pack_files([self.root])


if __name__ == "__main__":
    unittest.main()

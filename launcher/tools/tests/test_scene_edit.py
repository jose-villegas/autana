"""scene_edit: placements read from a scene, and changed ones written back with nothing else in the file touched."""

import contextlib
import io
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import tomlkit
import tomllib
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from anim import clip_name  # noqa: E402
from r3d import build_pack, sh_probe_settings  # noqa: E402
from scene import scene_edit  # noqa: E402
from test_r3d_import import (  # noqa: E402
    HEAD, NO_LEVELS, REGION, camera, renderer, sun_object,
    write_import, write_scene)

SUN_LINE = "rotation = [40.0, 30.0, 0.0]   # toward the front: above and to the right\n"
BOX_POSITION = "position = [1.0, 2.0, 3.0]  # on the table\n"
SHELF_POSITION = "position = [\n    1.0,  # along the wall\n    2.0,\n    3.0,\n]\n"


def scene_text():
    """A baked ground, a sun whose rotation carries a comment, a camera, and renderers that are not baked: a box
    with a commented position, a lid under it, a shelf whose position spans lines, and a skinned pet."""
    sun = sun_object().replace("rotation = [0.0, 0.0, 0.0]\n", SUN_LINE)
    box = renderer(name="box", transform=BOX_POSITION)
    lid = renderer(name="lid", transform='parent = "box"\n')
    shelf = renderer(name="shelf", transform=SHELF_POSITION)
    pet = renderer("pet.import.toml", name="pet").replace("mesh_renderer", "skinned_renderer")
    return ("# A scene with placements to edit.\n" + renderer(name="ground", extra="bake = true\n") + "\n" + sun
            + "\n" + camera(region=False) + "\n" + box + "\n" + lid + "\n" + shelf + "\n" + pet)



def keys_json(*keys):
    """read-keys' JSON for `keys`, each (t, eye, look_at)."""
    return [dict(t=t, eye=eye, look_at=look_at) for t, eye, look_at in keys]

def run(*argv):
    """scene_edit's exit code, stdout and stderr for `argv`."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = scene_edit.main([str(arg) for arg in argv])
    return code, out.getvalue(), err.getvalue()


class SceneEditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = pathlib.Path(directory.name)
        write_import(self.folder)
        write_import(self.folder, "pet.import.toml", output='[output]\nname = "pet"\n', body=NO_LEVELS)
        self.scene = write_scene(self.folder, scene_text(), HEAD)
        self.before = self.scene.read_bytes()

    def lines(self):
        return self.scene.read_text().splitlines(keepends=True)

    def assert_refused(self, *assignments, why):
        """`set` with `assignments` exits 1 naming `why`, and leaves the folder as it was."""
        listing = sorted(self.folder.iterdir())
        code, _, err = run("set", self.scene, *(part for text in assignments for part in ("--set", text)))
        self.assertEqual(code, 1)
        self.assertRegex(err, why)
        self.assertEqual(self.scene.read_bytes(), self.before)
        self.assertEqual(sorted(self.folder.iterdir()), listing)

    def test_component_fields_can_be_changed(self):
        self.assertEqual(run("set", self.scene, "--set", "camera.camera.near_z=2")[0], 0)
        objects = json.loads(run("read", self.scene)[1])["objects"]
        camera = next(item for item in objects if item["name"] == "camera")
        self.assertEqual(camera["components"]["camera"]["near_z"], 2)

    def test_component_add_and_remove(self):
        self.assertEqual(run("add-component", self.scene, "box", "camera")[0], 0)
        self.assertIn(b"[objects.camera]", self.scene.read_bytes())
        self.assertEqual(run("remove-component", self.scene, "box", "camera")[0], 0)
        self.assertEqual(run("read", self.scene)[0], 0)

    def test_add_camera_writes_only_an_empty_table(self):
        self.assertEqual(run("add-component", self.scene, "box", "camera")[0], 0)
        objects = tomllib.loads(self.scene.read_text())["objects"]
        self.assertEqual(next(obj["camera"] for obj in objects if obj["name"] == "box"), {})

    def test_add_component_reports_all_required_fields_before_writing(self):
        code, _, error = run("add-component", self.scene, "box", "director")
        self.assertEqual(code, 1)
        self.assertRegex(error, r"director.*timeline.*bind")
        self.assertEqual(self.scene.read_bytes(), self.before)

    def test_add_component_accepts_required_fields(self):
        clip = self.folder / "flight.anim.toml"
        clip.write_text('source = "flight.glb"\nanimation = "flight"\n')
        code, _, error = run("add-component", self.scene, "camera", "director", "--set",
                             'director.timeline="flight"', "--set", 'director.bind={ camera = "camera" }')
        self.assertEqual(code, 0, error)
        director = json.loads(run("read", self.scene)[1])["objects"][2]["components"]["director"]
        self.assertEqual(director["bind"], {"camera": "camera"})
        self.assertEqual(director["wrap"], "hold")
        self.assertFalse(director["play"])

    def test_locked_transform_field(self):
        objects = json.loads(run("read", self.scene)[1])["objects"]
        self.assertIn("transform", objects[0]["locked"])
        self.assert_refused("ground.transform.position=1,2,3", why="baked")

    def test_read_lists_every_object_as_authored_with_defaults(self):
        code, out, _ = run("read", self.scene)
        self.assertEqual(code, 0)
        objects = {item["name"]: item for item in json.loads(out)["objects"]}
        self.assertEqual(list(objects), ["ground", "sun", "camera", "box", "lid", "shelf", "pet"])
        self.assertEqual(objects["box"], dict(name="box", parent=None, locked={},
            transform=dict(position=[1.0, 2.0, 3.0], rotation=[0.0] * 3, scale=[1.0] * 3),
            components=dict(mesh_renderer=dict(mesh="mesh.import.toml", bake=False))))
        self.assertEqual(objects["lid"]["parent"], "box")
        self.assertTrue(objects["ground"]["components"]["mesh_renderer"]["bake"])
        self.assertIn("light", objects["sun"]["components"])
        self.assertEqual(objects["sun"]["transform"]["rotation"], [40.0, 30.0, 0.0])

    def test_read_says_why_set_would_refuse_a_baked_transform(self):
        _, out, _ = run("read", self.scene)
        locked = {item["name"]: item["locked"] for item in json.loads(out)["objects"]}
        self.assertEqual([name for name, why in locked.items() if why], ["ground", "sun"])
        self.assert_refused("ground.transform.position=1,2,3", why=locked["ground"]["transform"])

    def test_read_writes_its_json_to_a_file_when_asked(self):
        out_path = self.folder / "objects.json"
        code, out, _ = run("read", self.scene, "-o", out_path)
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(json.loads(out_path.read_text(encoding="utf-8")), json.loads(run("read", self.scene)[1]))

    def test_read_into_a_missing_folder_fails_saying_where(self):
        out_path = self.folder / "missing" / "objects.json"
        code, out, err = run("read", self.scene, "-o", out_path)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("objects.json", err)
        self.assertNotIn("Traceback", err)

    def test_an_existing_value_changes_in_place_and_keeps_its_comment(self):
        before = self.lines()
        self.assertEqual(run("set", self.scene, "--set", "box.transform.position=0.5,-2,4.25")[0], 0)
        after = self.lines()
        changed = [(old, new) for old, new in zip(before, after) if old != new]
        self.assertEqual(len(after), len(before))
        self.assertEqual(changed, [(BOX_POSITION, "position = [0.5, -2.0, 4.25]  # on the table\n")])

    def test_a_value_over_several_lines_keeps_its_layout(self):
        self.assertEqual(run("set", self.scene, "--set", "shelf.transform.position=4,5,6")[0], 0)
        self.assertIn(SHELF_POSITION.replace("1.0", "4.0").replace("2.0", "5.0").replace("3.0", "6.0"), self.scene.read_text())

    def test_a_skinned_renderer_is_placed(self):
        self.assertEqual(run("set", self.scene, "--set", "pet.transform.position=0.5,0,-0.25", "--set", "pet.transform.scale=2,2,2")[0], 0)
        pet = {item["name"]: item for item in json.loads(run("read", self.scene)[1])["objects"]}["pet"]
        self.assertIn("skinned_renderer", pet["components"])
        self.assertEqual((pet["transform"]["position"], pet["transform"]["scale"]), ([0.5, 0.0, -0.25], [2.0, 2.0, 2.0]))

    def test_the_last_of_two_values_for_one_field_stays(self):
        self.assertEqual(run("set", self.scene, "--set", "lid.transform.position=1,1,1", "--set", "lid.transform.position=2,2,2")[0], 0)
        text = self.scene.read_text()
        self.assertIn("position = [2.0, 2.0, 2.0]" + chr(10), text)
        self.assertNotIn("position = [1.0, 1.0, 1.0]", text)
        self.assertEqual(text.count("position = [2.0, 2.0, 2.0]"), 1)

    def test_a_missing_value_is_one_added_line_in_its_object(self):
        before = self.lines()
        self.assertEqual(run("set", self.scene, "--set", "lid.transform.scale=1.5,1.5,2")[0], 0)
        after = self.lines()
        added = after.index("scale = [1.5, 1.5, 2.0]\n")
        self.assertEqual(after[:added] + after[added + 1:], before)
        self.assertEqual(after[added - 1], 'parent = "box"\n')

    def test_added_values_take_the_scene_formats_order(self):
        self.assertEqual(run("set", self.scene, "--set", "lid.transform.scale=2,2,2", "--set", "lid.transform.position=0,1,0")[0], 0)
        after = self.lines()
        lid = after.index('name = "lid"\n')
        self.assertEqual(after[lid + 1:lid + 4], ['parent = "box"\n', "position = [0.0, 1.0, 0.0]\n",
                                                  "scale = [2.0, 2.0, 2.0]\n"])

    def test_several_values_in_one_call(self):
        self.assertEqual(run("set", self.scene, "--set", "box.transform.rotation=0,90,0", "--set", "lid.transform.position=0,1,0")[0], 0)
        objects = {item["name"]: item for item in json.loads(run("read", self.scene)[1])["objects"]}
        self.assertEqual(objects["box"]["transform"]["rotation"], [0.0, 90.0, 0.0])
        self.assertEqual(objects["lid"]["transform"]["position"], [0.0, 1.0, 0.0])

    def test_windows_line_ends_stay(self):
        self.scene.write_bytes(self.before.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(run("set", self.scene, "--set", "lid.transform.position=0,1,0")[0], 0)
        text = self.scene.read_bytes()
        self.assertEqual(text.count(b"\n"), text.count(b"\r\n"))
        self.assertIn(b"position = [0.0, 1.0, 0.0]\r\n", text)

    def test_a_baked_renderer_is_refused(self):
        self.assert_refused("ground.transform.position=1,0,0", why="baked renderer")

    def test_a_light_has_a_locked_transform(self):
        self.assert_refused("sun.transform.rotation=10,30,0", why="moving a light changes the lighting")

    def test_a_camera_transform_is_written_and_loads(self):
        code, _, err = run("set", self.scene, "--set", "camera.transform.position=0,1,0",
                           "--set", "camera.transform.rotation=10,30,0")
        self.assertEqual(code, 0, err)
        code, out, err = run("read", self.scene)
        self.assertEqual(code, 0, err)
        camera = next(item for item in json.loads(out)["objects"] if item["name"] == "camera")
        self.assertEqual(camera["transform"]["position"], [0.0, 1.0, 0.0])
        self.assertEqual(camera["transform"]["rotation"], [10.0, 30.0, 0.0])
        self.assertEqual(camera["locked"], {})

    def test_one_refusal_writes_none_of_the_call(self):
        self.assert_refused("box.transform.position=9,9,9", "ground.transform.scale=2,2,2", why="baked renderer")

    def test_a_result_the_scene_rules_refuse_is_not_written(self):
        self.assert_refused("box.transform.scale=0,1,1", why="scale must be positive")

    def test_a_check_that_cannot_read_the_result_puts_the_file_back(self):
        load = scene_edit.import_settings.load_scene
        with mock.patch.object(scene_edit.import_settings, "load_scene", side_effect=[load(self.scene), OSError("held")]):
            self.assert_refused("box.transform.position=9,9,9", why="held")

    def test_unknown_objects_fields_and_values_are_refused(self):
        self.assert_refused("chair.transform.position=0,0,0", why="no object 'chair'")
        self.assert_refused("box.transform.colour=0,0,0", why="transform.colour")
        self.assert_refused("box.transform.position=0,0", why="3 numbers")
        self.assert_refused("box.transform.position=0,0,0,0", why="3 numbers")
        self.assert_refused("box.transform.position=0,x,0", why="could not convert")
        self.assert_refused("box=0,0,0", why="expected NAME.COMPONENT.FIELD=VALUE")

    def test_only_a_scene_file_is_written(self):
        mesh = self.folder / "mesh.import.toml"
        before = mesh.read_bytes()
        code, _, err = run("set", mesh, "--set", "mesh.transform.position=0,0,0")
        self.assertEqual((code, mesh.read_bytes()), (1, before))
        self.assertIn("only a .scene.toml is written", err)
        backup = self.folder / "scene.scene.toml.bak"
        backup.write_bytes(self.before)
        self.assertEqual(run("set", backup, "--set", "box.transform.position=0,0,0")[0], 1)
        self.assertEqual(backup.read_bytes(), self.before)

    def test_a_missing_or_invalid_scene_is_refused_without_a_traceback(self):
        absent = self.folder / "absent.scene.toml"
        for command in (["read", absent], ["set", absent, "--set", "box.transform.position=0,0,0"]):
            code, out, err = run(*command)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("absent.scene.toml", err)
        self.scene.write_bytes(self.before.replace(b'name = "lid"', b'name = "box"'))
        code, out, err = run("read", self.scene)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("names must be unique", err)


class ProbeEditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = pathlib.Path(directory.name) / ("scene" + sh_probe_settings.REQUEST_SUFFIX)
        self.path.write_bytes(b"# sampling\r\n")

    def read(self):
        code, out, err = run("read-probes", self.path)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_comment_only(self):
        result = self.read()
        self.assertEqual(result["file"], str(self.path))
        self.assertTrue(result["valid"])
        self.assertIsNone(result["error"])
        defaults = {item["key"]: item["default"] for item in result["keys"]}
        self.assertEqual(defaults, dict(spacing="automatic", directions=sh_probe_settings.DIRECTIONS,
                                        spp=sh_probe_settings.SPP))
        for item in result["keys"]:
            self.assertIsNone(item["line"])
            self.assertIsNone(item["value"])

    def test_camera_region_sets_default(self):
        from r3d.views.probes import spacing_for

        write_import(self.path.parent)
        scene = write_scene(self.path.parent, renderer(extra="bake = true\n" + REGION) + camera(), HEAD)
        region, near = scene_edit.import_settings.seal_camera(scene_edit.load(scene))
        defaults = {item["key"]: item["default"] for item in self.read()["keys"]}
        self.assertEqual(defaults["spacing"], spacing_for(*region, None, near))

    def test_set_and_read_lines(self):
        self.assertEqual(run("set-probes", self.path, "--set", "spp=2", "--set", "spacing=0.25")[0], 0)
        self.assertEqual(self.path.read_bytes(), b"# sampling\r\nspp = 2\r\nspacing = 0.25\r\n")
        keys = {item["key"]: item for item in self.read()["keys"]}
        self.assertEqual(keys["spp"], dict(key="spp", value=2, line=2, default=sh_probe_settings.SPP))
        self.assertEqual(keys["spacing"]["line"], 3)

    def test_change_and_remove_keep_comments(self):
        self.path.write_bytes(b'# sampling\r\n"spp"  =  2 # rays\r\nspacing=3 # units\r\ndirections=1_024')
        self.assertEqual(run("set-probes", self.path, "--set", "spp=3", "--remove", "spacing")[0], 0)
        self.assertEqual(self.path.read_bytes(), b'# sampling\r\n"spp"  =  3 # rays\r\n# units\r\ndirections=1_024')
        self.assertIsNone(sh_probe_settings.load(self.path.with_name("scene.scene.toml")).spacing)

    def test_equal_value_keeps_bytes(self):
        original = b"directions=1_024\nspacing = 2.00 # units"
        self.path.write_bytes(original)
        self.assertEqual(run("set-probes", self.path, "--set", "directions=1024", "--set", "spacing=2")[0], 0)
        self.assertEqual(self.path.read_bytes(), original)

    def test_fix_invalid_type_with_equal_number(self):
        self.path.write_bytes(b"spp = 1.0 # count\n")
        self.assertEqual(run("set-probes", self.path, "--set", "spp=1")[0], 0)
        self.assertEqual(self.path.read_bytes(), b"spp = 1 # count\n")

    def test_refused_edit_leaves_file_alone(self):
        original = b"spp = 1\n"
        self.path.write_bytes(original)
        for bad in ("spacing=0", "directions=-2", "spp=true", "spp=1.0", "extra=2"):
            with self.subTest(bad=bad):
                first = "spp=2" if bad.startswith("spacing") else "spacing=2"
                code, _, err = run("set-probes", self.path, "--set", first, "--set", bad)
                self.assertEqual(code, 1)
                self.assertIn(bad.split("=")[0], err)
                self.assertEqual(self.path.read_bytes(), original)

    def test_nonfinite_value_is_valid_json(self):
        self.path.write_bytes(b"spacing = nan\n")
        result = self.read()
        self.assertFalse(result["valid"])
        self.assertEqual(next(key["value"] for key in result["keys"] if key["key"] == "spacing"), "nan")

    def test_unknown_key(self):
        self.path.write_bytes(b"extra = 1\nspp = 2\n")
        result = self.read()
        self.assertFalse(result["valid"])
        self.assertIn("extra", result["error"])
        self.assertEqual(next(key["line"] for key in result["keys"] if key["key"] == "spp"), 2)


WALK_KEYS = """# A walk round the box.
node = "camera"
animation = "walk"

[[keys]]
t = 0
eye = [0, 1, 5]
look_at = [0, 1, 0]

# Round the corner.
[[keys]]
t = 2.50
eye = [5, 1, 0]   # beside the box
look_at = [0, 1, 0]

[[keys]]
t = 5
eye = [0, 1, -5]
look_at = [0, 1, 0]
"""
WALK_ANIM = 'source = "walk.keys.toml"\nanimation = "walk"\n'
# The walk's keys as set-keys spells them, unchanged.
WALK = ("0:0:0,1,5:0,1,0", "1:2.5:5,1,0:0,1,0", "2:5:0,1,-5:0,1,0")


def camera_object(name, clip=None):
    """A camera named `name` with no region, flying `clip` when given."""
    return camera(path=clip is not None, region=False, name=name, clip=clip)


class KeysEditTests(unittest.TestCase):
    """A scene whose first camera walks a keys path that a baked renderer's visibility keeps, a second camera on a
    .glb clip, and a third on none."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = pathlib.Path(directory.name)
        write_import(self.folder)
        self.keys = self.folder / "walk.keys.toml"
        self.keys.write_text(WALK_KEYS, newline="\n")
        (self.folder / "walk.anim.toml").write_text(WALK_ANIM)
        objects = (renderer(extra="bake = true\n") + sun_object() + camera_object("walker", "walk.anim.toml")
                   + camera_object("flyer", "fly.anim.toml") + camera_object("still"))
        self.scene = write_scene(self.folder, objects, HEAD)
        self.before = self.keys.read_bytes()

    def set_keys(self, *keys):
        return run("set-keys", self.keys, *(f"--key={key}" for key in keys))

    def assert_refused(self, *keys, why):
        """`set-keys` with `keys` exits 1 naming `why`, and leaves the folder as it was."""
        listing = sorted(self.folder.iterdir())
        code, _, err = self.set_keys(*keys)
        self.assertEqual(code, 1)
        self.assertRegex(err, why)
        self.assertEqual(self.keys.read_bytes(), self.before)
        self.assertEqual(sorted(self.folder.iterdir()), listing)

    def read_objects(self):
        code, out, err = run("read", self.scene)
        self.assertEqual(code, 0, err)
        return {item["name"]: item for item in json.loads(out)["objects"]}

    def test_read_lists_each_camera_director(self):
        objects = self.read_objects()
        walker = objects["walker"]["components"]["director"]
        flyer = objects["flyer"]["components"]["director"]
        self.assertEqual((walker["timeline"], walker["bind"]), ("walk", {"camera": "walker"}))
        self.assertEqual((flyer["timeline"], flyer["bind"]), ("fly", {"camera": "flyer"}))
        self.assertNotIn("director", objects["still"]["components"])
        self.assertNotIn("director", objects["mesh"]["components"])

    def test_read_gives_a_director_its_timelines_keys_file(self):
        objects = self.read_objects()
        self.assertEqual(objects["walker"]["components"]["director"]["keys_file"], str(self.keys.resolve()))
        self.assertIsNone(objects["flyer"]["components"]["director"]["keys_file"], "a .glb clip has no keys file")

    def test_keys_file_is_never_written_back(self):
        before = self.scene.read_bytes()
        code, _, _ = run("set", self.scene, "--set", 'walker.director.keys_file="x.keys.toml"')
        self.assertEqual(code, 1)
        code, _, _ = run("add-component", self.scene, "still", "director", "--set", 'director.timeline="walk"',
                         "--set", 'director.bind={ camera = "still" }', "--set", 'director.keys_file="x.keys.toml"')
        self.assertEqual(code, 1)
        self.assertEqual(self.scene.read_bytes(), before)

    def test_a_timeline_that_does_not_read_refuses_the_read(self):
        (self.folder / "walk.anim.toml").write_text('source = "walk.keys.toml"\n')
        code, _, err = run("read", self.scene)
        self.assertEqual(code, 1)
        self.assertIn("walk.anim.toml", err)

    def test_a_keys_source_counts_in_any_case(self):
        upper = self.folder / "Walk.KEYS.TOML"
        self.keys.rename(upper)
        (self.folder / "walk.anim.toml").write_text('source = "Walk.KEYS.TOML"\nanimation = "walk"\n')
        self.assertEqual(self.read_objects()["walker"]["components"]["director"]["keys_file"], str(upper.resolve()))

    def test_read_keys_lists_the_keys_as_authored(self):
        code, out, _ = run("read-keys", self.keys)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), dict(node="camera", animation="walk", keys=keys_json(
            (0, [0, 1, 5], [0, 1, 0]), (2.5, [5, 1, 0], [0, 1, 0]), (5, [0, 1, -5], [0, 1, 0]))))

    def test_read_keys_writes_its_json_to_a_file_when_asked(self):
        out = self.folder / "keys.json"
        self.assertEqual(run("read-keys", self.keys, "-o", out)[:2], (0, ""))
        self.assertEqual(json.loads(out.read_text())["animation"], "walk")

    def test_the_same_keys_leave_every_byte(self):
        self.assertEqual(self.set_keys(*WALK)[0], 0)
        self.assertEqual(self.keys.read_bytes(), self.before)

    def test_a_moved_eye_changes_only_its_number(self):
        code, _, err = self.set_keys(WALK[0], "1:2.5:6,1,0:0,1,0", WALK[2])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.keys.read_text(), WALK_KEYS.replace("eye = [5, 1, 0]", "eye = [6, 1, 0]"))

    def test_a_fractional_value_is_written_in_its_fewest_digits(self):
        self.assertEqual(self.set_keys(WALK[0], "1:2.25:5,1,0.5:0,1,0", WALK[2])[0], 0)
        text = self.keys.read_text()
        self.assertIn("t = 2.25\n", text)
        self.assertIn("eye = [5, 1, 0.5]   # beside the box\n", text)

    def test_an_added_key_is_a_table_of_its_own_in_place(self):
        self.assertEqual(self.set_keys(WALK[0], "new:1:3,1,3:0,1,0", WALK[1], WALK[2])[0], 0)
        added = "[[keys]]\nt = 1\neye = [3, 1, 3]\nlook_at = [0, 1, 0]\n\n"
        self.assertEqual(self.keys.read_text(), WALK_KEYS.replace("# Round the corner.", added + "# Round the corner."))

    def test_a_key_added_last_follows_the_last(self):
        self.assertEqual(self.set_keys(*WALK, "new:7.5:-5,1,0:0,1,0")[0], 0)
        self.assertEqual(self.keys.read_text(),
                         WALK_KEYS + "\n[[keys]]\nt = 7.5\neye = [-5, 1, 0]\nlook_at = [0, 1, 0]\n")

    def test_a_deleted_last_key_takes_only_its_own_table(self):
        self.assertEqual(self.set_keys(WALK[0], WALK[1])[0], 0)
        self.assertEqual(self.keys.read_text(), WALK_KEYS.split("\n[[keys]]\nt = 5\n")[0])

    def test_deleting_a_key_keeps_the_comment_above_the_next(self):
        self.assertEqual(self.set_keys("1:0:5,1,0:0,1,0", WALK[2])[0], 0)
        self.assertEqual(self.keys.read_text(), WALK_KEYS.replace(
            "[[keys]]\nt = 0\neye = [0, 1, 5]\nlook_at = [0, 1, 0]\n\n", "").replace("t = 2.50", "t = 0"))

    def test_windows_line_ends_stay(self):
        self.keys.write_bytes(self.before.replace(b"\n", b"\r\n"))
        self.assertEqual(self.set_keys(WALK[0], "new:1:3,1,3:0,1,0", "1:2.5:6,1,0:0,1,0", WALK[2])[0], 0)
        text = self.keys.read_bytes()
        self.assertEqual(text.count(b"\n"), text.count(b"\r\n"))
        self.assertIn(b"eye = [3, 1, 3]\r\n", text)
        self.assertIn(b"eye = [6, 1, 0]   # beside the box\r\n", text)

    def test_keys_file_refusals_are_not_written(self):
        self.assert_refused("0:1:0,1,5:0,1,0", WALK[1], why="times must start at zero")
        self.assert_refused(WALK[0], "1:0:5,1,0:0,1,0", why="increase strictly")
        self.assert_refused(WALK[0], why="at least two keys")
        self.assert_refused("0:0:0,1,5:0,1,5", WALK[1], why="look_at must differ from eye")

    def test_malformed_keys_are_refused(self):
        self.assert_refused("0:0:0,1,5", WALK[1], why="expected FROM:T:EX,EY,EZ:LX,LY,LZ")
        self.assert_refused("0:0:0,1:0,1,0", WALK[1], why="3 numbers")
        self.assert_refused("0:x:0,1,5:0,1,0", WALK[1], why="could not convert")
        self.assert_refused(WALK[0], "9:2.5:5,1,0:0,1,0", why="no row 9")
        self.assert_refused(WALK[0], "0:2.5:5,1,0:0,1,0", why="row 0 is named twice")
        self.assert_refused(WALK[0], "one:2.5:5,1,0:0,1,0", why="FROM is a key's index in the file, or new")
        self.assert_refused("0:0:0,1,inf:0,1,0", WALK[1], why="finite")

    def test_only_a_keys_file_is_written(self):
        anim = self.folder / "walk.anim.toml"
        code, _, err = run("set-keys", anim, "--key", WALK[0], "--key", WALK[1])
        self.assertEqual((code, anim.read_text()), (1, WALK_ANIM))
        self.assertIn("only a .keys.toml is written", err)
        self.assertEqual(run("read-keys", anim)[0], 1)

    def test_a_missing_or_invalid_keys_file_is_refused_without_a_traceback(self):
        absent = self.folder / "absent.keys.toml"
        for command in (["read-keys", absent], ["set-keys", absent, "--key", WALK[0], "--key", WALK[1]]):
            code, out, err = run(*command)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("absent.keys.toml", err)
        self.keys.write_text(WALK_KEYS.replace("t = 2.50", "t = 0"), newline="\n")
        code, out, err = run("read-keys", self.keys)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("increase strictly", err)


    def test_a_missing_timeline_is_refused_without_a_traceback(self):
        (self.folder / "walk.anim.toml").unlink()
        code, out, err = run("read", self.scene)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("walk.anim.toml", err)

    def test_a_deleted_middle_key_takes_the_comment_above_it(self):
        self.assertEqual(self.set_keys(WALK[0], "2:5:0,1,-5:0,1,0")[0], 0)
        self.assertEqual(self.keys.read_text(), WALK_KEYS.replace(
            "# Round the corner.\n[[keys]]\nt = 2.50\neye = [5, 1, 0]   # beside the box\nlook_at = [0, 1, 0]\n\n", ""))

    def test_comments_after_the_last_key_and_on_a_header_stay(self):
        text = WALK_KEYS.replace("[[keys]]\nt = 5", "[[keys]]  # the far side\nt = 5") + "\n# The end.\n"
        self.keys.write_text(text, newline="\n")
        self.assertEqual(self.set_keys(WALK[0], WALK[1], "2:5:0,1,-6:0,1,0", "new:6:1,1,1:0,1,0")[0], 0)
        self.assertEqual(self.keys.read_text(), text.replace("eye = [0, 1, -5]", "eye = [0, 1, -6]").replace(
            "\n# The end.\n", "\n[[keys]]\nt = 6\neye = [1, 1, 1]\nlook_at = [0, 1, 0]\n\n# The end.\n"))

    def test_kept_keys_out_of_the_files_order_carry_their_own_tables(self):
        self.assert_refused(WALK[0], "2:5:0,1,-5:0,1,0", "1:2.5:5,1,0:0,1,0", why="increase strictly")
        self.assertEqual(self.set_keys(WALK[0], "2:2.5:0,1,-5:0,1,0", "1:5:5,1,0:0,1,0")[0], 0)
        self.assertEqual(self.keys.read_text(), WALK_KEYS.split("\n# Round the corner.\n")[0]
                         + "\n[[keys]]\nt = 2.5\neye = [0, 1, -5]\nlook_at = [0, 1, 0]\n"
                         + "\n# Round the corner.\n[[keys]]\nt = 5\neye = [5, 1, 0]   # beside the box\nlook_at = [0, 1, 0]\n")

    def test_one_call_adds_deletes_and_edits(self):
        self.assertEqual(self.set_keys("0:0:0,2,5:0,1,0", "new:1:3,1,3:0,1,0", "2:5:0,1,-5:1,1,0")[0], 0)
        self.assertEqual(json.loads(run("read-keys", self.keys)[1])["keys"], keys_json(
            (0, [0, 2, 5], [0, 1, 0]), (1, [3, 1, 3], [0, 1, 0]), (5, [0, 1, -5], [1, 1, 0])))
        self.assertNotIn("Round the corner", self.keys.read_text())

    def test_a_changed_time_keeps_its_line_comment(self):
        self.keys.write_text(WALK_KEYS.replace("t = 2.50", "t = 2.50  # halfway"), newline="\n")
        self.assertEqual(self.set_keys(WALK[0], "1:3:5,1,0:0,1,-1", WALK[2])[0], 0)
        text = self.keys.read_text()
        self.assertIn("t = 3  # halfway\n", text)
        self.assertIn("look_at = [0, 1, -1]\n", text)

    def test_a_time_spelled_otherwise_but_equal_is_not_rewritten(self):
        self.assertEqual(self.set_keys(WALK[0], "1:2.500:5,1,0:0,1,0", WALK[2])[0], 0)
        self.assertEqual(self.keys.read_bytes(), self.before)

    def test_a_key_added_last_to_a_file_with_no_final_line_end(self):
        self.keys.write_text(WALK_KEYS.rstrip("\n"), newline="\n")
        self.assertEqual(self.set_keys(*WALK, "new:7.5:-5,1,0:0,1,0")[0], 0)
        self.assertEqual(self.keys.read_text(),
                         WALK_KEYS + "\n[[keys]]\nt = 7.5\neye = [-5, 1, 0]\nlook_at = [0, 1, 0]\n")

    def test_keys_written_as_an_inline_array_are_refused(self):
        self.keys.write_text('node = "camera"\nanimation = "walk"\nkeys = [\n'
                             '    { t = 0, eye = [0, 1, 5], look_at = [0, 1, 0] },\n'
                             '    { t = 5, eye = [0, 1, -5], look_at = [0, 1, 0] },\n]\n', newline="\n")
        self.before = self.keys.read_bytes()
        self.assert_refused("0:0:0,1,4:0,1,0", "1:5:0,1,-5:0,1,0", why=r"\[\[keys\]\] tables")

    def test_odd_numbers_and_froms_are_refused(self):
        for key, why in (("0:0:0,1,nan:0,1,0", "finite"), ("0:0:0,,5:0,1,0", "could not convert"),
                         ("²:0:0,1,5:0,1,0", "FROM is"), ("-1:0:0,1,5:0,1,0", "FROM is"), ("", "expected")):
            with self.subTest(key=key):
                self.assert_refused(key, WALK[1], why=why)

    def test_a_keys_file_named_in_capitals_is_read_and_written(self):
        capitals = self.keys.rename(self.folder / "walk.KEYS.TOML")
        self.assertEqual(run("read-keys", capitals)[0], 0)
        code, _, err = run("set-keys", capitals, "--key", WALK[0], "--key", "1:2.5:6,1,0:0,1,0", "--key", WALK[2])
        self.assertEqual(code, 0, err)
        self.assertIn("eye = [6, 1, 0]", capitals.read_text())

    def test_a_quoted_keys_header_is_a_table_too(self):
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                self.keys.write_text(WALK_KEYS.replace("[[keys]]\nt = 5", f"[[{quote}keys{quote}]]\nt = 5"),
                                     newline="\n")
                self.assertEqual(self.set_keys(WALK[0], WALK[1], "2:5:0,1,-6:0,1,0")[0], 0)
                self.assertIn(f"[[{quote}keys{quote}]]\nt = 5\neye = [0, 1, -6]\n", self.keys.read_text())

    def test_a_header_inside_a_multi_line_string_is_refused(self):
        self.keys.write_text(WALK_KEYS.replace('animation = "walk"', 'animation = """walk\n[[keys]]\n"""'),
                             newline="\n")
        self.before = self.keys.read_bytes()
        self.assert_refused("0:0:0,1,4:0,1,0", WALK[1], WALK[2], why=r"\[\[keys\]\] tables")

    def test_a_spaced_keys_header_is_a_table_too(self):
        self.keys.write_text(WALK_KEYS.replace("[[keys]]\nt = 5", "[[ keys ]]\nt = 5"), newline="\n")
        self.assertEqual(self.set_keys(WALK[0], WALK[1], "2:5:0,1,-6:0,1,0")[0], 0)
        self.assertIn("[[ keys ]]\nt = 5\neye = [0, 1, -6]\n", self.keys.read_text())


FIXTURE = pathlib.Path(__file__).resolve().parents[2] / "test/fixtures/timeline"
DEMO = pathlib.Path(__file__).resolve().parents[2] / "demo"
# A track-form keys file whose comments and layout a write must keep.
TRACK_KEYS = """animation = "hop"

# The prop hops over the box.
[[tracks]]
track = "prop"
field = "position"
interp = "cubic"   # smooth
keys = [
    { t = 0, v = [0, 0, 0] },  # starts on the floor
    { t = 1, v = [3, 2, 0] },  # the top
    { t = 2, v = [6, 0, 0] },
]

[[tracks]]
track = "pet"
field = "clip"
blocks = [{ t = 0, clip = "idle" }, { t = 1.5, clip = "walk", speed = 1.15, blend_ms = 250 }]
"""


def packed_clips(scene):
    """{entry: bytes} of every clip the pack of `scene` holds, made as build_pack makes the pack's entries."""
    packs, _ = build_pack.pack_jobs([scene])
    return {key: build_pack.pack_entry(key, source)[2] for entries in packs.values()
            for key, source in entries.items() if source.name.endswith(clip_name.SUFFIX)}


class TrackEditTests(unittest.TestCase):
    """read-tracks, set-tracks and trck on a track-form keys file."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = pathlib.Path(directory.name)
        self.keys = self.folder / "hop.keys.toml"
        self.keys.write_text(TRACK_KEYS, newline="\n")
        self.before = self.keys.read_bytes()

    def tracks(self):
        code, out, err = run("read-tracks", self.keys)
        self.assertEqual(code, 0, err)
        return json.loads(out)["tracks"]

    def set_tracks(self, tracks):
        given = self.folder / "tracks.json"
        given.write_text(json.dumps({"tracks": tracks}))
        return run("set-tracks", self.keys, "--tracks", given)

    def trck(self, keys, tracks=None):
        out = self.folder / "out.trck"
        args = ["trck", keys, "--out", out]
        if tracks is not None:
            given = self.folder / "tracks.json"
            given.write_text(json.dumps({"tracks": tracks}))
            args += ["--tracks", given]
        code, _, err = run(*args)
        self.assertEqual(code, 0, err)
        return out.read_bytes()

    def assert_refused(self, tracks, why):
        code, _, err = self.set_tracks(tracks)
        self.assertEqual(code, 1)
        self.assertRegex(err, why)
        self.assertEqual(self.keys.read_bytes(), self.before)

    def test_read_tracks_lists_the_tracks_as_authored(self):
        tracks = self.tracks()
        self.assertEqual([(t["track"], t["field"]) for t in tracks], [("prop", "position"), ("pet", "clip")])
        self.assertEqual(tracks[0]["keys"][1], {"t": 1, "v": [3, 2, 0], "from": 1})
        self.assertEqual(tracks[1]["blocks"][1], {"t": 1.5, "clip": "walk", "speed": 1.15, "blend_ms": 250, "from": 1})

    def test_read_tracks_refuses_the_camera_form(self):
        code, _, err = run("read-tracks", DEMO / "butterfly/swing.keys.toml")
        self.assertEqual(code, 1)
        self.assertIn("read-keys", err)

    def test_the_same_tracks_leave_every_byte(self):
        self.assertEqual(self.set_tracks(self.tracks())[0], 0)
        self.assertEqual(self.keys.read_bytes(), self.before)

    def test_a_moved_value_changes_only_its_number(self):
        tracks = self.tracks()
        tracks[0]["keys"][1]["v"][1] = 2.5
        tracks[1]["blocks"][1]["speed"] = 1.4
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        expected = TRACK_KEYS.replace("v = [3, 2, 0]", "v = [3, 2.5, 0]").replace("speed = 1.15", "speed = 1.4")
        self.assertEqual(self.keys.read_text(), expected)

    def test_an_added_key_takes_the_rows_layout_and_the_comments_stay(self):
        tracks = self.tracks()
        tracks[0]["keys"].insert(2, {"t": 1.5, "v": [4.5, 1, 0]})
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        text = self.keys.read_text()
        self.assertIn("# The prop hops over the box.\n", text)
        self.assertIn('interp = "cubic"   # smooth\n', text)
        self.assertIn("{ t = 1.5, v = [4.5, 1, 0] }", text)
        self.assertIn("{ t = 0, v = [0, 0, 0] },  # starts on the floor\n", text)
        self.assertEqual(tomllib.loads(text)["tracks"][0]["keys"][2], {"t": 1.5, "v": [4.5, 1, 0]})

    def test_a_deleted_key_leaves_the_others_and_their_comments(self):
        tracks = self.tracks()
        del tracks[0]["keys"][1]
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        text = self.keys.read_text()
        self.assertEqual([key["t"] for key in tomllib.loads(text)["tracks"][0]["keys"]], [0, 2])
        self.assertIn("{ t = 0, v = [0, 0, 0] },  # starts on the floor\n", text)
        self.assertIn("keys = [\n", text)
        self.assertNotIn("# the top", text)

    def test_rows_out_of_the_files_order_are_written_by_place(self):
        tracks = self.tracks()
        keys = tracks[0]["keys"]
        keys[0]["t"], keys[2]["t"] = 2, 0
        keys.reverse()
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        text = self.keys.read_text()
        self.assertIn("{ t = 0, v = [6, 0, 0] },  # starts on the floor\n", text)
        self.assertEqual([key["v"] for key in tomllib.loads(text)["tracks"][0]["keys"]],
                         [[6, 0, 0], [3, 2, 0], [0, 0, 0]])

    def test_blocks_are_edited_added_and_deleted(self):
        tracks = self.tracks()
        tracks[1]["blocks"][1]["blend_ms"] = 100
        tracks[1]["blocks"].append({"t": 1.8, "clip": "idle"})
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        blocks = tomllib.loads(self.keys.read_text())["tracks"][1]["blocks"]
        self.assertEqual(blocks[1]["blend_ms"], 100)
        self.assertEqual(blocks[2], {"t": 1.8, "clip": "idle"})
        tracks = self.tracks()
        del tracks[1]["blocks"][1]
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        self.assertEqual([block["t"] for block in tomllib.loads(self.keys.read_text())["tracks"][1]["blocks"]], [0, 1.8])

    def test_a_changed_interpolation_is_written(self):
        tracks = self.tracks()
        tracks[0]["interp"] = "linear"
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        self.assertEqual(self.keys.read_text(), TRACK_KEYS.replace('interp = "cubic"', 'interp = "linear"'))

    def test_a_row_from_no_place_in_the_file_is_refused(self):
        for origin in (3, -1, 1.5, True, "0"):
            tracks = self.tracks()
            tracks[0]["keys"][1]["from"] = origin
            self.assert_refused(tracks, why="no row")

    def test_rows_a_track_does_not_have_are_refused(self):
        tracks = self.tracks()
        tracks[0]["blocks"] = [{"t": 0, "clip": "idle"}]
        self.assert_refused(tracks, why="has no blocks")

    def test_tracks_that_are_not_a_track_list_are_refused(self):
        for given in ("{", "[]", '{"tracks": 1}', '{"tracks": [1]}'):
            path = self.folder / "tracks.json"
            path.write_text(given)
            code, _, err = run("set-tracks", self.keys, "--tracks", path)
            self.assertEqual(code, 1, given)
            self.assertIn("--tracks", err)
            self.assertEqual(self.keys.read_bytes(), self.before)

    def test_a_crlf_file_stays_crlf(self):
        self.keys.write_bytes(TRACK_KEYS.replace("\n", "\r\n").encode())
        tracks = self.tracks()
        tracks[0]["keys"].insert(1, {"t": 0.5, "v": [1, 1, 0]})
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        written = self.keys.read_bytes()
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
        self.assertIn(b"{ t = 0.5, v = [1, 1, 0] }", written)

    def test_trck_leaves_the_keys_file(self):
        tracks = self.tracks()
        tracks[0]["keys"][1]["v"][1] = 2.5
        self.trck(self.keys, tracks)
        self.assertEqual(self.keys.read_bytes(), self.before)

    def test_free_tangents_are_written_on_every_key(self):
        tracks = self.tracks()
        for key in tracks[0]["keys"]:
            key.update({"in": [1, 0, 0], "out": [1, 0.5, 0]})
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        keys = tomllib.loads(self.keys.read_text())["tracks"][0]["keys"]
        self.assertEqual([key["out"] for key in keys], [[1, 0.5, 0]] * 3)

    def test_adding_removing_or_rebinding_a_track_is_refused(self):
        tracks = self.tracks()
        self.assert_refused(tracks[:1], why="keeps the file's tracks")
        self.assert_refused(tracks + tracks[:1], why="keeps the file's tracks")
        self.assert_refused([dict(tracks[0], track="box"), tracks[1]], why="keeps the file's tracks")
        self.assert_refused([dict(tracks[0], path="child"), tracks[1]], why="keeps the file's tracks")

    def test_a_result_the_keys_rules_refuse_is_not_written(self):
        tracks = self.tracks()
        tracks[0]["keys"][1]["t"] = 5
        self.assert_refused(tracks, why=re.escape(str(self.keys)))

    def test_a_row_named_twice_is_refused(self):
        tracks = self.tracks()
        tracks[0]["keys"][1]["from"] = 0
        self.assert_refused(tracks, why="named twice")

    def test_trck_is_the_packs_entry_on_a_demo_scene(self):
        clips = packed_clips(DEMO / "butterfly/butterfly.scene.toml")
        self.assertEqual(self.trck(DEMO / "butterfly/swing.keys.toml"), clips["swing"])

    def test_trck_is_the_packs_entry_on_a_track_form_scene(self):
        clips = packed_clips(FIXTURE / "timeline.scene.toml")
        self.assertEqual(self.trck(FIXTURE / "path.keys.toml"), clips["path"])

    def test_trck_of_tracks_read_back_is_the_files_own(self):
        code, out, err = run("read-tracks", FIXTURE / "path.keys.toml")
        self.assertEqual(code, 0, err)
        tracks = json.loads(out)["tracks"]
        self.assertEqual(self.trck(FIXTURE / "path.keys.toml", tracks), self.trck(FIXTURE / "path.keys.toml"))

    def test_trck_of_edited_tracks_is_the_entry_of_the_file_they_save(self):
        tracks = self.tracks()
        tracks[0]["keys"].insert(1, {"t": 0.5, "v": [1, 1, 0]})
        given = self.trck(self.keys, tracks)
        self.assertEqual(self.set_tracks(tracks)[0], 0)
        self.assertEqual(given, self.trck(self.keys))
        self.assertNotEqual(given, self.trck(FIXTURE / "path.keys.toml"))


class StartTests(unittest.TestCase):
    """What a scene_edit.py run pays before its command: the host editor runs one each time it opens a scene."""

    def test_reading_loads_no_writer(self):
        # A fresh interpreter: this file's own imports have loaded both already.
        loaded = subprocess.run([sys.executable, "-c", "import sys; from scene import scene_edit; "
                                 "print(sorted({'r3d.build_pack', 'bake.bake'} & set(sys.modules)))"],
                                cwd=pathlib.Path(__file__).resolve().parents[1], capture_output=True, text=True,
                                check=True)
        self.assertEqual(loaded.stdout.strip(), "[]", "the commands that write or pack import these themselves")


if __name__ == "__main__":
    unittest.main()

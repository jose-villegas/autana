"""What the fit, levels and texture stages take from a scene, and that their keys name it (r3d/fit/inputs.py)."""

import contextlib
import copy
import io
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from bake import bake  # noqa: E402
from r3d import lit_mesh  # noqa: E402
from r3d.fit import command, inputs  # noqa: E402
from r3d.fit.inputs import Unrecorded, Values, fit_inputs, source_inputs, texture_inputs  # noqa: E402
from tests.test_bake import TOOL_KEYS, AnyStart, fitted_job  # noqa: E402

TEXTURES = SimpleNamespace(materials=["*"], size=64, fill=None)


def leaves(value, at=()):
    """The path of every value in a record, through its names, tables and lists; an empty one is a value itself."""
    items = vars(value).items() if isinstance(value, SimpleNamespace) else value.items() if isinstance(value, dict) \
        else enumerate(value) if isinstance(value, (list, tuple)) else ()
    found = [path for name, item in items for path in leaves(item, (*at, name))]
    return found or [at]


def altered(value, path):
    """A copy of `value` with another value at `path`."""
    if not path:
        return ["another value"]
    name, rest = path[0], path[1:]
    if isinstance(value, SimpleNamespace):
        return Values(**{**vars(value), name: altered(vars(value)[name], rest)})
    if isinstance(value, dict):
        return {**value, name: altered(value[name], rest)}
    return [altered(item, rest) if index == name else item for index, item in enumerate(value)]


class RecordTests(unittest.TestCase):
    def test_reading_what_is_not_recorded_stops_even_behind_a_default(self):
        record = Values(steps=1)
        for read in (lambda: record.batch, lambda: getattr(record, "batch", None), lambda: hasattr(record, "batch")):
            with self.assertRaisesRegex(Unrecorded, "'batch' is read but not recorded"):
                read()
        self.assertEqual(copy.deepcopy(record), record)

    def test_a_table_stops_at_a_name_it_was_not_given(self):
        """A mesh rule's seam or a source's clips, read with a default, would change a fit its key does not."""
        record = fit_inputs(*fitted_job())
        for table, name in ((record.settings.meshes[0], "seam"), (record.settings.source, "clips")):
            for read in (lambda: table.get(name), lambda: table.get(name, "lock"), lambda: table[name], lambda: name in table):
                with self.subTest(name=name), self.assertRaisesRegex(Unrecorded, f"'{name}' is read but not recorded"):
                    read()
        self.assertEqual(copy.deepcopy(record), record)

    def test_a_path_is_refused_anywhere_but_at_the_source(self):
        """Keys leave paths out, so one elsewhere would name a file whose change no key sees."""
        job, scene = fitted_job()
        job.settings.curves = {"folder": pathlib.Path("curves")}
        with self.assertRaisesRegex(TypeError, "settings.curves.folder"):
            fit_inputs(job, scene)
        job, _ = fitted_job()
        job.settings.double_sided = [pathlib.Path("leaf")]
        for record in (texture_inputs, lambda job: source_inputs(job.settings)):
            with self.assertRaisesRegex(TypeError, "double_sided.0"):
                record(job)

    def test_the_record_holds_values_only(self):
        """Nothing in it leads back to the scene or the import, whose other fields it would then hide."""
        record = fit_inputs(*fitted_job())
        for path in leaves(record):
            value = record
            for name in path:
                value = getattr(value, name) if isinstance(value, SimpleNamespace) else value[name]
            allowed = pathlib.Path if path == ("settings", "source", "path") else (str, int, float, bool, type(None), list, set)
            self.assertIsInstance(value, allowed, path)


class KeyTests(unittest.TestCase):
    def setUp(self):
        self.job, self.scene = fitted_job()

    def keys(self, job=None, scene=None):
        return bake.stage_keys(job or self.job, scene or self.scene, TOOL_KEYS, AnyStart(), textures=TEXTURES)

    def texture_key(self, job):
        mesh = SimpleNamespace(job=job, key="mesh", source=None, holder=None, scene=None, stages={}, tree=pathlib.Path("one.bundle"))
        return bake.texture_bake(mesh, "entry", TEXTURES, AnyStart(), TOOL_KEYS).key

    def test_every_recorded_value_moves_the_fit_key(self):
        record, before = fit_inputs(self.job, self.scene), self.keys()["fit"]
        paths = [path for path in leaves(record) if path != ("settings", "source", "path")]
        self.assertGreater(len(paths), 20)
        for path in paths:
            with self.subTest(path=path), mock.patch.object(inputs, "fit_inputs", return_value=altered(record, path)):
                self.assertNotEqual(self.keys()["fit"], before)

    def test_the_source_file_counts_by_its_content(self):
        before = self.keys()
        with mock.patch.object(bake, "source_hash", return_value="other bytes"):
            after = self.keys()
        self.assertNotEqual(before["fit"], after["fit"])
        moved = copy.deepcopy(self.job)
        moved.settings.source["path"] = pathlib.Path("elsewhere") / moved.settings.source["path"].name
        with mock.patch.object(bake, "source_hash", return_value="other bytes"):
            self.assertEqual(self.keys(moved)["fit"], after["fit"])

    def test_what_the_scene_says_reaches_the_fit_key(self):
        """Values the start and the reference bytes need not show."""
        def lens(job, scene):
            scene.camera.components["camera"].half_fov_short_tan *= 2

        def score(job, scene):
            job.renderer.fit.score.size = [size * 2 for size in job.renderer.fit.score.size]

        def ticks(job, scene):
            job.settings.position_scale = 2 * inputs.POSITION_SCALE

        def sides(job, scene):
            job.settings.double_sided = {"another material"}

        before = self.keys()["fit"]
        for change in (lens, score, ticks, sides):
            job, scene = copy.deepcopy((self.job, self.scene))
            change(job, scene)
            with self.subTest(change=change.__name__):
                self.assertNotEqual(self.keys(job, scene)["fit"], before)

    def test_a_default_tick_scale_is_recorded_as_its_number(self):
        self.job.settings.position_scale = None
        self.assertEqual(fit_inputs(self.job, self.scene).settings.position_scale, lit_mesh.POSITION_SCALE)

    def test_the_materials_drawn_from_both_sides_move_the_levels_and_texture_keys(self):
        """Loading a source splits an unlisted material whose objects disagree."""
        other = copy.deepcopy(self.job)
        other.settings.double_sided = {"another material"}
        with mock.patch.object(inputs, "fit_inputs", return_value=fit_inputs(self.job, self.scene)):
            self.assertNotEqual(self.keys()["levels"], self.keys(other)["levels"])
        self.assertNotEqual(self.texture_key(self.job), self.texture_key(other))

    def test_a_new_scene_field_moves_no_key(self):
        before = self.keys()
        job, scene = copy.deepcopy((self.job, self.scene))
        scene.weather = "rain"
        job.object.components["contact_shadow"] = SimpleNamespace(shape="blob", strength=75)
        scene.camera.components["camera"].exposure = 2.0
        self.assertEqual(self.keys(job, scene)["fit"], before["fit"])
        self.assertEqual(self.keys(job, scene)["levels"], before["levels"])

    def test_the_scene_loader_is_no_part_of_the_stages_after_the_start(self):
        for stage in ("fit", "levels", "texture", "colours"):
            units, unresolved = bake.stage_units(stage)
            names = {name for unit in units if unit.path.name == "import_settings.py" for name in unit.names}
            with self.subTest(stage=stage):
                self.assertFalse(unresolved)
                self.assertFalse({name for name in names if name.startswith("load_")})


class SourceTests(unittest.TestCase):
    def test_the_texture_and_levels_records_are_what_loading_a_source_reads(self):
        job, _ = fitted_job()
        record = texture_inputs(job)
        self.assertEqual((record.asset_name, record.settings), (job.asset_name, source_inputs(job.settings)))
        with self.assertRaises(Unrecorded):
            record.settings.curves


class CommandTests(unittest.TestCase):
    def run_command(self, scene, *argv):
        error = io.StringIO()
        with mock.patch.object(command, "load_scene", return_value=scene), \
                mock.patch.object(command.appearance_simplify, "main", return_value=0) as fit, \
                contextlib.redirect_stderr(error):
            try:
                code = command.main(["--scene", "room.scene.toml", *argv])
            except SystemExit as stopped:
                code = stopped.code
        return code, fit, error.getvalue()

    def test_the_named_renderers_record_reaches_the_fit_with_the_fits_own_options(self):
        job, scene = fitted_job()
        code, fit, _ = self.run_command(scene, "--object", job.object.name, "--start", "a.bundle", "--steps", "3")
        self.assertEqual(code, 0)
        fit.assert_called_once_with(["--start", "a.bundle", "--steps", "3"], fit_inputs(job, scene))

    def test_an_unknown_or_ambiguous_object_is_refused_naming_the_choices(self):
        job, scene = fitted_job()
        two = SimpleNamespace(camera=scene.camera, renderers=[job, job])
        for drawn, argv in ((scene, ("--object", "nothing")), (two, ())):
            code, fit, error = self.run_command(drawn, *argv)
            self.assertEqual(code, 2)
            self.assertIn(job.object.name, error)
            fit.assert_not_called()


class PlacementTests(unittest.TestCase):
    def test_a_moved_object_is_refused(self):
        from r3d import appearance_simplify

        record = fit_inputs(*fitted_job())
        record.object.identity = False
        with mock.patch.object(appearance_simplify, "start_mesh"), \
                mock.patch.object(appearance_simplify, "matched", return_value=(mock.MagicMock(), None)), \
                self.assertRaisesRegex(ValueError, "transform must be identity"):
            appearance_simplify.main(["--start", "a.bundle", "--poses", "p", "--reference", "r", "--out", "o"], record)


if __name__ == "__main__":
    unittest.main()

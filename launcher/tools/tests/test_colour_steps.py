"""Small colour steps of a fitted rest are drawn as one colour before its levels, for the renderers a scene names."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from bake import bake, produce  # noqa: E402
from r3d import mesh_bundle  # noqa: E402
from r3d.import_settings import SettingsError  # noqa: E402
from r3d.lit_mesh import build_lit_mesh, bundle_entries, read_bundle_mesh  # noqa: E402
from r3d.lod.colour_steps import COLOUR_STEP, welded, welded_fit  # noqa: E402
from r3d.lod.levels_stage import levels  # noqa: E402
from r3d.lod.weld_settings import welds  # noqa: E402
from test_bake import AnyStart, TOOL_KEYS, fitted_job  # noqa: E402

CELLS = 24
CELL = 10
SCALE = 4
CLUSTER = 32
GREY = 96


def fan(colours):
    """(points, colours, tris): one triangle per colour, all meeting at point 0 and apart everywhere else."""
    points, rgb, tris = [], [], []
    for k, colour in enumerate(colours):
        tris.append([len(points), len(points) + 1, len(points) + 2])
        points += [[0, 0, 0], [10 * k + 10, 0, 5], [10 * k + 10, 5, 0]]
        rgb += [colour] * 3
    return np.array(points), np.array(rgb), np.array(tris)


def shared(colours, textured=()):
    """The colours at the point every triangle meets at, welded."""
    points, rgb, tris = fan(colours)
    return welded(points, rgb, tris, np.isin(np.arange(len(tris)), textured))[::3].tolist()


def ground(step, back=None):
    """A fit's bundle of flat ground whose squares differ by `step` in a chessboard, by `back` from behind."""
    column, row = (each.ravel() for each in np.meshgrid(np.arange(CELLS), np.arange(CELLS)))
    square = ((0, 0), (0, 1), (1, 1), (1, 0))
    corners = np.stack([np.column_stack([column + x, 0 * column, row + z]) for x, z in square], 1)
    first = np.arange(CELLS * CELLS)[:, None] * 4
    tris = np.stack([first + [0, 1, 2], first + [0, 2, 3]], 1).reshape(-1, 3)
    steps = [step] * 3 + ([] if back is None else [back] * 3)
    rgb = GREY + np.repeat((column + row) % 2, 4)[:, None] * np.asarray(steps)
    mesh = build_lit_mesh(corners.reshape(-1, 3) * float(CELL), rgb, tris, np.full(len(tris), int(back is not None)),
                          position_scale=SCALE, meshlet_triangles=CLUSTER)
    return mesh_bundle.encode([*bundle_entries("m", mesh), ("m.note", b"NOTE", b"kept")], [])


def stored(data):
    return read_bundle_mesh(mesh_bundle.decode(data)[0], "m")


class ColourStepTests(unittest.TestCase):
    def test_a_small_step_becomes_the_colour_between_the_two_and_a_larger_one_stays(self):
        for channel in range(3):
            with self.subTest(channel=channel):
                near, middle, far = ([GREY] * 3 for _ in range(3))
                near[channel] += COLOUR_STEP
                middle[channel] += COLOUR_STEP // 2
                far[channel] += COLOUR_STEP + 1
                self.assertEqual(shared([[GREY] * 3, near]), [middle] * 2)
                self.assertEqual(shared([[GREY] * 3, far]), [[GREY] * 3, far])

    def test_a_row_of_small_steps_does_not_run_together(self):
        row = [[GREY + 10 * k, GREY, GREY] for k in range(8)]
        drawn = np.array(shared(row))
        self.assertGreater(len(np.unique(drawn, axis=0)), 1)
        self.assertLessEqual(np.abs(drawn - row).max(), COLOUR_STEP // 2)

    def test_back_colours_hold_a_seam_as_front_ones_do(self):
        front = [GREY] * 3
        close, apart = (front + [GREY, GREY, GREY + step] for step in (COLOUR_STEP, COLOUR_STEP + 1))
        self.assertEqual(shared([front * 2, apart]), [front * 2, apart])
        self.assertEqual(shared([front * 2, close]), [front + [GREY, GREY, GREY + COLOUR_STEP // 2]] * 2)

    def test_a_textured_triangle_keeps_its_light(self):
        colours = [[GREY] * 3, [GREY + 2] * 3, [GREY + 4] * 3]
        self.assertEqual(shared(colours, textured=[1]), [[GREY + 2] * 3] * 3)
        self.assertEqual(shared(colours[:2], textured=[1]), colours[:2])

    def test_only_colours_at_one_point_join(self):
        points, rgb, tris = fan([[GREY] * 3, [GREY + 2] * 3])
        points[3] += 1
        np.testing.assert_array_equal(welded(points, rgb, tris, np.zeros(2, bool)), rgb)


class WeldedFitTests(unittest.TestCase):
    def test_the_levels_of_a_welded_fit_store_a_shared_corner_once(self):
        even, small, large = (stored(levels(welded_fit(ground(step), None, None), "m", False, CLUSTER))
                              for step in (0, COLOUR_STEP, COLOUR_STEP + 1))
        self.assertEqual(len(small.pos), len(even.pos))
        self.assertEqual(len(small.clusters), len(even.clusters))
        self.assertGreater(len(large.pos), len(even.pos))
        self.assertEqual(len(small.tris), len(even.tris))

    def test_only_the_colours_of_the_rest_change(self):
        data = ground(COLOUR_STEP, back=COLOUR_STEP // 2)
        (before, _), (after, _) = mesh_bundle.decode(data), mesh_bundle.decode(welded_fit(data, None, None))
        self.assertEqual([row for row in after if row[0] != "m"], [row for row in before if row[0] != "m"])
        old, new = stored(data), stored(welded_fit(data, None, None))
        np.testing.assert_array_equal(new.pos, old.pos)
        np.testing.assert_array_equal(new.tris, old.tris)
        inner = np.all((new.pos[:, [0, 2]] > 0) & (new.pos[:, [0, 2]] < CELLS * CELL * SCALE), axis=1)
        self.assertEqual(np.unique(new.rgb[inner]).tolist(), [GREY + COLOUR_STEP // 2])
        self.assertEqual(np.unique(new.back_rgb[inner]).tolist(), [GREY + COLOUR_STEP // 4])

    def test_a_material_that_draws_a_texture_keeps_its_light(self):
        data = ground(COLOUR_STEP)
        with mock.patch("r3d.lod.colour_steps._textured",
                        side_effect=lambda points, tris, *_: np.ones(len(tris), dtype=bool)):
            self.assertEqual(welded_fit(data, None, None), data)

    def test_a_fit_with_a_colour_per_triangle_is_refused(self):
        points, _, tris = fan([[GREY] * 3])
        mesh = build_lit_mesh(points.astype(float), None, tris, np.zeros(1, int), position_scale=SCALE,
                              face_rgb=np.full((1, 3), GREY))
        with self.assertRaisesRegex(SettingsError, "flat"):
            welded_fit(mesh_bundle.encode(bundle_entries("m", mesh), []), None, None)


class WeldStageTests(unittest.TestCase):
    def test_a_scene_names_the_renderers_that_weld(self):
        with tempfile.TemporaryDirectory() as folder:
            scene = pathlib.Path(folder) / "hall.scene.toml"
            self.assertFalse(welds(scene, "a"))
            scene.with_name("hall.weld.toml").write_text('objects = ["a"]\n')
            self.assertEqual([welds(scene, name) for name in "ab"], [True, False])
            scene.with_name("hall.weld.toml").write_text('object = "a"\n')
            with self.assertRaises(SettingsError):
                welds(scene, "a")

    def test_only_the_levels_key_reads_the_weld_and_only_where_it_is_on(self):
        job, scene = fitted_job()

        def keys(weld, code="weld"):
            made = bake.stage_keys(job, scene, {**TOOL_KEYS, "weld": code}, AnyStart("1" * 64), weld=weld)
            return made["levels"], {name: key for name, key in made.items() if name not in ("levels", "weld")}

        (off, others), (on, same) = keys(False), keys(True)
        self.assertEqual(others, same)
        self.assertEqual(off, keys(False, "changed")[0])
        self.assertEqual(len({off, on, keys(True, "changed")[0]}), 3)

    def test_the_weld_is_in_no_other_stage(self):
        for stage in set(bake.STAGES) - {"weld"}:
            names = {path.name for path in bake.stage_files(stage)}
            self.assertFalse(names & {"colour_steps.py", "weld_settings.py"}, stage)

    def test_a_levels_bake_starts_from_the_welded_fit_where_it_is_on(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "in"
            path.write_bytes(b"fit")
            job, scene = fitted_job()
            for weld, expected in ((False, b"fit"), (True, b"welded fit")):
                item = mock.Mock(kind="levels", output="m.levels.bundle", job=job, scene=scene,
                                 stages={"textures": None, "weld": weld})
                given = []
                with mock.patch.object(produce, "input_file", return_value=path), \
                        mock.patch.object(produce, "check_environment"), \
                        mock.patch.object(produce, "record"), \
                        mock.patch("r3d.lod.colour_steps.welded_fit", side_effect=lambda fit, *_: b"welded " + fit), \
                        mock.patch("r3d.lod.levels_stage.levels", side_effect=lambda fit, *_, **__: given.append(fit) or fit):
                    produce.produce(item, pathlib.Path(folder))
                self.assertEqual(given, [expected])


if __name__ == "__main__":
    unittest.main()
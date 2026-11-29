"""Checks geometry imports and the scene renderers that bake them."""

import contextlib
import hashlib
import io
import pathlib
import sys
import tempfile
import tomllib
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from r3d.import_settings import LIGHT_MODE_BAKED, LIGHT_FIELDS, SettingsError, albedo_jobs, load_import_settings, load_scene
from r3d import build_pack
from anim_probe import build_sampler_once, write_camera_clip  # noqa: E402

try:
    import numpy as np
    from tests.soup import sun
    from tests import soup

    from r3d import mesh_import, mesh_source, ray_query
    from r3d.light import LIGHTS, encode_srgb8, light, to_srgb8
    from r3d.lit_mesh import read_lit_mesh
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402


def setUpModule():
    # Every fit key samples its camera clip.
    build_sampler_once()


ROOT = pathlib.Path(__file__).resolve().parents[3]
SOURCE = '[source]\npath = "m.obj"\ncredit = "c"\n'
OUTPUT = '[output]\nname = "mesh"\n'
# The geometry a skinned renderer's import needs: skinning has no weights for coarser levels.
NO_LEVELS = '[geometry]\nlod = false\n'
AMBIENT = '[ambient]\ncolor = [1.0, 1.0, 1.0]\nintensity = 0.1\n'
TONEMAP = 'tonemap_white = 0.3\n'
SIMPLIFY = '[geometry]\nsimplify = { dense_edge = 1.0, props = [], props_share = 0.3, seal_seams = true, colour_deviation = 1.0 }\n'
VARIANT = '[[variants]]\nname = "mesh"\ntriangles = 10\n'
BAKE = '[bake]\nray_offset = 0.5\ncolour_merge_step = 6\n'
HEAD = TONEMAP + AMBIENT + BAKE
PLAIN_VARIANT = '[[variants]]\nname = "mesh"\n'
VARIANT_OUTPUT = '[output]\n'
FLAT_FIT = ('fit = { budget = 8, train_every_ms = 1000, held_out_every_ms = 5000, coverage_every_ms = 100, steps = 20, '
            'batch = 4, laplacian = 10.0, normal_weight = 1.0 }\n')
FIT = ('[objects.mesh_renderer.fit.prune]\nbudget = 8\ncoverage_every_ms = 100\n'
       '[objects.mesh_renderer.fit.poses]\nsize = [184, 224]\nsamples = 2\ndenoise = false\ntrain_every_ms = 1000\n'
       'held_out_every_ms = 5000\n'
       '[objects.mesh_renderer.fit.optimise]\nsteps = 20\nbatch = 4\nlaplacian = 10.0\nnormal_weight = 1.0\nsurface_weight = 10.0\nsurface_margin = 0.25\n'
       '')
INDIRECT = 'indirect = { bounces = 2, rays = 8 }\n'
THIN = '[geometry]\nthin = { material = "m", keep = 0.5 }\n'
REGION = 'visibility = { source = "camera_region", rounds = 2 }\n'
PATH = 'visibility = { source = "camera_path", every_ms = 100, size = [8, 6], margin = 2 }\n'
CUBE = ("v 0 0 0\nv 8 0 0\nv 8 8 0\nv 0 8 0\nv 0 0 8\nv 8 0 8\nv 8 8 8\nv 0 8 8\nusemtl m\n"
        "f 1 4 3 2\nf 5 6 7 8\nf 1 2 6 5\nf 2 3 7 6\nf 3 4 8 7\nf 4 1 5 8\n")


def scaled_cube(size):
    """CUBE with its 8-unit side made `size`."""
    vertices, faces = CUBE.split("usemtl")
    lines = [" ".join(["v"] + [str(float(c) * size / 8) for c in line.split()[1:]]) for line in vertices.splitlines()]
    return "\n".join(lines) + "\nusemtl" + faces


def write_import(directory, name="mesh.import.toml", source=SOURCE, output=OUTPUT, body=""):
    path = pathlib.Path(directory) / name
    path.write_text(source + output + body)
    if source == SOURCE:
        for name, content in (("m.obj", CUBE), ("m.mtl", "newmtl m\nKd 1 1 1\n")):
            asset = path.parent / name
            if not asset.exists():
                asset.write_text(content)
    return path


def write_scene(directory, objects, head="", name="scene.scene.toml"):
    """The scene file; beside it fly.anim.toml, the clip camera(path=True) names."""
    path = pathlib.Path(directory) / name
    path.write_text(head + objects)
    if not (path.parent / "fly.anim.toml").exists():
        write_camera_clip(path.parent)
    return path


def renderer(mesh="mesh.import.toml", extra="", transform="", name=None):
    name = name or mesh.split(".")[0]
    return f'[[objects]]\nname = "{name}"\n{transform}[objects.mesh_renderer]\nmesh = "{mesh}"\n{extra}'


def sun_object(rotation="[0.0, 0.0, 0.0]", *, mode=None):
    return (f'[[objects]]\nname = "sun"\nrotation = {rotation}\n[objects.light]\ntype = "directional"\n'
            + (f'mode = "{mode}"\n' if mode is not None else '')
            + 'color = [1.0, 1.0, 1.0]\nintensity = 1.0\n')


def lamp_object(kind, rotation="[0.0, 0.0, 0.0]"):
    """A baked point or spot light at [1, 2, 3] with a range of 4; a spot's cone is 20 to 30 degrees."""
    cone = 'inner_angle = 20.0\nouter_angle = 30.0\n' if kind == "spot" else ''
    return (f'[[objects]]\nname = "{kind}"\nposition = [1.0, 2.0, 3.0]\nrotation = {rotation}\n[objects.light]\n'
            f'type = "{kind}"\nmode = "baked"\ncolor = [1.0, 0.5, 0.25]\nintensity = 2.0\nrange = 4.0\n' + cone)


def camera(path=False, region=True, name="camera", clip="fly.anim.toml"):
    """A camera object named `name`; with `path`, flying the clip `clip` (a .anim.toml beside the scene)."""
    track = f'path = {{ animation = "{clip}", node = "camera" }}\n' if path else ''
    bounds = 'region = { min = [0.0, 0.0, 0.0], max = [1.0, 1.0, 1.0] }\n' if region else ''
    return (f'[[objects]]\nname = "{name}"\n[objects.camera]\nhalf_fov_short_tan = 0.6\nnear_z = 1.0\n'
            + bounds + track)


def tree_scenes():
    return sorted(path for path in (ROOT / "launcher").rglob("*.scene.toml") if not {"build", "results"} & set(path.parts))


def fit_key(job, scene):
    """A fit's bake key (bake/bake.py) with fixed tool digests: what its recipe alone decides. Its reference set's
    bytes stand in as a digest of the reference key, as other inputs render other bytes."""
    from bake import bake

    tools = {stage: stage for stage in bake.STAGES}
    keys = bake.stage_keys(job, scene, tools)
    reference = hashlib.sha256(keys["reference"].encode()).hexdigest()
    return bake.stage_keys(job, scene, tools, {keys["start"]: "5" * 64, keys["reference"]: reference})["fit"]


class ImportTests(unittest.TestCase):
    def rejects(self, pattern, body):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, pattern):
                output = '[output]\n' if "[[variants]]" in body else OUTPUT
                load_import_settings(write_import(directory, output=output, body=body))

    def test_an_import_contains_geometry_only(self):
        body = ('[process]\nseed = 3\n[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'
                'thin = { material = "m", keep = 0.5 }\n' + SIMPLIFY.removeprefix("[geometry]\n") + VARIANT)
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory, output='[output]\n', body=body))
        self.assertEqual((settings.seed, settings.alpha_keep, settings.thin.keep, settings.variants[0].triangles), (3, 0.5, 0.5, 10))
        self.assertFalse(hasattr(settings, "light"))

    def test_cards_defaults_and_absent_key(self):
        from r3d.cards import CARD_EPSILON, CARD_AREA_COST
        with tempfile.TemporaryDirectory() as directory:
            plain = load_import_settings(write_import(directory))
            settings = load_import_settings(write_import(directory, body=
                '[process]\nseed = 3\n[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'))
        self.assertIsNone(plain.cards)
        self.assertEqual(vars(settings.cards), dict(never=[], always=[],
                         epsilon=CARD_EPSILON, area_cost=CARD_AREA_COST))
        self.assertEqual(settings.seed, 3)

    def test_cards_overlapping_overrides_are_an_error(self):
        self.rejects("both never and always", '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'
                     'cards = { never = ["m"], always = ["m"] }\n')

    def test_cards_reject_invalid_settings(self):
        prefix = '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n'
        cases = (
            ('cards = { choice = "path" }', "geometry.cards.choice"),
            ('cards = { path = "fly.anim.toml" }', "geometry.cards.path"),
            ('cards = { choice = "other" }', "geometry.cards.choice"),
            ('cards = { epsilon = 0 }', "geometry.cards.epsilon"),
            ('cards = { area_cost = -1 }', "geometry.cards.area_cost"),
            ('cards = { typo = 1 }', "geometry.cards.typo"),
        )
        for body, message in cases:
            with self.subTest(body=body):
                self.rejects(message, prefix + body + '\n')
        self.rejects("cards needs geometry.alpha_mask", '[geometry]\ncards = {}\n')

    def test_old_scene_owned_keys_name_each_new_home(self):
        cases = (
            ('[visibility]\nrounds = 2\n', r"\[visibility\] moved to objects\.mesh_renderer\.visibility"),
            ('[lighting]\nlight = { ray_offset = 0.5, colour_merge_step = 6 }\n', r"\[lighting\] moved to scene \[bake\]"),
            (VARIANT + 'shading = "smooth"\n', r"variants\[0\]\.shading moved to objects\.mesh_renderer\.shading"),
            (VARIANT + 'visibility = { rounds = 2 }\n', r"variants\[0\]\.visibility moved to objects\.mesh_renderer\.visibility"),
            (VARIANT + 'indirect = false\n', r"variants\[0\]\.indirect moved to objects\.mesh_renderer\.indirect"),
        )
        for body, message in cases:
            with self.subTest(body=body):
                self.rejects(message, body)

    def test_a_copy_budget_names_a_variant(self):
        rule = '[[objects.meshes]]\nmatch = { material = "m" }\ntriangles = 4\nvariants = { other = 2 }\n'
        self.rejects(r"objects\.meshes\[0\]\.variants\.other names no variant", SIMPLIFY + rule + VARIANT)

    def test_probes_read_closed_and_need_a_fitted_import(self):
        geometry = SIMPLIFY.removeprefix("[geometry]\n")
        with tempfile.TemporaryDirectory() as directory:
            body = ('[geometry]\nprobes = { face = 64 }\n'
                    + geometry + VARIANT)
            settings = load_import_settings(write_import(directory, output='[output]\n', body=body))
            self.assertEqual(vars(settings.fit.probes), {"spacing": None, "face": 64})
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory, output='[output]\n', body=SIMPLIFY + VARIANT))
            self.assertEqual(vars(settings.fit), {"probes": None})
        for pattern, shaping in (("geometry.probes.spacing must be positive", "probes = { spacing = 0.0 }"),
                                 ("geometry.probes.typo", "probes = { typo = 1 }")):
            with self.subTest(shaping=shaping):
                self.rejects(pattern, f"[geometry]\n{shaping}\n" + geometry + VARIANT)
        self.rejects("needs geometry.simplify", '[geometry]\nprobes = { spacing = 2.0 }\n')

    def test_morph_targets_are_off_unless_asked_and_need_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            plain = load_import_settings(write_import(directory))
            asked = load_import_settings(write_import(directory, body='[geometry]\nmorph = true\n'))
        self.assertEqual((plain.morph, asked.morph), (False, True))
        self.rejects("geometry.morph needs geometry.lod", '[geometry]\nlod = false\nmorph = true\n')

    def test_a_seed_requires_the_geometry_step_that_draws_it(self):
        self.rejects("process.seed needs geometry.thin", '[process]\nseed = 3\n')

    def test_variant_budget_and_optional_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory, output='[output]\n', body=SIMPLIFY + VARIANT))
        self.assertEqual(vars(settings.variants[0]), {"name": "mesh", "triangles": 10, "ceiling": None,
                                                       "objects_scale": 1.0, "split_reserve": 0})

    def test_a_probe_variant_accepts_a_split_reserve_below_its_triangles(self):
        body = SIMPLIFY + 'probes = { face = 64 }\n' + VARIANT
        for reserve in (0, 9):
            with self.subTest(reserve=reserve), tempfile.TemporaryDirectory() as directory:
                path = write_import(directory, output='[output]\n', body=body + f"split_reserve = {reserve}\n")
                self.assertEqual(load_import_settings(path).variants[0].split_reserve, reserve)

    def test_a_variant_accepts_a_split_reserve_without_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            body = SIMPLIFY + VARIANT + "split_reserve = 3\n"
            settings = load_import_settings(write_import(directory, output='[output]\n', body=body))
        self.assertEqual(settings.variants[0].split_reserve, 3)

    def test_a_probe_variant_refuses_an_invalid_split_reserve(self):
        body = SIMPLIFY + 'probes = { face = 64 }\n' + VARIANT
        for reserve, error in (("-1", "must be nonnegative"), ("10", "must be smaller than triangles"),
                               ("11", "must be smaller than triangles"), ("1.5", "must be an integer"),
                               ("true", "must be an integer")):
            with self.subTest(reserve=reserve):
                self.rejects(f"split_reserve {error}", body + f"split_reserve = {reserve}\n")

    def test_basic_settings_turn_no_step_on(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory))
        self.assertEqual([variant.name for variant in settings.variants], ["mesh"])
        self.assertEqual((settings.alpha_keep, settings.thin, settings.simplify), (None,) * 3)

    def test_a_present_step_table_turns_the_step_on(self):
        body = '[process]\nseed = 2\n[geometry]\nalpha_mask = { keep_alpha = 0.5 }\nthin = { material = "m", keep = 0.5 }\n'
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory, body=body))
        self.assertEqual((settings.alpha_keep, settings.thin.keep, settings.seed), (0.5, 0.5, 2))

    def test_the_output_directory_is_type_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "output.directory"):
                load_import_settings(write_import(directory, output='[output]\ndirectory = 3\nname = "mesh"\n'))

    def test_the_committed_settings_and_scenes_load(self):
        scenes = tree_scenes()
        self.assertTrue(scenes)
        for path in scenes:
            self.assertTrue(load_scene(path).renderers, path.name)

    def test_an_unknown_key_is_rejected_in_a_group(self):
        self.rejects("process.typo", "[process.typo]\nx = 1\n")
        self.rejects("geometry.typo", "[geometry]\ntypo = 1\n")

    def test_an_unknown_skin_key_is_rejected(self):
        self.rejects(r"skin.*typo", '[skin]\nlighting = "direct"\ntypo = 1\n')

    def test_an_unknown_key_is_rejected_in_each_nested_group(self):
        self.rejects("geometry.alpha_mask.typo", "[geometry]\nalpha_mask = { keep_alpha = 0.5, typo = 1 }\n")
        self.rejects("geometry.thin.typo", '[geometry]\nthin = { material = "m", keep = 0.5, typo = 1 }\n')
        self.rejects("geometry.simplify.typo", SIMPLIFY.replace(" }", ", typo = 1 }") + VARIANT)

    def test_a_source_without_a_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "source.path"):
                load_import_settings(write_import(directory, source=SOURCE.replace('path = "m.obj"\n', "")))

    def test_an_unknown_key_is_rejected_in_a_table(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "typo"):
                load_import_settings(write_import(directory, source=SOURCE + "typo = 1\n"))

    def test_a_flag_and_a_count_are_type_checked(self):
        self.rejects("true or false", SIMPLIFY.replace("seal_seams = true", 'seal_seams = "no"') + VARIANT)
        self.rejects("must be an integer", SIMPLIFY + VARIANT.replace("= 10", "= 1.5"))

    def test_simplify_needs_a_positive_colour_deviation(self):
        self.rejects("colour_deviation is required", SIMPLIFY.replace(", colour_deviation = 1.0", "") + VARIANT)
        for value in ("0", "-1.0"):
            self.rejects("must be above 0", SIMPLIFY.replace("colour_deviation = 1.0", f"colour_deviation = {value}") + VARIANT)
        with tempfile.TemporaryDirectory() as directory:
            body = SIMPLIFY.replace("colour_deviation = 1.0", "colour_deviation = 0.01") + VARIANT
            settings = load_import_settings(write_import(directory, output='[output]\n', body=body))
        self.assertEqual(settings.simplify.colour_deviation, 0.01)

    def test_simplify_needs_a_budget_per_variant_and_a_budget_needs_simplify(self):
        self.rejects("needs variants", SIMPLIFY)
        self.rejects("triangles is required", SIMPLIFY + PLAIN_VARIANT)
        self.rejects("needs geometry.simplify", VARIANT)

    def test_the_legacy_process_layout_names_each_options_new_home(self):
        self.rejects(r"\[process.light\] moved to scene \[bake\]", "[process.light]\nray_offset = 0.5\n")
        self.rejects(r"\[process.visibility\] moved to objects\.mesh_renderer\.visibility", "[process.visibility]\nrounds = 2\n")

    def test_the_tools_name_no_scene(self):
        banned = set()
        files = build_pack.input_files([build_pack.DEFAULT_SEARCH, build_pack.DEMO])
        for path in (file for file in files if file.name.endswith(build_pack.IMPORT)):
            values = tomllib.loads(path.read_text())
            banned.update(variant["name"].lower() for variant in values.get("variants", []))
            if "name" in values["output"]:
                banned.add(values["output"]["name"].lower())
        banned.update(path.name.removesuffix(".scene.toml").lower()
                      for path in files if path.name.endswith(build_pack.SCENE))
        self.assertTrue(banned)
        for path in sorted((ROOT / "launcher/tools/r3d").rglob("*")):
            if path.suffix in (".py", ".md", ".txt") and ".cache" not in path.parts:
                content = path.read_text().lower()
                for name in banned:
                    self.assertNotIn(name, content, path.name)


class SceneTests(unittest.TestCase):
    def rejects(self, pattern, setup, objects, head=""):
        with tempfile.TemporaryDirectory() as directory:
            setup(directory)
            path = write_scene(directory, objects, head)
            with self.assertRaisesRegex(SettingsError, pattern):
                load_scene(path)

    def two_imports(self, directory):
        write_import(directory, "a.import.toml", output='[output]\nname = "a"\n')
        write_import(directory, "b.import.toml", output='[output]\nname = "b"\n')

    def plain_import(self, directory):
        write_import(directory)

    def lit(self, extra="", head=HEAD, body="", output=OUTPUT, objects=""):
        """Rejects/loads one baked renderer of a mesh import with `body`, lit by one sun."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        write_import(directory.name, output=output, body=body)
        return write_scene(directory.name, renderer(extra="bake = true\n" + extra) + sun_object() + objects, head)

    def lit_rejects(self, pattern, extra="", **kwargs):
        with self.assertRaisesRegex(SettingsError, pattern):
            load_scene(self.lit(extra, **kwargs))

    def test_a_scene_with_two_mesh_renderers_validates(self):
        with tempfile.TemporaryDirectory() as directory:
            self.two_imports(directory)
            scene = load_scene(write_scene(directory, renderer("a.import.toml")
                                           + renderer("b.import.toml", transform="position = [1.0, 2.0, 3.0]\nscale = [2.0, 2.0, 2.0]\n")))
        self.assertEqual([item.renderer.variant.name for item in scene.renderers], ["a", "b"])
        self.assertEqual(scene.objects[0].position, [0.0, 0.0, 0.0])
        self.assertEqual(scene.objects[1].position, [1.0, 2.0, 3.0])
        self.assertEqual(scene.objects[1].scale, [2.0, 2.0, 2.0])

    def test_an_object_has_exactly_one_component(self):
        self.rejects("exactly one component", self.two_imports, '[[objects]]\nname = "empty"\n' + renderer("a.import.toml"))
        both = renderer("a.import.toml") + '[objects.camera]\nhalf_fov_short_tan = 0.6\nnear_z = 1.0\n'
        self.rejects("exactly one component", self.two_imports, both)

    def test_a_renderer_naming_a_missing_import_file_is_rejected(self):
        self.rejects("not a file", self.two_imports, renderer("a.import.toml") + renderer("gone.import.toml"))

    def test_a_scene_without_renderers_or_with_an_unknown_key_is_rejected(self):
        self.rejects("objects", self.two_imports, "", TONEMAP)
        self.rejects("mesh_renderer", self.two_imports, camera(region=False))
        self.rejects("typo", self.two_imports, renderer("a.import.toml"), "typo = 1\n")

    def test_an_object_names_its_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            self.two_imports(directory)
            scene = load_scene(write_scene(directory, renderer("a.import.toml")
                                           + renderer("b.import.toml", transform='parent = "a"\n')))
        self.assertEqual([obj.parent for obj in scene.objects], [None, "a"])
        self.rejects("parent", self.two_imports, renderer("a.import.toml", transform="parent = 3\n"))

    def test_object_names_are_unique(self):
        self.rejects("names must be unique", self.two_imports, renderer("a.import.toml") + renderer("b.import.toml", name="a"))

    def test_a_variant_is_chosen_from_the_import_that_has_them(self):
        def setup(directory):
            write_import(directory, output=VARIANT_OUTPUT, body=PLAIN_VARIANT)

        self.rejects("variant is required", setup, renderer())
        self.rejects("not in", setup, renderer(extra='variant = "other"\n'))
        self.rejects("has no variants", self.two_imports, renderer("a.import.toml", 'variant = "a"\n'))

    def test_a_baked_renderer_needs_what_it_reads_from_the_scene(self):
        self.lit_rejects("tonemap_white is required", head=AMBIENT + BAKE)
        self.lit_rejects("camera region is required", REGION, objects=camera(region=False))

    def test_scene_settings_no_placed_mesh_reads_are_rejected(self):
        self.rejects("lights is read by no placed mesh", self.two_imports, renderer("a.import.toml"), AMBIENT)
        self.rejects("lights is read by no placed mesh", self.two_imports, renderer("a.import.toml") + sun_object())
        self.rejects("tonemap_white is read by no placed mesh", self.two_imports, renderer("a.import.toml"), TONEMAP)
        self.rejects("camera region is read by no placed mesh", self.two_imports, renderer("a.import.toml") + camera())

    def test_a_double_sided_material_reads_the_camera_region(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory, body='[materials]\ndouble_sided = ["m"]\n')
            self.assertIsNotNone(load_scene(write_scene(directory, renderer() + camera())).region)
            self.assertIsNone(load_scene(write_scene(directory, renderer() + camera(region=False))).region)
        self.rejects("camera region is read by no placed mesh", self.plain_import, renderer() + camera())

    def test_visibility_reads_its_source(self):
        scene = load_scene(self.lit(REGION + PATH.replace("visibility = ", "#"), objects=camera()))
        region = scene.renderers[0].renderer.visibility
        self.assertEqual((region.source, region.rounds), ("camera_region", 2))
        scene = load_scene(self.lit(PATH, head=HEAD, objects=camera(path=True, region=False)))
        path = scene.renderers[0].renderer.visibility
        self.assertEqual((path.source, path.every_ms, path.size, path.samples, path.margin), ("camera_path", 100, (8, 6), 3, 2))
        self.lit_rejects("visibility.source", 'visibility = { source = "navmesh", rounds = 2 }\n')
        self.lit_rejects("visibility", 'visibility = { source = "camera_path", rounds = 2 }\n')
        self.lit_rejects("margin cannot be negative", PATH.replace("margin = 2", "margin = -1"))

    def test_path_visibility_size_names_the_key_for_invalid_pixels(self):
        for size in ("[0, 6]", "[8, -1]", "[true, 6]", "[8.0, 6]", "[8]", '"8,6"'):
            with self.subTest(size=size):
                self.lit_rejects(r"visibility.size", PATH.replace("[8, 6]", size))

    def test_path_visibility_needs_the_camera_path_not_its_region(self):
        self.lit_rejects("camera path is required", PATH, objects=camera(region=False))
        self.lit_rejects("camera region is read by no placed mesh", PATH, objects=camera(path=True))

    def test_seal_views_is_an_unknown_renderer_setting(self):
        self.lit_rejects(r"mesh_renderer\.seal_views is not a known setting", REGION + 'seal_views = { every_ms = 33, size = [8, 6] }\n')

    def test_each_renderer_of_one_import_has_its_own_visibility(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            scene = load_scene(write_scene(
                directory, renderer(extra="bake = true\n" + REGION) + renderer(extra="bake = true\n", name="other")
                + sun_object() + camera(), HEAD))
        self.assertEqual([item.renderer.visibility is not None for item in scene.renderers], [True, False])

    def test_a_fit_needs_a_camera_path_even_with_region_visibility(self):
        for objects in (camera(), camera(region=False), ""):
            with self.subTest(objects=objects):
                self.lit_rejects(r"mesh.*fit.*camera path", 'variant = "mesh"\n' + REGION + FIT, head=HEAD,
                                 body=SIMPLIFY + VARIANT, output=VARIANT_OUTPUT, objects=objects)

    def test_probe_fit_uses_only_the_variant_budget(self):
        options = dict(body=SIMPLIFY + 'probes = { face = 64 }\n' + VARIANT, head=HEAD,
                       output=VARIANT_OUTPUT, objects=camera(path=True, region=False))
        extra = 'variant = "mesh"\n' + FIT
        with self.subTest(budget="explicit"):
            self.lit_rejects(r"fit.prune.budget.*geometry.probes", extra.replace("budget = 8", "budget = 10"), **options)
        with self.subTest(budget="absent"):
            scene = load_scene(self.lit(extra.replace("budget = 8\n", ""), **options))
            self.assertIsNone(scene.renderers[0].renderer.fit.budget)

    def test_a_fit_recipe_needs_its_reference_samples_and_denoise_and_the_bake_table_refuses_them(self):
        options = dict(body=SIMPLIFY + VARIANT, output=VARIANT_OUTPUT, objects=camera(path=True, region=False),
                       head=HEAD)
        fitted = 'variant = "mesh"\n' + FIT
        fit = load_scene(self.lit(fitted, **options)).renderers[0].renderer.fit
        self.assertEqual((fit.samples, fit.denoise), (2, False))
        for line in ("samples = 2\n", "denoise = false\n"):
            with self.subTest(missing=line):
                self.lit_rejects(r"fit.poses", fitted.replace(line, ""), **options)
                self.lit_rejects(r"scene.bake", fitted, **{**options, "head": HEAD + line})
        for bad, pattern in (("samples = 0", "samples must be at least 1"), ("denoise = 1", "denoise must be true")):
            with self.subTest(bad=bad):
                line = "samples = 2" if "samples" in bad else "denoise = false"
                self.lit_rejects(pattern, fitted.replace(line, bad), **options)

    def test_a_fit_recipe_reads_and_needs_a_bake_and_room_to_prune(self):
        extra = 'variant = "mesh"\n' + FIT
        scene = load_scene(self.lit(extra, head=HEAD, body=SIMPLIFY + VARIANT, output=VARIANT_OUTPUT,
                                         objects=camera(path=True, region=False)))
        self.lit_rejects(r"fit.prune.budget.*required", extra.replace("budget = 8\n", ""), head=HEAD,
                         body=SIMPLIFY + VARIANT, output=VARIANT_OUTPUT, objects=camera(path=True, region=False))
        fit = scene.renderers[0].renderer.fit
        self.assertEqual((fit.budget, fit.normal_weight), (8, 1.0))
        self.assertEqual(fit.size, (184, 224))
        options = {"body": SIMPLIFY + VARIANT, "output": VARIANT_OUTPUT, "head": HEAD}
        self.lit_rejects(r"fit.poses.size", extra.replace("size = [184, 224]\n", ""), **options)
        for size in ("[0, 224]", "[184, -1]", "[true, 224]", "[184.0, 224]", "[184]", '"184,224"'):
            with self.subTest(size=size):
                self.lit_rejects(r"fit.poses.size", extra.replace("[184, 224]", size), **options)
        self.lit_rejects("fit.hashes is gone", extra + "[objects.mesh_renderer.fit.hashes]\nsha256 = \"ab\"\n",
                         head=HEAD, body=SIMPLIFY + VARIANT, output=VARIANT_OUTPUT)
        options = {"body": SIMPLIFY + VARIANT, "output": VARIANT_OUTPUT, "head": HEAD}
        self.lit_rejects("cannot exceed", extra.replace("budget = 8", "budget = 11"), **options)
        self.lit_rejects("fit", extra.replace("steps = 20\n", ""), **options)
        self.lit_rejects("fit.prune.typo", extra.replace("budget = 8", "budget = 8\ntypo = 1"), **options)
        self.lit_rejects(r"fit\.budget moved to .*fit\.prune\.budget", 'variant = "mesh"\n' + FLAT_FIT, **options)
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
            with self.assertRaisesRegex(SettingsError, "bake = true is required"):
                load_scene(write_scene(directory, renderer(extra=extra)))

    def test_indirect_light_needs_complete_nonnegative_settings(self):
        base = "colour_merge_step = 6"
        for pattern, bounced in (("bake.indirect.bounces", "{ bounces = -1, rays = 8 }"),
                                 ("bake.indirect.bounces", "{ bounces = 0, rays = 8 }"),
                                 ("bake.indirect.rays", "{ bounces = 1, rays = 0 }"),
                                 ("bake.indirect.rays is required", "{ bounces = 1 }")):
            with self.subTest(pattern=pattern):
                self.lit_rejects(pattern, head=TONEMAP + AMBIENT + BAKE + f"indirect = {bounced}\n")
        scene = load_scene(self.lit(head=HEAD + INDIRECT))
        self.assertEqual((scene.bake.indirect.bounces, scene.bake.indirect.rays), (2, 8))
        self.assertTrue(base in BAKE)

    def test_local_occlusion_is_off_unless_asked_for_and_validated_strictly(self):
        self.assertIsNone(load_scene(self.lit(head=HEAD)).bake.ao)
        scene = load_scene(self.lit(head=HEAD + "ao = { distance = 40.0, rays = 16 }\n"))
        self.assertEqual(vars(scene.bake.ao), {"distance": 40.0, "rays": 16, "strength": 1.0, "indirect": False})
        self.assertEqual(vars(scene.renderers[0].bake.ao), vars(scene.bake.ao))
        for pattern, table in (("ao.distance must be positive", "{ distance = 0.0, rays = 16 }"),
                               ("ao.rays", "{ distance = 4.0, rays = 0 }"),
                               ("ao.strength must be between", "{ distance = 4.0, rays = 8, strength = 1.5 }"),
                               ("ao.rays is required", "{ distance = 4.0 }"),
                               ("ao.depth", "{ distance = 4.0, rays = 8, depth = 1 }")):
            with self.subTest(pattern=pattern):
                self.lit_rejects(pattern, head=HEAD + f"ao = {table}\n")

    def test_local_occlusion_needs_something_to_scale(self):
        head = TONEMAP + BAKE + "ao = { distance = 4.0, rays = 8 }\n"
        self.lit_rejects("has neither", head=head)
        self.assertTrue(load_scene(self.lit(head=head.replace("ao = {", "ao = { indirect = true,") + INDIRECT)).bake.ao.indirect)
        for dead in (head.replace("ao = {", "ao = { indirect = true,"), HEAD + "ao = { indirect = true, distance = 4.0, rays = 8 }\n"):
            self.lit_rejects("read by no placed mesh|has neither", head=dead)
        self.lit_rejects("read by no placed mesh", "indirect = false\n",
                         head=HEAD + INDIRECT + "ao = { indirect = true, distance = 4.0, rays = 8 }\n")

    def test_a_renderer_can_leave_the_indirect_light_out(self):
        head = HEAD + INDIRECT
        self.lit_rejects("indirect can only be false", "indirect = true\n", head=head)
        self.lit_rejects("needs scene.bake.indirect", "indirect = false\n")
        scene = load_scene(self.lit("indirect = false\n", head=head))
        self.assertFalse(scene.renderers[0].renderer.indirect)
        self.assertEqual(scene.bake.indirect.bounces, 2)

    def test_shading_defaults_to_smooth_and_flat_keeps_its_samples(self):
        flat = "shading = { flat = { fixed = 4 } }\n"
        smooth = load_scene(self.lit()).renderers[0].renderer
        explicit = load_scene(self.lit('shading = "smooth"\n')).renderers[0].renderer
        shaded = load_scene(self.lit(flat)).renderers[0].renderer
        self.assertIsNone(smooth.face_samples)
        self.assertIsNone(explicit.face_samples)
        self.assertEqual(shaded.face_samples, (4, 1, 4, None))

    def test_auto_samples_with_a_minimum_over_its_maximum_are_rejected(self):
        shading = 'shading = { flat = { auto = { min = 3, max = 2, area = "median" } } }\n'
        self.lit_rejects("min", shading)

    def test_the_indirect_look_defaults_to_physical_and_is_validated_strictly(self):
        bounced = HEAD + INDIRECT
        tuned_table = "[indirect]\nintensity = 2.5\nalbedo_boost = 1.5\n"
        plain = load_scene(self.lit(head=bounced))
        tuned = load_scene(self.lit(head=bounced + tuned_table))
        self.assertEqual((plain.indirect.intensity, plain.indirect.albedo_boost), (1.0, 1.0))
        self.assertEqual((tuned.indirect.intensity, tuned.indirect.albedo_boost), (2.5, 1.5))
        for pattern, table in (("scene.indirect.intensity must not be negative", "intensity = -1\n"),
                               ("scene.indirect.albedo_boost must be positive", "albedo_boost = 0\n"),
                               ("scene.indirect.intensity must be a number", 'intensity = "2"\n'),
                               ("scene.indirect.gain is not a known setting", "gain = 2\n")):
            self.lit_rejects(pattern, head=bounced + "[indirect]\n" + table)
        self.lit_rejects("indirect settings is read by no placed mesh", head=HEAD + tuned_table)

    def test_a_baked_mesh_is_baked_where_it_sits(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        write_import(directory.name)
        placed = renderer(extra="bake = true\n", transform="position = [1.0, 0.0, 0.0]\n") + sun_object()
        with self.assertRaisesRegex(SettingsError, "identity"):
            load_scene(write_scene(directory.name, placed, HEAD))
        self.two_imports(directory.name)
        load_scene(write_scene(directory.name, renderer("a.import.toml", transform="position = [1.0, 0.0, 0.0]\n")))

    def test_a_directional_lights_direction_comes_from_its_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            objects = renderer(extra="bake = true\n")
            overhead = load_scene(write_scene(directory, objects + sun_object(), HEAD)).lights[0]["direction"]
            turned = load_scene(write_scene(directory, objects + sun_object("[90.0, 90.0, 0.0]"), HEAD)).lights[0]["direction"]
        for got, want in ((overhead, [0.0, 1.0, 0.0]), (turned, [1.0, 0.0, 0.0])):
            self.assertTrue(all(abs(a - b) < 1e-12 for a, b in zip(got, want)), got)

    def test_the_lights_are_the_directional_objects_then_the_sky_then_the_ambient(self):
        sky = '[sky]\ncolor = [0.5, 0.5, 0.5]\nintensity = 1.0\nrays = 2\n'
        scene = load_scene(self.lit(head=HEAD + sky))
        self.assertEqual([item["type"] for item in scene.lights], ["directional", "sky", "ambient"])

    def test_the_first_camera_carries_the_bake_lens_and_region(self):
        scene = load_scene(self.lit(REGION, objects=camera()))
        self.assertEqual(scene.camera.component.near_z, 1.0)
        self.assertEqual(scene.region[1], [1.0, 1.0, 1.0])
        self.rejects("first camera", self.two_imports, renderer("a.import.toml") + camera(region=False)
                     + camera().replace('"camera"', '"other"'))
        self.rejects("half_fov_short_tan", self.two_imports, renderer("a.import.toml")
                     + '[[objects]]\nname = "c"\n[objects.camera]\nnear_z = 1.0\n')
        self.rejects("letters, digits and _", self.two_imports, renderer("a.import.toml")
                     + camera(path=True, region=False).replace('node = "camera"', 'node = "no-good"'))

    def test_an_unknown_key_is_rejected_in_a_light_and_in_the_sky(self):
        self.rejects("typo", self.two_imports, renderer("a.import.toml") + sun_object().replace("intensity = 1.0\n", "intensity = 1.0\ntypo = 1\n"))
        self.lit_rejects("typo", head=HEAD + "[sky]\ncolor = [1.0, 1.0, 1.0]\nintensity = 1.0\nrays = 1\ntypo = 1\n")

    def test_a_point_light_sits_at_its_object_and_a_spot_shines_down_its_rotation(self):
        lights = load_scene(self.lit(objects=lamp_object("point") + lamp_object("spot", "[90.0, 0.0, 0.0]"))).lights
        point, spot = lights[1], lights[2]
        self.assertEqual((point["type"], point["position"], point["range"]), ("point", [1.0, 2.0, 3.0], 4.0))
        self.assertEqual((spot["inner_angle"], spot["outer_angle"]), (20.0, 30.0))
        np.testing.assert_allclose(spot["axis"], [0.0, 0.0, -1.0], atol=1e-12)
        straight = load_scene(self.lit(objects=lamp_object("spot"))).lights[1]["axis"]
        np.testing.assert_allclose(straight, [0.0, -1.0, 0.0], atol=1e-12)

    def test_a_point_or_spot_light_outside_its_rules_is_rejected(self):
        for kind, change, pattern in (
                ("point", ('mode = "baked"\n', ''), "baked only"),
                ("spot", ('mode = "baked"\n', 'mode = "realtime"\n'), "baked only"),
                ("point", ("range = 4.0", "range = 0.0"), "range must be positive"),
                ("spot", ("inner_angle = 20.0", "inner_angle = 30.0"), "inner_angle < outer_angle"),
                ("spot", ("outer_angle = 30.0", "outer_angle = 91.0"), "outer_angle <= 90"),
                ("spot", ("outer_angle = 30.0\n", ""), "outer_angle is required"),
                ("point", ("range = 4.0\n", "range = 4.0\ninner_angle = 1.0\n"), "not a known setting"),
                ("point", ('name = "point"\n', 'name = "point"\nparent = "mesh"\n'), "no parent")):
            with self.subTest(kind=kind, pattern=pattern):
                self.lit_rejects(pattern, objects=lamp_object(kind).replace(*change))

    def test_point_and_spot_lights_need_a_baked_renderer(self):
        self.rejects("point and spot lights are read by no placed mesh", self.plain_import,
                     renderer() + lamp_object("point"), TONEMAP + AMBIENT)

    def test_sky_and_ambient_are_not_light_objects(self):
        sky = '[[objects]]\nname = "s"\n[objects.light]\ntype = "sky"\n'
        self.rejects("scene settings", self.two_imports, renderer("a.import.toml") + sky)

    def test_a_scale_must_be_positive(self):
        self.rejects("positive", self.two_imports, renderer("a.import.toml", transform="scale = [1.0, -1.0, 1.0]\n"))
        self.rejects("positive", self.two_imports, renderer("a.import.toml", transform="scale = [0.0, 1.0, 1.0]\n"))

    def test_two_objects_of_one_scene_cannot_share_a_name(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            with self.assertRaisesRegex(SettingsError, "names must be unique"):
                load_scene(write_scene(directory, renderer() + renderer(name="mesh")))

    def test_a_scene_run_is_stamped_by_what_it_places(self):
        extra = 'variant = "mesh"\n' + FIT
        fly = camera(path=True, region=False)

        def digest(head=HEAD, fit=extra, reach=1.0, simplify=SIMPLIFY):
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                write_camera_clip(root, reach=reach)
                write_import(root, output=VARIANT_OUTPUT, body=simplify + VARIANT)
                scene = load_scene(write_scene(root, renderer(extra="bake = true\n" + PATH + fit) + sun_object() + fly, head))
                job = scene.renderers[0]
                return fit_key(job, scene)

        first = digest()
        self.assertNotEqual(digest(fit=extra.replace("steps = 20", "steps = 21")), first)
        self.assertNotEqual(digest(head=HEAD.replace("ray_offset = 0.5", "ray_offset = 0.6")), first)
        self.assertNotEqual(digest(reach=2.0), first, "the camera clip's keys are the recipe")
        self.assertNotEqual(digest(simplify=SIMPLIFY.replace("dense_edge = 1.0", "dense_edge = 2.0")), first)
        self.assertNotEqual(digest(head=HEAD.replace("intensity = 0.1", "intensity = 0.2")), first, "the scene's lights are the recipe")
        self.assertNotEqual(digest(head=HEAD.replace("tonemap_white = 0.3", "tonemap_white = 0.4")), first)
        self.assertNotEqual(digest(head=HEAD + INDIRECT + "[indirect]\nintensity = 2.0\n"), digest(head=HEAD + INDIRECT))
        self.assertNotEqual(digest(head=HEAD + "ao = { distance = 4.0, rays = 8 }\n"), first, "occlusion is part of the recipe")

    def test_the_fit_key_drops_indirect_for_an_opted_out_renderer(self):
        def digest(bounces, opted_out=True):
            out = "indirect = false\n" if opted_out else ""
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
                head = HEAD + INDIRECT.replace("bounces = 2", f"bounces = {bounces}")
                scene = load_scene(write_scene(
                    root, renderer(extra='variant = "mesh"\nbake = true\n' + out + PATH + FIT) + sun_object()
                    + camera(path=True, region=False), head))
                job = scene.renderers[0]
                return fit_key(job, scene)

        self.assertEqual(digest(2), digest(3))
        self.assertNotEqual(digest(2, opted_out=False), digest(3, opted_out=False))

    def test_a_scene_renderer_owns_its_bake_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory, output='[output]\n', body=SIMPLIFY + VARIANT)
            scene = load_scene(write_scene(
                directory, renderer(extra='variant = "mesh"\nbake = true\nshading = "smooth"\n'
                                           'visibility = { source = "camera_path", every_ms = 100, size = [8, 6] }\n')
                + sun_object() + camera(path=True, region=False), TONEMAP + AMBIENT + BAKE))
        job = scene.renderers[0]
        self.assertEqual((scene.bake.ray_offset, job.renderer.visibility.source, job.asset_name),
                         (0.5, "camera_path", "scene.mesh"))

    def test_a_renderer_without_bake_is_albedo_only(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            scene = load_scene(write_scene(directory, renderer()))
        self.assertFalse(scene.renderers[0].renderer.bake)
        self.assertFalse(hasattr(scene.renderers[0].settings, "light"))

    def test_two_scenes_baking_one_import_have_separate_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            head = TONEMAP + AMBIENT + BAKE
            objects = renderer(extra='bake = true\n') + sun_object()
            first = load_scene(write_scene(directory, objects, head, "first.scene.toml"))
            second = load_scene(write_scene(directory, objects, head, "second.scene.toml"))
        self.assertEqual((first.renderers[0].asset_name, second.renderers[0].asset_name), ("first.mesh", "second.mesh"))
        self.assertNotEqual(first.renderers[0].asset_path, second.renderers[0].asset_path)

    def test_a_baked_renderer_requires_bake_settings_and_lights(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            objects = renderer(extra='bake = true\n')
            with self.assertRaisesRegex(SettingsError, r"scene \[bake\] is required"):
                load_scene(write_scene(directory, objects))
            with self.assertRaisesRegex(SettingsError, "scene lights is required"):
                load_scene(write_scene(directory, objects, TONEMAP + BAKE))

    def test_the_indirect_option_needs_its_scene_bake_knob(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            objects = renderer(extra='bake = true\nindirect = false\n') + sun_object()
            with self.assertRaisesRegex(SettingsError, "needs scene.bake.indirect"):
                load_scene(write_scene(directory, objects, TONEMAP + BAKE))

    def test_baked_output_names_the_scene_and_object_but_plain_output_names_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            plain = load_scene(write_scene(directory, renderer(name="copy")))
            baked = load_scene(write_scene(directory, renderer(extra="bake = true\n", name="copy") + sun_object(),
                                            TONEMAP + AMBIENT + BAKE, "hall.scene.toml"))
        self.assertEqual(plain.renderers[0].asset_name, "mesh")
        self.assertEqual(baked.renderers[0].asset_name, "hall.copy")
        self.assertEqual(plain.renderers[0].asset_path.name, "mesh.bundle")
        self.assertEqual(baked.renderers[0].asset_path.name, "hall.copy.bundle")

    def test_asset_names_are_limited_by_the_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            name = "a" * 28
            with self.assertRaisesRegex(SettingsError, "31-byte limit"):
                load_scene(write_scene(directory, renderer(name=name, extra="bake = true\n") + sun_object(),
                                       TONEMAP + AMBIENT + BAKE, "hall.scene.toml"))

    def test_unknown_keys_and_renderer_steps_are_validated_at_their_scene_homes(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            checks = (
                ("shading = { flat = { fixed = 2 }, typo = 1 }\n", "shading.typo"),
                ("visibility = { source = \"camera_region\", rounds = 1, typo = 1 }\n", "visibility.typo"),
                ("fit = { budget = 1 }\n", "fit"),
            )
            for extra, pattern in checks:
                with self.subTest(extra=extra), self.assertRaisesRegex(SettingsError, pattern):
                    load_scene(write_scene(directory, renderer(extra="bake = true\n" + extra) + sun_object(), TONEMAP + AMBIENT + BAKE))

    def test_indirect_look_is_strict_and_needs_a_baked_indirect_renderer(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            base = TONEMAP + AMBIENT + BAKE.replace("\n", "\n", 1).replace(
                "colour_merge_step = 6", "colour_merge_step = 6\nindirect = { bounces = 1, rays = 2 }")
            objects = renderer(extra="bake = true\n") + sun_object()
            scene = load_scene(write_scene(directory, objects, base + "[indirect]\nintensity = 2.5\nalbedo_boost = 1.5\n"))
            self.assertEqual((scene.indirect.intensity, scene.indirect.albedo_boost), (2.5, 1.5))
            with self.assertRaisesRegex(SettingsError, "albedo_boost must be positive"):
                load_scene(write_scene(directory, objects, base + "[indirect]\nalbedo_boost = 0\n"))

    def test_lights_camera_and_transforms_are_authored_by_the_scene(self):
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            scene = load_scene(write_scene(
                directory, renderer(extra="bake = true\n") + sun_object("[90.0, 90.0, 0.0]")
                + camera(path=True, region=False), TONEMAP + AMBIENT + BAKE))
        self.assertTrue(all(abs(a - b) < 1e-12 for a, b in zip(scene.lights[0]["direction"], [1.0, 0.0, 0.0])))
        self.assertEqual((scene.camera.component.path.clip, scene.camera.component.path.node), ("fly", "camera"))

    def test_identical_import_variant_budgets_are_rejected(self):
        variants = VARIANT + VARIANT.replace('name = "mesh"', 'name = "copy"')
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "same mesh"):
                load_import_settings(write_import(directory, output='[output]\n', body=SIMPLIFY + variants))


@unittest.skipIf(np is None, "the r3d environment is not installed")
class AuthoredImportTests(unittest.TestCase):
    def bake(self, directory, scene=None, output=OUTPUT, head="", name="mesh.scene.toml", obj=CUBE):
        """Runs the importer on an import, or on the scene whose objects are `scene`."""
        root = pathlib.Path(directory)
        (root / "m.obj").write_text(obj)
        (root / "m.mtl").write_text("newmtl m\nKd 0.5 0.25 0.125\n")
        import_path = write_import(root, output=output)
        path = write_scene(root, scene, head, name=name) if scene else import_path
        return mesh_import.main([str(path)])

    def test_a_bare_import_runs_the_albedo_bake(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.bake(directory), 0)
            mesh = read_lit_mesh(pathlib.Path(directory) / "mesh.bundle")
        self.assertEqual(len(mesh.tris), 12)
        target = 255.0 * np.array([0.5, 0.25, 0.125])
        self.assertTrue((np.abs(mesh.rgb - target) <= 8).all(), mesh.rgb[:2])

    def test_an_unbaked_renderer_runs_the_same_albedo_bake(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.bake(directory, renderer()), 0)
            mesh = read_lit_mesh(pathlib.Path(directory) / "mesh.bundle")
        self.assertEqual(len(mesh.tris), 12)

    def test_an_albedo_bake_runs_no_step(self):
        steps = ("drop_masked", "visible_from_region", "light", "simplify", "densify", "face_colours",
                 "merge_matching_colours")
        for scene in (None, renderer()):
            with self.subTest(scene=bool(scene)), tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                for name in steps:
                    stack.enter_context(mock.patch(f"r3d.mesh_import.{name}", side_effect=AssertionError(name)))
                self.assertEqual(self.bake(directory, scene), 0)
                mesh = read_lit_mesh(pathlib.Path(directory) / "mesh.bundle")
            self.assertEqual((len(mesh.tris), len(mesh.pos)), (12, 8))

    def test_an_import_outside_the_repository_writes_its_mesh_beside_it_or_into_out(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.bake(directory), 0)
            self.assertTrue((pathlib.Path(directory) / "mesh.bundle").is_file())
            out = pathlib.Path(directory, "elsewhere")
            self.assertEqual(mesh_import.main([str(pathlib.Path(directory) / "mesh.import.toml"), "--out", str(out)]), 0)
            self.assertTrue((out / "mesh.bundle").is_file())

    def test_an_import_in_the_repository_is_a_bake_product(self):
        inside = mesh_import.REPO / "launcher" / "demo" / "capybara" / "meadow.import.toml"
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            mesh_import.main([str(inside)])
        self.assertIn("bake.py bake", err.getvalue())

    def test_an_output_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "output.directory is gone"):
                load_import_settings(write_import(directory, output='[output]\ndirectory = "."\n'))

    @needs_llvm
    def test_a_baked_renderer_writes_its_mesh_beside_the_scene_named_by_scene_and_object(self):
        objects = renderer(extra="bake = true\n") + sun_object()
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.bake(directory, objects, head=HEAD, name="hall.scene.toml"), 0)
            written = sorted(item.name for item in pathlib.Path(directory).glob("*.bundle"))
            lit = read_lit_mesh(pathlib.Path(directory) / "hall.mesh.bundle")
        self.assertEqual(written, ["hall.mesh.bundle"])
        target = 255.0 * np.array([0.5, 0.25, 0.125])
        self.assertFalse((np.abs(lit.rgb - target) <= 8).all(), "a lit mesh is not its albedo")

    @needs_llvm
    def test_a_fitted_renderer_without_a_gpu_writes_its_cpu_start(self):
        objects = (renderer(extra='bake = true\nvariant = "mesh"\n' + FIT) + sun_object()
                   + camera(path=True, region=False))
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
            path = write_scene(root, objects, HEAD, name="hall.scene.toml")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(mesh_import.main([str(path)]), 0)
            lit = read_lit_mesh(root / "hall.mesh.bundle")
        self.assertLessEqual(len(lit.tris), 10)
        self.assertIn("CUDA", err.getvalue())

    @needs_llvm
    def test_a_lit_bake_welds_on_its_own_position_scale_so_a_small_model_keeps_its_triangles(self):
        size = 0.01  # model units far below one: a centimetre cube modelled in metres
        scale = 65536
        objects = renderer(extra="bake = true\n") + sun_object()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            output = f'[output]\nname = "mesh"\nposition_scale = {scale}\n'
            self.assertEqual(self.bake(directory, objects, output=output, head=HEAD.replace("0.5", str(size / 100)),
                                       name="hall.scene.toml", obj=scaled_cube(size)), 0)
            lit = read_lit_mesh(root / "hall.mesh.bundle")
        self.assertEqual(len(lit.tris), 12)


def radiance(lights, normal, double_sided):
    return light(np.array([[0.0, 0.0, 0.0]]), np.array([normal]), np.array([double_sided]), soup.Open(),
                 lights, 0.5)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class LightListTests(unittest.TestCase):
    @needs_llvm
    def test_directional_lights_add_their_radiance_and_order_does_not_matter(self):
        lights = [
            sun([0, 1, 0], [1, 0, 0], 2),
            sun([0, 1, 0], [0, 1, 0], 3),
        ]
        args = (np.array([[0.0, 0.0, 0.0]]), np.array([[0.0, 1.0, 0.0]]), np.array([False]), soup.Open())
        first = light(*args, lights, 0.5)
        np.testing.assert_allclose(first, [[2.0, 3.0, 0.0]])
        np.testing.assert_allclose(light(*args, lights[::-1], 0.5), first)

    @needs_llvm
    def test_a_double_sided_face_turns_to_the_light(self):
        got = radiance([sun([0, 1, 0], [1, 1, 1], 1)], [0.0, -1.0, 0.0], True)
        np.testing.assert_allclose(got, [[1.0, 1.0, 1.0]])

    @needs_llvm
    def test_the_order_of_every_light_type_does_not_change_the_radiance(self):
        lights = [sun([0, 1, 0], [1, 0, 0], 2), sun([1, 0.1, 0], [0, 1, 0], 1),
                  {"type": "sky", "mode": LIGHT_MODE_BAKED, "color": [0, 0, 1], "intensity": 1, "rays": 1},
                  {"type": "ambient", "mode": LIGHT_MODE_BAKED, "color": [1, 1, 1], "intensity": 0.1}]
        for normal in ([0.0, -1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]):
            for double_sided in (False, True):
                forward = radiance(lights, normal, double_sided)
                np.testing.assert_allclose(radiance(lights[::-1], normal, double_sided), forward)

    def test_the_unlit_encoder_is_the_tone_mapped_one_without_a_tone_map(self):
        linear = np.array([0.0, 0.1, 0.5, 1.0, 2.0])
        np.testing.assert_array_equal(encode_srgb8(linear), to_srgb8(linear, 0.0))
        self.assertEqual(encode_srgb8(np.array([0.5]))[0], round(255 * 0.5 ** (1 / 2.2)))

    def test_the_light_reader_and_bakers_agree(self):
        self.assertEqual(set(LIGHTS), set(LIGHT_FIELDS))


class DigestTests(unittest.TestCase):
    def test_the_fit_key_ignores_equivalent_toml_layouts(self):
        fit = FIT
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            write_import(root, output='[output]\n', body=SIMPLIFY + VARIANT)
            objects = renderer(extra='variant = "mesh"\nbake = true\nvisibility = { source = "camera_path", every_ms = 10, size = [8, 6] }\n' + fit)
            first = load_scene(write_scene(root, objects + sun_object() + camera(path=True, region=False),
                                           TONEMAP + AMBIENT + BAKE))
            alternate = (TONEMAP + AMBIENT + '[bake]\ncolour_merge_step = 6\nray_offset = 0.5\n')
            second = load_scene(write_scene(root, objects + sun_object() + camera(path=True, region=False), alternate,
                                            "other.scene.toml"))
            first_digest = fit_key(first.renderers[0], first)
            second_digest = fit_key(second.renderers[0], second)
        self.assertEqual(first_digest, second_digest)


def triangle_source(p):
    """A loaded source of one untextured, uncoloured triangle at the corners p."""
    return SimpleNamespace(colors=None, p=p, uv=None, tri_v=np.array([[0, 1, 2]]), tri_t=None, tri_m=np.array([0]),
                           names=["m"], textures=[None], materials={}, tri_o=np.array([0]), object_names=["mesh"])


@unittest.skipIf(np is None, "the r3d environment is not installed")
class BakeStepTests(unittest.TestCase):
    def test_the_bake_culls_with_the_renderers_visibility_only(self):
        own = SimpleNamespace(source="camera_path")
        settings = SimpleNamespace(cards=None, curves=False, seed=1, position_scale=None, alpha_keep=None, thin=None, simplify=None, double_sided=set(), meshes=[])
        source = triangle_source(np.zeros((3, 3)))
        seen = []
        with mock.patch.object(mesh_import, "load_source", return_value=source), \
                mock.patch.object(mesh_import, "RayQuery"), \
                mock.patch.object(mesh_import, "visible_triangles", side_effect=lambda v, *rest: seen.append(v) or np.array([True])), \
                mock.patch.object(mesh_import, "shade_unlit",
                                  return_value=(np.zeros((3, 3)), np.zeros((3, 3)), np.array([[0, 1, 2]]))):
            for visibility in (own, None):
                renderer_ = SimpleNamespace(visibility=visibility, variant=SimpleNamespace(triangles=None))
                mesh_import.bake_geometry(SimpleNamespace(settings=settings, renderer=renderer_, bake=None), None)
        self.assertEqual(seen, [own])

    def test_bake_geometry_caps_the_start_budget_at_the_available_triangles(self):
        with tempfile.TemporaryDirectory() as directory:
            body = SIMPLIFY + 'probes = { face = 64 }\n' + VARIANT
            path = write_import(directory, output='[output]\n', body=body)
            job = albedo_jobs(load_import_settings(path))[0]
            variant = job.renderer.variant
            p = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
            source = triangle_source(p)
            with mock.patch.object(mesh_import, "load_source", return_value=source), \
                    mock.patch.object(mesh_import, "shade_unlit", return_value=(p, np.zeros_like(p), source.tri_v)), \
                    mock.patch.object(mesh_import, "thin_keep", wraps=mesh_import.thin_keep) as thin, \
                    mock.patch.object(mesh_import, "simplify", side_effect=lambda p, c, t, m, *a, **kw: (p, c, t, m)) as simplify:
                for reserve, available, expected in ((3, 8, 7), (3, 6, 6), (0, None, 10)):
                    with self.subTest(reserve=reserve, available=available):
                        variant.split_reserve = reserve
                        variant.ceiling = available
                        geometry = mesh_import.bake_geometry(job, None)
                        self.assertEqual(thin.call_args.args[5], variant.triangles - reserve)
                        self.assertEqual(simplify.call_args.args[4], expected)
                        self.assertEqual(geometry.mesh_report["rest_budget"], expected)

    def test_the_simplifier_gets_the_imports_colour_deviation(self):
        steps = SimpleNamespace(dense_edge=10.0, props=set(), props_share=0.3, seal_seams=True, colour_deviation=2.5)
        settings = SimpleNamespace(cards=None, curves=False, seed=1, position_scale=None, alpha_keep=None, thin=None, simplify=steps, double_sided=set(), meshes=[])
        p = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
        source = triangle_source(p)
        given = {}

        def simplify(pos, rgb, tris, labels, *rest, **options):
            given.update(options)
            return pos, rgb, tris, labels

        with mock.patch.object(mesh_import, "load_source", return_value=source), \
                mock.patch.object(mesh_import, "shade_unlit", return_value=(p, np.zeros((3, 3)), np.array([[0, 1, 2]]))), \
                mock.patch.object(mesh_import, "simplify", side_effect=simplify):
            renderer_ = SimpleNamespace(visibility=None, variant=SimpleNamespace(triangles=1, split_reserve=0))
            mesh_import.bake_geometry(SimpleNamespace(settings=settings, renderer=renderer_, bake=None), None)
        self.assertEqual(given["colour_deviation"], 2.5)

@unittest.skipIf(np is None, "the r3d environment is not installed")
class ReferenceObjectTests(unittest.TestCase):
    def test_a_reference_is_lit_as_its_own_object_is_baked(self):
        from r3d import reference_render

        bounced = HEAD + INDIRECT
        objects = (renderer(extra="bake = true\n", name="bounced") + renderer(extra="bake = true\nindirect = false\n", name="dark")
                   + sun_object())
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            scene = load_scene(write_scene(directory, objects, bounced))
            source = triangle_source(np.zeros((3, 3)))
            built = []
            with mock.patch.object(reference_render, "load_source", return_value=source), \
                    mock.patch.object(reference_render, "RayQuery"), \
                    mock.patch.object(mesh_source, "PathLight", side_effect=lambda *args: built.append(args) or "cache"):
                _, dark = reference_render.source_for(scene, "dark")
                lit, bounced_job = reference_render.source_for(scene, "bounced")
                with self.assertRaisesRegex(ValueError, "no mesh renderer named"):
                    reference_render.source_for(scene, "sun")
        self.assertEqual(dark.object.name, "dark")
        self.assertEqual((len(built), lit.bounce), (1, "cache"))
        self.assertEqual(bounced_job.bake.indirect.bounces, 2)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class PathLightForTests(unittest.TestCase):
    def setUp(self):
        mesh_source.PATH_LIGHTS.clear()
        self.addCleanup(mesh_source.PATH_LIGHTS.clear)

    def job(self, indirect):
        return SimpleNamespace(bake=SimpleNamespace(indirect=indirect), settings=SimpleNamespace(path="a.import.toml", double_sided=set()))

    def test_a_renderer_with_no_indirect_builds_no_scene(self):
        with mock.patch.object(mesh_source, "PathLight") as built:
            self.assertIsNone(mesh_import.path_light_for(None, self.job(None), SimpleNamespace()))
        built.assert_not_called()

    def test_one_scene_is_shared_by_equal_settings_and_only_the_latest_is_kept(self):
        indirect = SimpleNamespace(bounces=1, rays=8)
        scene = lambda boost, lights: SimpleNamespace(lights=lights, indirect=SimpleNamespace(albedo_boost=boost, intensity=1.0))
        with mock.patch.object(mesh_source, "PathLight", side_effect=lambda *args: object()) as built:
            first = mesh_import.path_light_for(None, self.job(indirect), scene(1.0, []))
            self.assertIs(mesh_import.path_light_for(None, self.job(indirect), scene(1.0, [])), first)
            self.assertEqual(built.call_count, 1)
            mesh_import.path_light_for(None, self.job(indirect), scene(2.0, []))
        self.assertEqual(built.call_count, 2)
        self.assertEqual(len(mesh_source.PATH_LIGHTS), 1)

    def test_the_intensity_does_not_rebuild_the_scene(self):
        indirect = SimpleNamespace(bounces=1, rays=8)
        scene = lambda intensity: SimpleNamespace(lights=[], indirect=SimpleNamespace(albedo_boost=1.0, intensity=intensity))
        with mock.patch.object(mesh_source, "PathLight", side_effect=lambda *args: object()) as built:
            mesh_import.path_light_for(None, self.job(indirect), scene(1.0))
            mesh_import.path_light_for(None, self.job(indirect), scene(3.0))
        self.assertEqual(built.call_count, 1)

    def test_a_scene_is_kept_per_variant_and_the_default_is_the_bake_variant(self):
        other_variant = "cuda_ad_rgb" if ray_query.VARIANT != "cuda_ad_rgb" else "llvm_ad_rgb"
        indirect = SimpleNamespace(bounces=1, rays=8)
        scene = SimpleNamespace(lights=[], indirect=SimpleNamespace(albedo_boost=1.0, intensity=1.0))
        with mock.patch.object(mesh_source, "PathLight", side_effect=lambda *args: object()) as built:
            bake = mesh_import.path_light_for(None, self.job(indirect), scene)
            self.assertIs(mesh_import.path_light_for(None, self.job(indirect), scene, ray_query.VARIANT), bake,
                          "no variant is the bake's variant")
            other = mesh_import.path_light_for(None, self.job(indirect), scene, other_variant)
        self.assertIsNot(other, bake, "a scene traced on one variant is not reused on another")
        self.assertEqual([call.args[-1] for call in built.call_args_list], [ray_query.VARIANT, other_variant])


class JobTests(unittest.TestCase):
    def test_a_job_carries_the_scene_bake_its_renderer_uses(self):
        smooth = 'bake = true\nvariant = "mesh"\n'
        head = HEAD + INDIRECT
        flat = "shading = { flat = { fixed = 4 } }\n"
        with tempfile.TemporaryDirectory() as directory:
            write_import(directory)
            objects = (renderer(extra="bake = true\n", name="full") + renderer(extra="bake = true\nindirect = false\n", name="dark")
                       + renderer(extra="bake = true\n" + flat, name="flat") + renderer(name="plain") + sun_object())
            scene = load_scene(write_scene(directory, objects, head))
        full, dark, flat_job, plain = scene.renderers
        self.assertEqual(full.bake.indirect.bounces, 2)
        self.assertIsNone(dark.bake.indirect)
        self.assertEqual(flat_job.bake.indirect.bounces, 2)
        self.assertIsNone(plain.bake)
        self.assertEqual((full.bake.ray_offset, full.bake.colour_merge_step), (0.5, 6))

    def test_a_bare_import_has_an_albedo_job_per_variant(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = load_import_settings(write_import(directory, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT))
            jobs = albedo_jobs(settings)
        self.assertEqual([(job.asset_name, job.bake, job.object, job.renderer.bake) for job in jobs],
                         [("mesh", None, None, False)])
        self.assertEqual(jobs[0].asset_path, settings.mesh_dir / "mesh.bundle")
        self.assertEqual(set(vars(jobs[0])), {"settings", "renderer", "object", "asset_name", "asset_path", "bake"})


class LocalSourceTests(unittest.TestCase):
    def test_lfs_pointer_oid_and_malformed_pointers(self):
        from r3d.import_settings import content_checksum, lfs_pointer_oid

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "m.obj"
            path.write_bytes(b"geometry")
            self.assertIsNone(lfs_pointer_oid(path))
            oid = hashlib.sha256(path.read_bytes()).hexdigest().encode()
            for newline in (b"\n", b"\r\n"):
                with self.subTest(newline=newline):
                    path.write_bytes(newline.join((b"version https://git-lfs.github.com/spec/v1",
                                                   b"oid sha256:" + oid, b"size 8", b"")))
                    self.assertEqual(lfs_pointer_oid(path), oid)
                    self.assertEqual(content_checksum(path), oid)
            for record in (b"", b"oid sha256:invalid", b"oid sha256:" + oid + b"\noid sha256:" + oid):
                with self.subTest(record=record):
                    path.write_bytes(b"version https://git-lfs.github.com/spec/v1\n" + record + b"\nsize 8\n")
                    with self.assertRaisesRegex(SettingsError, r"m\.obj.*malformed.*LFS"):
                        content_checksum(path)

    @unittest.skipIf(np is None, "the r3d environment is not installed")
    def test_load_source_rejects_unpulled_files_before_loading(self):
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 8\n"
        for name in ("m.obj", "m.mtl", "colour.png", "alpha.png"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                settings = load_import_settings(write_import(directory))
                root = pathlib.Path(directory)
                (root / "m.mtl").write_text("newmtl m\nmap_Kd colour.png\nmap_d alpha.png\n")
                for texture in ("colour.png", "alpha.png"):
                    (root / texture).write_bytes(b"hydrated texture")
                (root / name).write_bytes(pointer)
                with mock.patch.object(mesh_source, "load_obj") as load_obj, \
                        mock.patch.object(mesh_source, "load_textures") as load_textures:
                    with self.assertRaises(SettingsError) as error:
                        mesh_import.load_source(settings)
                    self.assertIn(str(root / name), str(error.exception))
                    self.assertIn('git lfs pull --exclude=""', str(error.exception))
                    load_obj.assert_not_called()
                    load_textures.assert_not_called()

    def test_path_is_relative_to_import(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_import(directory, source='[source]\npath = "asset/m.obj"\ncredit = "c"\n')
            settings = load_import_settings(path)
            self.assertEqual(settings.source["path"], (path.parent / "asset/m.obj").resolve())

    def test_unsupported_format_names_obj(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_import(directory, source='[source]\npath = "m.zip"\ncredit = "c"\n')
            with self.assertRaisesRegex(SettingsError, r"supported.*\.obj"):
                load_import_settings(path)

    def test_download_keys_are_rejected(self):
        for key in ("url", "sha256", "cache"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                source = '[source]\npath = "m.obj"\ncredit = "c"\n' + key + ' = "x"\n'
                with self.assertRaisesRegex(SettingsError, key + " is not a known setting"):
                    load_import_settings(write_import(directory, source=source))

    def test_source_changes_invalidate_recipe_and_reference(self):
        from r3d.fitted_variant import reference_digest

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            asset = root / "asset"
            asset.mkdir()
            (asset / "m.obj").write_text("geometry")
            (asset / "m.mtl").write_text("newmtl m\nmap_Kd texture.weird\n")
            (asset / "texture.weird").write_bytes(b"texture")
            source = '[source]\npath = "asset/m.obj"\ncredit = "c"\n'
            write_import(root, source=source, output='[output]\n', body=SIMPLIFY + VARIANT)
            objects = renderer(extra='variant = "mesh"\nbake = true\n' + PATH + FIT)
            scene_path = write_scene(root, objects + sun_object() + camera(path=True, region=False), HEAD)
            scene = load_scene(scene_path)
            job = scene.renderers[0]
            for name in ("m.obj", "m.mtl", "texture.weird"):
                before = fit_key(job, scene), reference_digest(job, scene)
                path = asset / name
                path.write_bytes(path.read_bytes() + b"\n# changed")
                after = fit_key(job, scene), reference_digest(job, scene)
                self.assertTrue(all(a != b for a, b in zip(before, after)), name)

    def test_reference_key_reads_fit_size_and_not_path_visibility_size(self):
        from r3d.fitted_variant import reference_digest

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
            objects = renderer(extra='variant = "mesh"\nbake = true\n' + PATH + FIT)
            scene = load_scene(write_scene(root, objects + sun_object() + camera(path=True, region=False), HEAD))
            job = scene.renderers[0]
            self.assertNotEqual(job.renderer.fit.size, job.renderer.visibility.size)
            first = reference_digest(job, scene)
            job.renderer.visibility.size = (16, 12)
            self.assertEqual(reference_digest(job, scene), first)
            job.renderer.fit.size = (92, 112)
            self.assertNotEqual(reference_digest(job, scene), first)

    def test_reference_settings_key_the_reference_set_and_each_pose_and_leave_the_start_alone(self):
        from bake import bake
        from r3d.fitted_variant import reference_digest

        def keys(fit):
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
                objects = renderer(extra='variant = "mesh"\nbake = true\n' + PATH + fit)
                scene = load_scene(write_scene(root, objects + sun_object() + camera(path=True, region=False), HEAD))
                job = scene.renderers[0]
                stages = bake.stage_keys(job, scene, {stage: stage for stage in bake.STAGES})
                return stages["start"], reference_digest(job, scene), stages["reference_pose"]

        start, reference, pose = keys(FIT)
        for changed in (FIT.replace("samples = 2", "samples = 3"), FIT.replace("denoise = false", "denoise = true")):
            with self.subTest(changed=changed):
                moved = keys(changed)
                self.assertEqual(moved[0], start, "a reference-trace key moved the start's key")
                self.assertNotEqual(moved[1], reference, "a reference-trace key left the reference key alone")
                self.assertNotEqual(moved[2], pose, "a reference-trace key left the pose store's key alone")

    def test_geometry_probes_move_only_the_keys_they_shape(self):
        from bake import bake
        from r3d.fitted_variant import reference_digest

        def keys(shaping, split_reserve=0, triangles=10):
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + shaping + VARIANT)
                objects = renderer(extra='variant = "mesh"\nbake = true\n' + PATH + (FIT.replace('budget = 8\n', '') if shaping else FIT))
                scene = load_scene(write_scene(root, objects + sun_object() + camera(path=True, region=False), HEAD))
                job = scene.renderers[0]
                job.renderer.variant.split_reserve = split_reserve
                job.renderer.variant.triangles = triangles
                start = bake.stage_keys(job, scene, {stage: stage for stage in bake.STAGES})["start"]
                return start, reference_digest(job, scene), fit_key(job, scene), job

        start, reference, fit, job = keys("")
        self.assertEqual(bake.fit_recipe(job.renderer.fit), dict(vars(job.renderer.fit)))
        probed = keys("probes = { spacing = 2.0 }\n")
        self.assertEqual(probed[0], start, "probes moved the start's key")
        self.assertNotEqual(probed[1], reference, "probes left the reference key alone")
        self.assertNotEqual(probed[2], fit)
        self.assertNotEqual(keys("probes = { spacing = 3.0 }\n")[1], probed[1], "the spacing is not in the key")
        for shaping, original in (("", (start, reference, fit)), ("probes = { spacing = 2.0 }\n", probed)):
            for reserve, triangles in ((1, 10), (0, 11)):
                with self.subTest(probes=bool(shaping), reserve=reserve, triangles=triangles):
                    changed = keys(shaping, reserve, triangles)
                    self.assertNotEqual(changed[0], original[0])
                    self.assertEqual(changed[1], original[1])
                    self.assertNotEqual(changed[2], original[2], "the fit's limit changed even with identical inputs")

    def test_the_camera_clip_s_keys_and_nothing_else_of_its_file_stamp_recipe_and_reference(self):
        from r3d.fitted_variant import reference_digest

        def digests(**clip):
            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                write_camera_clip(root, **clip)
                write_import(root, output=VARIANT_OUTPUT, body=SIMPLIFY + VARIANT)
                scene_path = write_scene(root, renderer(extra='variant = "mesh"\nbake = true\n' + PATH + FIT)
                                         + sun_object() + camera(path=True, region=False), HEAD)
                scene = load_scene(scene_path)
                job = scene.renderers[0]
                return fit_key(job, scene), reference_digest(job, scene)

        first = digests()
        for changed in (digests(reach=2.0), digests(degrees=30.0)):
            self.assertTrue(all(a != b for a, b in zip(first, changed)), "a key of the clip changed")
        self.assertEqual(digests(props=("unused",)), first, "the .glb changed but not the clip it bakes to")

    def test_doc_stamp_covers_source_directory(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "render"))
        import doc_stages
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            import_path = root / "launcher/m.import.toml"
            import_path.parent.mkdir()
            asset = import_path.parent / "asset"
            asset.mkdir()
            (asset / "m.obj").write_text("geometry")
            (asset / "m.mtl").write_text("newmtl m\nmap_Kd texture.weird\n")
            texture = asset / "texture.weird"
            texture.write_bytes(b"texture")
            write_import(import_path.parent, name=import_path.name, source='[source]\npath = "asset/m.obj"\ncredit = "c"\n')
            with mock.patch.object(doc_stages, "ROOT", root), mock.patch.object(doc_stages.subprocess, "check_output", return_value=b"launcher/m.import.toml\0"):
                before = doc_stages.current_stamp()
                texture.write_bytes(b"new texture")
                self.assertNotEqual(doc_stages.current_stamp(), before)


if __name__ == "__main__":
    unittest.main()

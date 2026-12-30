"""The asset pack writer (asset/asset_pack.py), the
pack builder and the meshes in the tree: what the firmware's asset_pack.c
and asset_directory.c read. The C side has its own suite, suite_asset_pack.c;
this one proves what the tools write is what that reads."""

import contextlib
import io
import os
import pathlib
import struct
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from bake import bake  # noqa: E402
from anim import clip_name, tracks_asset  # noqa: E402
from asset import asset_pack  # noqa: E402
from asset.asset_directory import build_directory, parse_directory  # noqa: E402
from asset.asset_pack import PackError, build_pack as make_pack, parse_pack  # noqa: E402
from r3d import build_pack, import_settings, scene_asset, scene_name
from asset.engine_frame import to_engine
from test_engine_frame import mesh_entry, write_mesh  # noqa: E402
from r3d.import_settings import SettingsError, flight_clip, load_scene  # noqa: E402
from asset import table_asset  # noqa: E402
from render.settings import render_asset  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[3]
LIT_MESH = b"LMSH"
SOURCE = '[source]\npath = "m.obj"\ncredit = "c"\n'


def seal(pack):
    """`pack` with its CRC-32 recomputed, for a test that edits a field the CRC covers."""
    body = bytearray(pack)
    struct.pack_into("<I", body, 16, asset_pack.zlib.crc32(bytes(body[asset_pack.HEADER.size:])))
    return bytes(body)


class RoundTripTests(unittest.TestCase):
    def test_what_is_built_parses_back_with_its_names_types_and_bytes(self):
        pack = make_pack([("one", LIT_MESH, b"abc"), ("two", b"TEST", bytes(range(40)), 64)])
        entries = parse_pack(pack)
        self.assertEqual(entries, {"one": (LIT_MESH, b"abc"), "two": (b"TEST", bytes(range(40)))})

    def test_each_entry_starts_on_its_alignment(self):
        pack = make_pack([("a", LIT_MESH, b"x"), ("b", LIT_MESH, b"yy", 64), ("c", LIT_MESH, b"z", 16)])
        for index in range(3):
            _, _, offset, _, align = asset_pack.ENTRY.unpack_from(pack, asset_pack.HEADER.size + asset_pack.ENTRY.size * index)
            self.assertEqual(offset % align, 0)

    def test_the_same_entries_make_the_same_bytes(self):
        entries = [("a", LIT_MESH, b"x"), ("b", LIT_MESH, b"yy")]
        self.assertEqual(make_pack(entries), make_pack(entries))

    def test_a_name_that_is_empty_too_long_or_repeated_is_refused(self):
        for entries in ([("", LIT_MESH, b"")], [("x" * 32, 1, b"")], [("a", LIT_MESH, b""), ("a", LIT_MESH, b"")]):
            with self.assertRaises(PackError):
                make_pack(entries)

    def test_a_type_that_is_not_four_bytes_is_refused(self):
        for kind in (b"LMS", b"LMSHX", 1):
            with self.assertRaises(PackError):
                make_pack([("a", kind, b"x")])

    def test_an_alignment_that_is_not_a_power_of_two_is_refused(self):
        with self.assertRaises(PackError):
            make_pack([("a", LIT_MESH, b"x", 12)])


class RejectionTests(unittest.TestCase):
    def pack(self):
        return make_pack([("a", LIT_MESH, b"0123456789abcdef")])

    def test_one_changed_byte_fails_the_checksum(self):
        pack = bytearray(self.pack())
        pack[-1] ^= 1
        with self.assertRaisesRegex(PackError, "CRC"):
            parse_pack(bytes(pack))

    def test_another_version_is_refused(self):
        pack = bytearray(self.pack())
        struct.pack_into("<I", pack, 4, asset_pack.VERSION + 1)
        with self.assertRaisesRegex(PackError, "version"):
            parse_pack(bytes(pack))

    def test_a_header_with_reserved_bytes_in_use_is_refused(self):
        pack = bytearray(self.pack())
        pack[24] = 1
        with self.assertRaisesRegex(PackError, "reserved"):
            parse_pack(seal(bytes(pack)))

    def test_an_entry_inside_the_table_is_refused(self):
        pack = bytearray(self.pack())
        struct.pack_into("<I", pack, asset_pack.HEADER.size + 36, 64)
        with self.assertRaisesRegex(PackError, "outside"):
            parse_pack(seal(bytes(pack)))

    def test_a_wrong_magic_or_a_short_file_is_refused(self):
        pack = bytearray(self.pack())
        pack[0:4] = b"NOPE"
        with self.assertRaisesRegex(PackError, "magic"):
            parse_pack(bytes(pack))
        with self.assertRaisesRegex(PackError, "header"):
            parse_pack(b"APAK")

    def test_an_entry_leaving_the_pack_or_misaligned_is_refused_even_with_a_good_checksum(self):
        base = self.pack()
        far = bytearray(base)
        struct.pack_into("<I", far, asset_pack.HEADER.size + 40, 10_000)
        with self.assertRaisesRegex(PackError, "outside"):
            parse_pack(seal(bytes(far)))
        crooked = bytearray(base)
        struct.pack_into("<I", crooked, asset_pack.HEADER.size + 36, 98)
        with self.assertRaisesRegex(PackError, "outside"):
            parse_pack(seal(bytes(crooked)))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def import_file(directory, name, mesh):
    return write(pathlib.Path(directory) / name, SOURCE + f'[output]\nname = "{mesh}"\n')


def variants_file(directory, name, *variants):
    rows = "".join(f'[[variants]]\nname = "{variant}"\n' for variant in variants)
    return write(pathlib.Path(directory) / name, SOURCE + '[output]\n' + rows)


def scene_file(directory, name, *placed):
    """A scene placing each (import file, variant) once."""
    objects = "".join(f'[[objects]]\nname = "o{index}"\n[objects.mesh_renderer]\nmesh = "{mesh}"\nvariant = "{variant}"\n'
                      for index, (mesh, variant) in enumerate(placed))
    return write(pathlib.Path(directory) / name, objects)


def contents(packs):
    return {root: {name: data for name, (_, data) in parse_pack(pack).items()} for root, pack in packs.items()}


class BuilderTests(unittest.TestCase):
    def test_two_imports_checksum_each_source_file_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory).resolve()
            obj = write(root / "m.obj", "mtllib m.mtl\n")
            material = write(root / "m.mtl", "newmtl paint\nmap_Kd paint.png\n")
            texture = write(root / "paint.png", "paint")
            for name in ("one", "two"):
                import_file(root, f"{name}.import.toml", name)
            with mock.patch.object(bake, "tool_digest", return_value="mesh"), \
                    mock.patch.object(import_settings, "content_checksum",
                                      wraps=import_settings.content_checksum) as checksum:
                found = bake.bakes_in(*build_pack.pack_jobs([root]), starts={})
            self.assertEqual(len(found), 2)
            self.assertCountEqual(checksum.call_args_list, [mock.call(path) for path in (obj, material, texture)])

    def test_blend_imports_share_the_checksum_but_keep_their_clips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory).resolve()
            blend = write(root / "m.blend", "model")
            for name in ("walk", "run"):
                write(root / f"{name}.import.toml", SOURCE.replace("m.obj", blend.name)
                      + f'clips = ["{name}"]\n[output]\nname = "{name}"\n')
            with mock.patch.object(bake, "tool_digest", return_value="tool"), \
                    mock.patch.object(bake, "content_checksum", wraps=bake.content_checksum) as checksum:
                found = bake.bakes_in(*build_pack.pack_jobs([root]), starts={})
            self.assertEqual(len({item.key for item in found if item.kind == "blend"}), 2)
            checksum.assert_called_once_with(blend)

    def test_each_bake_scan_digests_the_current_source_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            obj = write(root / "m.obj", "v 0 0 0\n")
            write(root / "m.mtl", "")
            for name in ("one", "two"):
                import_file(root, f"{name}.import.toml", name)
            packs, jobs = build_pack.pack_jobs([root])
            with mock.patch.object(bake, "tool_digest", return_value="mesh"), \
                    mock.patch.object(bake, "source_digest", wraps=bake.source_digest) as digest:
                before = bake.bakes_in(packs, jobs, starts={})
                write(obj, "v 1 0 0\n")
                after = bake.bakes_in(packs, jobs, starts={})
            self.assertEqual(digest.call_count, 2)
            for first, second in zip(before, after, strict=True):
                self.assertNotEqual(first.key, second.key)

    def test_each_free_import_is_a_pack_named_after_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            sources = (("a", "one", (1, 3, -7)), ("a2", "two", (2, 3, -7)), ("b", "three", (3, 3, -7)))
            for folder, mesh, point in sources:
                import_file(root / folder, f"{mesh}.import.toml", mesh)
                write_mesh(root / folder / f"{mesh}.bundle", point)
            packs = build_pack.pack_bytes([root])
        expected = {mesh: {mesh: to_engine(LIT_MESH, mesh_entry(point))} for _, mesh, point in sources}
        self.assertEqual(contents(packs), expected)

    def test_a_scene_is_a_pack_of_its_entry_and_every_mesh_it_places_and_its_imports_make_none(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            variants_file(root, "chair.import.toml", "chair")
            variants_file(root, "table.import.toml", "table")
            variants_file(root, "free.import.toml", "lamp")
            scene_file(root, "room.scene.toml", ("chair.import.toml", "chair"), ("table.import.toml", "table"))
            for mesh in ("chair", "table", "lamp"):
                write_mesh(root / f"{mesh}.bundle")
            packs = build_pack.pack_bytes([root])
            room = to_engine(scene_asset.TYPE, scene_asset.bake(root / "room.scene.toml"))
        entry = to_engine(LIT_MESH, mesh_entry())
        self.assertEqual(contents(packs), {"room": {"room": room, "chair": entry, "table": entry},
                                           "free": {"lamp": entry}})

    def test_a_mesh_two_roots_name_is_refused_naming_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            variants_file(root, "kit.import.toml", "chair")
            scene_file(root, "room.scene.toml", ("kit.import.toml", "chair"))
            scene_file(root, "hall.scene.toml", ("kit.import.toml", "chair"))
            (root / "chair.bundle").write_bytes(b"c")
            with self.assertRaisesRegex(SettingsError, "'chair' is named by packs"):
                build_pack.pack_bytes([root])

    def test_two_roots_with_one_name_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            import_file(root / "a", "same.import.toml", "one")
            import_file(root / "b", "same.import.toml", "two")
            with self.assertRaisesRegex(SettingsError, "pack named 'same'"):
                build_pack.pack_bytes([root])

    def test_a_replaced_mesh_comes_from_its_own_file_and_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            import_file(root / "a", "a.import.toml", "one")
            write_mesh(root / "a" / "one.bundle", (1, 3, -7))
            write_mesh(root / "scratch.bundle", (9, 3, -7), name="one")
            packs = build_pack.pack_bytes([root / "a"], [f"one={root / 'scratch.bundle'}"])
            self.assertEqual(contents(packs), {"a": {"one": to_engine(LIT_MESH, mesh_entry((9, 3, -7)))}})
            with self.assertRaisesRegex(build_pack.ArgumentError, "no such mesh"):
                build_pack.pack_bytes([root / "a"], ["other=x.bundle"])

    def test_a_mesh_never_baked_names_the_command_to_run(self):
        with tempfile.TemporaryDirectory() as directory:
            import_file(directory, "a.import.toml", "one")
            with self.assertRaisesRegex(bake.BakeMissing, "mesh_import.py"):
                build_pack.pack_bytes([directory])

    def test_a_refused_file_exits_its_own_status_and_prints_only_the_reason(self):
        def status(root, *args):
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                return build_pack.main([str(root), "-o", str(root / "out"), *args]), said.getvalue()

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name, text, reason in (("unknown", "extra = 1\nobjects = []\n", "scene.extra is not a known setting"),
                                       ("value", "objects = 1\n", "scene.objects must be a non-empty array"),
                                       ("broken", "objects = [\n", "Invalid value")):
                with self.subTest(name):
                    write(root / name / f"{name}.scene.toml", text)
                    code, said = status(root / name)
                    self.assertEqual(code, build_pack.REFUSED_STATUS)
                    self.assertIn(reason, said)
                    self.assertIn(f"{name}.scene.toml", said)
                    self.assertNotIn("usage:", said)
            # A bake that is not there is no refusal of the file.
            import_file(root / "unbaked", "one.import.toml", "one")
            code, said = status(root / "unbaked")
            self.assertNotIn(code, (0, build_pack.REFUSED_STATUS))
            self.assertIn("mesh_import.py", said)
            # Nor is a command that names what is not there.
            import_file(root / "good", "two.import.toml", "two")
            write(root / "notes.txt", "")
            for name, *args in (("absent.scene.toml",), ("absent",), ("notes.txt",), ("good", "--replace", "other=x.bundle")):
                with self.subTest(name), self.assertRaises(SystemExit) as wrong:
                    status(root / name, *args)
                self.assertEqual(wrong.exception.code, 2)

    def test_the_command_writes_each_pack_and_the_image_and_drops_stale_packs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for mesh in ("one", "two"):
                import_file(root / "src", f"{mesh}.import.toml", mesh)
                write_mesh(root / "src" / f"{mesh}.bundle")
            out = root / "out"
            out.mkdir()
            (out / "gone.apak").write_bytes(b"old")
            with contextlib.redirect_stdout(io.StringIO()):
                build_pack.main(["-o", str(out), "--image", str(root / "assets.bin"), str(root / "src")])
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["one.apak", "two.apak"])
            image = parse_directory((root / "assets.bin").read_bytes())
            self.assertEqual({name: (out / f"{name}.apak").read_bytes() for name in image}, image)
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                build_pack.main(["--pack-of", "two", str(root / "src")])
            self.assertEqual(printed.getvalue().strip(), "two")

    def test_unchanged_packs_and_image_keep_timestamps_and_changed_bytes_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            out, image = root / "packs", root / "assets.bin"
            packs = {"one": make_pack([("a", LIT_MESH, b"one")]),
                     "two": make_pack([("b", LIT_MESH, b"two")])}
            build_pack.write_packs(out, packs, image)
            files = [out / "one.apak", out / "two.apak", image]
            for path in files:
                os.utime(path, ns=(1_000_000_000, 1_000_000_000))
            before = [(path.stat().st_mtime_ns, path.stat().st_ctime_ns) for path in files]
            build_pack.write_packs(out, packs, image)
            self.assertEqual([(path.stat().st_mtime_ns, path.stat().st_ctime_ns) for path in files], before)
            packs["one"] = make_pack([("a", LIT_MESH, b"changed")])
            build_pack.write_packs(out, packs, image)
            self.assertEqual(files[0].read_bytes(), packs["one"])
            self.assertNotEqual(files[0].stat().st_mtime_ns, before[0][0])
            self.assertEqual((files[1].stat().st_mtime_ns, files[1].stat().st_ctime_ns), before[1])
            self.assertEqual(parse_directory(image.read_bytes()), packs)
            self.assertNotEqual(image.stat().st_mtime_ns, before[2][0])


class DevelopmentPackTests(unittest.TestCase):
    def test_images_select_development_packs_and_host_builds_keep_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name, setting in (("console", "true"), ("common", "false")):
                folder = root / name
                import_file(folder, f"{name}.import.toml", name)
                write_mesh(folder / f"{name}.bundle", (7, 3, -7))
                write(folder / f"{name}.pack.toml", f"development = {setting}")
            out, image = root / "packs", root / "assets.bin"
            for flags, expected in ((["--development"], {"common", "console"}), ([], {"common"})):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(build_pack.main([str(root), "-o", str(out), "--image", str(image), *flags]), 0)
                self.assertEqual(set(parse_directory(image.read_bytes())), expected)
                self.assertEqual({p.stem for p in out.glob("*.apak")}, expected)
            self.assertEqual(set(build_pack.pack_files([root])), {"common", "console"})
            self.assertEqual(set(build_pack.pack_bytes([root])), {"common", "console"})

    def test_a_development_image_takes_a_stand_in_pack_and_a_release_never_does(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for mesh in ("one", "two"):
                import_file(root / "src", f"{mesh}.import.toml", mesh)
                write_mesh(root / "src" / f"{mesh}.bundle")
            image, stand_ins = root / "assets.bin", root / "stand-ins"
            stand_ins.mkdir()
            stand_in = make_pack([("one", LIT_MESH, b"another")])
            (stand_ins / "one.apak").write_bytes(stand_in)

            def packed(*flags):
                with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
                    code = build_pack.main([str(root / "src"), "-o", str(root / "out"), "--image", str(image), *flags])
                return code, said.getvalue()

            with mock.patch.dict(os.environ, {build_pack.STAND_INS: str(stand_ins)}):
                code, said = packed("--development")
                self.assertEqual(code, 0)
                self.assertIn(str(stand_ins / "one.apak"), said)
                held = parse_directory(image.read_bytes())
                self.assertEqual(held["one"], stand_in)
                self.assertNotEqual(held["two"], stand_in)
                self.assertEqual(packed()[0], build_pack.REFUSED_STATUS)
                (stand_ins / "three.apak").write_bytes(stand_in)
                code, said = packed("--development")
                self.assertEqual(code, build_pack.REFUSED_STATUS)
                self.assertIn("three", said)
            self.assertEqual(packed("--development")[0], 0)
            self.assertNotEqual(parse_directory(image.read_bytes())["one"], stand_in)
    def test_invalid_pack_settings_name_the_file(self):
        for setting, message in (("development = 1", "boolean"), ('development = "true"', "boolean"),
                                 ("development = []", "boolean"), ("unknown = true", "unknown keys")):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                import_file(root, "one.import.toml", "one")
                manifest = write(root / "group.pack.toml", setting)
                with self.assertRaisesRegex(SettingsError, message) as caught:
                    build_pack.pack_files([root])
                self.assertIn(str(manifest), str(caught.exception))

    def test_console_sound_is_outside_engine_and_only_in_development_images(self):
        packs = build_pack.pack_files([build_pack.DEFAULT_SEARCH])
        self.assertIn("carreno_waltz", packs["console"])
        self.assertNotIn("carreno_waltz", packs["engine"])
        release, _ = build_pack.pack_jobs([build_pack.DEFAULT_SEARCH], development=False)
        self.assertNotIn("console", release)


class RenderSettingsPackTests(unittest.TestCase):
    def test_a_pack_toml_render_key_bakes_the_settings_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            write(root / "app" / "fast.render.toml", "cull = false\n")
            write(root / "app" / "app.pack.toml", 'render = "fast.render.toml"\n')
            kind, data = parse_pack(build_pack.pack_bytes([root])["app"])[render_asset.ENTRY]
            self.assertEqual(kind, render_asset.TYPE)
            self.assertEqual(table_asset.decode(data), ({"cull": [0], "depth_fit": [1], "curves": [1], "batched": [1],
                                                    "partial_redraw": [1],
                                                    "lod.tolerance_px": [32],
                                                    "lod.hysteresis_px": [8], "lod.coverage_permille": [250],
                                                    "lod.pick_every": [4], "lod.triangle_budget": [0],
                                                    "lod.blend": [0], "lod.blend_px": [4], "lod.far": [1],
                                                    "anim.mid_px": [768], "anim.far_px": [320],
                                                    "anim.mid_every": [2], "anim.far_every": [4],
                                                    "anim.hysteresis_px": [64],
                                                    "texture.divide_px": [16], "texture.affine_bend": [16],
                                                    "texture.far_level": [4], "texture.light_dither": [1],
                                                    "small_fill.ceiling": [4], "small_fill.gate": [0],
                                                    "small_fill.style": [0],
                                                    "settle.frame_us": [4000], "settle.hold_frames": [6]}, 4))

    def test_each_app_pack_has_its_own_render_entry_whichever_root_selects_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for app in ("one", "two"):
                write(root / app / f"{app}.pack.toml", 'render = "../shared.render.toml"\n')
                import_file(root / app, f"{app}.import.toml", app)
            write(root / "shared.render.toml", "cull = false\n")
            packs = build_pack.pack_files([root / "one" / "one.import.toml", root / "two"])
            self.assertEqual({name: render_asset.ENTRY in entries for name, entries in packs.items()},
                             {"one": True, "two": True})

    def test_a_render_key_must_name_a_render_file(self):
        for setting in ("render = 1", 'render = "missing.render.toml"', 'render = "app.pack.toml"'):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as directory:
                manifest = write(pathlib.Path(directory) / "app.pack.toml", setting)
                with self.assertRaisesRegex(SettingsError, "render must name") as caught:
                    build_pack.pack_files([manifest.parent])
                self.assertIn(str(manifest), str(caught.exception))


class DemoAssetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.main = self.root / "launcher/main"
        self.main.mkdir(parents=True)
        self.demo = self.root / "launcher/demo/sample"
        import_file(self.demo, "sample.import.toml", "one")
        write_mesh(self.demo / "one.bundle", (7, 3, -7))
        self.entry = to_engine(LIT_MESH, mesh_entry((7, 3, -7)))
        patch = mock.patch.object(build_pack, "DEMO", self.demo.parent)
        patch.start()
        self.addCleanup(patch.stop)

    def test_manifest_pulls_in_named_demo_packs(self):
        write(self.main / "apps/example/demo_assets.toml", 'demo = ["sample"]')
        self.assertEqual(contents(build_pack.pack_bytes([self.main])), {"sample": {"one": self.entry}})

    def test_unknown_demo_names_its_manifest_and_name(self):
        manifest = write(self.main / "apps/example/demo_assets.toml", 'demo = ["missing"]')
        with self.assertRaises(SettingsError) as caught:
            build_pack.pack_bytes([self.main])
        self.assertIn(str(manifest), str(caught.exception))
        self.assertIn("missing", str(caught.exception))

    def test_demo_is_not_packed_without_a_manifest(self):
        self.assertEqual(build_pack.pack_bytes([self.main]), {})

    def test_repeated_demo_and_overlapping_search_folders_are_searched_once(self):
        for app in ("a", "b"):
            write(self.main / app / "demo_assets.toml", 'demo = ["sample", "sample"]')
        self.assertEqual(contents(build_pack.pack_bytes([self.main, self.main / "a", self.demo])),
                         {"sample": {"one": self.entry}})

    def test_only_the_named_demo_is_packed_and_removing_the_manifest_drops_it(self):
        other = self.demo.parent / "other"
        import_file(other, "other.import.toml", "two")
        write_mesh(other / "two.bundle", (8, 3, -7))
        manifest = write(self.main / "demo_assets.toml", 'demo = ["sample"]')
        self.assertEqual(contents(build_pack.pack_bytes([self.main])), {"sample": {"one": self.entry}})
        manifest.unlink()
        self.assertEqual(build_pack.pack_bytes([self.main]), {})

    def test_malformed_manifests_name_the_file(self):
        for text, pattern in (('demo = [', 'Invalid value'), ('', 'is required'),
                              ('demo = []\nextra = 1', 'not a known setting'),
                              ('demo = "sample"', 'array of strings'),
                              ('demo = [1]', 'non-empty string')):
            with self.subTest(text=text):
                manifest = write(self.main / "demo_assets.toml", text)
                with self.assertRaisesRegex(SettingsError, pattern) as caught:
                    build_pack.pack_bytes([self.main])
                self.assertIn(str(manifest), str(caught.exception))

    def test_non_plain_names_are_rejected_before_folder_lookup(self):
        for name in ("..", ".", "x/source", "x\\source"):
            with self.subTest(name=name):
                (self.demo.parent / name).mkdir(parents=True, exist_ok=True)
                manifest = write(self.main / "demo_assets.toml", f"demo = ['{name}']")
                with self.assertRaises(SettingsError) as caught:
                    build_pack.pack_bytes([self.main])
                self.assertIn(str(manifest), str(caught.exception))
                self.assertIn("must be letters", str(caught.exception))

    def test_relative_and_absolute_searches_produce_one_pack(self):
        # From inside the tree: a checkout and the temporary folder can be on different Windows drives.
        with contextlib.chdir(self.demo.parent):
            relative = pathlib.Path(os.path.relpath(self.demo))
            self.assertEqual(contents(build_pack.pack_bytes([relative, self.demo.resolve()])),
                             {"sample": {"one": self.entry}})

    def test_a_demo_manifest_is_refused_naming_its_file(self):
        write(self.main / "demo_assets.toml", 'demo = ["sample"]')
        manifest = write(self.demo / "demo_assets.toml", 'demo = ["sample"]')
        with self.assertRaisesRegex(SettingsError, "only an app names demo assets") as caught:
            build_pack.pack_bytes([self.main])
        self.assertIn(str(manifest), str(caught.exception))

    def test_a_manifest_nested_in_a_demo_is_refused_naming_its_file(self):
        write(self.main / "demo_assets.toml", 'demo = ["sample"]')
        manifest = write(self.demo / "nested" / "demo_assets.toml", 'demo = ["sample"]')
        with self.assertRaisesRegex(SettingsError, "only an app names demo assets") as caught:
            build_pack.pack_bytes([self.main])
        self.assertIn(str(manifest), str(caught.exception))

    def test_a_manifest_can_select_two_different_demos(self):
        other = self.demo.parent / "other"
        import_file(other, "other.import.toml", "two")
        write_mesh(other / "two.bundle", (8, 3, -7))
        write(self.main / "demo_assets.toml", 'demo = ["sample", "other"]')
        self.assertEqual(contents(build_pack.pack_bytes([self.main])),
                         {"sample": {"one": self.entry}, "other": {"two": to_engine(LIT_MESH, mesh_entry((8, 3, -7)))}})


class TreeTests(unittest.TestCase):
    def test_each_tree_manifest_selects_its_demo_root_packs(self):
        packs = build_pack.pack_bytes([build_pack.DEFAULT_SEARCH])
        manifests = list(build_pack.DEFAULT_SEARCH.rglob("demo_assets.toml"))
        self.assertTrue(manifests)
        for manifest in manifests:
            for name in tomllib.loads(manifest.read_text())["demo"]:
                demo = build_pack.DEMO / name
                roots = build_pack.pack_bytes([demo])
                self.assertTrue(roots, str(demo))
                for root, data in roots.items():
                    with self.subTest(manifest=manifest, root=root):
                        self.assertEqual(packs[root], data)

    def test_the_packs_in_the_tree_pack_and_parse(self):
        packs = build_pack.pack_bytes([build_pack.DEFAULT_SEARCH])
        self.assertTrue(packs)
        parse_directory(build_directory(sorted(packs.items())))
        kinds = {kind for pack in packs.values() for kind, _ in parse_pack(pack).values()}
        self.assertIn(LIT_MESH, kinds)

    def test_each_scene_s_pack_holds_its_entry_every_mesh_it_names_and_its_camera_s_tracks(self):
        packs = build_pack.pack_bytes([build_pack.DEFAULT_SEARCH])
        scenes = [path for path in build_pack.input_files([build_pack.DEFAULT_SEARCH]) if path.name.endswith(build_pack.SCENE)]
        self.assertTrue(scenes, "no scene file found: the tree test would pass for nothing")
        for path in scenes:
            name = scene_name.scene_id(path)
            folder = build_pack.folder_pack(path)  # a folder pack holds the scene under its own name
            pack = name if folder is None else folder.name.removesuffix(build_pack.FOLDER_PACK)
            self.assertIn(pack, packs, f"{path.name} makes no pack")
            entries = parse_pack(packs[pack])
            self.assertEqual(entries[name][0], scene_asset.TYPE)
            scene = scene_asset.decode(entries[name][1])
            self.assertTrue(scene["renderers"], f"{path.name} names no mesh")
            for renderer in scene["renderers"]:
                mesh = renderer["mesh"]
                self.assertIn(mesh, entries, f"{path.name} names mesh {mesh!r}, which its pack does not hold")
                self.assertEqual(entries[mesh][0], LIT_MESH)
            authored = load_scene(path)
            clips = {}
            bound = set()
            for director in scene["directors"]:
                clip_id = director["clip"]
                self.assertIn(clip_id, entries, f"{path.name}: clip {clip_id!r} is absent from its pack")
                kind, clip = entries[clip_id]
                self.assertEqual(kind, tracks_asset.TYPE)
                clips[clip_id] = {(row["path"], row["component"], row["field"]) for row in tracks_asset.decode(clip)[0]}
                start = director["binding_first"]
                bindings = scene["director_bindings"][start:start + director["binding_count"]]
                bound.update((clip_id, row["track"], row["entity"]) for row in bindings)
            for camera in scene["cameras"]:
                camera_path = flight_clip(authored, authored.objects[camera["entity"]])
                if camera_path is None:
                    continue
                animation, role = camera_path
                clip_id = clip_name.clip_id(animation)
                self.assertIn((clip_id, scene_asset.name_hash(role), camera["entity"]), bound,
                              f"{path.name}: camera path has no director binding")
                for field in ("position", "rotation"):
                    self.assertIn((role, tracks_asset.TRANSFORM, field), clips[clip_id],
                                  f"{path.name}: clip {clip_id!r}")


if __name__ == "__main__":
    unittest.main()

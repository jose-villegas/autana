"""The scene-file viewer through the shared harness, using temporary authored assets."""
import csv
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from PIL import Image
import numpy as np

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
sys.path.insert(0, str(TOOLS / "device"))
import framerec  # noqa: E402
from anim_probe import channel, has_compiler, write_camera_clip  # noqa: E402
from gltf import gltf_write
from anim import track_host
from build.c_header import read_define
from r3d import build_pack, mesh_bundle
from r3d.curves.curve_asset import write_curves
from r3d.curves.curve_fit import Curve
from r3d.curves import curve_format
from r3d.import_settings import load_scene  # noqa: E402
from r3d.lit_mesh import write_lit_mesh  # noqa: E402
from r3d.poses import flight_camera  # noqa: E402

SCRIPT = TOOLS / "render/scenes/scene_viewer_render_host.sh"


def write_card(directory, colour):
    """The test scene's one coloured triangle, its import settings and camera clip in `directory`."""
    positions = np.array([[-2, -2, -6], [2, -2, -6], [0, 2, -6]], dtype=float)
    mesh = write_lit_mesh(directory, "card", positions, np.array([colour] * 3), np.array([[0, 1, 2]]), np.array([True]))
    (directory / "card.import.toml").write_text(
        '[source]\npath = "card.obj"\ncredit = "fixture"\n[output]\nname = "card"\n')
    (directory / "card.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    write_camera_clip(directory, reach=2.0)
    return mesh


def write_swap_scene(directory):
    """swap.scene.toml in `directory`: a mesh larger than write_card()'s joins the scene behind it at 0.05 s, and
    at 0.1 s one copy of the card leaves as another comes elsewhere. The camera stands back from the origin,
    where an object's box is before it is first drawn: at the eye it would redraw the whole picture."""
    side = 21
    grid = np.linspace(-2, 2, side)
    positions = np.array([[x, y, -9] for y in grid for x in grid], dtype=float)
    corners = [(row * side) + column for row in range(side - 1) for column in range(side - 1)]
    triangles = np.array([t for c in corners for t in ((c, c + 1, c + side), (c + 1, c + side + 1, c + side))])
    write_lit_mesh(directory, "grid", positions, np.full((len(positions), 3), 90), triangles,
                   np.ones(len(triangles), dtype=bool))
    (directory / "grid.import.toml").write_text(
        '[source]\npath = "card.obj"\ncredit = "fixture"\n[output]\nname = "grid"\n')
    (directory / "joins.keys.toml").write_text('''animation = "joins"
[[tracks]]
track = "grid"
field = "ENTY.enabled"
interp = "step"
keys = [{ t = 0.0, v = 0.0 }, { t = 0.05, v = 1.0 }]
[[tracks]]
track = "leaves"
field = "ENTY.enabled"
interp = "step"
keys = [{ t = 0.0, v = 1.0 }, { t = 0.1, v = 0.0 }]
[[tracks]]
track = "comes"
field = "ENTY.enabled"
interp = "step"
keys = [{ t = 0.0, v = 0.0 }, { t = 0.1, v = 1.0 }]
''')
    (directory / "joins.anim.toml").write_text('source = "joins.keys.toml"\nanimation = "joins"\n')
    scene = directory / "swap.scene.toml"
    scene.write_text('''[[objects]]
name = "grid"
[objects.mesh_renderer]
mesh = "grid.import.toml"
[[objects]]
name = "card"
[objects.mesh_renderer]
mesh = "card.import.toml"
[[objects]]
name = "leaves"
position = [-3.0, 0.0, -1.0]
[objects.mesh_renderer]
mesh = "card.import.toml"
[[objects]]
name = "comes"
position = [3.0, 0.0, -1.0]
[objects.mesh_renderer]
mesh = "card.import.toml"
[[objects]]
name = "camera"
position = [0.0, 0.0, 2.0]
[objects.camera]
half_fov_short_tan = 0.6
near_z = 1.0
background = 0x204080
[objects.director]
timeline = "joins"
play = true
bind = { grid = "grid", leaves = "leaves", comes = "comes" }
''')
    return scene


def add_packed_curve(directory, mesh):
    # Span several raster rows so the LOD tint is visible at the viewer's resolution.
    positions = np.array([[-2.0, 1.6, -5.75], [0.0, 1.61, -5.75], [2.0, 1.6, -5.75]])
    curve = Curve(positions, np.full(len(positions), 0.125), np.tile([0.0, 1.0, 0.0], (len(positions), 1)))
    path = directory / ("card" + mesh_bundle.SUFFIX)
    entries, copies = mesh_bundle.decode(path.read_bytes())
    name = next(name for name, kind, _ in entries if kind == b"LMSH")
    entries.append((name + curve_format.NAME_SUFFIX, curve_format.TYPE, write_curves([curve], mesh.position_scale)))
    path.write_bytes(mesh_bundle.encode(entries, copies))


@unittest.skipUnless(has_compiler(), "needs sh and a C compiler")
class SceneViewer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="scene viewer ")
        cls.root = pathlib.Path(cls.temp.name)
        cls.scene = cls.root / "room.scene.toml"
        mesh = write_card(cls.root, [255, 40, 20])
        add_packed_curve(cls.root, mesh)
        cls.scene.write_text('''[[objects]]
name = "card"
[objects.mesh_renderer]
mesh = "card.import.toml"
[[objects]]
name = "offset"
position = [2.0, 0.0, -1.0]
[objects.mesh_renderer]
mesh = "card.import.toml"
[[objects]]
name = "visitor"
[objects.camera]
half_fov_short_tan = 0.6
near_z = 1.0
background = 0x204080
[[objects]]
name = "camera"
[objects.camera]
half_fov_short_tan = 0.6
near_z = 1.0
background = 0x204080
[objects.director]
timeline = "fly"
wrap = "loop"
play = true
bind = { camera = "camera" }
''')
        cls.out = cls.root / "build"
        build = subprocess.run([shutil.which("sh"), str(SCRIPT), "-o", str(cls.out), "--build-only",
                                "--asset-file", str(cls.scene)], capture_output=True, text=True, timeout=120)
        if build.returncode:
            raise RuntimeError(build.stdout + build.stderr)
        cls.binary = cls.out / ("scene_viewer_render.exe" if os.name == "nt" else "scene_viewer_render")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def render(self, *args, frames=2):
        out = self.root / "probe.bmp"
        out.unlink(missing_ok=True)
        env = dict(os.environ, AUTANA_ASSET_DIR=str(self.out / "assets"))
        count = [] if frames is None else ["--frames", str(frames)]
        run = subprocess.run([str(self.binary), "--scene", "room", *count, "--dt", "100",
                              *args, "-o", str(out)], capture_output=True, text=True, timeout=120, env=env)
        return run, out

    def pixels(self, *args):
        run, out = self.render(*args)
        self.assertEqual(run.returncode, 0, run.stderr)
        with Image.open(out) as image:
            return image.copy()

    def test_packed_curve_knot_state_replays_from_keyframes(self):
        record = self.root / "packed-curves.frec"
        run, _ = self.render("--object", "card", "--curves", "on", "--record-keyframe-every", "1",
                             "--record", str(record))
        self.assertEqual(run.returncode, 0, run.stderr)
        stream = framerec.parse(record.read_bytes())
        # One curve bit precedes three knot bits; the run flags take the second word.
        # The chord's middle knot is skipped.
        inner_knot = 1 << (1 + 1)
        for frame, expected in zip(stream.frames, [0, inner_knot], strict=True):
            self.assertEqual(frame.instances, 1)
            state = next(body for name, body in frame.records if name == "LODSTATE")
            self.assertEqual(struct.unpack("<II", state[-12:-4]), (2, expected))

        env = dict(os.environ, AUTANA_ASSET_DIR=str(self.out / "assets"))
        script = TOOLS / "render/stream_render.sh"
        replay = subprocess.run([shutil.which("sh"), str(script), "--stream", str(record), "--check",
                                 "-o", str(self.root / "packed-curves-replay.bmp")],
                                capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(replay.returncode, 0, replay.stderr[-4000:])
        for frame in stream.frames:
            self.assertIn(f"CHECK {frame.index} SAME", replay.stderr)

    def test_id_capture_uses_saved_picture_orientation(self):
        full = self.pixels('--quarter', '0').size
        squares = []
        for quarter in range(4):
            root = self.root / f'orientation-{quarter}'
            run, path = self.render('--frames', '1', '--quarter', str(quarter), '--view', 'triangles',
                                    '--ids', str(root), '--size', f'{full[0]}x{full[1]}')
            self.assertEqual(run.returncode, 0, run.stderr)
            with Image.open(path) as image:
                pixels = np.asarray(image.convert('RGB'))
                size = image.size
            metadata = json.loads((root / 'entries.json').read_text())
            self.assertEqual((metadata['width'], metadata['height']), size)
            ids = np.fromfile(root / '0000.ids', '<u4').reshape(size[1], size[0])
            np.testing.assert_array_equal(ids == 0, np.all(pixels == pixels[0, 0], axis=-1))
            side = min(size)
            x, y = (size[0] - side) // 2, (size[1] - side) // 2
            square = ids[y:y + side, x:x + side]
            self.assertEqual(set(np.unique(square)), {0, 1, 2})
            for changed in (square[::-1], square[:, ::-1], square.T):
                self.assertFalse(np.array_equal(square, changed))
            for tag in (0, 1, 2):
                colours = np.unique(pixels[ids == tag], axis=0)
                self.assertEqual(len(colours), 1)
            squares.append(square)
        for square in squares[1:]:
            np.testing.assert_array_equal(squares[0], square)

    def test_id_capture_stays_upright_with_panel_output(self):
        images = []
        for panel in ((), ('--panel',)):
            root = self.root / f'panel-ids-{len(panel)}'
            run, _out = self.render('--quarter', '1', '--size', '80x120', '--view', 'triangles',
                                    '--ids', str(root), *panel, frames=1)
            self.assertEqual(run.returncode, 0, run.stderr)
            metadata = json.loads((root / 'entries.json').read_text())
            self.assertEqual((metadata['width'], metadata['height']), (120, 80))
            images.append((root / '0000.ids').read_bytes())
        self.assertEqual(*images)

    def test_id_capture_records_the_drawn_bundle_digest(self):
        import hashlib
        root = self.root / 'digest-ids'
        run, _out = self.render('--view', 'triangles', '--ids', str(root), frames=1)
        self.assertEqual(run.returncode, 0, run.stderr)
        metadata = json.loads((root / 'entries.json').read_text())
        expected = hashlib.sha256((self.root / 'card.bundle').read_bytes()).hexdigest()
        self.assertTrue(metadata['entries'])
        for row in metadata['entries']:
            self.assertEqual((row.get('bundle_sha256'), row.get('texture_sha256')), (expected, None))

    def test_camera_pose_input_matches_logged_poses(self):
        sys.path.insert(0, str(TOOLS / "render"))
        import reference_poses
        poses = self.root / 'probes.txt'
        poses.write_text('size 8 10\nlens 0.7 0.25\npose 0 0 0 0 0 -1\n'
                         'pose 0.1 0.2 0 0.2 0.1 -1\npose 0.2 -0.1 0 -0.1 0.2 -1\n')
        root = self.root / 'probe-ids'
        run, _out = self.render('--frames', '3', '--camera', 'visitor', '--camera-poses', str(poses),
                                '--quarter', '0', '--size', '8x10', '--ids', str(root), '--view', 'triangles')
        self.assertEqual(run.returncode, 0, run.stderr)
        check = reference_poses.checker(root / 'capture', self.root, poses)
        for frame in range(3):
            check(frame, frame)
        metadata = json.loads((root / 'entries.json').read_text())
        self.assertEqual((metadata['width'], metadata['height']), (8, 10))
        self.assertAlmostEqual(metadata['lens'], 0.7)
        self.assertAlmostEqual(metadata['near'], 0.25)
        shifted = self.root / 'shifted.txt'
        lines = poses.read_text().splitlines()
        shifted.write_text('\n'.join(lines[:2] + lines[3:] + lines[2:3]) + '\n')
        with self.assertRaisesRegex(ValueError, 'not at the same pose'):
            reference_poses.checker(root / 'capture', self.root, shifted)(0, 0)

    def test_camera_pose_input_overrides_the_default_path_camera(self):
        sys.path.insert(0, str(TOOLS / "render"))
        import reference_poses
        poses = self.root / 'off-path.txt'
        poses.write_text('size 8 10\nlens 0.7 0.25\npose 0 1 0 0.2 0 -1\n'
                         'pose 0.3 -1 0 -0.2 0.1 -1\npose -0.4 0.5 0.2 0 -0.1 -1\n')
        root = self.root / 'off-path-ids'
        run, _out = self.render('--camera-poses', str(poses), '--quarter', '0', '--size', '8x10',
                                '--ids', str(root), '--view', 'triangles', frames=None)
        self.assertEqual(run.returncode, 0, run.stderr)
        check = reference_poses.checker(root / 'capture', self.root, poses)
        for frame in range(3):
            check(frame, frame)

    def test_camera_pose_input_rejects_a_different_raster_size(self):
        poses = self.root / 'wrong-size.txt'
        poses.write_text('size 8 10\nlens 0.7 0.25\npose 0 0 0 0 0 -1\n')
        run, _out = self.render('--frames', '1', '--camera-poses', str(poses),
                                '--quarter', '0', '--size', '9x10')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('pose size 8x10 differs from render size 9x10', run.stderr)

    def test_camera_pose_count_defaults_to_the_log_and_refuses_an_explicit_mismatch(self):
        poses = self.root / 'pose-count.txt'
        pose = 'pose 0 0 0 0 0 -1\n'
        poses.write_text('size 8 10\nlens 0.7 0.25\n' + pose * 3)
        ids = self.root / 'pose-count-ids'
        args = ('--camera-poses', str(poses), '--quarter', '0', '--size', '8x10',
                '--view', 'triangles', '--ids', str(ids))
        run, _out = self.render(*args, frames=None)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(list(ids.glob('*.ids'))), 3)
        for count in (2, 4):
            with self.subTest(count=count):
                run, _out = self.render(*args, frames=count)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn('--frames differs from pose count', run.stderr)
        run, _out = self.render(*args, '--poses', str(self.root / 'duplicate.csv'), frames=None)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('drop --poses', run.stderr)

    def test_id_capture_frames_match_entry_ranges(self):
        for view in ("triangles", "meshlets", "copies"):
            root = self.root / f"ids-{view}"
            run, _out = self.render("--view", view, "--ids", str(root))
            self.assertEqual(run.returncode, 0, run.stderr)
            metadata = json.loads((root / "entries.json").read_text())
            for frame in range(2):
                ids = np.fromfile(root / f"{frame:04d}.ids", "<u4")
                self.assertEqual(ids.size, metadata["width"] * metadata["height"])
                covered = ids == 0
                for row in metadata["entries"]:
                    if row["frame"] == frame:
                        covered |= (ids >= row["first_id"]) & (ids < row["first_id"] + row["id_count"])
                self.assertTrue(covered.all())
                self.assertTrue((ids != 0).any())
        refused, _out = self.render("--ids", str(self.root / "no-id-view"))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("id attachment", refused.stderr)

    def test_triangle_sizes_source_poses_match_the_runtime_engine_clip_pixels(self):
        clip = write_camera_clip(self.root, name="asymmetric", reach=2.0, degrees=30.0)
        source = self.root / "probe.scene.toml"
        source.write_text(self.scene.read_text().replace('timeline = "fly"',
                                                        'timeline = "asymmetric"'))
        assets = self.root / "probe-assets"
        build_pack.write_packs(assets, build_pack.pack_bytes([source]))
        env = dict(os.environ, AUTANA_ASSET_DIR=str(assets))
        picture = self.root / "runtime.bmp"
        # The tool measures triangles, so the card's curve stays out of the picture.
        runtime = subprocess.run([str(self.binary), "--scene", "probe", "--object", "card", "--quarter", "0",
                                  "--size", "368x448", "--frames", "6", "--dt", "100", "--curves", "off",
                                  "-o", str(picture)],
                                 capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(runtime.returncode, 0, runtime.stderr)
        poses = self.root / "source.poses"
        poses.write_text(track_host.poses(clip, "camera", 100, 368, 448, 0.6, 1.0, until_ms=700))
        frames = self.root / "measured"
        frames.mkdir(exist_ok=True)
        report = TOOLS / "r3d/report_triangle_sizes.sh"
        measured_build = self.root / "triangle-sizes"
        built = subprocess.run([shutil.which("sh"), str(report), "--build-only", "-o", str(measured_build)],
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        binary = pathlib.Path(built.stdout.strip())
        measured = subprocess.run([str(binary), str(assets / "probe.apak"), "card", str(poses),
                                   "--write", str(frames)], capture_output=True, text=True, timeout=120)
        self.assertEqual(measured.returncode, 0, measured.stdout + measured.stderr)
        raw = np.fromfile(frames / "pose_06.raw", dtype="<u2").reshape(448, 368)
        with Image.open(picture) as image:
            pixels = np.asarray(image)
        runtime_mask = np.any(pixels != pixels[0, 0], axis=2)
        measured_mask = raw != 0
        self.assertGreater(np.count_nonzero(measured_mask), 1000)
        np.testing.assert_array_equal(measured_mask, runtime_mask)

    def check_fixture(self, script, output):
        check = TOOLS / "render/tests" / script
        run = subprocess.run([shutil.which("sh"), str(check), "-o", str(self.root / output),
                              "--asset-file", str(self.scene)], capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_provider_path_seek_and_history(self):
        self.check_fixture("check_scene_provider.sh", "provider")

    def test_close_gives_back_the_pack_so_the_same_id_reopens_from_another_folder(self):
        other = self.root / "other"
        other.mkdir(exist_ok=True)
        write_card(other, [20, 220, 40])
        (other / "room.scene.toml").write_text(self.scene.read_text())
        packs_b = other / "assets"
        build_pack.write_packs(packs_b, build_pack.pack_bytes([other / "room.scene.toml"]))
        refused = self.root / "refused"
        refused.mkdir(exist_ok=True)
        pack = bytearray((self.out / "assets" / "room.apak").read_bytes())
        pack[4:8] = (int.from_bytes(pack[4:8], "little") + 1).to_bytes(4, "little")
        (refused / "room.apak").write_bytes(pack)
        env = dict(os.environ, REOPEN_PACKS_A=str(self.out / "assets"), REOPEN_PACKS_B=str(packs_b), REOPEN_OUT_B=str(self.root / "reopen-b.bmp"),
                   REOPEN_PACKS_BAD=str(refused))
        check = TOOLS / "render/tests/check_scene_reopen.sh"
        run = subprocess.run([shutil.which("sh"), str(check), "-o", str(self.root / "reopen"),
                              "--asset-file", str(self.scene)], capture_output=True, text=True, timeout=120,
                             env=env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        fresh = self.root / "fresh-b.bmp"
        straight = subprocess.run([str(self.binary), "--scene", "room", "--frames", "2", "--dt", "100", "-o",
                                   str(fresh)], capture_output=True, text=True, timeout=120,
                                  env=dict(os.environ, AUTANA_ASSET_DIR=str(packs_b)))
        self.assertEqual(straight.returncode, 0, straight.stderr)
        self.assertEqual((self.root / "reopen-b.bmp").read_bytes(), fresh.read_bytes())
        self.assertNotEqual((self.root / "reopen/reopen-a.bmp").read_bytes(), fresh.read_bytes())

    def test_checkpoint_replay_every_view(self):
        self.check_fixture("check_render_checkpoint.sh", "checkpoint")

    def test_camera_cuts_and_view_pose_through_the_library(self):
        build = self.root / "library"
        source = self.root / "directed"
        source.mkdir()
        write_card(source, [255, 40, 20])
        channels = [channel(0, "translation", [0, 1], [(0, 0, 0), (2, 0, 0)]),
                    channel(1, "translation", [0, 1], [(0, 0, 0), (0, 1, 0)])]
        nodes = [{"name": "camera"}, {"name": "card"}]
        (source / "fly.glb").write_bytes(gltf_write.build_glb(nodes, [{"name": "fly", "channels": channels}]))
        room = source / self.scene.name
        room.write_text(self.scene.read_text().replace('camera = "camera" }', 'camera = "camera", card = "card" }'))
        build_pack.write_packs(source, build_pack.pack_bytes([room]))
        swap = self.root / "swap"
        swap.mkdir()
        write_card(swap, [255, 40, 20])
        build_pack.write_packs(swap, build_pack.pack_bytes([write_swap_scene(swap)]))
        generator = ["-G", "Ninja"] if shutil.which("ninja") else []
        for command in (["cmake", "-S", str(TOOLS / "render"), "-B", str(build), *generator, "-DCMAKE_C_COMPILER=gcc",
                         "-DCMAKE_CXX_COMPILER=g++"],
                        ["cmake", "--build", str(build), "--parallel", "4", "--target", "render_library_test"],
                        [str(build / "render_library_test"), str(source), str(swap)]):
            run = subprocess.run(command, capture_output=True, text=True, timeout=600, cwd=self.root)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_every_declared_view_name_is_accepted(self):
        run, _ = self.render("--view", "invalid")
        self.assertNotEqual(run.returncode, 0)
        names = run.stderr.split("--view is ", 1)[1].split(", not ", 1)[0].split(", ")
        count = read_define(TOOLS.parent / "main/render/context/render_context.h", "RENDER_DEBUG_VIEW_COUNT")
        self.assertEqual(len(names), count + 1)
        self.assertEqual(names[0], "shaded")
        for name in names:
            with self.subTest(name=name):
                run, out = self.render("--view", name)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertTrue(out.is_file())

    def test_selected_renderer_is_nonblank_and_has_declared_size(self):
        picture = self.pixels("--object", "card")
        self.assertEqual(picture.size, (448, 368))
        colours = dict((rgb, count) for count, rgb in picture.getcolors(picture.width * picture.height))
        self.assertGreater(colours.get((255, 40, 16), 0), 1000, "fixture triangle was not drawn")

    def test_each_view_differs_from_shaded(self):
        run, _ = self.render("--view", "invalid")
        names = run.stderr.split("--view is ", 1)[1].split(", not ", 1)[0].split(", ")
        shaded = self.pixels("--object", "card", "--view", "shaded")
        for name in names[1:]:
            with self.subTest(name=name):
                run, out = self.render("--object", "card", "--view", name)
                self.assertEqual(run.returncode, 0, run.stderr)
                with Image.open(out) as image:
                    picture = image.copy()
                if "draws the shaded picture" in run.stderr:
                    # A view whose required scene data is missing must draw exactly the shaded picture.
                    self.assertTrue(shaded.tobytes() == picture.tobytes())
                    continue
                # Not assertNotEqual: its failure message would print both frames' bytes.
                self.assertFalse(shaded.tobytes() == picture.tobytes())

    def test_unknown_object_names_it_and_lists_renderers(self):
        run, out = self.render("--object", "missing")
        self.assertNotEqual(run.returncode, 0)
        for word in ("missing", "renderers:", "card", "offset"):
            self.assertIn(word, run.stderr)
        self.assertFalse(out.exists())

    def test_missing_scene_id_names_it(self):
        run, out = self.render("--scene", "absent")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("absent", run.stderr)
        self.assertFalse(out.exists())

    def test_filter_and_repeated_objects_match_authored_render(self):
        authored = self.pixels()
        both = self.pixels("--object", "card", "--object", "offset")
        card = self.pixels("--object", "card")
        self.assertEqual(authored.tobytes(), both.tobytes())
        self.assertNotEqual(authored.tobytes(), card.tobytes())

    def hierarchy_pixels(self, *args):
        """Renders `kid` under `rig` beside an unrelated `other`."""
        source = self.root / "family.scene.toml"
        mesh = '[objects.mesh_renderer]\nmesh = "card.import.toml"\n'
        source.write_text(
            f'[[objects]]\nname = "rig"\n{mesh}'
            f'[[objects]]\nname = "kid"\nparent = "rig"\nposition = [2.0, 0.0, -1.0]\n{mesh}'
            f'[[objects]]\nname = "other"\nposition = [-2.0, 0.0, -1.0]\n{mesh}'
            '[[objects]]\nname = "camera"\n[objects.camera]\nhalf_fov_short_tan = 0.6\nnear_z = 1.0\n'
            'background = 0x204080\n[objects.director]\ntimeline = "fly"\nwrap = "loop"\nplay = true\nbind = { camera = "camera" }\n')
        assets = self.root / "family-assets"
        build_pack.write_packs(assets, build_pack.pack_bytes([source]))
        out = self.root / "family.bmp"
        run = subprocess.run([str(self.binary), "--scene", "family", "--frames", "2", "--dt", "100", *args,
                              "-o", str(out)], capture_output=True, text=True, timeout=120,
                             env=dict(os.environ, AUTANA_ASSET_DIR=str(assets)))
        self.assertEqual(run.returncode, 0, run.stderr)
        with Image.open(out) as image:
            return image.tobytes()

    def test_named_parent_brings_its_children_and_named_child_its_ancestors(self):
        parent = self.hierarchy_pixels("--object", "rig")
        self.assertEqual(parent, self.hierarchy_pixels("--object", "kid"))
        self.assertEqual(parent, self.hierarchy_pixels("--object", "rig", "--object", "kid"))
        self.assertNotEqual(parent, self.hierarchy_pixels("--object", "other"))
        self.assertNotEqual(parent, self.hierarchy_pixels())

    def test_camera_time_and_resolution_change_pixels(self):
        first = self.pixels("--object", "card")
        later = self.pixels("--object", "card", "--frames", "5")
        small = self.pixels("--object", "card", "--size", "80x64")
        self.assertNotEqual(first.tobytes(), later.tobytes())
        self.assertEqual(small.size, first.size)
        self.assertNotEqual(first.tobytes(), small.tobytes())

    def test_small_fill_ceiling_range(self):
        maximum = read_define(TOOLS.parent / "main/render/settings/render_settings.h", "SMALL_FILL_CEILING_MAX")
        for ceiling in (0, maximum):
            with self.subTest(ceiling=ceiling):
                run, _ = self.render("--set", f"render.small_fill.ceiling={ceiling}")
                self.assertEqual(run.returncode, 0, run.stderr)
        for ceiling in (maximum + 1, 255, -1):
            with self.subTest(ceiling=ceiling):
                run, _ = self.render("--set", f"render.small_fill.ceiling={ceiling}")
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("render.small_fill.ceiling", run.stderr)

    def test_unknown_camera_and_invalid_options_fail(self):
        for args, word in ((["--camera", "absent"], "absent"), (["--view", "invalid"], "invalid"),
                           (["--size", "80x64junk"], "--size"), (["--curves", "yes"], "--curves"),
                           (["--object"], "needs a value")):
            with self.subTest(args=args):
                run, _ = self.render(*args)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(word, run.stderr)

    def test_panel_portrait_and_video_share_harness_options(self):
        for args in (("--panel",), ("--quarter", "0")):
            self.assertEqual(self.pixels(*args).size, (368, 448))
        video = self.root / "clip.avi"
        self.pixels("--object", "card", "--video", str(video))
        # Every size and index offset render_video.c counted matches the bytes it wrote.
        check = subprocess.run([sys.executable, str(TOOLS / "render/check_avi.py"), str(video)],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        with open(str(video) + ".poses.csv") as handle:
            poses = list(csv.DictReader(handle))
        # The video's two frames, where they stood: the rows --poses writes for the same run.
        logged = self.root / "logged.csv"
        self.pixels("--object", "card", "--poses", str(logged))
        with open(logged) as handle:
            self.assertEqual(poses, list(csv.DictReader(handle)))
        self.assertEqual([pose["frame"] for pose in poses], ["0", "1"])
        run, _ = self.render("--video", str(video), "--poses", str(logged))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("drop --poses", run.stderr)

    def test_wrapper_build_only_uses_the_requested_directory_and_never_renders(self):
        out = self.root / "build only"
        wrapper = TOOLS / "render/scene_viewer.sh"
        done = subprocess.run([shutil.which("sh"), str(wrapper), str(self.scene), "--build-only", "-o", str(out)],
                              cwd=self.root, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        binary = out / self.binary.name
        self.assertTrue(binary.is_file())
        self.assertEqual(done.stdout.replace("\\", "/").splitlines(), ["built " + binary.as_posix()])
        self.assertFalse(list(out.rglob("*.bmp")))
        self.assertFalse((self.root / "out.bmp").exists())

    def test_wrapper_builds_the_pack_from_a_scene_outside_the_repository(self):
        target = self.root / "wrapper.bmp"
        wrapper = TOOLS / "render/scene_viewer.sh"
        env = dict(os.environ, AUTANA_ASSET_DIR=str(self.root / "absent"))
        run = subprocess.run([shutil.which("sh"), str(wrapper), self.scene.name, "--object", "card",
                              "--frames", "2", "-o", str(target)], cwd=self.root, env=env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        with Image.open(target) as image:
            self.assertEqual(image.size, (448, 368))
            self.assertGreater(dict((rgb, count) for count, rgb in image.getcolors(448 * 368)).get((255, 40, 16), 0),
                               1000)

    def test_poses_follow_the_camera_one_row_per_frame(self):
        rows = self.root / "poses.csv"
        run, _ = self.render("--poses", str(rows), "--frames", "3")
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(rows) as handle:
            poses = list(csv.DictReader(handle))
        self.assertEqual([pose["ms"] for pose in poses], ["0", "100", "200"])
        self.assertNotEqual([poses[0][axis] for axis in ("px", "py", "pz")],
                            [poses[2][axis] for axis in ("px", "py", "pz")])
        for pose in poses:
            self.assertAlmostEqual(float(np.linalg.norm([float(pose[q]) for q in ("qx", "qy", "qz", "qw")])), 1.0,
                                   places=5)

    def test_default_camera_is_the_first_on_a_path_as_the_tools_sample(self):
        # The fixture's first camera, "visitor", stands still; the flight is the second, as in a scene whose fits
        # train over a region. A flythrough render and the poses the tools sample must agree on the camera.
        def poses(*args):
            rows = self.root / "default-poses.csv"
            run, _ = self.render("--poses", str(rows), "--frames", "3", *args)
            self.assertEqual(run.returncode, 0, run.stderr)
            with open(rows) as handle:
                return list(csv.DictReader(handle))
        scene = load_scene(self.scene)
        camera, _ = flight_camera(scene)
        named = camera.name
        self.assertEqual(poses(), poses("--camera", named))

    def test_packer_replaces_a_scratch_mesh_for_one_render_only(self):
        scratch = self.root / "scratch mesh"
        scratch.mkdir()
        positions = np.array([[-2, -2, -6], [2, -2, -6], [0, 2, -6]], dtype=float)
        write_lit_mesh(scratch, "replacement", positions, np.array([[16, 40, 255]] * 3),
                       np.array([[0, 1, 2]]), np.array([True]))
        original = (self.root / "card.bundle").read_bytes()
        out = self.root / "replacement host"
        built = subprocess.run([sys.executable, str(TOOLS / "r3d/build_pack.py"), "-o", str(out / "assets"),
                                str(self.scene), "--replace", f"card={scratch / 'replacement.bundle'}"],
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(built.returncode, 0, built.stderr)
        target = out / "frame.bmp"
        env = dict(os.environ, AUTANA_ASSET_DIR=str(out / "assets"))
        rendered = subprocess.run([str(self.binary), "--scene", "room",
                                   "--object", "card", "--frames", "2", "-o", str(target)],
                                  env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        with Image.open(target) as image:
            self.assertGreater(dict((rgb, count) for count, rgb in image.getcolors(448 * 368)).get((16, 40, 255), 0),
                               1000)
        self.assertEqual((self.root / "card.bundle").read_bytes(), original)

        original_run, original_frame = self.render("--object", "card")
        self.assertEqual(original_run.returncode, 0, original_run.stderr)
        with Image.open(original_frame) as image:
            self.assertGreater(dict((rgb, count) for count, rgb in image.getcolors(448 * 368)).get((255, 40, 16), 0), 1000)

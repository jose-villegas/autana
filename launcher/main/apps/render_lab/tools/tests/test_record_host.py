"""A host render's --record, read back by launcher/tools/device/framerec.py.

    python -m unittest discover -s launcher/main/apps/render_lab/tools/tests

Builds the render lab's host renderer once, records its scenes and parses
each stream: one FRAME per frame drawn, a keyframe every keyframe_every
frames carrying a MESH for every drawn mesh and naming its packs (a scene's
resident copies of pack meshes by the entries they copy), a CHECK
for each keyframe, POSE between keyframes while the herd animates, and a
DYNMESH every frame the water rebuilds its surface.
"""
import math
import os
import pathlib
import re
import shutil
import subprocess
import struct
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[6]
sys.path.insert(0, str(ROOT / "launcher/tools/device"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import framerec  # noqa: E402
import host_render
from render.host_build import build_host  # noqa: E402

# Two keyframe intervals and one frame: the third keyframe is the last frame.
FRAMES = 61
BUDGET_TRIANGLES = 1200
RECORDED = {
    "herd": ["--scene", "herd-8"],
    "water": ["--quarter", "0", "--scene", "water", "--console", "0:water tour"],
    "sponza": ["--scene", "sponza"],
    "budget": ["--scene", "sponza", "--set", f"render.lod_triangle_budget={BUDGET_TRIANGLES}"],
    # Built meshes whose curves and texturing the app adds, and feet contact shadows.
    "curves": ["--scene", "stress-curve-cables"],
    "textured": ["--scene", "stress-textured"],
    "foliage": ["--scene", "stress-foliage-near"],
    "contacts": ["--scene", "capybara-sponza"],
    # A held camera: settle refines quiet rows between keyframes.
    "held": ["--scene", "stress-curve-dense"],
    # The scene with the most texture tints.
    "tints": ["--scene", "bistro", "--set", "render_lab.textures=1"],
}
BUILT_DATA = ("curves", "textured", "foliage", "contacts", "held")


class RecordHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = pathlib.Path(tempfile.mkdtemp(prefix="record_host_"))
        cls.out.mkdir(parents=True, exist_ok=True)
        cls.binary = host_render.build_render_lab_host(cls.out)
        cls.streams, cls.logs = {}, {}
        for name, args in RECORDED.items():
            path = cls.out / (name + ".frec")
            run = subprocess.run([str(cls.binary), "--no-hud", "--frames", str(FRAMES), "--record", str(path), "-o",
                                  str(cls.out / (name + ".bmp")), *args], capture_output=True, text=True,
                                 timeout=600, cwd=cls.out)
            cls.logs[name] = run.stderr
            if run.returncode == 0:
                cls.streams[name] = framerec.parse(path.read_bytes())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def stream(self, name):
        self.assertTrue(name in self.streams, self.logs.get(name, "")[-2000:])
        return self.streams[name]

    def test_stream_replay_matches_every_check(self):
        script = ROOT / "launcher/tools/render/stream_render.sh"
        binary = build_host(script, self.out / "replay")
        env = dict(os.environ, AUTANA_ASSET_DIR=str(self.out / "assets"))
        for name in RECORDED:
            with self.subTest(scene=name):
                stream = self.stream(name)
                run = subprocess.run([str(binary), "--stream", str(self.out / (name + ".frec")),
                                      "--check", "--quarter", "0" if name == "water" else "1",
                                      "-o", str(self.out / (name + "-replay.bmp"))],
                                     capture_output=True, text=True, timeout=600, env=env)
                self.assertEqual(run.returncode, 0, run.stderr[-4000:])
                matched = re.findall(r"CHECK (\d+) SAME", run.stderr)
                self.assertEqual([int(i) for i in matched], sorted(stream.checks), run.stderr[-4000:])

        with self.subTest(scene="procedural curves"):
            path = self.out / "curve-cables.frec"
            captured = subprocess.run(
                [str(self.binary), "--scene", "stress-curve-cables", "--no-hud", "--frames", "1",
                 "--record", str(path), "-o", str(self.out / "curve-cables.bmp")],
                capture_output=True, text=True, timeout=600, env=env)
            self.assertEqual(captured.returncode, 0, captured.stderr[-4000:])
            replayed = subprocess.run(
                [str(binary), "--stream", str(path), "--frames", "1",
                 "-o", str(self.out / "curve-cables-replay.bmp")],
                capture_output=True, text=True, timeout=600, env=env)
            self.assertEqual(replayed.returncode, 0, replayed.stderr[-4000:])

        data = bytearray((self.out / "herd.frec").read_bytes())
        at = 0
        while at < len(data):
            kind, length = framerec.HEAD.unpack_from(data, at)
            body = at + framerec.HEAD.size
            if kind == framerec.RECORD_TYPES["CHECK"]:
                index, width, height, crc = framerec.CHECK.unpack_from(data, body)
                data[body:body + framerec.CHECK.size] = framerec.CHECK.pack(index, width, height, crc ^ 1)
                break
            at = body + length
        changed = self.out / "wrong-check.frec"
        changed.write_bytes(data)
        run = subprocess.run([str(binary), "--stream", str(changed), "--check", "--frames", "1",
                              "-o", str(self.out / "wrong-check.bmp")],
                             capture_output=True, text=True, env=env, timeout=600)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("CHECK 0 DIFFERS", run.stderr)

    def replay(self, path, *args):
        binary = build_host(ROOT / "launcher/tools/render/stream_render.sh", self.out / "replay")
        return subprocess.run([str(binary), "--stream", str(path), "--quarter", "1", "-o",
                               str(path.with_suffix(".bmp")), *args],
                              capture_output=True, text=True, timeout=600,
                              env=dict(os.environ, AUTANA_ASSET_DIR=str(self.out / "assets")))

    def test_replay_merges_tints_as_far_as_the_stream_says(self):
        self.stream("tints")
        data = bytearray((self.out / "tints.frec").read_bytes())
        at = tinted = 0
        while at < len(data):
            kind, length = framerec.HEAD.unpack_from(data, at)
            body = at + framerec.HEAD.size
            if kind == framerec.RECORD_TYPES["MESH"]:
                *fields, merged = framerec.MESH.unpack_from(data, body)
                if merged < 0:
                    framerec.MESH.pack_into(data, body, *fields, 1e30)
                    tinted += 1
            at = body + length
        self.assertGreater(tinted, 0)
        path = self.out / "tints-merged.frec"
        path.write_bytes(data)
        self.assertIn("DIFFERS", self.replay(path, "--check").stderr)

    def from_keyframe(self, name, keep=lambda kind: True):
        """The stream's header, then its frames from its second keyframe on, records `keep` passes."""
        data = (self.out / (name + ".frec")).read_bytes()
        start = next(f.index for f in self.stream(name).frames if f.keyframe and f.index > 0)
        _, length = framerec.HEAD.unpack_from(data, 0)
        out = bytearray(data[:framerec.HEAD.size + length])
        for frame in self.stream(name).frames:
            if frame.index < start:
                continue
            rows = [(kind, body) for kind, body in frame.records if keep(framerec.RECORD_TYPES.get(kind, kind))]
            payload = b"".join(framerec.HEAD.pack(framerec.RECORD_TYPES.get(kind, kind), len(body)) + body
                               for kind, body in rows)
            head = framerec.FRAME.pack(frame.index, frame.dt_ms, frame.flags, frame.instances, frame.batches,
                                       len(payload))
            out += framerec.HEAD.pack(framerec.RECORD_TYPES["FRAME"], len(head)) + head + payload
        return start, bytes(out)

    def test_a_stream_cut_at_a_keyframe_needs_nothing_before_it(self):
        for name in BUILT_DATA:
            with self.subTest(scene=name):
                start, data = self.from_keyframe(name)
                path = self.out / (name + "-cut.frec")
                path.write_bytes(data)
                run = self.replay(path, "--check")
                self.assertEqual(run.returncode, 0, run.stderr[-4000:])
                matched = [int(i) for i in re.findall(r"CHECK (\d+) SAME", run.stderr)]
                self.assertEqual(matched, [i for i in sorted(self.stream(name).checks) if i >= start])

    def test_a_dynmesh_naming_curves_the_stream_lacks_is_refused(self):
        _, data = self.from_keyframe("curves", lambda kind: kind != framerec.RECORD_TYPES["CURVES"])
        path = self.out / "curves-lost.frec"
        path.write_bytes(data)
        run = self.replay(path)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("names unknown CURVES", run.stderr)

    def test_keyframe_carries_pre_draw_lod_state(self):
        for name in ("herd", "sponza", "budget"):
            for frame in self.stream(name).frames:
                if frame.keyframe:
                    records = [body for kind, body in frame.records if kind == "LODSTATE"]
                    self.assertEqual(len(records), 1, (name, frame.index))
                    phase, tolerance = struct.unpack_from("<If", records[0])
                    self.assertEqual(phase, frame.index, (name, frame.index))
                    if name == "budget" and frame.index > 0:
                        self.assertGreater(tolerance, 0)

    def test_each_drawn_frame_is_recorded_and_none_dropped(self):
        for name in RECORDED:
            with self.subTest(scene=name):
                stream = self.stream(name)
                self.assertEqual([f.index for f in stream.frames], list(range(FRAMES)))
                self.assertIn(f"frames={FRAMES} dropped=0", self.logs[name])
                self.assertFalse(any(f.flags & framerec.AFTER_DROP for f in stream.frames))

    def test_every_keyframe_carries_a_mesh_for_each_drawn_mesh_and_names_its_packs(self):
        for name in RECORDED:
            with self.subTest(scene=name):
                stream = self.stream(name)
                every = stream.header["keyframe_every"]
                keyframes = [f for f in stream.frames if f.keyframe]
                self.assertEqual([f.index for f in keyframes], list(range(0, FRAMES, every)))
                self.assertEqual(len(keyframes), math.ceil(FRAMES / every))
                for f in keyframes:
                    meshes = [framerec.decode_mesh(body) for kind, body in f.records if kind == "MESH"]
                    self.assertEqual(sorted(m["index"] for m in meshes), list(range(f.instances + f.batches)))
                    named = {framerec.PACK.unpack(body)[0] for kind, body in f.records if kind == "PACK"}
                    used = {m["positions"][0] for m in meshes} - {0xFF}
                    self.assertEqual(named, used)

    def test_a_scene_s_resident_meshes_are_named_by_the_pack_entries_they_copy(self):
        meshes = [framerec.decode_mesh(body) for kind, body in self.stream("sponza").frames[0].records
                  if kind == "MESH"]
        self.assertTrue(meshes)
        for m in meshes:
            with self.subTest(mesh=m["index"]):
                self.assertNotEqual(m["positions"][0], 0xFF)
                self.assertNotEqual(m["colours"][0], 0xFF)
                if m["kind"] == "BATCH":
                    self.assertNotEqual(m["batch"][0], 0xFF)

    def test_each_keyframe_s_picture_is_hashed(self):
        for name in RECORDED:
            with self.subTest(scene=name):
                stream = self.stream(name)
                self.assertEqual(sorted(stream.checks), [f.index for f in stream.frames if f.keyframe])

    def test_the_herd_s_poses_and_the_water_s_surface_ride_between_keyframes(self):
        between = [f for f in self.stream("herd").frames if not f.keyframe]
        self.assertTrue(any(kind == "POSE" for f in between for kind, _ in f.records))
        water = self.stream("water").frames
        self.assertTrue(all(any(kind == "DYNMESH" for kind, _ in f.records) for f in water))


if __name__ == "__main__":
    unittest.main()

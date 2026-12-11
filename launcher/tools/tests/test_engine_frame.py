"""Asset-pack entries cross the source-to-engine boundary once."""

import contextlib
import io
import math
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from anim import tracks_asset
from asset.engine_frame import INT16_MIN, POSITION, to_engine
from gltf import gltf_write
from r3d import build_pack, mesh_asset, scene_asset, sh_probe_asset as sh
from r3d.curves import curve_format
from r3d.import_settings import load_scene
from r3d.gltf_skin import mat_from_trs, transform_vector
from test_copy_batches import rotation
from test_r3d_import import renderer, write_import

POINT = (2, 3, -7)
NORMAL = (0.0, 0.0, -1.0)
UNIT_SCALE = (1.0, 1.0, 1.0)
ORIGIN = (0.0, 0.0, 0.0)
MIRROR = (1.0, 1.0, -1.0, 1.0)


def mesh_entry(point=POINT, points=None, position_scale=1):
    points = [point] if points is None else points
    positions = b"".join(POSITION.pack(*p) for p in points)
    colors_at = mesh_asset.BLOB_HEADER.size + len(positions) + (-len(positions) % 4)
    colors = bytes([255] * len(points) * 3)
    cluster_at = colors_at + len(colors) + (-len(colors) % 4)
    node_at = cluster_at + len(points) * mesh_asset.CLUSTER.size
    header = mesh_asset.BLOB_HEADER.pack(len(points), 0, len(points), len(points), position_scale, mesh_asset.BLOB_HEADER.size,
                                        colors_at, 0, cluster_at, node_at, 0, 0)
    boxes = [(p[0] - 1, p[1] - 1, p[2], p[0] + 2, p[1] + 2, p[2] + 1) for p in points]
    cluster = b"".join(mesh_asset.CLUSTER.pack(i, 1, 0, 0, *box, 0, 0) for i, box in enumerate(boxes))
    node = b"".join(mesh_asset.NODE.pack(*box, i, 1, 1) for i, box in enumerate(boxes))
    return header + positions + bytes(-len(positions) % 4) + colors + bytes(-len(colors) % 4) + cluster + node


def transform_track(field, root):
    """A linear two-key vec3 track of the probe node's transform `field`."""
    return {"path": "probe", "component": tracks_asset.TRANSFORM, "field": field, "type": tracks_asset.VALUE_VEC3,
            "root": root, "name": f"probe:TRNS.{field}", "times": [0.0, 1.0],
            "values": [(2.0, 3.0, 4.0), (5.0, 6.0, 7.0)], "interpolation": "LINEAR", "quaternion": False}


class EngineFrameTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = pathlib.Path(self.folder.name)

    def test_packed_point_and_bounds_are_mirrored_without_reordering(self):
        source = self.root / "probe.mesh"
        raw = mesh_entry()
        source.write_bytes(raw)
        kind = mesh_asset.TYPE
        converted = build_pack.to_engine(kind, raw)
        self.assertEqual(kind, mesh_asset.TYPE)
        header = mesh_asset.BLOB_HEADER.unpack_from(converted)
        self.assertEqual(POSITION.unpack_from(converted, header[5]), (2, 3, 7))
        self.assertEqual(mesh_asset.CLUSTER.unpack_from(converted, header[8])[4:10], (1, 2, 6, 4, 5, 7))
        self.assertEqual(mesh_asset.NODE.unpack_from(converted, header[9])[:6], (1, 2, 6, 4, 5, 7))
        self.assertEqual(converted[:mesh_asset.BLOB_HEADER.size], raw[:mesh_asset.BLOB_HEADER.size])
        self.assertEqual(source.read_bytes(), raw)
        self.assertEqual(build_pack.to_engine(kind, converted), raw)

    def test_probe_grid_flips_along_z_with_the_standard_library_only(self):
        dims, origin, spacing = (2, 1, 3), (1.0, 2.0, 3.0), (0.5, 1.0, 2.0)
        count, record = math.prod(dims), sh.COEFFICIENTS * sh.CHANNELS
        values = [probe * record + slot + 1 for probe in range(count) for slot in range(record)]
        inside = [1, 0, 0, 1, 1, 0]
        mask = sum(bit << index for index, bit in enumerate(inside)).to_bytes(1, "little")
        raw = (sh.HEADER.pack(sh.VERSION, sh.SH_PROBES_FLAG_INSIDE_MASK, *origin, *spacing, 1.0, *dims)
               + b"".join(sh.RECORD.pack(*values[i * record:(i + 1) * record]) for i in range(count)) + mask)
        with mock.patch.dict(sys.modules, {"numpy": None}):
            converted = to_engine(sh.TYPE, raw)
        _, _, moved, _, _, _, mask_at = sh.layout(converted)
        self.assertEqual(moved, (1.0, 2.0, -(3.0 + 2 * 2.0)))
        z_row = 1 + sh.L1_AXES.index(2)
        for z in range(dims[2]):
            for x in range(dims[0]):
                target, source = z * dims[0] + x, (dims[2] - 1 - z) * dims[0] + x
                expected = [value * (-1 if slot // sh.CHANNELS == z_row else 1)
                            for slot, value in enumerate(values[source * record:(source + 1) * record])]
                self.assertEqual(list(sh.RECORD.unpack_from(converted, sh.HEADER.size + target * sh.RECORD.size)), expected)
                self.assertEqual(converted[mask_at] >> target & 1, inside[source])
        self.assertEqual(build_pack.to_engine(sh.TYPE, converted), raw)

    def test_probe_coefficient_with_no_mirrored_int16_is_refused(self):
        values = [0] * (sh.COEFFICIENTS * sh.CHANNELS)
        values[(1 + sh.L1_AXES.index(2)) * sh.CHANNELS] = INT16_MIN
        raw = sh.HEADER.pack(sh.VERSION, 0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0, 1, 1, 1) + sh.RECORD.pack(*values)
        with self.assertRaisesRegex(ValueError, "int16"):
            to_engine(sh.TYPE, raw)

    def test_curve_knots_and_boxes_are_mirrored_without_reordering(self):
        knots = [(*POINT, 4, 0x1234), (5, 6, 8, 2, 0x5678)]
        box = (1, 2, -8, 6, 7, 9)
        raw = (curve_format.HEADER.pack(1, len(knots), 0, 0) + curve_format.CURVE.pack(0, len(knots), *box)
               + b"".join(curve_format.KNOT.pack(*knot) for knot in knots))
        converted = build_pack.to_engine(curve_format.TYPE, raw)
        at = curve_format.HEADER.size + curve_format.CURVE.size
        self.assertEqual(curve_format.CURVE.unpack_from(converted, curve_format.HEADER.size), (0, 2, 1, 2, -9, 6, 7, 8))
        self.assertEqual([curve_format.KNOT.unpack_from(converted, at + i * curve_format.KNOT.size) for i in range(2)],
                         [(2, 3, 7, 4, 0x1234), (5, 6, -8, 2, 0x5678)])
        self.assertEqual(build_pack.to_engine(curve_format.TYPE, converted), raw)

    def test_unrepresentable_mirror_is_rejected(self):
        source = self.root / "probe.mesh"
        source.write_bytes(mesh_entry((2, 3, INT16_MIN)))
        with self.assertRaisesRegex(ValueError, "int16"):
            build_pack.to_engine(mesh_asset.TYPE, source.read_bytes())

    def test_unrepresentable_entry_is_a_named_usage_error(self):
        source = self.root / "probe.bundle"
        write_mesh(source, (2, 3, INT16_MIN))
        error = io.StringIO()
        with mock.patch.object(build_pack, "pack_jobs", return_value=({"probe": {"probe": source}}, {})), \
                contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as caught:
            build_pack.main([str(self.root), "-o", str(self.root / "packs")])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("probe", error.getvalue())
        self.assertIn("int16", error.getvalue())
        self.assertNotIn("Traceback", error.getvalue())

    def test_scene_placement_is_mirror_matrix_mirror(self):
        source = self.root / "probe.scene.toml"
        write_import(self.root)
        source.write_text('[[objects]]\nname = "camera"\nposition = [2, 3, -7]\n'
                          'rotation = [15, 25, 35]\n[objects.camera]\nhalf_fov_short_tan = 1\nnear_z = 1\n' + renderer())
        with source.open("a") as file:
            file.write('[[objects]]\nname = "other"\nposition = [-5, 8, 11]\nrotation = [-20, 40, 10]\n'
                       '[objects.camera]\nhalf_fov_short_tan = 1\nnear_z = 1\n')
        original = scene_asset.decode(scene_asset.bake(source))["entities"]
        _, _, entry = build_pack.pack_entry("probe", source)
        converted = scene_asset.decode(entry)["entities"]
        self.assertGreaterEqual(len(converted), 2)
        for before, after in zip(original, converted):
            self.assertEqual(after["position"], [v * sign for v, sign in zip(before["position"], MIRROR)])
            for row in range(3):
                for column in range(3):
                    self.assertEqual(after["matrix"][row][column],
                                     MIRROR[row] * before["matrix"][row][column] * MIRROR[column])

    def test_batch_copies_are_mirror_placement_mirror(self):
        # Turned about every axis and off every axis, so a row left in the source frame shows.
        source = self.root / "probe.scene.toml"
        write_import(self.root)
        source.write_text(renderer())
        scene = load_scene(source)
        rows = []
        for i, (axis, angle) in enumerate((((1, 0, 0), 0.7), ((0, 1, 0), -2.1), ((0.6, 0, 0.8), 2.9))):
            rows.append({"name": f"c{i}", "mesh": "mesh", "matrix": rotation(axis, angle), "position": [1.0 + i, -2.0 * i, 3.0 + 4 * i],
                         "colour_set": 0})
        source_entry = scene_asset.encode(build_pack.expand_copies(scene, {"mesh": rows}))
        before = scene_asset.decode(source_entry)["batches"][0]["copies"]
        after = scene_asset.decode(to_engine(scene_asset.TYPE, source_entry))["batches"][0]["copies"]
        for (matrix, position, _), (mirrored, moved, _) in zip(before, after):
            for axis in range(3):
                self.assertAlmostEqual(moved[axis], MIRROR[axis] * position[axis], places=5)
                for column in range(3):
                    self.assertAlmostEqual(mirrored[axis][column], MIRROR[axis] * matrix[axis][column] * MIRROR[column],
                                           places=5)

    def test_cubic_translation_and_rotation_tangents_are_mirrored(self):
        channels = [
            {"node": 0, "path": "translation", "times": [0.0], "interpolation": "CUBICSPLINE",
             "values": [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0), (7.0, 8.0, 9.0)]},
            {"node": 0, "path": "rotation", "times": [0.0], "interpolation": "CUBICSPLINE",
             "values": [(1.0, 2.0, 3.0, 4.0), (0.0, 0.0, 0.0, 1.0), (5.0, 6.0, 7.0, 8.0)]}]
        glb = self.root / "probe.glb"
        glb.write_bytes(gltf_write.build_glb([{"name": "camera"}], [{"name": "turn", "channels": channels}]))
        clip = self.root / "probe.anim.toml"
        clip.write_text('source = "probe.glb"\nanimation = "turn"\n')
        original, duration = tracks_asset.decode(tracks_asset.bake(clip))
        _, _, converted = build_pack.pack_entry("probe", clip)
        tracks, engine_duration = tracks_asset.decode(converted)
        self.assertEqual(duration, engine_duration)
        for source, actual, signs in zip(original, tracks, (MIRROR[:3], (-1, -1, 1, 1))):
            self.assertEqual(actual["times"], source["times"])
            self.assertEqual(actual["interpolation"], source["interpolation"])
            self.assertEqual(actual["values"], [tuple(v * s for v, s in zip(row, signs))
                                                for row in source["values"]])

    def test_every_mesh_row_and_representable_minimum_are_mirrored(self):
        points = [POINT, (5, -9, INT16_MIN + 1), (-4, 8, 12)]
        source = self.root / "rows.mesh"
        source.write_bytes(mesh_entry(points=points))
        converted = build_pack.to_engine(mesh_asset.TYPE, source.read_bytes())
        header = mesh_asset.BLOB_HEADER.unpack_from(converted)
        for index, point in enumerate(points):
            expected = (point[0], point[1], -point[2])
            self.assertEqual(POSITION.unpack_from(converted, header[5] + index * POSITION.size), expected)
            box = (point[0] - 1, point[1] - 1, -point[2] - 1, point[0] + 2, point[1] + 2, -point[2])
            self.assertEqual(mesh_asset.CLUSTER.unpack_from(converted, header[8] + index * mesh_asset.CLUSTER.size)[4:10],
                             box)
            self.assertEqual(mesh_asset.NODE.unpack_from(converted, header[9] + index * mesh_asset.NODE.size)[:6],
                             box)

    def test_scale_track_is_unchanged(self):
        entry = tracks_asset.encode([transform_track("scale", tracks_asset.ROOT_SCENE)], 1000)
        self.assertEqual(build_pack.to_engine(tracks_asset.TYPE, entry), entry)

    def test_skeleton_clip_joint_transforms_are_mirrored_and_root_and_ground_speed_kept(self):
        tracks = []
        for field, kind, values, signs in (
                ("position", tracks_asset.VALUE_VEC3, [(2.0, 3.0, 4.0), (5.0, 6.0, 7.0)], MIRROR[:3]),
                ("rotation", tracks_asset.VALUE_QUAT, [(0.5, 0.5, 0.5, 0.5)] * 2, (-1, -1, 1, 1))):
            tracks.append(dict(path="joint/child", component=tracks_asset.TRANSFORM, field=field, type=kind,
                               name=f"joint/child:TRNS.{field}", root=tracks_asset.ROOT_SKELETON, times=[0.0, 1.0], values=values,
                               interpolation="LINEAR", quaternion=field == "rotation"))
        ground_mm_s = 800
        entry = tracks_asset.encode(tracks, 1000, tracks_asset.ROOT_SKELETON, ground_mm_s)
        converted = build_pack.to_engine(tracks_asset.TYPE, entry)
        actual, duration = tracks_asset.decode(converted)
        self.assertEqual(duration, 1000)
        self.assertEqual(tracks_asset.HEADER.unpack_from(converted)[-1], ground_mm_s)
        for before, after, signs in zip(tracks, actual, (MIRROR[:3], (-1, -1, 1, 1))):
            self.assertEqual(after["root"], tracks_asset.ROOT_SKELETON)
            self.assertEqual(after["path"], before["path"])
            self.assertEqual(after["values"], [tuple(v * s for v, s in zip(row, signs)) for row in before["values"]])
        self.assertEqual(build_pack.to_engine(tracks_asset.TYPE, converted), entry)

    def packed_rotation(self, rotation):
        channel = {"node": 0, "path": "rotation", "times": [0.0], "values": [rotation]}
        glb = self.root / "probe.glb"
        glb.write_bytes(gltf_write.build_glb([{"name": "camera"}], [{"name": "turn", "channels": [channel]}]))
        clip = self.root / "probe.anim.toml"
        clip.write_text('source = "probe.glb"\nanimation = "turn"\n')
        _, kind, converted = build_pack.pack_entry("probe", clip)
        self.assertEqual(kind, tracks_asset.TYPE)
        tracks, _ = tracks_asset.decode(converted)
        return tracks[0]["values"][0]

    def test_quaternion_rotation_is_mirror_matrix_mirror(self):
        for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            for angle in (0.3, 1.2, -2.1):
                rotation = (*[a * math.sin(angle / 2) for a in axis], math.cos(angle / 2))
                converted = self.packed_rotation(rotation)
                original = mat_from_trs(ORIGIN, rotation, UNIT_SCALE)
                actual = mat_from_trs(ORIGIN, converted, UNIT_SCALE)
                for row in range(4):
                    for column in range(4):
                        self.assertAlmostEqual(actual[row * 4 + column],
                                               MIRROR[row] * original[row * 4 + column] * MIRROR[column], places=6)

    def test_camera_forward_is_mirrored_gltf_minus_z(self):
        rotation = (0.0, math.sin(0.4), 0.0, math.cos(0.4))
        engine_matrix = mat_from_trs(ORIGIN, self.packed_rotation(rotation), UNIT_SCALE)
        gltf_matrix = mat_from_trs(ORIGIN, rotation, UNIT_SCALE)
        engine_forward = transform_vector(engine_matrix, (0.0, 0.0, 1.0))
        source_forward = transform_vector(gltf_matrix, NORMAL)
        for actual, source, sign in zip(engine_forward, source_forward, MIRROR):
            self.assertAlmostEqual(actual, source * sign)


if __name__ == "__main__":
    unittest.main()


def write_mesh(path, point=POINT, name=None):
    from r3d import mesh_bundle, mesh_asset
    path.write_bytes(mesh_bundle.encode([(name or path.stem, mesh_asset.TYPE, mesh_entry(point))], []))

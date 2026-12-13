"""SKEL and SKIN assets round-trip, mirror and refuse malformed rigs."""
import math
import pathlib
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from anim import skeleton_asset
from r3d import skin_asset, mesh_asset, mesh_bundle
from asset.engine_frame import to_engine, AXIS_SIGNS, ROTATION_SIGNS


class Formats(unittest.TestCase):
    def test_probe_without_numpy(self):
        code = """
import builtins
import runpy
import sys
original_import = builtins.__import__
def without_numpy(name, *args, **kwargs):
    if name == 'numpy' or name.startswith('numpy.'):
        raise ImportError('numpy hidden for host probe')
    return original_import(name, *args, **kwargs)
builtins.__import__ = without_numpy
sys.argv = [sys.argv[1], '-o', sys.argv[2]]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        with tempfile.TemporaryDirectory() as directory:
            output = pathlib.Path(directory) / 'probe.bin'
            probe = pathlib.Path(__file__).with_name('skin_probe.py')
            result = subprocess.run([sys.executable, '-c', code, str(probe), str(output)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(output.is_file())

    def test_two_roots_round_trip(self):
        rows = [('a', 255, (0, 0, 0, 0, 0, 0, 1, 1, 1, 1)),
                ('b', 255, (0, 0, 0, 0, 0, 0, 1, 1, 1, 1))]
        self.assertEqual(skeleton_asset.decode(skeleton_asset.encode(rows)), rows)

    def test_skeleton_refusals(self):
        rest = (0, 0, 0, 0, 0, 0, 1, 1, 1, 1)
        for rows in ([], [('a', 0, rest)], [('a', 255, rest), ('a', 255, rest)],
                     [('a', 255, rest[:-1] + (math.inf,))],
                     [('a', 255, rest[:6] + (2,) + rest[7:])]):
            with self.assertRaises(ValueError):
                skeleton_asset.encode(rows)

    def test_skin_round_trip(self):
        matrix = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
        vertices = [((0, 0), (255, 0), (0, 127, 0))]
        self.assertEqual(skin_asset.decode(skin_asset.encode([matrix], vertices, 2, skin_asset.LIGHTING_MODES["direct"])),
                         ([matrix], vertices, 2, skin_asset.LIGHTING_MODES["direct"]))

    def test_skeleton_mirror_round_trip_and_involution(self):
        rest = (2, 3, -7, 0.5, 0.5, 0.5, 0.5, 2, 3, 4)
        rows = [('joint', skeleton_asset.ROOT, rest), ('joint/child', 0, rest)]
        raw = skeleton_asset.encode(rows)
        mirrored = to_engine(skeleton_asset.TYPE, raw)
        expected = (*[v * sign for v, sign in zip(rest[:3], AXIS_SIGNS)],
                    *[v * sign for v, sign in zip(rest[3:7], ROTATION_SIGNS)], *rest[7:])
        decoded = skeleton_asset.decode(mirrored)
        self.assertEqual(decoded, [(path, parent, expected) for path, parent, _ in rows])
        self.assertEqual(skeleton_asset.encode(decoded), mirrored)
        self.assertEqual(to_engine(skeleton_asset.TYPE, mirrored), raw)

    def test_skin_mirror_round_trip_and_involution(self):
        matrix = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
        matrices = [matrix, tuple(reversed(matrix))]
        vertices = [((0, 1), (128, 127), (30, -40, 110)), ((1, 0), (255, 0), (-20, 90, -70))]
        signs = (*AXIS_SIGNS, 1)
        expected_matrices = [tuple(v * signs[row] * signs[column]
                                   for row in range(len(AXIS_SIGNS)) for column, v in
                                   enumerate(m[row * len(signs):(row + 1) * len(signs)])) for m in matrices]
        expected_vertices = [(j, w, tuple(v * sign for v, sign in zip(n, AXIS_SIGNS))) for j, w, n in vertices]
        for influences in skin_asset.INFLUENCES:
            rows = [(j + (0,) * (influences - len(j)), w + (0,) * (influences - len(w)), n)
                    for j, w, n in vertices]
            raw = skin_asset.encode(matrices, rows, influences)
            mirrored = to_engine(skin_asset.TYPE, raw)
            decoded = skin_asset.decode(mirrored)
            self.assertEqual(decoded[0], expected_matrices)
            self.assertEqual([n for _, _, n in decoded[1]], [n for _, _, n in expected_vertices])
            self.assertEqual([(j, w) for j, w, _ in decoded[1]], [(j, w) for j, w, _ in rows])
            self.assertEqual(skin_asset.encode(*decoded), mirrored)
            self.assertEqual(to_engine(skin_asset.TYPE, mirrored), raw)

    def test_skin_mode_round_trip(self):
        matrix = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
        vertices = [((0, 0), (255, 0), (0, 127, 0))]
        for name, mode in skin_asset.LIGHTING_MODES.items():
            with self.subTest(mode=name):
                entry = skin_asset.encode([matrix], vertices, lighting_mode=mode)
                self.assertEqual(skin_asset.HEADER.unpack_from(entry)[6:], (mode, 0, 0, 0))
                self.assertEqual(skin_asset.decode(entry), ([matrix], vertices, 2, mode))
                self.assertEqual(skin_asset.encode(*skin_asset.decode(entry)), entry)
        invalid = max(skin_asset.LIGHTING_MODES.values()) + 1
        with self.assertRaisesRegex(ValueError, "lighting mode"):
            skin_asset.encode([matrix], vertices, lighting_mode=invalid)
        entry = bytearray(skin_asset.encode([matrix], vertices))
        entry[skin_asset.AT_LIGHTING_MODE] = invalid
        with self.assertRaisesRegex(ValueError, "lighting mode"):
            skin_asset.decode(entry)

    def test_weight_ties_and_sum(self):
        self.assertEqual(skin_asset.quantize_weights((3, 2, 1, 0), (1, 1, 1, 1), 4),
                         ((0, 1, 2, 3), (64, 64, 64, 63)))
        self.assertEqual(sum(skin_asset.quantize_weights((0, 1, 2, 3), (1, 2, 3, 4), 2)[1]), 255)


class Matching(unittest.TestCase):
    def test_weld_seam_weights_differ(self):
        with self.assertRaisesRegex(ValueError, r'weight disagreement.*vertex 0.*\(0, 0, 0\)'):
            skin_asset.match_vertices([(0, 0, 0)], 8, [(0, 0, 0)] * 2, [(0, 1, 0)] * 2,
                                      [(0, 1)] * 2, [(1, 0), (0, 1)])

    def test_matching_refusals(self):
        for positions, normals, weights, message in (
                ([(1, 0, 0)], [(0, 1, 0)], [(1, 0)], 'no source match'),
                ([(0, 0, 0)], [(0, 0, 0)], [(1, 0)], 'mean normal'),
                ([(0, 0, 0)], [(0, 1, 0)], [(0, 0)], 'zero source weights')):
            with self.assertRaisesRegex(ValueError, message):
                skin_asset.match_vertices([(0, 0, 0)], 8, positions, normals, [(0, 1)], weights)

    def test_quantizer_matches_mesh_owner(self):
        import skin_probe
        positions, scale = skin_asset.mesh_positions(skin_probe.mesh_entry())
        self.assertEqual(set(positions), {skin_asset.quantize_position(p, scale) for p in skin_probe.POSITIONS})
        try:
            from r3d.lit_mesh import bake_lit_mesh
        except ImportError as error:
            self.skipTest(str(error))
        source = [(-0.1875, 0, 0), (1.03125, 0, 0), (0, 1.09375, 0)]
        mesh = bake_lit_mesh(source, [(255, 255, 255)] * 3, [(0, 1, 2)], [0], position_scale=16)
        self.assertEqual({tuple(map(int, p)) for p in mesh.pos},
                         {skin_asset.quantize_position(p, 16) for p in source})

    def test_matrix_node_is_refused_by_name(self):
        import skin_probe
        document, binary = skin_probe.rig()
        document['nodes'][0]['matrix'] = skin_probe.IDENTITY
        with self.assertRaisesRegex(ValueError, "node 'armature'.*matrix"):
            skin_asset.bake(document, binary, 5, skin_probe.mesh_entry())

    def test_mesh_node_model_space_must_match(self):
        import skin_probe
        document, binary = skin_probe.rig()
        document['nodes'][5]['translation'] = [1, 0, 0]
        with self.assertRaisesRegex(ValueError, "root 'a'.*mesh node 'mesh'"):
            skin_asset.bake(document, binary, 5, skin_probe.mesh_entry())

    def test_end_to_end_decoded_entries(self):
        import skin_probe
        from anim import tracks_asset
        from r3d import gltf_skin
        document, binary = skin_probe.rig()
        reference = gltf_skin.SkinnedAsset(document, binary)
        measured = {}
        for influences in (2, 4):
            entries = [(key, kind, to_engine(kind, data)) for key, kind, data in skin_probe.entries(influences)]
            skeleton = skeleton_asset.decode(entries[0][2])
            inverse, vertices, width, _ = skin_asset.decode(entries[1][2])
            tracks, _ = tracks_asset.decode(entries[2][2])
            positions, scale = skin_asset.mesh_positions(to_engine(mesh_asset.TYPE, skin_probe.mesh_entry()))
            error = 0
            for frame in range(61):
                seconds = frame / 60
                pose = []
                for path, parent, rest in skeleton:
                    trs = dict(translation=rest[:3], rotation=rest[3:7], scale=rest[7:])
                    for track in tracks:
                        if track['path'] == path:
                            field = {'position': 'translation', 'rotation': 'rotation', 'scale': 'scale'}[track['field']]
                            trs[field] = tracks_asset.sample(track, seconds)
                    pose.append(trs)
                parents = [None if parent == skeleton_asset.ROOT else parent for _, parent, _ in skeleton]
                world = gltf_skin.world_matrices(parents, pose)
                matrices = [gltf_skin.mat_mul(m, [*ib, 0, 0, 0, 1]) for m, ib in zip(world, inverse)]
                want, _ = reference.skin(reference.sample('move', seconds))
                for pos, (joints, weights, _) in zip(positions, vertices):
                    p = tuple(v / scale for v in pos)
                    got = [sum(gltf_skin.transform_point(matrices[j], p)[axis] * w / skin_asset.WEIGHT_SUM
                               for j, w in zip(joints, weights)) for axis in range(3)]
                    source_index = skin_probe.POSITIONS.index(tuple(v * sign for v, sign in zip(p, AXIS_SIGNS)))
                    expected = [v * sign for v, sign in zip(want[source_index], AXIS_SIGNS)]
                    error = max(error, max(abs(a - b) for a, b in zip(got, expected)))
            measured[influences] = error
        self.assertLessEqual(measured[4], 1e-6)
        self.assertGreater(measured[2], measured[4])
        print(f'probe positions: max error 4={measured[4]:.9g}, 2={measured[2]:.9g} model units; 61 frames')


class Refusals(unittest.TestCase):
    def test_skeleton_binary_refusals(self):
        import skin_probe
        entry = skin_probe.entries()[0][2]
        # Each mutation isolates one open-time refusal on a valid Python entry.
        changes = [(0, '<H', 2), (2, 'B', 0), (2, 'B', 255), (3, 'B', 1),
                   (4, '<I', 17), (4, '<I', 0xffffffff), (8, '<I', 0xffffffff),
                   (12, '<I', 0), (12, '<I', 17), (18, 'B', 0), (19, 'B', 1),
                   (20, '<H', 0), (16, '<H', 65535)]
        rest_off = struct.unpack_from('<I', entry, 12)[0]
        changes += [(rest_off, '<f', math.inf), (rest_off + 24, '<f', 2)]
        for offset, pattern, value in changes:
            with self.subTest(offset=offset, value=value):
                bad = bytearray(entry)
                struct.pack_into(pattern, bad, offset, value)
                with self.assertRaises(ValueError):
                    skeleton_asset.decode(bad)
        for cut in (0, 15, len(entry) - 1):
            with self.assertRaises(ValueError):
                skeleton_asset.decode(entry[:cut])
        bad = bytearray(entry); bad[-1] = ord('x')
        with self.assertRaises(ValueError):
            skeleton_asset.decode(bad)

    def test_skin_binary_refusals(self):
        import skin_probe
        entry = skin_probe.entries()[1][2]
        vertices = struct.unpack_from('<I', entry, 12)[0]
        changes = [(0, '<H', 1), (16, 'B', 255), (17, 'B', 1), (18, 'B', 1), (19, 'B', 1), (2, 'B', 0), (2, 'B', 255), (3, 'B', 3),
                   (4, '<I', 0xffffffff), (8, '<I', 0), (8, '<I', 17),
                   (12, '<I', 0), (12, '<I', 17), (skin_asset.HEADER.size, '<f', math.nan),
                   (vertices, 'B', 254), (vertices + 4, 'B', 0), (vertices + 11, 'B', 1),
                   (vertices + 8, 'b', -128)]
        for offset, pattern, value in changes:
            with self.subTest(offset=offset, value=value):
                bad = bytearray(entry); struct.pack_into(pattern, bad, offset, value)
                with self.assertRaises(ValueError):
                    skin_asset.decode(bad)
        for cut in (0, 15, len(entry) - 1):
            with self.assertRaises(ValueError):
                skin_asset.decode(entry[:cut])

    def test_unit_tolerance_adjacent_f32_boundary(self):
        tolerance = skeleton_asset.UNIT_TOLERANCE
        for sign in (-1, 1):
            bits = struct.unpack('<I', struct.pack('<f', math.sqrt(1 + sign * tolerance)))[0]
            candidates = [struct.unpack('<f', struct.pack('<I', b))[0] for b in (bits - 1, bits, bits + 1)]
            accepted = rejected = False
            for q in candidates:
                rest = (0, 0, 0, 0, 0, 0, q, 1, 1, 1)
                if abs(1 - q * q) <= tolerance:
                    skeleton_asset.encode([('root', 255, rest)]); accepted = True
                else:
                    with self.assertRaises(ValueError):
                        skeleton_asset.encode([('root', 255, rest)])
                    rejected = True
            self.assertTrue(accepted and rejected)

    def test_skin_writer_refusals(self):
        matrix = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
        for matrices, vertices, influences in (([], [], 2), ([matrix], [], 3),
                ([matrix], [((1, 0), (255, 0), (0, 127, 0))], 2),
                ([matrix], [((0, 0), (254, 0), (0, 127, 0))], 2),
                ([matrix], [((0, 0), (255, 0), (0, 0, 0))], 2),
                ([matrix[:-1] + (math.inf,)], [], 4)):
            with self.assertRaises(ValueError):
                skin_asset.encode(matrices, vertices, influences)

class PackStep(unittest.TestCase):
    def test_scene_pack_has_skin_and_rig(self):
        import tempfile
        import skin_probe
        from r3d import build_pack
        from asset.asset_pack import parse_pack
        mesh = skin_probe.mesh_entry()
        header = list(mesh_asset.BLOB_HEADER.unpack_from(mesh))
        header[6] = len(mesh)
        mesh = mesh_asset.BLOB_HEADER.pack(*header) + mesh[mesh_asset.BLOB_HEADER.size:] + bytes(len(skin_probe.POSITIONS) * 3)
        document, binary = skin_probe.rig()
        # Write the probe with the shared glTF writer so its source is portable.
        nodes = document['nodes']
        nodes[1]['translation'] = [2, 3, -7]
        nodes[1]['rotation'] = [0.5, 0.5, 0.5, 0.5]
        data = skin_probe.rig_glb(nodes)
        from gltf import gltf_read
        source_document, source_binary = gltf_read.parse_glb(data)
        _, source_skeleton, source_skin = skin_asset.bake(source_document, source_binary, 5,
                                                        mesh, skin_asset.DEFAULT_INFLUENCES)
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory)
            (path / 'rig.glb').write_bytes(data)
            (path / 'rig.import.toml').write_text('[source]\npath="rig.glb"\ncredit="probe"\n[geometry]\nlod=false\n[output]\nname="rig"\n')
            (path / 'room.scene.toml').write_text(
                '[[objects]]\nname="rig"\n[objects.skinned_renderer]\nmesh="rig.import.toml"\n'
                '[objects.animator]\nclips=["move"]\n')
            for placed in (True, False):
                with self.subTest(placed=placed):
                    if not placed:
                        (path / 'room.scene.toml').unlink()
                    packs, _ = build_pack.pack_jobs([path])
                    mesh_id = next(key for key, source in packs['room' if placed else 'rig'].items() if source.suffix == '.bundle')
                    mesh_source = packs['room' if placed else 'rig'][mesh_id]
                    mesh_source.write_bytes(mesh_bundle.encode([(mesh_id, mesh_asset.TYPE, mesh)], []))
                    decoded = parse_pack(build_pack.pack_bytes([path], offline=True)['room' if placed else 'rig'])
                    self.assertEqual(decoded['armature'][0], skeleton_asset.TYPE)
                    self.assertEqual(decoded[mesh_id + '.skin'][0], skin_asset.TYPE)
                    self.assertEqual(decoded['armature'][1], to_engine(skeleton_asset.TYPE, source_skeleton))
                    self.assertEqual(decoded[mesh_id + '.skin'][1], to_engine(skin_asset.TYPE, source_skin))
                    self.assertEqual(decoded[mesh_id][1], to_engine(mesh_asset.TYPE, mesh))
                    self.assertEqual('move' in decoded, placed)

    def test_skin_pack_entries_use_the_import_mode_and_share_the_rig_read(self):
        import tempfile
        from types import SimpleNamespace
        from unittest import mock
        import skin_probe
        from gltf import gltf_read
        from r3d import skin_pack
        from r3d.import_settings import load_import_settings, SKIN_LIGHTING
        from test_r3d_import import NO_LEVELS, write_import
        data = skin_probe.rig_glb()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / 'rig.glb').write_bytes(data)
            mesh_source = root / 'rig.bundle'
            skin_pack.source_rig.cache_clear()
            with mock.patch.object(gltf_read, 'load_asset', wraps=gltf_read.load_asset) as read:
                for mode in SKIN_LIGHTING:
                    path = write_import(root, source='[source]\npath = "rig.glb"\ncredit = "probe"\n',
                                        body=NO_LEVELS + f'[skin]\nlighting = "{mode}"\n')
                    settings = load_import_settings(path)
                    job = SimpleNamespace(settings=settings, object=None)
                    with mock.patch.object(skin_pack, 'load_rig', wraps=skin_pack.load_rig) as resolve:
                        additions = skin_pack.entries([('mesh', mesh_source, skin_probe.mesh_entry())],
                            {mesh_source.resolve(): (job, None, root)}, root, True)
                        self.assertEqual(resolve.call_count, 1)
                    encoded = next(entry for key, kind, entry, _ in additions if kind == skin_asset.TYPE)
                    self.assertEqual(skin_asset.decode(encoded)[3], skin_asset.LIGHTING_MODES[mode])
                    self.assertEqual(encoded[skin_asset.AT_LIGHTING_MODE], skin_asset.LIGHTING_MODES[mode])
                    self.assertEqual(skin_pack.rig_ids('mesh', settings, root, True), ('mesh.skin', 'armature'))
                self.assertEqual(read.call_count, 1)
            skin_pack.source_rig.cache_clear()

    def test_rig_ids_resolve_default_and_explicit_cache(self):
        from types import SimpleNamespace
        from unittest import mock
        from bake import bake
        from r3d import skin_pack
        import skin_probe
        document, buffers = skin_probe.rig()
        node = next(index for index, item in enumerate(document['nodes']) if 'skin' in item)
        settings = SimpleNamespace(path='rig.import.toml', lod=False)
        default_cache = bake.default_cache()
        explicit_cache = default_cache / 'explicit'
        with mock.patch.object(skin_pack, 'load_rig', return_value=(None, document, buffers, node)) as load:
            self.assertEqual(skin_pack.rig_ids('mesh', settings), ('mesh.skin', 'armature'))
            load.assert_called_once_with(settings, default_cache, False)
            load.reset_mock()
            self.assertEqual(skin_pack.rig_ids('mesh', settings, explicit_cache), ('mesh.skin', 'armature'))
            load.assert_called_once_with(settings, explicit_cache, False)
            load.reset_mock()
            self.assertEqual(skin_pack.rig_ids('mesh', settings, explicit_cache, True), ('mesh.skin', 'armature'))
            load.assert_called_once_with(settings, explicit_cache, True)

    def test_rig_ids_require_a_rig(self):
        from types import SimpleNamespace
        from unittest import mock
        from r3d import skin_pack
        from r3d.import_settings import SettingsError
        settings = SimpleNamespace(path='plain.import.toml', lod=False)
        with mock.patch.object(skin_pack, 'load_rig', return_value=None):
            with self.assertRaisesRegex(SettingsError, 'plain.import.toml: skinned_renderer requires a rig'):
                skin_pack.rig_ids('mesh', settings, None, True)

    def test_rig_ids_refuse_a_mesh_that_bakes_levels(self):
        from types import SimpleNamespace
        from unittest import mock
        from r3d import skin_pack
        from r3d.import_settings import SettingsError
        settings = SimpleNamespace(path='rig.import.toml', lod=True)
        with mock.patch.object(skin_pack, 'load_rig') as load:
            with self.assertRaisesRegex(SettingsError, r'rig.import.toml: .*\[geometry\] lod = false'):
                skin_pack.rig_ids('mesh', settings, None, True)
            load.assert_not_called()

    def test_scene_and_skeleton_entries_use_the_source_rig_name(self):
        from r3d import scene_asset, skin_pack
        from r3d.import_settings import load_scene
        from test_r3d_import import NO_LEVELS, write_import
        from types import SimpleNamespace
        import skin_probe
        document, _ = skin_probe.rig()
        document['nodes'][0]['name'] = 'named_skeleton'
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / 'rig.glb').write_bytes(skin_probe.rig_glb(document['nodes']))
            write_import(root, 'rig.import.toml', source='[source]\npath="rig.glb"\ncredit="test"\n', body=NO_LEVELS)
            path = root / 'room.scene.toml'
            path.write_text('[[objects]]\nname="subject"\n[objects.skinned_renderer]\nmesh="rig.import.toml"\n')
            scene = load_scene(path)
            decoded = scene_asset.decode(scene_asset.encode(scene, root, True))
            row = decoded['skinned_renderers'][0]
            self.assertEqual(row['skeleton'], 'named_skeleton')
            item = scene.renderers[0]
            mesh_source = root / 'rig.bundle'
            job = SimpleNamespace(settings=item.settings, object=item.object)
            additions = skin_pack.entries([(row['mesh'], mesh_source, skin_probe.mesh_entry())],
                {mesh_source.resolve(): (job, scene, root)}, root, True)
            skeleton_ids = [key for key, kind, _, _ in additions if kind == skeleton_asset.TYPE]
            self.assertEqual(skeleton_ids, [row['skeleton']])
            self.assertEqual([key for key, kind, _, _ in additions if kind == skin_asset.TYPE], [row['skin']])

    def test_rewritten_source_is_read_again(self):
        import os
        from gltf import gltf_read
        from r3d import skin_pack
        from r3d.import_settings import load_import_settings
        from test_r3d_import import NO_LEVELS, write_import
        from unittest import mock
        import skin_probe
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / 'rig.glb'
            source.write_bytes(skin_probe.rig_glb())
            settings = load_import_settings(write_import(root, source='[source]\npath="rig.glb"\ncredit="test"\n',
                                                         body=NO_LEVELS))
            skin_pack.source_rig.cache_clear()
            self.addCleanup(skin_pack.source_rig.cache_clear)
            with mock.patch.object(gltf_read, 'load_asset', wraps=gltf_read.load_asset) as read:
                self.assertEqual(skin_pack.rig_ids('mesh', settings, root, True)[1], 'armature')
                stamp = source.stat()
                document, _ = skin_probe.rig()
                document['nodes'][0]['name'] = 'new_name'
                changed = skin_probe.rig_glb(document['nodes'])
                self.assertEqual(len(changed), stamp.st_size)
                source.write_bytes(changed)
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
                self.assertEqual(skin_pack.rig_ids('mesh', settings, root, True)[1], 'new_name')
                self.assertEqual(read.call_count, 2)

    def test_ids_and_duplicate_sources(self):
        from r3d import skin_pack
        rows, sources = [], {}
        for key in ('x' * 32, 'é' * 16):
            with self.assertRaisesRegex(ValueError, key):
                skin_pack.append(rows, [(key, b'SKEL', b'', 'source')], sources)
        skin_pack.append(rows, [('rig', b'SKEL', b'', 'source')], sources)
        skin_pack.append(rows, [('rig', b'SKEL', b'', 'source')], sources)
        self.assertEqual(len(rows), 1)
        with self.assertRaisesRegex(ValueError, 'source.*other'):
            skin_pack.append(rows, [('rig', b'SKEL', b'', 'other')], sources)


if __name__ == '__main__':
    unittest.main()

"""Carved products retain copy lighting and pack into one batch a shape."""

import json
import pathlib
import sys
import tempfile
import struct
from unittest import mock
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import numpy as np
from r3d.fit import stage
from r3d.objects import allocate
from r3d import build_pack, lit_mesh, lcol_asset, lod_asset, mesh_bundle, mesh_import, mesh_asset, morph_asset, scene_asset, rebake
from r3d.batch import copy_batches
from build.name_hash import name_hash
from asset.asset_pack import NAME_BYTES, PackError, build_pack as encode_pack, parse_pack
from test_scene_asset import SceneFiles
from test_r3d_import import SIMPLIFY, VARIANT, renderer, write_import
from test_r3d_objects import POINTS, TRIANGLES, obj_text
from r3d.lit_mesh import bundle_entries, read_bundle_mesh, read_lit_mesh
from r3d.curves import curve_asset, curve_format
from r3d.curves.curve_fit import Curve
from r3d.objects.instances import Instance
from r3d.process_budget import StepRecorder
from r3d.import_settings import MESHLET_TRIANGLES, SettingsError, albedo_jobs, load_import_settings
from tests.test_r3d_bake import canonical
from tests.r3d_env import needs_llvm  # noqa: E402


def card_payloads():
    """The LUVS and MASK1 LTEX payloads for a one-triangle card mesh."""
    from r3d.texture import texture_asset, uv_transfer

    mesh = SimpleNamespace(pos=np.zeros((3, 3)), tris=np.array([[0, 1, 2]]), clusters=[(0, 3, 0, 1)])
    luvs = uv_transfer.pack_luvs(uv_transfer.card_luvs(mesh, np.zeros((3, 2)), [0]))
    page = texture_asset.pack_ltex(texture_asset.mask_texture(np.ones((8, 8), bool), 2))
    return luvs, page


def curve_blob():
    return curve_asset.write_curves([Curve(np.array([[0., 0, 0], [1, 0, 0]]), np.full(2, 0.5), np.full((2, 3), 0.5))], 1)


def bundle_fixture(directory, flat=False, lod=False, fit=None, positions=None, triangles=None, materials=(0, 0, 0),
                   shapes=1, recorder=None, name=None, back=None):
    p = np.asarray(positions) if positions is not None else np.array([[0., 0, 0], [4, 0, 0], [0, 4, 0]])
    t = np.asarray(triangles) if triangles is not None else np.array([[0, 1, 2]])
    rgb = np.full(p.shape, 80)
    labels = np.zeros(len(t), dtype=int)
    rule = {'match': {'material': 'prop'}}
    copies = []
    for index, mirrored in enumerate((False, False, True)):
        linear = np.diag([-1 if mirrored else 1, 1, 1])
        at = np.array([index * 8., 0, 0])
        instance = Instance(str(index), linear, at, mirrored, 0.)
        faces = t[:, ::-1] if mirrored else t
        colours = rgb + index if back is None else np.concatenate([rgb + index, np.full(p.shape, back + index)], axis=1)
        copies.append((instance, (p @ linear.T + at, colours, faces, np.full(len(t), materials[index]))))
    shape = dict(positions=p, tris=t, materials=labels, rule=rule, copies=copies)
    geometry = SimpleNamespace(positions=p, rgb=rgb, tris=t, tri_double=labels, tri_mat=labels,
                               scale={}, shapes=[dict(shape, rule={'match': {'object': f'prop_{k}'}}) for k in range(shapes)],
                               src=SimpleNamespace(names=['prop', 'leaf'], object_names=['a', 'b', 'c'],
                                                   double_sided={'leaf'}), skirts=None)
    obj = SimpleNamespace(name='atrium', matrix=np.diag([2., 3, 4]).tolist(), position=[5., 6, 7],
                          components={'mesh_renderer': None})
    renderer = SimpleNamespace(face_samples=(1, 1, 1, None) if flat else None, bake=True, fit=fit)
    job = SimpleNamespace(object=obj, renderer=renderer, asset_name='hall.atrium',
                          settings=SimpleNamespace(meshlet_triangles=MESHLET_TRIANGLES, lod=lod,
                                                    morph=False, fit=SimpleNamespace(probes=None)))
    scene = SimpleNamespace(objects=[obj], renderers=[job], lights=[],
                            camera=SimpleNamespace(name='camera', parent=None, components={'camera': SimpleNamespace()}))
    with mock.patch.object(mesh_import, 'flat_colours', side_effect=[np.full((len(t), 3), value) for value in (80, 80, 81, 82)]):
        mesh_import.write_baked(job, scene, pathlib.Path(directory), name or job.asset_name, geometry=geometry,
                                recorder=recorder)
    return (pathlib.Path(directory) / ((name or job.asset_name) + mesh_bundle.SUFFIX)).read_bytes(), copies, geometry, job, scene



class MeshBundleTests(unittest.TestCase):
    def test_prepare_and_produce_name_the_same_carved_start(self):
        from bake import produce
        from r3d import fitted_variant

        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            _, _, geometry, job, scene = bundle_fixture(work, fit=object())
            job.renderer.variant = SimpleNamespace(name="hall_fitted_full")
            job.settings.source = {"path": work / "hall.obj"}
            bake = SimpleNamespace(job=job, scene=scene, suffix=mesh_bundle.SUFFIX, output="hall.bundle", source=work / "hall.obj",
                                   key="k" * 64, stages={})
            prepared = work / "prepare"
            with mock.patch.object(mesh_import, "bake_geometry", return_value=geometry), \
                 mock.patch.object(fitted_variant, "reference_inputs"), \
                 mock.patch.object(fitted_variant, "prepare_references"), \
                 mock.patch.object(produce, "record", side_effect=lambda bake, path, cache: (path.name, path.read_bytes())):
                fitted_variant.prepare(None, scene, job, prepared)
                name, baked = produce.produce_mesh(bake, work / "cache", {})
            local, = prepared.iterdir()
            entries, copies = mesh_bundle.decode(local.read_bytes())
            baked_entries, baked_copies = mesh_bundle.decode(baked)
            self.assertTrue(baked_copies)
            self.assertEqual((local.name, entries, copies), (name, baked_entries, baked_copies))

    def test_a_long_material_stem_shortens_to_leave_room_for_colours(self):
        from asset.asset_pack import NAME_BYTES
        long = "x" * NAME_BYTES + ".DoubleSided"
        first, second = (mesh_bundle.shape_id(long, {"material": long}, index) for index in range(2))
        for name in (first, second):
            self.assertLess(len((name + lcol_asset.NAME_SUFFIX).encode("ascii")), NAME_BYTES)
            self.assertTrue(name.startswith("x"))
        self.assertNotEqual(first, second)

    def test_a_start_with_two_shapes_sums_meshlets_over_every_mesh_and_writes_one_file(self):
        recorder = StepRecorder(probe=lambda gpu: (100, None), interval=None)
        with tempfile.TemporaryDirectory() as directory:
            data, _, geometry, job, _ = bundle_fixture(directory, shapes=2, recorder=recorder)
            written = sorted(path.name for path in pathlib.Path(directory).iterdir())
        meshes = [name for name, kind, _ in mesh_bundle.decode(data)[0] if kind == mesh_asset.TYPE]
        # The rest mesh, then each shape's plain and mirrored copy mesh, one triangle each.
        self.assertEqual(len(meshes), 5)
        self.assertEqual(written, [job.asset_name + mesh_bundle.SUFFIX])
        rest = len(geometry.tris)
        self.assertEqual([(row['step'], row['triangles_in'], row['triangles_out']) for row in recorder.rows],
                         [('meshlets', len(meshes) * rest, len(meshes) * rest), ('write', rest, rest)])

    def decode_without_numpy(self, data):
        """The firmware build packs bundles with the ESP-IDF Python, which has no numpy: `data` decoded there, its
        entry names and copy count."""
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "start.bundle"
            path.write_bytes(data)
            script = ("import sys; sys.modules['numpy'] = None; sys.path.insert(0, sys.argv[1]); "
                      "from r3d import mesh_bundle; import pathlib; "
                      "rows, copies = mesh_bundle.decode(pathlib.Path(sys.argv[2]).read_bytes()); "
                      "print(' '.join(row[0] for row in rows), len(copies))")
            result = subprocess.run([sys.executable, "-c", script, str(pathlib.Path(__file__).parents[1]), str(path)],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows, copies = mesh_bundle.decode(data)
        self.assertEqual(result.stdout.split(), [row[0] for row in rows] + [str(len(copies))])

    def test_a_bundle_without_textures_decodes_without_numpy(self):
        with tempfile.TemporaryDirectory() as directory:
            self.decode_without_numpy(bundle_fixture(directory)[0])

    def test_a_carded_bundle_decodes_without_numpy(self):
        """Cards put an LUVS and a MASK1 LTEX page beside their mesh."""
        from r3d.texture import texture_asset, uv_transfer
        luvs, page = card_payloads()
        self.decode_without_numpy(mesh_bundle.encode([
            ("cards", mesh_asset.TYPE, b""), (uv_transfer.name_for_mesh("cards"), uv_transfer.TYPE, luvs),
            (uv_transfer.texture_name("cards", 0), texture_asset.TYPE, page)], []))

    def test_a_truncated_card_page_or_uvs_is_refused(self):
        from r3d.texture import texture_asset, uv_transfer
        luvs, page = card_payloads()
        for short_luvs, short_page in ((luvs[:-1], page), (luvs, page[:-1])):
            entries = [("cards", mesh_asset.TYPE, b""), (uv_transfer.name_for_mesh("cards"), uv_transfer.TYPE, short_luvs),
                       (uv_transfer.texture_name("cards", 0), texture_asset.TYPE, short_page)]
            with self.subTest(luvs=len(short_luvs), page=len(short_page)),                     self.assertRaisesRegex(PackError, "do not match the entry size"):
                mesh_bundle.decode(mesh_bundle.encode(entries, []))

    def test_manifest_has_plain_names_without_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            data = bundle_fixture(directory)[0]
        _, copies = mesh_bundle.decode(data)
        raw = parse_pack(data)[mesh_bundle.MANIFEST][1]
        self.assertEqual(raw[mesh_bundle.HEADER.size:mesh_bundle.HEADER.size + NAME_BYTES],
                         copies[0]['name'].encode('ascii').ljust(NAME_BYTES, b'\0'))
        stride = NAME_BYTES * 3 + struct.calcsize('<12fHf') + mesh_bundle.METADATA.size
        self.assertEqual(mesh_bundle.HEADER.unpack_from(raw)[3], mesh_bundle.HEADER.size + len(copies) * stride)
        self.assertEqual(mesh_bundle.decode_manifest(mesh_bundle.encode_manifest(copies)), copies)

    def test_manifest_errors_identify_copy_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            _, copies = mesh_bundle.decode(bundle_fixture(directory)[0])
        first, second, *_ = copies
        for reason, changes in [('duplicate', dict(name=first['name'])),
                                ('non-finite transform', dict(position=[0., float('inf'), 0.]))]:
            bad = dict(second | changes, source='second_object')
            with self.subTest(reason=reason), self.assertRaises(PackError) as error:
                mesh_bundle.encode_manifest([first, bad])
            for detail in (reason, bad['name'], bad['source']):
                self.assertIn(detail, str(error.exception))

    def test_manifest_v2_round_trips_with_and_without_far_and_refuses_v1(self):
        with tempfile.TemporaryDirectory() as directory:
            _, copies = mesh_bundle.decode(bundle_fixture(directory)[0])
        present, absent, *_ = copies
        self.assertEqual((absent['far'], absent['far_error']), ('', 0.0))
        present.update(far=present['mesh'] + '~far', far_error=1.25)
        raw = mesh_bundle.encode_manifest(copies)
        self.assertEqual(mesh_bundle.decode_manifest(raw), copies)
        self.assertEqual(struct.unpack_from('<H', raw)[0], 2)
        with self.assertRaisesRegex(PackError, 'unknown mesh bundle manifest version'):
            mesh_bundle.decode_manifest(struct.pack('<H', 1) + raw[2:])

    def check_products(self, flat):
        with tempfile.TemporaryDirectory() as directory:
            data, copies, geometry, job, scene = bundle_fixture(directory, flat)
            entries, manifest = mesh_bundle.decode(data)
            blobs = {name: (kind, data) for name, kind, data in entries}
            self.assertEqual(len(manifest), len(copies))
            self.assertEqual(len({row['mesh'] for row in manifest}), 2)
            self.assertEqual(len({row['name'] for row in manifest}), len(copies))
            for mesh_id in {row['mesh'] for row in manifest}:
                path = pathlib.Path(directory) / 'read.bundle'
                path.write_bytes(blobs[mesh_id][1])
                mesh = read_lit_mesh(blobs[mesh_id][1])
                self.assertIsNone(mesh.rgb)
                self.assertIsNone(mesh.face_colors)
                encoding, count, _back, sets = lcol_asset.decode(blobs[lcol_asset.name_for_mesh(mesh_id)][1])
                self.assertEqual(encoding, lcol_asset.RGB565 if flat else lcol_asset.RGB888)
                self.assertEqual(count, len(mesh.tris) if flat else len(mesh.pos))
                members = [row for row in manifest if row['mesh'] == mesh_id]
                self.assertEqual(len(sets), len(members))
                for row in members:
                    self.assertGreater(np.linalg.det(row['matrix']), 0)
                    world = (mesh.pos / mesh.position_scale) @ np.asarray(row['matrix']).T + row['position']
                    _, (original, _, faces, _) = copies[manifest.index(row)]
                    self.assertEqual(canonical(np.rint(world * mesh.position_scale), mesh.tris),
                                     canonical(np.rint(original * mesh.position_scale), faces))
                    expected = np.full((count, 3), 80 + manifest.index(row))
                    packed = lit_mesh.panel_colour(expected).tobytes() if flat else expected.astype('u1').tobytes()
                    self.assertEqual(sets[row['colour_set']], packed)
            self.assertTrue(all(row["owner"] == job.object.name for row in manifest))
            self.assertEqual([row["source"] for row in manifest], geometry.src.object_names)

    def test_copies_whose_materials_differ_in_sidedness_get_their_own_mesh(self):
        # Copies joined by surface keep their own materials; a double-sided one cannot share a single-sided mesh.
        with tempfile.TemporaryDirectory() as directory:
            data = bundle_fixture(directory, materials=(0, 1, 0))[0]
        entries, manifest = mesh_bundle.decode(data)
        meshes = [row['mesh'] for row in manifest]
        self.assertEqual(len(set(meshes)), 3)
        double = {row["mesh"]: {c[-1] for c in read_bundle_mesh(entries, row["mesh"]).clusters} for row in manifest}
        self.assertEqual([double[mesh] for mesh in meshes], [{False}, {True}, {False}])

    def test_smooth_shapes_have_one_set_per_copy(self):
        self.check_products(False)

    def test_flat_shapes_have_one_set_per_copy(self):
        self.check_products(True)

    def test_a_levels_sibling_with_the_wrong_type_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, job, _ = bundle_fixture(folder)
            entries, copies = mesh_bundle.decode(data)
            entry = lod_asset.encode([(mesh_asset.LOD_NONE, 0)], [(0, 0, 0, 1, 0, 0)])
            entries.append((lod_asset.name_for_mesh(job.asset_name), b"TEST", entry))
            with self.assertRaisesRegex(PackError, "LLOD"):
                mesh_bundle.decode(mesh_bundle.encode(entries, copies))

    def test_own_coloured_rest_does_not_need_room_for_a_colour_sibling(self):
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, _, _ = bundle_fixture(folder)
            entries, copies = mesh_bundle.decode(data)
            name = "x" * (NAME_BYTES - len(lcol_asset.NAME_SUFFIX))
            renamed = mesh_bundle.rename_rest(entries, copies, name)
            self.assertIn(name, {key for key, _, _ in renamed})
            mesh_bundle.decode(mesh_bundle.encode(renamed, copies))

    def test_renaming_the_rest_renames_its_curves_with_it(self):
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, _, _ = bundle_fixture(folder)
        entries, copies = mesh_bundle.decode(data)
        (old,) = mesh_bundle.rest_parts(entries, copies)
        curves = curve_blob()
        entries.append((old + curve_format.NAME_SUFFIX, curve_asset.TYPE, curves))
        name = "renamed"
        renamed = {key: blob for key, _, blob in mesh_bundle.rename_rest(entries, copies, name)}
        self.assertNotIn(old + curve_format.NAME_SUFFIX, renamed)
        self.assertEqual(renamed[name + curve_format.NAME_SUFFIX], curves)
        siblings = (lcol_asset.NAME_SUFFIX, curve_format.NAME_SUFFIX)
        self.assertEqual(set(renamed), {name if key == old else name + key[len(old):]
                                        if key.startswith(old) and key[len(old):] in siblings else key
                                        for key, _, _ in entries})

    def test_rebaking_rest_preserves_copy_geometry_levels_and_lighting(self):
        from test_r3d_lod_bake import wavy_grid
        points, _, triangles, _ = wavy_grid()
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, job, _ = bundle_fixture(folder, lod=True, positions=points, triangles=triangles)
            before, copies = mesh_bundle.decode(data)
            path = pathlib.Path(folder) / (job.asset_name + mesh_bundle.SUFFIX)
            path.write_bytes(data)
            rebake.main([str(path), "--meshlet-triangles", str(MESHLET_TRIANGLES // 2)])
            after, placed = mesh_bundle.decode(path.read_bytes())
            changed = {job.asset_name, lod_asset.name_for_mesh(job.asset_name)}
            self.assertEqual([row for row in before if row[0] not in changed],
                             [row for row in after if row[0] not in changed])
            self.assertEqual(placed, copies)

    def test_a_start_written_under_a_long_variant_name_names_its_shapes_from_the_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            baked = mesh_bundle.decode(bundle_fixture(directory)[0])[1]
            named = mesh_bundle.decode(bundle_fixture(directory, name="a_fitted_variant_name")[0])[1]
        self.assertEqual([row['mesh'] for row in named], [row['mesh'] for row in baked])

    def test_start_splits_rest_without_adding_copies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            _, _, geometry, job, scene = bundle_fixture(root, shapes=0)
            positions, rgb, tris, double = rest_geometry()
            geometry.positions, geometry.rgb, geometry.tris, geometry.tri_double = positions, rgb, tris, double
            geometry.tri_mat = np.zeros(len(tris), dtype=int)
            path = root / (job.asset_name + mesh_bundle.SUFFIX)
            expected = mesh_bundle.encode(bundle_entries(job.asset_name, lit_mesh.bake_lit_mesh(
                positions, rgb, tris, double)), [])
            with mock.patch.object(lit_mesh, "MAX_VERTICES", len(positions)):
                mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
            self.assertEqual(path.read_bytes(), expected)
            with mock.patch.object(lit_mesh, "MAX_VERTICES", len(positions) // 2):
                mesh_import.write_baked(job, scene, root, job.asset_name, geometry)
            self.assert_split_rest(path.read_bytes(), job.asset_name)
            split = read_lit_mesh(path)
            self.assertEqual(canonical(split.pos, split.tris), canonical(np.rint(positions * split.position_scale), tris))

    def assert_split_rest(self, data, name):
        from r3d.objects.budget import bundle_count
        entries, copies = mesh_bundle.decode(data)
        parts = mesh_bundle.rest_parts(entries, copies)
        self.assertEqual((parts[0], len(parts)), (name, 2))
        for part in parts:
            mesh = read_bundle_mesh(entries, part)
            self.assertEqual(len(mesh.pos), len(rest_geometry(second_only=True)[0]))
            self.assertEqual(len(mesh.tris), len(rest_geometry(second_only=True)[2]))
        self.assertEqual(bundle_count(entries, [name]), 2)
        self.assertEqual(lit_mesh.finest_count(lit_mesh.read_rest_mesh(entries, copies)), 2)

    def test_fit_writer_splits_rest_repeatably(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            geometry = rest_geometry()
            path = root / ("rest" + mesh_bundle.SUFFIX)
            expected = mesh_bundle.encode(bundle_entries("rest", lit_mesh.bake_lit_mesh(*geometry)), [])
            with mock.patch.object(lit_mesh, "MAX_TRIANGLES", len(geometry[2])):
                lit_mesh.write_lit_mesh(root, "rest", *geometry)
            self.assertEqual(path.read_bytes(), expected)
            with mock.patch.object(lit_mesh, "MAX_TRIANGLES", len(geometry[2]) // 2):
                lit_mesh.write_lit_mesh(root, "rest", *geometry)
                first = path.read_bytes()
                lit_mesh.write_lit_mesh(root, "rest", *geometry)
            self.assertEqual(path.read_bytes(), first)
            self.assert_split_rest(first, "rest")

    def test_levels_writer_splits_rest_at_the_index_limit(self):
        from r3d.lod.levels_stage import levels
        p, rgb, tris, double = rest_geometry()
        name = "rest"
        data = mesh_bundle.encode(bundle_entries(name, lit_mesh.bake_lit_mesh(p, rgb, tris, double)), [])
        with mock.patch.object(lit_mesh, "MAX_VERTICES", len(p)):
            self.assertEqual(levels(data, name, True, MESHLET_TRIANGLES), data)
        with mock.patch.object(lit_mesh, "MAX_VERTICES", len(p) // 2):
            result = levels(data, name, True, MESHLET_TRIANGLES)
        self.assert_split_rest(result, name)

        from r3d.lod.bake_levels import bake_lit_mesh
        from r3d.lod.morph import morph_blob
        from test_r3d_lod_bake import wavy_grid

        p, rgb, tris, _ = wavy_grid(12)
        positions = np.concatenate([p, p + [80, 0, 0]])
        colours = np.tile(rgb, (2, 1))
        faces = np.concatenate([tris, tris + len(p)])
        sides = np.repeat([0, 1], len(tris))
        plain = lit_mesh.bake_lit_mesh(positions, colours, faces, sides)
        baked = bake_lit_mesh(positions, colours, faces, sides)
        data = mesh_bundle.encode(bundle_entries(name, baked, morph_blob), [])
        with mock.patch.object(lit_mesh, "MAX_VERTICES", len(baked.pos)):
            self.assertEqual(levels(data, name, True, MESHLET_TRIANGLES), data)
        limit = len(plain.pos) - 1
        with mock.patch.object(lit_mesh, "MAX_VERTICES", limit):
            entries, copies = mesh_bundle.decode(levels(data, name, True, MESHLET_TRIANGLES))
        parts = mesh_bundle.rest_parts(entries, copies)
        self.assertEqual(len(parts), 2)
        for part in parts:
            mesh = read_bundle_mesh(entries, part)
            self.assertLessEqual(len(mesh.pos), limit)
            self.assertIsNotNone(mesh.lod)
            self.assertIn(morph_asset.name_for_mesh(part), {key for key, _, _ in entries})
        joined = lit_mesh.read_rest_mesh(entries, copies)
        self.assertEqual(lit_mesh.finest_count(joined), len(faces))

        limit = len(plain.pos) // 3
        with mock.patch.object(lit_mesh, "MAX_VERTICES", limit):
            entries, copies = mesh_bundle.decode(levels(data, name, True, MESHLET_TRIANGLES))
        parts = mesh_bundle.rest_parts(entries, copies)
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(read_bundle_mesh(entries, part).pos) <= limit for part in parts))
        self.assertEqual(lit_mesh.finest_count(lit_mesh.read_rest_mesh(entries, copies)), len(faces))

    def test_levels_keep_the_curves(self):
        from r3d.lod.levels_stage import levels

        curves = curve_blob()
        name = "rest"
        fitted = mesh_bundle.encode(bundle_entries(name, lit_mesh.bake_lit_mesh(*rest_geometry())), [])

        def start(rest):
            row = (rest + curve_format.NAME_SUFFIX, curve_asset.TYPE, curves)
            return mesh_bundle.encode([*bundle_entries(rest, lit_mesh.bake_lit_mesh(*rest_geometry())), row], [])

        for case, data, origin in (("no fit", start(name), None), ("fit", fitted, start(name)),
                                   ("fit of another id", fitted, start("start"))):
            with self.subTest(case):
                result, _ = mesh_bundle.decode(levels(data, name, True, MESHLET_TRIANGLES, start=origin))
                self.assertEqual([row for row in result if row[1] == curve_asset.TYPE],
                                 [(name + curve_format.NAME_SUFFIX, curve_asset.TYPE, curves)])

    def test_levels_refuse_a_lost_or_duplicated_curve_after_the_camera_cut(self):
        from r3d.lod.levels_stage import levels

        name = "rest"
        rest = bundle_entries(name, lit_mesh.bake_lit_mesh(*rest_geometry()))
        fitted = mesh_bundle.encode(rest, [])
        curve = (name + curve_format.NAME_SUFFIX, curve_asset.TYPE, curve_blob())
        origin = mesh_bundle.encode([*rest, curve], [])
        extra = ("unexpected", curve_asset.TYPE, curve_blob())
        for changed in ([], [curve, extra]):
            with self.subTest(count=len(changed)), mock.patch("r3d.lod.levels_stage.cull_scene",
                                                             return_value=(rest, changed)):
                with self.assertRaisesRegex(SettingsError, "curve"):
                    levels(fitted, name, True, MESHLET_TRIANGLES, start=origin, camera=object())

    def test_rest_parts_exclude_copy_prototypes(self):
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, job, _ = bundle_fixture(folder)
        entries, copies = mesh_bundle.decode(data)
        part = mesh_bundle.part_name(job.asset_name, 1)
        entries.extend(bundle_entries(part, lit_mesh.bake_lit_mesh(*rest_geometry(second_only=True))))
        self.assertEqual(mesh_bundle.rest_parts(entries, copies), [job.asset_name, part])
        long_name = "x" * (NAME_BYTES - len(lcol_asset.NAME_SUFFIX))
        renamed = mesh_bundle.rename_rest(entries, copies, long_name)
        self.assertEqual(mesh_bundle.rest_parts(renamed, copies), [long_name, mesh_bundle.part_name(long_name, 1)])
        mesh_bundle.decode(mesh_bundle.encode(renamed, copies))

    def test_fit_and_levels_recolour_every_part(self):
        from r3d.appearance_simplify import start_mesh, write_mesh
        from r3d.lod.levels_stage import levels

        def recolour(args):
            incoming = pathlib.Path(args[args.index("--start") + 1])
            output = pathlib.Path(args[args.index("--out") + 1])
            mesh = start_mesh(incoming)
            self.assertEqual(len(mesh.tris), 2)
            mesh.rgb[:] = 1
            write_mesh(output, incoming.stem, mesh)
            keep_start(args, output / incoming.name)

        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            _, _, geometry, job, scene = fixture = bundle_fixture(root)
            geometry.positions, geometry.rgb, geometry.tris, geometry.tri_double = rest_geometry()
            geometry.tri_mat = np.zeros(len(geometry.tris), dtype=int)
            limit = len(geometry.positions) // 2
            start_name = "fitted_variant"
            with mock.patch.object(lit_mesh, "MAX_VERTICES", limit):
                mesh_import.write_baked(job, scene, root, start_name, geometry)
                data = (root / (start_name + mesh_bundle.SUFFIX)).read_bytes()
                entries, copies = mesh_bundle.decode(data)
                fixture = (data, *fixture[1:])
                with mock.patch.object(stage.allocate, "check", wraps=stage.allocate.check) as check:
                    start, job, target = run_fit(folder, recolour, fixture=fixture)
                rest = len(geometry.tris)
                stored = rest + len({row["mesh"] for row in copies})
                check.assert_called_once_with(rest + len(copies), stored, None, None)
                final = levels(target.read_bytes(), job.asset_name, True, MESHLET_TRIANGLES, start=start)
            for result in (target.read_bytes(), final):
                self.assert_split_rest(result, job.asset_name)
                actual, placed = mesh_bundle.decode(result)
                self.assertEqual(placed, copies)
                self.assertEqual([row for row in actual if row[0] not in mesh_bundle.rest_asset_names(
                    actual, mesh_bundle.rest_parts(actual, placed))],
                    [row for row in entries if row[0] not in mesh_bundle.rest_asset_names(
                        entries, mesh_bundle.rest_parts(entries, copies))])
                self.assertTrue(np.all(lit_mesh.read_rest_mesh(actual, copies).rgb == 255))

    def test_levels_reject_mismatched_fitted_copy_colours(self):
        self.check_levels_refuse_fitted_colours(
            lambda encoding, count, backs, sets: lcol_asset.encode(encoding, count, backs, [*sets, sets[0]]),
            "LCOL layout differs")

    def test_levels_reject_copy_colours_with_a_mismatched_manifest(self):
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(folder)
            entries, copies = mesh_bundle.decode(start)
            shape = copies[0]["mesh"]
            fitted = mesh_bundle.encode(entries, [row for row in copies if row["mesh"] != shape])
            with self.assertRaises(SettingsError) as caught:
                levels(fitted, job.asset_name, True, MESHLET_TRIANGLES, start=start)
            self.assertIn(shape, str(caught.exception))
            self.assertIn("manifest differs from the start", str(caught.exception))

    def test_levels_reject_truncated_fitted_copy_colours(self):
        self.check_levels_refuse_fitted_colours(
            lambda encoding, count, backs, sets: lcol_asset.encode(encoding, count, backs, sets)[:-1],
            "LCOL sets do not match the entry size")

    def test_levels_reject_foreign_fitted_copy_colours(self):
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(folder)
            entries, copies = mesh_bundle.decode(start)
            rest = mesh_bundle.rest_asset_names(entries, mesh_bundle.rest_parts(entries, copies))
            colour = next(blob for _, kind, blob in entries if kind == lcol_asset.TYPE)
            foreign = lcol_asset.name_for_mesh("foreign")
            fitted = mesh_bundle.encode([row for row in entries if row[0] in rest]
                                        + [(foreign, lcol_asset.TYPE, colour)], [])
            with self.assertRaisesRegex(SettingsError, "foreign"):
                levels(fitted, job.asset_name, True, MESHLET_TRIANGLES, start=start)

    def test_levels_reject_truncated_fitted_bundle(self):
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(folder)
            with self.assertRaisesRegex(SettingsError, "fitted bundle.*size"):
                levels(start[:-1], job.asset_name, True, MESHLET_TRIANGLES, start=start)

    def test_levels_check_fitted_copy_layout_before_decoding_sets(self):
        declared_sets = 1_000_000
        self.check_levels_refuse_fitted_colours(
            lambda encoding, count, backs, _: lcol_asset.HEADER.pack(
                lcol_asset.VERSION, encoding, declared_sets, count, backs),
            "LCOL layout differs")

    def check_levels_refuse_fitted_colours(self, change, reason):
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as folder:
            start, _, _, job, _ = bundle_fixture(folder)
            entries, copies = mesh_bundle.decode(start)
            copy = copies[0]["mesh"]
            key = lcol_asset.name_for_mesh(copy)
            fitted = mesh_bundle.encode([(name, kind, change(*lcol_asset.decode(blob)) if name == key else blob)
                                         for name, kind, blob in entries], copies)
            with self.assertRaises(SettingsError) as caught:
                levels(fitted, job.asset_name, True, MESHLET_TRIANGLES, start=start)
            self.assertIn(copy, str(caught.exception))
            self.assertIn(reason, str(caught.exception))

    def test_repeated_bakes_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            first = bundle_fixture(directory)[0]
            second = bundle_fixture(directory)[0]
        self.assertEqual(first, second)

    def check_whole_import(self, all_carved=False):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            budget = 3 * len(TRIANGLES)
            variant = VARIANT.replace("triangles = 10", f"triangles = {budget}")
            longest = np.linalg.norm(np.ptp(POINTS * 2, axis=0))
            simplify = SIMPLIFY.replace("dense_edge = 1.0", f"dense_edge = {longest}")
            path = write_import(root, output='[output]\n', body=simplify + variant +
                                f'[[objects.meshes]]\nmatch = {{ object = "{"*" if all_carved else "prop*"}" }}\nseam = "free"\n')
            (root / 'm.obj').write_text(obj_text([('prop_a', POINTS, TRIANGLES),
                                                 ('prop_b', POINTS + [8, 0, 0], TRIANGLES),
                                                 ('rest', POINTS * 2 + [16, 0, 0], TRIANGLES)]))
            job = albedo_jobs(load_import_settings(path))[0]
            merged = mesh_import.bake_geometry(job, None)
            mesh_import.write_baked(job, None, root, job.asset_name)
            output = root / (job.asset_name + mesh_bundle.SUFFIX)
            first = output.read_bytes()
            mesh_import.write_baked(job, None, root, job.asset_name)
            self.assertEqual(first, output.read_bytes())
            entries, copies = mesh_bundle.decode(first)
            self.assertEqual(len(copies), 3 if all_carved else 2)
            blobs = {name: data for name, kind, data in entries if kind == mesh_asset.TYPE}
            actual = canonical(np.rint(merged.positions * mesh_import.POSITION_SCALE), merged.tris)
            emitted = actual.copy()
            emitted.clear()
            rest = [dict(mesh=job.asset_name, matrix=np.eye(3), position=np.zeros(3))] if job.asset_name in blobs else []
            for row in [*rest, *copies]:
                back = root / 'read.bundle'
                back.write_bytes(blobs[row['mesh']])
                mesh = read_lit_mesh(blobs[row["mesh"]])
                world = mesh.pos @ np.asarray(row['matrix']).T + np.asarray(row['position']) * mesh.position_scale
                emitted.update(canonical(np.rint(world), mesh.tris))
            self.assertEqual(emitted, actual)

    @needs_llvm
    def test_whole_import_preserves_merged_geometry(self):
        self.check_whole_import()

    @needs_llvm
    def test_an_import_can_carve_every_source_object(self):
        self.check_whole_import(all_carved=True)

    def test_a_fitted_renderer_s_start_bakes_its_rest_without_levels_and_its_copies_with_them(self):
        baked = []
        real = lit_mesh.build_lit_mesh

        def recording(*args, **options):
            baked.append(options["lod"])
            return real(*args, **options)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(mesh_import, "build_lit_mesh", recording), \
                mock.patch.object(lit_mesh, "build_lit_mesh", recording):
            bundle_fixture(directory, lod=True, fit=SimpleNamespace())
        self.assertFalse(baked[0])
        self.assertTrue(len(baked) > 1 and all(baked[1:]))

    def test_the_fit_bakes_levels_when_the_import_asks_for_them(self):
        for lod in (False, True):
            with self.subTest(lod=lod), tempfile.TemporaryDirectory() as directory:
                asked = []
                run_fit(directory, lambda args: asked.append('--lod' in args) or keep_start(args), lod=lod)
                self.assertEqual(asked, [False])

    def test_fit_replaces_the_rest_and_copy_colours(self):
        from r3d.lod.levels_stage import levels

        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            fixture_job = bundle_fixture(directory)[3]

            def fit_main(args):
                raw = pathlib.Path(args[args.index('--start') + 1])
                self.assertEqual(raw.suffix, '.bundle')
                self.assertEqual(args[args.index('--copies') + 1], str(start_path(work, fixture_job)))
                self.assertEqual(args[args.index('--copy-poses') + 1], str(work / 'probes_held_out.txt'))
                products, copied = mesh_bundle.decode(raw.read_bytes())
                blob = bytearray(products[0][2])
                blob[mesh_asset.read_mesh_header(blob).colors_at] ^= 1
                out = pathlib.Path(args[args.index('--out') + 1])
                out.mkdir()
                entries, _ = mesh_bundle.decode(start_path(work, fixture_job).read_bytes())
                colours = [(name, kind, data[:lcol_asset.HEADER.size] + bytes(len(data) - lcol_asset.HEADER.size))
                           for name, kind, data in entries if kind == lcol_asset.TYPE]
                (out / raw.name).write_bytes(
                    mesh_bundle.encode([(products[0][0], mesh_asset.TYPE, blob), *colours], copied))
            data, job, target = run_fit(directory, fit_main)
            final = parse_pack(levels(target.read_bytes(), job.asset_name, True, MESHLET_TRIANGLES, start=data))
            before, after = parse_pack(data), parse_pack(target.read_bytes())
            self.assertNotEqual(before.pop(job.asset_name), after.pop(job.asset_name))
            for name in [name for name, (kind, _) in before.items() if kind == lcol_asset.TYPE]:
                self.assertEqual(final[name], after[name])
                self.assertNotEqual(before.pop(name), after.pop(name))
            self.assertEqual(before, after)


def rest_geometry(second_only=False):
    first = np.array([[0., 0, 0], [4, 0, 0], [0, 4, 0]])
    second = first + [8, 0, 0]
    positions = second if second_only else np.concatenate([first, second])
    tris = np.arange(len(positions)).reshape(-1, 3)
    double = np.array([1] if second_only else [0, 1])
    return positions, np.full(positions.shape, 80), tris, double


def start_path(work, job):
    return work / (job.asset_name + '.start' + mesh_bundle.SUFFIX)


def keep_start(args, rest=None):
    """A fit that carries the start colours alongside an optional fitted rest."""
    raw = pathlib.Path(args[args.index('--start') + 1])
    out = pathlib.Path(args[args.index('--out') + 1])
    out.mkdir(exist_ok=True)
    entries, rows = mesh_bundle.decode((raw if rest is None else rest).read_bytes())
    if '--copies' in args:
        copies, _ = mesh_bundle.decode(pathlib.Path(args[args.index('--copies') + 1]).read_bytes())
        entries.extend(entry for entry in copies if entry[1] == lcol_asset.TYPE)
    (out / raw.name).write_bytes(mesh_bundle.encode(entries, rows))


def run_fit(directory, fit_main, lod=None, path=True, fixture=None, triangles=None):
    """Runs the fit stage on the fixture's start with `fit_main` standing in for the fit, the scene camera with a
    path or without one. Returns the start's bytes, the job and the fitted bundle."""
    work = pathlib.Path(directory)
    data, _, _, job, scene = bundle_fixture(directory) if fixture is None else fixture
    scene.objects = [*scene.objects, scene.camera]
    if path:
        from anim_probe import write_camera_clip

        animation = write_camera_clip(work)
        scene.camera.components["director"] = SimpleNamespace(animation=animation, bind={"camera": "camera"})
    if lod is not None:
        job.settings.lod = lod
    start_path(work, job).write_bytes(data)
    job.renderer.variant = SimpleNamespace(name='fixture', triangles=triangles)
    job.renderer.fit = SimpleNamespace(steps=1, batch=1, laplacian=0, normal_weight=0,
                                       surface_weight=0, surface_margin=0)
    target = work / (job.asset_name + mesh_bundle.SUFFIX)
    with mock.patch.dict(sys.modules, {'r3d.appearance_simplify': SimpleNamespace(main=fit_main)}):
        stage.fit(work / 'scene.scene.toml', scene, job, work, start=start_path(work, job),
                  target=target)
    return data, job, target


class FitCommandTests(unittest.TestCase):
    """The command line the fit stage hands the fit: which sets, in which order, and the closure views."""

    def command(self, path=True):
        asked = []
        with tempfile.TemporaryDirectory() as directory:
            run_fit(directory, lambda args: asked.append(args) or keep_start(args), path=path)
            work = str(pathlib.Path(directory))
        return [pathlib.Path(arg).name if arg.startswith(work) else arg for arg in asked[0]]

    @staticmethod
    def values(args, flag):
        return [args[i + 1] for i, arg in enumerate(args) if arg == flag]

    def test_fit_reports_missing_drawn_copy_colour_sets(self):
        def rest_only(args):
            start = pathlib.Path(args[args.index("--start") + 1])
            out = pathlib.Path(args[args.index("--out") + 1])
            out.mkdir()
            (out / start.name).write_bytes(start.read_bytes())

        with tempfile.TemporaryDirectory() as folder:
            fixture = bundle_fixture(folder)
            _, copies = mesh_bundle.decode(fixture[0])
            with self.assertRaisesRegex(SettingsError, "fit output must contain the colour sets of the drawn copies") as caught:
                run_fit(folder, rest_only, fixture=fixture)
            self.assertIn("missing", str(caught.exception))
            for row in copies:
                self.assertIn(lcol_asset.name_for_mesh(row["mesh"]), str(caught.exception))

    def test_a_probe_fit_with_a_path_trains_on_probes(self):
        args = self.command()
        self.assertEqual(self.values(args, '--poses'), ['probes.txt'])
        self.assertEqual(self.values(args, '--reference'), ['reference_probes'])

    def test_a_camera_without_a_path_fits_on_the_probe_sets_alone(self):
        args = self.command(path=False)
        self.assertEqual(self.values(args, '--poses'), ['probes.txt'])
        self.assertEqual(self.values(args, '--held-out-poses'), ['probes_held_out.txt'])
        self.assertNotIn('--budget', args)

    def test_fits_check_the_split_rest_against_the_variant_triangle_limit(self):
        start_count, fitted_count = 2, 4
        split_count = fitted_count - start_count
        with tempfile.TemporaryDirectory() as directory:
            data, _, _, job, _ = bundle_fixture(directory, positions=POINTS, triangles=TRIANGLES[:fitted_count])
            entries, _ = mesh_bundle.decode(data)
            rest = [entry for entry in entries if entry[0] == job.asset_name]

            def fitted(args):
                keep_start(args)
                out = pathlib.Path(args[args.index('--out') + 1])
                name = pathlib.Path(args[args.index('--start') + 1]).name
                (out / name).write_bytes(mesh_bundle.encode(rest, []))
                (out / 'stretch.json').write_text(json.dumps({'split_triangles': split_count}), encoding='utf-8')

            for limit in (fitted_count - 1, fitted_count):
                with self.subTest(limit=limit):
                    work = pathlib.Path(directory) / f'triangles-{limit}'
                    work.mkdir()
                    start = bundle_fixture(work, positions=POINTS, triangles=TRIANGLES[:start_count], shapes=0)
                    options = dict(triangles=limit, fixture=start)
                    if limit < fitted_count:
                        message = (rf"start rest {start_count}.*split added {split_count}.*"
                                   rf"reserve {allocate.split_reserve(start_count)} at SPLIT_RATE.*raise SPLIT_RATE")
                        with self.assertRaisesRegex(SettingsError, message):
                            run_fit(work, fitted, **options)
                    else:
                        _, job, target = run_fit(work, fitted, **options)
                        entries, _ = mesh_bundle.decode(target.read_bytes())
                        self.assertEqual(len(read_bundle_mesh(entries, job.asset_name).tris), limit)

    def test_the_path_does_not_change_the_fit_command(self):
        args = self.command()
        self.assertEqual(args, self.command(path=False))
        self.assertEqual(self.values(args, '--held-out-reference'), ['reference_probes_held_out'])
        self.assertEqual(self.values(args, '--copy-poses'), ['probes_held_out.txt'])
        self.assertIn('--closure', args)
        self.assertNotIn('--score-held-out', args)


class FitCopiesTests(unittest.TestCase):
    """The fit draws a carved start's copies where the board does, and gates what the fit did to them."""

    def placed(self, flat=False):
        from r3d.fit.copies import placed_copies

        with tempfile.TemporaryDirectory() as directory:
            data, copies, _geometry, job, _scene = bundle_fixture(directory, flat=flat)
            start = pathlib.Path(directory) / ('start' + mesh_bundle.SUFFIX)
            start.write_bytes(data)
            return placed_copies(start, flat), copies

    def test_each_copy_is_placed_under_its_transform_with_its_own_colours(self):
        mesh, copies = self.placed()
        drawn = {(tuple(np.round(corner, 6)), tuple(np.round(colour * 255))) for tri in mesh.tris
                 for corner, colour in zip(mesh.points[mesh.vertex_point[tri]], mesh.rgb[tri])}
        expected = {(tuple(np.round(corner, 6)), tuple(colour)) for _instance, (p, rgb, t, _labels) in copies
                    for tri in t for corner, colour in zip(p[tri], rgb[tri])}
        self.assertEqual(drawn, expected)
        self.assertFalse(mesh.flat)

    def test_a_flat_start_draws_each_copy_triangle_in_its_face_colour(self):
        from r3d.lit_mesh import panel_colour, rgb888

        mesh, copies = self.placed(flat=True)
        self.assertTrue(mesh.flat)
        self.assertEqual((len(mesh.rgb), len(mesh.tris)), (len(copies), len(copies)))
        face = rgb888(panel_colour(np.full((1, 3), 80)))[0]
        np.testing.assert_array_equal(np.rint(mesh.rgb * 255), np.tile(face, (len(copies), 1)))

    def test_placements_share_parameters_only_with_their_own_mesh_and_set(self):
        from r3d.fit.copies import placed_copy_cuts

        with tempfile.TemporaryDirectory() as folder:
            for flat in (False, True):
                with self.subTest(flat=flat):
                    data, *_ = bundle_fixture(folder, flat=flat)
                    entries, (first, second, mirrored) = mesh_bundle.decode(data)
                    shared = {**second, "colour_set": first["colour_set"]}
                    shared["name"] += "-shared"
                    path = pathlib.Path(folder) / "copies.bundle"
                    path.write_bytes(mesh_bundle.encode(entries, [first, shared, second, mirrored]))
                    copies = placed_copy_cuts(path, flat)
                    first_ids, shared_ids, second_ids, mirrored_ids = np.split(copies.fine.front, 4)
                    np.testing.assert_array_equal(first_ids, shared_ids)
                    self.assertFalse(set(first_ids) & set(second_ids))
                    self.assertFalse(set(first_ids) & set(mirrored_ids))
                    trained = copies.rgb.copy()
                    trained[first_ids] = 0.25
                    trained[second_ids] = 0.75
                    np.testing.assert_array_equal(copies.rgb[copies.fine.front], copies.fine.mesh.rgb)
                    np.testing.assert_array_equal(trained[shared_ids], trained[first_ids])
                    self.assertTrue(np.all(trained[second_ids] != trained[first_ids]))

    def test_copy_colours_round_trip_across_levels(self):
        from r3d.fit.copies import placed_copy_cuts, write_colours
        from r3d.lit_mesh import back_rows, panel_colour
        from r3d.lod.bake_levels import bake_lit_mesh
        from test_r3d_lod_bake import wavy_grid

        for flat in (False, True):
            with self.subTest(flat=flat), tempfile.TemporaryDirectory() as folder:
                points, rgb, triangles, double = wavy_grid()
                mesh = lit_mesh.build_lit_mesh(points, None if flat else rgb, triangles, double, lod=True,
                                               face_rgb=rgb[triangles[:, 0]] if flat else None,
                                               colourless=True, mesh_builder=bake_lit_mesh)
                encoding = lcol_asset.RGB565 if flat else lcol_asset.RGB888
                positions = mesh.pos[mesh.tris].sum(axis=1) if flat else mesh.pos
                level0 = np.zeros(len(positions), dtype=bool)
                for (vb, vc, tb, tc, *_), (own, _) in zip(mesh.clusters, mesh.lod):
                    if own == mesh_asset.LOD_NONE:
                        base, count = (tb, tc) if flat else (vb, vc)
                        level0[base:base + count] = True
                self.assertTrue((~level0).any())
                backs = back_rows(mesh.clusters, np.arange(len(positions)), not flat)
                self.assertTrue(level0[backs].any())
                self.assertTrue((~level0[backs]).any())
                original = bytes((len(positions) + len(backs)) * lcol_asset.STRIDES[encoding])
                data, *_ = bundle_fixture(folder)
                _, (row, *_) = mesh_bundle.decode(data)
                row = {**row, "mesh": "prototype", "colour_set": 0}
                key = lcol_asset.name_for_mesh(row["mesh"])
                geometry = bundle_entries(row["mesh"], mesh)
                entries = [*geometry, (key, lcol_asset.TYPE,
                                       lcol_asset.encode(encoding, len(positions), len(backs), [original, original]))]
                path = pathlib.Path(folder) / "copies.bundle"
                path.write_bytes(mesh_bundle.encode(entries, [row]))
                copies = placed_copy_cuts(path, flat)
                fine_positions = positions[level0]
                _, position_key = np.unique(fine_positions, axis=0, return_inverse=True)
                front = np.repeat((position_key.reshape(-1) % 256)[:, None], 3, axis=1)
                back = 255 - front
                rgb = np.concatenate([front, back], axis=1)
                self.assertEqual(rgb.shape, copies.rgb.shape)
                replacements = write_colours(copies, rgb)
                loaded, rows = mesh_bundle.decode(mesh_bundle.encode([*geometry, *replacements], [row]))
                self.assertEqual(rows, [row])
                self.assertEqual([entry for entry in loaded if entry[0] != key], sorted(geometry))
                got_encoding, count, back_count, sets = lcol_asset.decode(next(blob for name, _, blob in loaded if name == key))
                self.assertEqual((got_encoding, count, list(map(len, sets))),
                                 (encoding, len(positions), [len(original)] * 2))
                self.assertEqual(back_count, len(backs))
                self.assertEqual(sets[1], original)
                actual = np.frombuffer(sets[0], "<u2" if flat else "u1")
                if not flat:
                    actual = actual.reshape(-1, 3)
                for stored_rows, values in ((np.arange(count), front), (backs, back)):
                    actual_rows = actual[:count] if values is front else actual[count:]
                    is_fine = level0[stored_rows]
                    fine = stored_rows[is_fine]
                    expected = values[np.searchsorted(np.flatnonzero(level0), fine)]
                    if flat:
                        expected = panel_colour(expected)[:, None]
                        actual_rows = actual_rows[:, None]
                    np.testing.assert_array_equal(actual_rows[is_fine], expected)
                    distance = ((positions[stored_rows[~is_fine], None] - positions[fine]) ** 2).sum(-1)
                    nearest = distance == distance.min(axis=1, keepdims=True)
                    matches = (actual_rows[~is_fine, None] == expected[None]).all(axis=-1)
                    self.assertTrue((nearest & matches).any(axis=1).all())

    def test_copy_levels_draw_the_finest_clusters_as_stored(self):
        from r3d.fit.copies import placed_copies
        from r3d.lod.bake_levels import bake_lit_mesh
        from test_r3d_lod_bake import wavy_grid
        mesh = bake_lit_mesh(*wavy_grid())
        self.assertIsNotNone(mesh.lod)
        shown = [c for c, (own, _) in zip(mesh.clusters, mesh.lod) if own == mesh_asset.LOD_NONE]
        vertices = np.concatenate([np.arange(vbase, vbase + vcount) for vbase, vcount, *_ in shown])
        faces = np.concatenate([mesh.tris[tbase:tbase + tcount] for _, _, tbase, tcount, *_ in shown])
        colours = lcol_asset.encode(lcol_asset.RGB888, len(mesh.pos), 0, [mesh.rgb.astype('u1').tobytes()])
        mesh.rgb = None
        with tempfile.TemporaryDirectory() as folder:
            data, _, _, _, _ = bundle_fixture(folder)
            _, copies = mesh_bundle.decode(data)
            row = {**copies[0], "mesh": "prototype", "colour_set": 0}
            entries = bundle_entries("prototype", mesh)
            entries.append((lcol_asset.name_for_mesh("prototype"), lcol_asset.TYPE, colours))
            path = pathlib.Path(folder) / 'copy.bundle'
            path.write_bytes(mesh_bundle.encode(entries, [row]))
            placed = placed_copies(path, flat=False)
        # The finest clusters' own vertices and triangles, in the bundle's order: nothing welded by value.
        np.testing.assert_array_equal(vertices[placed.tris], faces)
        self.assertEqual(len(placed.vertex_point), len(vertices))

    def test_the_fit_leaves_masked_copies_out(self):
        from r3d.texture import texture_asset, uv_transfer
        from r3d.fit.copies import drawn_copies
        entries = [(name, mesh_asset.TYPE, b"") for name in ("shape.a", "cards.b")]
        mesh = SimpleNamespace(pos=np.zeros((4, 3)), tris=np.zeros((2, 3), int), clusters=[(0, 4, 0, 2)])
        luvs = uv_transfer.card_luvs(mesh, np.zeros((4, 2)), [0])
        texture = texture_asset.mask_texture(np.ones((4, 4), bool), 1)
        entries += [(uv_transfer.name_for_mesh("cards.b"), uv_transfer.TYPE, uv_transfer.pack_luvs(luvs)),
                    (uv_transfer.texture_name("cards.b", 0), texture_asset.TYPE, texture_asset.pack_ltex(texture))]
        rows = [{"mesh": "shape.a"}, {"mesh": "cards.b"}, {"mesh": "shape.a"}]
        self.assertEqual(drawn_copies(entries, rows), [rows[0], rows[2]])
        luvs.materials[:] = uv_transfer.NONE
        luvs.codes[:] = uv_transfer.PLAIN
        entries[-2] = (uv_transfer.name_for_mesh("cards.b"), uv_transfer.TYPE, uv_transfer.pack_luvs(luvs))
        self.assertEqual(drawn_copies(entries, rows), [rows[0], rows[2]])

    def test_a_double_sided_copy_keeps_its_back_colours_in_its_set_and_the_fit_draws_them_beside_its_front(self):
        """The copies load their back colours whatever the rest holds, and a rest with only fronts is widened to
        match, its front again behind, as a mesh without back colours draws."""
        from r3d.fit.copies import joined, matched, placed_copies

        with tempfile.TemporaryDirectory() as directory:
            data, copies, _geometry, _job, _scene = bundle_fixture(directory, materials=(1, 1, 1), back=200)
            entries, _rows = mesh_bundle.decode(data)
            sets = [(name, lcol_asset.decode(blob)) for name, kind, blob in entries if kind == lcol_asset.TYPE]
            start = pathlib.Path(directory) / ('start' + mesh_bundle.SUFFIX)
            start.write_bytes(data)
            sided = placed_copies(start, False)
        self.assertTrue(sets and all(count == back for _, (_, count, back, _) in sets),
                        "a double-sided copy's set does not hold a back colour per vertex")
        self.assertEqual(sided.rgb.shape[1], 6)
        backs = {tuple(np.rint(row * 255)) for row in sided.rgb[:, 3:]}
        self.assertEqual(backs, {(200 + k,) * 3 for k in range(len(copies))})
        self.assertFalse(np.array_equal(sided.rgb[:, 3:], sided.rgb[:, :3]))
        rest = sided._replace(rgb=np.full((len(sided.rgb), 3), 0.5))
        widened, kept = matched(rest, sided)
        np.testing.assert_array_equal(widened.rgb, np.full((len(sided.rgb), 6), 0.5))
        np.testing.assert_array_equal(kept.rgb, sided.rgb)
        drawn = joined(rest, sided)
        self.assertEqual(drawn.rgb.shape, (2 * len(sided.rgb), 6))
        np.testing.assert_array_equal(drawn.rgb[len(sided.rgb):], sided.rgb)

    def test_copies_must_be_shaded_as_their_rest_is(self):
        from r3d.fit.copies import placed_copies

        with tempfile.TemporaryDirectory() as directory:
            start = pathlib.Path(directory) / ('start' + mesh_bundle.SUFFIX)
            start.write_bytes(bundle_fixture(directory, flat=True)[0])
            with self.assertRaisesRegex(ValueError, "flat"):
                placed_copies(start, flat=False)

    def test_joined_copies_index_their_own_vertices_and_points_after_the_rest(self):
        from r3d.fit.copies import joined

        mesh, _copies = self.placed()
        both = joined(mesh, mesh)
        np.testing.assert_array_equal(both.points[both.vertex_point[both.tris[len(mesh.tris):]]],
                                      mesh.points[mesh.vertex_point[mesh.tris]])
        np.testing.assert_array_equal(both.rgb[both.tris[len(mesh.tris):]], mesh.rgb[mesh.tris])
        self.assertIs(joined(mesh, None), mesh)

    def test_the_gate_fails_a_fit_that_hides_more_copy_pixels_than_its_start(self):
        from r3d.fit.copies import HIDDEN_MEAN_GROWTH, HIDDEN_WORST_GROWTH, check_hidden_copies

        # A hundred held-out poses, so one pose's growth moves the mean by a hundredth of it.
        start = np.linspace(0.0, 0.002, 100)
        worst = start.copy()
        worst[-1] += 0.99 * HIDDEN_WORST_GROWTH
        for fitted in (start + 0.99 * HIDDEN_MEAN_GROWTH, start - 0.001, worst):
            check_hidden_copies(start, fitted)
        worst[-1] += 0.02 * HIDDEN_WORST_GROWTH
        for fitted in (start + 1.01 * HIDDEN_MEAN_GROWTH, worst):
            with self.subTest(fitted=fitted), self.assertRaisesRegex(ValueError, "hides the copies"):
                check_hidden_copies(start, fitted)


class BundlePackTests(SceneFiles):
    def bundle_scene(self):
        write_import(self.root, 'a.import.toml', output='[output]\n',
                     body=SIMPLIFY + '[[variants]]\nname = "a"\ntriangles = 10\n[[objects.meshes]]\nmatch = { material = "m" }\n')
        data = bundle_fixture(self.root)[0]
        entries, copies = mesh_bundle.decode(data)
        entries = [('a' if name == 'hall.atrium' else name, kind, blob) for name, kind, blob in entries]
        path = self.root / ('a' + mesh_bundle.SUFFIX)
        path.write_bytes(mesh_bundle.encode(entries, copies))
        return self.scene(renderer('a.import.toml', extra='variant = "a"\n')), path

    def test_pack_draws_each_shapes_copies_from_one_batch(self):
        source, bundle = self.bundle_scene()
        entries = parse_pack(build_pack.pack_bytes([source])['hall'])
        products, copies = mesh_bundle.decode(bundle.read_bytes())
        self.assertEqual(set(entries), {'hall', *(name for name, _, _ in products)})
        self.assertNotIn(mesh_bundle.MANIFEST, entries)
        scene = scene_asset.decode(entries['hall'][1])
        shapes = sorted({copy['mesh'] for copy in copies})
        # The authored renderer, then one entity and renderer a shape: no entity a copy.
        self.assertEqual(len(scene['entities']), 1 + len(shapes))
        self.assertEqual(sorted(r['mesh'] for r in scene['renderers'][1:]), shapes)
        self.assertEqual(len(scene['batches']), len(shapes))
        for batch in scene['batches']:
            renderer = scene['renderers'][batch['renderer']]
            entity = scene['entities'][renderer['entity']]
            self.assertEqual(entity['parent'], 0)
            self.assertEqual(entity['name'], build_pack.batch_name(scene['entities'][0]['name'], renderer['mesh']))
            authored = [c for c in copies if c['mesh'] == renderer['mesh']]
            self.assertEqual(len(batch['copies']), len(authored))
            # Each authored copy comes back once, within a step of its chunk's reach, which
            # its batch's extent bounds, turned as it was and with its own colours.
            extent = max(max(c['position'][a] for c in authored) - min(c['position'][a] for c in authored)
                         for a in range(3))
            step = extent / copy_batches.STEPS
            unmatched = list(batch['copies'])
            for copy in authored:
                found = next((d for d in unmatched if d[2] == copy['colour_set']
                              and all(abs(a - b) <= step + 1e-5 * max(1.0, abs(a))
                                      for a, b in zip(copy['position'], d[1]))), None)
                self.assertIsNotNone(found, copy['name'])
                unmatched.remove(found)
                for row, expected in zip(found[0], copy['matrix']):
                    for a, b in zip(row, expected):
                        self.assertAlmostEqual(a, b, delta=1e-3)

    def test_pack_draws_extra_rest_parts_as_identity_children(self):
        source, bundle = self.bundle_scene()
        entries, copies = mesh_bundle.decode(bundle.read_bytes())
        part = mesh_bundle.part_name("a", 1)
        entries.extend(bundle_entries(part, lit_mesh.bake_lit_mesh(*rest_geometry(second_only=True))))
        bundle.write_bytes(mesh_bundle.encode(entries, copies))
        packed = parse_pack(build_pack.pack_bytes([source])["hall"])
        scene = scene_asset.decode(packed["hall"][1])
        extra = next(row for row in scene["renderers"] if row["mesh"] == part)
        entity = scene["entities"][extra["entity"]]
        self.assertEqual(entity["parent"], 0)
        self.assertEqual(extra["colour_set"], scene_asset.COLOUR_SET_OWN)
        np.testing.assert_array_equal(entity["matrix"], np.eye(3))
        np.testing.assert_array_equal(entity["position"], np.zeros(3))
        self.assertEqual(sum(mesh_asset.read_mesh_header(packed[row["mesh"]][1]).triangles
                             for row in scene["renderers"] if row["colour_set"] == scene_asset.COLOUR_SET_OWN), 2)

    def test_pack_validates_copy_colour_sets_before_discarding_the_manifest(self):
        source, bundle = self.bundle_scene()
        entries, copies = mesh_bundle.decode(bundle.read_bytes())
        copies[0]['colour_set'] = scene_asset.COLOUR_SET_OWN - 1
        bundle.write_bytes(mesh_bundle.encode(entries, copies))
        with self.assertRaisesRegex(ValueError, 'LCOL'):
            build_pack.pack_bytes([source])

    def test_pack_refuses_an_unknown_manifest_version(self):
        source, bundle = self.bundle_scene()
        entries = parse_pack(bundle.read_bytes())
        kind, raw = entries[mesh_bundle.MANIFEST]
        manifest = bytearray(raw)
        fields = list(mesh_bundle.HEADER.unpack_from(manifest))
        fields[0] = mesh_bundle.VERSION + 1
        mesh_bundle.HEADER.pack_into(manifest, 0, *fields)
        entries[mesh_bundle.MANIFEST] = kind, manifest
        bundle.write_bytes(encode_pack([(name, kind, data) for name, (kind, data) in entries.items()]))
        with self.assertRaisesRegex(PackError, 'unknown.*version'):
            build_pack.pack_bytes([source])


if __name__ == '__main__':
    unittest.main()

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
from r3d import build_pack, lcol_asset, lod_asset, mesh_bundle, mesh_import, mesh_asset, scene_asset, rebake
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


def bundle_fixture(directory, flat=False, lod=False, fit=None, positions=None, triangles=None, materials=(0, 0, 0),
                   shapes=1, recorder=None, name=None, back=None):
    p = np.asarray(positions) if positions is not None else np.array([[0., 0, 0], [4, 0, 0], [0, 4, 0]])
    t = np.asarray(triangles) if triangles is not None else np.array([[0, 1, 2]])
    rgb = np.full(p.shape, 80)
    labels = np.zeros(len(t), dtype=int)
    rule = {'match': {'material': 'prop'}, 'triangles': 1}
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
                               scale={}, shapes=[dict(shape, rule={**rule, 'triangles': 1 + k}) for k in range(shapes)],
                               src=SimpleNamespace(names=['prop', 'leaf'], object_names=['a', 'b', 'c']))
    obj = SimpleNamespace(name='atrium', matrix=np.diag([2., 3, 4]).tolist(), position=[5., 6, 7],
                          kind='mesh_renderer', animator=None)
    renderer = SimpleNamespace(face_samples=(1, 1, 1, None) if flat else None, bake=True, fit=fit)
    job = SimpleNamespace(object=obj, renderer=renderer, asset_name='hall.atrium',
                          settings=SimpleNamespace(meshlet_triangles=MESHLET_TRIANGLES, double_sided=['leaf'], lod=lod,
                                                    morph=False, fit=SimpleNamespace(probes=None)))
    scene = SimpleNamespace(objects=[obj], renderers=[job], lights=[],
                            camera=SimpleNamespace(component=SimpleNamespace(path='path')))
    with mock.patch.object(mesh_import, 'flat_colours', side_effect=[np.full((1, 3), value) for value in (80, 80, 81, 82)]):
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
            bake = SimpleNamespace(job=job, scene=scene, suffix=mesh_bundle.SUFFIX)
            prepared = work / "prepare"
            with mock.patch.object(mesh_import, "bake_geometry", return_value=geometry), \
                 mock.patch.object(fitted_variant, "reference_inputs"), \
                 mock.patch.object(fitted_variant, "prepare_references"), \
                 mock.patch.object(produce, "record", side_effect=lambda bake, path, cache: (path.name, path.read_bytes())):
                fitted_variant.prepare(None, scene, job, prepared)
                name, baked = produce.produce_mesh(bake, None, {})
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
        stride = NAME_BYTES * 2 + struct.calcsize('<12fH') + mesh_bundle.METADATA.size
        self.assertEqual(mesh_bundle.HEADER.unpack_from(raw)[3], mesh_bundle.HEADER.size + len(copies) * stride)
        self.assertEqual(mesh_bundle.decode_manifest(mesh_bundle.encode_manifest(copies)), copies)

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
                    packed = mesh_import.panel_colour(expected).tobytes() if flat else expected.astype('u1').tobytes()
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
        old = mesh_bundle.rest_name(entries, copies)
        curves = curve_asset.write_curves([Curve(np.array([[0., 0, 0], [1, 0, 0]]), np.full(2, 0.5), np.full((2, 3), 0.5))], 1)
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

    def test_repeated_bakes_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            first = bundle_fixture(directory)[0]
            second = bundle_fixture(directory)[0]
        self.assertEqual(first, second)

    def check_whole_import(self, all_carved=False):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path = write_import(root, output='[output]\n', body=SIMPLIFY + VARIANT +
                                f'[[objects.meshes]]\nmatch = {{ object = "{"*" if all_carved else "prop*"}" }}\ntriangles = 4\nseam = "free"\n')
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
        real = mesh_import.build_lit_mesh

        def recording(*args, **options):
            baked.append(options["lod"])
            return real(*args, **options)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(mesh_import, "build_lit_mesh", recording):
            bundle_fixture(directory, lod=True, fit=SimpleNamespace())
        self.assertFalse(baked[0])
        self.assertTrue(len(baked) > 1 and all(baked[1:]))

    def test_the_fit_bakes_levels_when_the_import_asks_for_them(self):
        for lod in (False, True):
            with self.subTest(lod=lod), tempfile.TemporaryDirectory() as directory:
                asked = []
                run_fit(directory, lambda args: asked.append('--lod' in args) or keep_start(args), lod=lod)
                self.assertEqual(asked, [False])

    def test_fit_changes_only_the_rest_of_a_start_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            fixture_job = bundle_fixture(directory)[3]

            def fit_main(args):
                raw = pathlib.Path(args[args.index('--start') + 1])
                self.assertEqual(raw.suffix, '.bundle')
                self.assertEqual(args[args.index('--copies') + 1], str(start_path(work, fixture_job)))
                self.assertEqual(args[args.index('--copy-poses') + 1], str(work / 'held_out.txt'))
                products, copied = mesh_bundle.decode(raw.read_bytes())
                blob = bytearray(products[0][2])
                blob[mesh_asset.read_mesh_header(blob).colors_at] ^= 1
                out = pathlib.Path(args[args.index('--out') + 1])
                out.mkdir()
                (out / raw.name).write_bytes(mesh_bundle.encode([(products[0][0], mesh_asset.TYPE, blob)], copied))
            data, job, target = run_fit(directory, fit_main)
            before, after = parse_pack(data), parse_pack(target.read_bytes())
            self.assertNotEqual(before.pop(job.asset_name), after.pop(job.asset_name))
            self.assertEqual(before, after)


def start_path(work, job):
    return work / (job.asset_name + '.start' + mesh_bundle.SUFFIX)


def keep_start(args):
    """A fit that writes its start back unchanged."""
    raw = pathlib.Path(args[args.index('--start') + 1])
    out = pathlib.Path(args[args.index('--out') + 1])
    out.mkdir()
    (out / raw.name).write_bytes(raw.read_bytes())


def run_fit(directory, fit_main, lod=None, path=True, shaping=None, triangles=2, split_reserve=0, prune_budget=1,
            sweep_budget=None, start_count=None):
    """Runs the fit stage on the fixture's start with `fit_main` standing in for the fit, the scene camera with a
    path or without one and the import's fit `shaping` when given; returns the start's bytes, the job and the
    fitted bundle."""
    work = pathlib.Path(directory)
    geometry = {} if start_count is None else dict(positions=POINTS, triangles=TRIANGLES[:start_count])
    data, _, _, job, scene = bundle_fixture(directory, **geometry)
    scene.camera.component.path = 'path' if path else None
    if lod is not None:
        job.settings.lod = lod
    if shaping is not None:
        job.settings.fit = shaping
    start_path(work, job).write_bytes(data)
    job.renderer.variant = SimpleNamespace(name='fixture', triangles=triangles, split_reserve=split_reserve)
    job.renderer.fit = SimpleNamespace(steps=1, batch=1, laplacian=0, normal_weight=0,
                                       surface_weight=0, surface_margin=0, budget=prune_budget)
    target = work / (job.asset_name + mesh_bundle.SUFFIX)
    with mock.patch.dict(sys.modules, {'r3d.appearance_simplify': SimpleNamespace(main=fit_main)}):
        stage.fit(work / 'scene.scene.toml', scene, job, work, budget=sweep_budget, start=start_path(work, job),
                  target=target)
    return data, job, target


class FitCommandTests(unittest.TestCase):
    """The command line the fit stage hands the fit: which sets, in which order, and the closure views."""

    def command(self, path=True, probes=None):
        asked = []
        shaping = SimpleNamespace(probes=probes)
        with tempfile.TemporaryDirectory() as directory:
            run_fit(directory, lambda args: asked.append(args) or keep_start(args), path=path, shaping=shaping)
            work = str(pathlib.Path(directory))
        return [pathlib.Path(arg).name if arg.startswith(work) else arg for arg in asked[0]]

    @staticmethod
    def values(args, flag):
        return [args[i + 1] for i, arg in enumerate(args) if arg == flag]

    def test_the_path_sets_come_before_the_probe_sets(self):
        args = self.command(probes=SimpleNamespace())
        self.assertEqual(self.values(args, '--poses'), ['train.txt', 'train_landscape.txt', 'probes.txt'])
        self.assertEqual(self.values(args, '--reference'), ['reference', 'reference_landscape', 'reference_probes'])
        self.assertEqual(self.values(args, '--coverage-poses'), ['coverage.txt', 'probes.txt'])

    def test_a_camera_without_a_path_fits_on_the_probe_sets_alone(self):
        args = self.command(path=False, probes=SimpleNamespace())
        self.assertEqual(self.values(args, '--poses'), ['probes.txt'])
        self.assertEqual(self.values(args, '--coverage-poses'), ['probes.txt'])
        self.assertEqual(self.values(args, '--held-out-poses'), ['probes_held_out.txt'])
        self.assertNotIn('--budget', args)

    def test_a_pruned_fit_reserves_splits_in_both_the_recipe_and_sweep_budget(self):
        for sweep, expected in ((None, '2'), (4, '3')):
            with self.subTest(sweep=sweep), tempfile.TemporaryDirectory() as directory:
                fit_main = mock.Mock(side_effect=keep_start)
                run_fit(directory, fit_main, triangles=5, split_reserve=1, prune_budget=3, sweep_budget=sweep)
                self.assertEqual(self.values(fit_main.call_args.args[0], '--budget'), [expected])

    def test_fits_check_the_rest_against_the_full_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            data, _, _, job, _ = bundle_fixture(directory, positions=POINTS, triangles=TRIANGLES[:4])
            entries, _ = mesh_bundle.decode(data)
            rest = [entry for entry in entries if entry[0] == job.asset_name]

            def fitted(args):
                keep_start(args)
                out = pathlib.Path(args[args.index('--out') + 1])
                name = pathlib.Path(args[args.index('--start') + 1]).name
                (out / name).write_bytes(mesh_bundle.encode(rest, []))
                (out / 'stretch.json').write_text(json.dumps({'split_triangles': 2}), encoding='utf-8')

            for limit_name, start_count in (('triangles', 2), ('budget', 3)):
                for limit, reserve in ((3, 1), (4, 2)):
                    with self.subTest(limit_name=limit_name, limit=limit):
                        work = pathlib.Path(directory) / f'{limit_name}-{limit}'
                        work.mkdir()
                        pruned = limit_name == 'budget'
                        shaping = SimpleNamespace(probes=None if pruned else SimpleNamespace())
                        options = dict(shaping=shaping, triangles=5 if pruned else limit, prune_budget=limit,
                                       split_reserve=reserve, start_count=start_count)
                        if limit < 4:
                            message = (rf"start rest {start_count}.*split added 2.*{limit_name} {limit}.*"
                                       rf"split_reserve {reserve}.*raise split_reserve")
                            with self.assertRaisesRegex(SettingsError, message):
                                run_fit(work, fitted, **options)
                        else:
                            _, job, target = run_fit(work, fitted, **options)
                            entries, _ = mesh_bundle.decode(target.read_bytes())
                            self.assertEqual(len(read_bundle_mesh(entries, job.asset_name).tris), limit)

    def test_without_probes_the_fit_reads_the_path_sets_alone(self):
        args = self.command()
        self.assertEqual(self.values(args, '--poses'), ['train.txt', 'train_landscape.txt'])
        self.assertEqual(self.values(args, '--coverage-poses'), ['coverage.txt'])

    def test_every_fit_scores_its_held_out_sets_and_only_a_probe_fit_gates_closure_on_them(self):
        for name, shaping in (('none', {}), ('probes', dict(probes=SimpleNamespace()))):
            with self.subTest(shaping=name):
                args = self.command(**shaping)
                held_out = ['held_out.txt'] + (['probes_held_out.txt'] if name == 'probes' else [])
                references = ['reference_held_out'] + (['reference_probes_held_out'] if name == 'probes' else [])
                self.assertEqual(self.values(args, '--held-out-poses'), held_out)
                self.assertEqual(self.values(args, '--held-out-reference'), references)
                self.assertEqual('--closure' in args, name == 'probes')

    def test_the_copy_gate_checks_the_path_held_out_set_unless_the_camera_has_no_path(self):
        for path, probes, expected in ((True, SimpleNamespace(), 'held_out.txt'), (True, None, 'held_out.txt'),
                                       (False, SimpleNamespace(), 'probes_held_out.txt')):
            with self.subTest(path=path, probes=probes):
                self.assertEqual(self.values(self.command(path, probes), '--copy-poses'), [expected])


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
                     body=SIMPLIFY + '[[variants]]\nname = "a"\ntriangles = 10\n[[objects.meshes]]\nmatch = { material = "m" }\ntriangles = 1\n')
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

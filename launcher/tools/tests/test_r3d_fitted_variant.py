"""Checks the fitted-variant recipe: the meshes it writes, its poses files,
which renderer a name picks and the sweep over fit settings. Needs NumPy."""

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest
import unittest.mock
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "render"))

try:
    from r3d import fitted_variant
    from render.render_compare import ReferenceStats
    from r3d.fit import stage
    from r3d.reference_set import poses_text
    from r3d.poses import parse_poses
except ImportError:
    fitted_variant = None
    parse_poses = None

try:
    from r3d import mesh_import, reference_render
except ImportError:
    mesh_import = reference_render = None

try:
    from PIL import Image
    import render_compare
except ImportError:
    Image = render_compare = None

# An import without geometry.probes.
UNSHAPED = SimpleNamespace(probes=None)


@unittest.skipIf(mesh_import is None, "needs the r3d environment")
class WriteBakedTests(unittest.TestCase):
    """The one writer behind bake(), the fit's start and the GPU stage's bakes writes what the renderer's shading
    says: a flat renderer's mesh carries a colour per triangle, a smooth one a colour per vertex."""

    def write(self, face_samples, skirts=None):
        import numpy as np
        from r3d.lit_mesh import MESHLET_TRIANGLES, read_lit_mesh

        positions = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]])
        geometry = SimpleNamespace(positions=positions, rgb=np.full((4, 3), 100), tris=np.array([[0, 1, 2], [0, 2, 3]]),
                                   tri_double=np.zeros(2, dtype=int), tri_mat=np.zeros(2, dtype=int),
                                   scale={"position_scale": 8}, skirts=skirts)
        job = SimpleNamespace(renderer=SimpleNamespace(face_samples=face_samples),
                              settings=SimpleNamespace(meshlet_triangles=MESHLET_TRIANGLES, lod=False, morph=False))
        faces = np.array([[255.0, 0.0, 0.0], [0.0, 0.0, 255.0]])
        with tempfile.TemporaryDirectory() as directory, \
                unittest.mock.patch.object(mesh_import, "flat_colours", return_value=faces) as lit:
            mesh_import.write_baked(job, None, pathlib.Path(directory), "card", geometry)
            back = read_lit_mesh(pathlib.Path(directory) / "card.bundle")
        return back, lit

    def test_a_flat_renderer_writes_a_flat_mesh(self):
        back, lit = self.write((4, 1, 4, None))
        lit.assert_called_once()
        self.assertIsNone(back.rgb)
        from r3d.lit_mesh import finest_triangles

        q, _rgb, tris, _double, face = finest_triangles(back)
        # Triangle (0, 1, 2) lies right of the diagonal and was given red; (0, 2, 3) left of it, blue.
        right = q[tris].mean(axis=1)[:, 0] > q[tris].mean(axis=1)[:, 1]
        self.assertEqual({tuple(c) for c in face[right].tolist()}, {(255, 0, 0)})
        self.assertEqual({tuple(c) for c in face[~right].tolist()}, {(0, 0, 255)})

    def test_a_flat_renderer_copies_parent_colours_to_skirts(self):
        import numpy as np
        from r3d.lit_mesh import finest_triangles
        from r3d.objects.skirts import SkirtEdges, TRIANGLES_PER_QUAD

        borders = SkirtEdges(adjacent=np.array([0, 1]), corners=np.array([[0, 1], [1, 2]]),
                             normals=np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]]), depth=np.ones(2))
        back, lit = self.write((4, 1, 4, None), skirts=borders)
        lit.assert_called_once()
        q, _rgb, tris, _double, face_rgb = finest_triangles(back)
        self.assertEqual(len(tris), len(borders.adjacent) * (1 + TRIANGLES_PER_QUAD))
        centres = q[tris].mean(axis=1)
        on_skirt = centres[:, 2] < 0
        right = centres[:, 0] > centres[:, 1]
        for side in (right, ~right):
            parent = face_rgb[side & ~on_skirt]
            strip = face_rgb[side & on_skirt]
            self.assertEqual(len(parent), 1)
            self.assertEqual(len(strip), TRIANGLES_PER_QUAD)
            np.testing.assert_array_equal(strip, np.repeat(parent, TRIANGLES_PER_QUAD, axis=0))

    def test_a_smooth_renderer_writes_vertex_colours(self):
        back, lit = self.write(None)
        lit.assert_not_called()
        self.assertIsNone(back.face_colors)
        self.assertTrue((back.rgb == 100).all())


    def test_a_fitted_variant_with_no_emitted_rest_raises_before_writing(self):
        from r3d.import_settings import SettingsError

        renderer = SimpleNamespace(fit=True, variant=SimpleNamespace(name="empty"), face_samples=None)
        job = SimpleNamespace(renderer=renderer)
        geometry = SimpleNamespace(positions=[], tris=[])
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            with self.assertRaisesRegex(SettingsError, r"fitted variant 'empty' has no rest mesh"):
                mesh_import.write_baked(job, None, work, "empty", geometry)
            self.assertEqual(list(work.iterdir()), [])

    def test_an_all_carved_non_fit_variant_writes_its_copies(self):
        from r3d import mesh_bundle
        from test_mesh_bundle import bundle_fixture

        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            _, expected, geometry, job, scene = bundle_fixture(work)
            geometry.tris = geometry.tris[:0]
            job.renderer.variant = SimpleNamespace(name="carved")
            mesh = mesh_import.write_baked(job, scene, work, "carved", geometry)
            entries, copies = mesh_bundle.decode((work / f"carved{mesh_bundle.SUFFIX}").read_bytes())
        self.assertEqual(len(mesh.tris), 0)
        self.assertEqual(len(copies), len(expected))
        self.assertNotIn("carved", {name for name, _, _ in entries})


@unittest.skipIf(parse_poses is None, "needs NumPy")
class FittedVariantTests(unittest.TestCase):
    def test_a_written_poses_file_reads_back(self):
        text = poses_text(184, 224, 0.62, 6.0, [[1.0, 2.0, 3.0, 0.0, 0.0, -1.0]])
        width, height, lens, near, poses = parse_poses(text)
        self.assertEqual((width, height, lens, near), (184, 224, 0.62, 6.0))
        self.assertEqual(list(poses[0]), [1.0, 2.0, 3.0, 0.0, 0.0, -1.0])


def fake_job(object_name, asset_name, variant, fitted=True):
    return SimpleNamespace(object=SimpleNamespace(name=object_name), asset_name=asset_name,
                           renderer=SimpleNamespace(fit=object() if fitted else None, variant=SimpleNamespace(name=variant)))


@unittest.skipIf(fitted_variant is None, "needs the r3d environment")
class PlacedVariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from r3d.import_settings import load_scene
        scene = pathlib.Path(__file__).resolve().parents[3] / "launcher/demo/sponza/sponza.scene.toml"
        try:
            cls.sponza = load_scene(scene)
        except Exception as error:
            raise unittest.SkipTest(f"the Sponza scene does not load here: {error}")

    # Two fitted renderers sharing a variant, one with a variant of its own, and an unfitted one.
    SHARED = SimpleNamespace(renderers=[fake_job("hall_fit", "s.hall_fit", "s_full"),
                                        fake_job("hall_other", "s.hall_other", "s_full"),
                                        fake_job("hall_small", "s.hall_small", "s_small"),
                                        fake_job("hall", "s.hall", "s_full", fitted=False)])

    def test_the_scenes_fitted_renderer_is_found_by_object_asset_and_variant(self):
        job = next(item for item in self.sponza.renderers if item.renderer.fit)
        for name in (job.object.name, job.asset_name, job.renderer.variant.name):
            self.assertIs(fitted_variant.placed_variant(self.sponza, name), job)

    def test_a_scene_object_name_picks_its_own_renderer_even_when_a_variant_is_shared(self):
        for name in ("hall_fit", "hall_other", "hall_small"):
            self.assertEqual(fitted_variant.placed_variant(self.SHARED, name).object.name, name)
        self.assertEqual(fitted_variant.placed_variant(self.SHARED, "hall_other").renderer.variant.name, "s_full")

    def test_an_asset_name_picks_its_own_renderer(self):
        self.assertEqual(fitted_variant.placed_variant(self.SHARED, "s.hall_other").object.name, "hall_other")

    def test_a_variant_only_one_fitted_object_uses_names_that_object(self):
        self.assertEqual(fitted_variant.placed_variant(self.SHARED, "s_small").object.name, "hall_small")

    def test_a_variant_two_fitted_objects_share_is_refused_naming_both(self):
        with self.assertRaises(fitted_variant.SettingsError) as caught:
            fitted_variant.placed_variant(self.SHARED, "s_full")
        message = str(caught.exception)
        self.assertIn("hall_fit", message)
        self.assertIn("hall_other", message)
        self.assertNotIn("hall_small", message)

    def test_unknown_names_and_objects_that_are_not_fitted_are_refused(self):
        for name in ("no_such_object", "hall", "s.hall"):
            with self.assertRaisesRegex(fitted_variant.SettingsError, "no fitted variant"):
                fitted_variant.placed_variant(self.SHARED, name)

    def test_an_object_name_wins_over_another_objects_variant_of_the_same_name(self):
        scene = SimpleNamespace(renderers=[fake_job("wanted", "s.wanted", "other"), fake_job("second", "s.second", "wanted")])
        self.assertEqual(fitted_variant.placed_variant(scene, "wanted").object.name, "wanted")

    def test_a_shared_variant_is_ambiguous_only_among_fitted_renderers(self):
        scene = SimpleNamespace(renderers=[fake_job("a", "s.a", "v"), fake_job("b", "s.b", "v", fitted=False)])
        self.assertEqual(fitted_variant.placed_variant(scene, "v").object.name, "a")


@unittest.skipIf(fitted_variant is None, "needs the r3d environment")
class SweepTests(unittest.TestCase):
    def test_held_out_render_carries_the_object_and_scene_to_the_packer(self):
        from r3d import bake_fidelity
        from unittest import mock
        scene = pathlib.Path("gallery.scene.toml")
        job = SimpleNamespace(asset_name="gallery.paint", object=SimpleNamespace(name="painting"),
                              renderer=SimpleNamespace(variant=None, fit=SimpleNamespace(score=SimpleNamespace(every_ms=17))))
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            (work / "held_out.txt").write_text(poses_text(2, 3, .5, 1, [[0, 0, 0, 0, 0, -1]]))
            with mock.patch.object(bake_fidelity, "score", return_value=ReferenceStats(mean_delta_e=1, p95_delta_e=2)) as score, \
                    mock.patch.object(bake_fidelity, "pack_bytes", return_value={}) as pack, \
                    mock.patch.object(bake_fidelity, "write_packs"):
                fitted_variant.held_out_score(job, pathlib.Path("scratch.bundle"), work, work / "host", scene, inputs=work)
        fields = score.call_args.args[0].render_args
        self.assertIn("--camera-poses", fields)
        self.assertEqual(fields[fields.index("--scene") + 1], "gallery")
        self.assertEqual(fields[fields.index("--object") + 1], "painting")
        pack.assert_called_once_with([scene], ["gallery.paint=scratch.bundle"])

    def test_sweep_builds_the_scene_viewer_with_the_input_scene(self):
        from r3d import bake_fidelity, cost_model
        from unittest import mock
        import numpy as np
        from bake import bake, produce
        scene = pathlib.Path("gallery.scene.toml").resolve()
        job = SimpleNamespace(renderer=SimpleNamespace(variant=SimpleNamespace(name="paint", triangles=10)),
                              settings=SimpleNamespace(fit=UNSHAPED), asset_name="gallery.paint")
        def run_points(out, points, run_point):
            point_dir = out / "point"
            point_dir.mkdir(parents=True)
            run_point(points[0], point_dir)
            return []
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(bake, "held_out_key", return_value="score-key"), \
                mock.patch.object(produce, "held_out_set", return_value=pathlib.Path("score")) as held_out, \
                mock.patch.object(produce, "bundle_cards", return_value=("card",)), \
                mock.patch.object(fitted_variant, "load_scene"), \
                mock.patch.object(fitted_variant, "placed_variant", return_value=job), \
                mock.patch.object(fitted_variant, "sweep_references"), \
                mock.patch.object(fitted_variant, "run_sweep_points", side_effect=run_points), \
                mock.patch.object(stage, "fit", return_value=pathlib.Path("scratch.bundle")) as fit, \
                mock.patch.object(fitted_variant, "held_out_score", return_value=ReferenceStats(mean_delta_e=1, p95_delta_e=2, ssim_luma=.5)), \
                mock.patch.object(fitted_variant, "plot_pareto"), mock.patch.object(fitted_variant, "sweep_rows", return_value=[]), \
                mock.patch.object(bake_fidelity, "build_host", return_value=pathlib.Path("host")) as build, \
                mock.patch.object(cost_model, "load", return_value=([], [], [], [])), \
                mock.patch.object(cost_model, "mesh_rows"), \
                mock.patch.object(cost_model, "predict", return_value=np.array([1])), \
                mock.patch("r3d.lit_mesh.read_lit_mesh"), \
                mock.patch("r3d.lit_mesh.finest_triangles", return_value=([], [], [0])):
            fitted_variant.sweep_main([str(scene), "--variant", "paint", "--out", directory])
        self.assertEqual(build.call_args.args[0], pathlib.Path(__file__).resolve().parents[1] / "render/scene_viewer.sh")
        self.assertEqual(build.call_args.args[2], scene)
        self.assertEqual(held_out.call_args.kwargs, {"hidden_cards": ("card",)})
        references = pathlib.Path(directory).resolve() / "references"
        self.assertEqual(fit.call_args.kwargs["inputs"], references)
        self.assertEqual(fit.call_args.kwargs["start"], references / "gallery.paint.bundle")

    def test_fit_command_uses_the_asset_start_in_the_prepared_work(self):
        job = SimpleNamespace(asset_name="gallery.paint", renderer=SimpleNamespace(
            variant=SimpleNamespace(name="variant_name")))
        with tempfile.TemporaryDirectory() as directory, \
                unittest.mock.patch.object(fitted_variant, "load_scene"), \
                unittest.mock.patch.object(fitted_variant, "placed_variant", return_value=job), \
                unittest.mock.patch.object(stage, "fit") as fit:
            fitted_variant.main(["scene.toml", "--mesh", "paint", "--work", directory, "fit"])
        work = pathlib.Path(directory).resolve()
        self.assertEqual(fit.call_args.kwargs["inputs"], work)
        self.assertEqual(fit.call_args.kwargs["start"], work / "gallery.paint.bundle")

    def test_sweep_reference_marker_requires_the_asset_named_start(self):
        job = SimpleNamespace(asset_name="gallery.paint", renderer=SimpleNamespace(
            variant=SimpleNamespace(name="variant_name")))
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            (work / "references.json").write_text('{"digest": "same"}')
            (work / "variant_name.bundle").touch()
            with unittest.mock.patch.object(fitted_variant, "reference_digest", return_value="same"), \
                    unittest.mock.patch.object(fitted_variant, "prepare") as prepare:
                fitted_variant.sweep_references("scene", None, job, work)
                prepare.assert_called_once_with("scene", None, job, work)
                (work / "gallery.paint.bundle").touch()
                fitted_variant.sweep_references("scene", None, job, work)
                prepare.assert_called_once()

    def test_fit_point_default_target_and_recipe_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            point_dir = pathlib.Path(directory) / "cost-0.5"
            target = point_dir.parent / (point_dir.name + ".bundle")
            scene_path, scene = "scene.toml", object()
            job, inputs = SimpleNamespace(asset_name="scene.entry"), pathlib.Path(directory) / "inputs"
            with unittest.mock.patch.object(stage, "fit", return_value=target) as fit:
                result = stage.fit_point(
                    {"cost_weight": 0.5}, point_dir, scene_path, scene, job, inputs)
            fit.assert_called_once_with(scene_path, scene, job, point_dir,
                                        cost_weight=0.5, smoke=False, target=target, inputs=inputs,
                                        start=inputs / "scene.entry.bundle")
            self.assertEqual(result, {"mesh": str(target)})

    def test_fit_point_failure_reports_log_tail_and_preserves_traceback(self):
        def fail_fit(*args, **kwargs):
            for line in range(45):
                print(f"fit output {line}")
            raise ValueError("fit failure sentinel")

        with tempfile.TemporaryDirectory() as directory:
            point_dir = pathlib.Path(directory) / "point"
            with unittest.mock.patch.object(stage, "fit", side_effect=fail_fit):
                with self.assertRaises(RuntimeError) as caught:
                    stage.fit_point({}, point_dir, "scene", None,
                                    SimpleNamespace(asset_name="scene.entry"), directory)
            log_path = point_dir / "fit.log"
            log = log_path.read_text()
            self.assertIn("Traceback (most recent call last):", log)
            self.assertIn("ValueError: fit failure sentinel", log)
            self.assertIn("fit output 0\n", log)
            self.assertEqual(str(caught.exception),
                             f"fit failed: {log_path}\n" + "\n".join(log.splitlines()[-30:]))
            self.assertNotIn("fit output 0\n", str(caught.exception))
            self.assertIsInstance(caught.exception.__cause__, ValueError)

    def test_the_viewer_draws_the_scene_object_alone(self):
        job = SimpleNamespace(asset_name="tiny.walls_fitted", object=SimpleNamespace(name="walls_fitted"))
        self.assertEqual(fitted_variant.viewer_args(job, 3, 5000, pathlib.Path("tiny.scene.toml")),
                         "--scene tiny --object walls_fitted --quarter 0 --frames 3 --dt 5000")

    @unittest.skipIf(Image is None, "needs the synthetic render scorer")
    def test_held_out_score_keeps_each_mesh_and_pose_with_its_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            references = work / "reference_held_out"
            references.mkdir()
            (work / "held_out.txt").write_text(poses_text(2, 3, 0.5, 1.0, [[0, 0, 0, 0, 0, -1], [1, 0, 0, 0, 0, -1]]))
            job = SimpleNamespace(asset_name="tiny.fitted", object=SimpleNamespace(name="fitted"), renderer=SimpleNamespace(
                variant=SimpleNamespace(name="tiny_fitted"), fit=SimpleNamespace(score=SimpleNamespace(every_ms=5))))
            meshes = [work / name for name in ("source.bundle", "first.bundle", "second.bundle")]
            for value, mesh in enumerate(meshes):
                mesh.write_text(str(value))
            for pose in (1, 2):
                self._synthetic_picture(0, pose).save(references / ("%04d.png" % (pose - 1)))
            with unittest.mock.patch.object(fitted_variant, "_score_mesh", side_effect=self._synthetic_score):
                aligned = fitted_variant.held_out_score(job, meshes[0], work, work / "host", scene=work / "tiny.scene.toml", inputs=work)
                first = fitted_variant.held_out_score(job, meshes[1], work, work / "host", scene=work / "tiny.scene.toml", inputs=work)
                second = fitted_variant.held_out_score(job, meshes[2], work, work / "host", scene=work / "tiny.scene.toml", inputs=work)
                one_pose_late = self._synthetic_score(
                    SimpleNamespace(render_args="--scene tiny --object fitted --frames 3 --dt 5", reference=references,
                                    reference_first=1), job.asset_name, meshes[0], work / "late", work / "host")
        self.assertLess(aligned.mean_delta_e, 0.01)
        self.assertNotAlmostEqual(first.mean_delta_e, second.mean_delta_e, places=3)
        self.assertGreater(one_pose_late.mean_delta_e, aligned.mean_delta_e + 8.0)

    @staticmethod
    def _synthetic_picture(mesh, pose):
        return Image.new("RGB", (8, 8), (30 + mesh * 50 + pose * 25, 60 + mesh * 40 + pose * 15, 90 + mesh * 30 + pose * 10))

    @classmethod
    def _synthetic_score(cls, args, _name, pack, _work, _host, _scene=None):
        fields = args.render_args.split() if isinstance(args.render_args, str) else args.render_args
        frames = int(fields[fields.index("--frames") + 1])
        mesh = int(pathlib.Path(pack).read_text())
        rendered = [cls._synthetic_picture(mesh, pose) for pose in range(1, frames + 1)]
        rendered = rendered[getattr(args, "reference_first", 0):]
        references = [Image.open(path) for path in sorted(pathlib.Path(args.reference).glob("*.png"))]
        if len(rendered) != len(references):
            raise ValueError("render and reference frame counts differ")
        values = [render_compare.reference_measure(render, reference).mean_delta_e for render, reference in zip(rendered, references)]
        return ReferenceStats(mean_delta_e=sum(values) / len(values), p95_delta_e=max(values))

    def test_board_cost_uses_the_native_held_out_render_size(self):
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            (work / "held_out.txt").write_text(poses_text(2, 3, 0.5, 1.0, [[0, 0, 0, 0, 0, -1]]))
            path = fitted_variant.board_poses(work)
            self.assertEqual(parse_poses(path.read_text())[:2], (2, 3))

    @unittest.skipIf(reference_render is None, "needs the r3d renderer")
    def test_prepare_passes_the_start_selection_to_reference_rays_even_when_empty(self):
        job = SimpleNamespace(asset_name="scene.tiny", settings=SimpleNamespace(cards=True, simplify=True),
                              renderer=SimpleNamespace(variant=SimpleNamespace(name="tiny")))
        from r3d.reference_set import fit_sets
        inputs = SimpleNamespace(job=lambda: job, scene=lambda: None, samples=1, denoise=False, sets=fit_sets)
        for matches in ((), (dict(material="sheet"),)):
            with self.subTest(matches=matches), tempfile.TemporaryDirectory() as folder, \
                    unittest.mock.patch.object(fitted_variant, "reference_inputs", return_value=inputs), \
                    unittest.mock.patch.object(mesh_import, "bake_geometry",
                                               return_value=SimpleNamespace(card_matches=matches)) as bake, \
                    unittest.mock.patch.object(mesh_import, "write_baked", return_value=SimpleNamespace(tris=[])), \
                    unittest.mock.patch("r3d.reference_set.probe_poses", return_value=1), \
                    unittest.mock.patch.object(reference_render, "read_poses", return_value=(1, 1, 1., .01, [[]])), \
                    unittest.mock.patch.object(reference_render, "reference_variant"), \
                    unittest.mock.patch.object(reference_render, "lit_source") as light, \
                    unittest.mock.patch.object(reference_render, "render_poses", return_value=0):
                fitted_variant.prepare(None, None, job, pathlib.Path(folder))
                self.assertEqual(light.call_args.kwargs.get("hidden_cards"), matches)
                bake.assert_called_once()

    @unittest.skipIf(reference_render is None, "needs the r3d renderer")
    def test_a_sweep_reuses_one_prepared_reference_set(self):
        renderer = SimpleNamespace(variant=SimpleNamespace(name="tiny_fitted"),
                                   fit=SimpleNamespace(samples=1, denoise=False))
        job = SimpleNamespace(settings=SimpleNamespace(path="settings", fit=UNSHAPED, cards=None, meshes=[]), bake=SimpleNamespace(), renderer=renderer,
                              object=SimpleNamespace(name="tiny"), asset_name="scene.tiny")
        scene = SimpleNamespace(lights=[], indirect=None, tonemap_white=1.0, region=None,
                                camera=SimpleNamespace(components={"camera": SimpleNamespace()}))

        def write_start(_job, _scene, work, name, **_kwargs):
            (work / f"{name}.bundle").write_bytes(b"start")
            return SimpleNamespace(tris=[0])

        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            with unittest.mock.patch("r3d.reference_set.probe_poses", return_value=2), \
                 unittest.mock.patch.object(fitted_variant, "reference_digest", return_value="same"), \
                 unittest.mock.patch.object(mesh_import, "write_baked", side_effect=write_start), \
                 unittest.mock.patch.object(fitted_variant, "prepare_references", wraps=fitted_variant.prepare_references) as prepare, \
                 unittest.mock.patch.object(reference_render, "render_sets") as render:
                fitted_variant.sweep_references("scene", scene, job, work)
                fitted_variant.sweep_references("scene", scene, job, work)
        self.assertEqual(render.call_count, 1)
        inputs, sets = render.call_args.args
        self.assertEqual((inputs.samples, inputs.denoise), (renderer.fit.samples, renderer.fit.denoise))
        self.assertIsInstance(inputs, fitted_variant.ReferenceInputs)
        self.assertEqual([folder.name for _poses, folder in sets],
                         ["reference_probes", "reference_probes_held_out"])

    def test_a_fit_copies_the_mesh_the_fitter_wrote_under_its_start_files_name(self):
        """A fit writes its rest mesh under the prepared start file name."""
        from r3d import mesh_bundle, mesh_asset
        from test_engine_frame import mesh_entry
        start_name = "entry.start.bundle"
        fitted_bytes = mesh_bundle.encode([("scene.entry", mesh_asset.TYPE, mesh_entry())], [])

        def fitter(command):
            out = pathlib.Path(command[command.index("--out") + 1])
            out.mkdir(parents=True)
            self.assertNotIn("--budget", command)
            self.assertIn("--held-out-poses", command)
            self.assertEqual(command[command.index("--object") + 1], job.object.name)
            for key in ("surface_weight", "surface_margin"):
                self.assertEqual(float(command[command.index("--" + key.replace("_", "-")) + 1]), getattr(recipe, key))
            (out / pathlib.Path(command[command.index("--start") + 1]).name).write_bytes(fitted_bytes)

        recipe = SimpleNamespace(steps=3, batch=1, laplacian=0.5, normal_weight=0.25, surface_weight=10.0, surface_margin=0.25)
        job = SimpleNamespace(asset_name="scene.entry", object=SimpleNamespace(name="entry"),
                              settings=SimpleNamespace(fit=SimpleNamespace(probes=object())), renderer=SimpleNamespace(
            fit=recipe, variant=SimpleNamespace(name="variant_name", triangles=1)))
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory) / "work"
            work.mkdir()
            target = work / "target.bundle"
            (work / start_name).write_bytes(fitted_bytes)
            with unittest.mock.patch.dict(sys.modules, {"r3d.appearance_simplify": SimpleNamespace(main=fitter)}):
                stage.fit("scene.toml", SimpleNamespace(camera=SimpleNamespace(components={"camera": SimpleNamespace()})),
                          job, work, target=target, inputs=work, start=work / start_name)
            self.assertEqual(target.read_bytes(), fitted_bytes)

    def test_the_front_and_knee_keep_the_best_tradeoffs(self):
        points = [
            {"predicted_ms": 2.0, "mean_delta_e": 6.0},
            {"predicted_ms": 3.0, "mean_delta_e": 4.0},
            {"predicted_ms": 4.0, "mean_delta_e": 3.0},
            {"predicted_ms": 3.5, "mean_delta_e": 5.0},
            {"predicted_ms": 5.0, "mean_delta_e": 3.0},
        ]
        front, knee = fitted_variant.non_dominated_front(points)
        self.assertEqual(front, points[:3])
        self.assertIs(knee, points[1])

    def test_the_sweep_csv_has_the_public_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "sweep.csv"
            fitted_variant.write_sweep_csv(path, [{name: 1.0 for name in fitted_variant.CSV_FIELDS}])
            self.assertEqual(path.read_text().splitlines()[0].split(","), list(fitted_variant.CSV_FIELDS))

    def test_a_finished_point_is_not_fit_again(self):
        calls = []

        def fit(point, point_dir):
            calls.append(point)
            return {"triangles": 4, "mean_delta_e": 1.0,
                    "p95_delta_e": 2.0, "predicted_ms": 3.0}

        with tempfile.TemporaryDirectory() as directory:
            points = [{"cost_weight": 0.0}]
            self.assertEqual(fitted_variant.run_sweep_points(pathlib.Path(directory), points, fit), 1)
            self.assertEqual(fitted_variant.run_sweep_points(pathlib.Path(directory), points, fit), 0)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()

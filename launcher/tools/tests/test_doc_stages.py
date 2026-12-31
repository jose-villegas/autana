"""The GPU and board doc stages check what they are given before they publish."""
import importlib.util
import hashlib
import json
import tempfile
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock


PATH = Path(__file__).resolve().parents[1] / "render/doc_stages.py"
spec = importlib.util.spec_from_file_location("doc_stages", PATH)
stages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stages)
from bake import bake

MEMINFO = Path("/proc/meminfo")
POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")


def flight_scene(renderer, animation):
    """A fixed camera for the fit's probes and a second camera flown by a director."""
    from types import SimpleNamespace as NS
    visitor = NS(name="visitor", parent=None, components={"camera": NS()})
    lens = NS(half_fov_short_tan=.5, near_z=1)
    director = NS(animation=animation, bind={"camera": "tour"})
    tour = NS(name="tour", parent=None, components={"camera": lens, "director": director})
    return NS(renderers=[renderer], camera=visitor, objects=[visitor, tour])


class DocStagesTests(unittest.TestCase):
    def test_start_writers_use_the_asset_name(self):
        from types import SimpleNamespace as NS
        from r3d import mesh_import
        job = NS(asset_name="room.hall", object=NS(name="hall"), renderer=NS(variant=NS(name="full")))
        scene = NS(renderers=[job])
        with mock.patch.object(mesh_import, "write_baked") as write, \
                mock.patch.object(mesh_import, "bake_geometry") as geometry:
            stages.write_start(self.tmp, job, scene)
            write.assert_called_once_with(job, scene, self.tmp, "room.hall", recorder=None)

    def test_capture_intervals_are_required_positive_and_common(self):
        first, second = self.tmp / "a.log", self.tmp / "b.log"
        for text in ("", "pose_every_ms=0", "pose_every_ms=500\npose_every_ms=1000"):
            with self.subTest(text=text):
                first.write_text(text)
                with self.assertRaisesRegex(ValueError, "pose interval"):
                    stages.capture_pose_every_ms([first])
        first.write_text("pose_every_ms=500")
        second.write_text("pose_every_ms=1000")
        with self.assertRaisesRegex(ValueError, "pose interval"):
            stages.capture_pose_every_ms([first, second])

    def test_swapped_pose_rows_keep_their_logged_times(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("CAPTURE pose_every_ms=500\n"
                           "atrium t=500ms clusters=4 tris=5 | both cores: frame 52000us quarter=portrait\n"
                           "atrium t=0ms clusters=4 tris=5 | both cores: frame 51000us quarter=portrait\n")
        self.assertEqual(stages.board_frames([capture], [0, 500], "atrium", 500), {0: 51.0, 500: 52.0})

    def test_a_scene_with_no_camera_on_a_path_is_named(self):
        from types import SimpleNamespace as NS
        from r3d.import_settings import SettingsError
        scene = NS(path=Path("room.scene.toml"), objects=[NS(name="visitor", parent=None, components={"camera": NS()})])
        with self.assertRaisesRegex(SettingsError, "room.scene.toml: no camera on a path"):
            stages.flight_poses(scene, (8, 6), 100)

    def test_board_samples_the_score_and_smoke_uses_probe_faces(self):
        from types import SimpleNamespace as NS
        from tests.anim_probe import write_camera_clip
        from r3d import import_settings, fitted_variant, reference_render, reference_set, poses as poses_module
        fit = NS(score=NS(size=(8, 6), every_ms=2000))
        job = NS(renderer=NS(fit=fit, visibility=NS(source="camera_region", rounds=2),
                             variant=NS(name="full")), asset_name="room.hall", asset_path=Path("start.bundle"),
                 object=NS(name="hall"))
        args = NS(build_commit=None, capture=[], scene=Path("room.scene.toml"), object="hall")
        poses = (8, 6, .5, 1, [[0, 0, 0, 0, 0, -1]])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            animation = write_camera_clip(root)
            scene = flight_scene(job, animation)
            (root / "tables").mkdir()
            capture = root / "capture.txt"
            capture.write_text("CAPTURE pose_every_ms=2000\nFRAME COST rendered 8x6\n")
            args.capture = [capture]
            with mock.patch.object(import_settings, "load_scene", return_value=scene), \
                    mock.patch.object(fitted_variant, "placed_variant", return_value=job), \
                    mock.patch.object(poses_module, "sample_camera_path", return_value=poses) as sample, \
                    mock.patch.object(stages.subprocess, "check_output", return_value=b"commit"), \
                    mock.patch.object(stages.subprocess, "run", return_value=NS(returncode=0)), \
                    mock.patch.object(stages, "board_mean", return_value=1), \
                    mock.patch.object(stages, "board_frames", side_effect=ValueError("stop before cost fitting")):
                with self.assertRaisesRegex(ValueError, "stop before cost fitting"):
                    stages.board(args, root, root)
            sample.assert_called_once_with(animation, "camera", fit.score.every_ms, 8, 6, .5, 1)
            def write_probes(_inputs, folder):
                sets = reference_set.fit_sets()
                for name, _ in sets.training + sets.held_out:
                    (folder / name).write_text(reference_set.poses_text(*poses))

            job.asset_path = root / "baked.bundle"
            job.asset_path.write_bytes(b"start")
            inputs = root / "inputs"
            with (
                mock.patch.object(poses_module, "sample_camera_path") as sample,
                mock.patch.object(reference_set, "reference_inputs"),
                mock.patch.object(reference_set, "probe_poses", side_effect=write_probes),
                mock.patch.object(reference_render, "main") as render,
            ):
                stages.smoke_prepare(args.scene, scene, job, inputs)
            self.assertEqual((inputs / "room.hall.bundle").read_bytes(), b"start")
            sample.assert_not_called()
            self.assertEqual(render.call_count, 2)

    def test_viewer_host_build_receives_the_scene(self):
        from r3d.bake_fidelity import build_host
        with mock.patch("render.host_build.subprocess.run", return_value=mock.Mock(returncode=0, stdout="built viewer\n")) as run:
            binary = build_host(Path("scene_viewer.sh"), Path("out"), Path("other.scene.toml"))
        self.assertEqual(binary, Path("viewer"))
        self.assertEqual(run.call_args.args[0][1:], [Path("scene_viewer.sh"), "other.scene.toml",
                                                  "--build-only", "-o", Path("out")])

    def test_measure_worker_renders_the_job_object_and_packs_only_its_scene(self):
        from types import SimpleNamespace as NS
        from r3d import bake_fidelity, appearance_simplify, lit_mesh, cost_model, poses
        from render.render_compare import ReferenceStats
        import numpy as np
        scene = Path("gallery.scene.toml")
        job = NS(asset_name="gallery.paint", object=NS(name="painting"),
                 renderer=NS(fit=NS(score=NS(every_ms=17, size=(8, 6)))))
        with mock.patch.object(poses, "read_poses", return_value=(1, 1, .5, 1, [[0, 0, 0, 0, 0, -1], [1, 0, 0, 0, 0, -1]])), \
                mock.patch.object(bake_fidelity, "score", return_value=ReferenceStats(mean_delta_e=1, p95_delta_e=2)) as score, \
                mock.patch.object(bake_fidelity, "pack_bytes", return_value={}) as pack, \
                mock.patch.object(bake_fidelity, "write_packs"), \
                mock.patch.object(appearance_simplify, "load_views", return_value=([], 1)), \
                mock.patch.object(appearance_simplify, "normal_error", return_value=0), \
                mock.patch.object(appearance_simplify, "start_mesh"), \
                mock.patch.object(lit_mesh, "read_lit_mesh"), \
                mock.patch.object(lit_mesh, "finest_triangles", return_value=([], [], [0])), \
                mock.patch.object(cost_model, "mesh_rows"), \
                mock.patch.object(cost_model, "predict", return_value=np.array([1])):
            stages.measure_worker("paint", job, Path("scratch.bundle"), self.tmp, self.tmp, Path("host"), [], scene)
        fields = score.call_args.args[0].render_args
        self.assertIn("--camera-poses", fields)
        self.assertEqual(fields[fields.index("--scene") + 1], "gallery")
        self.assertEqual(fields[fields.index("--object") + 1], "painting")
        pack.assert_called_once_with([scene], ["gallery.paint=scratch.bundle"])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def test_board_times_and_fits_the_bake_row_alone(self):
        from types import SimpleNamespace as NS
        from r3d import cost_model, import_settings, mesh_import, fitted_variant
        import numpy as np
        scene_path = Path("gallery.scene.toml")
        job = NS(renderer=NS(fit=NS(score=NS(every_ms=1000, size=(8, 6))), visibility=object()),
                 asset_path=Path("painting_fitted_full.bundle"))
        scene = NS(renderers=[], objects=[])
        capture = self.tmp / "capture.txt"
        # The perf suite's rows: the bake, then other rows over the same bake, which the stage ignores.
        capture.write_text("abcdef123456-diag\nFRAME COST rendered 8x6\nCAPTURE pose_every_ms=1000\n"
            "painting_fitted_full both cores: mean 45000us\ncull_off both cores: mean 52000us\n"
            "painting_fitted_full t= 0s clusters=4 tris=5 | both cores: frame 51000us quarter=portrait\n"
            "cull_off t= 0s clusters=4 tris=5 | both cores: frame 42000us quarter=portrait\n")
        out, work = self.tmp / "out", self.tmp / "work"
        (out / "tables").mkdir(parents=True)
        work.mkdir()
        weights = self.tmp / "weights.txt"
        weights.write_text("")
        features = np.ones((1, len(cost_model.FEATURES)))
        with mock.patch.object(stages.subprocess, "check_output", return_value=b"abcdef123456"), \
                mock.patch.object(stages.subprocess, "run", return_value=NS(returncode=0)), \
                mock.patch.object(import_settings, "load_scene", return_value=scene), \
                mock.patch.object(fitted_variant, "placed_variant", return_value=job) as placed, \
                mock.patch.object(stages, "flight_poses", return_value=(8, 6, .62, 6, [[0]*7])), \
                mock.patch.object(fitted_variant, "poses_text", return_value="poses"), \
                mock.patch.object(cost_model, "mesh_rows", return_value=features) as rows, \
                mock.patch.object(cost_model, "fit", return_value=np.ones(len(cost_model.FEATURES))) as fit, \
                mock.patch.object(stages, "current_stamp", return_value="stamp"), \
                mock.patch.object(stages, "apply_tables"), mock.patch.object(stages, "WEIGHTS", weights), \
                mock.patch.object(stages, "ROOT", self.tmp):
            self.assertEqual(stages.board(NS(scene=scene_path, object="painting_fitted_full", capture=[capture],
                                             build_commit=None, check=False), out, work), 0)
        placed.assert_called_once_with(scene, "painting_fitted_full")
        self.assertEqual([call.args[0] for call in rows.call_args_list], [Path("painting_fitted_full.bundle")])
        self.assertEqual(fit.call_args.args[1], [51.0])
        self.assertEqual({path.name for path in (out / "tables").iterdir()},
                         {"gallery-board.md", "gallery-board-model.md"})
        self.assertIn("| painting_fitted_full | 45.000 |", (out / "tables/gallery-board.md").read_text())

    def test_current_stamp_needs_no_numeric_dependencies(self):
        launcher = self.tmp / "launcher"
        launcher.mkdir()
        (launcher / "m.import.toml").write_text('[source]\npath = "m.obj"\ncredit = "c"\n'
                                               '[output]\nname = "mesh"\n')
        (launcher / "m.obj").write_text("geometry")
        (launcher / "m.mtl").write_text("newmtl m\nmap_Kd texture.png\nmap_d alpha.png\n")
        (launcher / "texture.png").write_bytes(b"texture")
        (launcher / "alpha.png").write_bytes(b"alpha")
        code = """
import importlib.util
from pathlib import Path
import sys
from unittest import mock
sys.modules.update(numpy=None, PIL=None)
spec = importlib.util.spec_from_file_location("doc_stages", sys.argv[1])
stages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stages)
with mock.patch.object(stages, "ROOT", Path(sys.argv[2])), mock.patch.object(
        stages.subprocess, "check_output", return_value=b"launcher/m.import.toml\\0"):
    assert len(stages.current_stamp()) == 64
"""
        result = subprocess.run([sys.executable, "-c", code, str(PATH), str(self.tmp)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_capture_requires_matching_commit(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("other-diag\natrium both cores: mean 42000us\n")
        with self.assertRaisesRegex(ValueError, "build"):
            stages.capture_rows(capture, "abcdef123456")

    def test_capture_uses_existing_perf_parser(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("abcdef123456-diag\natrium both cores: mean 42000us\n")
        self.assertEqual(stages.capture_rows(capture, "abcdef123456"), {"atrium": 42.0})

    def test_capture_selects_portrait(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("abcdef123456-diag\natrium both cores: mean 42000us quarter=portrait\n"
                           "atrium both cores: mean 84000us quarter=landscape\n")
        self.assertEqual(stages.capture_rows(capture, "abcdef123456"), {"atrium": 42.0})

    def test_source_stamp_ignores_doc_refresh_but_not_recipe(self):
        (self.tmp / "launcher").mkdir()
        source = self.tmp / "launcher/recipe.toml"
        source.write_text("steps = 8")
        stamp = stages.source_stamp(self.tmp, [source])
        (self.tmp / "README.md").write_text("refreshed docs")
        self.assertEqual(stages.source_stamp(self.tmp, [source]), stamp)
        source.write_text("steps = 9")
        self.assertNotEqual(stages.source_stamp(self.tmp, [source]), stamp)

    def test_smoke_cannot_publish_or_check(self):
        with self.assertRaisesRegex(ValueError, "smoke"):
            stages.validate_mode(smoke=True, check=True)

    def test_source_stamp_matches_pointer_and_hydrated_content(self):
        source = self.tmp / "source.obj"
        content = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        source.write_bytes(content)
        hydrated = stages.source_stamp(self.tmp, [source])
        checksum = hashlib.sha256(content).hexdigest()
        source.write_bytes(("version https://git-lfs.github.com/spec/v1\n"
                            f"oid sha256:{checksum}\nsize {len(content)}\n").encode())
        self.assertEqual(stages.source_stamp(self.tmp, [source]), hydrated)

    def test_board_mean_needs_the_bake_row_and_takes_the_median(self):
        captures = [self.tmp / f"capture-{index}.txt" for index in range(3)]
        for capture, value in zip(captures, (40000, 44000, 42000)):
            capture.write_text(f"abcdef123456-diag\natrium both cores: mean {value}us\nother both cores: mean 1us\n")
        self.assertEqual(stages.board_mean(captures, "abcdef123456", "atrium"), 42.0)
        captures[1].write_text("abcdef123456-diag\nother both cores: mean 42000us\n")
        with self.assertRaisesRegex(ValueError, "no atrium row"):
            stages.board_mean(captures, "abcdef123456", "atrium")

    def test_board_half_second_pose_rows(self):
        capture = self.tmp / "capture.txt"
        capture.write_text('CAPTURE period_ms=1000 pose_every_ms=500\n'
                           'atrium t=    0s clusters=4 tris=5 | both cores: frame 51000us quarter=portrait\n'
                           'atrium t=  500ms clusters=4 tris=5 | both cores: frame 52000us quarter=portrait\n'
                           'placed t=    0s clusters=4 tris=5 | both cores: frame 42000us quarter=portrait\n')
        self.assertEqual(stages.board_frames([capture], [0, 500], 'atrium', 500), {0: 51.0, 500: 52.0})

    def test_board_pose_rows_require_complete_unique_samples(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("atrium t=    0s clusters= 4 tris=5 | both cores: frame 51000us quarter=portrait\n")
        self.assertEqual(stages.board_frames([capture], [0], "atrium", 500), {0: 51.0})
        with self.assertRaisesRegex(ValueError, "exactly once"):
            stages.board_frames([capture], [0, 5], "atrium", 500)
        capture.write_text(capture.read_text() * 2)
        with self.assertRaisesRegex(ValueError, "exactly once"):
            stages.board_frames([capture], [0], "atrium", 500)

    def test_gpu_check_requires_saved_full_run(self):
        with self.assertRaisesRegex(ValueError, "no full run"):
            stages.check_gpu(None, self.tmp)

    def test_board_rejects_a_different_render_size(self):
        capture = self.tmp / "capture.txt"
        capture.write_text("=== atrium FRAME COST (10 tris, 20 verts, 1 clusters, rendered 368x448) ===\n")
        with self.assertRaisesRegex(ValueError, "render size"):
            stages.capture_viewport(capture, (184, 224))

    def test_gpu_check_rejects_missing_saved_artifact(self):
        (self.tmp / "source.json").write_text(json.dumps({"source": bake.digest({}),
                                                          "files": {"tables/score.md": "0" * 64}}))
        with mock.patch.object(stages, "gpu_inputs", return_value={}):
            with self.assertRaisesRegex(ValueError, "missing or altered"):
                stages.check_gpu(mock.Mock(), self.tmp)

    def guard_with(self, wsl_kib, host_bytes, error=None):
        """Run memory_guard with WSL's MemAvailable and the host's AvailableBytes faked."""
        read_text, exists = Path.read_text, Path.exists

        def fake_read_text(path, *args, **kwargs):
            if path == MEMINFO:
                return f"MemAvailable: {wsl_kib} kB\n"
            return read_text(path, *args, **kwargs)

        def fake_exists(path):
            return True if path == POWERSHELL else exists(path)

        with mock.patch.object(Path, "read_text", fake_read_text), \
                mock.patch.object(Path, "exists", fake_exists), \
                mock.patch.object(stages.subprocess, "check_output", return_value=f"{host_bytes}\r\n".encode(), side_effect=error):
            stages.memory_guard()

    def test_memory_guard_checks_limiting_windows_host(self):
        with self.assertRaisesRegex(ValueError, "Windows host is short by 1.00 GiB"):
            self.guard_with(wsl_kib=16 * 1024 ** 2, host_bytes=1 * 1024 ** 3)

    def test_memory_guard_checks_limiting_wsl(self):
        with self.assertRaisesRegex(ValueError, "WSL is short by 2.00 GiB"):
            self.guard_with(wsl_kib=4 * 1024 ** 2, host_bytes=16 * 1024 ** 3)

    def test_memory_guard_passes_with_enough_on_both_sides(self):
        self.guard_with(wsl_kib=6 * 1024 ** 2, host_bytes=2 * 1024 ** 3)

    def test_memory_guard_reports_interop_failure(self):
        with self.assertRaisesRegex(ValueError, "Windows host memory query failed.*Invalid argument"):
            self.guard_with(wsl_kib=8 * 1024 ** 2, host_bytes=0, error=OSError("Invalid argument"))

    def test_memory_guard_reports_unparseable_host_memory(self):
        with self.assertRaisesRegex(ValueError, "Windows host memory query failed.*not a byte count"):
            self.guard_with(wsl_kib=8 * 1024 ** 2, host_bytes="Invalid argument")

    def test_smoke_preserves_full_gpu_results(self):
        result = self.tmp / "out/gpu/measurements.json"
        result.parent.mkdir(parents=True)
        result.write_text("full run")
        with mock.patch.object(stages, "RESULTS", self.tmp), mock.patch.object(stages, "gpu", lambda *args: 0):
            self.assertEqual(stages.main(["--stage", "gpu", "--smoke", "--scene", "other.scene.toml", "--object", "hall"]), 0)
        self.assertEqual(result.read_text(), "full run")


def preflight(check, code, stderr=""):
    """Runs a preflight `check` with its child exiting `code` and writing `stderr`."""
    with mock.patch.object(stages.subprocess, "run", return_value=subprocess.CompletedProcess([], code, "", stderr)):
        return check()


class RayTracingPreflightTests(unittest.TestCase):
    def test_a_runner_that_cannot_load_the_llvm_backend_is_refused_with_the_fix(self):
        with self.assertRaisesRegex(ValueError, r"libatomic\.so\.1.*install libatomic1 and libLLVM"):
            preflight(stages.require_ray_tracing, 1, "ImportError: libatomic.so.1: cannot open shared object file")

    def test_a_runner_without_an_llvm_backend_says_so(self):
        with self.assertRaisesRegex(ValueError, "no LLVM backend"):
            preflight(stages.require_ray_tracing, 3)

    def test_a_runner_with_the_backend_passes(self):
        self.assertIsNone(preflight(stages.require_ray_tracing, 0))

    def test_the_check_asks_drjit_for_the_llvm_backend(self):
        self.assertIn("has_backend(dr.JitBackend.LLVM)", stages.RAY_TRACING_CHECK)


class ReferenceVariantPreflightTests(unittest.TestCase):
    """A full stage traces reference sets; on the LLVM variant one runs for hours on the CPU with the GPU idle."""

    @staticmethod
    def refusal(found):
        """The stderr the check's child writes on a machine tracing on `found`: the rule's own message."""
        from bake import produce
        with mock.patch("r3d.reference_render.reference_variant", return_value=found):
            try:
                produce.require_reference_variant(stages.REFERENCE_VARIANT_CALLER)
            except produce.keys.SettingsError as error:
                return f"Traceback (most recent call last):\n  ...\nbake.bake.SettingsError: {error}\n"
        raise AssertionError(f"{found} was not refused")

    def test_a_runner_tracing_references_on_the_cpu_is_refused_with_the_fix(self):
        with self.assertRaisesRegex(ValueError, r"traces on llvm_ad_rgb.*optix_env\.sh"):
            preflight(stages.require_cuda_references, 1, self.refusal("llvm_ad_rgb") + "Exception ignored in: x\n")

    def test_a_check_that_dies_otherwise_names_its_last_line(self):
        with self.assertRaisesRegex(ValueError, "No module named 'mitsuba'"):
            preflight(stages.require_cuda_references, 1, "ModuleNotFoundError: No module named 'mitsuba'\n")

    def test_a_check_that_dies_without_a_message_names_its_exit_code(self):
        with self.assertRaisesRegex(ValueError, "exited 9"):
            preflight(stages.require_cuda_references, 9)

    def test_a_runner_tracing_on_cuda_passes(self):
        preflight(stages.require_cuda_references, 0)

    def test_the_real_check_runs_and_passes_or_names_its_variant(self):
        done = subprocess.run([sys.executable, "-c", stages.REFERENCE_VARIANT_CHECK],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if done.returncode:
            self.assertRegex(done.stderr, rf"SettingsError: {stages.REFERENCE_VARIANT_CALLER}: .*traces on \w+")

    def gpu_checks(self, smoke):
        from types import SimpleNamespace as NS
        with (mock.patch.object(stages, "memory_guard"), mock.patch.object(stages, "require_ray_tracing"),
              mock.patch.object(stages, "require_cuda_references") as references,
              mock.patch.object(stages, "_gpu", return_value=0),
              mock.patch("r3d.task_executor.TaskExecutor", mock.MagicMock())):
            stages.gpu(NS(smoke=smoke), None, None)
        return references.called

    def test_the_full_stage_checks_its_reference_variant_and_smoke_does_not(self):
        self.assertTrue(self.gpu_checks(smoke=False))
        self.assertFalse(self.gpu_checks(smoke=True))


class FakeKeeper:
    """Stands in for stages.Keeper: records each request, (kind, args, future), and leaves the future to the test."""

    def __init__(self):
        self.requests = []

    def request(self, kind, *args):
        from concurrent.futures import Future
        self.requests.append((kind, args, Future()))
        return self.requests[-1][2]

    def start(self, job, scene):
        return self.request("start", job, scene)

    def references(self, job, scene):
        return self.request("references", job, scene)

    def held_out(self, job, scene):
        return self.request("held_out", job, scene)

    def fit(self, point, point_dir, scene, job, inputs):
        return self.request("fit", point, point_dir, scene, job, inputs)

    def of(self, kind):
        return [(args, future) for made, args, future in self.requests if made == kind]


class PrepareSchedulingTests(unittest.TestCase):
    def test_a_variant_is_ready_once_its_start_and_references_are(self):
        keeper = FakeKeeper()
        seen = []
        jobs = ['lite-job', 'full-job']
        with mock.patch.object(stages, 'link_inputs') as link:
            ready = stages.prepare_variants(keeper, [('scene', job, Path('work') / job) for job in jobs],
                                            lambda index, job: seen.append((index, job)))
            self.assertEqual([kind for kind, _, _ in keeper.requests], ['start', 'references'] * 2,
                             "every start and reference set is asked for before any variant is consumed")
            (_, start), (_, references) = keeper.of('start')[0], keeper.of('references')[0]
            start.set_result(stages.Kept(Path('start'), ['start step']))
            self.assertEqual(seen, [])
            references.set_result(stages.Kept(Path('references'), []))
        self.assertEqual(seen, [(0, 'lite-job')])
        link.assert_called_once_with(Path('work/lite-job'), Path('start'), Path('references'))
        self.assertEqual(ready[0].result(), ['start step'])
        self.assertFalse(ready[1].done())

    def test_a_failed_start_reaches_the_consumer_without_waiting_for_its_references(self):
        keeper = FakeKeeper()
        callback = mock.Mock()
        ready = stages.prepare_variants(keeper, [('scene', 'job', Path('work'))], callback)
        keeper.of('start')[0][1].set_exception(RuntimeError('start failure'))
        with self.assertRaisesRegex(RuntimeError, 'start failure'):
            ready[0].result(timeout=0)
        self.assertFalse(keeper.of('references')[0][1].done())
        callback.assert_not_called()

    def test_memory_guard_is_only_called_at_stage_start(self):
        import ast
        tree = ast.parse(PATH.read_text())
        callers = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                   for call in ast.walk(node) if isinstance(call, ast.Call)
                   and isinstance(call.func, ast.Name) and call.func.id == 'memory_guard']
        self.assertEqual(callers, ['gpu'])


class LightStudyTests(unittest.TestCase):
    SCENE = stages.ROOT / "launcher/demo/sponza/sponza.scene.toml"

    def test_each_look_scene_loads_and_fits_the_showcase(self):
        from r3d.fitted_variant import placed_variant
        from r3d.import_settings import load_scene
        showcase = load_scene(self.SCENE).renderers[0].object.name
        with tempfile.TemporaryDirectory() as directory:
            for look in ("smooth", "direct", "ao-occluded"):
                with self.subTest(look=look):
                    path = stages.write_look_scene(self.SCENE, look, Path(directory) / look)
                    scene = load_scene(path)
                    self.assertEqual(scene.renderers[0].object.name, showcase)
                    self.assertTrue(placed_variant(scene, showcase).renderer.fit)
                    self.assertEqual(scene.bake.ao is not None, look == "ao-occluded")

    def test_a_fit_is_asked_for_only_after_its_prepare_and_its_failure_reaches_the_sheet(self):
        keeper = FakeKeeper()
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(stages, 'link_inputs'):
            studies, ready, fits, scores = stages.submit_light_fits(keeper, self.SCENE, Path(directory))
            self.assertEqual(len(keeper.of('start')), len(studies))
            self.assertEqual(len(keeper.of('references')), len(studies))
            self.assertEqual(len(scores), len(studies))
            self.assertEqual((keeper.of('fit'), fits), ([], {}))
            keeper.of('start')[0][1].set_result(stages.Kept(Path('start'), []))
            keeper.of('references')[0][1].set_result(stages.Kept(Path('references'), []))
            look, path, scene, job, inputs = studies[0]
            self.assertEqual(list(fits), [look])
            self.assertEqual(keeper.of('fit')[0][0], ({}, inputs.parent / "fit", scene, job, inputs))
            keeper.of('start')[1][1].set_exception(RuntimeError("start failure"))
            with self.assertRaisesRegex(RuntimeError, "start failure"):
                ready[1].result()
            self.assertNotIn(studies[1][0], fits)


class SmokeAdmissionTests(unittest.TestCase):
    def test_smoke_submits_measured_fit_reservation(self):
        from types import SimpleNamespace
        from r3d import fitted_variant, import_settings
        from r3d.fit import stage
        from r3d.process_budget import FIT_BYTES
        job = SimpleNamespace(renderer=SimpleNamespace(fit=SimpleNamespace()))
        executor = mock.Mock()
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(import_settings, 'load_scene', return_value=object()), \
                mock.patch.object(fitted_variant, 'placed_variant', return_value=job), \
                mock.patch('r3d.fit.inputs.fit_inputs'), \
                mock.patch.object(stages, 'gpu_inputs', return_value={}):
            stages._gpu(SimpleNamespace(smoke=True, scene=Path("other.scene.toml"), object="hall"), Path(directory), Path(directory), executor)
        fit_call = executor.submit.call_args_list[1]
        self.assertIs(fit_call.args[0], stage.fit_point)
        self.assertEqual(fit_call.kwargs['estimates'], FIT_BYTES)


class FullGpuSchedulingTests(unittest.TestCase):
    def test_fit_arguments_resume_and_order_with_reverse_completion(self):
        from concurrent.futures import Future
        from types import SimpleNamespace as NS
        from r3d import fitted_variant as fitted, import_settings, bake_fidelity, cost_model
        from r3d.process_budget import MEASURE_BYTES, ORBIT_BYTES
        job = NS(renderer=NS(fit=NS(normal_weight=.3),
                             variant=NS(name="full", triangles=6000)), asset_name="room.hall")
        scene = NS(renderers=[], objects=[])
        consumed, measured, completed, orbits = [], {}, [], []
        step = dict(wall_s=1, triangles_in=4, triangles_out=3, peak_ram_bytes=None, peak_vram_bytes=None)

        class Keeper(FakeKeeper):
            """The fits finish in reverse when scoring starts."""
            def request(self, kind, *args):
                future = super().request(kind, *args)
                if kind in ("start", "references"):
                    future.set_result(stages.Kept(Path(kind), [dict(step="prepare fixture", **step)]))
                if kind == "held_out":
                    future.set_result(Path("scores"))
                return future

        keeper = Keeper()

        class Executor:
            def submit(self, function, *args, **kwargs):
                if function is stages.run and kwargs == {"estimates": ORBIT_BYTES}:
                    orbits.append(args)
                    future = Future()
                    future.set_result(None)
                    return future
                if function is not stages.measure_worker or kwargs != {"estimates": MEASURE_BYTES, "priority": True}:
                    raise AssertionError((function, kwargs))
                label, _job, mesh, inputs = args[:4]
                if inputs != Path("scores"):
                    raise AssertionError(inputs)
                if label == "start":
                    for (point, point_dir, *_), fit in reversed(keeper.of("fit")):
                        if not fit.done():
                            completed.append(point_dir.name)
                            fit.set_result(stages.Kept(Path("kept") / point_dir.name,
                                                       [dict(step="fit fixture", **{**step, "triangles_in": 3, "triangles_out": 2})]))
                consumed.append(label)
                measured[label] = mesh
                future = Future()
                future.set_result(((label, 1, '1.5', '2.5', '3.5', '4.5', '99.5'), Path(f'{label}.avi'),
                                   {'triangles': 1, 'mean_delta_e': 0., 'predicted_ms': 0.}))
                return future

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / 'out'
            (out / 'tables').mkdir(parents=True)
            (out / 'render/gpu').mkdir(parents=True)
            work = root / 'work/full-' / bake.digest({})
            resume = work / 'cost-0/result.json'
            resume.parent.mkdir(parents=True)
            resume.write_text(json.dumps({'cost_weight': 0., 'triangles': 1,
                                          'mean_delta_e': 0., 'predicted_ms': 0.}))
            before = resume.read_bytes()
            with mock.patch.object(import_settings, 'load_scene', return_value=scene), \
                    mock.patch.object(fitted, 'placed_variant', return_value=job) as placed, \
                    mock.patch.object(bake_fidelity, 'build_host', return_value='host') as build_host, \
                    mock.patch.object(cost_model, 'load', return_value=([],)), \
                    mock.patch.object(stages, 'gpu_inputs', return_value={}), \
                    mock.patch.object(stages, 'Keeper', return_value=keeper), \
                    mock.patch.object(stages, 'link_inputs') as link, \
                    mock.patch.object(stages, 'run') as run, mock.patch.object(stages, 'apply_tables'), \
                    mock.patch.object(stages, 'sync_images') as sync, \
                    mock.patch.object(fitted, 'plot_pareto'), \
                    mock.patch.object(stages, 'machine_table', return_value='machine fixture'), \
                    mock.patch.object(stages, 'submit_light_fits', return_value='light fits') as light, \
                    mock.patch.object(stages, 'light_sheets') as sheets:
                stages._gpu(NS(smoke=False, scene=Path("other.scene.toml"), object="hall", orbit_material="urn",
                               orbit_side=4), out, root / 'work', Executor())
            light.assert_called_once_with(keeper, Path('other.scene.toml'), work)
            (command, log), = orbits
            self.assertEqual(command[1:], [stages.ROOT / "launcher/tools/r3d/cards/octahedral/orbit.py",
                                           Path("other.scene.toml"), "--object", "hall", "--material", "urn", "--side",
                                           4, "--out", out / "render/gpu/impostor-orbit.webp"],
                             "the orbit is admitted as one more worker, under ORBIT_BYTES")
            self.assertEqual(log, work / "orbit.log")
            self.assertEqual(sheets.call_args.args[0], 'light fits')
            build_host.assert_called_once_with(stages.HOST_SCRIPT, work / 'host', Path('other.scene.toml'))
            placed.assert_called_once_with(scene, "hall")
            self.assertEqual([call.args for call in link.call_args_list], [(work / "inputs", Path("start"), Path("references"))])
            self.assertEqual({path.name for path in (out / "tables").iterdir()},
                             {"other-normal.md", "other-budget.md", "other-gpu.md", "bake-steps.md"})
            table = (out / 'tables/bake-steps.md').read_text()
            self.assertIn("| fit-start | prepare fixture | 100% | 4 | 3 |", table)
            self.assertIn("| fit | fit fixture | 100% | 3 | 2 |", table)
            self.assertNotIn("Wall s", table)
            self.assertIn("![Bake steps](../images/render/gpu/bake-steps.png)", table)
            self.assertTrue((out / 'render/gpu/bake-steps.png').is_file())
            sync.assert_called_once_with(out / 'render/gpu', stages.ROOT / 'docs/images/render/gpu', check=False)
            expected_rows = ['start', 'fit', 'normal-0', 'normal-0.1', 'normal-0.3',
                             'cost-0.1']
            self.assertEqual(consumed, expected_rows)
            self.assertEqual({label: measured[label] for label in ('start', 'fit',
                                                                   'normal-0', 'normal-0.3')},
                             {'start': work / 'inputs/room.hall.bundle',
                              'fit': Path('kept/fit/fitted.bundle'),
                              'normal-0': Path('kept/normal-0/fitted.bundle'),
                              'normal-0.3': Path('kept/fit/fitted.bundle')},
                             "a kept result is measured from its cache folder; the recipe's own point is its fit")
            measurements = json.loads((out / 'measurements.json').read_text())
            self.assertEqual([row[0] for row in measurements['rows']], expected_rows)
            self.assertEqual([row['cost_weight'] for row in measurements['sweep']], [0., .1])
            self.assertEqual(resume.read_bytes(), before)
            fits = keeper.of('fit')
            self.assertEqual(completed, [args[1].name for args, _ in reversed(fits)])
            self.assertCountEqual([(point_dir.name, point.get('cost_weight', 0.),
                                    job.renderer.fit.normal_weight, inputs.name)
                                   for (point, point_dir, _scene, job, inputs), _ in fits], [
                ('fit', 0., .3, 'inputs'),
                ('normal-0', 0., 0., 'inputs'), ('normal-0.1', 0., .1, 'inputs'),
                ('cost-0.1', .1, .3, 'inputs')])
            sheet = [call.args[0] for call in run.call_args_list if call.args[1].name == 'sheet.log']
            self.assertEqual(len(sheet), 1)
            command = [str(word) for word in sheet[0]]
            columns = [(command[i + 1], command[i + 2]) for i, word in enumerate(command) if word == '--bake']
            self.assertEqual(columns, [('simplifier', 'start.avi'), ('fit', 'fit.avi')])
            table = (out / 'tables/other-gpu.md').read_text().splitlines()
            self.assertEqual([line.split(' | ')[0].strip('| ') for line in table[2:4]],
                             ['start', 'fit'])

class KeeperTests(unittest.TestCase):
    """The keeper on the demo scene's real keys, with a scratch cache and an executor that only records."""
    SCENE = stages.ROOT / "launcher/demo/sponza/sponza.scene.toml"

    def setUp(self):
        from concurrent.futures import Future
        from r3d.import_settings import load_scene
        from r3d.fitted_variant import placed_variant
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.submitted = []

        def submit(function, *args, **options):
            self.submitted.append((function, args, options))
            return Future()
        self.keeper = stages.Keeper(mock.Mock(submit=mock.Mock(side_effect=submit)), self.root / "cache")
        self.scene = load_scene(self.SCENE)
        self.fitted = next(job.object.name for job in self.scene.renderers if job.renderer.fit)
        self.jobs = [placed_variant(self.scene, self.fitted)]
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        (self.inputs / f"{self.jobs[0].asset_name}.bundle").write_bytes(b"start")
        from r3d.reference_set import reference_inputs
        from test_r3d_reference import write_reference_tree
        self.sets = reference_inputs(self.jobs[0], self.scene).sets()
        write_reference_tree(self.inputs, self.sets)

    def tearDown(self):
        self.directory.cleanup()

    def fit_folder(self, point=None, job=None, scene=None):
        future = self.keeper.fit(point or {}, self.root / "point", scene or self.scene, job or self.jobs[0],
                                 self.inputs)
        return next(folder for folder, made in self.keeper.made.items() if made is future)

    def test_a_reference_set_asked_for_twice_is_made_once_in_the_bakes_folder(self):
        from unittest import mock
        from bake import produce
        with mock.patch.object(produce, "trace_machine", return_value=["cuda_ad_rgb", "GPU", "1.0"]):
            first = self.keeper.references(self.jobs[0], self.scene)
            self.assertIs(self.keeper.references(self.jobs[0], self.scene), first)
            folder = produce.reference_folder(self.root / "cache", self.keeper.keys(self.jobs[0], self.scene)["reference"])
        self.assertEqual(len(self.submitted), 1)
        function, (key, _job, _scene, cache, *pose_keys), _options = self.submitted[0]
        stage_keys = self.keeper.keys(self.jobs[0], self.scene)
        self.assertEqual(pose_keys, [stage_keys["reference_pose"], stage_keys["traced_pose"]])
        self.assertIs(function, stages.kept_references)
        self.assertEqual((key, cache), (self.keeper.keys(self.jobs[0], self.scene)["reference"], self.root / "cache"))
        self.assertIs(first, self.keeper.made[folder])

    def test_a_done_folder_is_not_made_again_and_replays_its_steps(self):
        from bake.produce import DONE
        future = self.keeper.start(self.jobs[0], self.scene)
        folder = self.submitted[0][1][0]
        folder.mkdir(parents=True)
        (folder / DONE).write_text("done\n")
        (folder / stages.STEPS).write_text(json.dumps([{"step": "carve"}]))
        later = stages.Keeper(self.keeper.executor, self.root / "cache")
        kept = later.start(self.jobs[0], self.scene).result()
        self.assertEqual(kept, stages.Kept(folder, [{"step": "carve"}]))
        self.assertEqual(len(self.submitted), 1, "the next run makes nothing")
        self.assertFalse(future.done())

    def test_cost_and_look_fit_under_their_own_keys(self):
        import copy
        from r3d.fitted_variant import placed_variant
        from r3d.import_settings import load_scene
        folders = {"recipe": self.fit_folder()}
        normal = copy.deepcopy(self.jobs[0])
        normal.renderer.fit.normal_weight = 0.1
        folders["normal"] = self.fit_folder(job=normal)
        folders["cost"] = self.fit_folder({"cost_weight": 0.1})
        look = load_scene(stages.write_look_scene(self.SCENE, "direct", self.root / "look"))
        reference = self.inputs / self.sets.training[0][1] / "frame.png"
        original = reference.read_bytes()
        reference.write_bytes(b"direct light picture")
        folders["look"] = self.fit_folder(job=placed_variant(look, self.jobs[0].renderer.variant.name), scene=look)
        reference.write_bytes(original)
        self.assertEqual(len(set(folders.values())), len(folders), folders)
        self.assertEqual(self.fit_folder({"cost_weight": 0.0}), folders["recipe"])
        (self.inputs / f"{self.jobs[0].asset_name}.bundle").write_bytes(b"other start")
        self.assertNotEqual(self.fit_folder(), folders["recipe"], "a fit counts its start's bytes")

    def test_a_fit_counts_the_reference_bytes_it_reads(self):
        before = self.fit_folder()
        reference = self.inputs / self.sets.training[0][1] / "frame.png"
        reference.write_bytes(b"different training picture")
        self.assertNotEqual(self.fit_folder(), before)

    def test_a_cost_weighted_fit_counts_the_cost_model(self):
        weighted = {"cost_weight": 0.1}
        before = self.fit_folder(weighted)
        unweighted = self.fit_folder({"cost_weight": 0.0})
        weights = self.root / "weights.txt"
        weights.write_text("feature other\n")
        with mock.patch.object(stages, "WEIGHTS", weights):
            self.assertNotEqual(self.fit_folder(weighted), before)
            self.assertEqual(self.fit_folder({"cost_weight": 0.0}), unweighted)

    def test_the_code_that_makes_a_result_is_in_its_key(self):
        self.keeper.start(self.jobs[0], self.scene)
        before = self.submitted[-1][1][0]
        with mock.patch.object(stages, "code_digest", return_value="changed"):
            self.keeper.start(self.jobs[0], self.scene)
        self.assertNotEqual(self.submitted[-1][1][0], before)

    def test_inputs_link_the_reference_set_and_the_start(self):
        references, start = self.root / "references", self.root / "start"
        (references / "reference_probes").mkdir(parents=True)
        (references / "probes.txt").write_text("poses")
        start.mkdir()
        (start / "start.bundle").write_bytes(b"mesh")
        (start / stages.STEPS).write_text("[]")
        inputs = self.root / "linked"
        for _ in range(2):
            stages.link_inputs(inputs, start, references)
        self.assertEqual(sorted(path.name for path in inputs.iterdir()), ["probes.txt", "reference_probes", "start.bundle"])
        self.assertEqual((inputs / "start.bundle").read_bytes(), b"mesh")
        self.assertTrue((inputs / "reference_probes").is_dir())


@unittest.skipUnless(sys.platform == "linux", "the GPU stage and its fingerprint run on Linux")
class GpuInputsTests(unittest.TestCase):
    def test_the_fingerprint_covers_what_the_stage_runs_without_numeric_dependencies(self):
        """A hosted runner with no numpy or Pillow takes it; it names the scripts the stage starts, the
        files its code names, what the host renderer compiles and the scene's locked bakes."""
        code = """
import importlib.util, json, sys
from pathlib import Path
sys.modules.update(numpy=None, PIL=None)
spec = importlib.util.spec_from_file_location("doc_stages", sys.argv[1])
stages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stages)
from bake import bake
inputs = stages.gpu_inputs(stages.ROOT / "launcher/demo/sponza/sponza.scene.toml", "atrium_fitted_full")
assert bake.digest(inputs) == bake.digest(
    stages.gpu_inputs(stages.ROOT / "launcher/demo/sponza/sponza.scene.toml", "atrium_fitted_full"))
print(json.dumps(inputs))
"""
        result = subprocess.run([sys.executable, "-c", code, str(PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        inputs = json.loads(result.stdout)
        for name in ("code launcher/tools/render/doc_stages.py", "code launcher/tools/render/render_compare.py",
                     "code launcher/tools/r3d/fitted_variant.py", "file launcher/tools/r3d/board_cost_weights.txt",
                     "host launcher/main/render/raster.c", "host launcher/tools/render/scene_viewer.c",
                     "native launcher/main/display/display.h",
                     "bake sponza.atrium_fitted_full.start.bundle", "bake sponza.atrium_fitted_full.bundle"):
            self.assertIn(name, inputs)
        self.assertNotIn("code launcher/tools/bake/bake.py", inputs)
        self.assertEqual([name for name in inputs if "/apps/" in name], [])


if __name__ == "__main__":
    unittest.main()

"""Pipeline costs use recorded stages and injected machine probes."""
import itertools
import pathlib
import sys
import tempfile
import unittest
import threading
import time
from unittest.mock import patch
from types import SimpleNamespace

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "render"))
from r3d import process_budget
import bake_steps
import doc_stages
from tests.r3d_env import needs_llvm  # noqa: E402


class PipelineMeasuresTests(unittest.TestCase):
    def test_peak_is_maximum_even_when_probe_falls(self):
        probe = iter([(100, 200), (10, 20)])
        recorder = process_budget.StepRecorder(probe=lambda gpu: next(probe), interval=None)
        with recorder.step("fit", 12):
            pass
        self.assertEqual(recorder.rows[0]["peak_ram_bytes"], 100)
        self.assertEqual(recorder.rows[0]["peak_vram_bytes"], 200)

    def test_raising_body_records_wall_time_and_propagates(self):
        recorder = process_budget.StepRecorder(clock=iter([1, 4]).__next__, probe=lambda gpu: (0, None), interval=None)
        with self.assertRaisesRegex(RuntimeError, "body"):
            with recorder.step("fit", 12):
                raise RuntimeError("body")
        self.assertEqual(recorder.rows[0]["wall_s"], 3)

    def test_default_poll_captures_mid_step_peak_and_joins(self):
        entered, released = threading.Event(), threading.Event()
        threads = []
        def probe(gpu):
            if threading.current_thread() is not threading.main_thread():
                threads.append(threading.current_thread())
                entered.set()
                if not released.wait(5):
                    raise RuntimeError("probe not released")
                # Still sampling after the step body ends, so only the step's own join can have ended it.
                time.sleep(0.2)
                return 100, None
            return 1, None
        recorder = process_budget.StepRecorder(probe=probe)
        with recorder.step("fit", 12):
            try:
                self.assertTrue(entered.wait(5))
            finally:
                released.set()
        alive = [thread.is_alive() for thread in threads]
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(threads)
        self.assertEqual(alive, [False] * len(threads))
        self.assertEqual(recorder.rows[0]["peak_ram_bytes"], 100)

    def test_default_gpu_poll_never_launches_a_subprocess(self):
        sampled = threading.Event()
        def rss(pid, field):
            if threading.current_thread() is not threading.main_thread():
                sampled.set()
            return 10
        recorder = process_budget.StepRecorder()
        with patch.object(process_budget, "status_bytes", side_effect=rss), \
                patch.object(process_budget, "gpu_resident_bytes", return_value={}) as gpu:
            with recorder.step("fit", 12, gpu=True):
                self.assertTrue(sampled.wait(5))
        self.assertEqual(gpu.call_count, 2)

    def test_injected_gpu_probe_polls_cpu_memory_only(self):
        sampled = threading.Event()
        calls = []
        def probe(gpu):
            calls.append((threading.current_thread() is threading.main_thread(), gpu))
            if not calls[-1][0]:
                sampled.set()
            return 10, 20 if gpu else None
        recorder = process_budget.StepRecorder(probe=probe)
        with recorder.step("fit", 12, gpu=True):
            self.assertTrue(sampled.wait(5))
        self.assertEqual([gpu for main, gpu in calls if main], [True, True])
        self.assertTrue(all(not gpu for main, gpu in calls if not main))

    def test_gpu_memory_uses_larger_reserved_or_resident_peak(self):
        for reserved, expected in ((300, 300), (100, 200)):
            with self.subTest(reserved=reserved):
                cuda = SimpleNamespace(is_initialized=lambda: True, max_memory_reserved=lambda: reserved)
                with patch.dict(sys.modules, torch=SimpleNamespace(cuda=cuda)), \
                        patch.object(process_budget, "gpu_resident_bytes", return_value={process_budget.os.getpid(): 200}), \
                        patch.object(process_budget, "status_bytes", return_value=10):
                    self.assertEqual(process_budget.step_memory(True), (10, expected))

    def test_gpu_step_resets_reserved_peak_before_entry_probe(self):
        events = []
        cuda = SimpleNamespace(is_initialized=lambda: True, reset_peak_memory_stats=lambda: events.append("reset"))
        def probe(gpu):
            events.append("probe")
            return 10, 20 if gpu else None
        recorder = process_budget.StepRecorder(probe=probe, interval=None)
        with patch.dict(sys.modules, torch=SimpleNamespace(cuda=cuda)):
            with recorder.step("cpu", 1):
                pass
            self.assertEqual(events, ["probe", "probe"])
            events.clear()
            with recorder.step("gpu", 1, gpu=True):
                self.assertEqual(events, ["reset", "probe"])
        self.assertEqual(events, ["reset", "probe", "probe"])

    def test_machine_cores_distinguish_sockets_and_merge_hyperthreads(self):
        cpuinfo = "\n\n".join(f"model name : Fixture CPU\nphysical id : {socket}\ncore id : {core}\n"
                                 for socket in (0, 1) for core in (0, 1) for thread in (0, 1))
        probes = doc_stages.machine_probes(cpuinfo, "MemTotal: 1024 kB\n", "GPU, 4096, 123\n",
                                          dict(threads=8, CUDA="12", OS="host", Python="3", Mitsuba="1", PyTorch="2"))
        self.assertEqual(probes["Cores/threads"], "4/8")

    def test_null_recorder_starts_no_thread_or_probe(self):
        with patch.object(process_budget.threading, "Thread") as thread, \
                patch.object(process_budget, "step_memory") as probe:
            with process_budget.NULL_RECORDER.step("source load", 0) as step:
                step["triangles_out"] = 12
        thread.assert_not_called()
        probe.assert_not_called()

    def test_repeated_name_raises_and_keeps_first_input(self):
        recorder = process_budget.StepRecorder(probe=lambda gpu: (0, None), interval=None)
        with recorder.step("light", 12):
            pass
        with self.assertRaises(ValueError):
            with recorder.step("light", 99):
                pass
        self.assertEqual(recorder.rows[0]["triangles_in"], 12)

    def test_summed_entries_add_into_one_row_and_a_plain_repeat_still_raises(self):
        peaks = itertools.chain([(5, None), (9, None), (7, 30), (2, 40)], itertools.repeat((0, None)))
        clock = itertools.chain([0, 2, 10, 13], itertools.repeat(0))
        recorder = process_budget.StepRecorder(clock=clock.__next__, probe=lambda gpu: next(peaks), interval=None)
        with recorder.step("meshlets", 4, summed=True) as step:
            step["triangles_out"] = 3
        with recorder.step("meshlets", 6, summed=True, gpu=True) as step:
            step["triangles_out"] = 5
        self.assertEqual(recorder.rows, [{"step": "meshlets", "triangles_in": 10, "triangles_out": 8, "wall_s": 5,
                                          "peak_ram_bytes": 9, "peak_vram_bytes": 40}])
        with self.assertRaises(ValueError):
            with recorder.step("meshlets", 1):
                pass
        with recorder.step("light", 1):
            pass
        with self.assertRaises(ValueError):
            with recorder.step("light", 1, summed=True):
                pass

    def test_missing_memory_is_not_available(self):
        row = dict(step="fit", wall_s=1, triangles_in=2, triangles_out=1,
                   peak_ram_bytes=None, peak_vram_bytes=None)
        self.assertIn("| not available | not available |", bake_steps.steps_table([("fixture", [row])]))

    def test_machine_parsing_and_field_order(self):
        probes = doc_stages.machine_probes("model name : Fixture CPU\nphysical id : 0\ncore id : 0\n",
                                          "MemTotal: 8388608 kB\nMemAvailable: 1024 kB\n",
                                          "Fixture GPU, 4096, 123\n", dict(threads=2, CUDA="12", OS="host",
                                          Python="3", Mitsuba="1", PyTorch="2"))
        self.assertEqual(probes['RAM'], '8.0 GiB')
        self.assertEqual(probes['Cores/threads'], '1/2')
        self.assertEqual(probes['GPU'], 'Fixture GPU')
        self.assertEqual(probes['VRAM'], '4096 MiB')
        self.assertEqual(probes['Driver'], '123')
        self.assertEqual([line.split('|')[1].strip() for line in doc_stages.machine_table(probes).splitlines()[2:]],
                         list(doc_stages.MACHINE_FIELDS))
    @needs_llvm
    def test_importer_counts_real_stage_boundaries_without_gpu(self):
        import numpy as np
        from types import SimpleNamespace as NS
        from r3d import mesh_import, lit_mesh, mesh_source
        source = NS(p=np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [1., 1., 0.]]),
                    tri_o=np.zeros(4, dtype=int), object_names=["mesh"],
                    tri_v=np.array([[0, 1, 2], [1, 3, 2], [0, 1, 2], [0, 1, 2]]), tri_t=np.zeros((4, 3), dtype=int),
                    tri_m=np.array([0, 1, 0, 0]), uv=[], textures={}, names=["surface", "foliage"])
        settings = NS(cards=None, curves=False, seed=5, position_scale=None, alpha_keep=.5, thin=NS(material="foliage", keep=0),
                      simplify=None, double_sided=[], meshes=(), meshlet_triangles=lit_mesh.MESHLET_TRIANGLES, lod=False,
                      morph=False)
        job = NS(settings=settings, renderer=NS(visibility=NS(rounds=1), face_samples=None, variant=NS(triangles=None, ceiling=None)), bake=None)
        recorder = process_budget.StepRecorder(probe=lambda gpu: (100, None), interval=None)
        with patch.object(mesh_import, "load_source", return_value=source), \
                patch.object(mesh_source, "drop_masked", return_value=(source.tri_v[:3], source.tri_t[:3], source.tri_m[:3], np.array([True, True, True, False]))), \
                patch.object(mesh_import, "RayQuery"), \
                patch.object(mesh_import, "place_visibility_eyes"), \
                patch.object(mesh_import, "visible_from_region", return_value=np.array([True, True, False])), \
                patch.object(mesh_import, "shade_unlit", side_effect=lambda src, mat, p, t, double: (p, np.zeros_like(p), t)):
            geometry = mesh_import.bake_geometry(job, None, recorder=recorder)
        mesh = NS(tris=geometry.tris, lod=None, groups=None)
        with tempfile.TemporaryDirectory() as directory, patch.object(mesh_import, "bake_lit_mesh", return_value=mesh), \
                patch.object(lit_mesh, "mesh_blob", return_value=b"mesh"):
            mesh_import.write_baked(job, None, pathlib.Path(directory), "fixture", geometry, recorder=recorder)
        self.assertEqual([row["step"] for row in recorder.rows],
                         ["source load", "alpha mask", "visibility", "thin", "light", "simplify", "meshlets", "write"])
        self.assertEqual([(row["triangles_in"], row["triangles_out"]) for row in recorder.rows],
                         [(0, 4), (4, 3), (3, 2), (2, 1), (1, 1), (1, 1), (1, 1), (1, 1)])
        self.assertTrue(all(row["peak_vram_bytes"] is None for row in recorder.rows))
        self.assertFalse(hasattr(mesh, "measurements"))

        recorder = process_budget.StepRecorder(probe=lambda gpu: (100, None), interval=None)
        job.renderer.face_samples = (1, 1, 1, 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(mesh_import, "flat_colours", return_value=[]), \
                patch.object(mesh_import, "bake_lit_mesh", return_value=mesh), patch.object(lit_mesh, "mesh_blob", return_value=b"mesh"):
            mesh_import.write_baked(job, None, pathlib.Path(directory), "flat", geometry, recorder=recorder)
        self.assertEqual([row['step'] for row in recorder.rows], ['face colours', 'meshlets', 'write'])

    def test_measured_fit_records_actual_input_output_triangles(self):
        from types import SimpleNamespace as NS
        from r3d import lit_mesh
        from r3d.fit import stage
        from r3d.mesh_bundle import start_file
        job = NS(asset_name="test.fixture")
        recorder = process_budget.StepRecorder(probe=lambda gpu: (100, 200), interval=None)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(lit_mesh, "read_lit_mesh", side_effect=[NS(tris=[0]*12), NS(tris=[0]*8)]) as read, \
                patch.object(stage, "fit", return_value=pathlib.Path(directory) / "fit.bundle"):
            inputs = pathlib.Path(directory)
            start = start_file(job, inputs)
            start.touch()
            result = stage.fit_point({}, inputs / "work", None, None, job, inputs, recorder=recorder)
        self.assertEqual([call.args[0] for call in read.call_args_list], [start, pathlib.Path(result["mesh"])])
        self.assertEqual([(row["step"], row["triangles_in"], row["triangles_out"])
                          for row in recorder.rows], [("fit", 12, 8)])
        self.assertEqual(recorder.rows[0]["peak_vram_bytes"], 200)

    def test_step_recorder_accumulates_once_and_preserves_counts(self):
        recorder = process_budget.StepRecorder(clock=iter([0, 1, 2, 4, 5, 8]).__next__,
                                               probe=lambda gpu: (12, 34 if gpu else None), interval=None)
        with recorder.step("source load", 0) as step:
            step["triangles_out"] = 10
        with recorder.step("light", 10, gpu=True) as step:
            step["triangles_out"] = 10
        with self.assertRaises(ValueError):
            with recorder.step("light", 99, gpu=True):
                pass
        self.assertEqual([row["step"] for row in recorder.rows], ["source load", "light"])
        self.assertEqual([(row["triangles_in"], row["triangles_out"]) for row in recorder.rows], [(0, 10), (10, 10)])
        self.assertEqual([row["wall_s"] for row in recorder.rows], [1, 2])
        self.assertEqual([row["peak_ram_bytes"] for row in recorder.rows], [12, 12])
        self.assertEqual([row["peak_vram_bytes"] for row in recorder.rows], [None, 34])

    def test_machine_table_uses_injected_probes_and_step_columns(self):
        probes = {name: name + " fixture" for name in doc_stages.MACHINE_FIELDS}
        table = doc_stages.machine_table(probes)
        for name in probes:
            self.assertIn(f"| {name} | {name} fixture |", table)
        rows = [{"step": "fit", "wall_s": 2.5, "triangles_in": 12, "triangles_out": 8,
                 "peak_ram_bytes": 1048576, "peak_vram_bytes": 2097152}]
        table = bake_steps.steps_table([("variant", rows)])
        self.assertEqual(table.splitlines()[0], "| Variant | Step | Share of variant | Triangles in | Triangles out "
                                                "| Peak RAM MiB | Peak VRAM MiB |")
        self.assertIn("| variant | fit | 100% | 12 | 8 | 1.0 | 2.0 |", table)
        table = bake_steps.steps_table([("variant", rows)], seconds=True)
        self.assertIn("| variant | fit | 2.500 | 100% | 12 | 8 | 1.0 | 2.0 |", table)

    def test_bake_steps_shares_triangles_and_memory(self):
        def row(step, wall_s, triangles_in, triangles_out, ram, vram=None):
            return dict(step=step, wall_s=wall_s, triangles_in=triangles_in, triangles_out=triangles_out,
                        peak_ram_bytes=ram, peak_vram_bytes=vram)
        from render.byte_sizes import GB_BYTES as gib
        variants = [("a-bake", [row("load", 1, 0, 100, gib), row("simplify", 3, 100, 10, 2 * gib)]),
                    ("b-bake", [row("load", 1, 0, 100, gib), row("simplify", 1, 100, 20, gib)]),
                    ("b-fit", [row("fit", 9, 20, 15, gib, gib // 2)])]
        self.assertEqual(bake_steps.shares(variants[0][1]), [25.0, 75.0])
        self.assertEqual(bake_steps.triangle_bars(variants),
                         [("after load", 100), ("after simplify, a-bake", 10), ("after simplify, b-bake", 20),
                          ("after fit", 15)])
        self.assertEqual(bake_steps.memory_line(variants),
                         "Peak memory: 2.0 GiB of RAM (in simplify) and 0.5 GiB of VRAM (in fit).")
        self.assertEqual([variant for variant, rows in variants if not bake_steps.on_gpu(rows)], ["a-bake", "b-bake"])



if __name__ == "__main__":
    unittest.main()

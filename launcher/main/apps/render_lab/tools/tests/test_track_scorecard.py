"""Exercise scorecard capture provenance, revision joins, image pixels and part geometry."""
import csv
import gzip
import json
from multiprocessing.reduction import ForkingPickler
import pathlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

TOOLS = pathlib.Path(__file__).resolve().parents[5] / "tools"
REPO = TOOLS.parents[1]
sys.path[:0] = [str(TOOLS), str(pathlib.Path(__file__).resolve().parents[1] / "scorecard")]

import captures
from perf import frame_profile
import report
import scorecard
from build.c_header import read_define
from perf.capture import QUARTERS
from r3d.geometry import directed_distance, nearest_triangles, triangle_search
from r3d.objects.part_shape import (HAUSDORFF_PERCENTILE, SAMPLE_SEED, front_iou, measure_parts,
                                    part_samples, relative_distance)

PORTRAIT, LANDSCAPE = QUARTERS


def directed_p99(corners, target, rng):
    """Distances from area samples to the target's nearest triangles, at p99."""
    if not len(corners):
        return 0.0
    points = part_samples(corners, rng)
    return directed_distance(nearest_triangles(points, target)[2], percentile=HAUSDORFF_PERCENTILE)


def shape_measure(source, drawn, source_search=None, drawn_search=None, rng=None):
    """Front IoU and relative Hausdorff for an isolated part or a part of two searched meshes."""
    if drawn_search is None and not len(drawn):
        return 0.0, None
    source_search = source_search or triangle_search(source)
    drawn_search = drawn_search or triangle_search(drawn)
    rng = np.random.default_rng(SAMPLE_SEED) if rng is None else rng
    there = directed_p99(source, drawn_search, rng)
    back = directed_p99(drawn, source_search, rng)
    return front_iou(source, drawn), relative_distance(source, there, back)


def profile(row="sponza", quarter=PORTRAIT):
    return (f"frame_profile: {row} frames=3 mean 47205us med 47828us p95 58351us "
            f"worst 60334us best 30837us | fps mean 21.18 low 17.14 worst 16.57 quarter={quarter}")


def heap(row="sponza", quarter=PORTRAIT, free=4096, largest=2048):
    return f"frame_heap: {row} free={free} largest={largest} quarter={quarter}"


def part(material, name, iou, distance):
    return dict(material=material, part=name, source_object="wall", iou=iou, hausdorff=distance)


def revision(name, **scenes):
    return dict(revision=name, scenes=scenes)


class CaptureTests(unittest.TestCase):
    def test_heap_reads_size_t_format_and_preserves_other_patterns(self):
        header = frame_profile.HEADER
        template = read_define(header, "FRAME_PROFILE_HEAP")
        self.assertEqual(template.count("%zu"), 2)
        line = (template.replace("%zu", "%u") + frame_profile.QUARTER_FORMAT) % ("sponza", 8192, 6144, LANDSCAPE)
        self.assertEqual(frame_profile.first_frame_heaps(line),
                         [dict(row="sponza", quarter=LANDSCAPE, free=8192, largest=6144)])
        with self.assertRaisesRegex(ValueError, "format fields differ"):
            frame_profile._log_pattern("FRAME_PROFILE_HEAP", (("row", r"\S+"),))

        summary = "sponza both cores: mean 12us (2.0 fps before present), worst 13us, med 11us, p95 12us"
        peak = "frame_peak: sponza rank=1 t=62ms frame=61us prominence=33us"
        replay = "frame_replay: sponza t=62ms tris=52 | mean 1.234 ms p95 2.000 ms"
        text = "\n".join(f"{line} quarter={PORTRAIT}" for line in (summary, peak, replay))
        [parsed] = frame_profile.profiles(profile())
        self.assertEqual((parsed["row"], parsed["p95"], parsed["quarter"]), ("sponza", 58351, PORTRAIT))
        [parsed] = frame_profile.summaries(text)
        self.assertEqual((parsed["row"], parsed["p95"], parsed["quarter"]), ("sponza", 12, PORTRAIT))
        [parsed] = frame_profile.peaks(text)
        self.assertEqual((parsed["t_ms"], parsed["prominence_us"]), (62, 33))
        [parsed] = frame_profile.replays(text)
        self.assertEqual((parsed["t_ms"], parsed["counts"]), (62, {"tris": 52}))

    def test_each_quarter_keeps_its_own_first_run_heap(self):
        rows = [("sponza", PORTRAIT, 4096), ("bistro", LANDSCAPE, 6144), ("sponza", LANDSCAPE, 8192),
                ("sponza", PORTRAIT, 9999), ("bistro", PORTRAIT, None)]
        lines = [line for row, quarter, free in rows
                 for line in ([profile(row, quarter), heap(row, quarter, free)] if free else [profile(row, quarter)])]
        seen = captures.capture_rows("job-a", "\n".join(lines))
        self.assertEqual({(r["row"], r["quarter"]): r["heap"] for r in seen},
                         {(row, quarter): dict(free=free, largest=2048) if free else None
                          for row, quarter, free in rows if free != 9999})
        self.assertTrue(all(r["label"] == "job-a" for r in seen))
        [missing] = captures.capture_rows("job-b", "\n".join((profile(), profile(), heap())))
        self.assertIsNone(missing["heap"])

    def test_board_validation_missing_profiles_and_gzip(self):
        with self.assertRaisesRegex(ValueError, r"job-a: expected board A308.*20E8"):
            captures.capture_rows("job-a", "BOARD=20E8\n" + profile())
        with tempfile.TemporaryDirectory() as folder:
            plain, zipped = (pathlib.Path(folder) / file for file in ("capture.log", "capture.log.gz"))
            plain.write_text(profile(), encoding="utf-8")
            zipped.write_bytes(gzip.compress(plain.read_bytes()))
            self.assertEqual(captures.labeled_capture("job-a", plain), captures.labeled_capture("job-a", zipped))
            self.assertEqual(len(captures.labeled_capture("job-a", plain)), 1)
            plain.write_text("BOARD=A308\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "job-a: no frame profiles"):
                captures.labeled_capture("job-a", plain)

    def test_goals_and_ceilings_follow_named_quarters_in_the_capture(self):
        cases = [("sponza", LANDSCAPE, 51, 62, "under its ceiling"),
                 ("sponza", PORTRAIT, 71, 82, "over its ceiling"),
                 ("bistro", PORTRAIT, 91, 102, "board ceiling"),
                 ("bistro", LANDSCAPE, 111, None, "")]
        lines = []
        for row, quarter, goal, ceiling, verdict in cases:
            name = f"{row} {quarter}"
            lines.extend((profile(row, quarter), f"device_tests: PERF TARGET {name}: measured 10 us, goal {goal} us, distance -5%"))
            if ceiling is not None:
                suffix = " not enforced" if verdict == "board ceiling" else ""
                lines.append(f"device_tests: {name}: 20 us, {verdict} {ceiling} us{suffix}")
        lines.extend((profile(), "device_tests: PERF TARGET sponza portrait: measured 2 us, goal 99999 us, distance -5%"))
        seen = captures.capture_rows("job-a", "\n".join(lines))
        self.assertEqual([(r["row"], r["quarter"], r["goal"], r["ceiling"]) for r in seen],
                         [(row, quarter, goal, ceiling) for row, quarter, goal, ceiling, _ in cases])

    def test_real_board_log_supplies_sponza_and_bistro_goals(self):
        path = REPO / "docs/render/data/frame-profile-1-board.log"
        rows = captures.labeled_capture("board", path)
        self.assertEqual({(r["row"], r["quarter"]): (r["goal"], r["ceiling"])
                          for scene in ("sponza", "bistro") for r in captures.scene_captures(rows, scene)},
                         {("sponza", PORTRAIT): (48826, None), ("sponza", LANDSCAPE): (46066, None),
                          ("bistro", PORTRAIT): (36375, None), ("bistro", LANDSCAPE): (38062, None)})


class ReportTests(unittest.TestCase):
    def test_tables_cover_one_arm_budgets_heap_and_escaped_cells(self):
        row = dict(row="sponza", quarter=PORTRAIT, mean=1500, p95=2500)
        readings = [dict(row, label="job|a\ntrial", heap=None, goal=1800, ceiling=2700),
                    dict(row, label="job-b", heap=dict(free=5000, largest=3000), goal=1900, ceiling=None)]
        p = revision("parent", sponza=dict(captures=readings, sky=dict(holed=3, frames=10), pack_bytes=12345,
                                           held_out=dict(mean=2.0, sets=["probe", "path"], views=3)))
        t = revision("tip", sponza=dict(sky=dict(holed=4, frames=11, ceiling=5)))
        for parent, tip in ((p, t), (t, p)):
            text = report.markdown(parent, tip)
            self.assertIn("sponza · portrait", text)
            self.assertIn(r"not logged (job\|a trial)<br>5,000 / 3,000 B (job-b)", text)
            self.assertIn("mean goal 1.800 ms, p95 ceiling 2.700 ms", text)
            self.assertIn("mean goal 1.900 ms |", text)
            self.assertIn("12,345", text)
            self.assertIn("Held-out mean dE76", text)
            self.assertIn("2.000 (probe, path · 3 views)", text)
        self.assertIn("| Sky holed frames | 3/10 | 4/11 (ceiling 5) |", report.markdown(p, t))
        self.assertIn("| Pack bytes | 12,345 | not measured |", report.markdown(p, t))
        self.assertIn("| Pack bytes | not measured | 12,345 |", report.markdown(t, p))

    def test_parts_show_minimum_iou_maximum_distance_and_worst_first(self):
        parent = dict(parts=[part("stone", "parent", 0.9, 0.1), part("wood", "only", 0.8, 0.4)])
        tip = dict(parts=[part("stone", "a", 0.5, 0.1), part("stone", "b", 0.6, 0.3),
                          part("glass", "c", 0.2, None)])
        self.assertEqual(report.part_classes([parent, tip]), [
            "| glass | not measured | 0.2000 / — (1 undefined) |",
            "| stone | 0.9000 / 0.10000 | 0.5000 / 0.30000 |",
            "| wood | 0.8000 / 0.40000 | not measured |",
        ])

    def test_writes_parts_csv_and_sheet_only_for_available_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            Image.new("RGB", (2, 2)).save(root / "pose.png")
            p = revision("p", sponza=dict(parts=[part("wood", "z", 0.8, None), part("wood", "a", 0.9, 0.1)],
                                             images=["pose.png"]),
                         bistro=dict(images=["pose.png"]))
            t = revision("t", sponza=dict(parts=[part("wood", "a", 0.5, 0.2)], images=["pose.png"]))
            report.write_report(root, [p, t], [root, root])
            with (root / "sponza-parts.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([(r["part"], r["parent_hausdorff"], r["tip_iou"]) for r in rows],
                             [("a", "0.1", "0.5"), ("z", "", "")])
            self.assertTrue((root / "sponza.png").is_file())
            self.assertFalse((root / "bistro.png").exists())
            self.assertFalse((root / "bistro-parts.csv").exists())

    def test_overlay_spec_and_mask_count(self):
        for spec in ("report", ":nearest_upscale", "report:", "report:UPSCALE"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                report.overlay_callable(spec)
        self.assertIs(report.overlay_callable("report:nearest_upscale"), report.nearest_upscale)
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            Image.new("RGB", (2, 2)).save(root / "pose.png")
            arm = dict(images=["pose.png"], poses=[[]], size=[2, 2], path="scene.toml")
            for masks in ([], [np.ones((2, 2))] * 2):
                with self.assertRaises(ValueError):
                    report.write_sheet(root / "sheet.png", [arm, arm], [root, root], lambda *_: masks, root)

    def test_nearest_upscale_copies_whole_pixels(self):
        pixels = np.array([[[17, 34, 51], [68, 85, 102]]], dtype=np.uint8)
        actual = report.nearest_upscale(Image.fromarray(pixels), 2)
        np.testing.assert_array_equal(actual, pixels.repeat(2, axis=0).repeat(2, axis=1))

    def test_overlay_applies_only_the_masked_fraction(self):
        pixels = Image.new("RGB", (3, 1), "black")
        actual = report.tint_overlay(pixels, [[0, 0.5, 1]], (200, 100, 0), 0.5)
        self.assertEqual(list(actual.getdata()), [(0, 0, 0), (50, 25, 0), (100, 50, 0)])
        for invalid in ([[0]], [[0, 1, float("nan")]], [[0, 1, 2]]):
            with self.assertRaises(ValueError):
                report.tint_overlay(pixels, invalid, (200, 100, 0), 0.5)


class CliTests(unittest.TestCase):
    def test_part_worker_capacity_is_shared_by_concurrent_scenes(self):
        with patch.object(scorecard.sys, "platform", "win32"), \
                patch.object(scorecard, "windows_memory", return_value=(100 << 30, 100 << 30)), \
                patch.object(scorecard, "cores_available", return_value=16):
            self.assertEqual(scorecard.part_worker_count(2), 8)
            self.assertEqual(scorecard.part_worker_count(4), 4)

    def test_part_worker_capacity_preserves_scene_memory(self):
        with patch.object(scorecard.sys, "platform", "linux"), \
                patch.object(scorecard, "available_bytes", return_value=(3 << 30, 100 << 30, 3 << 30)), \
                patch.object(scorecard, "cores_available", return_value=32):
            self.assertEqual(scorecard.part_worker_count(4), 1)

    def test_capture_label_and_path_are_both_required(self):
        for spec in ("=capture.log", "job=", "capture.log"):
            with self.assertRaisesRegex(ValueError, "LABEL=PATH"):
                scorecard.parse_capture(spec)

    def test_compare_rejects_revision_without_scorecard_and_unknown_arm(self):
        args = SimpleNamespace(parent="main", tip="tip", capture=[])
        with patch.object(scorecard, "git", side_effect=["old", "new"]):
            with patch.object(scorecard.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
                with self.assertRaisesRegex(ValueError, "parent main .* has no scorecard"):
                    scorecard.compare(args)
        args.capture = [("other", "job=capture")]
        with patch.object(scorecard, "git", side_effect=["old", "new"]):
            with patch.object(scorecard.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
                with self.assertRaisesRegex(ValueError, "must be parent or tip"):
                    scorecard.compare(args)

    def test_table_rejects_a_different_tip_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            p, t = root / "parent.json", root / "tip.json"
            for path, name in ((p, "old"), (t, "new")):
                path.write_text(json.dumps(revision(name)), encoding="utf-8")
            with patch.object(scorecard, "git", return_value="other"):
                with self.assertRaisesRegex(ValueError, "--tip-tree does not match"):
                    scorecard.table(p, t, root, tip_tree=root)


class ShapeTests(unittest.TestCase):
    # Unequal sides fix both in-plane principal axes.
    WALL = np.array([[[0, 0, 0], [4, 0, 0], [4, 2, 0]], [[0, 0, 0], [4, 2, 0], [0, 2, 0]]], dtype=float)

    def test_planar_identity_empty_extra_missing_and_rotation(self):
        wall = self.WALL
        iou, distance = shape_measure(wall, wall)
        self.assertEqual(iou, 1.0)
        self.assertAlmostEqual(distance, 0.0)
        self.assertEqual(shape_measure(wall, wall[:0]), (0.0, None))
        extra = np.concatenate([wall, wall + [0, 0, 20]])
        iou, far = shape_measure(wall, extra)
        self.assertEqual(iou, 1.0)
        self.assertGreater(far, 4.0)

        along_widest_axis = wall + [2, 0, 0]
        self.assertAlmostEqual(shape_measure(wall, along_widest_axis)[0], 0.49, delta=0.04)

        half = wall * [1, 0.5, 1]
        iou, missing = shape_measure(wall, half)
        self.assertAlmostEqual(iou, 0.5, delta=0.04)
        self.assertGreater(missing, 0.2)
        self.assertEqual(shape_measure(wall, half), (iou, missing))
        self.assertAlmostEqual(shape_measure(wall * 32, half * 32)[1], missing)
        rotation = np.array([[0.6, 0, 0.8], [0, 1, 0], [-0.8, 0, 0.6]])
        self.assertAlmostEqual(shape_measure(wall @ rotation, half @ rotation)[0], iou, delta=0.03)
        self.assertEqual(shape_measure(np.zeros((1, 3, 3)), np.zeros((1, 3, 3))), (1.0, 0.0))

    def test_p99_ignores_one_outlier_among_many_points(self):
        samples = np.repeat([[1., 1., 0.]], 256, axis=0)
        samples[-1, 2] = 100
        distances = nearest_triangles(samples, triangle_search(self.WALL))[2]
        self.assertAlmostEqual(directed_distance(distances, percentile=HAUSDORFF_PERCENTILE), 0)
        self.assertAlmostEqual(directed_distance(distances), 100)
        with patch("r3d.objects.part_shape.area_samples", return_value=(samples, None)):
            self.assertAlmostEqual(shape_measure(self.WALL, self.WALL)[1], 0)

    def test_part_without_assigned_triangles_is_measured(self):
        wall = self.WALL
        vertices = np.concatenate([wall, wall + [10, 0, 0]]).reshape(-1, 3)
        faces = np.arange(len(vertices)).reshape(-1, 3)
        source = SimpleNamespace(p=vertices, tri_v=faces, tri_o=np.repeat([0, 1], 2), tri_m=np.repeat([0, 1], 2),
                                 names=["stone", "wood"], object_names=["front", "back"])
        front, back = measure_parts(source, vertices, faces[:2])
        self.assertEqual((front["source_object"], front["iou"]), ("front", 1.0))
        self.assertAlmostEqual(front["hausdorff"], 0)
        self.assertEqual((back["source_object"], back["material"], back["iou"]), ("back", "wood", 0.0))
        self.assertGreater(back["hausdorff"], 1)

    def test_batched_parts_match_the_individual_searches(self):
        from r3d.geometry import triangle_search
        from r3d.objects.part_shape import PARTS_PER_QUERY, SAMPLE_SEED

        count = PARTS_PER_QUERY + 1
        originals = [self.WALL + [index * 10, 0, 0] for index in range(count)]
        fitted = [np.concatenate([wall, wall + [0, 0, 4]]) for wall in originals[:-1]]
        fitted.append(self.WALL[:0])
        points = np.concatenate(originals).reshape(-1, 3)
        triangles = np.arange(len(points)).reshape(-1, 3)
        drawn = np.concatenate(fitted)
        source = SimpleNamespace(p=points, tri_v=triangles, tri_o=np.repeat(np.arange(count), 2),
                                 tri_m=np.zeros(len(triangles), dtype=int), names=["stone"],
                                 object_names=[str(index) for index in range(count)])
        source_search = triangle_search(np.concatenate(originals))
        drawn_search = triangle_search(drawn)
        rng = np.random.default_rng(SAMPLE_SEED)
        expected = [shape_measure(a, b, source_search, drawn_search, rng) for a, b in zip(originals, fitted)]

        def reject_array(_array):
            raise AssertionError("spawn payload contains a NumPy array")

        # Reject bulk transfers at any size, regardless of the platform's pipe limit.
        drawn_triangles = np.arange(drawn.size // 3).reshape(-1, 3)
        with patch.dict(ForkingPickler._extra_reducers, {np.ndarray: reject_array, np.memmap: reject_array}):
            rows = measure_parts(source, drawn.reshape(-1, 3), drawn_triangles, workers=2)
        self.assertEqual([(row["iou"], row["hausdorff"]) for row in rows], expected)

    def test_box_shift_has_known_front_iou_and_hausdorff(self):
        corners = [(0, 0), (2, 0), (2, 1), (0, 1)]
        points = np.array([(x, y, z) for z in (0, 0.75) for x, y in corners])
        floor = [[0, 1, 2], [0, 2, 3]]
        sides = [[a, b, b + 4] if half == 0 else [a, b + 4, a + 4]
                 for a, b in zip(range(4), (1, 2, 3, 0)) for half in range(2)]
        faces = np.concatenate([floor, np.asarray(floor) + 4, sides])
        iou, hausdorff = shape_measure(points[faces], (points + [0, 0.5, 0])[faces])
        self.assertAlmostEqual(iou, 1 / 3, delta=0.035)
        # The two exposed end faces are each 0.5 units from the other box at the farthest point.
        self.assertAlmostEqual(hausdorff, 0.211999576, places=6)


class HeldOutTests(unittest.TestCase):
    def test_held_out_score_parses_real_log_and_reports_unavailable_sets(self):
        from bake.bake import RowsUnavailable, SettingsError
        from held_out_reference import appearance, measure_held_out

        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": SimpleNamespace(background=0xFFFFFF)}))
        fit = SimpleNamespace(scene=scene)
        sets = [(name, pathlib.Path(name + ".txt"), pathlib.Path(name)) for name in ("probe", "path")]
        with (patch("held_out_reference.fit_rasterizer_reason", return_value=None),
              patch("held_out_reference.held_out_sets", return_value=sets) as held,
              patch.object(appearance, "load_views", side_effect=[(["a"], (2, 3)), (["b", "c"], (2, 3))]),
              patch.object(appearance, "delta_e_total", side_effect=[(12, 6), (60, 12)])):
            self.assertEqual(measure_held_out(fit, None, None, "mesh"),
                             {"mean": 4.0, "sets": ["probe", "path"], "views": 3})
            with (patch.object(appearance, "load_views", return_value=(["a"], (2, 3))),
                  patch.object(appearance, "held_out_line", return_value="5.594 over 1 views")):
                with self.assertRaisesRegex(ValueError, "unrecognized fit rasterizer score"):
                    measure_held_out(fit, None, None, "mesh")
            held.return_value = []
            self.assertEqual(measure_held_out(fit, None, None, "mesh"),
                             {"reason": "the fit declares no held-out views"})
        with patch("held_out_reference.fit_rasterizer_reason", return_value="CUDA unavailable"):
            self.assertEqual(measure_held_out(fit, None, None, "mesh"), {"reason": "CUDA unavailable"})
        with patch("held_out_reference.fit_rasterizer_reason", return_value=None):
            with patch("held_out_reference.held_out_sets", side_effect=RowsUnavailable("rows not available")):
                self.assertEqual(measure_held_out(fit, None, None, "mesh"), {"reason": "rows not available"})
            with patch("held_out_reference.held_out_sets", side_effect=SettingsError("animation is missing")):
                with self.assertRaisesRegex(SettingsError, "animation is missing"):
                    measure_held_out(fit, None, None, "mesh")

    def test_held_out_sets_read_the_probe_set_cached_or_packed_and_the_path_set_from_the_scoring_cache(self):
        from bake import bake, produce
        from held_out_reference import held_out_sets
        from r3d.reference_set import HELD_OUT, PROBE_HELD_OUT, PROBE_TRAINING, pack_references

        sets = SimpleNamespace(held_out=(PROBE_HELD_OUT,), training=(PROBE_TRAINING,))
        for camera in (None, ("flythrough", ("camera.anim.toml", "camera"))):
            with self.subTest(camera=camera), tempfile.TemporaryDirectory() as folder:
                root = pathlib.Path(folder)
                cached, path = root / "cache", root / "path"
                for pose, pictures in (PROBE_TRAINING, PROBE_HELD_OUT):
                    (cached / pictures).mkdir(parents=True)
                    (cached / pose).write_text(pose, encoding="utf-8")
                    (cached / pictures / "0.png").write_bytes(b"probe image")
                archive = root / "reference.tar.xz"
                archive.write_bytes(pack_references(cached, sets))
                fit = SimpleNamespace(job=None, scene=None, reference=archive, stages=dict(reference="ref"))
                with (patch("held_out_reference.reference_inputs", return_value=SimpleNamespace(sets=lambda: sets)),
                      patch("held_out_reference.flight_camera", return_value=camera),
                      patch.object(produce, "reference_folder", return_value=cached),
                      patch.object(bake, "fetch", return_value=archive),
                      patch.object(produce, "start_cards", return_value=("card",)),
                      patch.object(produce, "held_out_set", return_value=path) as traced):
                    work = root / "work"
                    unpacked = held_out_sets(fit, None, work)
                    (cached / produce.DONE).touch()
                    hits = held_out_sets(fit, None, work)
                path_sets = [("path", path / HELD_OUT[0], path / HELD_OUT[1])] if camera else []
                self.assertEqual(unpacked, [("probe", work / PROBE_HELD_OUT[0], work / PROBE_HELD_OUT[1]), *path_sets])
                self.assertEqual(hits, [("probe", cached / PROBE_HELD_OUT[0], cached / PROBE_HELD_OUT[1]), *path_sets])
                self.assertEqual((work / PROBE_HELD_OUT[1] / "0.png").read_bytes(), b"probe image")
                self.assertEqual(traced.call_count, 2 if camera else 0)
                if camera:
                    traced.assert_called_with(fit.job, fit.scene, None, camera_flight=camera, hidden_cards=("card",))


class SourceSampleCacheTests(unittest.TestCase):
    def test_a_reused_source_part_preserves_the_sampling_stream(self):
        from source_sample_cache import source_sample_cache

        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            source_id = "abc"
            generator = np.random.default_rng(1)
            fresh = np.random.default_rng(1)
            with source_sample_cache(root, source_id) as sample:
                first = sample(b"wall", generator, lambda: generator.random((3, 3)))
            with source_sample_cache(root, source_id) as sample:
                def unexpected():
                    self.fail("the source part was sampled again")

                reused = sample(b"wall", fresh, unexpected)
                np.testing.assert_array_equal(first, reused)
                np.testing.assert_array_equal(generator.random(3), fresh.random(3))
                other = sample(b"wall", fresh, lambda: np.zeros((1, 3)))
                self.assertEqual(other.shape, (1, 3))
            with source_sample_cache(root, "def") as sample:
                other = sample(b"wall", np.random.default_rng(1), lambda: np.ones((1, 3)))
                np.testing.assert_array_equal(other, np.ones((1, 3)))


class SurfaceSearchTests(unittest.TestCase):
    def test_library_surface_search_has_the_same_distances(self):
        from r3d.closest_point import ClosestPointQuery

        rng = np.random.default_rng(2)
        centres = rng.normal(size=(64, 1, 3)) * 16
        triangles = centres + rng.normal(size=(64, 3, 3))
        triangles[0] = triangles[0, 0]
        triangles[1] *= 100
        samples = np.concatenate([triangles[:, 0], triangles.mean(axis=1), rng.normal(size=(64, 3)) * 200])
        expected = nearest_triangles(samples, triangle_search(triangles))[2]
        positions = triangles.reshape(-1, 3)
        bounded = ClosestPointQuery(positions, np.arange(len(positions)).reshape(-1, 3))
        roundoff = 8 * np.finfo(np.float64).eps
        np.testing.assert_allclose(bounded.distances(samples), expected,
                                   rtol=roundoff, atol=roundoff * np.abs(positions).max())
        self.assertEqual(len(bounded.distances(samples[:0])), 0)

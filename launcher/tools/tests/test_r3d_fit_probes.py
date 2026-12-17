"""Checks probe placement, face selection and the fit's held-out closure gate."""

import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d import appearance_simplify, reference_set
    from r3d.appearance_simplify import FitMesh
    from r3d.views import probes
    from r3d.geometry import face_normals
except ImportError:
    np = None

try:
    import torch
except ImportError:
    torch = None

from tests.fit_stubs import stub_seal  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402



@unittest.skipIf(np is None, "the r3d environment is not installed")
class ClosureTests(unittest.TestCase):
    SIZE = (100, 100)
    PIXELS = SIZE[0] * SIZE[1]
    START_HOLES = 100

    @unittest.skipUnless(torch is not None and torch.cuda.is_available(), "requires CUDA")
    def test_a_lost_wall_is_a_hole_whether_sky_or_a_farther_wall_shows_through_it(self):
        from scipy.ndimage import binary_opening

        from r3d.fit import gbuffer
        from r3d.leaks import OPENING
        from r3d.poses import camera_rays
        from tests.test_r3d_appearance import cuda
        from tests.test_r3d_views_probes import closed_box

        size = (32, 32)
        eye, forward = (-3, 0, 0), np.array([1., 0., 0.])
        lens, half = 1, 1.0
        matrix = appearance_simplify.projection(eye, forward, *size, lens=lens, near=0.1)
        points, tris = closed_box(half)
        box = FitMesh(points, np.zeros_like(points), tris, np.zeros(len(tris), bool), 1, np.arange(len(points)))
        render = appearance_simplify.Renderer(tris, box.double, box.vertex_point, size, "cuda")
        depth = gbuffer.distance(render, cuda(points), cuda(matrix))[0].cpu().numpy()
        surface = np.count_nonzero(np.isfinite(depth))
        self.assertEqual(surface, 256)
        views = [(matrix, np.zeros((*size, 3), np.float32))]
        self.assertEqual(appearance_simplify.hole_pixels(box, views, size, [depth]), [0])

        opened = box._replace(tris=tris[2:], double=box.double[2:])
        single, = appearance_simplify.hole_pixels(opened, views, size, [depth])
        self.assertEqual(single, surface)

        origins, rays = camera_rays(*size, lens, eye, forward, samples=1)
        distance = (half - origins[:, 0]) / rays[:, 0]
        far = origins + distance[:, None] * rays
        hits = np.all(np.abs(far[:, 1:]) <= half, axis=1).reshape(depth.shape) & np.isfinite(depth)
        interior = binary_opening(hits, np.ones((OPENING, OPENING), bool))
        both = opened._replace(double=np.ones_like(opened.double))
        double, = appearance_simplify.hole_pixels(both, views, size, [depth])
        self.assertGreaterEqual(double, np.count_nonzero(interior))
        self.assertLessEqual(double, single)

    def test_closure_allows_the_limit_and_refuses_one_pixel_more(self):
        growth = int(appearance_simplify.CLOSURE_GROWTH * self.PIXELS)
        check = appearance_simplify.check_closure
        start = [self.START_HOLES, 0, 0]
        fitted = [self.START_HOLES - 1, 1, growth]
        line = check(sum(start), sum(fitted), self.PIXELS, start, fitted)
        self.assertIn(f"held-out see-through px: start {sum(start)}, fitted {sum(fitted)} over {self.PIXELS} pixels", line)
        self.assertTrue(line.endswith(f"2:0->{growth}, 1:0->1"), line)
        check(sum(start), 0, self.PIXELS, start, [0] * len(start))
        fitted[0] += 1
        with self.assertRaisesRegex(ValueError, "closure"):
            check(sum(start), sum(fitted), self.PIXELS, start, fitted)

    @staticmethod
    def two_triangles():
        return FitMesh(np.zeros((6, 3)), np.zeros((6, 3)), np.arange(6).reshape(2, 3), np.zeros(2), 8, np.arange(6))

    def stub_fit(self, stack, mesh, views):
        """Stubs in `stack` what a fit of `mesh` over `views` reads, optimises and reports, each view 10 dE over 4
        pixels; the tests stub its holes and output."""
        for name, value in dict(load_scene=SimpleNamespace(camera=SimpleNamespace(
                components={"camera": SimpleNamespace(background=0)})), start_mesh=mesh,
                load_views=(views, self.SIZE), pose_views=(views, self.SIZE),
                optimise=(mesh.points, mesh.rgb, [1.0], None), delta_e_total=(10.0, 4),
                seal_camera=None, closure_depths=[object() for _ in views],
                stretch_report={
                    "small": dict(stretch=0, area_growth=0, moved=0),
                    "rest": dict(stretch=0, area_growth=0, moved=0),
                    "worst": dict(stretch=[], area_growth=[], moved=[])}).items():
            stack.enter_context(mock.patch.object(appearance_simplify, name, return_value=value))
        stack.enter_context(mock.patch.object(appearance_simplify, "seal", stub_seal(mock.Mock())))
        stack.enter_context(mock.patch("r3d.reference_render.source_for", return_value=(None, None)))

    def test_main_checks_the_stored_fit_before_publishing(self):
        mesh = self.two_triangles()
        views = [object()]
        for fitted_holes in (self.START_HOLES, self.PIXELS):
            with self.subTest(fitted_holes=fitted_holes), tempfile.TemporaryDirectory() as directory:
                out = pathlib.Path(directory)
                staged = {}

                def write_mesh(directory, name, fitted):
                    path = directory / f"{name}.bundle"
                    path.touch()
                    staged[path] = fitted
                    return len(fitted.tris)

                with contextlib.ExitStack() as stack:
                    self.stub_fit(stack, mesh, views)
                    appearance_simplify.start_mesh.side_effect = lambda path: staged[path] if path.is_absolute() else mesh
                    holes = stack.enter_context(mock.patch.object(appearance_simplify, "hole_pixels",
                                                                 side_effect=[[self.START_HOLES], [fitted_holes]]))
                    stack.enter_context(mock.patch.object(appearance_simplify, "write_mesh", write_mesh))
                    args = [*FitArgumentTests.BASE[:-1], str(out), *FitArgumentTests.held(out), "--closure"]
                    before = set(out.iterdir())
                    if fitted_holes == self.PIXELS:
                        with self.assertRaisesRegex(ValueError, "closure"):
                            appearance_simplify.main(args)
                        self.assertEqual(set(out.iterdir()), before)
                    else:
                        self.assertEqual(appearance_simplify.main(args), 0)
                        self.assertTrue((out / next(iter(staged)).name).exists())
                    appearance_simplify.closure_depths.assert_called_once_with(None, views, self.SIZE)
                    self.assertEqual(holes.call_count, 2)
                    for call in holes.call_args_list:
                        self.assertIs(call.args[3], appearance_simplify.closure_depths.return_value)
                    self.assertIs(holes.call_args_list[0].args[0], mesh)
                    self.assertEqual(len(holes.call_args_list[1].args[0].tris), len(mesh.tris))


    def logged_fit(self, out, *extra):
        """The log lines of a stubbed fit into `out` with `extra` arguments, and its hole_pixels mock."""
        mesh = self.two_triangles()
        with contextlib.ExitStack() as stack:
            self.stub_fit(stack, mesh, [object(), object()])
            stack.enter_context(mock.patch.object(appearance_simplify, "write_mesh", return_value=len(mesh.tris)))
            holes = stack.enter_context(mock.patch.object(appearance_simplify, "hole_pixels", return_value=[0, 0]))
            logged = stack.enter_context(mock.patch.object(appearance_simplify, "log"))
            self.assertEqual(appearance_simplify.main([*FitArgumentTests.BASE[:-1], str(out), *extra]), 0)
        return [call.args[0] for call in logged.call_args_list], holes

    def test_a_fit_with_held_out_pictures_logs_their_de_and_gates_closure_only_when_asked(self):
        for closure in (False, True):
            with self.subTest(closure=closure), tempfile.TemporaryDirectory() as directory:
                out = pathlib.Path(directory)
                lines, holes = self.logged_fit(out, *FitArgumentTests.held(out), *(["--closure"] if closure else []))
                # One held-out set of two views, each (10.0 dE over 4 pixels): a mean of 2.5.
                self.assertIn("held-out dE76 (fit rasteriser): 2.500 over 2 views", lines)
                self.assertFalse([line for line in lines if "not measured" in line])
                self.assertEqual(holes.call_count, 2 if closure else 0)

@unittest.skipIf(np is None, "the r3d environment is not installed")
class FitArgumentTests(unittest.TestCase):
    BASE = ["--scene", "s.toml", "--start", "a.bundle", "--poses", "p.txt", "--reference", "r", "--out", "o"]
    HELD = ["--held-out-poses", "h.txt", "--held-out-reference", "h"]
    HELD_UNPICTURED = ["--held-out-poses", "g.txt", "--held-out-reference", "g"]

    @staticmethod
    def held(work):
        """HELD with its reference a folder in `work` holding a traced picture."""
        (work / "h").mkdir()
        (work / "h" / "0000.png").touch()
        return ["--held-out-poses", "h.txt", "--held-out-reference", str(work / "h")]

    def refused(self, *extra):
        error = io.StringIO()
        with contextlib.redirect_stderr(error), self.assertRaises(SystemExit):
            appearance_simplify.main([*self.BASE, *extra])
        return error.getvalue()

    def test_held_out_poses_and_references_must_pair(self):
        self.assertIn("--held-out-reference", self.refused("--held-out-poses", "h.txt"))
        self.assertIn("--held-out-reference", self.refused("--held-out-reference", "h"))

@unittest.skipIf(np is None, "the r3d environment is not installed")
class PrepareReferencesTests(unittest.TestCase):
    SOURCE = SimpleNamespace(p="positions", tri_v="triangles", names=["wall"], textures=[None], tri_m=[0])
    PROBES = SimpleNamespace(face=8, spacing=1.0)

    def prepare(self, settings, path=None):
        camera = SimpleNamespace(path=path, near_z=0.1)
        job = SimpleNamespace(settings=SimpleNamespace(double_sided=(), alpha_keep=None, fit=SimpleNamespace(probes=settings)))
        inputs = SimpleNamespace(scene=lambda: SimpleNamespace(region=None, camera=SimpleNamespace(components={"camera": camera})),
                                 probes=settings, job=lambda: job,
                                 sets=reference_set.fit_sets,
                                 samples=1, denoise=False)
        rendered = []
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory) / "work"
            with mock.patch("r3d.reference_render.render_sets", autospec=True,
                            side_effect=lambda _inputs, sets, store=None, progress=None: rendered.append(sets)), \
                 mock.patch("r3d.mesh_source.load_source", return_value=self.SOURCE), \
                 mock.patch("r3d.views.probes.select", lambda *a, **k: probes.ProbeViews([[1.0] * 6], [[2.0] * 6] * 2, {})), \
                 mock.patch("r3d.poses.sample_camera_rows", side_effect=AssertionError("fit sampled the path")):
                count = reference_set.prepare_references(inputs, work)
            written = sorted(p.name for p in work.iterdir())
        return count, written, [[(p.name, r.name) for p, r in sets] for sets in rendered]

    def test_without_a_path_only_the_probe_files_are_written_and_rendered_and_counted(self):
        count, written, rendered = self.prepare(self.PROBES)
        self.assertEqual(written, ["probes.json", "probes.txt", "probes_held_out.txt"])
        self.assertEqual(rendered, [[("probes.txt", "reference_probes"),
                                     ("probes_held_out.txt", "reference_probes_held_out")]])
        self.assertEqual(count, 1)

    def test_the_fit_references_do_not_sample_the_camera_path(self):
        self.assertEqual(self.prepare(self.PROBES, path=object()), self.prepare(self.PROBES))

    def test_the_probe_files_hold_the_faces_select_returns_at_its_face_lens(self):
        camera = SimpleNamespace(near_z=0.1)
        job = SimpleNamespace(settings=SimpleNamespace(double_sided=(), alpha_keep=None, fit=SimpleNamespace(probes=self.PROBES)))
        inputs = SimpleNamespace(scene=lambda: SimpleNamespace(region=None, camera=SimpleNamespace(components={"camera": camera})),
                                 probes=self.PROBES,
                                 job=lambda: job)
        views = probes.ProbeViews([[1.0] * 6], [[2.0] * 6] * 2, {"probes": 3}, probes.FACE_LENS / 2)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch("r3d.mesh_source.load_source", return_value=self.SOURCE), \
             mock.patch("r3d.views.probes.select", lambda *a, **k: views):
            work = pathlib.Path(directory)
            count = reference_set.probe_poses(inputs, work)
            for (poses, _), faces in ((reference_set.PROBE_TRAINING, views.training),
                                      (reference_set.PROBE_HELD_OUT, views.held_out)):
                self.assertEqual((work / poses).read_text(),
                                 reference_set.poses_text(self.PROBES.face, self.PROBES.face, views.face_lens,
                                                          camera.near_z, faces))
            self.assertEqual(json.loads((work / reference_set.PROBE_RECORD).read_text()), views.record)
        self.assertEqual(count, len(views.training))


    def test_an_alpha_masked_import_traces_probes_through_cut_texels_of_the_unmasked_source(self):
        from r3d.light import AlphaTest

        for keep_alpha in (None, 0.5):
            camera = SimpleNamespace(near_z=0.1)
            job = SimpleNamespace(settings=SimpleNamespace(double_sided=(), alpha_keep=keep_alpha, fit=SimpleNamespace(probes=self.PROBES)))
            inputs = SimpleNamespace(scene=lambda: SimpleNamespace(region=None, camera=SimpleNamespace(components={"camera": camera})),
                                     probes=self.PROBES,
                                     job=lambda: job)
            selected = {}

            def select(*args, **kwargs):
                selected.update(args=args, **kwargs)
                return probes.ProbeViews([], [], {})

            with self.subTest(keep_alpha=keep_alpha), tempfile.TemporaryDirectory() as directory, \
                 mock.patch("r3d.mesh_source.load_source", return_value=self.SOURCE), \
                 mock.patch("r3d.ray_query.RayQuery", lambda *a, **k: SimpleNamespace(args=a, **k)), \
                 mock.patch("r3d.views.probes.select", select):
                reference_set.probe_poses(inputs, pathlib.Path(directory))
                self.assertEqual(selected["args"][:2], ("positions", "triangles"), "the source was masked first")
                query = selected["query"]
                if keep_alpha is None:
                    self.assertIsNone(query, "an import without alpha_mask got a cut-out query")
                    continue
                self.assertEqual(query.args, ("positions", "triangles"))
                self.assertIsInstance(query.hit_filter, AlphaTest)
                self.assertEqual(query.hit_filter.keep_alpha, keep_alpha)


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class ProbeSourceTests(unittest.TestCase):
    def test_an_alpha_masked_obj_keeps_its_cut_card_for_the_probes_and_finds_its_cut_texture(self):
        from PIL import Image
        from r3d import ray_query

        self.addCleanup(setattr, ray_query, "VARIANT", ray_query.VARIANT)
        ray_query.VARIANT = "llvm_ad_rgb"
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            pixels = np.full((4, 4, 4), 255, dtype=np.uint8)
            pixels[..., 3] = 0
            Image.fromarray(pixels).save(root / "leaf.png")
            (root / "card.mtl").write_text("newmtl wall\nKd 1 1 1\nnewmtl leaf\nKd 1 1 1\nmap_Kd leaf.png\n")
            (root / "card.obj").write_text("".join(f"v {x} {y} {z}\n" for z in (0, 1) for x, y in
                                                   ((-1, -1), (1, -1), (1, 1), (-1, 1))) +
                                           "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n"
                                           "usemtl wall\nf 1/1 2/2 3/3 4/4\nusemtl leaf\nf 5/1 6/2 7/3 8/4\n")
            camera = SimpleNamespace(near_z=0.1)
            options = SimpleNamespace(face=8, spacing=1.0)
            settings = SimpleNamespace(source={"path": root / "card.obj"}, alpha_keep=0.5, double_sided=(),
                                       fit=SimpleNamespace(probes=options))
            inputs = SimpleNamespace(scene=lambda: SimpleNamespace(region=None, camera=SimpleNamespace(components={"camera": camera})),
                                     probes=options,
                                     job=lambda: SimpleNamespace(settings=settings))
            selected = {}

            def select(positions, tris, *args, **kwargs):
                selected.update(tris=tris, **kwargs)
                return probes.ProbeViews([], [], {})

            with mock.patch("r3d.views.probes.select", select):
                reference_set.probe_poses(inputs, root)
        self.assertEqual(len(selected["tris"]), 4, "the probes' source lost the masked card")
        np.testing.assert_array_equal(selected["query"].hit_filter.tested, [False, True])


if __name__ == "__main__":
    unittest.main()

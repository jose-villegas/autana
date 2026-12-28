"""Checks the appearance fit and what feeds it: its camera casts
reference_render.py's rays, a fitted mesh keeps the start's triangle budget
and its seams closed, the cost model grows with triangles and area, on a
small synthetic scene the image error falls. What draws on the GPU needs
CUDA, PyTorch and nvdiffrast and is skipped without them; the rest needs the
pinned r3d environment (tools/r3d/requirements.txt)."""

import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest import mock
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d.appearance_simplify import FitMesh, point_edges, projection, refine, start_mesh, write_mesh
    from r3d.cost_model import fit, predict, triangle_terms
    from r3d.lit_mesh import finest_triangles, read_lit_mesh, write_lit_mesh
    from r3d.procedural import wave_sheet
except ImportError:
    np = None

from tests.fit_stubs import stub_seal  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

GAP_COLOUR_MIN = 0.25

try:
    from tests import soup

except ImportError:
    soup = None

try:
    import torch
except ImportError:
    torch = None

try:
    import nvdiffrast.torch  # noqa: F401

    GPU = torch is not None and torch.cuda.is_available()
except ImportError:
    GPU = False


def cuda(array):
    """`array` as a float32 CUDA tensor."""
    return torch.as_tensor(array, dtype=torch.float32, device="cuda")


# (eyes, focal length in pixels) no move is seen from: eyes_and_focal() for a scene without poses.
FROM_AFAR = ([[0., 0., 1e9]], 1.)
# The held bar's colour may drift this far (0-255) toward the shadow drawn beside it.
HELD_SHADOW_DRIFT = 9
# A held face's start grey and the grey its own pixels show in the reference.
HELD_START_GREY, HELD_SEEN_GREY = .1, .8


def draw(renderer, points, colours, matrix):
    """What `renderer` draws of `points` in `colours` through `matrix`, as a NumPy image."""
    with torch.no_grad():
        return renderer(cuda(points), cuda(colours), cuda(matrix)).cpu().numpy()


def grid(count, z=0.0):
    """A count x count quad card over [-1, 1] in x and y at `z`, facing +z: its left half one colour, its right
    half another, the seam's vertices duplicated."""
    card = wave_sheet.sheet(count, size=2.0, z=z, pattern="stripes", cells=2, colours=((230, 200, 50), (40, 90, 200)))
    return card.positions, card.rgb, card.tris


def write_start(directory, count=4):
    positions, rgb, tris = grid(count)
    write_lit_mesh(directory, "card", positions, rgb, tris, np.zeros(len(tris), dtype=int), position_scale=64)
    return pathlib.Path(directory) / "card.bundle"


def write_flat_start(directory, count=4):
    """The grid card baked flat: left half one colour, right half another."""
    positions, _rgb, tris = grid(count)
    left = positions[tris].mean(axis=1)[:, 0] < 0
    face = np.where(left[:, None], [[200.0, 60.0, 40.0]], [[40.0, 90.0, 200.0]])
    write_lit_mesh(directory, "flat", positions, None, tris, np.zeros(len(tris), dtype=int), position_scale=64, face_rgb=face)
    return pathlib.Path(directory) / "flat.bundle"


def wall_and_bar(width):
    """A unit wall and a held bar `width` of its width in front of it: their points, triangles, and which are held."""
    from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES

    xy = QUAD_CORNERS * 2. - 1.
    wall = np.column_stack([xy, np.zeros(len(xy))])
    bar = wall * [width, .8, 1.] + [0., 0., .5]
    tris = np.vstack([QUAD_TRIANGLES, QUAD_TRIANGLES + len(wall)])
    return wall, bar, np.vstack([wall, bar]), tris, np.arange(len(tris)) >= len(QUAD_TRIANGLES)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class SeamHoldTests(unittest.TestCase):
    SNAP_HEIGHT = 0.75

    def test_optimise_defaults_to_the_shared_seam_margin(self):
        from inspect import signature
        from r3d import appearance_simplify as appearance

        self.assertEqual(signature(appearance.optimise).parameters["seam_margin"].default,
                         appearance.SEAM_MARGIN)

    def mesh(self):
        points = np.array([[0.5, 0.5, 0.1], [4, 0, 1], [0, 4, 1],
                           [0, 0, 0], [2, 0, 0], [0, 2, 0]], dtype=float)
        return FitMesh(points, np.ones_like(points), np.array([[0, 1, 2], [3, 4, 5]]),
                       np.zeros(2), 1, np.arange(len(points)))

    def two_planes(self):
        """Two stacked triangles 0.1 apart, each point within tolerance of the other plane."""
        plane = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0]], dtype=float)
        points = np.vstack([plane + [0, 0, 0.1], plane])
        return self.mesh()._replace(points=points), np.full(len(points), 0.25)

    def three_planes(self):
        """Three stacked triangles: the bottom one holds the middle one, so the top one, within tolerance of the
        middle, is refused its hold (its target has held corners)."""
        mesh = self.mesh()
        plane = mesh.points[3:]
        points = np.vstack([plane + [0, 0, 0.1], plane, plane + [0, 0, 0.25]])
        mesh = mesh._replace(points=points, tris=np.vstack([mesh.tris, [6, 7, 8]]), vertex_point=np.arange(len(points)))
        return mesh, np.repeat([0.5, 0, 0.25], 3)

    @staticmethod
    def held_after_moving(mesh, holds):
        """hold_seams over every point of `mesh` moved off its start: (start, moved, result)."""
        from r3d.appearance_simplify import hold_seams

        moved = mesh.points + [0.3, -0.2, 0.4]
        return mesh.points, moved, hold_seams(torch.tensor(moved), holds, torch.tensor(mesh.points)).numpy()

    def test_border_point_held_at_start_barycentrics(self):
        from r3d.appearance_simplify import seam_holds

        mesh = self.mesh()
        tolerance = np.zeros(len(mesh.points))
        tolerance[0] = 0.1
        holds = seam_holds(mesh, tolerance)
        np.testing.assert_array_equal(holds.points, [0])
        np.testing.assert_array_equal(holds.corners, [[3, 4, 5]])
        np.testing.assert_allclose(holds.barycentric, [[0.5, 0.25, 0.25]])

    def seam_snap(self, blocker=None):
        from r3d import appearance_simplify as appearance

        mesh = self.mesh()
        mesh.points[0, 2] = self.SNAP_HEIGHT
        points, triangles = mesh.points, mesh.tris
        if blocker is not None:
            points = np.vstack([points, blocker])
            triangles = np.vstack([triangles, np.arange(len(mesh.points), len(points))])
        source = SimpleNamespace(p=points, tri_v=triangles)
        with mock.patch.object(appearance, "hold_seams", wraps=appearance.hold_seams) as hold:
            fitted, _, _, _ = appearance.optimise(mesh, [], (1, 1), steps=0, batch=1, lr_position=0, lr_colour=0,
                                               laplacian=0, device="cpu", report=0, source=source)
        return fitted[0], mesh.points[0], hold.call_args.args[1]

    @unittest.skipIf(torch is None, "needs PyTorch")
    @needs_llvm
    def test_seam_snap_refused_when_an_edge_sweeps_across_source(self):
        blocker = [[1.3, 0.3, 0.53], [1.5, 0.3, 0.53], [1.4, 0.5, 0.53]]
        fitted, start, holds = self.seam_snap(blocker)
        np.testing.assert_allclose(fitted, start, err_msg="the obstructed seam point snapped")
        self.assertNotIn(0, holds.pinned)
        self.assertEqual(holds.refused, 1)

    @unittest.skipIf(torch is None, "needs PyTorch")
    @needs_llvm
    def test_seam_snap_accepted_when_the_edge_sweep_is_clear(self):
        fitted, start, _ = self.seam_snap()
        np.testing.assert_allclose(fitted, [*start[:2], 0])

    @unittest.skipIf(torch is None, "needs PyTorch")
    @needs_llvm
    def test_seam_snap_accepted_when_the_edge_sweep_grazes_an_endpoint(self):
        gap = 0.015
        for height in (self.SNAP_HEIGHT - gap, gap):
            with self.subTest(height=height):
                blocker = [[0.48, 0.48, height], [0.52, 0.48, height], [0.5, 0.54, height]]
                fitted, start, holds = self.seam_snap(blocker)
                np.testing.assert_allclose(fitted, [*start[:2], 0])
                self.assertEqual(holds.refused, 0)

    @unittest.skipIf(torch is None, "needs PyTorch")
    @needs_llvm
    def test_a_free_border_point_keeps_its_fitted_position_past_a_source_crossing(self):
        from r3d import appearance_simplify as appearance

        mesh = self.mesh()._replace(tris=np.array([[0, 1, 2]]), double=np.zeros(1))
        mesh.points[0, 2] = self.SNAP_HEIGHT
        blocker = np.array([[1.3, 0.3, 0.53], [1.5, 0.3, 0.53], [1.4, 0.5, 0.53]])
        source = SimpleNamespace(p=np.vstack([mesh.points, blocker]),
                                 tri_v=np.vstack([mesh.tris, np.arange(len(mesh.points), len(mesh.points) + 3)]))
        clear = SimpleNamespace(p=mesh.points, tri_v=mesh.tris)
        views = [(np.eye(4), np.full((1, 1, 3), 0.25, dtype=np.float32))]
        render = mock.Mock(side_effect=lambda points, colours, *args: points[:1, 2:3].expand(1, 3)[None])
        options = dict(steps=1, batch=1, lr_position=0.15, lr_colour=0, laplacian=0, device="cpu", report=0)

        with mock.patch.object(appearance, "Renderer", return_value=render):
            free, _, _, _ = appearance.optimise(mesh, views, (1, 1), source=clear, **options)
            crossing, _, _, _ = appearance.optimise(mesh, views, (1, 1), source=source, **options)

        self.assertLess(free[0, 2], blocker[0, 2])
        np.testing.assert_array_equal(crossing, free)

    def test_triangle_radius_filters_distant_candidates_without_changing_holds(self):
        from r3d import appearance_simplify as appearance

        mesh = self.mesh()
        tolerance = np.zeros(len(mesh.points))
        tolerance[0] = 0.1
        expected = appearance.seam_holds(mesh, tolerance)
        distant = mesh.points[3:] + [10, 0, 0]
        large = np.array([[-200, -200, 100], [200, -200, 100], [0, 200, 100]])
        points = np.vstack([mesh.points, distant, large])
        mesh = mesh._replace(points=points, tris=np.vstack([mesh.tris, [6, 7, 8], [9, 10, 11]]),
                             vertex_point=np.arange(len(points)))
        tolerance = np.r_[tolerance, np.zeros(len(distant) + len(large))]
        with mock.patch.object(appearance, "closest_point_on_triangles",
                               wraps=appearance.closest_point_on_triangles) as closest:
            actual = appearance.seam_holds(mesh, tolerance)
        np.testing.assert_array_equal(closest.call_args_list[0].args[1], mesh.points[[3, 9]])
        for first, second in zip(expected, actual):
            np.testing.assert_array_equal(first, second)

    def test_outside_tolerance_and_same_part_are_not_held(self):
        from r3d.appearance_simplify import seam_holds

        mesh = self.mesh()
        connected = mesh._replace(tris=np.vstack([mesh.tris, [1, 2, 3]]))
        for candidate, tolerance in ((mesh, 0.05), (connected, 0.25)):
            with self.subTest(connected=candidate is connected):
                holds = seam_holds(candidate, np.full(len(mesh.points), tolerance))
                self.assertEqual(holds.points.shape, (0,))
                self.assertEqual(holds.corners.shape, (0, 3))
                self.assertEqual(holds.barycentric.shape, (0, 3))

    def test_greedy_holds_have_no_chains(self):
        from r3d.appearance_simplify import seam_holds

        mesh, tolerance = self.two_planes()
        holds = seam_holds(mesh, tolerance)
        np.testing.assert_array_equal(holds.points, [0, 1, 2])
        self.assertFalse(set(holds.points) & set(holds.corners.ravel()))
        # The lower plane's points are within tolerance of the upper one but are its targets: pinned, not free.
        np.testing.assert_array_equal(holds.pinned, [3, 4, 5])
        repeated = seam_holds(mesh, tolerance)
        for first, second in zip(holds, repeated):
            np.testing.assert_array_equal(first, second)
        tolerance = tolerance.copy()
        tolerance[3:] *= 2
        reverse = seam_holds(mesh, tolerance)
        np.testing.assert_array_equal(reverse.points, [3, 4, 5])

    def test_target_with_a_held_corner_is_skipped(self):
        from r3d.appearance_simplify import seam_holds

        holds = seam_holds(*self.three_planes())
        np.testing.assert_array_equal(holds.points, [0, 1, 2])
        self.assertFalse(set(holds.points) & set(holds.corners.ravel()))
        np.testing.assert_array_equal(holds.pinned, [6, 7, 8])
        self.assertEqual(holds.line(), "seam holds: 6 border points within tolerance, 3 held, 3 pinned, "
                                      "0 refused by source")

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_a_point_exclusivity_refuses_a_hold_stays_at_its_start(self):
        from r3d.appearance_simplify import seam_holds

        # Every point moves; the top plane's, refused their hold, must not.
        mesh, tolerance = self.three_planes()
        holds = seam_holds(mesh, tolerance)
        start, moved, result = self.held_after_moving(mesh, holds)
        np.testing.assert_array_equal(result[holds.pinned], start[holds.pinned])
        free = sorted(set(range(len(start))) - set(holds.points) - set(holds.pinned))
        np.testing.assert_array_equal(result[free], moved[free])

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_a_held_point_lies_on_its_pinned_target_where_it_starts(self):
        from r3d.appearance_simplify import seam_holds

        # The upper plane is held to the lower, whose points are pinned as its targets. With every point moved,
        # the held ones must land on the target at its start: pinning comes before holding.
        mesh, tolerance = self.two_planes()
        holds = seam_holds(mesh, tolerance)
        self.assertTrue(set(holds.corners.ravel()) <= set(holds.pinned))
        start, _, result = self.held_after_moving(mesh, holds)
        np.testing.assert_allclose(result[holds.points],
                                   (start[holds.corners] * holds.barycentric[..., None]).sum(axis=1))

    def test_welded_interior_point_is_not_a_border(self):
        from r3d.appearance_simplify import seam_holds

        mesh = self.mesh()
        points = np.vstack([mesh.points[0], [[-1, -1, 0.1], [2, -1, 0.1],
                                           [2, 2, 0.1], [-1, 2, 0.1]], mesh.points[3:]])
        tris = np.array([[0, 1, 2], [8, 2, 3], [0, 3, 4], [8, 4, 1], [5, 6, 7]])
        mesh = mesh._replace(points=points, tris=tris, vertex_point=np.r_[np.arange(len(points)), 0])
        tolerance = np.zeros(len(points))
        tolerance[0] = 0.25
        holds = seam_holds(mesh, tolerance)
        self.assertEqual(len(holds.points), 0)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_hold_seams_is_exact_out_of_place_and_differentiable(self):
        from r3d.appearance_simplify import hold_seams, seam_holds

        mesh = self.mesh()
        holds = seam_holds(mesh, np.array([0.25, 0, 0, 0, 0, 0]))
        points = torch.tensor(mesh.points, requires_grad=True)
        result = hold_seams(points, holds, points.detach().clone())
        np.testing.assert_array_equal(result.detach()[0], [0.5, 0.5, 0])
        np.testing.assert_array_equal(points.detach(), mesh.points)
        result[0].sum().backward()
        np.testing.assert_array_equal(points.grad[:3], np.zeros((3, 3)))
        np.testing.assert_array_equal(points.grad[3:], np.repeat(holds.barycentric.T, 3, axis=1))


@unittest.skipIf(np is None, "the r3d environment is not installed")
class StretchTests(unittest.TestCase):
    def test_small_part_stretch_is_reported_separately(self):
        from r3d.appearance_simplify import STRETCH_RATIO, stretch_report

        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.],
                           [10., 0., 0.], [20., 0., 0.], [10., 10., 0.]])
        tris = np.array([[0, 1, 2], [3, 4, 5]])
        mesh = FitMesh(points, np.ones_like(points), tris, np.zeros(len(tris)), 1, np.arange(len(points)))
        for ratio, expected in ((STRETCH_RATIO - 0.5, 0.0), (STRETCH_RATIO, 0.0), (STRETCH_RATIO + 1, 100.0)):
            with self.subTest(ratio=ratio):
                fitted = points * ratio
                fitted[3:] = points[3:]
                report = stretch_report(mesh, mesh._replace(points=fitted))
                self.assertEqual(len(report["parts"]), 2)
                self.assertEqual(report["parts"][0]["stretch"], expected)
                self.assertEqual(report["parts"][1]["stretch"], 0)
                self.assertEqual(report["small"]["triangles"], 1)
                self.assertEqual(report["small"]["stretch"], expected)
                self.assertEqual(report["rest"]["stretch"], 0)
                self.assertEqual(report["worst"]["stretch"][0]["part"], report["parts"][0]["part"])
                self.assertAlmostEqual(report["parts"][0]["mean_start_edge"], (2 + np.sqrt(2)) / 3)

    def test_collapsed_start_triangle_counts_as_stretched(self):
        from r3d.appearance_simplify import stretch_report, triangle_stretch

        points = np.zeros((2, 3))
        tris = np.array([[0, 0, 1]])
        mesh = FitMesh(points, np.ones_like(points), tris, np.zeros(len(tris)), 1, np.arange(len(points)))
        fitted = points.copy()
        fitted[1, 0] = 1
        fitted_mesh = mesh._replace(points=fitted)
        self.assertTrue(np.isinf(triangle_stretch(points, fitted, mesh)[0]))
        report = stretch_report(mesh, fitted_mesh)
        self.assertEqual(report["parts"][0]["stretch"], 100.0)
        self.assertEqual(report["rest"], dict(triangles=1, stretch=100.0, area_growth=0.0, moved=100.0))

    def test_area_growth_detects_opening_without_long_edge_stretch(self):
        from r3d.appearance_simplify import AREA_GROWTH_RATIO, STRETCH_RATIO, stretch_report, triangle_area_growth, triangle_stretch

        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1 / (AREA_GROWTH_RATIO * STRETCH_RATIO), 0.]])
        tris = np.array([[2, 0, 1]])
        mesh = FitMesh(points, np.ones_like(points), tris, np.zeros(len(tris)), 1, np.array([1, 2, 0]))
        for ratio, expected in ((AREA_GROWTH_RATIO * 0.99, 0.0), (AREA_GROWTH_RATIO, 0.0),
                                (AREA_GROWTH_RATIO * 1.01, 100.0)):
            with self.subTest(ratio=ratio):
                fitted = points.copy()
                fitted[2, 1] *= ratio
                self.assertAlmostEqual(triangle_area_growth(points, fitted, mesh)[0], ratio)
                self.assertLess(triangle_stretch(points, fitted, mesh)[0], STRETCH_RATIO)
                report = stretch_report(mesh, mesh._replace(points=fitted))
                self.assertEqual(report["rest"]["area_growth"], expected)
                self.assertEqual(report["parts"][0]["area_growth"], expected)
                self.assertEqual(report["worst"]["area_growth"][0]["area_growth"], expected)
                self.assertEqual(report["rest"]["stretch"], 0.0)

    def test_translation_counts_corner_moves_in_mean_start_edges(self):
        from r3d.appearance_simplify import MOVED_EDGES, stretch_report, triangle_edges, triangle_moved

        points = np.array([[0., 0., 0.], [0.003, 0., 0.], [0., 0.004, 0.]])
        tris = np.array([[0, 1, 2]])
        mesh = FitMesh(points, np.ones_like(points), tris, np.zeros(len(tris)), 1, np.arange(len(points)))
        mean_edge = triangle_edges(points, tris, mesh.vertex_point).mean()
        for ratio, expected in ((MOVED_EDGES * 0.99, 0.0), (MOVED_EDGES, 0.0), (MOVED_EDGES * 1.01, 100.0)):
            with self.subTest(ratio=ratio):
                fitted = points + [0., 0., ratio * mean_edge]
                self.assertAlmostEqual(triangle_moved(points, fitted, mesh)[0], ratio)
                report = stretch_report(mesh, mesh._replace(points=fitted))
                self.assertEqual(report["rest"], dict(triangles=1, stretch=0.0, area_growth=0.0, moved=expected))
                self.assertEqual(report["parts"][0]["moved"], expected)
                self.assertEqual(report["worst"]["moved"][0]["moved"], expected)

    def test_zero_area_start_triangle_that_opens_counts_as_grown(self):
        from r3d.appearance_simplify import stretch_report, triangle_area_growth, triangle_moved

        points = np.zeros((3, 3))
        tris = np.array([[0, 1, 2]])
        mesh = FitMesh(points, np.ones_like(points), tris, np.zeros(len(tris)), 1, np.arange(len(points)))
        fitted = np.eye(3)
        self.assertTrue(np.isinf(triangle_area_growth(points, fitted, mesh)[0]))
        self.assertTrue(np.isinf(triangle_moved(points, fitted, mesh)[0]))
        report = stretch_report(mesh, mesh._replace(points=fitted))
        self.assertEqual(report["rest"]["area_growth"], 100.0)
        unchanged = stretch_report(mesh, mesh)
        self.assertEqual(unchanged["rest"], dict(triangles=1, stretch=0.0, area_growth=0.0, moved=0.0))


@unittest.skipIf(torch is None, "needs PyTorch")
class GatherTests(unittest.TestCase):
    def test_fixed_point_backward_matches_float_and_repeats(self):
        from r3d.appearance_gather import gather
        from r3d.appearance_simplify import deterministic_fit

        for device in (["cpu", "cuda"] if GPU else ["cpu"]):
            for seed in (1, 7, 19):
                with self.subTest(device=device, seed=seed), deterministic_fit():
                    generator = torch.Generator(device=device).manual_seed(seed)
                    index = torch.randint(8, (4096, 3), device=device, generator=generator)
                    incoming = torch.randn((*index.shape, 4), device=device, generator=generator)
                    source = torch.randn((8, 4), device=device, generator=generator, requires_grad=True)
                    expected = torch.autograd.grad(source[index], source, incoming)[0]
                    gradients = [torch.autograd.grad(gather(source, index), source, incoming)[0] for _ in range(5)]
                    torch.testing.assert_close(gradients[0], expected, atol=1e-4, rtol=1e-4)
                    for actual in gradients[1:]:
                        self.assertTrue(torch.equal(actual, gradients[0]))
                    zero = torch.autograd.grad(gather(source, index), source, torch.zeros_like(incoming))[0]
                    self.assertEqual(torch.count_nonzero(zero).item(), 0)
                    empty = torch.autograd.grad(gather(source, index[:0]), source, incoming[:0])[0]
                    self.assertEqual(torch.count_nonzero(empty).item(), 0)

    def test_nonfinite_gradient_propagates_and_restores_deterministic_mode(self):
        from r3d.appearance_gather import gather
        from r3d.appearance_simplify import deterministic_fit

        for value in (float("inf"), float("nan")):
            with self.subTest(value=value), deterministic_fit():
                source = torch.ones((1, 1), requires_grad=True)
                gather(source, torch.tensor([0])).backward(torch.tensor([[value]]))
                self.assertTrue(torch.isnan(source.grad).all())
                self.assertTrue(torch.are_deterministic_algorithms_enabled())


    def test_deterministic_scope_restores_memory_fill_on_exception(self):
        from r3d.appearance_simplify import deterministic_fit

        previous = torch.utils.deterministic.fill_uninitialized_memory
        try:
            for enabled in (True, False):
                torch.utils.deterministic.fill_uninitialized_memory = enabled
                with self.assertRaisesRegex(ValueError, "scope"):
                    with deterministic_fit():
                        self.assertFalse(torch.utils.deterministic.fill_uninitialized_memory)
                        raise ValueError("scope")
                self.assertEqual(torch.utils.deterministic.fill_uninitialized_memory, enabled)
        finally:
            torch.utils.deterministic.fill_uninitialized_memory = previous


@unittest.skipIf(np is None, "the r3d environment is not installed")
class AppearanceMeshTests(unittest.TestCase):
    def test_copy_cuts_carry_the_curves_beside_every_level(self):
        from r3d import mesh_asset, mesh_bundle
        from r3d.curves import curve_format
        from r3d.curves.curve_asset import write_curves
        from r3d.curves.curve_fit import Curve
        from r3d.fit.copies import placed_copy_cuts, placed_curves

        cut_count = 3
        knots = np.array([[2.0, 0, 0], [2.0, 0, 1]])
        curve = Curve(knots, np.full(len(knots), 0.1), np.full(knots.shape, 0.5))
        entries, rows = copy_level_bundle(cut_count)
        mesh_blob = next(blob for name, _kind, blob in entries if name == COPY_NAME)
        scale = mesh_asset.BLOB_HEADER.unpack_from(mesh_blob)[mesh_asset.POSITION_SCALE_INDEX]
        entries.append((COPY_NAME + curve_format.NAME_SUFFIX, curve_format.TYPE, write_curves([curve], scale)))
        tube = len(placed_curves([curve], False).tris)
        with tempfile.TemporaryDirectory() as folder:
            bundle = pathlib.Path(folder) / "copy.bundle"
            bundle.write_bytes(mesh_bundle.encode(entries, rows))
            copies = placed_copy_cuts(bundle, False)
            bundle.write_bytes(mesh_bundle.encode(entries, []))
            alone = placed_copy_cuts(bundle, False)
        copy_tris = len(grid_mesh(1, 1.0)[1])
        self.assertEqual(len(copies.cuts), cut_count)
        for cut in (copies.fine, *copies.cuts):
            self.assertEqual(len(cut.mesh.tris), copy_tris + tube, "every cut draws its copy level and the curves")
            self.assertEqual(len(cut.front), len(cut.mesh.rgb) - len(alone.fine.mesh.rgb))
        self.assertEqual(len(alone.fine.mesh.tris), tube)
        self.assertEqual(alone.cuts, (alone.fine,))
        self.assertIsNone(alone.rgb)

    def test_copy_cuts_keep_the_middle_level_when_group_errors_tie(self):
        from r3d import lod_asset
        from r3d.lit_mesh import object_cuts
        from r3d.mesh_asset import LOD_ENCLOSE_MARGIN, LOD_NONE

        outer, inner = 0, 1
        radius, error = 4, 2
        groups = [(0, 0, 0, radius + LOD_ENCLOSE_MARGIN, error, 0),
                  (0, 0, 0, radius, error, 0)]
        lod = [(LOD_NONE, inner), (inner, outer), (outer, LOD_NONE)]
        lod, groups = lod_asset.decode(lod_asset.encode(lod, groups))
        mesh = SimpleNamespace(lod=lod, groups=groups, position_scale=1)

        np.testing.assert_array_equal(object_cuts(mesh), np.eye(len(lod), dtype=bool))

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_copy_colours_fit_the_reference(self):
        from r3d import appearance_simplify as appearance
        from r3d.fit.copies import CopyCut, NO_BACK_ROW, PlacedCopies

        points, rgb, tris = grid(1)
        rest = FitMesh(points, rgb / 255, tris, np.ones(len(tris)), 64, np.arange(len(points)))
        copy = rest._replace(points=rest.points + [0, 0, 1], rgb=np.full_like(rest.rgb, 0.7))
        placed = np.zeros(len(copy.rgb), dtype=int)
        cut = CopyCut(copy, placed, np.full_like(placed, NO_BACK_ROW))
        copies = PlacedCopies(cut, (cut,), copy.rgb[:1])
        target = np.full((1, len(copy.rgb), 3), 0.3, dtype=np.float32)
        render = mock.Mock(side_effect=lambda points, colours, *args: colours[len(rest.rgb):][None])
        with mock.patch.object(appearance, "Renderer", return_value=render):
            _, _, history, trained = appearance.optimise(
                rest, [(np.eye(4), target)], (len(copy.rgb), 1), steps=60, batch=1, lr_position=0,
                lr_colour=0.05, laplacian=0, report=0, device="cpu", seam_margin=0,
                copies=copies)
        before = history[0]
        result = torch.as_tensor(trained[placed][None], dtype=torch.float32)
        after = float(appearance.delta_e76(result, torch.from_numpy(target)).mean())
        print(f"copy colour training, mean dE76: {before:.4f} -> {after:.4f}")
        self.assertLess(after, before / 10)
        self.assertEqual(trained.shape, copies.rgb.shape)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_fit_rejects_nonfinite_loss_without_reporting(self):
        from r3d import appearance_simplify as appearance

        points, rgb, tris = grid(1)
        mesh = FitMesh(points, rgb / 255, tris, np.ones(len(tris)), 64, np.arange(len(points)))
        target = np.full((1, 1, 3), np.nan, dtype=np.float32)
        render = mock.Mock(side_effect=lambda points, colours, *args: colours.mean(0).reshape(1, 1, 3))
        with mock.patch.object(appearance, "Renderer", return_value=render):
            with self.assertRaisesRegex(ValueError, "finite"):
                appearance.optimise(mesh, [(np.eye(4), target)], (1, 1), steps=2, batch=1,
                                    lr_position=0, lr_colour=0, laplacian=0, report=0, device="cpu", seam_margin=0)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_normal_loss_without_angles_handles_empty_masks(self):
        from r3d import appearance_simplify as appearance

        for covered in (False, True):
            with self.subTest(covered=covered):
                normal = torch.tensor([[[1.0, 0, 0], [0, 1.0, 0]]], requires_grad=True)
                reference = torch.tensor([[[0.0, 1.0, 0], [0, 0, 1.0]]])
                both = torch.tensor([[covered, False]])
                with mock.patch.object(appearance, "normal_pairs", return_value=(normal, reference, both)):
                    distance, angles = appearance.normal_l1(None, None, None, None, angles=False)
                    self.assertIsNone(angles)
                    self.assertEqual(distance.item(), 2.0 if covered else 0.0)
                    distance.backward()
                    self.assertTrue(torch.isfinite(normal.grad).all())
                    if not covered:
                        self.assertEqual(torch.count_nonzero(normal.grad).item(), 0)

    def test_surface_recipe_keys_are_required_and_validated(self):
        from r3d.import_settings import SettingsError, load_fit

        recipe = dict(poses=dict(samples=1, denoise=False), score=dict(size=[2, 2], every_ms=2),
                      optimise=dict(steps=1, batch=1, laplacian=1, normal_weight=0,
                                    surface_weight=10.0, surface_margin=0.25))
        for key in ("surface_weight", "surface_margin"):
            for value in (None, -1, float("nan"), float("inf"), "bad", True):
                with self.subTest(key=key, value=value):
                    options = {group: dict(table) for group, table in recipe.items()}
                    if value is None:
                        del options["optimise"][key]
                    else:
                        options["optimise"][key] = value
                    with self.assertRaises(SettingsError):
                        load_fit(options, SimpleNamespace(triangles=1), "fit")
        fit = load_fit(recipe, SimpleNamespace(triangles=1), "fit")
        self.assertEqual((fit.surface_weight, fit.surface_margin), (10.0, 0.25))

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_surface_optimise_pulls_to_plane_refreshes_and_repeats(self):
        from scipy.spatial import cKDTree
        from r3d import appearance_simplify as appearance

        points, rgb, tris = grid(1)
        mesh = FitMesh(points + [0, 0, 1], rgb / 255, tris, np.ones(len(tris)), 64, np.arange(len(points)))
        source = SimpleNamespace(p=points, tri_v=tris)
        views = [(np.eye(4), np.zeros((1, 1, 3), dtype=np.float32))]
        options = dict(steps=appearance.SURFACE_QUERY_EVERY + 1, batch=1, lr_position=0.01,
                       lr_colour=0, laplacian=0, report=0, device="cpu", source=source,
                       surface_weight=10, surface_margin=0.25, seam_margin=0)
        render = mock.Mock(side_effect=lambda points, colours, *args: colours.mean(0).reshape(1, 1, 3))
        queries = []

        def tree(reference):
            query = mock.Mock(wraps=cKDTree(reference).query)
            queries.append(query)
            return SimpleNamespace(query=query)

        with mock.patch.object(appearance, "Renderer", return_value=render), \
                mock.patch.object(appearance, "SURFACE_REFERENCE_SAMPLES", appearance.SURFACE_SAMPLES_PER_TRIANGLE ** 4), \
                mock.patch("scipy.spatial.cKDTree", side_effect=tree):
            for seed in (1, 7, 19):
                first = appearance.optimise(mesh, views, (1, 1), seed=seed, **options)
                second = appearance.optimise(mesh, views, (1, 1), seed=seed, **options)
                for actual, expected in zip(first, second):
                    self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())
                self.assertLess(first[0][np.unique(tris), 2].mean(), mesh.points[:, 2].mean())
        for query in queries:
            self.assertEqual(query.call_count, 2)
            self.assertEqual(query.call_args.args[0].shape, (len(tris) * appearance.SURFACE_SAMPLES_PER_TRIANGLE, 3))

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_no_vertex_leaves_its_start_by_more_than_the_move_reach_of_its_shortest_edge(self):
        from r3d import appearance_simplify as appearance

        points, rgb, tris = grid(1)
        # Short edges along x, long along y: a pull along y slides each corner along its long edge, and its
        # shortest edge, not its mean one, sets how far.
        points = points * [0.1, 1.0, 1.0]
        mesh = FitMesh(points, rgb / 255, tris, np.ones(len(tris)), 64, np.arange(len(points)))
        views = [(np.eye(4), np.zeros((1, 1, 3), dtype=np.float32))]
        options = dict(steps=200, batch=1, lr_position=0.05, lr_colour=0, laplacian=0, report=0, device="cpu",
                       seam_margin=0)
        # A steady pull along y: nothing in the loss stops the points.
        render = mock.Mock(side_effect=lambda points, colours, *args: (colours.mean(0) + points[:, 1].mean()).reshape(1, 1, 3))
        start = torch.as_tensor(points, dtype=torch.float32)
        scale = appearance.shortest_edge(start, torch.as_tensor(point_edges(tris, mesh.vertex_point))).numpy()[:, 0]
        reach = 0.1
        with mock.patch.object(appearance, "Renderer", return_value=render):
            with mock.patch.object(appearance, "MOVE_REACH", np.inf):
                free = np.linalg.norm(appearance.optimise(mesh, views, (1, 1), **options)[0] - points, axis=1)
            with mock.patch.object(appearance, "MOVE_REACH", reach):
                held = np.linalg.norm(appearance.optimise(mesh, views, (1, 1), **options)[0] - points, axis=1)
        self.assertGreater(free.min(), 2 * reach * scale.max())
        np.testing.assert_array_less(held, reach * scale * (1 + 1e-4))
        self.assertGreater(held.min(), 0.9 * reach * scale.min())

    def strip(self):
        """A strip 40 units long and 4 high along a wall, two triangles a quarter, and an eye 5 before its middle."""
        x = np.repeat(np.linspace(-20., 20., 5), 2)
        points = np.stack([x, np.tile([0., 4.], 5), np.zeros(10)], axis=1)
        tris = np.array([row for i in range(0, 8, 2) for row in ((i, i + 2, i + 1), (i + 1, i + 2, i + 3))])
        return FitMesh(points, np.full((10, 3), .5), tris, np.ones(len(tris)), 64, np.arange(10)), [[3., 2., 5.]], 300.

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_a_long_strip_along_a_wall_moves_no_farther_than_is_seen(self):
        from r3d import appearance_simplify as appearance
        from r3d.fit import reach

        mesh, eyes, focal = self.strip()
        views = [(np.eye(4), np.zeros((1, 1, 3), dtype=np.float32))]
        options = dict(steps=200, batch=1, lr_position=0.05, lr_colour=0, laplacian=0, report=0, device="cpu",
                       seam_margin=0)
        # A steady pull off the wall: nothing in the loss stops the points.
        render = mock.Mock(side_effect=lambda points, colours, *args: (colours.mean(0) + points[:, 2].mean()).reshape(1, 1, 3))
        limit = reach.points(mesh.points, mesh.tris, eyes, focal)
        with mock.patch.object(appearance, "Renderer", return_value=render):
            free = appearance.optimise(mesh, views, (1, 1), **options)[0]
            held = appearance.optimise(mesh, views, (1, 1), reach=limit, **options)[0]
        self.assertGreater(np.abs(free[:, 2]).max(), 1)
        seen = reach.MOVE_PIXELS * 5 / focal
        # Points 4 to 6 are the triangle the eye faces; its corners stand farther from the eye than its middle does.
        self.assertLess(np.abs(held[4:7, 2]).max(), seen * (1 + 1e-4))
        self.assertGreater(np.abs(held[:, 2]).max(), seen)
        reach.check(mesh, mesh._replace(points=held), eyes, focal)
        with self.assertRaisesRegex(ValueError, "triangles past it"):
            reach.check(mesh, mesh._replace(points=free), eyes, focal)

    def test_a_point_off_the_start_by_less_than_an_edge_is_still_refused(self):
        from r3d.fit import reach

        mesh, eyes, focal = self.strip()
        for pixels, refused in ((1.5, False), (8, True)):
            moved = mesh.points.copy()
            moved[4:6, 2] += pixels * 5 / focal + 0.05
            with self.subTest(pixels=pixels):
                if refused:
                    self.assertRaises(ValueError, reach.check, mesh, mesh._replace(points=moved), eyes, focal)
                else:
                    reach.check(mesh, mesh._replace(points=moved), eyes, focal)

    def test_what_a_held_point_follows_moves_only_what_its_snap_left(self):
        from r3d.appearance_simplify import SeamHolds
        from r3d.fit import reach

        points = np.array([[0., 0, 0], [1, 0, 0], [0, 1, 0], [.25, .25, .5]])
        holds = SeamHolds(np.array([3]), np.array([[0, 1, 2]]), np.array([[.5, .25, .25]]), np.array([], dtype=int))
        np.testing.assert_allclose(reach.with_seams(np.array([5., .1, 5, .75]), points, holds), [.25, .1, .25, .75])
        np.testing.assert_allclose(reach.with_seams(np.array([5., 5, 5, .4]), points, holds), [0, 0, 0, .4])

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_local_scale_holds_tiny_edges_against_image_pull(self):
        from r3d import appearance_simplify as appearance

        tiny_size = 0.05
        large_ratio = 40
        target_spread = 8
        max_stretch = 2
        tiny = tiny_size * np.array([[-1, 0, 0], [1, 0, 0], [0, 1, 0]])
        points = np.concatenate([tiny, tiny * large_ratio + [large_ratio * tiny_size, 0, 0]])
        tris = np.arange(len(points)).reshape(-1, 3)
        mesh = FitMesh(points, np.full_like(points, 0.5), tris, np.ones(len(tris)), 64, np.arange(len(points)))
        target = (0.5 + target_spread * tiny).astype(np.float32)[None]
        views = [(np.eye(4), target)]
        render = mock.Mock(side_effect=lambda points, colours, *args: (0.5 + points[:len(tiny)])[None])
        edges = point_edges(tris[:1], mesh.vertex_point)
        lengths = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
        with mock.patch.object(appearance, "Renderer", return_value=render):
            for seed in (1, 7, 19):
                with self.subTest(seed=seed):
                    fitted, _, history, _ = appearance.optimise(
                        mesh, views, (len(tiny), 1), steps=60, batch=1, lr_position=0.001,
                        lr_colour=0, laplacian=40, report=0, device="cpu", seed=seed, seam_margin=0)
                    final = np.linalg.norm(fitted[edges[:, 0]] - fitted[edges[:, 1]], axis=1)
                    self.assertLess(history[-1], history[0])
                    np.testing.assert_array_less(final, max_stretch * lengths)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_position_step_uses_capped_local_start_scale(self):
        from r3d import appearance_simplify as appearance

        large_size = 1.0
        separation = 2 * large_size
        triangle = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 1.0, 0]])
        tiny_count = len(triangle)
        lr_position = 0.001
        # The image term pulls only z, so Adam's first step is its per-component bound.
        render = mock.Mock(side_effect=lambda points, colours, *args: (0.5 + points[:, 2:3]).expand(-1, 3)[None])
        for tiny_size in (0.01, 0.1):
            with self.subTest(tiny_size=tiny_size):
                points = np.concatenate([tiny_size * triangle, large_size * triangle + [separation, 0, 0]])
                tris = np.arange(len(points)).reshape(-1, 3)
                mesh = FitMesh(points, np.full_like(points, 0.5), tris, np.ones(len(tris)), 64, np.arange(len(points)))
                views = [(np.eye(4), np.full((1, len(points), 3), 0.75, dtype=np.float32))]
                start = torch.as_tensor(points, dtype=torch.float32)
                scale = appearance.vertex_scale(start, torch.as_tensor(point_edges(tris, mesh.vertex_point))).numpy()
                step_scale = scale[:, 0] / scale.max()
                diagonal = np.linalg.norm(points.max(axis=0) - points.min(axis=0))
                bound = lr_position * diagonal * step_scale
                tolerance = np.finfo(np.float32).eps * diagonal
                np.testing.assert_allclose(step_scale[tiny_count:], 1)
                with mock.patch.object(appearance, "Renderer", return_value=render):
                    fitted, _, _, _ = appearance.optimise(
                        mesh, views, (len(points), 1), steps=1, batch=1, lr_position=lr_position,
                        lr_colour=0, laplacian=0, report=0, device="cpu", seam_margin=0)
                displacement = np.linalg.norm(fitted - points, axis=1)
                np.testing.assert_array_less(displacement, bound + tolerance)
                np.testing.assert_array_less(displacement[:tiny_count], bound[tiny_count:])
                self.assertTrue(np.all(displacement > 0))
                np.testing.assert_allclose(displacement[tiny_count:], bound[tiny_count:], atol=tolerance)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_surface_envelope_and_tangential_pull(self):
        from r3d.appearance_simplify import SURFACE_TANGENTIAL_WEIGHT, surface_loss

        margin = 0.25
        normal = torch.tensor([[0.0, 0.0, 1.0]])
        centre = torch.zeros_like(normal)
        for scale in (1.0, 7.0):
            for offset in (-2 * margin, -margin / 2, margin / 2, 2 * margin):
                with self.subTest(scale=scale, offset=offset):
                    point = torch.tensor([[0.0, 0.0, offset * scale]], requires_grad=True)
                    loss = surface_loss(point, centre, normal, scale, margin)
                    envelope = loss - SURFACE_TANGENTIAL_WEIGHT * offset ** 2
                    self.assertAlmostEqual(envelope.item(), max(0, abs(offset) - margin) ** 2)
                    loss.backward()
                    self.assertGreater(point.grad[0, 2].item() * offset, 0)
                    if abs(offset) < margin:
                        with mock.patch("r3d.appearance_simplify.SURFACE_TANGENTIAL_WEIGHT", 0):
                            envelope = surface_loss(point, centre, normal, scale, margin)
                            self.assertEqual(envelope.item(), 0)
                            self.assertEqual(torch.count_nonzero(torch.autograd.grad(envelope, point)[0]).item(), 0)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_surface_sample_scales_match_scalar_rows(self):
        from r3d.appearance_simplify import surface_loss

        scales = torch.tensor([[1.0], [7.0]])
        samples = torch.tensor([[0.5, 0.0, 1.0], [1.0, 0.0, -2.0]])
        centres = torch.zeros_like(samples)
        normals = torch.tensor([[0.0, 0.0, 1.0]]).expand_as(samples)
        margin = 0.25
        rows = [surface_loss(sample[None], centre[None], normal[None], scale.item(), margin)
                for sample, centre, normal, scale in zip(samples, centres, normals, scales)]
        torch.testing.assert_close(surface_loss(samples, centres, normals, scales, margin), torch.stack(rows).mean())

    def test_projection_casts_the_reference_pinhole_rays(self):
        try:
            from r3d.reference_render import camera_rays
        except ImportError:
            self.skipTest("reference_render.py needs the r3d environment")
        width, height, lens, near = 184, 224, 0.62, 6.0
        eye, forward = np.array([10.0, 20.0, -5.0]), np.array([0.3, -0.2, 1.0])
        matrix = projection(eye, forward, width, height, lens, near)
        _origin, rays = camera_rays(width, height, lens, eye, forward, 1)
        for x, y in ((0, 0), (91, 13), (183, 223)):
            clip = matrix @ np.append(eye + 37.0 * rays[y * width + x], 1.0)
            ndc = clip[:3] / clip[3]
            self.assertAlmostEqual(ndc[0], 2 * (x + 0.5) / width - 1, places=9)
            self.assertAlmostEqual(ndc[1], 1 - 2 * (y + 0.5) / height, places=9)
            self.assertTrue(-1.0 < ndc[2] < 1.0)

    def test_seam_vertices_share_one_position(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
            self.assertLess(len(mesh.points), len(mesh.rgb))
            self.assertEqual(len(np.unique(mesh.points, axis=0)), len(mesh.points))
            self.assertTrue(np.all(point_edges(mesh.tris, mesh.vertex_point) < len(mesh.points)))

    def test_the_written_mesh_holds_the_fitted_positions_and_colours(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
            points, rgb = mesh[0] + [0.25, -0.5, 0.125], 1.0 - mesh[1]
            write_mesh(pathlib.Path(directory) / "out", "card", mesh._replace(points=points, rgb=rgb))
            back = read_lit_mesh(pathlib.Path(directory) / "out" / "card.bundle")
        q, colours, _tris, _double, _face = finest_triangles(back)
        written = {(tuple(p), tuple(c)) for p, c in zip(q, colours)}
        wanted = {(tuple(np.rint(p * back.position_scale).astype(int)), tuple(np.rint(c * 255).astype(int)))
                  for p, c in zip(points[mesh[5]], rgb)}
        self.assertEqual(written, wanted)

    def test_a_flat_start_reads_each_face_colour_onto_its_own_triangle(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_flat_start(directory))
        left = mesh.points[mesh.vertex_point][mesh.tris].mean(axis=1)[:, 0] < 0
        self.assertTrue(left.any() and (~left).any())
        # The colours write_flat_start gives each half, within an RGB565 step.
        wanted = np.where(left[:, None], [[200.0, 60.0, 40.0]], [[40.0, 90.0, 200.0]]) / 255.0
        self.assertTrue(np.all(np.abs(mesh.rgb - wanted) <= 8 / 255.0), "a face colour landed on another triangle")

    def test_a_flat_start_carries_a_colour_per_triangle_and_writes_back_flat(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_flat_start(directory))
            self.assertTrue(mesh.flat)
            self.assertEqual(len(mesh.rgb), len(mesh.tris))
            self.assertEqual(len(mesh.points), len(mesh.vertex_point), "a flat start welds by position alone")
            points, rgb = mesh.points + [0.25, 0.0, 0.0], 1.0 - mesh.rgb
            write_mesh(pathlib.Path(directory) / "out", "flat", mesh._replace(points=points, rgb=rgb))
            back = read_lit_mesh(pathlib.Path(directory) / "out" / "flat.bundle")
        q, colours, tris, _double, face = finest_triangles(back)
        self.assertIsNone(colours)
        written = {tuple(map(tuple, q[t])): tuple(c) for t, c in zip(tris, face)}
        expected = {tuple(map(tuple, np.rint(points[mesh.vertex_point][t] * 64).astype(int))): c for t, c in zip(mesh.tris, rgb)}
        self.assertEqual(written.keys(), expected.keys())
        for key, colour in expected.items():
            # Face colours are stored as RGB565, so a channel comes back within its step.
            self.assertTrue(np.all(np.abs(np.array(written[key]) - colour * 255) <= 8), key)

    def test_fitted_mesh_keeps_the_budget_and_closes_seams(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
            points, rgb = mesh[0] + np.random.default_rng(3).normal(0.0, 0.05, mesh[0].shape), mesh[1][::-1].copy()
            count = write_mesh(pathlib.Path(directory) / "out", "card", mesh._replace(points=points, rgb=rgb))
            self.assertLessEqual(count, len(mesh[2]))
            back = read_lit_mesh(pathlib.Path(directory) / "out" / "card.bundle")
            q, _rgb, tris, _double, _face = finest_triangles(back)
            self.assertLessEqual(len(tris), len(mesh[2]))
            corners = q[tris]
            edges = {}
            for t in corners:
                for i in range(3):
                    key = tuple(sorted((tuple(t[i]), tuple(t[(i + 1) % 3]))))
                    edges[key] = edges.get(key, 0) + 1
            border = sum(1 for n in edges.values() if n == 1)
            self.assertEqual(border, 4 * 4, "a moved seam vertex opened a crack")


def fit_scene():
    """A scene with a camera and one renderer, as main() reads it."""
    return SimpleNamespace(camera=SimpleNamespace(components={"camera": SimpleNamespace(background=0)}),
                           renderers=[SimpleNamespace(object=SimpleNamespace(name="card"), renderer=None)])


@unittest.skipIf(np is None, "the r3d environment is not installed")
class FitAndCostTests(unittest.TestCase):
    @contextmanager
    def patch_fit(self, mesh, **patches):
        from r3d import appearance_simplify as appearance

        source = SimpleNamespace(p=mesh.points, tri_v=mesh.vertex_point[mesh.tris])
        reference_render = SimpleNamespace(source_for=mock.Mock(return_value=(source, None)))
        with mock.patch.dict(sys.modules, {"r3d.reference_render": reference_render}), \
                mock.patch.multiple(appearance, load_scene=mock.Mock(return_value=fit_scene()),
                                    start_mesh=mock.Mock(return_value=mesh),
                                    load_views=mock.Mock(return_value=(["training"], (24, 20))),
                                    seal_camera=mock.Mock(), eyes_and_focal=mock.Mock(return_value=FROM_AFAR),
                                    **patches) as calls:
            yield calls

    def test_all_scores_use_the_bundle_after_a_flat_split_collapses(self):
        from r3d import appearance_simplify as appearance
        from r3d.fit.copies import CopyCut, PlacedCopies
        from r3d.fit import seal
        from tests.test_fit_seal import mesh

        start = mesh([(0, 0, 0), (4, 0, 0), (0, 4, 0), (1, -1, 0), (0, -3, 0), (3, -3, 0)],
                     [(0, 1, 2), (3, 4, 5)], flat=True)._replace(scale=1)
        points = start.points.copy()
        points[3] = (2 * seal.T_JUNCTION_DISTANCE, 0, 0)
        fitted = start._replace(points=points)
        calls = mock.Mock()
        calls.optimise.return_value = (points, start.rgb, [1.0], None)
        calls.write_mesh.side_effect = write_mesh
        calls.hole_pixels.return_value = 0
        calls.held_out_line.return_value = "held-out score"
        calls.hidden_copy_pixels.return_value = (np.zeros(1), np.zeros(1))
        copies = start
        cut = CopyCut(copies)
        source = SimpleNamespace(object_names=["copy"], names=["material"], tri_o=np.array([0]), tri_m=np.array([0]))
        job = SimpleNamespace(settings=SimpleNamespace(meshes=[], curves=False, fit=SimpleNamespace(probes=None)))
        reference_render = SimpleNamespace(source_for=mock.Mock(return_value=(source, job)))
        seal_stub = stub_seal(mock.Mock())
        seal_stub.split_t_junctions.side_effect = seal.split_t_junctions
        with tempfile.TemporaryDirectory() as directory:
            out = pathlib.Path(directory)
            with self.patch_fit(start, optimise=calls.optimise, seal=seal_stub,
                                write_mesh=calls.write_mesh,
                                hole_pixels=calls.hole_pixels, held_out_line=calls.held_out_line,
                                placed_copy_cuts=mock.Mock(return_value=PlacedCopies(cut, (cut,))),
                                match_meshes=mock.Mock(return_value=[0]),
                                hidden_copy_pixels=calls.hidden_copy_pixels, check_hidden_copies=mock.Mock()), \
                    mock.patch.dict(sys.modules, {"r3d.reference_render": reference_render}):
                appearance.start_mesh.side_effect = lambda path: start_mesh(path) if path.is_absolute() else start
                appearance.main(["--scene", "scene.toml", "--start", "flat.bundle", "--poses", "poses.txt",
                                 "--reference", "reference", "--out", directory, "--object", "object",
                                 "--copies", "copies.bundle", "--copy-poses", "held.txt",
                                 "--held-out-poses", "held.txt", "--held-out-reference", "held", "--closure"])
            stored = start_mesh(out / "flat.bundle")
        self.assertEqual(len(calls.write_mesh.call_args.args[2].tris), len(fitted.tris) + 1)
        self.assertEqual(len(stored.tris), len(fitted.tris))
        expected = appearance.joined(stored, copies)
        for name, actual, reference in (
                ("closure", calls.hole_pixels.call_args_list[1].args[0], expected),
                ("held-out dE76", calls.held_out_line.call_args.args[0], expected),
                ("hidden copies", calls.hidden_copy_pixels.call_args.args[2][1], stored)):
            with self.subTest(score=name):
                self.assertEqual(len(actual.tris), len(reference.tris))
                np.testing.assert_array_equal(actual.points, reference.points)

    @unittest.skipIf(torch is None, "needs PyTorch")
    def test_held_out_score_uses_the_stored_flat_copy_colour(self):
        from r3d import appearance_simplify as appearance, lcol_asset, mesh_bundle
        from r3d.fit.copies import placed_copies
        from test_mesh_bundle import bundle_fixture

        with tempfile.TemporaryDirectory() as folder:
            directory = pathlib.Path(folder)
            data, _, _, job, _ = bundle_fixture(folder, flat=True)
            bundle = directory / (job.asset_name + mesh_bundle.SUFFIX)
            rest = start_mesh(bundle)
            entries, copies = mesh_bundle.decode(data)
            rows = {name: blob for name, _, blob in entries}
            target = np.array([7, 3, 7], dtype=np.float32) / lcol_asset.STORED_CHANNEL_MAX
            trained = np.tile(target, (len(copies), 1))
            held_out = mock.Mock(return_value="held-out score")
            source = SimpleNamespace(object_names=["copy"], names=["material"], tri_o=np.array([0]), tri_m=np.array([0]))
            settings = SimpleNamespace(meshes=[], curves=False, fit=SimpleNamespace(probes=None))
            reference = SimpleNamespace(source_for=mock.Mock(return_value=(source, SimpleNamespace(settings=settings))))
            out = directory / "fit"
            with self.patch_fit(rest, optimise=mock.Mock(return_value=(rest.points, rest.rgb, [0.0], trained)),
                                match_meshes=mock.Mock(return_value=[0]), seal=stub_seal(mock.Mock()),
                                hidden_copy_pixels=mock.Mock(return_value=(np.zeros(1), np.zeros(1))),
                                held_out_line=held_out), mock.patch.dict(sys.modules, {"r3d.reference_render": reference}):
                appearance.main(["--scene", "scene.toml", "--start", str(bundle), "--poses", "train",
                                 "--reference", "target", "--out", str(out), "--object", "rest",
                                 "--copies", str(bundle), "--copy-poses", "held",
                                 "--held-out-poses", "held", "--held-out-reference", "held-target"])
            products, _ = mesh_bundle.decode((out / bundle.name).read_bytes())
            shipped = {name: (kind, blob) for name, kind, blob in products}
            rebuilt = [(name, *shipped.get(name, (kind, blob))) for name, kind, blob in entries]
            bundle.write_bytes(mesh_bundle.encode(rebuilt, copies))
            decoded = placed_copies(bundle, flat=True).rgb
            scored = held_out.call_args.args[0].rgb[-len(decoded):]
            for row in copies:
                key = lcol_asset.name_for_mesh(row["mesh"])
                self.assertNotEqual(rows[key], shipped[key][1])
            np.testing.assert_array_equal(decoded, np.zeros_like(trained))
            np.testing.assert_array_equal(scored, decoded)
            error = appearance.delta_e76(torch.as_tensor(scored, dtype=torch.float32), torch.from_numpy(trained))
            self.assertGreater(float(error.mean()), 0)

    @needs_llvm
    def test_the_presplit_closes_a_t_junction_crack_before_points_move_back(self):
        from r3d import appearance_simplify as appearance
        from r3d.fit import seal
        from r3d.views import probes as probe_views
        from tests.test_fit_seal import CAMERA, NEAR, mesh

        start = mesh([(0, -2, 0), (0, 2, 0), (0, 0, 3), (0, 0, 0), (0, -2, -3), (0, 2, -3)],
                     [(0, 1, 2), (0, 4, 3), (4, 5, 3), (3, 5, 1)])
        points = start.points.copy()
        points[3, 2] -= NEAR
        fitted = start._replace(points=points)
        eye_x = CAMERA[0][0][0]
        pose = (eye_x, 0, -NEAR / 2, -1, 0, 0)
        lens = 2 * NEAR / eye_x
        with mock.patch.object(probe_views, "region_poses", return_value=([pose], None)), \
                mock.patch.object(probe_views, "FACE_LENS", lens):
            source = SimpleNamespace(p=start.points, tri_v=start.vertex_point[start.tris])
            probes = seal.start_probes(start, None, CAMERA, source)
            self.assertTrue(probes.holes(*seal.geometry(fitted, None), reach=seal.SNAP_BACK_REACH))

            with tempfile.TemporaryDirectory() as out, \
                    self.patch_fit(start, optimise=mock.Mock(return_value=(points, start.rgb, [1.0], None)),
                                   write_mesh=mock.Mock(return_value=len(start.tris) + 1)), \
                    mock.patch.object(appearance, "seal_camera", return_value=CAMERA):
                appearance.main(["--scene", "scene.toml", "--start", "wall.bundle", "--poses", "poses.txt",
                                 "--reference", "reference", "--out", out])
                sealed = appearance.write_mesh.call_args.args[2]

            self.assertEqual(probes.holes(*seal.geometry(sealed, None), reach=seal.SNAP_BACK_REACH), [])
        self.assertEqual(len(sealed.tris), len(start.tris) + 1)
        np.testing.assert_array_equal(sealed.points, fitted.points)

    def test_invalid_surface_flags_fail_before_loading_a_scene(self):
        from r3d import appearance_simplify as appearance

        for flags in (["--object", "card", "--surface-weight", "-1"], ["--object", "card", "--surface-weight", "nan"],
                      ["--object", "card", "--surface-margin", "-1"], ["--surface-weight", "1"],
                      *(["--seam-margin", value] for value in ("-1", "nan", "inf"))):
            with self.subTest(flags=flags), mock.patch.object(appearance, "load_scene") as scene:
                with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                    appearance.main(["--scene", "scene.toml", "--start", "start.bundle", "--poses", "poses.txt",
                                     "--reference", "reference", "--out", "out", *flags])
                scene.assert_not_called()

    def test_main_optimises_and_keeps_every_triangle(self):
        from r3d import appearance_simplify as appearance

        source = SimpleNamespace()
        source_for = mock.Mock(return_value=(source, None))
        seal = stub_seal(mock.Mock())
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
            points, rgb = mesh.points + 1, mesh.rgb / 2
            with self.patch_fit(mesh, optimise=mock.DEFAULT,
                                write_mesh=mock.DEFAULT, seal=seal) as calls, \
                    mock.patch.dict(sys.modules, {"r3d.reference_render": SimpleNamespace(source_for=source_for)}):
                calls["optimise"].return_value = (points, rgb, [1.0], None)
                calls["write_mesh"].return_value = len(mesh.tris)
                appearance.main(["--scene", "scene.toml", "--start", "start.bundle", "--poses", "poses.txt",
                                 "--reference", "reference", "--out", directory,
                                 "--object", "card", "--surface-weight", "10", "--surface-margin", "0.25",
                                 "--seam-margin", "0.25"])
            calls["optimise"].assert_called_once()
            self.assertEqual(source_for.call_args.args[1], "card")
            self.assertEqual(source_for.call_args.kwargs, {"lit": False, "hide_cards": True, "hidden_cards": ()})
            options = calls["optimise"].call_args.kwargs
            self.assertIs(options["source"], source)
            self.assertEqual(options["seam_margin"], 0.25)
            self.assertEqual((options["surface_weight"], options["surface_margin"]), (10, 0.25))
            seal.snap_back.assert_called_once()
            self.assertEqual(seal.split_t_junctions.call_count, 2)
            written = calls["write_mesh"].call_args.args
            self.assertEqual(len(written), 3)
            np.testing.assert_array_equal(written[2].points, points)
            np.testing.assert_array_equal(written[2].rgb, rgb)
            np.testing.assert_array_equal(written[2].tris, mesh.tris)
            report = json.loads((pathlib.Path(directory) / "stretch.json").read_text())
            self.assertEqual(sum(row["triangles"] for row in report["parts"]), len(mesh.tris))


    def terms(self, positions, tris):
        matrix = projection([0.0, 0.0, 5.0], [0.0, 0.0, -1.0], 64, 48, 0.62, 0.5)
        clip = np.concatenate([positions, np.ones((len(positions), 1))], axis=1) @ matrix.T
        drawn, rows, pixels = triangle_terms(np, clip, tris, np.zeros(len(tris), dtype=bool), 64, 48)
        return np.array([1.0, 0.0, drawn.sum(), rows.sum(), pixels.sum(), 0.0])

    def test_the_cost_model_grows_with_triangles_and_area(self):
        weights = np.array([1.0, 0.0, 0.01, 0.002, 0.0005, 0.0])
        small, more, larger = (self.terms(*grid_mesh(2, 0.5)), self.terms(*grid_mesh(4, 0.5)), self.terms(*grid_mesh(2, 1.0)))
        self.assertGreater(more[2], small[2])
        self.assertGreater(larger[4], small[4])
        self.assertGreater(larger[3], small[3])
        self.assertGreater(predict(weights, more), predict(weights, small))
        self.assertGreater(predict(weights, larger), predict(weights, small))

    def test_the_fit_recovers_known_non_negative_weights(self):
        try:
            import scipy.optimize  # noqa: F401
        except ImportError:
            self.skipTest("the weight fit needs SciPy")
        rows = np.array([[1.0, 2.0 * n + n % 4, n, 3.0 * n + 5, 40.0 * n * (1 + n % 3), 2.0 + n % 5] for n in range(1, 30)])
        weights = np.array([2.0, 0.003, 0.01, 0.0, 0.0004, 0.05])
        self.assertTrue(np.allclose(fit(rows, predict(weights, rows)), weights, atol=1e-6))


def grid_mesh(count, half):
    """A count x count quad grid of half-width `half` facing +z."""
    card = wave_sheet.sheet(count, size=2.0 * half)
    return card.positions, card.tris


COPY_NAME = "copy"
COPY_BRIGHT = 0.8


def copy_level_bundle(cut_count):
    """(entries, rows) of a bundle placing one copy mesh with `cut_count` LOD levels: a unit grid at depth one
    whose middle level (the coarsest when there are two) leaves the half x > 0 uncovered."""
    from r3d import lcol_asset
    from r3d.lit_mesh import assemble, bundle_entries
    from r3d.mesh_asset import LOD_ENCLOSE_MARGIN, LOD_NONE

    position_scale = 64
    copy_name, bright = COPY_NAME, COPY_BRIGHT
    copy_points, copy_tris = grid_mesh(1, 1.0)
    copy_points[:, 2] = 1.0
    gap_points = copy_points.copy()
    gap_points[:, 0] = (gap_points[:, 0] - 1.0) / 2.0
    silhouettes = [copy_points, gap_points, copy_points][:cut_count]
    entries = []
    for index in range(cut_count):
        entries.append(dict(double=0, tris=copy_tris + index * len(copy_points), face=None,
                            own=LOD_NONE if index == 0 else index - 1,
                            parent=LOD_NONE if index == cut_count - 1 else index))
    groups = [(0, 0, position_scale, 2 * position_scale + index * LOD_ENCLOSE_MARGIN, index + 1)
              for index in range(cut_count - 1)]
    baked = assemble(np.rint(np.concatenate(silhouettes) * position_scale).astype(int), None,
                     entries, position_scale, len(copy_tris), groups)
    baked.back_rgb = baked.back_face_colors = None
    colours = np.full(baked.pos.shape, round(bright * 255), dtype=np.uint8)
    entries = bundle_entries(copy_name, baked)
    entries.append((lcol_asset.name_for_mesh(copy_name), lcol_asset.TYPE,
                    lcol_asset.encode(lcol_asset.RGB888, len(colours), 0, [colours.tobytes()])))
    rows = [dict(name=copy_name, mesh=copy_name, colour_set=0, owner="rest", first=copy_name,
                 source=copy_name, match={}, matrix=np.eye(3).tolist(), position=[0, 0, 0])]
    return entries, rows


@unittest.skipIf(np is None, "the r3d environment is not installed")
class RefineTests(unittest.TestCase):
    def test_refining_splits_the_worst_triangles_and_leaves_no_crack(self):
        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
        error = np.zeros(len(mesh[2]))
        worst = int(np.argmax(mesh[0][mesh[5]][mesh[2]].mean(axis=1)[:, 0] + mesh[0][mesh[5]][mesh[2]].mean(axis=1)[:, 1]))
        error[worst] = 10.0
        refined = refine(mesh, error, len(mesh[2]) + 2)
        self.assertGreaterEqual(len(refined[2]), len(mesh[2]) + 2)
        corners = refined[0][refined[5]][refined[2]]
        a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
        self.assertTrue(np.all(np.cross(b - a, c - a)[:, 2] > 0), "a split turned a triangle over")
        edges = {}
        for tri in np.round(corners * 64).astype(int):
            for k in range(3):
                key = tuple(sorted((tuple(tri[k]), tuple(tri[(k + 1) % 3]))))
                edges[key] = edges.get(key, 0) + 1
        border = [key for key, count in edges.items() if count == 1]
        on_edge = [all(abs(abs(v) - 64) == 0 for v in (key[0][0], key[1][0])) or
                   all(abs(abs(v) - 64) == 0 for v in (key[0][1], key[1][1])) for key in border]
        self.assertTrue(all(on_edge), "a split left an open edge inside the card")
        before = {tuple(v) for v in np.round(mesh[0] * 64).astype(int)}
        added = [v for v in np.round(refined[0] * 64).astype(int) if tuple(v) not in before]
        self.assertTrue(added and all(v[0] > 0 or v[1] > 0 for v in added), "the split is not on the worst triangle")

    def test_refining_a_flat_mesh_gives_each_half_its_triangles_colour_and_double_flag(self):
        positions, tris = grid_mesh(2, 1.0)
        colours = np.stack([(k + 1) / 20.0 * np.array([1.0, 0.5, 0.25]) + [0.0, 0.01 * k, 0.0] for k in range(len(tris))])
        double = np.arange(len(tris)) % 2 == 0
        mesh = FitMesh(positions, colours, tris, double, 64, np.arange(len(positions)), True)
        error = np.zeros(len(tris))
        error[[0, 5]] = 10.0
        refined = refine(mesh, error, len(tris) + 4)
        self.assertTrue(refined.flat)
        self.assertGreaterEqual(len(refined.tris), len(tris) + 4)
        self.assertEqual(refined.rgb.shape, (len(refined.tris), 3), "one colour per triangle, not per vertex")
        self.assertEqual(len(refined.double), len(refined.tris))
        corners = refined.points[refined.vertex_point][refined.tris]
        old = positions[tris]
        for k, tri in enumerate(corners):
            centre = tri.mean(axis=0)
            parents = []
            for j, parent in enumerate(old):
                a, b, c = parent
                cross = lambda u, v, w: (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])
                signs = (cross(a, b, centre), cross(b, c, centre), cross(c, a, centre))
                if all(value > 1e-9 for value in signs) or all(value < -1e-9 for value in signs):
                    parents.append(j)
            self.assertEqual(len(parents), 1, "a half's centre lies inside exactly one original triangle")
            self.assertTrue(np.allclose(refined.rgb[k], colours[parents[0]]), f"triangle {k} lost its parent's colour")
            self.assertEqual(bool(refined.double[k]), bool(double[parents[0]]))


@needs_llvm
@unittest.skipIf(np is None or soup is None, "the r3d environment is not installed")
@unittest.skipIf(np is None or not GPU, "needs CUDA, PyTorch and nvdiffrast")
class AppearanceFitTests(unittest.TestCase):
    def test_barycentrics_and_antialias_match_reference(self):
        from r3d.appearance_simplify import Renderer, deterministic_fit

        size = (64, 48)
        points = cuda([[-0.83, -0.72, 0.1], [0.71, -0.61, -0.2], [0.64, 0.81, 0.2], [-0.69, 0.68, 0]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        render = Renderer(tris, [True, True], np.arange(4), size, "cuda")
        colours = cuda([[0.8, 0.2, 0.1]] * 4)
        matrix = cuda(projection([0, 0, 2], [0, 0, -1], *size, 0.62, 0.5))
        with deterministic_fit():
            points.requires_grad_()
            clip, rast, keep = render.raster(points, matrix)
            bary = render.barycentrics(clip, rast, keep)
            covered = rast[0, ..., 3] > 0
            torch.testing.assert_close(bary[covered][:, :2], rast[0, ..., :2][covered], atol=2e-5, rtol=2e-5)
            image = render(points, colours, matrix)
            gradient = torch.autograd.grad(image.double().sum(), points)[0]
        from r3d.appearance_parity import reference_image

        with torch.no_grad():
            reference = reference_image(render, points, colours, matrix)
        torch.testing.assert_close(image, reference, atol=2e-4, rtol=2e-4)
        epsilon = 1e-4
        finite = torch.zeros_like(points)
        with deterministic_fit(), torch.no_grad():
            for vertex in range(len(points)):
                for axis in range(points.shape[1]):
                    plus, minus = points.detach().clone(), points.detach().clone()
                    plus[vertex, axis] += epsilon
                    minus[vertex, axis] -= epsilon
                    finite[vertex, axis] = (render(plus, colours, matrix).double().sum() -
                                            render(minus, colours, matrix).double().sum()) / (2 * epsilon)
        # Float32 crossing arithmetic limits central differences at a subpixel displacement.
        torch.testing.assert_close(gradient, finite, atol=0.1, rtol=0.01)
        cosine = torch.nn.functional.cosine_similarity(gradient.flatten(), finite.flatten(), dim=0)
        self.assertGreater(float(cosine), 0.999)

    def test_a_triangle_crossing_the_eye_plane_winds_as_its_part_in_front_does(self):
        """The side test reads the homogeneous winding: a corner behind the eye flips the projected area's sign,
        but not that of the clipped polygon the device draws."""
        from r3d.appearance_simplify import Renderer

        tris = torch.tensor([[0, 1, 2]])
        # (x, y, z, w): two corners in front, one behind the eye.
        crossing = torch.tensor([[-0.7, -0.7, 0.0, 1.0], [0.7, -0.7, 0.0, 1.0], [0.0, 0.1, 0.0, -1.0]])
        # The part in front, clipped at w = 0.5: the corner behind moved along both edges onto that plane.
        t = (1.0 - 0.5) / (1.0 - -1.0)
        a, b, c = crossing[0, [0, 1, 3]], crossing[1, [0, 1, 3]], crossing[2, [0, 1, 3]]
        clipped = torch.stack([a, b, b + (c - b) * t, a + (c - a) * t])
        xy = clipped[:, :2] / clipped[:, 2:]
        area = sum(xy[k, 0] * xy[(k + 1) % 4, 1] - xy[(k + 1) % 4, 0] * xy[k, 1] for k in range(4)) / 2
        renderer = SimpleNamespace(tris=tris)
        self.assertLess(float(area), 0.0)
        self.assertLess(float(Renderer.winding(renderer, crossing)[0]), 0.0)
        # In front of the eye, the winding keeps the screen area's sign.
        ahead = crossing.clone()
        ahead[2, 3] = 1.0
        self.assertGreater(float(Renderer.winding(renderer, ahead)[0]), 0.0)

    def test_a_double_sided_triangle_seen_from_behind_shows_its_back_colours_and_trains_only_them(self):
        """Six-channel colours hold the back beside the front: the side the winding faces on screen picks
        which one a pixel shows, and only that half takes the pixel's gradient, flat or smooth."""
        from r3d.appearance_simplify import Renderer

        size = (32, 24)
        points = cuda([[-0.8, -0.7, 0.0], [0.7, -0.6, 0.0], [0.6, 0.8, 0.0]])
        front, back = [0.8, 0.2, 0.1], [0.1, 0.6, 0.3]
        for flat in (False, True):
            for eye, shown in (([0, 0, 2], front), ([0, 0, -2], back)):
                with self.subTest(flat=flat, eye=eye):
                    render = Renderer(np.array([[0, 1, 2]]), [True], np.arange(3), size, "cuda", flat=flat)
                    colours = cuda([front + back] * (1 if flat else 3)).requires_grad_()
                    matrix = cuda(projection(eye, [0, 0, -eye[2]], *size, 0.62, 0.5))
                    image = render(points, colours, matrix)
                    centre = image[size[1] // 2, size[0] // 2]
                    torch.testing.assert_close(centre, cuda(shown), atol=1e-5, rtol=0)
                    gradient = torch.autograd.grad(image.sum(), colours)[0]
                    trained = slice(0, 3) if shown is front else slice(3, 6)
                    untouched = slice(3, 6) if shown is front else slice(0, 3)
                    self.assertTrue((gradient[:, trained] != 0).any())
                    self.assertTrue((gradient[:, untouched] == 0).all(), "the hidden side took a gradient")

    def test_renderer_backward_is_bitwise_repeatable(self):
        from r3d.appearance_simplify import Renderer, deterministic_fit

        points, rgb, tris = grid(3)
        render = Renderer(tris, np.ones(len(tris)), np.arange(len(points)), (48, 40), "cuda")
        matrix = cuda(projection([0.2, -0.1, 3], [0, 0, -1], 48, 40, 0.62, 0.5))
        results = []
        with deterministic_fit():
            for _ in range(5):
                positions = cuda(points).requires_grad_()
                colours = cuda(rgb / 255).requires_grad_()
                image = render(positions, colours, matrix)
                normal, _ = render.normals(positions, matrix, [0.2, -0.1, 3])
                gradients = torch.autograd.grad(image.square().sum() + normal.sum(), (positions, colours))
                results.append((image.detach(), *gradients))
        for result in results[1:]:
            for actual, expected in zip(result, results[0]):
                self.assertTrue(torch.equal(actual, expected))

    def test_optimise_with_surface_and_seams_is_bitwise_repeatable(self):
        from r3d.appearance_simplify import Renderer, optimise, seam_holds, vertex_scale, SEAM_MARGIN, SURFACE_QUERY_EVERY

        plane = np.array([[-1, -1, 0], [1, -1, 0], [0, 1, 0]], dtype=float)
        points = np.vstack([plane * 0.5 + [0, 0, 0.1], plane])
        tris = np.array([[0, 1, 2], [3, 4, 5]])
        rgb = np.tile([[0.8, 0.2, 0.1], [0.1, 0.4, 0.8]], (len(plane), 1))
        mesh = FitMesh(points, rgb, tris, np.ones(len(tris)), 64, np.arange(len(points)))
        size = (32, 24)
        render = Renderer(tris, mesh.double, mesh.vertex_point, size, "cuda")
        matrices = [projection([x, 0, 3], [0, 0, -1], *size, 0.62, 0.5) for x in (-0.2, 0.2)]
        normal = np.broadcast_to(np.array([0, 0, 1], dtype=np.float32), (size[1], size[0], 3)).copy()
        views = [(matrix, draw(render, points * [1.1, 1, 1], mesh.rgb, matrix), normal, [x, 0, 3])
                 for matrix, x in zip(matrices, (-0.2, 0.2))]
        moved = mesh._replace(points=points * [0.8, 1, 1])
        options = dict(steps=SURFACE_QUERY_EVERY + 1, batch=2, lr_position=0.001, lr_colour=0.01, laplacian=0.1, report=0,
                       surface_weight=10, surface_margin=0.25, source=SimpleNamespace(p=points, tri_v=tris))
        scale = vertex_scale(cuda(moved.points), torch.as_tensor(point_edges(tris, mesh.vertex_point), device="cuda"))
        holds = seam_holds(moved, SEAM_MARGIN * scale.cpu().numpy()[:, 0])
        self.assertGreaterEqual(len(holds.points), len(plane))
        for normal_weight in (0, 1):
            for seam_margin in (0, SEAM_MARGIN):
                with self.subTest(normal_weight=normal_weight, seam_margin=seam_margin):
                    first = optimise(moved, views, size, normal_weight=normal_weight, seam_margin=seam_margin, **options)
                    second = optimise(moved, views, size, normal_weight=normal_weight, seam_margin=seam_margin, **options)
                    for actual, expected in zip(first, second):
                        self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())
                    with tempfile.TemporaryDirectory() as directory:
                        outputs = [pathlib.Path(directory) / name for name in ("first", "second")]
                        for output, (positions, colours, _history, _) in zip(outputs, (first, second)):
                            write_mesh(output, "card", mesh._replace(points=positions, rgb=colours))
                        self.assertEqual((outputs[0] / "card.bundle").read_bytes(), (outputs[1] / "card.bundle").read_bytes())

    def test_held_dark_bar_on_bright_wall(self):
        from r3d.appearance_simplify import Renderer, optimise
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.geometry import triangle_areas

        wall, bar, points, tris, held = wall_and_bar(.06)
        rgb = np.broadcast_to(np.where(held[:, None], .1, 1.), (len(tris), 3)).copy()
        mesh = FitMesh(points, rgb, tris, np.ones(len(tris)), 100, np.arange(len(points)), flat=True)
        size = (64, 48)
        matrix = projection([0., 0., 3.], [0., 0., -1.], *size, .62, .5)
        renderer = Renderer(tris, mesh.double, mesh.vertex_point, size, "cuda", flat=True)
        source = SimpleNamespace(p=points, tri_v=tris, tri_o=held.astype(int), tri_m=np.zeros(len(tris), int))
        mesh = mesh._replace(held=np.where(held[:, None], np.column_stack([source.tri_o, source.tri_m]), -1))
        # A soft shadow extends beyond the bar on both sides.
        shadow = points.copy()
        shadow[len(wall):, 0] *= 2
        target = (draw(renderer, shadow, rgb, matrix) + draw(renderer, points, rgb, matrix)) / 2
        start = mesh._replace(points=mesh.points.copy(), rgb=mesh.rgb.copy())
        fitted, colours, _, _ = optimise(mesh, [(matrix, target)], size, steps=50, batch=1,
                                         lr_position=.005, lr_colour=.01, laplacian=.1, source=source, report=0)
        area = triangle_areas(fitted, tris[held])
        from r3d.fit import held_parts
        from r3d.lcol_asset import STORED_CHANNEL_MAX

        self.assertAlmostEqual(area.sum(), triangle_areas(points, tris[held]).sum())
        luma = np.average(colours[held].mean(axis=1), weights=area) * STORED_CHANNEL_MAX
        # The shadow beside the bar does not lift it: its colour trains only on the pixels it owns.
        self.assertLessEqual(abs(luma - rgb[held].mean() * STORED_CHANNEL_MAX), HELD_SHADOW_DRIFT)
        held_parts.check(start, mesh._replace(points=fitted, rgb=colours))
        normals = np.broadcast_to(np.array([0., 0., 1.], dtype=np.float32), target.shape).copy()
        view = (matrix, target, normals, [0., 0., 3.])
        smooth = mesh._replace(flat=False, rgb=np.repeat(rgb, len(wall) // len(QUAD_TRIANGLES), axis=0))
        points, _, _, _ = optimise(smooth, [view], size, steps=2, batch=1, lr_position=.005,
                                   lr_colour=.01, laplacian=.1, source=source, normal_weight=1., report=0)
        np.testing.assert_allclose(points[len(wall):], bar)

    def test_held_face_trains_to_its_own_pixels(self):
        from r3d.appearance_simplify import Renderer, optimise

        wall, bar, points, tris, held = wall_and_bar(.3)
        start = np.broadcast_to(np.where(held[:, None], HELD_START_GREY, 1.), (len(tris), 3)).copy()
        seen = np.broadcast_to(np.where(held[:, None], HELD_SEEN_GREY, 1.), (len(tris), 3)).copy()
        size = (64, 48)
        matrix = projection([0., 0., 3.], [0., 0., -1.], *size, .62, .5)
        renderer = Renderer(tris, np.ones(len(tris)), np.arange(len(points)), size, "cuda", flat=True)
        source = SimpleNamespace(p=points, tri_v=tris, tri_o=held.astype(int), tri_m=np.zeros(len(tris), int))
        mesh = FitMesh(points, start, tris, np.ones(len(tris)), 100, np.arange(len(points)), flat=True,
                       held=np.where(held[:, None], np.column_stack([source.tri_o, source.tri_m]), -1))
        target = draw(renderer, points, seen, matrix)
        fitted, colours, _, _ = optimise(mesh, [(matrix, target)], size, steps=100, batch=1,
                                         lr_position=.005, lr_colour=.02, laplacian=.1, source=source, report=0)
        # A held face that starts dark under a bright view of itself is brightened, and keeps its place.
        np.testing.assert_allclose(fitted[len(wall):], bar)
        self.assertGreater(colours[held].mean(), (HELD_START_GREY + HELD_SEEN_GREY) / 2)

    def test_held_parts_train_apart_and_unseen_faces_keep_their_start(self):
        from r3d.appearance_simplify import Renderer, optimise
        from r3d.cards.emit import QUAD_TRIANGLES
        from r3d.fit import held_parts

        wall, bar, *_ = wall_and_bar(.2)
        offsets = (-.5, .5, 10.)
        points = np.vstack([wall, *(bar + [x, 0., 0.] for x in offsets)])
        tris = np.vstack([QUAD_TRIANGLES + index * len(wall) for index in range(len(offsets) + 1)])
        labels = np.repeat([[0, 0], [1, 0], [2, 1], [1, 1]], len(QUAD_TRIANGLES), axis=0)
        source = SimpleNamespace(p=points, tri_v=tris, tri_o=labels[:, 0], tri_m=labels[:, 1])
        held = labels.copy()
        held[source.tri_o == 0] = -1
        middle = (HELD_START_GREY + HELD_SEEN_GREY) / 2
        rgb = np.full((len(tris), 3), middle)
        mesh = FitMesh(points, rgb, tris, np.ones(len(tris)), 100, np.arange(len(points)), flat=True, held=held)
        start = mesh._replace(points=points.copy(), rgb=rgb.copy())
        size = (64, 48)
        matrix = projection([0., 0., 3.], [0., 0., -1.], *size, .62, .5)
        renderer = Renderer(tris, mesh.double, mesh.vertex_point, size, "cuda", flat=True)
        _, dark, bright, unseen = np.split(np.arange(len(tris)), len(offsets) + 1)
        seen = rgb.copy()
        seen[dark], seen[bright], seen[unseen] = HELD_START_GREY, HELD_SEEN_GREY, HELD_SEEN_GREY
        target = draw(renderer, points, seen, matrix)
        fitted, colours, _, _ = optimise(mesh, [(matrix, target)], size, steps=100, batch=1,
                                         lr_position=.005, lr_colour=.02, laplacian=.1, source=source, report=0)
        held_parts.check(start, mesh._replace(points=fitted, rgb=colours))
        np.testing.assert_allclose(fitted[tris[unseen]], start.points[tris[unseen]])
        np.testing.assert_allclose(colours[unseen], start.rgb[unseen])
        self.assertLess(colours[dark].max(), (middle + HELD_START_GREY) / 2)
        self.assertGreater(colours[bright].min(), (middle + HELD_SEEN_GREY) / 2)

    def test_image_error_falls(self):
        from r3d.appearance_simplify import Renderer, optimise

        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
            size = (48, 40)
            matrix = projection([0.2, -0.1, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5)
            truth = Renderer(mesh[2], mesh[3], mesh[5], size, "cuda")
            target = draw(truth, mesh[0] * [1.3, 0.8, 1.0], mesh[1][::-1].copy(), matrix)
            _points, _rgb, history, _ = optimise(mesh, [(matrix, target)], size, steps=150, batch=1, lr_position=0.01,
                                              lr_colour=0.05, laplacian=0.0, report=0, seam_margin=0)
            self.assertLess(np.mean(history[-10:]), 0.5 * np.mean(history[:3]))

    def test_a_flat_fit_moves_the_edge_between_two_face_colours(self):
        from r3d.appearance_simplify import Renderer, optimise

        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_flat_start(directory))
        size = (96, 80)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 48, 40, 0.62, 0.5)
        truth = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, "cuda", flat=True)
        # The target's colour boundary sits a third of a column to the right of the start's.
        shifted = mesh.points + np.where(np.abs(mesh.points[:, :1]) < 0.4, [[0.15, 0.0, 0.0]], 0.0)
        target = draw(truth, shifted, mesh.rgb, matrix)
        points, rgb, history, _ = optimise(mesh, [(matrix, target)], size, steps=150, batch=1, lr_position=0.005,
                                        lr_colour=0.0, laplacian=0.0, report=0, seam_margin=0)
        self.assertEqual(rgb.shape, mesh.rgb.shape)
        self.assertLess(np.mean(history[-10:]), 0.5 * np.mean(history[:3]), "the colour edge did not move")
        self.assertGreater(points[np.abs(mesh.points[:, 0]) < 1e-9, 0].mean(), 0.05)

    def test_a_flat_renderer_draws_each_triangle_in_its_own_colour(self):
        from r3d.appearance_simplify import Renderer

        positions, tris = grid_mesh(2, 1.0)
        colours = np.stack([[(k + 1) / (len(tris) + 1), 1.0 - k / len(tris), (k % 3) / 2.0] for k in range(len(tris))])
        size = (96, 80)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 48, 40, 0.62, 0.5)
        render = Renderer(tris, np.zeros(len(tris), dtype=bool), np.arange(len(positions)), size, "cuda", flat=True)
        image = draw(render, positions, colours, matrix)
        # Each triangle's centroid, projected by the matrix alone, lands on a pixel of that triangle's colour.
        width, height = size
        for k, tri in enumerate(tris):
            clip = matrix @ np.append(positions[tri].mean(axis=0), 1.0)
            x, y = clip[:2] / clip[3]
            column, row = int((x + 1) / 2 * width), int((1 - y) / 2 * height)
            self.assertTrue(0 <= column < width and 0 <= row < height, f"triangle {k} is off screen")
            self.assertTrue(np.allclose(image[row, column], colours[k], atol=1e-4), f"triangle {k} is not in its own colour")

    def test_a_flat_fit_moves_each_face_colour_toward_its_own_target(self):
        from r3d.appearance_simplify import Renderer, optimise

        positions, tris = grid_mesh(2, 1.0)
        count = len(tris)
        vertex_point = np.arange(len(positions))
        double = np.zeros(count, dtype=bool)
        size = (96, 80)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 48, 40, 0.62, 0.5)
        wanted = np.stack([[(k % 4) / 3.0, ((k // 4) % 2), 1.0 - k / count] for k in range(count)])
        truth = Renderer(tris, double, vertex_point, size, "cuda", flat=True)
        target = draw(truth, positions, wanted, matrix)
        start = np.full((count, 3), 0.5)
        mesh = FitMesh(positions, start, tris, double, 64, vertex_point, True)
        _points, rgb, _history, _ = optimise(mesh, [(matrix, target)], size, steps=400, batch=1, lr_position=0.0, lr_colour=0.05,
                                          laplacian=0.0, report=0, seam_margin=0)
        with torch.no_grad():
            ids = truth.visible_ids(cuda(positions), cuda(matrix)).cpu().numpy()
        coverage_pixels = np.bincount(ids[ids >= 0], minlength=count)
        seen = np.nonzero(coverage_pixels > 50)[0]
        self.assertGreaterEqual(len(seen), 4)
        for k in seen:
            own = np.abs(rgb[k] - wanted[k]).max()
            others = [np.abs(rgb[k] - wanted[j]).max() for j in seen if j != k and np.abs(wanted[j] - wanted[k]).max() > 0.2]
            self.assertLess(own, 0.15, f"face {k} did not reach its target colour")
            self.assertTrue(all(own < other for other in others), f"face {k} is closer to a neighbour's target")
        self.assertGreater(np.abs(rgb[seen] - 0.5).max(), 0.2, "the colours never left the start")

    def test_views_of_both_orientations_train_one_mesh_each_at_its_own_size(self):
        from r3d.appearance_simplify import Renderer, optimise

        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
        views = []
        for width, height in ((24, 20), (20, 24)):
            matrix = projection([0.2, -0.1, 3.0], [0.0, 0.0, -1.0], width, height, 0.62, 0.5)
            truth = Renderer(mesh[2], mesh[3], mesh[5], (2 * width, 2 * height), "cuda")
            target = draw(truth, mesh[0] * [1.3, 0.8, 1.0], mesh[1][::-1].copy(), matrix)
            self.assertEqual(target.shape[:2], (2 * height, 2 * width))
            views.append((matrix, target))
        _points, _rgb, history, _ = optimise(mesh, views, None, steps=150, batch=2, lr_position=0.01, lr_colour=0.05,
                                          laplacian=0.0, report=0, seam_margin=0)
        self.assertLess(np.mean(history[-10:]), 0.5 * np.mean(history[:3]))

    def test_the_normal_term_turns_the_surface_toward_the_reference_normals(self):
        from r3d.appearance_simplify import Renderer, normal_error, optimise

        with tempfile.TemporaryDirectory() as directory:
            mesh = start_mesh(write_start(directory))
        size, eye = (48, 40), np.array([0.0, 0.0, 3.0])
        matrix = projection(eye, [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5)
        reference = np.zeros((40, 48, 3), dtype=np.float32)
        reference[...] = np.array([0.0, 0.6, 0.8], dtype=np.float32)
        render = Renderer(mesh[2], mesh[3], mesh[5], size, "cuda")
        colour = draw(render, mesh[0], mesh[1], matrix)
        view = (matrix, colour, reference, eye)
        before = normal_error(mesh, [view], size)
        points, _rgb, _history, _ = optimise(mesh, [view], size, steps=200, batch=1, lr_position=0.02, lr_colour=0.0,
                                          laplacian=0.0, report=0, normal_weight=1.0, seam_margin=0)
        after = normal_error(mesh._replace(points=points), [view], size)
        self.assertLess(after, 0.5 * before)



    def card(self, z, half=1.0, rgb=0.5):
        """A two-by-two grid card at depth `z` facing the camera, as a FitMesh."""
        positions, tris = grid_mesh(2, half)
        positions[:, 2] = z
        return FitMesh(positions, np.full((len(positions), 3), rgb), tris, np.zeros(len(tris), dtype=int), 1,
                       np.arange(len(positions)))

    def test_copies_drawn_in_front_hide_the_rest_from_the_fit(self):
        from r3d.appearance_simplify import Renderer, optimise
        from r3d.fit.copies import CopyCut, PlacedCopies

        rest, copy = self.card(0.0), self.card(1.0, half=2.0)
        size = (48, 40)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5)
        target = draw(Renderer(rest.tris, rest.double, rest.vertex_point, size, "cuda"), rest.points,
                      np.zeros_like(rest.rgb), matrix)
        cut = CopyCut(copy)
        fits = {copies is None: optimise(rest, [(matrix, target)], size, steps=20, batch=1, lr_position=0.0,
                                         lr_colour=0.05, laplacian=0.0, report=0, seam_margin=0, copies=copies)[1]
                for copies in (None, PlacedCopies(cut, (cut,)))}
        self.assertLess(fits[True].max(), 0.4, "without copies the rest is fitted to the target")
        np.testing.assert_array_equal(fits[False], rest.rgb, "a rest behind a copy is not fitted")

    def fit_copy_gap(self, cut_count):
        from r3d import appearance_simplify as appearance, lcol_asset, mesh_bundle, reference_render

        copy_name, bright = COPY_NAME, COPY_BRIGHT
        rest = self.card(0.0, half=0.5, rgb=0.0)
        entries, rows = copy_level_bundle(cut_count)

        size = (48, 40)
        renderer = appearance.Renderer(rest.tris, rest.double, rest.vertex_point, size, "cuda")
        matrices = [projection([x, 0, 3], [0, 0, -1], *size, 0.62, 0.5) for x in (0.0, 0.1)]
        views = [(matrix, draw(renderer, rest.points, np.full_like(rest.rgb, bright), matrix)) for matrix in matrices]
        source = SimpleNamespace(object_names=[copy_name], names=["material"], tri_o=np.array([0]), tri_m=np.array([0]))
        job = SimpleNamespace(settings=SimpleNamespace(meshes=[], curves=False, fit=SimpleNamespace(probes=None)))
        with tempfile.TemporaryDirectory() as folder:
            directory = pathlib.Path(folder)
            out = directory / "fit"
            start = directory / "rest.bundle"
            write_lit_mesh(directory, start.stem, rest.points, rest.rgb, rest.tris, rest.double)
            bundle = directory / "copy.bundle"
            bundle.write_bytes(mesh_bundle.encode(entries, rows))
            with mock.patch.object(reference_render, "source_for", return_value=(source, job)), mock.patch.multiple(
                    appearance, eyes_and_focal=mock.Mock(return_value=FROM_AFAR), load_scene=mock.Mock(return_value=fit_scene()),
                    load_views=mock.Mock(return_value=(views, size)), match_meshes=mock.Mock(return_value=[0]),
                    seal=stub_seal(mock.Mock()), seal_camera=mock.Mock(),
                    hidden_copy_pixels=mock.Mock(return_value=(np.zeros(1), np.zeros(1)))):
                appearance.main(["--scene", "fixture.toml", "--start", str(start), "--poses", "train",
                                 "--reference", "target", "--out", str(out), "--object", "rest",
                                 "--copies", str(bundle), "--copy-poses", "held", "--steps", "36",
                                 "--lr-position", "0", "--lr-colour", "0.1", "--seam-margin", "0"])
            fitted_bundle = out / start.name
            fitted = start_mesh(fitted_bundle)
            fitted_entries, _ = mesh_bundle.decode(fitted_bundle.read_bytes())
        exposed = fitted.points[fitted.vertex_point, 0] > 0
        self.assertGreater(fitted.rgb[exposed].min(), GAP_COLOUR_MIN,
                           "rest vertices exposed by a copy level must fit toward the bright reference")
        key = lcol_asset.name_for_mesh(copy_name)
        original_colours = {(name, kind): data for name, kind, data in entries}
        fitted_colours = {(name, kind): data for name, kind, data in fitted_entries}
        self.assertNotEqual(lcol_asset.decode(original_colours[key, lcol_asset.TYPE])[3],
                            lcol_asset.decode(fitted_colours[key, lcol_asset.TYPE])[3],
                            "the fitted bundle must store updated copy colours")

    def test_copy_coarse_cut_exposes_rest_to_the_colour_fit(self):
        self.fit_copy_gap(cut_count=2)

    def test_copy_middle_cut_exposes_rest_to_the_colour_fit(self):
        self.fit_copy_gap(cut_count=3)

    def test_hidden_copy_pixels_count_where_a_mesh_stands_in_front_of_a_copy(self):
        from r3d.fit.copies import hidden_copy_pixels
        from r3d.fitted_variant import poses_text

        copy, other = self.card(0.0, half=0.5), self.card(0.0, half=1.0)
        other.points[:, 0] += 3.0
        source = SimpleNamespace(p=np.concatenate([copy.points, other.points]),
                                 tri_v=np.concatenate([copy.tris, other.tris + len(copy.points)]))
        carved = np.arange(len(source.tri_v)) < len(copy.tris)
        meshes = (self.card(-1.0, half=0.5), self.card(1.0, half=0.5), self.card(1.0, half=0.5))
        meshes[2].points[:, 0] += 3.0
        with tempfile.TemporaryDirectory() as directory:
            poses = pathlib.Path(directory) / "poses.txt"
            poses.write_text(poses_text(64, 48, 0.62, 0.5, [[1.5, 0.0, 8.0, 0.0, 0.0, -1.0]]))
            behind, in_front, over_the_rest = hidden_copy_pixels(source, carved, meshes, poses)[:, 0]
        self.assertEqual(behind, 0.0)
        self.assertGreater(in_front, 0.0)
        self.assertEqual(over_the_rest, 0.0, "only pixels where the source shows a copy count")

    def card_in_view(self):
        """A half-unit card 3 units before a 48x40 camera: the card, its projection and its renderer."""
        import torch

        from r3d.appearance_simplify import Renderer

        card = self.card(0.0, half=0.5)
        matrix = torch.as_tensor(projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5),
                                 dtype=torch.float32, device="cuda")
        render = Renderer(card.tris, card.double, card.vertex_point, (48, 40), "cuda")
        return card, matrix, render

    def test_distance_is_the_view_axis_distance_where_drawn(self):
        import torch

        from r3d.fit.gbuffer import distance

        card, matrix, render = self.card_in_view()
        fitted, shown = distance(render, torch.as_tensor(card.points, dtype=torch.float32, device="cuda"), matrix)
        drawn = shown >= 0
        self.assertTrue(drawn.any() and not drawn.all())
        np.testing.assert_allclose(fitted[drawn].cpu().numpy(), 3.0, rtol=1e-5)
        self.assertTrue(torch.isinf(fitted[~drawn]).all())

    def test_a_pixel_normal_shorter_than_the_floor_has_a_bounded_gradient(self):
        import torch

        from r3d.appearance_simplify import NORMAL_FLOOR

        card, matrix, render = self.card_in_view()
        points = torch.as_tensor(card.points, dtype=torch.float32, device="cuda")
        # Interpolated normals of zero length, as where opposite vertex normals meet inside a triangle.
        values = torch.zeros((40, 48, 6), device="cuda", requires_grad=True)
        normal, covered = render.normals(points, matrix, [0.0, 0.0, 3.0], raster=render.raster(points, matrix),
                                         values=values)
        (normal * torch.tensor([0.3, 0.2, 0.9], device="cuda")).sum().backward()
        self.assertTrue(covered.any())
        self.assertTrue(torch.isfinite(normal).all())
        self.assertLessEqual(float(values.grad.abs().max()), 1.0 / NORMAL_FLOOR)

    def gbuffer_fit(self, rest, shown, source, carved, copy=None, **weights):
        """The rest fitted on positions alone to one view of `shown`, the mesh the reference shows: its points."""
        from r3d.appearance_simplify import Renderer, optimise
        from r3d.fit.copies import CopyCut, PlacedCopies

        size = (48, 40)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5)
        target = draw(Renderer(shown.tris, shown.double, shown.vertex_point, size, "cuda"), shown.points, shown.rgb,
                      matrix)
        cut = None if copy is None else CopyCut(copy)
        copies = None if cut is None else PlacedCopies(cut, (cut,))
        return optimise(rest, [(matrix, target)], size, steps=200, batch=1, lr_position=0.01, lr_colour=0.0,
                        laplacian=0.0, report=0, seam_margin=0, copies=copies, source=source, carved=carved,
                        **weights)[0]

    def test_the_front_term_pushes_the_rest_behind_the_copy(self):
        copy = self.card(0.0, half=1.0, rgb=0.2)
        source = SimpleNamespace(p=copy.points, tri_v=copy.tris)
        carved = np.ones(len(copy.tris), dtype=bool)
        # The rest takes the copy's colour, so the colour term alone has no reason to move it.
        points = {weight: self.gbuffer_fit(self.card(0.5, half=0.5, rgb=0.2), copy, source, carved, copy=copy,
                                           front_weight=weight)
                  for weight in (0.0, 10.0)}
        # In front means nearer than the copy's distance 3 by more than IN_FRONT of it, z above 0.3.
        self.assertGreater(points[0.0][:, 2].min(), 0.3, "the colour term alone leaves the rest in front")
        self.assertLess(points[10.0][:, 2].max(), 0.3)

    def test_the_depth_term_holds_the_rest_to_the_source_surface(self):
        surface = self.card(0.0, half=1.0)
        source = SimpleNamespace(p=surface.points, tri_v=surface.tris)
        carved = np.zeros(len(surface.tris), dtype=bool)
        # A rest the clear colour shows nowhere, so the colour term alone has no reason to move it; half an edge
        # off the surface, within the fit's MOVE_REACH.
        rest = self.card(0.25, half=0.5, rgb=0.0)
        points = {weight: self.gbuffer_fit(rest, rest, source, carved, depth_weight=weight) for weight in (0.0, 10.0)}
        np.testing.assert_allclose(points[0.0][:, 2], 0.25, err_msg="the colour term alone leaves the rest off the surface")
        self.assertLess(np.abs(points[10.0][:, 2]).max(), 0.05)

    def test_held_out_de_is_zero_against_the_meshs_own_render_and_grows_with_a_colour_shift(self):
        from r3d.appearance_simplify import Renderer, delta_e_total

        card, size = self.card(0.0, half=1.0, rgb=0.4), (48, 40)
        matrix = projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5)
        target = draw(Renderer(card.tris, card.double, card.vertex_point, size, "cuda"), card.points, card.rgb, matrix)
        total, pixels = delta_e_total(card, [(matrix, target)], size, (0.0, 0.0, 0.0))
        self.assertEqual(pixels, size[0] * size[1])
        self.assertLess(total / pixels, 0.01)
        shifted, _ = delta_e_total(card._replace(rgb=card.rgb + 0.2), [(matrix, target)], size, (0.0, 0.0, 0.0))
        self.assertGreater(shifted / pixels, 1.0)

    def test_geometry_views_push_the_rest_behind_the_copy_beside_the_surface_term(self):
        import torch

        from r3d.fit.gbuffer import reference_buffers
        from r3d.fit.geometry_views import GeometryViews

        copy = self.card(0.0, half=1.0, rgb=0.2)
        source = SimpleNamespace(p=copy.points, tri_v=copy.tris)
        carved = np.ones(len(copy.tris), dtype=bool)
        size = (48, 40)
        matrices = [torch.as_tensor(projection([0.0, 0.0, 3.0], [0.0, 0.0, -1.0], 24, 20, 0.62, 0.5),
                                    dtype=torch.float32, device="cuda")]
        views = GeometryViews([None], matrices, reference_buffers(source, carved, matrices, [size], "cuda"), size)
        # The surface term reads its own source reference every step the geometry views add their front loss.
        points = self.gbuffer_fit(self.card(0.5, half=0.5, rgb=0.2), copy, source, carved, copy=copy,
                                  front_weight=10.0, geometry_views=views, surface_weight=1e-3, surface_margin=0.25)
        self.assertLess(points[:, 2].max(), 0.3)

if __name__ == "__main__":
    unittest.main()

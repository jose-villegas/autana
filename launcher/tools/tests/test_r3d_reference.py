"""Checks the source-reference renderer on a one-triangle lit mesh: its light, its pixels and its normal buffer."""

import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "render"))

try:
    import numpy as np
    from tests import soup

    from r3d.import_settings import LIGHT_MODE_BAKED
    from r3d.geometry import corner_normals
    from r3d.light import coincident_faces
    from r3d.reference_render import covered_picture, device_picture, primary_hits, render_linear, shade_rays, trace
    from render_compare import expand_565
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402


def write_reference_tree(work, sets=None):
    """A reference set of `sets` (reference_set.fit_sets; probe faces by default) in `work`: what a fit packs,
    returned by name, beside files it leaves out."""
    from r3d import reference_set

    sets = reference_set.fit_sets() if sets is None else sets
    expected = {name: name.encode() for name in
                [poses for poses, _ in sets.training + sets.held_out]}
    for _, folder in sets.training + sets.held_out:
        for suffix in (".png", ".normal.npy"):
            name = f"{folder}/frame{suffix}"
            expected[name] = name.encode()
    for name, data in expected.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for _, folder in sets.training + sets.held_out:
        path = work / folder
        path.mkdir(exist_ok=True)
        (path / "frame.linear.npy").write_bytes(b"linear light")
    poses, folder = reference_set.HELD_OUT
    (work / poses).write_bytes(b"scoring poses")
    (work / folder).mkdir()
    (work / folder / "frame.png").write_bytes(b"scoring picture")
    return expected


class PackedReferencesTests(unittest.TestCase):
    def test_only_fit_inputs_round_trip_with_identical_bytes_despite_file_times(self):
        import os
        import tempfile
        from r3d import reference_set

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            work, unpacked = root / "source", root / "unpacked"
            work.mkdir()
            expected = write_reference_tree(work)
            sets = reference_set.fit_sets()
            packed = reference_set.pack_references(work, sets)
            self.assertEqual(reference_set.pack_references(work, sets), packed)
            for path in work.rglob("*"):
                os.utime(path, (0, 0))
            self.assertEqual(reference_set.pack_references(work, sets), packed)
            reference_set.unpack_references(packed, unpacked)
            self.assertEqual({path.relative_to(unpacked).as_posix(): path.read_bytes()
                              for path in unpacked.rglob("*") if path.is_file()}, expected)



def square(z=0.0, up=True):
    """The quad -2 < x, y < 2 at height `z`, wound to face +z, or -z when not `up`."""
    corners = [[-2.0, -2.0, z], [2.0, -2.0, z], [2.0, 2.0, z], [-2.0, 2.0, z]]
    return corners if up else corners[:1] + corners[:0:-1]


def plane_source(*quads):
    """One-material quads of two triangles each, facing +z when wound counter-clockwise seen from above, white, unlit
    by anything but the scene."""
    tris = np.array([[0, 1, 2], [0, 2, 3]])
    tri_v = np.concatenate([tris + 4 * index for index in range(len(quads))])
    source = SimpleNamespace(
        p=np.concatenate([np.array(quad, dtype=float) for quad in quads]), uv=np.zeros((4 * len(quads), 2)), tri_v=tri_v,
        tri_t=tri_v, tri_m=np.zeros(len(tri_v), dtype=int), names=["plane"], materials={"plane": {"Kd": (1.0, 1.0, 1.0)}},
        textures=[None], colors=None,
    )
    source.corner_normals = corner_normals(source.p, source.tri_v)
    source.twin = coincident_faces(source.p, source.tri_v)[0]
    source.bounce = None
    source.intersector = soup.rays(soup.Soup(source.p, source.tri_v))
    return source


def sun_scene(direction):
    settings = SimpleNamespace(double_sided=set(), seed=1)
    job = SimpleNamespace(settings=settings, bake=SimpleNamespace(ray_offset=0.01, ao=None))
    scene = SimpleNamespace(lights=[soup.sun(direction, [1.0, 1.0, 1.0], 1.0)], bake=None)
    return job, scene


LOOK_DOWN = None if np is None else np.array([0.0, 0.0, 1.0, 0.0, 0.0, -1.0])


@unittest.skipIf(np is None, "the r3d environment is not installed")
class ReferenceRenderTest(unittest.TestCase):
    @needs_llvm
    def test_main_reports_occlusion_value_error(self):
        import contextlib
        import io
        import tempfile
        from unittest.mock import patch
        from r3d import reference_render

        source = plane_source(square())
        job, scene = sun_scene([0., 0., 1.])
        job.bake.ao = SimpleNamespace(distance=1., strength=1., rays=1, indirect=False)
        scene.tonemap_white = 2.
        scene.camera = SimpleNamespace(components={"camera": SimpleNamespace(background=0)})
        message = "invalid local occlusion setting"
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()) as stderr:
            with patch.object(reference_render, 'load_scene', return_value=scene), \
                    patch.object(reference_render, 'read_poses', return_value=(1, 1, .1, .01, [LOOK_DOWN])), \
                    patch.object(reference_render, 'source_for', return_value=(source, job)), \
                    patch.object(reference_render, 'occlusion_map', side_effect=ValueError(message)) as occlusion:
                with self.assertRaises(SystemExit) as error:
                    reference_render.main(['scene', '--poses', 'poses', '--out', directory,
                                           '--samples', '1', '--occlusion'])
        self.assertEqual(error.exception.code, 2)
        self.assertIn(message, stderr.getvalue())
        occlusion.assert_called_once()

    def test_the_command_line_traces_4_rays_a_side_and_denoises_only_when_asked(self):
        # Doc figures call the command line: a scene's fit recipe that denoises its references must not reach them.
        import contextlib
        import io
        from unittest.mock import patch
        from r3d import reference_render

        scene = SimpleNamespace(camera=SimpleNamespace(components={"camera": None}), tonemap_white=1.0)
        for extra, denoise in (([], False), (['--denoise'], True)):
            with self.subTest(extra=extra), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(reference_render, 'load_scene', return_value=scene), \
                    patch.object(reference_render, 'read_poses', return_value=(1, 1, .1, .01, [None])), \
                    patch.object(reference_render, 'source_for', return_value=(None, None)), \
                    patch.object(reference_render, 'render_poses', return_value=0) as render, \
                    patch.object(reference_render.pathlib.Path, 'mkdir'):
                self.assertEqual(reference_render.main(['scene', '--poses', 'p', '--out', 'o'] + extra), 0)
            args, kwargs = render.call_args
            self.assertEqual((args[7], kwargs['denoise']), (4, denoise))

    @needs_llvm
    def test_an_unshadowed_plane_is_exact_lambert(self):
        source = plane_source(square())
        picture = render_linear(source, *sun_scene([0.0, 0.0, 1.0]), LOOK_DOWN, 1, 1, 0.1, 1)
        np.testing.assert_allclose(picture, [[[1.0, 1.0, 1.0]]], atol=1e-12, rtol=0)

    @needs_llvm
    def test_a_tilted_sun_scales_the_value_by_the_cosine_to_the_normal(self):
        source = plane_source(square())
        picture = render_linear(source, *sun_scene([0.8, 0.0, 0.6]), LOOK_DOWN, 1, 1, 0.1, 1)
        np.testing.assert_allclose(picture, [[[0.6, 0.6, 0.6]]], rtol=1e-6)  # float32 on the device

    @needs_llvm
    def test_subpixels_land_in_their_own_pixel_and_average_to_its_coverage(self):
        # The quad covers -0.5 < x < 0 and y > 0.5 of a view spanning -1..1: of the 2 x 2 pixels only the
        # top-left is reached, by its upper-right subpixel, one of its four.
        source = plane_source([[-0.5, 0.5, 0.0], [0.0, 0.5, 0.0], [0.0, 2.0, 0.0], [-0.5, 2.0, 0.0]])
        picture = render_linear(source, *sun_scene([0.0, 0.0, 1.0]), LOOK_DOWN, 2, 2, 1.0, 2)
        np.testing.assert_allclose(picture[..., 0], [[0.25, 0.0], [0.0, 0.0]], atol=1e-12, rtol=0)

    @needs_llvm
    def test_the_normal_buffer_faces_the_eye_and_is_zero_where_rays_miss(self):
        # Double-sided and wound to face away from the eye at z = 1: the buffer still turns its normal toward the eye.
        source = plane_source([[-0.5, 0.5, 0.0], [-0.5, 2.0, 0.0], [0.0, 2.0, 0.0], [0.0, 0.5, 0.0]])
        job, scene = sun_scene([0.0, 0.0, 1.0])
        job.settings.double_sided = {"plane"}
        _linear, _covered, normal = trace(source, job, scene, LOOK_DOWN, 2, 2, 1.0, 2)
        np.testing.assert_allclose(normal[0, 0], [0.0, 0.0, 1.0], atol=1e-12, rtol=0)
        np.testing.assert_allclose(normal[1], 0.0, atol=1e-12, rtol=0)

    @needs_llvm
    def test_a_single_sided_face_seen_from_behind_is_passed_as_the_device_culls_it(self):
        # Two crossing shells, as a reduced source leaves them: the eye at z = 1 meets the back of a face at z = 0.5
        # first. The device culls it and draws the floor at z = 0; double-sided, it is drawn itself.
        source = plane_source(square(0.5, up=False), square())
        job, _scene = sun_scene([0.0, 0.0, 1.0])
        _origin, _direction, locations, rays, faces, _normal, _bary, _double = primary_hits(source, job, LOOK_DOWN, 1, 1,
                                                                                            0.1, 1)
        np.testing.assert_array_equal(rays, [0])
        np.testing.assert_allclose(locations[:, 2], [0.0], atol=1e-6)
        job.settings.double_sided = {"plane"}
        locations = primary_hits(source, job, LOOK_DOWN, 1, 1, 0.1, 1)[2]
        np.testing.assert_allclose(locations[:, 2], [0.5], atol=1e-6)

    @needs_llvm
    def test_partial_source_only_uses_present_double_sided_materials(self):
        source = plane_source(square(up=False))
        job, scene = sun_scene([0., 0., 1.])
        job.settings.double_sided = {"plane", "outside crop"}
        origin, direction, _, rays, *_ = primary_hits(source, job, LOOK_DOWN, 1, 1, .1, 1)
        np.testing.assert_array_equal(rays, [0])
        np.testing.assert_array_equal(shade_rays(source, job, scene, origin, direction)[1], [1])

    @needs_llvm
    def test_parallel_rays_shade_each_hit_as_a_pose_would_and_leave_misses_zero(self):
        # Rays need no camera: three parallel rays straight down from z = 1, two over the quad (-2..2), one past it.
        source = plane_source(square())
        job, scene = sun_scene([0.8, 0.0, 0.6])
        origin = np.array([[0.0, 0.0, 1.0], [1.5, -1.5, 1.0], [3.0, 0.0, 1.0]])
        direction = np.tile([0.0, 0.0, -1.0], (3, 1))
        linear, covered, albedo, normal = shade_rays(source, job, scene, origin, direction)
        np.testing.assert_array_equal(covered, [1.0, 1.0, 0.0])
        np.testing.assert_allclose(linear, [[0.6] * 3, [0.6] * 3, [0.0] * 3], rtol=1e-6)  # float32 on the device
        np.testing.assert_allclose(albedo, [[1.0] * 3, [1.0] * 3, [0.0] * 3], atol=1e-6)
        np.testing.assert_allclose(normal, [[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0] * 3], atol=1e-12)

    @needs_llvm
    def test_a_back_face_over_its_twin_draws_the_twin(self):
        # The two sides of a thin wall share positions: whichever the tracer meets, the eye sees the front one.
        source = plane_source(square(up=False), square(), square(-1.0))
        faces = primary_hits(source, *sun_scene([0.0, 0.0, 1.0])[:1], LOOK_DOWN, 1, 1, 0.1, 1)[4]
        self.assertIn(faces[0], (2, 3))

    @needs_llvm
    def test_a_pose_at_empty_sky_is_the_scene_background_as_the_device_shows_it(self):
        source = plane_source(square())
        away = np.array([0.0, 0.0, 1.0, 0.0, 0.0, 1.0])
        linear, covered, _normal = trace(source, *sun_scene([0.0, 0.0, 1.0]), away, 3, 3, 1.0, 2)
        picture = device_picture(linear, covered, 0.35, 0x9CC0E6)
        shown = expand_565(np.full((3, 3, 3), (0x9C, 0xC0, 0xE6), dtype=np.uint8))
        np.testing.assert_array_equal(picture, shown)

    def test_a_half_covered_pixel_blends_the_mesh_with_the_background(self):
        linear, covered = np.full((1, 1, 3), 1.0), np.full((1, 1), 0.5)
        picture = device_picture(linear, covered, 0.0, 0x000000)
        np.testing.assert_array_equal(picture, expand_565(np.full((1, 1, 3), 128, dtype=np.uint8)))


@unittest.skipIf(np is None, "needs NumPy")
class RenderPosesTests(unittest.TestCase):
    @needs_llvm
    def test_render_poses_writes_what_trace_and_occlusion_map_give(self):
        import tempfile
        from r3d.reference_render import render_poses
        source = plane_source(square())
        wall = soup.box(extents=(.1, 4., 2.))
        wall.apply_translation((1.2, 0., 1.))
        mesh = soup.concatenate([soup.Soup(source.p, source.tri_v), wall])
        source.p, source.tri_v = mesh.vertices, mesh.faces
        source.tri_t = np.zeros_like(source.tri_v)
        source.tri_m = np.zeros(len(source.tri_v), dtype=int)
        source.corner_normals = corner_normals(source.p, source.tri_v)
        source.twin = coincident_faces(source.p, source.tri_v)[0]
        source.intersector = soup.rays(mesh)
        job, scene = sun_scene([0., 0., -1.])
        job.bake.ao = SimpleNamespace(distance=3., strength=.8, rays=8, indirect=True)
        scene.lights.append({"type": "ambient", "mode": LIGHT_MODE_BAKED, "color": [1., 1., 1.], "intensity": .5})
        scene.tonemap_white = 2.
        scene.camera = SimpleNamespace(components={"camera": SimpleNamespace(background=0x123456)})
        poses = [LOOK_DOWN + np.array([i * .1, 0., 0., 0., 0., 0.]) for i in range(6)]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            serial = root / "serial"
            serial.mkdir()
            render_poses(source, job, scene, poses, 8, 8, 1., 2, serial, True, True)
            from PIL import Image
            from r3d.reference_render import occlusion_map
            for index, pose in enumerate(poses):
                linear, covered, normal = trace(source, job, scene, pose, 8, 8, 1., 2)
                factor, share = occlusion_map(source, job, pose, 8, 8, 1., 2)
                self.assertLess(factor.min(), 1.)
                np.testing.assert_array_equal(np.load(serial / f'{index:04d}.linear.npy'), linear)
                np.testing.assert_array_equal(np.load(serial / f'{index:04d}.normal.npy'), normal.astype(np.float32))
                np.testing.assert_array_equal(np.load(serial / f'{index:04d}.occlusion.npy'), factor.astype(np.float32))
                background = scene.camera.components["camera"].background
                shade = np.rint(np.iinfo(np.uint8).max * factor)[..., None]
                np.testing.assert_array_equal(np.asarray(Image.open(serial / f'{index:04d}.occlusion.png')),
                                              covered_picture(shade, share, background))
                np.testing.assert_array_equal(np.asarray(Image.open(serial / f'{index:04d}.png')),
                                              device_picture(linear, covered, scene.tonemap_white, background))
                job.bake.ao, ao = None, job.bake.ao
                unoccluded = trace(source, job, scene, pose, 8, 8, 1., 2)[0]
                job.bake.ao = ao
                self.assertFalse(np.array_equal(linear, unoccluded))


@unittest.skipIf(np is None, "needs NumPy")
class PerPointDirectionsTests(unittest.TestCase):
    @needs_llvm
    def test_a_turned_frame_stays_orthonormal_about_the_normal_and_turns_a_point_alike_in_any_batch(self):
        from r3d.light import turned_frame

        rng = np.random.default_rng(0)
        points = rng.uniform(-100.0, 100.0, (64, 3))
        normals = rng.normal(size=(64, 3))
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        tu, tv = turned_frame(points, normals)
        for a, b in ((tu, tu), (tv, tv), (tu, tv), (tu, normals), (tv, normals)):
            np.testing.assert_allclose((a * b).sum(axis=1), 1.0 if a is b else 0.0, atol=1e-6)  # float32 tangents
        alone = [turned_frame(points[i:i + 1], normals[i:i + 1]) for i in (5, 40)]
        reversed_u, _ = turned_frame(points[::-1], normals[::-1])
        for i, (u, v) in zip((5, 40), alone):
            self.assertTrue(np.array_equal(u[0], tu[i]) and np.array_equal(v[0], tv[i]))
            self.assertTrue(np.array_equal(reversed_u[len(points) - 1 - i], tu[i]))

    @needs_llvm
    def test_a_device_point_turns_as_the_numpy_row_of_its_float32_coordinates(self):
        import mitsuba as mi

        from r3d.light import turned_frame
        from r3d.ray_query import rows, vectors

        rng = np.random.default_rng(1)
        points = rng.uniform(-100.0, 100.0, (64, 3)).astype(np.float32).astype(np.float64)
        normals = rng.normal(size=(64, 3))
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        host = turned_frame(points, normals)
        device = turned_frame(vectors(mi.Point3f, points), vectors(mi.Vector3f, normals))
        for want, got in zip(host, device):
            np.testing.assert_allclose(rows(got, len(points)), want, atol=1e-6)

    @needs_llvm
    def test_neighbouring_points_on_one_plane_turn_apart_where_a_fixed_frame_does_not(self):
        from r3d.light import fixed_frame, turned_frame

        points = np.array([[x, 0.0, 0.0] for x in np.linspace(0.0, 1e-3, 16)])
        up = np.tile([0.0, 0.0, 1.0], (len(points), 1))
        fixed = fixed_frame(points, up)[0]
        turned = turned_frame(points, up)[0]
        self.assertTrue(np.all(fixed == fixed[0]))
        angles = np.arctan2(turned[:, 1], turned[:, 0])
        self.assertEqual(len(np.unique(angles)), len(points))
        # Spread over the whole turn, not clustered: every quarter holds some of the angles.
        quarters = np.floor((angles + np.pi) / (np.pi / 2)).astype(int) % 4
        self.assertEqual(set(quarters), {0, 1, 2, 3})

    @needs_llvm
    def test_a_trace_turns_every_hemisphere_term_per_point(self):
        from unittest.mock import patch
        from r3d import reference_render
        from r3d.light import turned_frame

        source = plane_source(square())
        with patch.object(reference_render, "device_light", wraps=reference_render.device_light) as lit:
            trace(source, *sun_scene([0.0, 0.0, 1.0]), LOOK_DOWN, 2, 2, 0.1, 1)
        self.assertIs(lit.call_args.kwargs["frame"], turned_frame)

    @needs_llvm
    def test_a_denoised_trace_filters_the_colour_guided_by_the_albedo_and_normal_it_traced(self):
        from unittest.mock import patch
        from r3d import reference_render

        source = plane_source(square())
        job, scene = sun_scene([0.0, 0.0, 1.0])
        plain = trace(source, job, scene, LOOK_DOWN, 2, 2, 0.1, 1)
        for denoise in (False, True):
            with self.subTest(denoise=denoise), \
                    patch.object(reference_render, "denoised", side_effect=lambda c, a, n: c + 1.0) as filtered:
                linear, covered, normal = trace(source, job, scene, LOOK_DOWN, 2, 2, 0.1, 1, denoise)
                self.assertEqual(filtered.call_count, int(denoise))
                np.testing.assert_array_equal(linear, plain[0] + float(denoise))
                np.testing.assert_array_equal(normal, plain[2])
                if denoise:
                    colour, albedo, guide = filtered.call_args.args
                    np.testing.assert_array_equal(colour, plain[0])
                    np.testing.assert_allclose(albedo, 1.0, atol=1e-12)
                    np.testing.assert_array_equal(guide, plain[2])

    def test_oidn_takes_the_grain_out_of_a_flat_surface_and_keeps_its_level(self):
        from r3d.reference_render import denoised

        rng = np.random.default_rng(0)
        size = 64
        level = 0.4
        noisy = level * rng.uniform(0.5, 1.5, (size, size, 3))
        albedo = np.full((size, size, 3), 0.8)
        normal = np.tile([0.0, 0.0, 1.0], (size, size, 1))
        clean = denoised(noisy, albedo, normal)
        self.assertEqual(clean.dtype, np.float64)
        self.assertLess(clean.std(), noisy.std() / 4)
        self.assertAlmostEqual(clean.mean(), noisy.mean(), delta=0.02 * level)


@unittest.skipIf(np is None, "needs NumPy")
class ReferenceSetTests(unittest.TestCase):
    @needs_llvm
    def test_render_sets_writes_the_files_main_writes_for_each_pose_file_with_normals(self):
        import contextlib
        import io
        import tempfile
        from unittest.mock import patch
        from r3d import process_budget as budget, reference_render
        from r3d.fitted_variant import ReferenceInputs, poses_text

        size, lens, near = 8, 1., .01
        source = plane_source(square())
        job, scene = sun_scene([0., 0., 1.])
        scene.tonemap_white = 2.
        background = SimpleNamespace(background=0x123456)
        scene.camera = SimpleNamespace(components={"camera": background})
        inputs = ReferenceInputs(settings=job.settings, bake=job.bake, lights=scene.lights, indirect=None,
                                 tonemap_white=scene.tonemap_white, camera=background, region=None, samples=4, denoise=False,
                                 probes=None)
        shifts = ([0.], [.5], [-.5, 1.])
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            files = []
            for index, shift in enumerate(shifts):
                poses = [(LOOK_DOWN + np.array([x, 0., 0., 0., 0., 0.])).tolist() for x in shift]
                files.append(root / f"poses{index}.txt")
                files[-1].write_text(poses_text(size, size, lens, near, poses))
            together = [(file, root / "together" / file.stem) for file in files]
            # One worker, whatever this host's memory and cores: the pool's budget reads /proc.
            with contextlib.ExitStack() as stack:
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stack.enter_context(patch.object(budget, "task_reservation", return_value=None))
                stack.enter_context(patch.object(budget, "available_bytes", return_value=(1 << 60,) * 3))
                stack.enter_context(patch.object(budget, "cores_available", return_value=1))
                stack.enter_context(patch.object(budget, "worker_capacity", return_value=1))
                with patch.object(reference_render, "lit_source", return_value=source):
                    reference_render.render_sets(inputs, together)
                stack.enter_context(patch.object(reference_render, "load_scene", return_value=scene))
                stack.enter_context(patch.object(reference_render, "source_for", return_value=(source, job)))
                for file in files:
                    reference_render.main(["scene", "--poses", str(file), "--out", str(root / "alone" / file.stem),
                                           "--normals"])
            for file in files:
                names = sorted(path.name for path in (root / "alone" / file.stem).iterdir())
                self.assertTrue(any(name.endswith(".normal.npy") for name in names), "main wrote normals")
                self.assertTrue(any(name.endswith(".png") for name in names))
                self.assertEqual(sorted(path.name for path in (root / "together" / file.stem).iterdir()), names)
                for name in names:
                    self.assertEqual((root / "together" / file.stem / name).read_bytes(),
                                     (root / "alone" / file.stem / name).read_bytes(), name)


@unittest.skipIf(np is None, "needs NumPy")
class BounceReferenceTests(unittest.TestCase):
    class Constant:
        def device_bounce(self, points, normals, ray_offset, side, frame):
            import drjit as dr
            import mitsuba as mi

            return dr.full(mi.Color3f, 0.25, dr.width(points))

    @needs_llvm
    def test_the_reference_adds_the_bounce_to_each_hit(self):
        source = plane_source(square())
        without = render_linear(source, *sun_scene([0., 0., 1.]), LOOK_DOWN, 1, 1, 0.1, 1)
        source.bounce = self.Constant()
        job, scene = sun_scene([0., 0., 1.])
        for intensity in (1.0, 2.0):
            scene.indirect = SimpleNamespace(intensity=intensity)
            with_bounce = render_linear(source, job, scene, LOOK_DOWN, 1, 1, 0.1, 1)
            np.testing.assert_allclose(with_bounce - without, 0.25 * intensity, atol=1e-12)

    def test_render_poses_reports_each_pose_in_order_and_returns_the_peak_pss(self):
        from unittest.mock import patch
        from r3d import reference_render as reference
        from r3d import worker_pool as budget
        done = []
        with patch.object(reference, 'write_pose') as write, patch.object(budget, 'pss_bytes', side_effect=[20, 30, 10]):
            peak = reference.render_poses(None, None, None, ['a', 'b', 'c'], 8, 8, 1., 1, '.', done=done.append)
        self.assertEqual(peak, 30)
        self.assertEqual(done, [0, 1, 2])
        self.assertEqual([call.args[-2:] for call in write.call_args_list], [(0, 'a'), (1, 'b'), (2, 'c')])

    def test_a_reference_set_traces_at_its_inputs_samples_and_denoising(self):
        for denoise in (False, True):
            with self.subTest(denoise=denoise):
                render_poses = render_one_set(None, samples=3, denoise=denoise, lit_source={"return_value": object()})["render_poses"]
                args, kwargs = render_poses.call_args
                self.assertEqual((args[7], kwargs["denoise"]), (3, denoise))


def render_one_set(job, samples=1, denoise=False, **patches):
    """`reference_render.render_sets` over one look-down pose of `job`, with each named attribute of reference_render
    patched by its keyword arguments (render_poses returns no work unless given), the inputs tracing at `samples`
    with `denoise`; returns the patches by name."""
    import contextlib
    import io
    import tempfile
    from unittest.mock import patch
    from r3d import reference_render
    from r3d.fitted_variant import poses_text

    patches.setdefault("render_poses", {"return_value": 0})
    inputs = SimpleNamespace(job=lambda: job, scene=lambda: None, samples=samples, denoise=denoise)
    with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
        poses = pathlib.Path(directory) / "poses.txt"
        poses.write_text(poses_text(2, 2, 1.0, 0.01, [LOOK_DOWN.tolist()]))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        mocks = {name: stack.enter_context(patch.object(reference_render, name, **kwargs))
                 for name, kwargs in patches.items()}
        reference_render.render_sets(inputs, [(poses, pathlib.Path(directory) / "out")])
    return mocks


@unittest.skipIf(np is None, "needs NumPy")
class PoseStoreTests(unittest.TestCase):
    """A set traces only the poses its pose store lacks; a pose whose text changes is traced again, alone."""

    def test_reference_hides_only_the_material_matches_left_after_windows(self):
        from unittest.mock import patch
        from r3d import reference_render

        selection = object(), object()
        inputs = SimpleNamespace(job=lambda: None, scene=lambda: None, samples=1, denoise=False,
                                 window_selection=selection)
        plan = (None, None, [None], [0], [LOOK_DOWN], (2, 2, 1.))
        matches = ({"material": "rail"},)
        with (patch("r3d.mesh_import.bake_geometry", return_value=SimpleNamespace(card_matches=matches)) as bake,
              patch.object(reference_render, "reference_source") as source,
              patch.object(reference_render, "render_poses", return_value=0)):
            reference_render.trace_here(inputs, [plan], None)
            bake.assert_called_once_with(*selection, carve=True, capture=False)
            source.assert_called_once_with(None, None, hidden_cards=matches)
            reference_render.trace_here(inputs, [plan], None, hidden_cards=())
            bake.assert_called_once()
            self.assertEqual(source.call_args.kwargs["hidden_cards"], ())

    def render(self, poses_text, cache, out, key="render", store=True, trace_key=None, crossed=()):
        """render_sets of one poses file holding `poses_text` with a PoseStore under `key` (none unless `store`);
        returns the poses traced, each of which told progress once. A traced pose's files hold its pose line, so a
        set shows which pose each index got."""
        import contextlib
        import io
        from unittest.mock import patch
        from bake import produce
        from r3d import reference_render

        traced, told = [], []

        def fake_render(source, job, scene, poses, width, height, lens, samples, target, normals=False, done=None,
                        denoise=False):
            for index, pose in enumerate(poses):
                traced.append(list(pose))
                for suffix in reference_render.POSE_SUFFIXES:
                    (target / f"{index:04d}{suffix}").write_text(repr([float(value) for value in pose]))
                done(index)
            return 0

        poses = out.parent / f"{out.name}.txt"
        poses.write_text(poses_text)
        inputs = SimpleNamespace(job=lambda: None, scene=lambda: None, samples=1, denoise=False)
        with patch.object(reference_render, "lit_source", return_value=object()), \
                patch.object(reference_render, "crossed_faces", side_effect=lambda _source, _job, pose, *_: np.array(
                    crossed if pose[2] == 1 else [], int)), \
                patch.object(reference_render, "render_poses", side_effect=fake_render), \
                patch.object(reference_render, "reference_variant", return_value="cuda_ad_rgb"), \
                patch.object(produce.keys, "gpu_name", return_value="GPU"), \
                patch.object(produce.keys, "gpu_driver", return_value="1.0"), \
                contextlib.redirect_stdout(io.StringIO()):
            reference_render.render_sets(inputs, [(poses, out)], 
                                         store=produce.PoseStore(cache, key, trace_key) if store else None,
                                         progress=lambda: told.append(1))
        self.assertEqual(len(told), len(traced), "each traced pose is progress for the stage's guard")
        return traced

    def test_a_changed_pose_is_traced_again_and_the_rest_come_from_the_store(self):
        import tempfile
        from r3d.fitted_variant import poses_text
        from r3d.reference_render import POSE_SUFFIXES

        poses = [[0.0, 0.0, float(z), 0.0, 0.0, -1.0] for z in (1, 2, 3)]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            cache = root / "cache"
            self.assertEqual(self.render(poses_text(4, 4, 1.0, 0.01, poses), cache, root / "first"), poses)
            moved = poses[:1] + [[0.0, 0.0, 9.0, 0.0, 0.0, -1.0]] + poses[2:]
            self.assertEqual(self.render(poses_text(4, 4, 1.0, 0.01, moved), cache, root / "second"), [moved[1]])
            for index, pose in enumerate(moved):
                for suffix in POSE_SUFFIXES:
                    self.assertEqual((root / "second" / f"{index:04d}{suffix}").read_text(), repr(pose))
            self.assertFalse((root / "second" / ".tracing").exists())
            self.assertEqual(self.render(poses_text(4, 4, 1.0, 0.01, moved), cache, root / "third"), [],
                             "every pose is held")
            self.assertEqual(len(self.render(poses_text(4, 4, 1.0, 0.01, moved), cache, root / "fourth", key="other")),
                             3, "another render key traces every pose")
            self.assertEqual(len(self.render(poses_text(8, 4, 1.0, 0.01, moved), cache, root / "fifth")), 3,
                             "another pose size traces every pose")
            self.assertEqual(len(self.render(poses_text(4, 4, 1.0, 0.01, moved), cache, root / "sixth", store=False)),
                             3,
                             "without a store every pose is traced, each telling progress")


    def test_another_card_choice_traces_only_the_poses_whose_rays_cross_other_faces(self):
        import tempfile
        from r3d.fitted_variant import poses_text
        from r3d.reference_render import POSE_SUFFIXES

        poses = [[0.0, 0.0, float(z), 0.0, 0.0, -1.0] for z in (1, 2, 3)]
        text = poses_text(4, 4, 1.0, 0.01, poses)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            def traced(name, key, crossed, trace_key="trace"):
                found = self.render(text, root / "cache", root / name, key=key, trace_key=trace_key, crossed=crossed)
                for index, pose in enumerate(poses):
                    for suffix in POSE_SUFFIXES:
                        self.assertEqual((root / name / f"{index:04d}{suffix}").read_text(), repr(pose))
                return found

            self.assertEqual(traced("first", "cards", [4]), poses)
            self.assertEqual(traced("repriced", "other cards", [4]), [])
            self.assertEqual(traced("recarded", "more cards", [4, 5]), poses[:1])
            self.assertEqual(traced("resourced", "moved", [4], trace_key="another source"), poses)


# A floor and a wall in OBJ: a scene a spawned worker loads from its file.
WALL_OBJ = """mtllib box.mtl
v -2 -2 0
v 2 -2 0
v 2 2 0
v -2 2 0
v 1 -2 0
v 1 2 0
v 1 2 2
v 1 -2 2
vt 0 0
usemtl white
f 1/1 2/1 3/1
f 1/1 3/1 4/1
f 5/1 6/1 7/1
f 5/1 7/1 8/1
"""


@unittest.skipIf(np is None, "needs NumPy")
@unittest.skipIf(np is None, "needs NumPy")
class RepeatTests(unittest.TestCase):
    """A reference set is the fit's target, and a fit magnifies a one-pixel change into a different mesh, so the set
    must repeat byte for byte however often its scene is built (ray_query.py: OptiX may build a different tree)."""

    @needs_llvm
    @needs_llvm
    def test_a_reference_repeats_byte_for_byte_from_a_scene_built_again(self):
        from r3d.path_bake import PathLight
        from r3d.ray_query import RayQuery
        from tests.test_r3d_path_bake import SKY, SUN, corridor

        job = SimpleNamespace(settings=SimpleNamespace(double_sided=set()), bake=SimpleNamespace(ray_offset=0.01, ao=None))
        scene = SimpleNamespace(lights=[SUN, SKY], indirect=SimpleNamespace(intensity=1.0))
        poses = ([30.0, 20.0, 0.0, -0.3, -0.4, 0.0], [60.0, 5.0, 20.0, -1.0, -0.1, -0.3], [5.0, 40.0, -30.0, 0.2, -1.0, 0.4])
        renders = []
        for _ in range(2):
            source = corridor()
            source.twin = coincident_faces(source.p, source.tri_v)[0]
            source.intersector = RayQuery(source.p, source.tri_v)
            source.bounce = PathLight(source, [SUN, SKY], set(), SimpleNamespace(bounces=2, rays=32), 1.0)
            renders.append(np.stack([render_linear(source, job, scene, np.array(pose), 16, 12, 0.6, 2) for pose in poses]))
        self.assertGreater(renders[0].mean(), 0.0, "the poses see lit surfaces")
        self.assertEqual(renders[0].tobytes(), renders[1].tobytes())

    @needs_llvm
    def test_the_crossed_faces_settle_the_picture_whatever_else_is_hidden(self):
        from r3d.ray_query import RayQuery
        from r3d.reference_render import crossed_faces, trace
        from tests.test_r3d_path_bake import SKY, SUN, corridor

        source = corridor()
        source.twin = coincident_faces(source.p, source.tri_v)[0]
        source.intersector = RayQuery(source.p, source.tri_v)
        source.bounce = None
        job = SimpleNamespace(settings=SimpleNamespace(double_sided=set()), bake=SimpleNamespace(ray_offset=0.01, ao=None))
        scene = SimpleNamespace(lights=[SUN, SKY], indirect=SimpleNamespace(intensity=1.0))
        view = np.array([30.0, 20.0, 0.0, -0.3, -0.4, 0.0]), 16, 12, 0.6, 2

        def look(hidden):
            source.camera_hidden = hidden
            crossed = crossed_faces(source, job, *view)
            self.assertIs(source.camera_hidden, hidden)
            return crossed, trace(source, job, scene, *view)[0]

        faces = np.arange(len(source.tri_v))
        pictures = {}
        for seed in range(12):
            hidden = np.random.default_rng(seed).random(len(faces)) < .5
            crossed, picture = look(hidden)
            self.assertTrue(hidden[crossed].all())
            again, alone = look(np.isin(faces, crossed))
            np.testing.assert_array_equal(again, crossed)
            np.testing.assert_array_equal(alone, picture)
            pictures.setdefault(crossed.tobytes(), picture)
            np.testing.assert_array_equal(pictures[crossed.tobytes()], picture)
        self.assertGreater(len(pictures), 1, "some choice changes what the pose sees")

    def test_a_set_traces_its_rays_and_bounced_light_on_the_reference_variant(self):
        from tests.test_r3d_path_bake import corridor

        def variant_of(call, at):
            args, kwargs = call
            return kwargs.get("variant", args[at] if len(args) > at else None)

        job = SimpleNamespace(settings=SimpleNamespace(alpha_keep=None, cards=None))
        mocks = render_one_set(job, load_source={"return_value": corridor()}, RayQuery={}, path_light_for={},
                               reference_variant={"return_value": "cuda_ad_rgb"})
        self.assertEqual(variant_of(mocks["RayQuery"].call_args, 2), "cuda_ad_rgb")
        self.assertEqual(variant_of(mocks["path_light_for"].call_args, 3), "cuda_ad_rgb")

    def test_the_reference_variant_is_the_fastest_this_machine_traces_on_else_the_bake_variant(self):
        from unittest.mock import patch
        from r3d import mitsuba_reference, ray_query
        from r3d import reference_render as reference
        for found, expected in (("cuda_ad_rgb", "cuda_ad_rgb"), ("scalar_rgb", ray_query.VARIANT), (None, ray_query.VARIANT)):
            reference.reference_variant.cache_clear()
            self.addCleanup(reference.reference_variant.cache_clear)
            with self.subTest(found=found), \
                    patch.object(mitsuba_reference, "import_mitsuba",
                                 return_value=found and SimpleNamespace(variant=lambda: None)), \
                    patch.object(mitsuba_reference, "default_variant", return_value=found):
                self.assertEqual(reference.reference_variant(), expected)

    def test_the_bounced_light_cache_is_dropped_even_when_a_pose_fails(self):
        import contextlib
        from r3d import mesh_source

        self.addCleanup(mesh_source.PATH_LIGHTS.clear)
        for failure in (None, RuntimeError("pose failed")):
            mesh_source.PATH_LIGHTS["cached"] = object()
            raised = contextlib.nullcontext() if failure is None else self.assertRaisesRegex(RuntimeError, "pose failed")
            with raised:
                render_one_set(None, lit_source={"return_value": object()},
                               render_poses={"side_effect": failure, "return_value": 0})
            self.assertEqual(mesh_source.PATH_LIGHTS, {}, failure)


if __name__ == "__main__":
    unittest.main()

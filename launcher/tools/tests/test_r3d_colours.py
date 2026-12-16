"""The colours stage: pictures drawn from known colours give those colours back, with the texture in place, on every
level and in every colour set, and nothing else of the bundle changes."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from asset.asset_pack import build_pack, parse_pack  # noqa: E402
from r3d import lcol_asset, mesh_bundle  # noqa: E402
from r3d.colours import colour_solve, colours_stage, stored_colours, texture_gain  # noqa: E402
from r3d.curves import curve_format  # noqa: E402
from r3d.curves.curve_asset import write_curves  # noqa: E402
from r3d.curves.curve_fit import Curve  # noqa: E402
from r3d.fit.copies import placed_curves  # noqa: E402
from r3d.lit_mesh import build_lit_mesh, bundle_entries, finest, read_bundle_mesh  # noqa: E402
from r3d.lod.bake_levels import bake_lit_mesh  # noqa: E402
from r3d.poses import camera_rays  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.reference_set import fit_sets, poses_text  # noqa: E402
from r3d.texture import texture_asset as ltex, uv_transfer as luvs  # noqa: E402
from r3d.texture.pattern import RANGE_ONE, Pattern, pack_pattern  # noqa: E402
from r3d_env import needs_llvm  # noqa: E402

REST, COPY = "rest", "panel"
HALF = 5.0       # the rest is a square of this half side at z = 0, seen from above
GRID = 24        # its quads along a side: enough triangles for levels
SEEN = 3.0       # every view shows the rest out to here
COPY_HALF, COPY_Z = 0.6, 1.0
COPY_PLACES = ((-1.5, 0.0), (1.5, 0.0))
COPY_COLOURS = ((200.0, 70.0, 60.0), (50.0, 80.0, 190.0))
SIZE, LENS, EYE_Z = 96, 0.8, 5.0
EYES = ((0.0, 0.0), (0.3, -0.2), (-0.25, 0.35))
TEXTURE_SIDE = 16
PALETTE = ((176, 160, 144), (80, 96, 112))
REACH = (34, 32, 48)
FITTED = 128
CURVE_SHOWN = (255.0, 230.0, 0.0)
CURVE = Curve(np.array([[-HALF, 2.0, 1.0], [HALF, 2.0, 1.0]]), np.full(2, 0.15), np.tile([1.0, 0.8, 0.0], (2, 1)))
SKY_X, SKY = 2.4, (150.0, 190.0, 230.0)  # past here the references show sky, where the fitted mesh still has surface
# Display steps of 255, and a pull to the fitted colours weak enough that the rows reach their own within them.
CLOSE = 5.0
WEAK_PRIOR = 0.01


def square(half, count):
    """A square of count x count quads facing +z: its points and triangles."""
    axis = np.linspace(-half, half, count + 1)
    x, y = np.meshgrid(axis, axis)
    points = np.stack([x.ravel(), y.ravel(), np.zeros(x.size)], axis=1)
    first = (np.arange(count)[:, None] * (count + 1) + np.arange(count)).ravel()
    return points, np.concatenate([np.stack([first, first + 1, first + count + 2], axis=1),
                                   np.stack([first, first + count + 2, first + count + 1], axis=1)])


def rest_colour(x, y):
    """The rest's true colours: linear across it, so any triangulation of the square draws them exactly."""
    return np.stack([100 + 12 * x, 110 + 10 * y, 90 - 8 * x + 6 * y], axis=-1)


def texel_factor(x, y):
    """The checker's factor at a point of the rest."""
    cell = np.floor((np.stack([x, y]) + HALF) / (2 * HALF) * TEXTURE_SIDE).astype(int)
    return np.array(PALETTE)[cell.sum(axis=0) % 2] * REACH / (ltex.BYTE_MAX * RANGE_ONE)


def picture(eye, textured):
    """(pixels, normals) a view from `eye` shows, worked out from the planes alone."""
    origin, direction = camera_rays(SIZE, SIZE, LENS, (*eye, EYE_Z), (0.0, 0.0, -1.0), 1)

    def meets(z):
        return (origin + direction * ((z - origin[:, 2]) / direction[:, 2])[:, None])[:, :2]

    x, y = meets(0.0).T
    drawn = x < 0 if textured == "left" else np.full(len(x), bool(textured))
    shown = rest_colour(x, y) * np.where(drawn[:, None], texel_factor(x, y), 1.0)
    for place, colour in zip(COPY_PLACES, COPY_COLOURS):
        shown[(np.abs(meets(COPY_Z) - place) < COPY_HALF).all(axis=1)] = colour
    normal = np.tile([0.0, 0.0, 1.0], (SIZE * SIZE, 1))
    tube = placed_curves([CURVE], False)
    shown[RayQuery(tube.points, tube.tris).first_hits(origin, direction)[0]] = CURVE_SHOWN
    sky = x > SKY_X
    shown[sky], normal[sky] = SKY, 0.0
    return (np.clip(np.rint(shown), 0, 255).astype(np.uint8).reshape(SIZE, SIZE, 3),
            normal.reshape(SIZE, SIZE, 3).astype(np.float32))


def fitted_bundle():
    """The rest with levels and two copies of one shape in two colour sets, every colour the same grey."""
    points, tris = square(HALF, GRID)
    entries = bundle_entries(REST, build_lit_mesh(points, np.full(points.shape, FITTED), tris, np.zeros(len(tris)),
                                                  mesh_builder=bake_lit_mesh))
    scale = read_bundle_mesh(entries, REST).position_scale
    entries.append((REST + curve_format.NAME_SUFFIX, curve_format.TYPE, write_curves([CURVE], scale)))
    points, tris = square(COPY_HALF, 1)
    entries += bundle_entries(COPY, build_lit_mesh(points, np.full(points.shape, FITTED), tris, np.zeros(len(tris)),
                                                   colourless=True))
    grey = bytes([FITTED]) * (lcol_asset.STRIDES[lcol_asset.RGB888] * len(points))
    entries.append((lcol_asset.name_for_mesh(COPY), lcol_asset.TYPE,
                    lcol_asset.encode(lcol_asset.RGB888, len(points), 0, [grey] * len(COPY_PLACES))))
    copies = [dict(name=f"panel_{k}", mesh=COPY, colour_set=k, matrix=np.eye(3).tolist(), position=[x, y, COPY_Z],
                   owner="mesh", first=f"panel_{k}", source=f"panel_{k}", match=dict(material="panel"))
              for k, (x, y) in enumerate(COPY_PLACES)]
    return mesh_bundle.encode(entries, copies)


def checker_pack(bundle, halves=False):
    """The texture pack that draws the checker over the whole rest, with `halves` as two materials that meet at x 0."""
    mesh = read_bundle_mesh(mesh_bundle.decode(bundle)[0], REST)
    texels = (mesh.pos[:, :2] / mesh.position_scale + HALF) / (2 * HALF) * TEXTURE_SIDE
    pages = np.array([halves and mesh.pos[first:first + count, 0].mean() > 0 for first, count, *_ in mesh.clusters],
                     dtype=int)
    uvs = luvs.card_luvs(mesh, np.rint(texels * (1 << luvs.UV_SHIFT)), pages)
    rows = (np.add.outer(np.arange(TEXTURE_SIDE), np.arange(TEXTURE_SIDE)) % 2).tolist()
    indexed = ltex.Indexed((FITTED,) * 3, [*PALETTE, *[PALETTE[0]] * (ltex.COLOURS - len(PALETTE))], [rows])
    entry = pack_pattern(Pattern(indexed, REACH))
    return build_pack([(luvs.name_for_mesh(REST), luvs.TYPE, luvs.pack_luvs(uvs)),
                       *((luvs.texture_name(REST, k), ltex.TYPE, entry) for k in range(uvs.material_count))])


def write_references(folder, textured):
    from PIL import Image

    (poses, pictures), = fit_sets().training
    (folder / poses).write_text(poses_text(SIZE, SIZE, LENS, 0.1, [(*eye, EYE_Z, 0.0, 0.0, -1.0) for eye in EYES]))
    (folder / pictures).mkdir()
    for index, eye in enumerate(EYES):
        pixels, normals = picture(eye, textured)
        Image.fromarray(pixels).save(folder / pictures / f"{index:04d}.png")
        np.save(folder / pictures / f"{index:04d}.normal.npy", normals)


def solved(textured):
    """(the fitted bundle, the stage's bundle)."""
    bundle = fitted_bundle()
    with tempfile.TemporaryDirectory() as work, mock.patch.object(colours_stage, "log"), \
            mock.patch.object(colour_solve, "PRIOR_PIXELS", WEAK_PRIOR):
        write_references(pathlib.Path(work), textured)
        return bundle, colours_stage.colours(bundle, work, checker_pack(bundle) if textured else None)



@needs_llvm
class MipTests(unittest.TestCase):
    def test_a_pixel_reads_the_level_the_board_picks(self):
        # One texel a unit, seen straight on: the board takes level 1 once its pixel, half a reference one, covers two.
        texels_a_pixel = 2 * LENS / SIZE
        limit = 4 / texels_a_pixel
        points = np.array([[-1.0, -1.0, 0.0], [3.0, -1.0, 0.0], [-1.0, 3.0, 0.0]]) * 2 * limit
        tris = np.array([[0, 1, 2]])
        cut = colour_solve.Cut(points, tris, np.array([[0.0, 0.0, 1.0]]), np.zeros(1, dtype=bool),
                               np.zeros((2, 1, 3), dtype=int), points[tris][..., :2], np.zeros(1, dtype=int),
                               np.ones(1, dtype=bool))
        levels = [[np.full((8, 8, 3), 10, np.uint8), np.full((4, 4, 3), 20, np.uint8)]]
        blank = np.zeros((SIZE, SIZE, 3))
        for height, texel in ((0.98 * limit, 10), (1.02 * limit, 20)):
            with self.subTest(level=texel):
                view = (SIZE, SIZE, LENS, (0.0, 0.0, height, 0.0, 0.0, -1.0), blank.astype(np.uint8), blank)
                np.testing.assert_array_equal(colour_solve.cut_pixels(cut, levels, [view]).pattern, texel)


@needs_llvm
class ColoursStageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before, cls.after = solved(textured=True)

    def seen_rows(self, bundle):
        """(mesh, the rows every view shows, their true colours)."""
        mesh = read_bundle_mesh(mesh_bundle.decode(bundle)[0], REST)
        x, y, _ = (mesh.pos / mesh.position_scale).T
        # A row under a copy is seen by no view.
        hidden = np.any([np.maximum(np.abs(x - px), np.abs(y - py)) < 2 * COPY_HALF for px, py in COPY_PLACES], axis=0)
        return mesh, (np.maximum(np.abs(x), np.abs(y)) < SEEN) & (x < SKY_X) & ~hidden, rest_colour(x, y)

    def assert_rest_colours(self, bundle):
        mesh, seen, truth = self.seen_rows(bundle)
        level = np.empty(len(mesh.pos), dtype=bool)
        for (vbase, count, *_), fine in zip(mesh.clusters, finest(mesh)):
            level[vbase:vbase + count] = fine
        for name, rows in (("finest", seen & level), ("coarser", seen & ~level)):
            with self.subTest(level=name):
                self.assertTrue(rows.any())
                self.assertLess(np.abs(mesh.rgb[rows] - truth[rows]).max(), CLOSE)

    def test_textured_rows_of_every_level_take_the_colours_the_references_were_drawn_from(self):
        self.assert_rest_colours(self.after)

    def test_a_surface_over_the_references_sky_does_not_take_its_colour(self):
        mesh = read_bundle_mesh(mesh_bundle.decode(self.after)[0], REST)
        x, y, _ = (mesh.pos / mesh.position_scale).T
        level = np.repeat(finest(mesh), [row[1] for row in mesh.clusters])
        over = level & (x > SKY_X + 2 * HALF / GRID) & (x < SEEN) & (np.abs(y) < SEEN)
        self.assertTrue(over.any())
        np.testing.assert_array_equal(mesh.rgb[over], FITTED)

    def test_a_renderer_without_textures_solves_too(self):
        self.assert_rest_colours(solved(textured=False)[1])

    def test_each_colour_set_of_a_copied_shape_takes_its_own_colours(self):
        entry = parse_pack(self.after)[lcol_asset.name_for_mesh(COPY)][1]
        encoding, _, _, sets = lcol_asset.decode(entry)
        for rows, colour in zip(sets, COPY_COLOURS):
            self.assertLess(np.abs(lcol_asset.unpack_rows(encoding, rows) - np.array(colour)).max(), CLOSE)

    def test_only_colours_change(self):
        before, after = parse_pack(self.before), parse_pack(self.after)
        self.assertEqual(list(before), list(after))
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual(changed, {REST, lcol_asset.name_for_mesh(COPY)})
        old, new = (read_bundle_mesh(mesh_bundle.decode(bundle)[0], REST) for bundle in (self.before, self.after))
        np.testing.assert_array_equal(old.pos, new.pos)
        np.testing.assert_array_equal(old.tris, new.tris)
        self.assertEqual(len(self.before), len(self.after))


class TextureGainTests(unittest.TestCase):
    """The checker drawn as two materials, one on each half of the rest."""

    def gains(self, textured):
        bundle = fitted_bundle()
        with tempfile.TemporaryDirectory() as work, mock.patch.object(colour_solve, "PRIOR_PIXELS", WEAK_PRIOR):
            write_references(pathlib.Path(work), textured)
            return texture_gain.texture_gains(bundle, checker_pack(bundle, halves=True), work, 2).sum(axis=0)

    def test_a_texture_gains_where_the_references_show_its_pattern_and_loses_where_they_do_not(self):
        left, right = self.gains("left")
        self.assertGreater(left, 0)
        self.assertLess(right, 0)

    def test_a_material_no_view_shows_gains_nothing(self):
        bundle = fitted_bundle()
        with tempfile.TemporaryDirectory() as work:
            write_references(pathlib.Path(work), True)
            gains = texture_gain.texture_gains(bundle, checker_pack(bundle), work, 1)
            self.assertEqual(gains.shape, (len(EYES), 1))
            (pathlib.Path(work) / fit_sets().training[0][0]).write_text(
                poses_text(SIZE, SIZE, LENS, 0.1, [(*eye, EYE_Z, 0.0, 0.0, 1.0) for eye in EYES]))
            self.assertEqual(texture_gain.texture_gains(bundle, checker_pack(bundle), work, 1).tolist(),
                             [[0.0]] * len(EYES))


class StoredColoursTests(unittest.TestCase):
    def test_every_cut_is_the_whole_surface_and_each_cluster_counts_in_one(self):
        mesh = read_bundle_mesh(mesh_bundle.decode(fitted_bundle())[0], REST)
        cuts = stored_colours.covering_cuts(mesh)
        self.assertFalse(finest(mesh).all(), "the fixture has no coarser level")
        self.assertGreater(len(cuts), 1)
        np.testing.assert_array_equal(np.sum([first for _, first in cuts], axis=0), 1)
        tops = mesh.pos / mesh.position_scale
        cluster = np.repeat(np.arange(len(mesh.clusters)), [row[3] for row in mesh.clusters])
        for drawn, first in cuts:
            self.assertFalse((first & ~drawn).any())
            a, b, c = tops[mesh.tris[drawn[cluster]]].transpose(1, 0, 2)
            self.assertAlmostEqual(np.cross(b - a, c - a)[:, 2].sum() / 2, (2 * HALF) ** 2, delta=1.0)

    def test_writing_back_the_stored_colours_keeps_the_bytes(self):
        bundle = fitted_bundle()
        stored = stored_colours.stored_colours(bundle)
        self.assertEqual(stored_colours.with_colours(stored, stored.rgb), bundle)

    def test_a_row_no_pixel_shows_keeps_its_colour(self):
        cut = colour_solve.Cut(np.eye(3), np.array([[0, 1, 2]]), np.zeros((1, 3)), np.zeros(1, dtype=bool),
                               np.array([[[0, 1, 2]], [[0, 1, 2]]]), np.zeros((1, 3, 2)), np.array([-1]),
                               np.ones(1, dtype=bool))
        rgb = np.array([[10.0] * 3, [20.0] * 3, [30.0] * 3, [40.0] * 3])
        pixels = colour_solve.Pixels(np.zeros(3, dtype=np.int32), np.eye(3, 2, dtype=np.float32),
                                     np.ones((3, 3), dtype=np.float32), np.full((3, 3), 90, np.uint8),
                                     np.ones(3, dtype=np.float32), np.arange(3))
        out = colour_solve.solve(rgb, [cut], [pixels])
        np.testing.assert_allclose(out[3], 40.0)
        # One pixel each against the pull's: solved, but held near the fitted colours.
        self.assertTrue(((out[:3] > rgb[:3]) & (out[:3] < 50)).all())


if __name__ == "__main__":
    unittest.main()

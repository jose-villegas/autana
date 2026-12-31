"""What an object becomes in a bake depends on the object, what stands near it and the camera region, never on how large
the rest of the scene is. Each kind of object is decided alone and again inside a far larger scene."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.cards import CARD_AREA_COST, CARD_EPSILON, CARD_SPILL_MAX, clumps, decide, emit  # noqa: E402
from r3d.cards.volume import card_prediction  # noqa: E402
from r3d.obj import Texture  # noqa: E402
from r3d.texture.uv_transfer import UV_SHIFT  # noqa: E402
from r3d.views import probes  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402
from tests.test_r3d_clumps import leaves, source  # noqa: E402

NEAR = 0.5
NAMES = "object", "other"


def box(low, high):
    """A closed box whose faces look outward."""
    corners = np.array([[x, y, z] for x in (low, high) for y in (low, high) for z in (low, high)], float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return corners, np.array([tri for a, b, c, d in quads for tri in ((a, b, c), (a, c, d))])


def region(side):
    return (-side / 2,) * 3, (side / 2,) * 3


# The object of a kind stands at the origin, whole in the small region with every eye that looks at it.
SMALL, LARGE = region(800.0), region(8000.0)
FAR = [(corners + centre, tris, 1) for corners, tris in (box(-300.0, 300.0),)
       for centre in ([2000.0, 0, 0], [-2000.0, 0, 0], [0, 0, 2000.0])]
# A far object of the same material, of another shape.
FAR_SAME = leaves(700, size=1.4, seed=9)
FAR_SAME = FAR_SAME[0] + [0, 0, -2000.0], FAR_SAME[1], 0


def scene(camera_region):
    camera = SimpleNamespace(components={"camera": SimpleNamespace(near_z=NEAR)})
    return SimpleNamespace(camera=camera, region=camera_region)


def carded(objects, camera_region, textures=(None, None), uv=None):
    """The source, accepted rows and every row's report, of cards decided over `objects`."""
    src = source(*objects, textures=textures)
    src.names = list(NAMES)
    if uv is not None:
        src.uv, src.tri_t = uv, np.where((src.tri_m == 0)[:, None], src.tri_v, 0)
    settings = SimpleNamespace(alpha_keep=0.5, seed=1, fit=SimpleNamespace(probes=None),
                               cards=SimpleNamespace(never=("other",), always=(), epsilon=CARD_EPSILON,
                                                     area_cost=CARD_AREA_COST))
    with patch.object(decide, "price_cards", new=lambda src, accepted, *_: accepted):
        accepted, reports = emit.carded(src, settings, scene(camera_region), {}, units=[])
    report = reports["object"]
    return src, accepted, report.get("groups", [report])


def decision(report):
    """What was decided for the first group, and every number that decided it."""
    probes_kept = {role: report["probes"][role]["kept"] for role in ("train", "held_out")}
    scores = {key: report[key] for key in ("kind", "accepted", "objects_kept", "covered", "spill", "silhouette",
                                           "ring_iou", "seen_area", "epsilon", "texel_size", "triangles")}
    return dict(scores, held_out_scores=report.get("held_out"), **probes_kept)


def basket():
    return dict(objects=[(*leaves(1500, size=1.4), 0)])


def coloured_basket():
    """A basket whose leaves have three colours, so each card plane holds three quads that lie in each other."""
    points, tris = leaves(1500, size=1.4)
    texture = np.ones((8, 8, 4))
    texture[..., :3] = [0.1, 0.3, 0.05]
    texture[:, 3:5, :3], texture[:, 5:, :3] = [0.5, 0.4, 0.6], [0.8, 0.2, 0.01]
    column = np.random.default_rng(5).choice([0.2, 0.5, 0.8], len(tris), p=[0.5, 0.25, 0.25])
    return dict(objects=[(points, tris, 0)], textures=(Texture.from_levels([texture]), None),
                uv=np.column_stack([np.repeat(column, 3), np.full(len(points), 0.5)]))


def cut_out_cloud():
    """Quads whose texture is cut away in halves, scattered as leaves are."""
    rng = np.random.default_rng(3)
    quad = np.array([[-1.0, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0]])
    points = np.concatenate([2 * quad @ np.linalg.qr(rng.normal(size=(3, 3)))[0] + 12 * rng.random(3)
                             for _ in range(300)])
    tris = np.concatenate([np.array([[0, 1, 2], [0, 2, 3]]) + 4 * k for k in range(300)])
    texture = np.ones((8, 8, 4))
    texture[:, :4, 3] = 0
    return dict(objects=[(points, tris, 0)], textures=(Texture.from_levels([texture]), None),
                uv=np.tile(quad[:, :2] / 2 + 0.5, (300, 1)))


@needs_llvm
class SceneSize(unittest.TestCase):
    def same(self, objects, textures=(None, None), uv=None):
        padding = None if uv is None else np.concatenate([uv, np.zeros((sum(len(p) for p, *_ in FAR), 2))])
        _, _, alone = carded(objects, SMALL, textures, uv)
        _, _, within = carded([*objects, *FAR], LARGE, textures, padding)
        self.assertEqual(decision(alone[0]), decision(within[0]))
        self.assertTrue(alone[0]["accepted"])
        return alone[0]

    def test_the_large_scene_spreads_the_shared_probes_three_times_as_far(self):
        spacing = [probes.spacing_for(*box, None, NEAR) for box in (SMALL, LARGE)]
        self.assertGreater(spacing[1], 3 * spacing[0])

    def test_a_clump(self):
        self.same(**basket())

    def test_the_eyes_round_an_object_are_the_same_ones(self):
        faces = []
        for objects, side in ((basket()["objects"], SMALL), ([*basket()["objects"], *FAR], LARGE)):
            src = source(*objects, textures=(None, None))
            group, = clumps.groups(src, SimpleNamespace(never=("m1",), always=()))
            views = emit.group_views(src, group, scene(side), emit.source_query(src, SimpleNamespace(alpha_keep=0.5)))
            faces.append((np.array(views.training), np.array(views.held_out)))
        for alone, within in zip(*faces):
            self.assertEqual(len(alone), probes.EYE_OCTAVES * probes.OCTAVE_EYES)
            np.testing.assert_array_equal(alone, within)
        self.assertFalse(set(map(tuple, faces[0][0])) & set(map(tuple, faces[0][1])))
    def test_a_clump_of_three_colours(self):
        report = self.same(**coloured_basket())
        self.assertGreater(report["cards"], report["split_cards"])

    def test_a_clump_beside_a_far_object_of_its_material(self):
        _, _, alone = carded(basket()["objects"], SMALL)
        _, _, within = carded([*basket()["objects"], FAR_SAME, *FAR], LARGE)
        self.assertEqual(decision(alone[0]), decision(within[0]))

    # A material's cut-out leaves are still judged from probes spread over the whole camera region.
    @unittest.expectedFailure
    def test_cut_out_leaves(self):
        self.same(**cut_out_cloud())


@needs_llvm
class ClumpViews(unittest.TestCase):
    def test_a_ray_through_one_colour_layer_meets_the_others_in_its_plane(self):
        from r3d.texture.texture_asset import mask_texture

        size, layers, side = 1000.0, 3, 64
        masks = np.arange(side)[None, :] * layers // side == np.arange(layers)[:, None]
        pages = [mask_texture(np.tile(mask, (side, 1)), 1) for mask in masks]
        corners = np.array([[0, 0], [1, 0], [1, 1], [0, 1.0]])
        quad = size + np.column_stack([10 * corners, np.zeros(4)])
        shape = dict(positions=np.tile(quad, (layers, 1)), pages=pages, page_of_card=list(range(layers)),
                     tris=np.concatenate([np.array([[0, 1, 2], [0, 2, 3]]) + 4 * k for k in range(layers)]),
                     vertex_uvs=np.tile(corners * side * 2 ** UV_SHIFT, (layers, 1)))
        src = source((quad + [0, 0, 500], np.array([[0, 1, 2]]), 0))
        copy = SimpleNamespace(linear=np.eye(3), position=np.zeros(3), mirrored=False)
        group = SimpleNamespace(copies=[copy], unit=None, clump=True)
        candidate, query = card_prediction(src, group, shape, np.zeros(1, bool), 0.5)
        x, y = np.meshgrid(np.arange(0.5, 10), np.arange(0.5, 10))
        origins = size + np.column_stack([x.ravel(), y.ravel(), np.full(x.size, 50.0)])
        for way in (1, -1):
            eyes = origins - [0, 0, 50 - 50 * way]
            hit, _, tri = query.first_hits(eyes, np.tile([0, 0, -way], (100, 1)))
            self.assertEqual(int((hit & (candidate.tri_m[tri] >= 1)).sum()), 100)

    def test_a_clump_far_from_every_shared_probe_is_judged_and_carded(self):
        src = source(*basket()["objects"], *FAR)
        self.assertEqual(probes.select(src.p, src.tri_v, LARGE, NEAR, None, 0, targets=src.tri_o == 0).training, [])
        _, accepted, (report,) = carded([*basket()["objects"], *FAR], LARGE)
        self.assertEqual(len(accepted), 1)
        self.assertGreater(report["covered"], 0.9)
        self.assertGreater(report["held_out"]["iou"], 0)

    def test_a_clump_no_camera_can_see_stays_geometry_and_says_so(self):
        _, accepted, (report,) = carded([*basket()["objects"], (*box(-5.0, 15.0), 1)], SMALL)
        self.assertEqual(accepted, [])
        self.assertEqual(report["kind"], "unseen")
        self.assertEqual((report["probes"]["train"]["kept"], report["probes"]["held_out"]["kept"]), (0, 0))

    def test_a_sparse_clump_goes_on_to_coarser_sets(self):
        objects = [(*leaves(300, size=1.4), 0)]
        with patch.object(clumps, "SILHOUETTE_LOSS_MAX", -1.0):
            _, _, (finest,) = carded(objects, SMALL)
        _, _, (report,) = carded(objects, SMALL)
        self.assertTrue(report["accepted"])
        self.assertGreater(min(finest["spill"], report["spill"]), CARD_SPILL_MAX)
        self.assertLess(report["cards"], finest["cards"])

if __name__ == "__main__":
    unittest.main()
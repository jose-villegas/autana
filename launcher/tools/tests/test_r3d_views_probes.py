"""Checks the probe views (r3d/views/probes.py): placement, the inside test on a closed box, the greedy pick, and
`select` with targets, a caller's cut-out query and its size arguments."""

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

try:
    import numpy as np

    from r3d.geometry import face_normals
    from r3d.views import probes
except ImportError:
    np = None

from tests.r3d_env import needs_llvm  # noqa: E402


def closed_box(half):
    """A cube of side 2 `half` at the origin, its faces wound outward."""
    corners = np.array([[x, y, z] for x in (-half, half) for y in (-half, half) for z in (-half, half)], dtype=float)
    quads = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    tris = np.array([tri for a, b, c, d in quads for tri in ((a, b, c), (a, c, d))])
    return corners, tris


def cut_texture(test):
    """A texture whose every texel is cut away, its file gone when `test` ends."""
    from PIL import Image
    from r3d.obj import Texture

    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    path = pathlib.Path(directory.name) / "cut.png"
    Image.fromarray(np.zeros((2, 2, 4), dtype=np.uint8)).save(path)
    return Texture(path)


@unittest.skipIf(np is None, "the r3d environment is not installed")
class ProbePlacementTests(unittest.TestCase):
    def test_one_probe_per_cell_stays_inside_its_cell(self):
        lo, hi, spacing = np.zeros(3), np.array([4.0, 2.0, 1.0]), 1.0
        points, cell = probes.probe_points(lo, hi, spacing, seed=3)
        self.assertEqual(len(points), 4 * 2 * 1)
        self.assertEqual(cell, 1.0)
        cells = np.floor(points / spacing)
        self.assertEqual(len({tuple(c) for c in cells}), len(points), "two probes share a cell")
        offset = points - (cells + 0.5) * spacing
        self.assertTrue(np.all(np.abs(offset) <= probes.JITTER * spacing))
        np.testing.assert_array_equal(probes.probe_points(lo, hi, spacing, seed=3)[0], points)

    def test_the_spacing_defaults_to_near_planes_and_widens_under_the_count_cap(self):
        near = 0.5
        lo, hi = np.zeros(3), np.full(3, probes.PROBE_SPACING_NEAR_PLANES * near * 2)
        self.assertEqual(probes.spacing_for(lo, hi, None, near), probes.PROBE_SPACING_NEAR_PLANES * near)
        self.assertEqual(probes.spacing_for(lo, hi, 7.0, near), 7.0)
        spacing = probes.spacing_for(lo, hi, 1e-3, near)
        cells = np.prod(np.maximum(np.ceil((hi - lo) / spacing), 1))
        self.assertLessEqual(cells, probes.PROBE_COUNT_MAX)
        self.assertGreater(cells, probes.PROBE_COUNT_MAX / 2, "the spacing widened past what the cap needs")

    def test_greedy_faces_pick_the_largest_gain_first_and_stop_at_the_plateau(self):
        sets = [np.array([0, 1]), np.arange(10), np.array([9, 10, 11]), np.array([12])]
        picked, gains = probes.greedy_faces(sets, np.zeros(13, bool), plateau=0.15)
        self.assertEqual(picked, [1, 2])
        self.assertEqual(gains, [10, 2], "a face's gain counted triangles an earlier pick shows")
        seen = np.zeros(13, bool)
        seen[:10] = True
        self.assertEqual(probes.greedy_faces(sets, seen)[0], [2, 3], "what the path shows still counted")
        self.assertEqual(probes.greedy_faces(sets, np.zeros(13, bool), limit=1)[0], [1])

    def test_a_face_mostly_of_sky_gains_less_than_a_full_one(self):
        """Face 0 shows six triangles over a tenth of its picture, face 1 four over all of it; face 2 adds nothing."""
        sets = [np.arange(6), np.arange(6, 10), np.arange(6, 8)]
        picked, gains = probes.greedy_faces(sets, np.zeros(10, bool), worth=[0.1, 1.0, 1.0])
        self.assertEqual(picked, [1, 0])
        np.testing.assert_allclose(gains, [4.0, 0.6])


    def test_a_wall_is_solid_and_one_sided(self):
        from r3d.reference_set import walls

        def texture(alpha):
            return SimpleNamespace(levels=[np.full((2, 2, 4), alpha)])

        source = SimpleNamespace(names=["wall", "leaf", "sheet"], tri_m=np.array([0, 1, 2, 0]),
                                 textures=[texture(1.0), texture(0.0), None])
        self.assertEqual(walls(source, SimpleNamespace(double_sided={"sheet"})).tolist(), [True, False, False, True])


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class ProbeInsideTests(unittest.TestCase):
    def setUp(self):
        from r3d import ray_query

        self.variant = ray_query.VARIANT
        ray_query.VARIANT = "llvm_ad_rgb"
        self.addCleanup(setattr, ray_query, "VARIANT", self.variant)

    def test_a_probe_in_a_closed_box_is_dropped_and_one_near_a_wall_moves_off_it(self):
        from r3d.ray_query import RayQuery

        positions, tris = closed_box(1.0)
        query, normals = RayQuery(positions, tris, "llvm_ad_rgb"), face_normals(positions, tris)[0]
        near = 0.1
        points = np.array([[0.0, 0.0, 0.0], [1.0 + 0.05, 0.0, 0.0], [3.0, 0.0, 0.0]])
        moved, state = probes.classify(query, normals, points, cell=1.0, near=near)
        self.assertEqual(state.tolist(), ["inside", "kept", "kept"])
        self.assertGreater(moved[1, 0], points[1, 0] + near, "the probe near the wall did not move off it")
        np.testing.assert_array_equal(moved[2], points[2])

    def test_a_probe_looking_through_the_back_of_a_wall_is_placed_again_in_its_cell(self):
        """Three cells side by side in a room: one holds a partition that shows its back to most of the cell, the
        others see fronts and keep their first position."""
        from r3d.ray_query import RayQuery

        room, room_tris = closed_box(6.0)
        wall = np.array([[-4.2, -0.5, -0.5], [-4.2, 0.5, -0.5], [-4.2, 0.5, 0.5], [-4.2, -0.5, 0.5]])
        positions = np.concatenate([room, wall])
        tris = np.concatenate([room_tris[:, ::-1], np.array([[0, 2, 1], [0, 3, 2]]) + len(room)])  # it faces -x
        query, normals = RayQuery(positions, tris, "llvm_ad_rgb"), face_normals(positions, tris)[0]
        box = np.array([-5.0, -1.0, -1.0]), np.array([1.0, 1.0, 1.0])
        one_sided = np.ones(len(tris), dtype=bool)
        # A seed whose first probe stands close behind the partition's middle.
        seed = next(s for s in range(500) if np.abs(probes.probe_points(*box, 2.0, s)[0][0] - (-3.5, 0, 0)).max() < 0.2)

        def place(mask):
            return probes.place(query, normals, *box, 2.0, 0.05, seed, mask)

        first, state = place(None)
        self.assertEqual(state.tolist(), ["kept"] * 3, "the fixture's first positions are not all outside geometry")
        behind = probes.back_share(query, normals, one_sided, first)
        self.assertEqual((behind > probes.BACK_VIEW).tolist(), [True, False, False])
        again, state = place(one_sided)
        self.assertEqual(state.tolist(), ["kept"] * 3)
        self.assertTrue(np.all((again[0] >= box[0]) & (again[0] <= (-3.0, 1.0, 1.0))), "it left its cell")
        self.assertLessEqual(probes.back_share(query, normals, one_sided, again[:1])[0], probes.BACK_VIEW)
        np.testing.assert_array_equal(again[1:], first[1:])
        np.testing.assert_array_equal(place(np.zeros(len(tris), dtype=bool))[0], first)
        with mock.patch.object(probes, "DRAWS", 1):
            self.assertEqual(place(one_sided)[1].tolist(), ["behind", "kept", "kept"])

    def test_a_probe_past_the_edge_of_the_ground_is_placed_again_over_it(self):
        """Ground under the near half of the first cell and all of the second, none under the third."""
        from r3d.ray_query import RayQuery

        ground = np.array([[1.0, -3.0, -5.0], [1.0, -3.0, 5.0], [4.0, -3.0, 5.0], [4.0, -3.0, -5.0]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])  # it faces up
        query, normals = RayQuery(ground, tris, "llvm_ad_rgb"), face_normals(ground, tris)[0]
        box = np.array([0.0, -1.0, -1.0]), np.array([6.0, 1.0, 1.0])
        one_sided = np.ones(len(tris), dtype=bool)
        seed = next(s for s in range(50) if probes.probe_points(*box, 2.0, s)[0][0, 0] < 0.9)

        first, state = probes.place(query, normals, *box, 2.0, 0.05, seed)
        self.assertEqual(state.tolist(), ["kept"] * 3, "the plain placement refuses the fixture's probes")
        again, state = probes.place(query, normals, *box, 2.0, 0.05, seed, one_sided, ground=True)
        self.assertEqual(state.tolist(), ["kept", "kept", "outside"])
        self.assertTrue(1.0 <= again[0, 0] <= 2.0, "it is not over the ground in its cell")
        np.testing.assert_array_equal(again[1], first[1])
        turned = RayQuery(ground, tris[:, ::-1], "llvm_ad_rgb")
        self.assertEqual(probes.place(turned, -normals, *box, 2.0, 0.05, seed, one_sided, ground=True)[1].tolist(),
                         ["outside"] * 3, "ground seen from behind held a probe")

    def test_the_crack_between_two_slabs_is_ground_and_the_rim_of_a_narrow_one_is_not(self):
        from r3d.ray_query import RayQuery

        def slab(x0, x1):
            return [[x0, -3.0, -5.0], [x0, -3.0, 5.0], [x1, -3.0, 5.0], [x1, -3.0, -5.0]]

        tris = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]])
        corners = np.array(slab(-5.0, -0.01) + slab(0.01, 5.0) )
        found = probes.over_ground(RayQuery(corners, tris, "llvm_ad_rgb"), face_normals(corners, tris)[0],
                                   np.ones(4, dtype=bool), np.zeros((1, 3)))
        self.assertEqual(found.tolist(), [True], "a ray through the crack decided")
        corners = np.array(slab(-0.01, 0.01))
        found = probes.over_ground(RayQuery(corners, tris[:2], "llvm_ad_rgb"), face_normals(corners, tris[:2])[0],
                                   np.ones(2, dtype=bool), np.zeros((1, 3)))
        self.assertEqual(found.tolist(), [False], "a ray onto a rail decided")

    def training(self, ground_to, top=False):
        """A floor from x 0 to `ground_to` under a box 8 long with a wall along it, or only a roof-high `top`."""
        wall = [[0.0, -1.0, 2.0], [8.0, -1.0, 2.0], [8.0, 3.0, 2.0], [0.0, 3.0, 2.0]]
        floor = [[0.0, -1.0, -2.0], [0.0, -1.0, 2.0], [ground_to, -1.0, 2.0], [ground_to, -1.0, -2.0]]
        corners, tris = np.array(wall + floor), np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]])
        region = np.array([0.0, -0.9, -2.0]), np.array([8.0, 2.9, 1.9])
        return probes.select(corners, tris, region, 0.01, 1.0, 3, walls=np.ones(4, dtype=bool), held_out_faces=1)

    def test_probes_refused_for_no_ground_go_where_there_is_some(self):
        full, half = self.training(8.0).record["train"], self.training(4.0).record["train"]
        kept = {name: r["probes"] - r["inside"] - r["near"] - r["outside"] - r["behind"]
                for name, r in (("full", full), ("half", half))}
        self.assertEqual(full["spacing"], 1.0, "a floor under every cell still tightened the spacing")
        self.assertEqual(full["outside"], 0)
        self.assertLess(half["spacing"], 1.0)
        self.assertLess(abs(kept["half"] - kept["full"]), 0.2 * kept["full"], kept)

    def test_a_source_without_ground_keeps_the_probes_around_it(self):
        record = self.training(0.01).record["train"]
        self.assertEqual((record["ground"], record["outside"], record["spacing"]), (False, 0, 1.0))

    def street_and_room(self, opening=None):
        """Select's training record and probe places for a floor under the whole region with a room along its first
        third, walled on every side. `opening` is what fills the window in the room's wall to the street: None a wall,
        "glass" a sheet, "curtain" a sheet whose every texel is cut away, "open" nothing."""
        from r3d.light import AlphaTest
        from r3d.ray_query import RayQuery

        def quad(a, b, c, d):
            return [a, b, c, a, c, d]

        def wall(z0, z1, y0, y1):
            return quad([3, y0, z0], [3, y1, z0], [3, y1, z1], [3, y0, z1])

        lid = quad([0, 2, 0], [3, 2, 0], [3, 2, 4], [0, 2, 4])
        ends = [quad([0, 0, z], [3, 0, z], [3, 2, z], [0, 2, z]) for z in (0, 4)]
        side = wall(0, 1, 0, 2) + wall(3, 4, 0, 2) + wall(1, 3, 0, .4) + wall(1, 3, 1.6, 2)
        window = [] if opening == "open" else wall(1, 3, .4, 1.6)
        corners = np.array(quad([0, 0, 0], [0, 0, 4], [9, 0, 4], [9, 0, 0]) + lid + sum(ends, [])
                           + quad([0, 0, 0], [0, 2, 0], [0, 2, 4], [0, 0, 4]) + side + window, dtype=float)
        tris = np.arange(len(corners)).reshape(-1, 3)
        query = None
        if opening == "curtain":
            source = SimpleNamespace(p=corners, tri_v=tris, uv=np.zeros((len(corners), 2)), tri_t=tris,
                                     tri_m=np.where(np.arange(len(tris)) < len(tris) - 2, 0, 1),
                                     textures=[None, cut_texture(self)])
            query = RayQuery(corners, tris, "llvm_ad_rgb", hit_filter=AlphaTest(source, 0.5))
        one_sided = np.zeros(len(tris), bool)
        one_sided[:2] = True
        region = np.array([0.1, 0.1, 0.1]), np.array([8.9, 1.9, 3.9])
        return probes.select(corners, tris, region, 0.05, 1.0, 3, query=query, walls=one_sided)

    def test_probes_in_a_closed_room_are_refused_and_a_window_open_to_the_street_keeps_them(self):
        refused = {opening: self.street_and_room(opening).record["train"]["closed"]
                   for opening in (None, "glass", "curtain", "open")}
        self.assertGreater(refused[None], 0, "a probe stands in the closed room")
        self.assertEqual(refused["glass"], refused[None], "glass let a probe out")
        self.assertGreaterEqual(refused["curtain"], refused[None], "a curtain of cut-out texels let a probe out")
        self.assertEqual(refused["open"], 0, "an open window joins the room to the street")

    def test_a_scene_that_is_one_room_keeps_its_probes(self):
        corners, tris = closed_box(3.0)
        region = np.full(3, -2.9), np.full(3, 2.9)
        views = probes.select(corners, tris[:, ::-1], region, 0.05, 1.5, 3, walls=np.ones(len(tris), bool))
        self.assertTrue(views.record["train"]["ground"])
        self.assertEqual(views.record["train"]["closed"], 0)
        self.assertGreater(len(views.training), 0)

    def test_a_crack_narrower_than_the_near_plane_links_nothing_and_a_stone_links_round_a_corner(self):
        from r3d.ray_query import RayQuery

        def slab(y0, y1):
            return [[0.0, y0, -9.0], [0.0, y1, -9.0], [0.0, y1, 9.0], [0.0, y0, 9.0]]

        points, above = np.array([[-1.0, 0.0, 0.0], [1.0, 0.0, 0.0]]), np.array([[0.0, 4.0, 0.0]])
        quads = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]])
        wall = RayQuery(np.array(slab(-3.0, -0.02) + slab(0.02, 3.0)), quads, "llvm_ad_rgb")
        none = np.zeros((0, 3))
        self.assertEqual(probes.linked(wall, points, none, 0.1).sum(), 1, "the two sides joined through a crack")
        self.assertTrue(probes.linked(wall, points, none, 0.01).all(), "the fixture's crack is closed")
        self.assertTrue(probes.linked(wall, points, above, 0.1).all(), "the stone above the wall joined nothing")

    def test_a_cube_face_shows_the_wall_it_faces(self):
        from r3d.ray_query import RayQuery

        positions, tris = closed_box(1.0)
        query = RayQuery(positions, tris, "llvm_ad_rgb")
        poses = probes.cube_poses(np.array([[3.0, 0.0, 0.0]]))
        sets, _ = probes.shown(query, len(tris), poses, 16, 16, probes.FACE_LENS)
        facing = face_normals(positions, tris)[0] @ np.array([1.0, 0.0, 0.0]) > 0.5
        self.assertEqual(set(sets[1].tolist()), set(np.flatnonzero(facing).tolist()), "the -x face missed the wall")
        self.assertEqual(len(sets[0]), 0, "the +x face, looking away, showed the box")


@needs_llvm
@unittest.skipIf(np is None, "the r3d environment is not installed")
class SelectTests(unittest.TestCase):
    """A target box inside a closed shell whose texture cuts every texel away, one probe beside the shell."""

    REGION = (np.array([2.5, -0.5, -0.5]), np.array([3.5, 0.5, 0.5])) if np is not None else None
    NEAR, SPACING, SEED, SIZE = 0.05, 1.0, 3, 16

    def setUp(self):
        from r3d import ray_query

        self.addCleanup(setattr, ray_query, "VARIANT", ray_query.VARIANT)
        ray_query.VARIANT = "llvm_ad_rgb"
        box, box_tris = closed_box(0.5)
        shell, shell_tris = closed_box(1.0)
        positions = np.concatenate([box, shell])
        tris = np.concatenate([box_tris, shell_tris + len(box)])
        self.source = SimpleNamespace(p=positions, tri_v=tris, uv=np.zeros((len(positions), 2)), tri_t=tris,
                                      tri_m=np.repeat([0, 1], [len(box_tris), len(shell_tris)]),
                                      textures=[None, cut_texture(self)])
        self.targets = self.source.tri_m == 0

    def query(self, cut):
        from r3d.light import AlphaTest
        from r3d.ray_query import RayQuery

        hit_filter = AlphaTest(self.source, 0.5) if cut else None
        return RayQuery(self.source.p, self.source.tri_v, "llvm_ad_rgb", hit_filter=hit_filter)

    def select(self, **kwargs):
        kwargs.setdefault("select_size", self.SIZE)
        return probes.select(self.source.p, self.source.tri_v, self.REGION, self.NEAR, self.SPACING, self.SEED,
                             **kwargs)

    def test_the_shell_hides_the_targets_until_the_query_cuts_its_texels(self):
        hidden = self.select(query=self.query(cut=False), targets=self.targets)
        self.assertEqual(hidden.training, [], "a face that shows no target was kept")
        self.assertEqual(hidden.record["targets"], np.count_nonzero(self.targets))
        cut = self.select(query=self.query(cut=True), targets=self.targets)
        self.assertGreater(len(cut.training), 0, "no face saw the box through the cut shell")
        facing = face_normals(self.source.p, self.source.tri_v)[0] @ np.array([1.0, 0.0, 0.0]) > 0.5
        self.assertEqual(cut.record["train"]["shown_after"], np.count_nonzero(facing & self.targets),
                         "the kept faces should show the box's +x side and count nothing else")

    def test_placed_training_places_every_probe_and_its_kept_faces_are_the_training_views(self):
        query = self.query(cut=True)
        views = self.select(query=query, targets=self.targets)
        from r3d.views.probe_figures import placed_training

        placed = placed_training(self.source.p, self.source.tri_v, self.NEAR, self.SEED, views, query)
        self.assertEqual(len(placed), views.record["train"]["probes"])
        for fate in ("inside", "near"):
            self.assertEqual(sum(probe["fate"] == fate for probe in placed), views.record["train"][fate], fate)
        faces = [np.concatenate([probe["at"], probes.FACES[face]]) for probe in placed for face in probe["faces"]]
        self.assertGreater(len(faces), 0)
        np.testing.assert_allclose(sorted(map(tuple, faces)), sorted(map(tuple, views.training)))

    def test_every_triangle_as_a_target_is_the_same_as_no_targets(self):
        query = self.query(cut=False)
        plain = self.select(query=query)
        everything = self.select(query=query, targets=np.ones(len(self.source.tri_v), bool))
        self.assertNotIn("targets", plain.record)
        self.assertEqual(everything.record.pop("targets"), len(self.source.tri_v))
        self.assertEqual(everything.record, plain.record)
        np.testing.assert_array_equal(everything.training, plain.training)
        np.testing.assert_array_equal(everything.held_out, plain.held_out)
        self.assertGreater(len(plain.training), 0, "the plain shell showed nothing")

    def test_held_out_faces_come_from_their_own_probes(self):
        views = self.select(query=self.query(cut=False))
        self.assertEqual(len(views.training), 1)
        self.assertEqual(len(views.held_out), 1)
        self.assertFalse(np.array_equal(views.training[0][:3], views.held_out[0][:3]),
                         "the held-out probe shares the training probe's jitter")

    def test_the_held_out_count_stops_at_its_limit(self):
        box, box_tris = closed_box(0.5)
        wall = np.array([[-2.0, -3.0, -3.0], [-2.0, 3.0, -3.0], [-2.0, 3.0, 3.0], [-2.0, -3.0, 3.0]])
        positions = np.concatenate([box, wall])
        tris = np.concatenate([box_tris, np.array([[0, 1, 2], [0, 2, 3]]) + len(box)])
        region = (np.array([1.0, -2.0, -2.0]), np.array([3.0, 2.0, 2.0]))
        counts = [len(probes.select(positions, tris, region, self.NEAR, 2.0, 7, select_size=12,
                                    held_out_faces=limit).held_out) for limit in (probes.HELD_OUT_FACES, 1)]
        self.assertGreater(counts[0], 1, "the fixture has too few held-out candidates to test the limit")
        self.assertEqual(counts[1], 1)

    def test_the_given_query_traces_and_the_sizes_are_arguments(self):
        from r3d import ray_query

        query = self.query(cut=True)
        with mock.patch.object(ray_query, "RayQuery", side_effect=AssertionError("built its own query")), \
             mock.patch.object(probes, "shown", wraps=probes.shown) as traced:
            views = self.select(query=query, select_size=8, face_lens=0.5, held_out_faces=1)
        self.assertTrue(all(call.args[0] is query for call in traced.call_args_list))
        self.assertEqual({call.args[3:] for call in traced.call_args_list}, {(8, 8, 0.5)})
        self.assertLessEqual(len(views.held_out), 1)
        self.assertEqual(views.face_lens, 0.5, "the views do not carry the lens their faces were traced with")


if __name__ == "__main__":
    unittest.main()

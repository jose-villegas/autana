"""Which walls leave the mesh whole, what goes with them and what their pictures show."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.cards.units import ThinUnit  # noqa: E402
from r3d.source import selection, walls  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402
from tests.test_pictures import Scene, picture_texture  # noqa: E402
from tests.test_r3d_clumps import leaves  # noqa: E402

TEXEL = 4.0
JOB = SimpleNamespace(bake=None, settings=SimpleNamespace(alpha_keep=0.5))
LAYER = walls.LAYER * TEXEL
STEP = (walls.FLAT + walls.LAYER) / 2 * TEXEL  # two surfaces' depths apart, both within a wall's layer
FOCAL = 100.0  # front_only's views draw a pixel a unit
WIDE, HIGH = 480.0, 320.0
WINDOW = (160.0, 120.0, 240.0, 220.0)  # left, bottom, right, top


def front_only(points, normals):
    """Views stand in front of the wall alone."""
    return np.where(np.asarray(normals)[:, 2] > 0, 100.0, np.inf)


def grid(scene, box, z, steps, owner, material=0):
    """`box` (left, bottom, right, top) facing +z as steps x steps quads under one texture."""
    xs, ys = np.linspace(box[0], box[2], steps + 1), np.linspace(box[1], box[3], steps + 1)
    for x0, x1 in zip(xs, xs[1:]):
        for y0, y1 in zip(ys, ys[1:]):
            corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            uv = (np.array(corners) - box[:2]) / np.subtract(box[2:], box[:2])
            scene.fan([(*q, z) for q in corners], uv, owner, material)
    return scene


def house(*, window=WINDOW, pane=-20.0, steps=1):
    """A wall around one window, with a finely cut `pane` that far off its plane, of another object."""
    scene = Scene()
    left, bottom, right, top = window
    for box in ((0, 0, WIDE, bottom), (0, top, WIDE, HIGH), (0, bottom, left, top), (right, bottom, WIDE, top)):
        if box[1] < box[3]:
            grid(scene, box, 0.0, steps, 0)
    return scene if pane is None else grid(scene, window, pane, 12, 1, 1)


def found(scene, *, nearest=front_only, held=None, signs=()):
    src = scene.source()
    held = np.zeros(len(src.tri_v), bool) if held is None else held
    return src, walls.find_walls(src, nearest, FOCAL, TEXEL, held, signs, log=lambda _: None)


def texel(made, x, y):
    """What the pictures `made` show at a point of the wall."""
    for picture in made:
        across, down = (x - picture.corner[0]) / picture.size[0], (picture.corner[1] - y) / picture.size[1]
        if 0 <= across < 1 and 0 <= down < 1:
            height, width = picture.tile.shape[:2]
            return picture.tile[int(down * height), int(across * width)]
    raise AssertionError(f"no picture at {x}, {y}")


class WallTests(unittest.TestCase):
    @needs_llvm
    def test_walls_far_apart_in_one_plane_are_drawn_apart(self):
        """A street's facades share planes: the image of a stretch must not span all of them."""
        from PIL import Image

        scene, far = house(steps=3), 1e5
        grid(scene, (far, 0, far + WIDE, HIGH), 0.0, 12, 2)
        with patch.object(Image, "new", wraps=Image.new) as made:
            _, both = found(scene)
        self.assertEqual(len(both), 2)
        self.assertLess(max(np.prod(call.args[1]) for call in made.call_args_list), 4 * WIDE * HIGH / LAYER ** 2)

    @needs_llvm
    def test_a_wall_of_a_source_without_uvs_shows_its_colours(self):
        src = house().source()
        src.uv = src.tri_t = None
        src.textures, src.materials = [None, None], {"plain": {"Kd": (0.5, 0.5, 0.5)}}
        src.tri_m[:] = 0
        wall, = walls.find_walls(src, front_only, FOCAL, TEXEL, np.zeros(len(src.tri_v), bool), log=lambda _: None)
        made = walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None)
        np.testing.assert_allclose(texel(made, 200.0, 170.0), 0.5 ** 2.2, atol=0.01)

    @needs_llvm
    def test_a_wall_takes_the_pane_in_its_window(self):
        src, (wall,) = found(house())
        self.assertEqual(len(wall.rows), len(src.tri_v))
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH, delta=1)

    @needs_llvm
    def test_what_hangs_on_the_other_side_of_a_thin_wall_stays(self):
        for box in ((300, 100, 340, 140), (180, 140, 220, 180)):  # behind the wall, behind the pane
            src, (wall,) = found(grid(house(), box, -30.0, 2, 2))
            self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 2), wall.rows).any())
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), wall.rows).all())

    @needs_llvm
    def test_a_wall_takes_a_pane_behind_a_slit_narrower_than_a_texel(self):
        scene, left, right = Scene(), 60.1 * TEXEL, 60.9 * TEXEL
        for box in ((0, 0, left, HIGH), (right, 0, WIDE, HIGH)):
            grid(scene, box, 0.0, 12, 0)
        src, (wall,) = found(grid(scene, (left, 0, right, HIGH), -20.0, 2, 1))
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), wall.rows).all())

    @needs_llvm
    def test_a_picture_lies_on_the_walls_own_surface(self):
        """Frames set back within the wall's layer do not pull it back: its edge would leave its neighbour's."""
        _, (wall,) = found(house(pane=-0.8 * walls.LAYER * TEXEL))
        self.assertAlmostEqual(wall.plane, 0.0, places=6)

    @needs_llvm
    def test_what_stands_out_of_a_wall_does_not_move_its_picture(self):
        """Its edge would leave the wall round the corner. A row of frames, a balcony and lamps stay geometry."""
        off = walls.REACH * TEXEL + 5.0
        frames = [box for x in (20, 140, 280, 400) for box in ((x, 20, x + 20, 300), (x + 40, 20, x + 60, 300))]
        for boxes in (frames, [(280, 100, 440, 180)], [(x, y, x + 10, y + 20) for x in (20, 440) for y in (20, 280)]):
            scene = house()
            for box in boxes:
                grid(scene, box, off, 2, 2)
            src, (wall,) = found(scene)
            self.assertAlmostEqual(wall.plane, 0.0, places=6)
            self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 2), wall.rows).any())
            self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), wall.rows).all())

    @needs_llvm
    def test_a_wall_takes_what_its_picture_prints(self):
        """A shutter's slats, some past LAYER, all in front of where the rays start or none."""
        for height, goes in ((LAYER + 0.5 * TEXEL, True), (LAYER + TEXEL, False)):
            scene = grid(house(), (300, 100, 340, 140), LAYER - 1.0, 2, 2)
            src, (wall,) = found(grid(scene, (300, 150, 340, 190), height, 2, 2))
            own = src.p[src.tri_v[:, 0], 2] == height
            self.assertEqual(np.isin(np.flatnonzero(own), wall.rows).tolist(), [goes] * own.sum())

    @needs_llvm
    def test_surfaces_at_two_depths_are_two_walls(self):
        """A wall set back beside another would pull its picture off the corner it reaches."""
        src, both = found(grid(house(), (WIDE, 0, 2 * WIDE, HIGH), -STEP, 12, 12))
        self.assertEqual(sorted(round(wall.plane, 6) for wall in both), [-STEP, 0.0])

    @needs_llvm
    def test_panels_and_pillars_too_small_alone_are_one_wall(self):
        scene = Scene()
        for k in range(8):
            grid(scene, (60 * k, 0, 60 * k + 60, HIGH), -STEP * (k % 2), 4, 0)
        src, (wall,) = found(scene)
        self.assertEqual(len(wall.rows), len(src.tri_v))

    @needs_llvm
    def test_the_outline_covers_a_ledge_taken_from_its_edge(self):
        """A sill between two walls goes with one of them: its strip would be open."""
        edge = HIGH + LAYER - 1.0
        scene = house().fan([(0, HIGH, 0), (WIDE, HIGH, 0), (WIDE, edge, -4), (0, edge, -4)], ((0, 0),) * 4, 2, 0)
        src, (wall,) = found(scene)
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 2), wall.rows).all())
        self.assertAlmostEqual(wall.shape.bounds[3], edge, delta=walls.SLACK * TEXEL + 1)

    @needs_llvm
    def test_a_wall_runs_on_behind_a_nearer_one(self):
        """Edge to edge, or with a joint between them that a moulding hid, a look from above or below would pass."""
        step = 3 * TEXEL
        for joint in (0.0, 1.5 * walls.JOINT * TEXEL):
            _, both = found(grid(house(), (0, HIGH + joint, WIDE, 2 * HIGH), -step, 12, 0))
            front, back = sorted(both, key=lambda wall: -wall.plane)
            self.assertAlmostEqual(front.shape.bounds[3], HIGH, places=6)
            self.assertLessEqual(back.shape.bounds[1], HIGH - walls.TUCK * step)
            self.assertAlmostEqual(back.shape.bounds[2], WIDE, places=6)
            self.assertEqual(len(walls.polygons(back.shape)), 1)

    @staticmethod
    def lettered(box=(280, 60, 360, 90), height=3.0, slant=0.0):
        """(source, its wall, the rows of a cut-out of its own object in `box`, its top `slant` nearer the viewer)."""
        scene = house(pane=None, steps=6)
        scene.texture = picture_texture(alpha=0.0)
        left, bottom, right, top = box
        scene.fan([(left, bottom, height), (right, bottom, height), (right, top, height + slant),
                   (left, top, height + slant)], ((0, 0), (1, 0), (1, 1), (0, 1)), 2, 1)
        src, (wall,) = found(scene)
        return src, wall, np.flatnonzero(src.tri_o == 2)

    def printed(self, src, wall, *, taken=()):
        mask = np.zeros(len(src.tri_v), bool)
        mask[list(taken)] = True
        return walls.with_cut_outs(src, [wall], TEXEL, mask, log=lambda _: None)[0]

    @needs_llvm
    def test_flat_lettering_goes_into_its_wall(self):
        src, wall, letters = self.lettered()
        self.assertFalse(np.isin(letters, wall.rows).any())
        wall = self.printed(src, wall)
        self.assertTrue(np.isin(letters, wall.rows).all())
        fine = min(walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None), key=lambda picture: picture.size[1])
        self.assertLessEqual(fine.size[0] / fine.tile.shape[1], walls.PRINT * TEXEL)

    @needs_llvm
    def test_lettering_shows_on_its_own_tile_alone(self):
        """A texel of the wall's that reaches into its box would show it twice."""
        src, wall, _ = self.lettered(box=(281, 61, 359, 91))
        wall = self.printed(src, wall)
        for picture in walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None):
            if picture.size[0] / picture.tile.shape[1] > walls.PRINT * TEXEL:
                self.assertGreater(picture.tile.min(), 0.9)

    @needs_llvm
    def test_a_cut_out_stays_off_a_wall_it_does_not_lie_on(self):
        side = 0.9 * walls.SEED_AREA ** 0.5 * TEXEL
        for name, scene in {"far": {"height": LAYER + 1.0}, "slanted": {"slant": 6.0}, "over the edge":
                            {"box": (440, 60, 520, 90)}, "small": {"box": (300, 60, 300 + side, 60 + side)}}.items():
            with self.subTest(name):
                src, wall, own = self.lettered(**scene)
                self.assertFalse(np.isin(own, self.printed(src, wall).rows).any())

    @needs_llvm
    def test_a_cut_out_hidden_past_the_walls_edge_goes_into_it(self):
        """What reaches past the outline behind a pillar is never seen: the rest of it lies on the wall."""
        slack = 0.5 * walls.SLACK * TEXEL  # the outline is no more exact than that
        for right, pillar, goes in ((520, (476, 0, 530, HIGH), True), (520, (500, 0, 530, HIGH), False),
                                    (WIDE + slack, (WIDE + 4, 0, 530, HIGH), True)):
            with self.subTest(right=right, pillar=pillar):
                scene = house(pane=None, steps=6)
                scene.texture = picture_texture(alpha=0.0)
                grid(scene, (440, 60, right, 90), 3.0, 1, 2, 1)
                grid(scene, pillar, LAYER + 20.0, 1, 3)
                src, (wall, *_) = found(scene)
                self.assertEqual(np.isin(np.flatnonzero(src.tri_o == 2), self.printed(src, wall).rows).all(), goes)
    @needs_llvm
    def test_a_curtain_behind_the_picture_goes_into_its_wall(self):
        """The picture shows it and covers it. One behind the wall itself, or a card's, is not the wall's to take."""
        left, bottom, right, top = WINDOW
        for name, box, carded, goes in (("window", (left + 5, bottom, right - 5, top), False, True),
                                        ("a card's", (left + 5, bottom, right - 5, top), True, False),
                                        ("wall", (300, 100, 340, 140), False, False)):
            with self.subTest(name):
                scene = house(pane=-25.0, steps=6)
                scene.texture = picture_texture(alpha=0.0)
                scene.m = [0] * len(scene.m)
                middle, height = (box[0] + box[2]) / 2, (box[1], box[3])
                for x0, z0, x1, z1 in ((box[0], -20, middle, -12), (middle, -12, box[2], -20)):
                    scene.fan([(x0, height[0], z0), (x1, height[0], z1), (x1, height[1], z1), (x0, height[1], z0)],
                              ((0, 0), (1, 0), (1, 1), (0, 1)), 2, 1)
                src, (wall,) = found(scene)
                own = np.flatnonzero(src.tri_o == 2)
                self.assertFalse(np.isin(own, wall.rows).any())
                mask = np.isin(np.arange(len(src.tri_v)), own) & carded
                (wall,) = walls.with_hidden_cut_outs(src, [wall], TEXEL, mask, log=lambda _: None)
                self.assertEqual(np.isin(own, wall.rows).tolist(), [goes] * len(own))
                self.assertEqual(wall.prints, ())
    @needs_llvm
    def test_a_cut_out_something_else_owns_keeps_its_owner(self):
        src, wall, own = self.lettered()
        self.assertFalse(np.isin(own, self.printed(src, wall, taken=own[:1]).rows).any())

    @needs_llvm
    def test_a_ledge_something_rests_against_stays(self):
        """Printed flat it would leave a gap as deep as it stood off. What rests against it then stays too."""
        ledge, off = (300, 100, 340, 140), LAYER + 0.5 * TEXEL
        for name, at, stays in (("against", 340, True), ("beside", 340 + 3 * TEXEL, False)):
            with self.subTest(name):
                scene = grid(grid(house(), ledge, off, 2, 2), (260, 100, 300, 140), off, 2, 4)
                for x, near, far, owner in ((at, 4, 60, 3), (300, 2, off, 4)):
                    scene.fan([(x, 100, near), (x, 140, near), (x, 140, far), (x, 100, far)], ((0, 0),) * 4, owner, 0)
                src, (wall,) = found(scene)
                for owner in (2, 4):
                    self.assertEqual(np.isin(np.flatnonzero(src.tri_o == owner), wall.rows).any(), not stays)
                self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 3), wall.rows).any())
                if stays:
                    plain, (bare,) = found(house())
                    for own, other in zip(walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None),
                                          walls.wall_pictures(bare, TEXEL, plain, JOB, None, None, None), strict=True):
                        np.testing.assert_allclose(own.tile, other.tile)

    @needs_llvm
    def test_what_sticks_out_stays_whole(self):
        src, (wall,) = found(house().sign(at=(300.0, 100.0, 40.0), depth=44.0, owner=2))
        self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 2), wall.rows).any())

    @needs_llvm
    def test_a_ledge_met_by_what_reaches_the_wall_goes_into_it(self):
        """A slab that runs into the wall leaves no gap where the ledge beside it is printed flat."""
        for near, goes in ((-TEXEL, True), (0.9 * walls.FLAT * TEXEL, True), (1.5 * walls.FLAT * TEXEL, False)):
            with self.subTest(near):
                scene = grid(house(), (300, 100, 340, 140), LAYER + 0.5 * TEXEL, 2, 2)
                scene.fan([(340, 100, near), (340, 140, near), (340, 140, 60), (340, 100, 60)], ((0, 0),) * 4, 3, 0)
                src, (wall,) = found(scene)
                self.assertEqual(np.isin(np.flatnonzero(src.tri_o == 2), wall.rows).any(), goes)

    @needs_llvm
    def test_a_can_against_a_wall_stays_whole(self):
        """Its back alone would lie in the picture: its sides, of other parts, reach far out of it."""
        for back in (1.1 * walls.FLAT * TEXEL, 0.9 * walls.REACH * TEXEL):
            with self.subTest(back):
                can = grid(house(), (320, 0, 380, 80), back, 2, 3)
                for x in (319.5, 380.5):
                    can.fan([(x, 0, back), (x, 80, back), (x, 80, 90), (x, 0, 90)], ((0, 0),) * 4, 3, 0)
                src, (wall,) = found(can)
                self.assertTrue(np.isin(np.flatnonzero(src.tri_o < 3), wall.rows).all())
                self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 3), wall.rows).any())

    @needs_llvm
    def test_a_part_that_touches_what_sticks_out_at_a_corner_goes(self):
        scene = grid(house(), (300, 100, 340, 140), 1.0, 1, 2)
        scene.fan([(340, 140, 1), (340, 180, 1), (340, 180, 60), (340, 140, 60)], ((0, 0),) * 4, 2, 0)
        src, (wall,) = found(scene)
        own = np.flatnonzero(src.tri_o == 2)
        self.assertEqual(np.isin(own, wall.rows).tolist(), [True, True, False, False])

    @needs_llvm
    def test_views_inside_a_hollow_building_do_not_count(self):
        box = Scene()
        for turn in range(4):
            c, s = [(1, 0), (0, 1), (-1, 0), (0, -1)][turn]
            corners = [(-50, -50, 50), (50, -50, 50), (50, 50, 50), (-50, 50, 50)]
            box.fan([(c * x + s * z, y, c * z - s * x) for x, y, z in corners], ((0, 0),) * 4, 0, 0)
        inside, outside = (0.0, 0.0, 0.0, 0.0, 0.0, 1.0), (0.0, 0.0, 200.0, 0.0, 0.0, -1.0)
        self.assertEqual(walls.open_views(box.source(), [inside, outside]), [outside])
        self.assertEqual(walls.open_views(box.source(), [inside, outside], ("plain", "print")), [inside, outside])

    @needs_llvm
    def test_a_passage_stays_open(self):
        _, (wall,) = found(house(pane=None, steps=6))
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH - 80 * 100, delta=1)

    @staticmethod
    def doorway(*depths, box=(160.0, 0.0, 240.0, 220.0)):
        """A wall whose opening `box` reaches the ground, a board that far off its plane in each part of its width."""
        left, bottom, right, top = box
        scene = grid(Scene(), (0, 0, left, HIGH), 0.0, 6, 0)
        grid(grid(scene, (right, 0, WIDE, HIGH), 0.0, 6, 0), (left, top, right, HIGH), 0.0, 6, 0)
        edges = np.linspace(left, right, len(depths) + 1)
        for k, depth in enumerate(depths):
            if depth is not None:
                grid(scene, (edges[k], bottom, edges[k + 1], top), depth, 12, 1, 1)
        return scene

    @needs_llvm
    def test_a_door_that_reaches_the_ground_goes_whole(self):
        """Its leaves do not span the opening alone, and one may lie deeper in the wall."""
        deep = walls.BEHIND * TEXEL
        for depths in ((-6.0, -6.0), (-6.0, -0.9 * deep)):
            src, (wall,) = found(self.doorway(*depths))
            self.assertEqual(len(wall.rows), len(src.tri_v))
            self.assertAlmostEqual(wall.shape.area, WIDE * HIGH, delta=2)

    @needs_llvm
    def test_a_door_has_pictures_of_its_own(self):
        """A page has 16 colours: on one with a light wall, a dark door is left a single one."""
        import shapely

        src, (wall,) = found(self.doorway(-6.0, -6.0))
        drawn = [shapely.union_all(shapely.polygons(picture.points[picture.faces][..., :2]))
                 for picture in walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None)]
        door = shapely.box(160, 0, 240, 220)
        own = [shape for shape in drawn if shape.intersection(door).area > 1]
        self.assertAlmostEqual(sum(shape.area for shape in own), door.area, delta=2)
        self.assertAlmostEqual(sum(shape.area for shape in drawn), WIDE * HIGH, delta=2)

    @needs_llvm
    def test_a_shop_front_of_windows_takes_its_door(self):
        """Less wood than windows and door, but the windows are the front's own: it is no frame round a facade."""
        panes, door = ((10, 60, 150, 310), (330, 60, 470, 160)), (160, 0, 320, 220)
        scene = Scene()
        for box in ((0, 0, 10, HIGH), (150, 0, 160, HIGH), (10, 0, 150, 60), (10, 310, 150, HIGH), (160, 220, 320, HIGH),
                    (320, 0, 330, HIGH), (470, 0, WIDE, HIGH), (330, 0, 470, 60), (330, 160, 470, HIGH)):
            grid(scene, box, 0.0, 2, 0)
        for box in (*panes, door):
            grid(scene, box, -12.0, 12, 1)
        src, (wall,) = found(scene)
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH, delta=2)
        self.assertEqual(len(wall.rows), len(src.tri_v))

    @needs_llvm
    def test_a_house_far_behind_a_door_does_not_keep_it_open(self):
        src, both = found(grid(self.doorway(-6.0), (0, 0, WIDE, HIGH), -2 * walls.DEEP * TEXEL, 12, 2))
        front = max(both, key=lambda wall: wall.plane)
        self.assertAlmostEqual(front.shape.area, WIDE * HIGH, delta=2)
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), front.rows).all())

    @needs_llvm
    def test_an_opening_at_the_ground_that_leads_on_stays_open(self):
        """A passage, a shop deeper than the wall, and a door that closes half of its opening."""
        deep = walls.BEHIND * TEXEL
        for depths in ((None,), (-1.5 * deep,), (-6.0, None)):
            with self.subTest(depths):
                src, (wall, *_) = found(self.doorway(*depths))
                self.assertAlmostEqual(wall.shape.area, WIDE * HIGH - 80 * 220, delta=2)
                self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 1), wall.rows).any())

    @needs_llvm
    def test_a_window_may_be_deeper_than_a_door(self):
        _, (wall, *_) = found(house(steps=6, pane=-1.5 * walls.BEHIND * TEXEL))
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH, delta=1)

    @needs_llvm
    def test_a_wall_leaves_the_front_across_the_house(self):
        """A look in at the back meets the front's blinds from inside. The street sees them."""
        front, deep = house(pane=None, steps=6), -1.5 * walls.BEHIND * TEXEL
        grid(front, WINDOW, 0.0, 12, 1)
        back = len(front.v)
        for box in ((0, 0, WIDE, 120), (0, 220, WIDE, HIGH), (0, 120, 160, 220), (240, 120, WIDE, 220)):
            grid(front, box, deep, 6, 2)
        front.v[back:] = [(a, c, b) for a, b, c in front.v[back:]]
        held = np.zeros(len(front.v), dtype=bool)
        held[:back] = np.array(front.o[:back]) == 0
        src, both = found(front, nearest=lambda points, normals: np.full(len(points), 100.0) * np.where(
            (normals[:, 2] > 0) == (points[:, 2] > deep / 2), 1.0, np.inf), held=held)
        rear, = (wall for wall in both if wall.axes[2][2] < 0)
        self.assertFalse(np.isin(np.flatnonzero(src.tri_o == 1), rear.rows).any())

    @needs_llvm
    def test_a_frame_leaves_the_facade_inside_it_to_its_own_wall(self):
        """Stone round a whole front, open at the ground, with brick close behind."""
        scene = Scene()
        for box in ((0, 0, 40, 400), (560, 0, 600, 400), (40, 360, 560, 400)):
            grid(scene, box, 0.0, 6, 0)
        src, both = found(grid(scene, (40, 0, 560, 360), -10.0, 12, 1))
        front, = (wall for wall in both if wall.plane < -5)
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), front.rows).all())
        self.assertFalse(any((src.tri_o[wall.rows] == 1).any() for wall in both if wall is not front))

    @needs_llvm
    def test_a_doors_own_picture_goes_into_the_wall_around_it(self):
        """Large leaves are a wall of their own at first; the arch between the two would be torn."""
        src, (wall,) = found(self.doorway(-LAYER - 6.0, box=(160.0, 0.0, 320.0, 260.0)))
        self.assertEqual(len(wall.rows), len(src.tri_v))

    @needs_llvm
    def test_the_outline_covers_a_pane_taken_from_an_opening_at_its_edge(self):
        door = (160.0, 0.0, 240.0, 220.0)
        src, (wall,) = found(grid(house(window=door, pane=None, steps=6), door, -20.0, 1, 1, 1))
        self.assertTrue(np.isin(np.flatnonzero(src.tri_o == 1), wall.rows).all())
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH, delta=1)

    @needs_llvm
    def test_what_is_seen_from_behind_is_no_wall(self):
        self.assertEqual(found(house(), nearest=lambda points, normals: np.full(len(points), 100.0))[1], [])

    @needs_llvm
    def test_a_wall_that_saves_little_stays(self):
        self.assertEqual(found(house(pane=None))[1], [])

    @needs_llvm
    def test_a_wall_counts_only_what_it_takes_itself(self):
        """What a wall beside it took is no saving of its own: it waits for the looser flatness, or stays."""
        scene = grid(house(), (0, HIGH, WIDE, 2 * HIGH), -LAYER - 0.5, 2, 2)
        _, (wall,) = found(grid(scene, (0, HIGH - 4, WIDE, HIGH + 4), 1.0, 12, 3))
        self.assertAlmostEqual(wall.plane, 0.0)

    @needs_llvm
    def test_a_sign_in_the_wall_keeps_its_place(self):
        sign = SimpleNamespace(points=np.array([(20, 20, 0), (100, 20, 0), (100, 60, 0), (20, 60, 0)], float),
                               faces=np.array([(0, 1, 2), (0, 2, 3)]))
        _, (wall,) = found(house(), signs=[sign])
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH - 80 * 40, delta=1)

    @needs_llvm
    def test_a_wall_runs_on_behind_a_sign_that_stands_off_it(self):
        """Cut to the sign's edge, a steep look would pass between the two."""
        off = 0.75 * TEXEL
        sign = SimpleNamespace(points=np.array([(20, 20, off), (100, 20, off), (100, 60, off), (20, 60, off)], float),
                               faces=np.array([(0, 1, 2), (0, 2, 3)]))
        _, (wall,) = found(house(), signs=[sign])
        run = 2 * walls.TUCK * off
        self.assertAlmostEqual(wall.shape.area, WIDE * HIGH - (80 - run) * (40 - run), delta=1)

    @needs_llvm
    def test_held_triangles_stay(self):
        scene = house()
        held = np.zeros(len(scene.v), bool)
        held[np.array(scene.o) == 1] = True
        self.assertEqual(found(scene, held=held)[1], [])

    @needs_llvm
    def test_a_wall_takes_nothing_a_card_may_own(self):
        """Cards are chosen after the walls, so what they may choose is left to them: a material they always take, and
        a plant's leaves and blossoms."""
        plant = house(steps=6, pane=None)
        points, tris = leaves(200)
        for corners in points[tris] + [300, 100, -4]:
            plant.fan(corners, ((0, 0),) * 3, 2, 0)
        box = grid(house(steps=6, pane=None), (300, 100, 340, 140), 1.0, 2, 2, 1)
        for scene, always in ((box, ("print",)), (plant, ())):
            settings = SimpleNamespace(cards=SimpleNamespace(never=(), always=always), alpha_keep=0.5, seed=1,
                                       double_sided=(), walls=SimpleNamespace(texel=TEXEL, layers=False))
            src, views = scene.source(), SimpleNamespace(training=[], face_lens=1.0)
            with self.subTest(always), patch.object(selection, "nearest_seen", return_value=front_only), \
                    patch.object(selection, "open_views", return_value=[]), \
                    patch.object(selection, "drawn_focal", return_value=FOCAL):
                units = [ThinUnit(np.flatnonzero(src.tri_o == owner), np.zeros(3), np.eye(3), np.ones(3), 0)
                         for owner in (0, 2)]
                taken, units = selection.source_walls(SimpleNamespace(settings=settings), None, src, units, [],
                                                      lambda: (views, 64), lambda: None)
                rows = np.concatenate([wall.rows for wall in taken]) if taken else np.empty(0, int)
                self.assertGreater(len(rows), 0)
                self.assertFalse((src.tri_o[rows] == 2).any())
                self.assertEqual([unit.flush for unit in units], [True, False], "a card draws what no wall took")

    @needs_llvm
    def test_a_wall_prints_nothing_that_is_drawn_in_front_of_it(self):
        """What lies behind its plane it hides, so that it prints."""
        for height, printed in ((2.0, False), (-2.0, True)):
            scene = grid(house(steps=6, window=(300, 100, 340, 140), pane=None), (300, 100, 340, 140), height, 2, 2, 1)
            src = scene.source()
            other = src.tri_o == 2
            _, (wall,) = found(scene, held=other)
            bare, both = (texel(walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None, others=others), 306, 134)
                          for others in (np.zeros(len(other), bool), other))
            self.assertEqual(np.allclose(bare, both), printed)

    @needs_llvm
    def test_a_texel_under_a_moulding_takes_the_lit_walls_colour(self):
        """A coarse moulding bares the wall under it, which no light reached. Under an awning a view does."""
        for front, below, dark in ((True, True, False), (False, False, True)):
            scene = grid(house(steps=6, pane=None), WINDOW, -20.0, 1, 1)
            (x0, y0, x1, y1), out = (300, 60, 420, 100), 5 * TEXEL
            ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            for k in range(0 if below else 1, 4):
                a, b = ring[k], ring[(k + 1) % 4]
                scene.fan([(*a, 0), (*b, 0), (*b, out), (*a, out)], ((0, 0),) * 4, 2, 0)
            if front:
                grid(scene, (x0, y0, x1, y1), out, 1, 2)
            src, (wall,) = found(scene)
            self.assertFalse((src.tri_o[wall.rows] == 2).any())

            def light(points, *_, **__):
                inside = (points[:, 0] > x0) & (points[:, 0] < x1) & (points[:, 1] > y0) & (points[:, 1] < y1)
                return np.where(inside, 0.0, 0.5)[:, None]

            job = SimpleNamespace(settings=JOB.settings, bake=SimpleNamespace(ray_offset=0.01, ao=None))
            lit = SimpleNamespace(lights=[], indirect=SimpleNamespace(intensity=1.0), tonemap_white=1.0)
            with self.subTest(front=front), patch.object(walls, "light", light):
                made = walls.wall_pictures(wall, TEXEL, src, job, lit, None, None)
                self.assertGreater(texel(made, 280, 80).min(), 0.0)
                self.assertEqual([texel(made, x, 80).max() == 0 for x in (310, 360, 410)], [dark] * 3)

    @needs_llvm
    def test_pictures_cover_the_wall(self):
        src, (wall,) = found(house())
        made = walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None)
        area = 0.0
        for picture in made:
            corners = picture.points[picture.faces]
            turned = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
            self.assertTrue((turned[:, 2] > 0).all())
            area += turned[:, 2].sum() / 2
            self.assertLessEqual(max(picture.size / np.array(picture.tile.shape[1::-1])), TEXEL)
            across = picture.across()
            self.assertTrue((across > -1e-9).all() and (across < 1 + 1e-9).all())
        self.assertAlmostEqual(area, WIDE * HIGH, delta=1)
        # The pane prints its texture upright, its bright quarter at the top left.
        self.assertGreater(texel(made, 180, 200).min(), 4 * texel(made, 220, 140).max())

    @needs_llvm
    def test_an_outline_is_off_by_a_drawn_pixel_at_most(self):
        """Steps of half a pixel go, those of three stay."""
        for step, corners in ((0.5, 4), (3.0, 4 + 2 * 11)):
            scene = house()
            for k in range(12):
                scene.fan([(40 * k, HIGH, 0), (40 * k + 40, HIGH, 0), (40 * k + 40, HIGH + 4 + step * (k % 2), 0),
                           (40 * k, HIGH + 4 + step * (k % 2), 0)], ((0, 0),) * 4, 0, 0)
            _, (wall,) = found(scene)
            self.assertEqual(len(wall.shape.exterior.coords) - 1, corners)

    @needs_llvm
    def test_a_curtain_shows_through_clear_glass_and_no_leaf_is_printed(self):
        scene = house(pane=None, steps=6)
        scene.texture = picture_texture(alpha=0.0)
        grid(scene, WINDOW, -20.0, 1, 1, 1)
        grid(scene, WINDOW, -10.0, 1, 2, 2)
        grid(scene, (300, 100, 340, 140), 4.0, 1, 3, 1)
        src = scene.source()
        src.names.append("glass")
        src.textures.append(picture_texture(low=0.0, high=0.0))
        for level in src.textures[2].levels:
            level[..., 3] = 0.0
        wall, = walls.find_walls(src, front_only, FOCAL, TEXEL, np.zeros(len(src.tri_v), bool), log=lambda _: None)
        made = walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None)
        self.assertGreater(texel(made, 176, 200).min(), 0.5)
        self.assertGreater(texel(made, 320, 120).min(), 0.9)

    @needs_llvm
    def test_a_curtain_shows_however_near_behind_the_plane_it_hangs(self):
        """The picture hides what lies behind its plane, so nothing else would draw the curtain."""
        for depth in (0.0, 0.2, 0.9):
            with self.subTest(depth):
                scene = grid(house(pane=None, steps=6), WINDOW, -20.0, 1, 0)
                scene.texture = picture_texture(alpha=0.0)
                grid(scene, WINDOW, -depth * walls.FLAT * TEXEL, 1, 1, 1)
                src, (wall,) = found(scene)
                made = walls.wall_pictures(wall, TEXEL, src, JOB, None, None, None)
                self.assertLess(texel(made, 230, 130).max(), 0.3)
                self.assertGreater(texel(made, 200, 170).min(), 0.9)


if __name__ == "__main__":
    unittest.main()
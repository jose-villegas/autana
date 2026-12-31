"""Which cut-out faces the importer draws from both sides, and how both sides are lit."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.shade import sided_light  # noqa: E402
from r3d.source.leaf_sides import with_leaf_sides  # noqa: E402
from tests import soup  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

CUT, SOLID = SimpleNamespace(levels=[np.zeros((2, 2, 4))]), None
QUAD = np.array([[0.0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]])
QUAD_FACES = np.array([[0, 1, 2], [0, 2, 3]])
BOX = soup.box((1, 1, 1))


def source(*objects, textures=(CUT,), listed=()):
    """A source of (points, triangles, material) objects whose import lists the names `listed`."""
    base = np.cumsum([0] + [len(points) for points, *_ in objects])
    faces = np.concatenate([tris + first for (_, tris, _), first in zip(objects, base)])
    names = [f"m{i}" for i in range(len(textures))]
    return with_leaf_sides(SimpleNamespace(
        p=np.concatenate([points for points, *_ in objects]), tri_v=faces,
        tri_m=np.concatenate([np.full(len(tris), material) for _, tris, material in objects]),
        tri_o=np.concatenate([np.full(len(tris), i) for i, (_, tris, _) in enumerate(objects)]),
        names=names, textures=list(textures), materials={name: {"Kd": (1, 1, 1)} for name in names}), listed)


class LeafSides(unittest.TestCase):
    def test_an_open_cut_out_sheet_is_drawn_from_both_sides(self):
        src = source((QUAD, QUAD_FACES, 0))
        self.assertEqual(src.double_sided, {"m0"})
        self.assertTrue(src.two_sided)
        self.assertEqual(src.names, ["m0"])

    def test_a_solid_sheet_and_a_closed_cut_out_box_keep_one_side(self):
        src = source((QUAD, QUAD_FACES, 1), (BOX.vertices, BOX.faces, 0), textures=(CUT, SOLID))
        self.assertEqual(src.double_sided, frozenset())
        self.assertFalse(src.two_sided)

    def test_a_sheet_modelled_back_to_back_already_has_both_sides(self):
        self.assertEqual(source((QUAD, np.concatenate([QUAD_FACES, QUAD_FACES[:, ::-1]]), 0)).double_sided, frozenset())

    def test_the_objects_of_one_material_are_judged_apart(self):
        src = source((QUAD, QUAD_FACES, 0), (BOX.vertices + 5, BOX.faces, 0))
        double = np.array([name in src.double_sided for name in src.names])[src.tri_m]
        np.testing.assert_array_equal(double, src.tri_o == 0)
        self.assertEqual(len(src.names), len(src.textures))
        self.assertIs(src.textures[1], CUT)
        self.assertEqual(src.materials[src.names[1]], src.materials["m0"])

    def test_a_few_closed_leaves_do_not_split_a_crown(self):
        crown = soup.concatenate([soup.Soup(QUAD * 9, QUAD_FACES), soup.box((0.5, 0.5, 0.5))])
        self.assertEqual(source((crown.vertices, crown.faces, 0)).names, ["m0"])

    def test_a_listed_solid_material_stays_double(self):
        self.assertEqual(source((QUAD, QUAD_FACES, 0), textures=(SOLID,), listed={"m0", "absent"}).double_sided, {"m0"})

    def test_a_triangle_without_a_material_is_no_leaf(self):
        for textures in ((), (CUT,)):
            with self.subTest(materials=len(textures)):
                self.assertFalse(source((QUAD, QUAD_FACES, -1), textures=textures).two_sided)


@needs_llvm
class SidedLight(unittest.TestCase):
    def lit(self, double):
        scene = SimpleNamespace(lights=[soup.sun(direction=(0.0, 1.0, 0.0))], indirect=SimpleNamespace(intensity=1.0),
                                tonemap_white=1.0)
        job = SimpleNamespace(bake=SimpleNamespace(ao=None, ray_offset=0.01))
        points, down = np.zeros((2, 3)), np.tile([0.0, -1.0, 0.0], (2, 1))
        front, back = np.full((2, 3), 0.5), np.full((2, 3), 0.2)
        return np.split(sided_light(points, down, np.array(double), front, back, soup.Open(), scene, job), 2, axis=1)

    def test_both_sides_of_a_two_sided_point_take_the_brighter_side(self):
        front, back = self.lit([True, True])
        self.assertGreater(back.min(), 0)
        self.assertGreater(front.min(), back.max(), "each side keeps its own albedo")

    def test_a_one_sided_point_keeps_the_light_of_its_front(self):
        front, back = self.lit([False, True])
        self.assertEqual(int(front[0].max()), 0)
        self.assertEqual(int(back[0].max()), 0)
        self.assertGreater(front[1].min(), 0)


if __name__ == "__main__":
    unittest.main()
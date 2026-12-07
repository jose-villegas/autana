"""Checks the impostor level: a carved prototype's crossed cards, their silhouette and depth errors, and their pages."""

import pathlib
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.objects.instances import Instance  # noqa: E402
from tests.r3d_env import needs_llvm  # noqa: E402

SIDE = 8.0
BOX = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
BOX_TRIANGLES = np.array([[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
                          [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]])


def plate(width, height, z):
    """A double-sided upright plate of `width` by `height` at depth `z`, its lower edge on the floor."""
    p = np.array([[0, 0, z], [width, 0, z], [0, height, z], [width, height, z]], float)
    t = np.array([[0, 1, 2], [2, 1, 3], [0, 2, 1], [2, 3, 1]])
    return p, t


def source_of(root, objects):
    """An untextured OBJ import of `objects` (name -> (positions, triangles)) in `root`, loaded."""
    from r3d.import_settings import load_import_settings
    from r3d.mesh_source import load_source

    (root / 'source.mtl').write_text('newmtl solid\nKd 0.5 0.5 0.5\n')
    lines, base = ['mtllib source.mtl'], 1
    for name, (p, t) in objects.items():
        lines += [f'o {name}', 'usemtl solid'] + ['v ' + ' '.join(map(str, row)) for row in p]
        lines += ['f ' + ' '.join(str(base + i) for i in tri) for tri in t]
        base += len(p)
    (root / 'source.obj').write_text('\n'.join(lines))
    path = root / 'mesh.import.toml'
    path.write_text('[source]\npath = "source.obj"\ncredit = "synthetic"\n[output]\nname = "mesh"\n'
                    '[geometry]\nalpha_mask = { keep_alpha = 0.5 }\n')
    settings = load_import_settings(path)
    return settings, load_source(settings)


def carved_of(src, obj):
    """A carved shape with object `obj` as its one copy, placed where it stands."""
    return dict(copies=[(Instance(str(obj), np.eye(3), np.zeros(3), False, 0.0), None)])


@needs_llvm
class ImpostorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)

    def test_a_solid_box_makes_crossed_cards_whose_error_is_its_worst_measure(self):
        from r3d.cards.impostor import make_impostor

        settings, src = source_of(self.root, {'box': (BOX * SIDE, BOX_TRIANGLES)})
        impostor = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed)
        self.assertIsNotNone(impostor)
        cards = len(impostor.shape['page_of_card'])
        self.assertTrue(3 <= cards <= 4, cards)
        self.assertEqual(len(impostor.shape['tris']), 2 * cards)
        self.assertEqual(impostor.error, max(impostor.silhouette, impostor.depth))
        self.assertLess(impostor.silhouette, SIDE / 8, "the box's outline is kept within a fraction of its side")
        self.assertLess(impostor.openness, 0.05, "a box has no holes")

    def test_an_open_deep_shape_has_more_depth_error_and_openness_than_a_solid_one_of_its_size(self):
        from r3d.cards.impostor import make_impostor

        front, front_t = plate(SIDE, SIDE / 2, 0.)
        back, back_t = plate(SIDE, SIDE, SIDE)
        leg, leg_t = plate(SIDE / 8, SIDE / 2, SIDE / 2)
        frame = np.concatenate([front, back, leg]), np.concatenate([front_t, back_t + 4, leg_t + 8])
        settings, src = source_of(self.root, {'box': (BOX * SIDE, BOX_TRIANGLES), 'frame': frame})
        box = make_impostor(src, carved_of(src, 0), settings.alpha_keep, settings.seed)
        open_frame = make_impostor(src, carved_of(src, 1), settings.alpha_keep, settings.seed)
        self.assertGreater(open_frame.depth, box.depth)
        self.assertGreater(open_frame.openness, box.openness)

    def test_the_impostor_lies_in_the_first_copys_frame(self):
        from r3d.cards.impostor import make_impostor

        shift = np.array([3 * SIDE, 0., 0.])
        settings, src = source_of(self.root, {'box': (BOX * SIDE + shift, BOX_TRIANGLES)})
        carved = dict(copies=[(Instance('0', np.eye(3), shift, False, 0.0), None)])
        impostor = make_impostor(src, carved, settings.alpha_keep, settings.seed)
        positions = impostor.shape['positions']
        self.assertLess(positions[:, 0].max(), 1.01 * SIDE)
        self.assertGreater(positions[:, 0].min(), -0.01 * SIDE)


class ImpostorPageTests(unittest.TestCase):
    def test_a_sized_page_is_the_smallest_square_that_holds_the_masks(self):
        from r3d.cards.pages import pack_pages

        masks = [np.ones((32, 32), bool) for _ in range(4)]
        pages, rects = pack_pages(masks, side=None)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].shape, (128, 128))
        self.assertEqual(sorted(rect[0] for rect in rects), [0, 0, 0, 0])
        full, _ = pack_pages(masks)
        self.assertEqual(full[0].shape[0], 256)


if __name__ == '__main__':
    unittest.main()

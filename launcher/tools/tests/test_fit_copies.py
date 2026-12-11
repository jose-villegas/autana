"""Fit copies: masked copies hide their card matches, and impostor-only copies hide their source objects."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import lcol_asset, mesh_bundle  # noqa: E402
from r3d.batch.copy_batches import FAR_CARDS  # noqa: E402
from r3d.cards import CARD_MATCH_OBJECTS  # noqa: E402
from r3d.fit.copies import drawn_mesh, hidden_cards, placed_copy_cuts  # noqa: E402
from r3d.lit_mesh import build_lit_mesh, bundle_entries, read_lit_mesh  # noqa: E402
from r3d.texture import texture_asset as ltex, uv_transfer as luvs  # noqa: E402

LEAF = dict(material='leaf')
CARD = 'card'
FAR = CARD + mesh_bundle.far_suffix(FAR_CARDS)


def masked_entries(*meshes):
    """The UV and one-page MASK1 texture entries that make each mesh a masked copy (fit.copies.masked_copies)."""
    triangle = np.array([[0, 1, 2]])
    positions = np.array([[0., 0., 0.], [2., 0., 0.], [0., 2., 0.]])
    shape = NS(pos=positions, tris=triangle, clusters=[(0, 3, 0, 1)])
    uvs = luvs.pack_luvs(luvs.card_luvs(shape, np.zeros((3, 2)), [0]))
    texture = ltex.pack_ltex(ltex.mask_texture(np.ones((4, 4), bool), 1))
    colours = lcol_asset.encode(lcol_asset.RGB888, 3, 0, [bytes(9)])
    entries = []
    for name in meshes:
        mesh = build_lit_mesh(positions, np.full((3, 3), 128), triangle, np.ones(1), colourless=True)
        entries += bundle_entries(name, mesh)
        entries += [(lcol_asset.name_for_mesh(name), lcol_asset.TYPE, colours),
                    (luvs.name_for_mesh(name), luvs.TYPE, uvs), (luvs.texture_name(name, 0), ltex.TYPE, texture)]
    return entries


def copy_row(mesh, source, *, far_error=None):
    """One placed copy of `mesh`, drawn from source object `source`, with its card match."""
    return dict(name=f'copy_{source}', mesh=mesh, colour_set=0, matrix=np.eye(3).tolist(), position=[0., 0., 0.],
                owner='mesh', first=source, source=source, match=dict(LEAF),
                fars=[] if far_error is None else [dict(mesh=FAR, kind=FAR_CARDS, error=far_error,
                                                        views=0, symmetric=0)])


def hidden_for(rows, *meshes):
    """hidden_cards() of a bundle holding `rows` and the masked entries of `meshes`, as written and read back."""
    data = mesh_bundle.encode(masked_entries(*meshes), rows)
    return hidden_cards(*mesh_bundle.decode(data))


class HiddenCopyTests(unittest.TestCase):
    def test_a_far_copy_hides_its_source_object_and_adds_no_card_match(self):
        # The far rows carry a match too: it must not reach the camera references.
        rows = [copy_row(FAR, 'leaf_a', far_error=0), copy_row(FAR, 'leaf_b', far_error=0)]
        self.assertEqual(hidden_for(rows, FAR), ({CARD_MATCH_OBJECTS: ['leaf_a', 'leaf_b']},))

    def test_a_card_copy_adds_its_card_match_and_no_objects_entry(self):
        self.assertEqual(hidden_for([copy_row(CARD, 'leaf_a')], CARD), (LEAF,))

    def test_mixed_rows_give_the_card_match_and_the_impostor_source_object(self):
        rows = [copy_row(CARD, 'leaf_a'), copy_row(FAR, 'leaf_b', far_error=0)]
        self.assertEqual(hidden_for(rows, CARD, FAR), (LEAF, {CARD_MATCH_OBJECTS: ['leaf_b']}))

    def test_a_card_with_a_far_level_still_hides_its_card_match(self):
        rows = [copy_row(CARD, 'leaf_a', far_error=1)]
        self.assertEqual(hidden_for(rows, CARD, FAR), (LEAF,))

    def test_no_copy_rows_hide_nothing(self):
        self.assertEqual(hidden_for([]), ())


def cut_bundle(path, *rows):
    """Write a view with a cut quad and rest geometry outside the frame."""
    points = np.array([[-1., -1., 0.], [1., -1., 0.], [1., 1., 0.], [-1., 1., 0.]])
    tris = np.array([[0, 1, 2], [0, 2, 3]])
    rgb = np.full((len(points), 3), lcol_asset.STORED_CHANNEL_MAX)
    mesh = build_lit_mesh(points, rgb, tris, np.ones(len(tris)), colourless=True)
    entries = bundle_entries(CARD, mesh)
    packed = next(blob for name, _, blob in entries if name == CARD)
    stored = read_lit_mesh(packed)
    side = 4
    uv = (stored.pos[:, :2] / stored.position_scale + 1) * (side << luvs.UV_SHIFT) / 2
    pages = luvs.card_luvs(stored, uv.round(), [0] * len(stored.clusters))
    mask = np.tile([True, True, False, False], (side, 1))
    rgb_page = np.zeros((*mask.shape, 3))
    rgb_page[:side // 2, :, 0] = 1.
    rgb_page[side // 2:, :, 2] = 1.
    texture = ltex.cut_texture(mask, rgb_page, 1)
    colours = lcol_asset.pack_rows(lcol_asset.RGB888, np.full_like(stored.pos, lcol_asset.STORED_CHANNEL_MAX))
    entries += [(lcol_asset.name_for_mesh(CARD), lcol_asset.TYPE,
                 lcol_asset.encode(lcol_asset.RGB888, len(stored.pos), 0, [colours])),
                (luvs.name_for_mesh(CARD), luvs.TYPE, luvs.pack_luvs(pages)),
                (luvs.texture_name(CARD, 0), ltex.TYPE, ltex.pack_ltex(texture))]
    rest = build_lit_mesh(points + [3., 0., 0.], rgb, tris, np.ones(len(tris)))
    path.write_bytes(mesh_bundle.encode(entries + bundle_entries('rest', rest), list(rows)))
    return path


class MaskedOccluderTests(unittest.TestCase):
    def test_only_a_copy_with_visible_replaced_source_is_drawn(self):
        with tempfile.TemporaryDirectory() as work:
            path = pathlib.Path(work) / 'mesh.bundle'
            hidden = copy_row(CARD, 'leaves') | dict(source_triangles=[0])
            visible = copy_row(CARD, 'pocket') | dict(match=None, source_triangles=[1])
            alpha = drawn_mesh(cut_bundle(path, hidden))
            opening = drawn_mesh(cut_bundle(path, visible))
            self.assertEqual(len(alpha.tris), 2)
            self.assertEqual(len(opening.tris), 4)
            self.assertIsNone(placed_copy_cuts(path, False).rgb)

    def test_a_cut_quad_draws_its_texture_and_leaves_clear_texels(self):
        try:
            import nvdiffrast.torch  # noqa: F401
            import torch
        except ImportError:
            self.skipTest("needs CUDA, PyTorch and nvdiffrast")
        if not torch.cuda.is_available():
            self.skipTest("needs CUDA")
        from r3d.appearance_simplify import Renderer

        with tempfile.TemporaryDirectory() as work:
            row = copy_row(CARD, 'pocket') | dict(match=None, source_triangles=[0])
            mesh = drawn_mesh(cut_bundle(pathlib.Path(work) / 'mesh.bundle', row))
        device, size = 'cuda', (16, 16)
        render = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, device,
                          cut_pages=mesh.cut_pages)
        points = torch.as_tensor(mesh.points, dtype=torch.float32, device=device)
        colours = torch.as_tensor(mesh.rgb, dtype=torch.float32, device=device)
        image = render(points, colours, torch.eye(4, device=device)).cpu().numpy()
        np.testing.assert_array_equal(image[12, 4], [1., 0., 0.])
        np.testing.assert_array_equal(image[4, 4], [0., 0., 1.])
        np.testing.assert_array_equal(image[8, 12], [0., 0., 0.])


if __name__ == '__main__':
    unittest.main()

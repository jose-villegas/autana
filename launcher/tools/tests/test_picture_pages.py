"""Pictures packed onto shared INDEX4 pages: each reads its own texels at every level and draws its own colours."""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from build.c_header import read_define  # noqa: E402
from r3d.texture import picture_pages as pages, scaled_texture, texture_asset as ltex  # noqa: E402

TINT_DARK = read_define(ltex.OWNER.with_name("r3d_texture_tint.h"), "R3D_TEXTURE_TINT_DARK")

RED, BLUE = (0.5, 0.04, 0.04), (0.04, 0.05, 0.5)
CREAM, NAVY = (0.8, 0.7, 0.5), (0.02, 0.03, 0.12)


def striped(height, width, ground, stroke):
    """A ground with a band of `stroke` over its middle half, linear."""
    out = np.empty((height, width, 3))
    out[:] = ground
    out[height // 4:height * 3 // 4, width // 4:width * 3 // 4] = stroke
    return out


def drawn(page, place, mean, level=0):
    """What the board shows of a tile under white light: its palette over ONE, lit at its vertices' luminance in their
    hue, or in the page's tint where they are too dark for one (r3d_texture_tint.c)."""
    indexed = np.asarray(page.indexed.levels[level])
    x, y, w, h = (value >> level for value in (place.x, place.y, place.width, place.height))
    palette = np.asarray(page.indexed.palette, dtype=float) * (1 << page.scale) / ltex.ONE
    hue = np.array(page.indexed.tint, dtype=float) if mean.sum() < TINT_DARK else mean
    return palette[indexed[y:y + h, x:x + w]] * hue * (mean @ pages.LUMA) / (hue @ pages.LUMA)


class PicturePagesTests(unittest.TestCase):
    def test_a_tile_draws_its_picture_at_every_level(self):
        picture = striped(64, 32, RED, CREAM)
        packed = pages.picture_pages([picture])
        (page,), (place,) = packed.pages, packed.places
        want = picture
        for level in range(pages.LEVELS):
            shown = 255 * want ** (1 / ltex.GAMMA)
            np.testing.assert_allclose(drawn(page, place, packed.means[0], level), shown, atol=8)
            want = want.reshape(want.shape[0] // 2, 2, want.shape[1] // 2, 2, 3).mean(axis=(1, 3))

    def test_lit_pictures_stand_on_a_light_level_and_keep_their_colours(self):
        rng = np.random.default_rng(3)
        pictures = [striped(16, 32, ground, stroke) for ground, stroke in rng.uniform(0.02, 0.9, (40, 2, 3))]
        pictures.append(np.ones((8, 8, 3)))
        packed = pages.picture_pages(pictures, lit=True)
        level = packed.means @ pages.LUMA * (pages.LIGHT_LEVELS - 1) / 255
        self.assertEqual(packed.means.tolist(), np.rint(packed.means).tolist())
        self.assertLess((level % 1).max(), 1 / 16)
        for picture, place, mean in zip(pictures, packed.places, packed.means):
            np.testing.assert_allclose(drawn(packed.pages[place.page], place, mean), 255 * picture ** (1 / ltex.GAMMA),
                                       atol=8)

    def test_a_coloured_picture_keeps_its_white(self):
        WHITE = (0.8, 0.8, 0.8)
        for name, ground in (("red sign", (0.6, 0.01, 0.01)), ("blue plate", (0.01, 0.015, 0.09)),
                             ("no blue", (0.5, 0.3, 0.0)), ("dark", (0.002, 0.0005, 0.0005))):
            with self.subTest(name):
                picture = np.empty((64, 64, 3))
                picture[:] = ground
                picture[:4] = WHITE if name != "dark" else (0.02, 0.02, 0.02)
                packed = pages.picture_pages([picture])
                np.testing.assert_allclose(drawn(packed.pages[0], packed.places[0], packed.means[0]),
                                           255 * picture ** (1 / ltex.GAMMA), atol=8)

    def test_tiles_do_not_overlap_and_keep_whole_texels_at_the_last_level(self):
        pictures = [striped(*size, RED, CREAM) for size in ((128, 24), (64, 64), (32, 40), (8, 16), (64, 24))]
        packed = pages.picture_pages(pictures)
        used = [np.zeros((len(page.indexed.levels[0]),) * 2, int) for page in packed.pages]
        for place, picture in zip(packed.places, pictures):
            self.assertEqual((place.height, place.width), picture.shape[:2])
            self.assertFalse(np.any(np.array(place[1:]) % pages.ALIGN))
            used[place.page][place.y:place.y + place.height, place.x:place.x + place.width] += 1
        self.assertEqual(max(page.max() for page in used), 1)
        self.assertEqual(sum(page.sum() for page in used), sum(p.shape[0] * p.shape[1] for p in pictures))

    def test_a_page_is_the_smallest_that_holds_its_tiles(self):
        packed = pages.picture_pages([striped(32, 24, RED, CREAM)])
        self.assertEqual(len(packed.pages[0].indexed.levels[0]), 32)

    def test_small_tiles_fill_the_page_beside_a_full_height_one(self):
        rng = np.random.default_rng(5)
        pictures = [striped(128, 24, RED, CREAM)] + [striped(40, 48, RED * np.array(k), CREAM)
                                                     for k in rng.uniform(0.98, 1.0, 5)]
        packed = pages.picture_pages(pictures, loss=255)
        self.assertEqual([len(page.indexed.levels[0]) for page in packed.pages], [128])

    def test_pictures_stay_apart_where_one_page_costs_more(self):
        # 64 + 64 across needs a 128 page: four times one 64 page, where two hold the pair.
        packed = pages.picture_pages([striped(64, 64, RED, CREAM), striped(64, 64, CREAM, RED)], loss=255)
        self.assertEqual([len(page.indexed.levels[0]) for page in packed.pages], [64, 64])

    def test_a_dark_picture_with_bright_strokes_takes_a_scale(self):
        picture = np.empty((64, 64, 3))
        picture[:] = (0.01, 0.01, 0.01)
        picture[:8] = 0.9
        packed = pages.picture_pages([picture])
        self.assertGreater(packed.pages[0].scale, 0)
        self.assertTrue(packed.pages[0].always)
        shown = drawn(packed.pages[0], packed.places[0], packed.means[0])
        np.testing.assert_allclose(shown[0, 0], 255 * 0.9 ** (1 / ltex.GAMMA), atol=8)

    def test_a_shadow_keeps_its_hue_among_many_greys(self):
        """A yellow wall's shadow lies near dark greys by its channels alone, and turns green."""
        rng = np.random.default_rng(7)
        shown = np.repeat(rng.uniform(0, 250, (128, 128, 1)), 3, axis=2)
        shown[:4] = rng.uniform(0.9, 1.1, (4, 128, 1)) * (84, 79, 56)
        packed = pages.picture_pages([(shown / 255) ** ltex.GAMMA], lit=True)
        shadow = drawn(packed.pages[0], packed.places[0], packed.means[0])[:4].mean(axis=(0, 1))
        self.assertGreater(shadow[0] - shadow[2], 20)

    def test_pictures_share_a_palette_only_where_both_hold(self):
        alike = pages.picture_pages([striped(32, 32, RED, CREAM), striped(32, 32, RED, CREAM)])
        self.assertEqual(len(alike.pages), 1)
        rng = np.random.default_rng(3)
        colours = [rng.uniform(0.0, 1.0, (16, 3)) * tint for tint in (RED, BLUE)]
        noisy = [np.repeat(np.repeat(own[rng.integers(0, 16, (8, 4))], 8, 0), 8, 1) for own in colours]
        apart = pages.picture_pages(noisy)
        self.assertEqual(len(apart.pages), 2)
        self.assertEqual(len(pages.picture_pages(noisy, loss=255).pages), 1)

    def test_the_same_picture_twice_is_stored_once(self):
        picture = striped(64, 32, NAVY, CREAM)
        packed = pages.picture_pages([picture, picture.copy()])
        self.assertEqual(packed.places[0], packed.places[1])

    def test_texels_run_over_the_tile_and_no_further(self):
        place = pages.Place(0, 32, 64, 24, 128)
        texels = pages.place_texels(place, np.array([[0, 0], [0.5, 0.25], [1, 1]]))
        np.testing.assert_allclose(texels[:2], [[32, 64], [44, 96]])
        np.testing.assert_allclose(texels[2], [56 - 1 / 16, 192 - 1 / 16])

    def test_the_bytes_repeat(self):
        pictures = [striped(64, 32, RED, CREAM), striped(32, 32, BLUE, CREAM)]
        first, second = ([scaled_texture.pack(page) for page in pages.picture_pages(pictures).pages] for _ in range(2))
        self.assertEqual(first, second)

    def test_a_tile_side_is_whole_steps_no_coarser_than_asked(self):
        self.assertEqual(pages.tile_sides((3.0, 50.0), 1.0), (8, 56))
        self.assertEqual(pages.tile_sides((50.0, 1000.0), 1.0), (8, pages.PAGE_SIDE))
        self.assertEqual(pages.tile_sides((38.0, 207.0), 0.1), (24, 128))

    def test_a_tile_that_is_no_page_tile_is_refused(self):
        for shape in ((60, 32), (256, 8)):
            with self.subTest(shape=shape), self.assertRaises(ValueError):
                pages.picture_pages([np.ones((*shape, 3))])


if __name__ == "__main__":
    unittest.main()

"""An LTEX palette's scale: one byte of the entry, everything else as without it."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d.texture import scaled_texture as scaled, texture_asset as ltex  # noqa: E402

PLAIN = ltex.Indexed((200, 100, 50), [(i, 2 * i, 255 - i) for i in range(ltex.COLOURS)],
                     [[[(x + y) % ltex.COLOURS for x in range(8)] for y in range(8)]])


class ScaledTextureTests(unittest.TestCase):
    def test_no_scale_is_the_plain_entry(self):
        entry = ltex.pack_ltex(PLAIN)
        self.assertEqual(scaled.pack(scaled.Scaled(PLAIN)), entry)
        self.assertEqual(scaled.unpack(entry), scaled.Scaled(PLAIN))

    def test_a_scale_changes_its_own_byte_only(self):
        entry = ltex.pack_ltex(PLAIN)
        for scale in range(1, scaled.SCALE_MAX + 1):
            texture = scaled.Scaled(PLAIN, scale)
            packed = scaled.pack(texture)
            self.assertEqual(scaled.unpack(packed), texture)
            self.assertEqual([at for at in range(len(entry)) if packed[at] != entry[at]], [scaled.AT_SCALE])

    def test_a_picture_that_always_draws_changes_its_own_byte_only(self):
        entry = ltex.pack_ltex(PLAIN)
        texture = scaled.Scaled(PLAIN, always=True)
        packed = scaled.pack(texture)
        self.assertEqual(scaled.unpack(packed), texture)
        self.assertEqual([at for at in range(len(entry)) if packed[at] != entry[at]], [scaled.AT_ALWAYS])

    def test_bad_scale_and_reserved_bytes_are_refused(self):
        for scale in (-1, scaled.SCALE_MAX + 1):
            with self.subTest(scale=scale), self.assertRaises(ValueError):
                scaled.pack(scaled.Scaled(PLAIN, scale))
        for at, value in ((scaled.AT_SCALE, scaled.SCALE_MAX + 1), (scaled.AT_ALWAYS, 2),
                          (scaled.AT_RESERVED, 1),
                          (scaled.AT_RESERVED + scaled.RESERVED_BYTES - 1, 1)):
            entry = bytearray(ltex.pack_ltex(PLAIN))
            entry[at] = value
            with self.subTest(at=at), self.assertRaises(ValueError):
                scaled.unpack(bytes(entry))


if __name__ == "__main__":
    unittest.main()

"""Named math calls and literal defines share the owning header values."""
import pathlib
import shutil
import sys
import tempfile
import unittest
from ctypes import c_int8, c_int16, c_int32, c_int64, c_uint8, c_uint16, c_uint32, c_uint64, sizeof

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools"))
from build.c_enum import read_define as read_tag_define, read_enum, tag_text, tag_value  # noqa: E402
from build.c_header import read_define  # noqa: E402
from build.math_constants import MATH_HEADERS, integer_defines  # noqa: E402


class CHeaderTests(unittest.TestCase):
    def test_integer_defines_folds_stdint_limits(self):
        for signed, unsigned in ((c_int8, c_uint8), (c_int16, c_uint16),
                                 (c_int32, c_uint32), (c_int64, c_uint64)):
            bits = sizeof(signed) * 8
            with self.subTest(bits=bits):
                values = integer_defines([f"#define UNSIGNED_MAX UINT{bits}_MAX\n"
                                          f"#define SIGNED_MAX INT{bits}_MAX\n"
                                          f"#define SIGNED_MIN INT{bits}_MIN\n"
                                          "#define SIGNED_RANGE (SIGNED_MAX - SIGNED_MIN)"])
                self.assertEqual(values["UNSIGNED_MAX"], unsigned(-1).value)
                self.assertEqual(values["SIGNED_MAX"], unsigned(-1).value // 2)
                self.assertEqual(values["SIGNED_MIN"], signed(values["SIGNED_MAX"] + 1).value)
                self.assertEqual(values["SIGNED_RANGE"], values["UNSIGNED_MAX"])

    def test_asset_type_define_reads_little_endian_tag(self):
        with tempfile.TemporaryDirectory() as temp:
            header = pathlib.Path(temp) / "values.h"
            header.write_text("#define ITEM_ASSET ASSET_TYPE('T', 'E', 'S', 'T')\n")
            tag = read_tag_define(header, "ITEM_ASSET")
            self.assertEqual(tag, int.from_bytes(b"TEST", "little"))
            self.assertEqual(tag_text(tag), "TEST")
            self.assertEqual(tag_value("TEST"), tag)

    def test_a_stdint_limit_reads_as_its_value(self):
        with tempfile.TemporaryDirectory() as temp:
            header = pathlib.Path(temp) / "values.h"
            header.write_text("#define WORD_MAX UINT16_MAX\n#define HALF (INT8_MAX + 1)\n")
            self.assertEqual(read_define(header, "WORD_MAX"), 0xFFFF)
            with self.assertRaises(RuntimeError):
                read_define(header, "HALF")

    def test_enum_counts_on_from_explicit_values(self):
        with tempfile.TemporaryDirectory() as temp:
            header = pathlib.Path(temp) / "values.h"
            header.write_text("typedef enum { OTHER } other_t;\n"
                              "typedef enum __attribute__((packed)) { A = 4, /* a, b */\n"
                              "    B, // c,\n    C_COUNT\n} c_t;\n")
            self.assertEqual(read_enum(header, "c_t"), {"A": 4, "B": 5, "C_COUNT": 6})

    def test_named_math_call_matches_literal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            shutil.copytree(ROOT / MATH_HEADERS, root / MATH_HEADERS)
            header = root / "values.h"
            header.write_text("#define AXIS ((vec3f_t){0.0F, 1.0F, 0.0F})\n"
                              "#define COLOR ((vec3f_t){1.0F, 1.0F, 1.0F})\n")
            expected = [read_define(header, name) for name in ("AXIS", "COLOR")]
            header.write_text("#define AXIS (vec3f_up())\n#define COLOR vec3f_one()\n")
            self.assertEqual([read_define(header, name) for name in ("AXIS", "COLOR")], expected)

    def test_prefixed_defines_keep_requested_order_and_literal_types(self):
        from build.c_header import read_defines

        with tempfile.TemporaryDirectory() as temp:
            header = pathlib.Path(temp) / "values.h"
            header.write_text('#define ITEM_COUNT 4U\n#define ITEM_LABEL "card"\n#define ITEM_AXIS {1, 2, 3}\n')
            self.assertEqual(read_defines(header, "ITEM_", ("AXIS", "COUNT", "LABEL")),
                             [(1, 2, 3), 4, "card"])
            self.assertEqual(read_defines(header, "ITEM_", ()), [])
            with self.assertRaisesRegex(RuntimeError, "ITEM_MISSING"):
                read_defines(header, "ITEM_", ("COUNT", "MISSING"))

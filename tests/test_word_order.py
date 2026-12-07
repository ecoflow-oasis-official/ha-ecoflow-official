"""Both PowerOcean families read multi-word values low word first (CD AB)."""

import struct
import unittest

import test_device_identity as identity
from test_device_identity import load_methods


CODEC = identity.load_codec()
HIGH = "high_word_first"
LOW = "low_word_first"


def reg(offset, dtype):
    return {"offset": offset, "dtype": dtype, "permission": "R", "length": 0}


class WordOrderTests(unittest.TestCase):
    def test_default_order_stays_high_word_first(self):
        self.assertEqual(CODEC["decode_value"]("UINT32", [0x0000, 0x2EE0]), 12000)
        self.assertEqual(CODEC["decode_value"]("INT32", [0xFFFF, 0xFFED]), -19)
        self.assertEqual(CODEC["decode_value"]("FLOAT", [0x4148, 0x0000]), 12.5)

    def test_low_word_first_covers_multiword_types(self):
        self.assertEqual(
            CODEC["decode_value"]("UINT32", [0x2EE0, 0x0000], 8, LOW), 12000)
        self.assertEqual(
            CODEC["decode_value"]("UINT32", [0xFFFD, 0x0000], 8, LOW), 65533)
        self.assertEqual(
            CODEC["decode_value"]("INT32", [0xFFED, 0xFFFF], 8, LOW), -19)
        self.assertEqual(
            CODEC["decode_value"]("FLOAT", [0x0000, 0x4148], 8, LOW), 12.5)

    def test_low_word_first_encode_roundtrip(self):
        for dtype, value in (("UINT32", 12000), ("UINT32", 65533),
                             ("INT32", -19), ("FLOAT", -123.4)):
            with self.subTest(dtype=dtype, value=value):
                words = CODEC["encode_value"](dtype, value, 8, LOW)
                self.assertEqual(
                    CODEC["decode_value"](dtype, words, 8, LOW), value)

    def test_single_register_types_ignore_order(self):
        self.assertEqual(
            CODEC["decode_value"]("UINT16", [0x3030], 8, LOW), 0x3030)
        self.assertEqual(
            CODEC["encode_value"]("INT16", -17, 8, LOW), [0xFFEF])
        self.assertEqual(
            CODEC["decode_value"]("STRING", [0x4553, 0x3232], 2, LOW), "ES22")

    def test_block_decode_uses_the_supplied_order(self):
        block = [reg(0x10, "UINT32"), reg(0x12, "INT16")]
        words = [0x2EE0, 0x0000, 0x3030]
        self.assertEqual(
            CODEC["decode_block"](block, words, LOW),
            {0x10: 12000, 0x12: 0x3030})

    def test_both_powerocean_products_are_low_word_first(self):
        namespace = load_methods("product_profiles.py", {})
        products = namespace["LOW_WORD_FIRST_PRODUCTS"]
        self.assertIn("PowerOcean", products)
        self.assertIn("PowerOcean Single Phase", products)
        for other in ("STREAM 5000", "STREAM AC 5000", "Delta4", "Delta4 Plus"):
            self.assertNotIn(other, products)


if __name__ == "__main__":
    unittest.main()
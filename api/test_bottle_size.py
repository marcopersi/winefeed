import unittest

from bottle_size import parse_bottle_size_dl


class TestBottleSize(unittest.TestCase):
    def test_ml(self):
        self.assertEqual(parse_bottle_size_dl("750ml"), 7.5)
        self.assertEqual(parse_bottle_size_dl("1500 ml"), 15.0)

    def test_cl(self):
        self.assertEqual(parse_bottle_size_dl("75cl"), 7.5)

    def test_liter(self):
        self.assertEqual(parse_bottle_size_dl("0.75L"), 7.5)
        self.assertEqual(parse_bottle_size_dl("1,5 l"), 15.0)

    def test_german_words(self):
        self.assertEqual(parse_bottle_size_dl("Magnumflaschen"), 15.0)
        self.assertEqual(parse_bottle_size_dl("Doppelmagnum"), 30.0)
        self.assertEqual(parse_bottle_size_dl("Flasche"), 7.5)

    def test_english_words(self):
        self.assertEqual(parse_bottle_size_dl("Magnum"), 15.0)
        # 50.0, not 45.0 -- confirmed live against a real Denz catalog
        # (catalog_sources/denzauktionen.py's own _UNIT_DL); 45.0 is
        # Rehoboam's distinct, smaller size.
        self.assertEqual(parse_bottle_size_dl("Jeroboam"), 50.0)
        self.assertEqual(parse_bottle_size_dl("Rehoboam"), 45.0)

    def test_unrecognized_returns_none(self):
        self.assertIsNone(parse_bottle_size_dl("some nonsense"))

    def test_empty_returns_none(self):
        self.assertIsNone(parse_bottle_size_dl(""))
        self.assertIsNone(parse_bottle_size_dl(None))


if __name__ == "__main__":
    unittest.main()

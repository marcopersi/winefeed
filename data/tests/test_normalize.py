import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from wine_resolution.normalize import normalize, is_valid_name  # noqa: E402

_FIXTURE_PATH = os.path.join(
    os.path.dirname(__file__), "fixtures", "normalize_parity_cases.json")


class TestNormalize(unittest.TestCase):
    def test_diacritics(self):
        self.assertEqual(normalize("Chateau Margaux"),
                         normalize("Château Margaux"))

    def test_petrus(self):
        self.assertEqual(normalize("Petrus"), normalize("Pétrus"))

    def test_apostrophe(self):
        self.assertEqual(normalize("L'Eglise-Clinet"),
                         normalize("L Eglise Clinet"))

    def test_double_dash(self):
        self.assertEqual(normalize("PENFOLDS Bin 95--Grange"),
                         normalize("PENFOLDS Bin 95 Grange"))

    def test_case_and_whitespace(self):
        self.assertEqual(normalize("  CHATEAU   MARGAUX "),
                         normalize("chateau margaux"))

    def test_none(self):
        self.assertEqual(normalize(None), "")

    def test_valid(self):
        self.assertTrue(is_valid_name("Château Margaux"))

    def test_invalid_number_only(self):
        self.assertFalse(is_valid_name("1"))
        self.assertFalse(is_valid_name("2"))

    def test_invalid_noise(self):
        self.assertFalse(is_valid_name("1 ^,,^^,,^"))

    def test_invalid_empty(self):
        self.assertFalse(is_valid_name(""))


class TestNormalizeParityFixture(unittest.TestCase):
    """Drift-protection: api/normalize.py is a vendored copy of this
    module (api/ and data/ are isolated siblings, see that module's own
    docstring). This shared fixture is also checked by api/test_normalize
    .py -- a change to either copy's behaviour without updating the other
    fails one of the two suites instead of silently diverging."""

    @classmethod
    def setUpClass(cls):
        with open(_FIXTURE_PATH, encoding="utf-8") as f:
            cls.cases = json.load(f)

    def test_equal_pairs(self):
        for a, b in self.cases["equal_pairs"]:
            with self.subTest(a=a, b=b):
                self.assertEqual(normalize(a), normalize(b))

    def test_valid_names(self):
        for name in self.cases["valid_names"]:
            with self.subTest(name=name):
                self.assertTrue(is_valid_name(name))

    def test_invalid_names(self):
        for name in self.cases["invalid_names"]:
            with self.subTest(name=name):
                self.assertFalse(is_valid_name(name))


if __name__ == "__main__":
    unittest.main()

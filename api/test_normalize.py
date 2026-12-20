"""Drift-protection for api/normalize.py, a vendored copy of
data/wine_resolution/normalize.py -- see that module's own docstring for
why it's vendored, not imported. Checks the same shared fixture as
data/tests/test_normalize.py (data/tests/fixtures/
normalize_parity_cases.json) so a behaviour change to either copy without
updating the other fails one of the two suites instead of silently
diverging.
"""
import json
import os
import unittest

from normalize import is_valid_name, normalize

_FIXTURE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "data", "tests", "fixtures",
    "normalize_parity_cases.json")


class TestNormalizeParityFixture(unittest.TestCase):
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

    def test_none(self):
        self.assertEqual(normalize(None), "")


if __name__ == "__main__":
    unittest.main()

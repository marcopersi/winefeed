"""Tests for the producer + wine reference-list matching (§4.2/4.3)."""
# pylint: disable=protected-access
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from wine_resolution.producer_match import ProducerMatcher


class TestProducerMatcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = ProducerMatcher()

    def test_match_producer_abbreviation(self):
        self.assertEqual(self.matcher.match_producer("J.F Coche-Dury"),
                         "Coche-Dury")

    def test_match_producer_full_name(self):
        self.assertEqual(self.matcher.match_producer("Weingut Bernhard Huber"),
                         "Weingut Bernhard Huber")

    def test_match_wine_synonym(self):
        self.assertEqual(
            self.matcher.match_wine("Coche-Dury", "Meursault Les Perrières"),
            "Meursault Perrières")

    def test_match_wine_schlossberg(self):
        self.assertEqual(
            self.matcher.match_wine("Weingut Bernhard Huber",
                                   "R Schlossberg GG"),
            "Hecklinger Schlossberg R Spätburgunder GG")

    def test_no_producer(self):
        self.assertIsNone(self.matcher.match_producer("Unbekannter Wein 1990"))


class TestMatchProducerAndWine(unittest.TestCase):
    """Confirmed real cases: a classification/state/provenance code sitting
    in the raw ``producer`` field (VdT, OHK, SBE, AGE, pure parse junk) is
    not a producer at all and must be treated like a missing producer,
    not carried through as a dead-end value -- see build_wines.py's
    _JUNK_PRODUCER_CODES for the confirmed evidence per code."""

    @classmethod
    def setUpClass(cls):
        import build_wines
        cls.build_wines = build_wines
        cls.matcher = ProducerMatcher()
        cls.producer_overrides = build_wines.load_producer_overrides()

    def test_vdt_code_rejected_falls_back_to_name_extraction(self):
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Weingut Bernhard Huber Spätburgunder", "VdT",
            self.producer_overrides)
        self.assertEqual(producer, "Weingut Bernhard Huber")

    def test_junk_parse_artifact_rejected(self):
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Unbekannter Wein 1990", "0",
            self.producer_overrides)
        self.assertIsNone(producer)

    def test_real_producer_is_not_rejected(self):
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Meursault Les Perrières", "Coche-Dury",
            self.producer_overrides)
        self.assertEqual(producer, "Coche-Dury")

    def test_exact_producer_override_applies(self):
        """Jacques Tatasciore is Domaine de la Rochette's own winemaker,
        used as the raw producer value by wermuth-sa/weinboerse -- curated
        in producer_alias_overrides.csv rather than producers.csv (see
        load_producer_overrides' docstring: "Jacques" alone collides with
        several unrelated, real producers via ProducerMatcher's fuzzy
        coverage match)."""
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Pinot Noir Les Margiles", "Jacques Tatasciore",
            self.producer_overrides)
        self.assertEqual(producer, "Domaine de la Rochette")

    def test_exact_producer_override_does_not_leak_into_fuzzy_match(self):
        """The bare token "Jacques" must not match the curated override by
        itself -- confirmed real collision risk (Jacques Prieur, Jacques
        Selosse, Jacquesson, Jean Jacques Confuron, ... all contain it)."""
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Beaune Greves", "Jacques Prieur",
            self.producer_overrides)
        self.assertEqual(producer, "Jacques Prieur")

    def test_comando_g_is_not_reattributed_to_roumier(self):
        """Confirmed real collision, same failure mode as "Jacques" above:
        "Comando G" (a real Sierra-de-Gredos producer) shares the single
        token "G" with producers.csv's own "G. Roumier" abbreviation
        alias for Domaine Georges Roumier -- ProducerMatcher's general
        coverage match silently reattributed every one of 1290 real lots
        (84 distinct wine groups, e.g. "Vinos de Madrid") to Roumier
        before producer_alias_overrides.csv curated this exact string."""
        _, producer = self.build_wines._match_producer_and_wine(
            self.matcher, "Vinos de Madrid", "Comando G",
            self.producer_overrides)
        self.assertEqual(producer, "Comando G")


if __name__ == "__main__":
    unittest.main()

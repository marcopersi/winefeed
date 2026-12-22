import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from wine_resolution.normalize import normalize  # noqa: E402
from wine_resolution import mixed_lots as m  # noqa: E402


def lot(wine, wine_key=None, vintage=None, mixed_lot=None, description=None):
    return {
        "wine": wine,
        "wine_key": wine_key if wine_key is not None else normalize(wine),
        "vintage": vintage,
        "mixed_lot": mixed_lot,
        "description": description,
    }


class TestMixedLots(unittest.TestCase):
    def test_provider_flag(self):
        kind, reason, _ = m.classify_group([
            lot("Château Margaux", mixed_lot=1)])
        self.assertEqual(kind, m.KIND_MIXED)
        self.assertEqual(reason, "provider-flag")

    def test_multiple_wines(self):
        kind, reason, _ = m.classify_group([
            lot("Château Margaux"), lot("Château Latour")])
        self.assertEqual(kind, m.KIND_MIXED)
        self.assertEqual(reason, "multiple-wines")

    def test_multiple_vintages_same_wine(self):
        kind, reason, _ = m.classify_group([
            lot("Château Margaux", vintage=2005),
            lot("Château Margaux", vintage=2009)])
        self.assertEqual(kind, m.KIND_MIXED)
        self.assertEqual(reason, "multiple-vintages")

    def test_duplicate_component_not_mixed(self):
        kind, _, _ = m.classify_group([
            lot("Château Margaux", vintage=2005),
            lot("Château Margaux", vintage=2005)])
        self.assertEqual(kind, m.KIND_SINGLE)

    def test_collection_word_not_mixed(self):
        kind, _, _ = m.classify_group([
            lot("Taittinger Collection Artist Series")])
        self.assertEqual(kind, m.KIND_SINGLE)

    def test_keyword_evidence(self):
        kind, reason, _ = m.classify_group([
            lot("Mixed lot Bordeaux")])
        self.assertEqual(kind, m.KIND_MIXED)
        self.assertEqual(reason, "keyword-evidence")

    def test_plural_mixed_lots_matches(self):
        # Senior-review finding: \b(mixed\s+lot|...)\b failed to match
        # plurals ("mixed lots", "assortments", "selections") because a
        # trailing \b can't match before a plural "s" (no boundary
        # between two word characters) -- the old direct SQL LIKE had no
        # such gate and caught these. matches_keyword() must too.
        kind, reason, _ = m.classify_group([
            lot("Mixed lots of Bordeaux 1975")])
        self.assertEqual(kind, m.KIND_MIXED)
        self.assertEqual(reason, "keyword-evidence")

    def test_plural_assortments_matches(self):
        self.assertTrue(m.matches_keyword("Various assortments of Burgundy"))

    def test_tasting_note_mixed_fruit_not_mixed(self):
        # Senior-review finding: a bare "mixed" keyword (dropped during
        # #93 work after this was confirmed against the real DB) also
        # fires on ordinary tasting-note language for a genuinely single
        # wine ("mixed spices", "mixed fruit", "mixed citrus notes"), not
        # just lot-composition language -- _KEYWORD deliberately stays
        # scoped to "mixed lot"/"mixed case".
        kind, _, _ = m.classify_group([
            lot("Château Margaux 2005",
                description="plenty of mixed spices with hints of prune")])
        self.assertEqual(kind, m.KIND_SINGLE)

    def test_no_wine_name(self):
        kind, _, _ = m.classify_group([lot(None)])
        self.assertEqual(kind, m.KIND_UNKNOWN)


class TestRepeatedVintageSeparator(unittest.TestCase):
    def test_single_marker_not_flagged(self):
        # One "--Vintage" marker is just that one wine's own vintage
        # separator, not evidence of a bundled multi-item lot.
        self.assertFalse(m.has_repeated_vintage_separator(
            "Château Latour--Vintage 1990 (6)"))

    def test_repeated_marker_flagged(self):
        self.assertTrue(m.has_repeated_vintage_separator(
            "Château Palmer--Vintage 1991. C.B. (6) Château L'Angélus"
            "--Vintage 1992. C.B. (6)"))

    def test_french_millesime_variant_flagged(self):
        self.assertTrue(m.has_repeated_vintage_separator(
            "Château Gilette--Millésime/Vintage 1940 (1) Château Gilette,"
            " Doux--Millésime/Vintage 1950 (2)"))

    def test_none_text(self):
        self.assertFalse(m.has_repeated_vintage_separator(None))


class TestMultiItemBreakdown(unittest.TestCase):
    def test_single_count_not_flagged(self):
        # One "1x"/"6x" mention is just that lot's own bottle count, not
        # evidence of several bundled sub-items.
        self.assertFalse(m.has_multi_item_breakdown("6x 75cl"))

    def test_repeated_vintage_breakdown_flagged(self):
        # Confirmed real case: a single raw record enumerating several
        # vintages of the same cuvee under one hammer price.
        self.assertTrue(m.has_multi_item_breakdown(
            "Pinot Noir Les Margiles: 1x 2016, 1x 2017"))

    def test_repeated_cuvee_breakdown_flagged(self):
        # Confirmed real case: several different cuvees of the same
        # producer concatenated into one raw record.
        self.assertTrue(m.has_multi_item_breakdown(
            "Pinot Noir, 2019. 1x Les Rissieux, 1x Les Margiles,"
            " 1x Les Chypres, 1x Les Virgas, 1x La Rochette."))

    def test_none_text(self):
        self.assertFalse(m.has_multi_item_breakdown(None))

    def test_ullage_codes_not_flagged(self):
        # Confirmed real, weinboerse (full-DB audit): per-bottle ullage
        # grading on an otherwise single-wine, single-vintage lot must
        # not be read as a multi-item breakdown.
        self.assertFalse(m.has_multi_item_breakdown("6x TS, 6x TS/VTS"))
        self.assertFalse(m.has_multi_item_breakdown(
            "3x MS, 2x HS, 5x HS/TS, 2x TS, Etiketten befleckt"))
        self.assertFalse(m.has_multi_item_breakdown(
            "1x HS, 1x HS/TS, 4x TS, 5x TS/VTS, 1x VTS"))
        self.assertFalse(m.has_multi_item_breakdown("4x TS/VTS, 4x VTS/IN"))

    def test_fill_level_not_flagged(self):
        self.assertFalse(m.has_multi_item_breakdown(
            "Chambertin Clos de Bèze Grand Cru, 1x 2.5cm, 4x 1cm,"
            " Etiketten ganz leicht gewellt, leicht geschürft und leicht"
            " befleckt"))
        self.assertFalse(m.has_multi_item_breakdown("1x 0.5cm, 1x 2cm"))

    def test_label_capsule_words_not_flagged(self):
        self.assertFalse(m.has_multi_item_breakdown(
            "2x Etiketten ganz leicht geschürft, 1x Kapsel leicht"
            " oxidiert"))

    def test_severity_adverb_before_condition_word_not_flagged(self):
        # Confirmed real, weinboerse (follow-up audit after the first
        # ullage-code fix still left ~500 lots misclassified): a severity
        # adverb ("leicht"/"stark") can sit between the count and the
        # condition word, which the first version of this exclusion
        # didn't skip over.
        self.assertFalse(m.has_multi_item_breakdown(
            "Etiketten: 2x stark befleckt, 2x leicht befleckt"))
        self.assertFalse(m.has_multi_item_breakdown(
            "1x leicht abgelöst, 1x angerissen"))
        self.assertFalse(m.has_multi_item_breakdown(
            "1x ganz leicht gewellt, 1x sehr stark beschädigt"))

    def test_defekt_condition_word_not_flagged(self):
        self.assertFalse(m.has_multi_item_breakdown(
            "Etiketten: 1x defekt, 2x geschürft"))

    def test_mixed_real_and_ullage_markers_still_flagged(self):
        # The real vintage markers must still count even when ullage
        # noise for the same lot is mixed in alongside them.
        self.assertTrue(m.has_multi_item_breakdown(
            "6x 1983, OHK, 1x TS/VTS, in 12er OHK, 6x 1986, OHK,"
            " 1x HS/TS, 2x VTS, 3x IN"))


if __name__ == "__main__":
    unittest.main()

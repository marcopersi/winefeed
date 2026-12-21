import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from wine_resolution import vintage as v  # noqa: E402


class TestVintage(unittest.TestCase):
    def test_leading(self):
        r = v.resolve_vintage("2005 Château Margaux")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 2005)

    def test_trailing(self):
        r = v.resolve_vintage("Château Margaux 2005")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 2005)
        self.assertEqual(r["cleaned_name"], "Château Margaux")

    def test_vintage_keyword(self):
        r = v.resolve_vintage("Château Margaux--Vintage 2005")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 2005)

    def test_nv(self):
        r = v.resolve_vintage("NV Krug")
        self.assertEqual(r["status"], v.STATUS_NV)
        self.assertIsNone(r["final"])

    def test_mv(self):
        r = v.resolve_vintage("MV Krug")
        self.assertEqual(r["status"], v.STATUS_MV)

    def test_vertical_ambiguous(self):
        r = v.resolve_vintage("Vertical 2000/2005/2009")
        self.assertEqual(r["status"], v.STATUS_AMBIGUOUS)

    def test_cuvee_negative(self):
        r = v.resolve_vintage("Cuvee 1949")
        self.assertEqual(r["status"], v.STATUS_MISSING)

    def test_disgorgement_negative(self):
        r = v.resolve_vintage("2013 disgorgement")
        self.assertEqual(r["status"], v.STATUS_MISSING)

    def test_structured_conflict(self):
        r = v.resolve_vintage("Château Margaux 2004", structured_vintage=2005)
        self.assertEqual(r["status"], v.STATUS_CONFLICT)

    def test_year_after_auction(self):
        r = v.resolve_vintage("Château Margaux 2005", auction_year=2004)
        self.assertEqual(r["status"], v.STATUS_INVALID)

    def test_year_before_qty(self):
        r = v.resolve_vintage("Petrus 1968 (6 BT)")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 1968)
        self.assertEqual(r["cleaned_name"], "Petrus")

    def test_mixed_lot_year_not_negative(self):
        r = v.resolve_vintage("Mixed Lot 2005")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 2005)

    def test_word_end_year(self):
        r = v.resolve_vintage("Château Smith Haut Lafitte1952")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 1952)
        self.assertIn("Lafitte", r["cleaned_name"])

    def test_decade_is_mv(self):
        r = v.resolve_vintage("Mixed Lot Italy 2000s")
        self.assertEqual(r["status"], v.STATUS_MV)

    def test_structured_valid(self):
        r = v.resolve_vintage("Château Margaux 2005", structured_vintage=2005)
        self.assertEqual(r["status"], v.STATUS_STRUCTURED)
        self.assertEqual(r["final"], 2005)

    def test_structured_year_matching_extracted_is_removed_from_name(self):
        """Confirmed real case: a loader fills a structured vintage column
        from the SAME text that also carries the year as a clean trailing
        token ("Camille Giroud Chambertin 2015") -- previously
        cleaned_name was left wholly unchanged here ("structured wins"),
        fragmenting one real wine into one wines row per vintage,
        534,518 lots project-wide (dominant: brentwoodwine)."""
        r = v.resolve_vintage("Camille Giroud Chambertin 2015",
                              structured_vintage=2015)
        self.assertEqual(r["status"], v.STATUS_STRUCTURED)
        self.assertEqual(r["final"], 2015)
        self.assertEqual(r["cleaned_name"], "Camille Giroud Chambertin")

    def test_structured_year_with_trailing_junk_is_removed_from_name(self):
        """Confirmed real case (steinfels/weinboerse): the year is
        followed by more text ("..., 2015." or "..., 2011. 2glv.") so
        neither _TRAILING nor any other accepted-position regex matches
        (extracted stays None) -- but it is still the only year anywhere
        in the text, and it agrees with the structured value, so it is
        unambiguously the lot's own vintage."""
        r = v.resolve_vintage(
            ". NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles, 2015.", structured_vintage=2015)
        self.assertEqual(r["status"], v.STATUS_STRUCTURED)
        self.assertEqual(r["final"], 2015)
        self.assertNotIn("2015", r["cleaned_name"])

    def test_structured_year_in_negative_context_is_not_removed(self):
        """The existing negative-context guard (a year that is part of the
        product name, e.g. "Cuvee 1949") must still apply on the new
        single-distinct-year path too, not just on the plain EXTRACTED
        path. No accepted-position regex matches "Cuvee 1949 Reserve"
        (the year is neither leading, trailing, nor glued to a word), so
        extraction alone would leave this case unseen without the new
        path -- it must still respect the same guard once reached."""
        r = v.resolve_vintage("Cuvee 1949 Reserve", structured_vintage=1949)
        self.assertEqual(r["status"], v.STATUS_STRUCTURED)
        self.assertEqual(r["cleaned_name"], "Cuvee 1949 Reserve")

    def test_christies_vintage_separator_is_removed(self):
        """Confirmed real case: christies' own raw title format is
        "<name>--Vintage <year>"; the year used to be removed but the
        literal "--Vintage" marker survived into cleaned_name (36,390
        wines project-wide), fragmenting identical wines by vintage
        status/year alone."""
        r = v.resolve_vintage("Armagnac--Vintage 1982")
        self.assertEqual(r["status"], v.STATUS_EXTRACTED)
        self.assertEqual(r["final"], 1982)
        self.assertEqual(r["cleaned_name"], "Armagnac")

    def test_vintage_keyword_separator_is_removed(self):
        r = v.resolve_vintage("Croft--Vintage 1920 Level: base of neck")
        self.assertEqual(r["final"], 1920)
        self.assertNotIn("--Vintage", r["cleaned_name"])
        self.assertNotIn("Vintage", r["cleaned_name"])

    def test_non_vintage_separator_is_removed(self):
        """Same convention, no year at all -- the NV branch returned
        cleaned_name unchanged before this fix."""
        r = v.resolve_vintage("Armagnac--Non-Vintage")
        self.assertEqual(r["status"], v.STATUS_NV)
        self.assertEqual(r["cleaned_name"], "Armagnac")


if __name__ == "__main__":
    unittest.main()

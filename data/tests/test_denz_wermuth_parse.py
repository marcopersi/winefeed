"""load_denz_wermuth: tail parsing shared by both eras, the sticky-header
catalog parser, the self-contained result-line parser, and date/catalog-
number extraction.

Examples are real, pulled from the archive (not invented), each chosen
because it broke an earlier version of the parser.
"""
# pylint: disable=protected-access
# -- protected-access: exercising build_db's internal _wermuth_* helpers
# directly, same pattern as test_loader_roundtrip.py/test_fx_rates.py.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import build_db  # noqa: E402


class WermuthTailTest(unittest.TestCase):
    def test_full_result_line(self):
        rest, qty, dl, vintage, is_ohk, lo, hi, hammer = (
            build_db._wermuth_parse_tail(
                "Château Sociando Mallet      1 Dutzend Flaschen, 1995, "
                "6er OHK   pro Dz.   Sfr. 480-600     SFr.     500.00"))
        self.assertEqual(rest, "Château Sociando Mallet")
        self.assertEqual((qty, dl, vintage), (12, 7.5, 1995))
        self.assertTrue(is_ohk)
        self.assertEqual((lo, hi, hammer), (480.0, 600.0, 500.0))

    def test_catalog_line_has_no_result(self):
        """A pre-sale catalog line has an estimate but never a result --
        the SAME tail parser just returns hammer=None for it."""
        rest, qty, dl, vintage, is_ohk, lo, hi, hammer = (
            build_db._wermuth_parse_tail(
                "1 Dutzend Flaschen, 1994, OHK pro Dz. Sfr. 1680-2100"))
        self.assertEqual(rest, "")
        self.assertEqual((qty, dl, vintage), (12, 7.5, 1994))
        self.assertTrue(is_ohk)
        self.assertEqual((lo, hi, hammer), (1680.0, 2100.0, None))

    def test_eighth_bottle_fraction_space_joined(self):
        """'12 3/8-Flaschen' is the common form, but '12 3/8 Flaschen'
        (space, not hyphen, before the unit) is also real -- missing
        either joiner used to make the fraction fall through unmatched
        and misread the denominator ("8") as the quantity instead."""
        rest, qty, dl, *_ = build_db._wermuth_parse_tail(
            "Château Lagrange, AC/MC, St. Julien, 3e grand      "
            "12 3/8 Flaschen, 2005, OHK   pro Lot CHF 300-420     "
            "CHF   300.00")
        self.assertEqual((qty, dl), (12, 3.75))
        self.assertIn("Château Lagrange", rest)
        self.assertNotIn("3/", rest)

    def test_eighth_bottle_fraction_hyphen_joined(self):
        _, qty, dl, *_ = build_db._wermuth_parse_tail(
            "12 3/8-Flaschen 1989 pro Lot Sfr. 300-420")
        self.assertEqual((qty, dl), (12, 3.75))

    def test_dutzend_is_a_quantity_multiplier_not_a_unit(self):
        """'1 Dutzend Flaschen' = 1 dozen = 12 standard bottles, not 1
        bottle labelled 'Dutzend'."""
        _, qty, dl, *_ = build_db._wermuth_parse_tail(
            "2 Dutzend Flaschen, 1990 pro Dz. Sfr. 100-200")
        self.assertEqual((qty, dl), (24, 7.5))

    def test_backwards_estimate_range_is_a_source_truncation_not_fixable(self):
        """The source PDF literally prints "Sfr. 2100-300" (a narrow
        column truncates the high estimate's last digit) -- not
        recoverable, and a backwards range is worse than none."""
        _, _, _, _, _, lo, hi, _ = build_db._wermuth_parse_tail(
            "3 Flaschen, 1996, OHK pro Lot Sfr. 2100-300")
        self.assertIsNone(lo)
        self.assertIsNone(hi)

    def test_unsold_dash_result_is_no_price(self):
        *_, hammer = build_db._wermuth_parse_tail(
            "6 Flaschen, 2001                        pro Lot   "
            "Sfr. 240-330      SFr.        -")
        self.assertIsNone(hammer)


class WermuthWineDescTest(unittest.TestCase):
    def test_four_part_desc(self):
        wine, producer, region, cls = build_db._wermuth_split_wine_desc(
            "Dom Pérignon, AC/MO, Champagne, Moët & Chandon")
        self.assertEqual(wine, "Dom Pérignon")
        self.assertEqual(producer, "Moët & Chandon")
        self.assertEqual(region, "Champagne")
        self.assertEqual(cls, "AC/MO")

    def test_bare_chateau_name_defaults_producer_to_itself(self):
        wine, producer, _region, _cls = build_db._wermuth_split_wine_desc(
            "Château Sociando Mallet")
        self.assertEqual(wine, "Château Sociando Mallet")
        self.assertEqual(producer, "Château Sociando Mallet")

    def test_classification_rank_is_not_mistaken_for_a_producer(self):
        """'5e grand cru classé' sits in the SAME trailing comma slot a
        real producer (e.g. "Mondavi") would -- only a known
        classification phrase there is redirected, not every value.
        Producer still ends up filled, but via the estate-name fallback
        below, not by keeping the classification text as if it named
        a producer."""
        _wine, producer, region, cls = build_db._wermuth_split_wine_desc(
            "Château Grand Puy Lacoste, AC/MC, Pauillac, 5e grand cru "
            "classé")
        self.assertEqual(producer, "Château Grand Puy Lacoste")
        self.assertEqual(cls, "AC/MC, 5e grand cru classé")
        self.assertEqual(region, "Pauillac")

    def test_real_three_part_producer_is_kept(self):
        _wine, producer, region, _cls = build_db._wermuth_split_wine_desc(
            "Cabernet Sauvignon, MO, Kalifornien, Mondavi")
        self.assertEqual(producer, "Mondavi")
        self.assertEqual(region, "Kalifornien")

    def test_embedded_code_with_no_comma_before_it(self):
        """Usually '<wine>, <code>, <region>...' -- but on some files the
        comma before the code is simply missing, gluing it onto the wine
        name itself."""
        wine, producer, region, _cls = build_db._wermuth_split_wine_desc(
            "Château Rol Valentin                      AC/ MC, "
            "St. Emilion, grand cru")
        self.assertEqual(wine, "Château Rol Valentin")
        self.assertEqual(producer, "Château Rol Valentin")
        self.assertEqual(region, "St. Emilion")

    def test_trailing_total_word_is_stripped(self):
        wine, *_ = build_db._wermuth_split_wine_desc(
            "Noon Eclipse                      Total")
        self.assertEqual(wine, "Noon Eclipse")

    def test_mixlot_prefix_is_not_special_cased_here(self):
        """mixed_lot is set by the caller from the raw wine text, not by
        this splitter -- it just needs to leave the "Mixlot" prefix
        intact for that check."""
        wine, *_ = build_db._wermuth_split_wine_desc("Mixlot Bordeaux")
        self.assertEqual(wine, "Mixlot Bordeaux")


class WermuthCatalogPdfTest(unittest.TestCase):
    def test_sticky_header_applies_to_following_lots(self):
        text = (
            " Château Mouton-Rothschild\n"
            " AC/MC, Pauillac\n"
            " 2 1 Dutzend Flaschen, 1990, OHK pro Dz. Sfr. 2300-2700\n"
            " 3 1 Dutzend Flaschen, 1983, OHK pro Dz. Sfr. 2600-3300\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(len(lots), 2)
        for lot in lots:
            self.assertEqual(lot["wine"], "Château Mouton-Rothschild")
            self.assertEqual(lot["region"], "Pauillac")

    def test_three_part_header_with_real_producer(self):
        text = (
            " Cabernet Sauvignon\n"
            " MO, Kalifornien, Mondavi\n"
            " 49 10 Flaschen, 1997, OHK pro Lot Sfr. 350-500\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(lots[0]["producer"], "Mondavi")
        self.assertEqual(lots[0]["region"], "Kalifornien")

    def test_three_part_header_with_classification_not_producer(self):
        text = (
            " Château Grand Puy Lacoste\n"
            " AC/MC, Pauillac, 5e grand cru classé\n"
            " 840 1 Dutzend Flaschen, 1996, OHK pro Dz. Sfr. 960-1200\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(lots[0]["producer"], "Château Grand Puy Lacoste")
        self.assertEqual(lots[0]["classification"], "5e grand cru classé")

    def test_header_without_a_region_line_at_all(self):
        """Some wines go straight from name to lot line, no header2 --
        producer stays unset unless the name itself is an estate."""
        text = (
            " Nonino Grappa Collezione 1999 il corpo\n"
            " 46 1 Flasche, 1990 OHK pro Lot Sfr. 500-1000\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(lots[0]["wine"], "Nonino Grappa Collezione 1999 il corpo")

    def test_page_footer_lines_are_not_mistaken_for_a_new_wine_header(self):
        text = (
            " Château Cheval Blanc\n"
            " AC/MC, St. Emilion grand cru classé\n"
            "file:///Users/marcopersi/Google%20Drive/Wein/Wermuth/2003/"
            "WZ_156.html    Seite 1 von 26\n"
            "\x0cWZ-156-1                                09.08.14 15:12\n"
            " 1 1 Dutzend Flaschen, 1994, OHK pro Dz. Sfr. 1680-2100\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["wine"], "Château Cheval Blanc")

    def test_bare_date_html_footer_with_no_form_feed_or_file_prefix(self):
        """The VERY FIRST page-footer occurrence (top of file, not a page
        break) has neither the "\\x0c" nor the "file:///" marker the
        later repeats do -- only ".html" is common to all of them."""
        text = (
            "8/25/2014                                    WZ_169.html\n"
            " Château Something\n"
            " AC/MC, Pauillac\n"
            " 1 6 Flaschen, 2000 pro Lot Sfr. 100-200\n")
        lots = list(build_db._wermuth_parse_catalog_pdf(text))
        self.assertEqual(lots[0]["wine"], "Château Something")


class WermuthResultPdfTest(unittest.TestCase):
    def test_self_contained_line(self):
        text = (
            "     1 Château Sociando Mallet      1 Dutzend Flaschen, 1995, "
            "6er OHK   pro Dz.   Sfr. 480-600     SFr.     500.00\n")
        lots = list(build_db._wermuth_parse_result_pdf(text))
        self.assertEqual(len(lots), 1)
        lot = lots[0]
        self.assertEqual(lot["wine"], "Château Sociando Mallet")
        self.assertEqual(lot["hammer_price"], 500.0)

    def test_no_result_means_not_a_lot(self):
        """Unlike the catalog parser, a line with no result here is
        either a genuinely unsold lot (dash) or not a lot line at all --
        either way there is nothing to load."""
        text = "6 Flaschen, 2001 pro Lot Sfr. 240-330 SFr. -\n"
        self.assertEqual(list(build_db._wermuth_parse_result_pdf(text)), [])

    def test_mixlot_prefix_sets_mixed_lot(self):
        text = ("164 Mixlot Champagne, AC/MO, Champagne, Moët & Chandon  "
                "3 Flaschen, 2004, OHK pro Lot Sfr. 300-400 SFr. 350.00\n")
        lots = list(build_db._wermuth_parse_result_pdf(text))
        self.assertEqual(lots[0]["mixed_lot"], 1)


class WermuthDateAndCatalogNumberTest(unittest.TestCase):
    def test_wz_prefixed_filename(self):
        self.assertEqual(
            build_db._wermuth_catalog_number("Wermuth_WZ-156.pdf"), "156")
        self.assertEqual(
            build_db._wermuth_catalog_number("WZ-229_Resultate.pdf"), "229")

    def test_bare_leading_number_followed_by_underscore(self):
        """Regression: \\b never holds between a digit and "_" (both are
        \\w), so "265_Resultate Web.pdf" silently failed to match and
        fell back to the whole filename as the catalog number --
        splitting one real auction across two different auction_ids."""
        self.assertEqual(
            build_db._wermuth_catalog_number("265_Resultate Web.pdf"),
            "265")
        self.assertEqual(
            build_db._wermuth_catalog_number("280_Nachverkaufsliste.pdf"),
            "280")

    def test_date_from_filename_ddmmyyyy(self):
        self.assertEqual(
            build_db._wermuth_date_from_filename(
                "WZ-255_14112015_Resultate.pdf"),
            "2015-11-14")

    def test_date_from_text_german_month(self):
        self.assertEqual(
            build_db._wermuth_date_from_text(
                "Donnerstag, 12.April 2012\nWeinauktion"),
            "2012-04-12")

    def test_date_from_text_with_no_space_before_month(self):
        self.assertEqual(
            build_db._wermuth_date_from_text("Samstag, 1. März 2003"),
            "2003-03-01")


class WermuthRawLotBlocksTest(unittest.TestCase):
    """_wermuth_raw_lot_blocks: segmenting a -raw-mode result PDF into
    one block per lot. Each example is a real layout quirk confirmed
    across the archive, not invented."""

    def test_trailing_currency_after_hammer(self):
        text = ("297 1 Château Lafite, AC/MC, Pauillac, 1er grand cru "
                "classé 1 Dutzend Flaschen, 1988, OHK pro Dz. CHF "
                "4800-6000 4'400.00 CHF\n"
                "297 2 Château Latour, AC/MC, Pauillac, 1er grand cru "
                "classé 1 Dutzend Flaschen, 1988, OHK pro Dz. CHF "
                "4200-5400 4'000.00 CHF")
        blocks = build_db._wermuth_raw_lot_blocks(text, "297")
        self.assertEqual([lot_no for lot_no, _ in blocks], ["1", "2"])

    def test_leading_currency_label_on_both_sides(self):
        """"CHF <low>-<high> CHF <hammer>" -- confirmed real on WZ-279,
        unlike the trailing-only convention above."""
        text = ("279 1 Château d'Issan, AC/MC, Margaux, 4eme grand cru "
                "classé 6 Flaschen, 2009, OHK pro Lot CHF 420-540 CHF "
                "360.00")
        blocks = build_db._wermuth_raw_lot_blocks(text, "279")
        self.assertEqual(len(blocks), 1)
        (_desc, qty, _dl, _vintage, is_ohk, lo, hi, hammer, unsold) = (
            build_db._wermuth_parse_raw_tail(blocks[0][1]))
        self.assertEqual((lo, hi, hammer, unsold), (420.0, 540.0, 360.0, False))
        self.assertTrue(is_ohk)
        self.assertEqual(qty, 6)

    def test_blank_name_lot_is_dropped_not_guessed(self):
        """Confirmed real on WZ-265: a lot whose own line carries no
        wine name (just the number, the name "resuming" on the next
        physical line as a bare classification fragment) is NOT
        reliably the same wine as the lot above it -- lot 257's own
        estimate here doesn't match lot 1's Climens estimate at all.
        Must be dropped as residue, never guessed via inheritance."""
        text = ("265 1 Château Climens, AC/MC, Barsac, 1er\n"
                "grand cru classé 1 Dutzend Flaschen, 1998, OHK pro Dz. "
                "CHF 720-960 780.00 CHF\n"
                "265 2\n"
                "grand cru classé 6 Flaschen, 1990 pro Lot "
                "CHF 2140-2700 1'980.00 CHF")
        lots = list(build_db._wermuth_parse_result_pdf_v2(text, "265"))
        self.assertEqual([lot["lot_no"] for lot in lots], ["1"])

    def test_catalog_number_as_a_real_lot_number_is_not_self_collided(self):
        """Confirmed real on WZ-287: an unprefixed file's lot-start
        detection must be decided once for the whole file (uses_prefix
        checked only on lot 1), not line by line -- otherwise the lot
        whose own number happens to equal the auction number (lot 287
        of auction 287) looks like a prefix-stripped line and gets
        swallowed, stalling the scan dead at that exact lot."""
        text = "\n".join(f"{n} Barolo lot {n} 1" for n in range(1, 289))
        blocks = build_db._wermuth_raw_lot_blocks(text, "287")
        self.assertEqual([lot_no for lot_no, _ in blocks],
                         [str(n) for n in range(1, 289)])

    def test_withdrawn_lot_leaves_a_gap_without_stalling_the_scan(self):
        """Confirmed real on WZ-270 (lot 653 missing) and WZ-256 (lot
        341 missing): an occasional single withdrawn lot is a real gap
        in the source, not a parse miss -- the scan must tolerate it
        and keep going, not stop dead."""
        text = "1 Wine one 1\n3 Wine three 1"
        blocks = build_db._wermuth_raw_lot_blocks(text, "1")
        self.assertEqual([lot_no for lot_no, _ in blocks], ["1", "3"])

    def test_page_header_line_is_not_glued_onto_the_previous_price(self):
        """A page break is an inline form-feed, not its own line --
        _wermuth_pdf_text_raw turns it into one, but the repeating
        column header that follows must still be filtered out of the
        block, or it corrupts the end-anchored tail match (confirmed
        real on WZ-287)."""
        text = ("1 Wine one 1 Flasche, 2000, OHK pro Lot CHF 100-200 "
                "150.00 CHF\n"
                "Lot * Bezeichnung Anzahl/Gebinde Einheit CHF Schätzung "
                "Gebot\n"
                "2 Wine two 1 Flasche, 2001, OHK pro Lot CHF 100-200 "
                "150.00 CHF")
        lots = list(build_db._wermuth_parse_result_pdf_v2(text, "1"))
        self.assertEqual([lot["lot_no"] for lot in lots], ["1", "2"])

    def test_prefixed_file_rejects_an_unprefixed_continuation_line(self):
        """Review finding, confirmed real: in a prefixed file, a wrapped
        continuation line with no prefix of its own (e.g. a quantity
        line like "6 Flaschen, ...") used to be left unchanged by
        prefix_re.sub, then still matched the bare-digit lot-start
        regex as if "6" were a real lot number -- the unit-word guard
        that would normally catch this is (correctly, for the OTHER
        branch) disabled whenever the file uses a prefix. That falsely
        advanced `expected` past the real next lot (2), which then
        failed the forward-gap check and got swallowed into the wrong
        block instead of starting its own."""
        text = ("297 1 Château Lafite, AC/MC, Pauillac\n"
                "1er grand cru classé\n"
                "6 Flaschen, 1988, OHK pro Lot CHF 4800-6000 4'400.00 CHF\n"
                "297 2 Château Latour, AC/MC, Pauillac, 1er grand cru "
                "classé 1 Dutzend Flaschen, 1988, OHK pro Dz. CHF "
                "4200-5400 4'000.00 CHF")
        blocks = build_db._wermuth_raw_lot_blocks(text, "297")
        self.assertEqual([lot_no for lot_no, _ in blocks], ["1", "2"])

    def test_swallowed_start_is_dropped_not_misattributed(self):
        """Two complete prices in one block means a lot start inside it
        was missed -- the block must be dropped rather than risk
        handing lot 1 lot 2's hammer price."""
        text = ("1 Wine one 1 Flasche, 2000, OHK pro Lot CHF 100-200 "
                "150.00 CHF 2 Wine two 1 Flasche, 2001, OHK pro Lot CHF "
                "100-200 160.00 CHF\n"
                "3 Wine three 1 Flasche, 2002, OHK pro Lot CHF 100-200 "
                "170.00 CHF")
        lots = list(build_db._wermuth_parse_result_pdf_v2(text, "1"))
        # Lot 2's own start line never matched (it's glued mid-line
        # onto lot 1's block here), so only lots 1 and 3 are even
        # candidate blocks -- lot 1's block is dropped for carrying two
        # prices, lot 3 parses cleanly.
        self.assertEqual([lot["lot_no"] for lot in lots], ["3"])


class WermuthParseRawTailTest(unittest.TestCase):
    def test_bare_fr_label(self):
        """Confirmed real on several 2016-era files: a bare "Fr."/"Fr"
        label where most of the archive uses "SFr."/"CHF"."""
        (_desc, qty, _dl, _vintage, _ohk, lo, hi, hammer, unsold) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 1 Flasche, 2000 pro Lot Fr. 100-150 Fr. 120.00"))
        self.assertEqual((lo, hi, hammer, unsold), (100.0, 150.0, 120.0, False))
        self.assertEqual(qty, 1)

    def test_unicode_hyphen_in_estimate_and_unsold_marker(self):
        """Confirmed real on WZ-276: "‐" (U+2010) instead of the ASCII
        hyphen, both in the estimate range and the unsold dash."""
        (_desc, qty, _dl, _vintage, _ohk, lo, hi, hammer, unsold) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 1 Dutzend Flaschen, 2012, OHK pro Dz. CHF "
                "840‐1080 ‐ CHF"))
        self.assertIsNone(hammer)
        self.assertTrue(unsold)
        self.assertEqual((lo, hi), (840.0, 1080.0))
        self.assertEqual(qty, 12)

    def test_no_currency_label_anywhere_on_the_estimate(self):
        """Confirmed real on WZ-268/295: some files carry no "CHF"/
        "Fr." label on the estimate range at all, only a single
        trailing label covering both the estimate and hammer
        columns."""
        (_desc, qty, _dl, _vintage, _ohk, lo, hi, hammer, unsold) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 1 Dutzend Flaschen, 2009, 6er OHK pro Dz. "
                "360-480 340.00 CHF"))
        self.assertEqual((lo, hi, hammer, unsold), (360.0, 480.0, 340.0, False))
        self.assertEqual(qty, 12)

    def test_trailing_note_after_ohk_does_not_drop_the_lot(self):
        """Confirmed real on WZ-279 and others: a "(Parker 99+)" (or
        similarly "(Parker 95)" straight after the vintage) note trails
        the vintage/OHK field and used to break the end-anchored OHK/
        vintage regexes, which made the qty match fail too and dropped
        the whole lot."""
        (desc, qty, dl, vintage, ohk, lo, hi, hammer, unsold) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 1 Dutzend Flaschen, 2010, OHK (Parker 99+) pro Dz. "
                "CHF 1500-2100 CHF 1'600.00"))
        self.assertEqual(desc, "Wine")
        self.assertEqual(qty, 12)
        self.assertEqual(dl, 7.5)
        self.assertEqual(vintage, 2010)
        self.assertTrue(ohk)
        self.assertEqual((lo, hi, hammer, unsold), (1500.0, 2100.0, 1600.0, False))

    def test_multiple_vintages_leave_vintage_unset(self):
        """A mixed-vintage lot ("2004 (1), 2005 (1) 2006 (1)") has no
        single vintage to store -- safer to leave it unset than guess
        one of the several years."""
        (_desc, qty, _dl, vintage, _ohk, *_rest) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 3 Flaschen, 2004 (1), 2005 (1) 2006 (1) pro Lot "
                "CHF 300-400 350.00 CHF"))
        self.assertEqual(qty, 3)
        self.assertIsNone(vintage)

    def test_pre_1900_vintage_is_recognised(self):
        """Review finding, confirmed real: old cognac/armagnac lots
        with pre-1900 vintages (VinoImporter/validatedOutput/
        output_WermuthSA_14032015.csv:408-412 -- 1830, 1836, 1842,
        1848) were silently lost entirely by a 19xx/20xx-only
        pattern."""
        (_desc, qty, _dl, vintage, _ohk, *_rest) = (
            build_db._wermuth_parse_raw_tail(
                "Cognac Grande Champagne 1 Flasche, 1830 pro Lot "
                "CHF 1200-2500 1400.00 CHF"))
        self.assertEqual(qty, 1)
        self.assertEqual(vintage, 1830)

    def test_mixed_pre_and_post_1900_vintage_leaves_vintage_unset(self):
        """Review finding, confirmed real: a genuinely mixed-vintage lot
        naming both an 18xx and a 19xx/20xx year used to look like a
        single unambiguous vintage, since only the second year was
        ever recognised by the old 19xx/20xx-only pattern at all."""
        (_desc, qty, _dl, vintage, _ohk, *_rest) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 2 Flaschen, 1890 (1), 1900 (1) pro Lot "
                "CHF 300-400 350.00 CHF"))
        self.assertEqual(qty, 2)
        self.assertIsNone(vintage)

    def test_dutzend_fraction_is_a_dozen_half_bottles(self):
        """"1 Dutzend 3/8 Flaschen" = a dozen half-bottles (3/8 * 10 =
        3.75dl = 37.5cl), confirmed real -- distinct from a plain
        "<N> 3/8 Flaschen" (N half-bottles, no dozen multiplier)."""
        (desc, qty, dl, _vintage, _ohk, *_rest) = (
            build_db._wermuth_parse_raw_tail(
                "Wine 1 Dutzend 3/8 Flaschen, 1990 pro Dz. "
                "CHF 2140-2700 1'980.00 CHF"))
        self.assertEqual(desc, "Wine")
        self.assertEqual(qty, 12)
        self.assertEqual(dl, 3.75)


class WermuthAlreadyLoadedTest(unittest.TestCase):
    """_wermuth_is_already_loaded catches a sale resolved to the WRONG
    or a NULL date -- confirmed real for "WZ-263_09092017_Resultate.
    pdf" (a Sept 2017 sale misfiled under auction number 263) and for
    auction 260 (a post-sale addendum re-covering dates the xlsx
    import already has) -- by comparing a candidate's own (lot_no,
    hammer) pairs against every existing auction's, independent of
    either side's date."""

    def test_high_overlap_with_an_existing_auction_is_a_duplicate(self):
        lots = [{"lot_no": "1", "hammer_price": 100.0},
                {"lot_no": "2", "hammer_price": 200.0},
                {"lot_no": "3", "hammer_price": 300.0}]
        existing = {7: {("1", 100.0), ("2", 200.0)}}
        self.assertTrue(
            build_db._wermuth_is_already_loaded(lots, existing))

    def test_low_overlap_is_not_a_duplicate(self):
        lots = [{"lot_no": str(n), "hammer_price": float(n)}
                for n in range(1, 11)]
        existing = {7: {("1", 1.0)}}
        self.assertFalse(
            build_db._wermuth_is_already_loaded(lots, existing))

    def test_no_existing_auctions_is_not_a_duplicate(self):
        lots = [{"lot_no": "1", "hammer_price": 100.0}]
        self.assertFalse(build_db._wermuth_is_already_loaded(lots, {}))

    def test_unsold_lots_do_not_dilute_the_overlap_ratio(self):
        """Review finding, confirmed real: existing_by_auction only
        ever holds priced pairs (its own query filters hammer_price
        IS NOT NULL), so an unsold lot in the candidate can never
        appear in the intersection -- it used to still inflate the
        denominator below, so a catalog with many unsold lots and
        only a couple of sold ones could match every one of those
        sold lots exactly and still fall under the 0.3 threshold."""
        lots = ([{"lot_no": "1", "hammer_price": 100.0},
                 {"lot_no": "2", "hammer_price": 200.0}]
                + [{"lot_no": str(n), "hammer_price": None}
                   for n in range(3, 11)])
        existing = {7: {("1", 100.0), ("2", 200.0)}}
        self.assertTrue(
            build_db._wermuth_is_already_loaded(lots, existing))


if __name__ == "__main__":
    unittest.main()

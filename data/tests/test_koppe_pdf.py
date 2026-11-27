"""load_koppe_legacy: the 2-column katalog PDF parser.

Koppe's marker is the sole bold ~10pt digit-only word immediately left
of the literal "EUR" on its own data line -- a position-independent
signal (no assumed pixel column), unlike the x0-anchor approach that
stalled on Sothebys' similar 2-column layout. These tests build
synthetic word lists (pdfplumber's own ``extract_words`` shape) rather
than real PDF files, matching every real case found by hand against
the archive (see each test's own docstring for which auction/era).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import build_db  # noqa: E402


def _w(text, x0, top, bold=False, italic=False, size=10.0):
    font = "TimesNewRomanPS-BoldMT" if bold else (
        "TimesNewRomanPS-ItalicMT" if italic else "TimesNewRomanPSMT")
    return {"text": text, "x0": x0, "top": top, "size": size,
           "fontname": font}


class FindMarkersTest(unittest.TestCase):
    def test_simple_two_column_page(self):
        """Confirmed real (483_katalog.pdf page 1): col1 markers at
        x0~20, col2 at x0~300, each immediately left of its own "EUR"."""
        line1 = [_w("1", 20, 100, bold=True), _w("1", 57, 100),
                _w("Flasche", 65, 100), _w("EUR", 235, 100),
                _w("50-100", 258, 100)]
        line2 = [_w("8", 300, 100, bold=True), _w("5", 336, 100),
                _w("Flaschen", 344, 100), _w("EUR", 514, 100),
                _w("1050-2100", 537, 100)]
        lines = build_db._koppe_pdf_line_groups(line1 + line2)
        markers = build_db._koppe_pdf_find_markers(lines)
        self.assertEqual(sorted(m["val"] for m in markers), [1, 8])

    def test_two_lots_share_exact_same_rounded_top(self):
        """Confirmed real (483_katalog.pdf, lots 48/54): two different
        lots (one per column) landed on the identical rounded top,
        merging into one "line" with two separate "EUR" occurrences --
        each needs its own marker search, bounded to start after the
        previous EUR match."""
        words = [
            _w("48", 21, 586, bold=True), _w("1", 57, 586),
            _w("Magnum", 65, 586), _w("EUR", 235, 586),
            _w("205-410", 258, 586),
            _w("54", 301, 586, bold=True), _w("1", 336, 586),
            _w("Magnum", 344, 586), _w("EUR", 514, 586),
            _w("155-300", 537, 586),
        ]
        lines = build_db._koppe_pdf_line_groups(words)
        markers = build_db._koppe_pdf_find_markers(lines)
        self.assertEqual(sorted(m["val"] for m in markers), [48, 54])

    def test_vintage_year_on_same_merged_row_is_not_the_marker(self):
        """Confirmed real (483_katalog.pdf, lot 128): a title's own
        bold vintage year can land on the same merged row as the NEXT
        lot's real marker -- the marker is always the one closest to
        EUR, never the leftmost bold digit on the line."""
        words = [
            _w("Antinori", 57, 715, bold=True),
            _w("1994", 165, 715, bold=True),  # vintage, NOT the marker
            _w("128", 301, 715, bold=True),  # the real marker
            _w("2", 336, 715), _w("Flaschen", 344, 715),
            _w("EUR", 514, 715), _w("290-580", 537, 715),
        ]
        lines = build_db._koppe_pdf_line_groups(words)
        markers = build_db._koppe_pdf_find_markers(lines)
        self.assertEqual([m["val"] for m in markers], [128])

    def test_rating_callout_above_10pt_is_ignored(self):
        """A 14pt bold rating callout (e.g. a Parker "100") must never
        be mistaken for a marker -- only ~10pt bold digits qualify."""
        words = [
            _w("100", 392, 79, bold=True, size=14.0),
            _w("1", 22, 101, bold=True),
            _w("2", 57, 101), _w("Flaschen", 65, 101),
            _w("EUR", 235, 101), _w("50-100", 258, 101),
        ]
        lines = build_db._koppe_pdf_line_groups(words)
        markers = build_db._koppe_pdf_find_markers(lines)
        self.assertEqual([m["val"] for m in markers], [1])


class ParseBlockTest(unittest.TestCase):
    def _block(self, lot_no, extra_words):
        data_line = [
            _w(str(lot_no), 22, 200, bold=True),
            _w("1", 57, 200), _w("Flasche", 65, 200),
            _w("EUR", 235, 200), _w("50-100", 258, 200),
        ]
        return extra_words + data_line

    def test_title_bold_region_folded_in(self):
        """Confirmed real (483_katalog.pdf, lot 1): 2024-era catalogs
        fold the region into the SAME bold text as the rest of the
        title, after the "l" unit token."""
        title = [
            _w("Gaja,", 57, 131, bold=True), _w("Angelo", 83, 131, bold=True),
            _w("Barbaresco", 116, 131, bold=True),
            _w("1993", 167, 131, bold=True), _w("0,75", 190, 131, bold=True),
            _w("l", 210, 131, bold=True), _w("Piemont", 215, 131, bold=True),
        ]
        block = self._block(2, title)
        parsed = build_db._koppe_pdf_parse_block(block, 2)
        self.assertEqual(parsed["wine"]["name"], "Gaja, Angelo Barbaresco")
        self.assertEqual(parsed["wine"]["vintage"], "1993")
        self.assertEqual(parsed["wine"]["size"], "0,75")
        self.assertEqual(parsed["wine"]["region"], "Piemont")
        self.assertEqual(parsed["qty_text"], "1 Flasche")
        self.assertEqual(parsed["est_lo"], "50")
        self.assertEqual(parsed["est_hi"], "100")

    def test_title_region_on_separate_plain_line(self):
        """Confirmed real (Auktionskatalog_23052015.pdf, lot 1):
        2015-era catalogs print the region on its own PLAIN (not bold)
        line right after the bold title, not folded into the bold
        text."""
        title = [
            _w("Antinori", 53, 78, bold=True), _w("Solaia", 97, 78,
                                                   bold=True),
            _w("1991", 130, 78, bold=True), _w("0,75", 158, 78, bold=True),
            _w("l", 178, 78, bold=True),
        ]
        region_line = [_w("Toskana,", 53, 89), _w("V.d.T.", 91, 89)]
        block = self._block(1, title + region_line)
        parsed = build_db._koppe_pdf_parse_block(block, 1)
        self.assertEqual(parsed["wine"]["name"], "Antinori Solaia")
        self.assertEqual(parsed["wine"]["vintage"], "1991")
        self.assertEqual(parsed["wine"]["region"], "Toskana, V.d.T.")

    def test_title_with_no_l_unit_token_still_parses_size(self):
        """Review finding, confirmed real (23052015/lot 85, "Guigal,
        Etienne Chateauneuf-du-Pape 1999 0,75", nothing after the
        size at all): without "l", both title regexes used to require
        it and fell back to the raw, unparsed title, losing vintage
        and size entirely even though both are plainly there."""
        title = [
            _w("Guigal,", 57, 100, bold=True), _w("Etienne", 100, 100,
                                                   bold=True),
            _w("Chateauneuf-du-Pape", 150, 100, bold=True),
            _w("1999", 260, 100, bold=True), _w("0,75", 290, 100,
                                                bold=True),
        ]
        block = self._block(85, title)
        parsed = build_db._koppe_pdf_parse_block(block, 85)
        self.assertEqual(parsed["wine"]["name"],
                         "Guigal, Etienne Chateauneuf-du-Pape")
        self.assertEqual(parsed["wine"]["vintage"], "1999")
        self.assertEqual(parsed["wine"]["size"], "0,75")

    def test_title_with_vintage_but_no_size_at_all(self):
        """Review finding, confirmed real (23052015/lot 507, "Guigal,
        Etienne Cote Rotie La Mouline 2007", nothing printed after the
        vintage -- no size ever existed): the vintage-only regex tier
        must come before the no-vintage/size-only one, or the vintage
        itself gets misread as "size" with vintage lost to None."""
        title = [
            _w("Guigal,", 57, 100, bold=True), _w("Etienne", 100, 100,
                                                   bold=True),
            _w("Cote", 150, 100, bold=True), _w("Rotie", 180, 100,
                                                bold=True),
            _w("La", 210, 100, bold=True), _w("Mouline", 230, 100,
                                              bold=True),
            _w("2007", 280, 100, bold=True),
        ]
        block = self._block(507, title)
        parsed = build_db._koppe_pdf_parse_block(block, 507)
        self.assertEqual(parsed["wine"]["name"],
                         "Guigal, Etienne Cote Rotie La Mouline")
        self.assertEqual(parsed["wine"]["vintage"], "2007")
        self.assertIsNone(parsed["wine"]["size"])

    def test_mixed_lot_keeps_raw_title_no_mis_split(self):
        """Confirmed real (Auktionskatalog_23052015.pdf, lot 1298): a
        lot bundling two different wines must not have the regex grab
        the FIRST wine's size as "the" size and dump the SECOND wine's
        title into "region" -- keep the full text as name, leave the
        structured fields empty."""
        title = [
            _w("Chateau", 57, 100, bold=True), _w("Haut-Bailly", 100, 100,
                                                   bold=True),
            _w("(4)", 160, 100, bold=True), _w("1993", 185, 100, bold=True),
            _w("0,75", 215, 100, bold=True), _w("l", 240, 100, bold=True),
            _w("Chateau", 250, 100, bold=True), _w("La", 300, 100,
                                                    bold=True),
            _w("Croix", 320, 100, bold=True), _w("du", 350, 100, bold=True),
            _w("Casse", 370, 100, bold=True), _w("(2)", 410, 100, bold=True),
            _w("1993", 430, 100, bold=True), _w("0,75", 460, 100, bold=True),
            _w("l", 485, 100, bold=True),
        ]
        block = self._block(3, title)
        parsed = build_db._koppe_pdf_parse_block(block, 3)
        self.assertEqual(parsed["mixed_lot"], 1)
        self.assertIn("Haut-Bailly", parsed["wine"]["name"])
        self.assertIn("Croix du Casse", parsed["wine"]["name"])
        self.assertIsNone(parsed["wine"]["vintage"])
        self.assertIsNone(parsed["wine"]["size"])
        self.assertIsNone(parsed["wine"]["region"])

    def test_condition_and_rating_quote_both_italic_are_kept(self):
        title = [
            _w("Wine", 57, 100, bold=True), _w("2020", 100, 100, bold=True),
            _w("0,75", 130, 100, bold=True), _w("l", 155, 100, bold=True),
            _w("Region", 160, 100, bold=True),
        ]
        note = [_w("95", 57, 111, italic=True),
               _w("Parker:", 70, 111, italic=True),
               _w('"great"', 110, 111, italic=True)]
        cond = [_w("1", 57, 122, italic=True), _w("cm,", 65, 122,
                                                   italic=True),
               _w("beschädigt", 82, 122, italic=True)]
        block = self._block(5, title + note + cond)
        parsed = build_db._koppe_pdf_parse_block(block, 5)
        self.assertIn("Parker", parsed["condition"])
        self.assertIn("beschädigt", parsed["condition"])

    def test_half_bottle_size_is_not_a_thousands_separator(self):
        """Review finding, confirmed real: to_float("0,375")*10 reads
        the comma as a THOUSANDS separator (to_float's own heuristic
        for a 3-digit group after a comma), returning 3750.0 instead
        of 3.75 -- affected 1,284 lots across the real archive.
        load_koppe_legacy must convert size the same way parse_dl's
        own unit regex expects (comma->dot, append the "l" unit this
        regex group never captures), not via a bare to_float*10."""
        for raw, expected_dl in (("0,375", 3.75), ("0,75", 7.5),
                                 ("1,5", 15.0), ("3,0", 30.0)):
            with self.subTest(raw=raw):
                dl = build_db.parse_dl(raw.replace(",", ".") + " l")
                self.assertEqual(dl, expected_dl)

    def test_name_embedded_code_before_vintage_is_not_mistaken_for_it(self):
        """Confirmed real (Auktionskatalog_23052015.pdf, lots 1706-1709,
        "Arthur, David Cabernet Sauvignon Elevation 1147 1997 0,75 l"):
        "1147" is a cuvee/block code baked into the name, immediately
        before the real vintage+size pair. The lazy "name" group used
        to stop at "1147" as if it were the vintage, grabbing the real
        vintage "1997" as "size" (bottle_size_dl=19970.0). Requiring
        the size group to contain a decimal separator forces the
        regex to backtrack past the bare-integer code to the real
        vintage+size pair."""
        title = [
            _w("Arthur,", 57, 100, bold=True), _w("David", 100, 100,
                                                   bold=True),
            _w("Cabernet", 140, 100, bold=True), _w("Sauvignon", 190, 100,
                                                     bold=True),
            _w("Elevation", 240, 100, bold=True),
            _w("1147", 290, 100, bold=True),
            _w("1997", 320, 100, bold=True), _w("0,75", 350, 100,
                                                 bold=True),
            _w("l", 375, 100, bold=True),
        ]
        block = self._block(1706, title)
        parsed = build_db._koppe_pdf_parse_block(block, 1706)
        self.assertEqual(
            parsed["wine"]["name"],
            "Arthur, David Cabernet Sauvignon Elevation 1147")
        self.assertEqual(parsed["wine"]["vintage"], "1997")
        self.assertEqual(parsed["wine"]["size"], "0,75")

    def test_cask_strength_abv_decimal_is_not_mistaken_for_size(self):
        """Confirmed real (18032017_katalog.pdf, lot 955, "Ardbeg ...
        Uigeadaik The Ultimate Traditional Strength, 54,2 % Vol. NV
        0,7 l Schottland"): a cask-strength whisky's ABV is itself a
        decimal (54,2%), so it also passes the decimal-separator
        check -- distinguished from a real size by the literal "%"
        immediately following it, which a real size token never has."""
        title = [
            _w("Ardbeg", 57, 100, bold=True), _w("Strength,", 150, 100,
                                                  bold=True),
            _w("54,2", 220, 100, bold=True), _w("%", 250, 100, bold=True),
            _w("Vol.", 262, 100, bold=True), _w("NV", 290, 100, bold=True),
            _w("0,7", 315, 100, bold=True), _w("l", 335, 100, bold=True),
            _w("Schottland", 345, 100, bold=True),
        ]
        block = self._block(955, title)
        parsed = build_db._koppe_pdf_parse_block(block, 955)
        self.assertIsNone(parsed["wine"]["vintage"])
        self.assertEqual(parsed["wine"]["size"], "0,7")
        self.assertEqual(parsed["wine"]["region"], "Schottland")

    def test_no_title_returns_empty_name_for_caller_to_inherit(self):
        """A lot with no bold title text at all (a continuation of the
        previous lot's run) must come back with an empty name -- the
        inheritance itself happens one level up, in
        _koppe_pdf_parse_katalog's global-order pass."""
        block = self._block(71, [])
        parsed = build_db._koppe_pdf_parse_block(block, 71)
        self.assertIsNone(parsed["wine"]["name"])


if __name__ == "__main__":
    unittest.main()

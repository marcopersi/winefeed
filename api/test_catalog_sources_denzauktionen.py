import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from catalog_sources.denzauktionen import (
    parse_catalog_file, parse_catalog_pdf, _parse_catalog_text,
)

# Layout confirmed live 2026-12-19 against denzauktionen.ch's real
# pre-sale catalog PDF (auction #298): a wine-name header line (which
# may wrap onto a second, classification-only line when long), then one
# or more numbered lot lines ending in a CHF estimate range with no
# hammer price.
_SAMPLE_TEXT = """\
Château Léoville Las Cases, AC/MC, St. Julien, 2ème grand cru classé
6    6 Magnumflaschen, 1986, OHK    pro Lot    CHF    4200-6000
Château Pichon Lalande, AC/MC, Pauillac,
2ème grand cru classé
1    5 Magnumflaschen, 1989, in OHK    pro Lot    CHF    1500-2000
Champagne «Grand Siècle N°23», AC/MO, Champagne, Laurent-Perrier
56    1 Magnumflaschen    pro Lot    CHF    240-330
Mix-Lot diverse Weine
99    12 Flaschen    pro Lot    CHF    100-200
Château Latour, AC/MC, Pauillac, 1er grand cru classé
100    1 Flasche, 1990    pro Lot    CHF    500-700
Château Margaux, AC/MC, Margaux, 1er grand cru classé
101    1 Dutzend Flaschen, 2000    pro Lot    CHF    3000-4000
Château Péby Faugères, AC/MC, St. Emilion, grand cru classé, 2019 (2)
Château Faugères, AC/MC, St. Emilion, grand cru classé, 2019 (2)
La Fleur de Rocheyron, AC/MC, St. Emilion, 2019 (2)
72    Total 6 Flaschen, 2019, in OHK    pro Lot    CHF    300-450
"""


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see test_main.py's own note
# for the same pattern.
class TestParseCatalogText(unittest.TestCase):
    def setUp(self):
        self.lots, self.skipped_count = _parse_catalog_text(_SAMPLE_TEXT)
        self.by_no = {lot["lot_no"]: lot for lot in self.lots}

    def test_single_line_header(self):
        # The wine name is split at the bottling code (AC/MC) -- the
        # classification/region tail is never fed into wine_match's
        # matching key as part of "wine" (confirmed real: doing so
        # buried marquee châteaux like Margaux/Latour out of the
        # top-N entirely, see wine_match.py's own docstring).
        lot = self.by_no["6"]
        self.assertEqual(lot["wine"], "Château Léoville Las Cases")
        self.assertEqual(lot["region"], "St. Julien")
        self.assertEqual(lot["producer"], "Château Léoville Las Cases")
        self.assertEqual(lot["vintage"], 1986)
        self.assertEqual(lot["quantity"], 6)
        self.assertEqual(lot["bottle_size_dl"], 15.0)
        self.assertEqual(lot["estimate_low"], 4200.0)
        self.assertEqual(lot["estimate_high"], 6000.0)

    def test_wrapped_two_line_header_is_not_lost(self):
        # Regression: a long header that wraps onto a second,
        # classification-only line (confirmed real in the live PDF)
        # must not overwrite the wine name with just that fragment --
        # the two physical lines merge into one logical header before
        # splitting at the bottling code.
        lot = self.by_no["1"]
        self.assertEqual(lot["wine"], "Château Pichon Lalande")
        self.assertEqual(lot["region"], "Pauillac")
        self.assertEqual(lot["producer"], "Château Pichon Lalande")
        self.assertEqual(lot["quantity"], 5)
        self.assertEqual(lot["bottle_size_dl"], 15.0)

    def test_estimate_without_a_vintage(self):
        lot = self.by_no["56"]
        self.assertIsNone(lot["vintage"])
        self.assertEqual(lot["estimate_low"], 240.0)
        self.assertEqual(lot["estimate_high"], 330.0)

    def test_mixed_lot_flag(self):
        lot = self.by_no["99"]
        self.assertTrue(lot["mixed_lot"])

    def test_total_lot_summing_several_wines_is_flagged_mixed(self):
        # Regression (confirmed real): a "Total" lot sums several
        # immediately preceding wine headers (each ending in a per-wine
        # "(<n>)" bottle count) rather than belonging to a single wine
        # -- it must be flagged mixed_lot, not silently attributed to
        # whichever header happened to be sticky last, with that
        # header's own "(2)" count suffix leaking into the wine text.
        lot = self.by_no["72"]
        self.assertTrue(lot["mixed_lot"])
        self.assertIsNone(lot["wine"])
        self.assertIsNone(lot["producer"])
        self.assertEqual(lot["quantity"], 6)
        self.assertEqual(lot["vintage"], 2019)
        self.assertEqual(lot["estimate_low"], 300.0)
        self.assertEqual(lot["estimate_high"], 450.0)

    def test_wine_count_suffix_is_stripped_from_ordinary_headers(self):
        # The "(2)" per-wine count suffix must never leak into a wine
        # name used for fuzzy matching, even outside a Total group.
        lots, _ = _parse_catalog_text(
            "Château Test Estate, AC/MC, Pauillac, 2019 (2)\n"
            "5    1 Flasche, 2019    pro Lot    CHF    100-200\n")
        self.assertEqual(lots[0]["wine"], "Château Test Estate")
        self.assertEqual(lots[0]["region"], "Pauillac")
        self.assertEqual(lots[0]["producer"], "Château Test Estate")

    def test_single_bottle_size(self):
        lot = self.by_no["100"]
        self.assertEqual(lot["bottle_size_dl"], 7.5)
        self.assertEqual(lot["vintage"], 1990)

    def test_dutzend_multiplies_quantity(self):
        lot = self.by_no["101"]
        self.assertEqual(lot["quantity"], 12)
        self.assertEqual(lot["bottle_size_dl"], 7.5)

    def test_page_number_line_is_not_a_lot(self):
        lots, skipped_count = _parse_catalog_text(
            "Some Wine Header\n42\nActual text")
        self.assertEqual(lots, [])
        self.assertEqual(skipped_count, 0)  # no CHF/Sfr price -> not a lot

    def test_unrecognized_quantity_notation_does_not_misparse(self):
        # Regression: an un-anchored qty/unit match could previously
        # latch onto a later digit in malformed text (e.g. mistaking
        # "1/2 Flasche" for "2 Flasche") instead of correctly finding
        # no quantity at all.
        lots, skipped_count = _parse_catalog_text(
            "Some Wine\n1    1/2 Flasche, 1990    pro Lot    CHF    500-700")
        self.assertEqual(lots, [])
        self.assertEqual(skipped_count, 1)  # a real, priced row we couldn't parse

    def test_producer_wrapped_onto_its_own_line_is_not_lost(self):
        # Regression (confirmed real, live-verified 2026-12-19): a bare
        # producer name wrapping onto its own physical line (no
        # Château/Domaine prefix of its own) must still be picked up
        # as a continuation of the still-open previous header (it ends
        # in a trailing comma) -- not overwrite "wine" with just the
        # producer name on its own.
        lots, _ = _parse_catalog_text(
            "Champagne «Cristal», AC/MO, Champagne,\n"
            "Louis Roederer\n"
            "200    1 Flasche, 2008    pro Lot    CHF    600-800\n")
        self.assertEqual(lots[0]["wine"], "Champagne «Cristal»")
        self.assertEqual(lots[0]["region"], "Champagne")
        self.assertEqual(lots[0]["producer"], "Louis Roederer")

    def test_orphaned_annotation_note_does_not_become_a_fresh_header(self):
        # Regression (confirmed real): a stray condition/critic-score
        # note with nothing open to attach to (e.g. between two real
        # headers, or before the very first one) must never itself
        # become the sticky wine -- it carries no wine identity at all.
        lots, _ = _parse_catalog_text(
            "Château Real Estate, AC/MC, Pauillac, 1er grand cru classé\n"
            "10    1 Flasche, 2000    pro Lot    CHF    100-200\n"
            "Niv. TS (Parker 98)\n"
            "11    1 Flasche, 2001    pro Lot    CHF    150-250\n")
        self.assertEqual(lots[0]["wine"], "Château Real Estate")
        self.assertEqual(lots[1]["wine"], "Château Real Estate")

    def test_annotation_note_after_complete_header_does_not_corrupt_producer(self):
        # Regression (confirmed real): a condition-note line (matches
        # _NOTE_RE, e.g. "Kapseln leicht korrodiert") following an
        # already-COMPLETE header must be discarded outright, not
        # appended -- appending it shifts _split_wine_header's "last
        # comma part is the producer" rule onto the note text instead
        # of the real producer.
        lots, _ = _parse_catalog_text(
            "Musigny Blanc, AC/MO, Côte de Nuits, Grand cru, Comte de Vogüe\n"
            "50    1 Flasche, 2015    pro Lot    CHF    800-1200\n"
            "Gute Farbe, Etiketten leicht beschädigt/beschmutzt, "
            "Kapseln leicht korrodiert\n"
            "51    1 Flasche, 2016    pro Lot    CHF    800-1200\n")
        self.assertEqual(lots[0]["wine"], "Musigny Blanc")
        self.assertEqual(lots[0]["producer"], "Comte de Vogüe")
        self.assertEqual(lots[1]["wine"], "Musigny Blanc")
        self.assertEqual(lots[1]["producer"], "Comte de Vogüe")

    def test_inline_note_stapled_onto_a_real_header_is_not_discarded(self):
        # Regression (confirmed real, found via advisor review
        # 2026-12-19): a real, complete header line can carry its own
        # trailing condition-note clauses glued directly onto its end
        # (e.g. several bottles' individual fill levels), with no line
        # break -- "Château Beychevelle, AC/MC, St. Julien, 1990, 2x
        # Niv. IN, 2x Niv. TS". A naive whole-line NOTE_RE search wrongly
        # discarded this entire header (it contains "Niv."), so its lot
        # silently inherited the PREVIOUS wine instead. A line that
        # carries its own bottling code is never pure noise, regardless
        # of what's stapled onto its end.
        lots, _ = _parse_catalog_text(
            "Château Latour, AC/MC, Pauillac, 1er grand cru classé\n"
            "60    1 Flasche, 1982    pro Lot    CHF    500-700\n"
            "Château Beychevelle, AC/MC, St. Julien, 1990, 2x Niv. IN, "
            "2x Niv. TS\n"
            "61    1 Flasche, 1990    pro Lot    CHF    100-150\n")
        self.assertEqual(lots[0]["wine"], "Château Latour")
        self.assertEqual(lots[1]["wine"], "Château Beychevelle")
        self.assertEqual(lots[1]["producer"], "Château Beychevelle")
        self.assertEqual(lots[1]["region"], "St. Julien")

    def test_je_n_line_discarded_and_flags_next_lot_mixed(self):
        # Regression (confirmed real): a "Je <n> ..." ("each <n> ...")
        # line between a real header and its lot number describes
        # that lot as several distinct items (different wines, or
        # several vintages of the same wine) -- never itself a wine
        # name, and the lot it describes isn't safely scoreable as one
        # wine/vintage either, so it must not overwrite the sticky
        # header AND must flag the following lot(s) mixed_lot. The
        # flag stays set across MULTIPLE consecutive lot lines (even a
        # skipped one), not just the first -- confirmed real: "Je 1
        # Flasche 1991, 1994, ..." covers TWO lots (1299 and 1300),
        # since both are "6 Flaschen" sub-lots of the same six-vintage
        # vertical, not one. It's cleared only once a genuinely new
        # header is assigned (lot 1301's own header below).
        lots, _ = _parse_catalog_text(
            "San Leonardo «Selezione Novanta», MO/DOC, Trentino, Tenuta "
            "San Leonardo\n"
            "1298    5 Flaschen, 2018, in OHK    pro Lot    CHF    200-300\n"
            "Je 1 Flasche 1991, 1994, 1995, 1996, 1997, 1999\n"
            "1299    6 Flaschen, OHK    pro Lot    CHF    300-450\n"
            "1300    6 Flaschen, OHK    pro Lot    CHF    300-450\n"
            "Nebbiolo «Costa della Sesia», MO/DOC, Piemonte, Az. Agr. "
            "Antoniotti\n"
            "1301    6 Flaschen, 2018, OC    pro Lot    CHF    90-120\n")
        by_no = {lot["lot_no"]: lot for lot in lots}
        self.assertFalse(by_no["1298"]["mixed_lot"])
        self.assertEqual(by_no["1298"]["wine"], "San Leonardo «Selezione Novanta»")
        self.assertTrue(by_no["1299"]["mixed_lot"])
        self.assertEqual(
            by_no["1299"]["wine"], "San Leonardo «Selezione Novanta»")
        self.assertTrue(by_no["1300"]["mixed_lot"])
        # Cleared once the next real header (a different wine) starts.
        self.assertFalse(by_no["1301"]["mixed_lot"])
        self.assertEqual(by_no["1301"]["wine"], "Nebbiolo «Costa della Sesia»")

    def test_producer_fragment_without_trailing_comma_before_any_lot(self):
        # Regression (confirmed real): a producer name can wrap onto
        # its own line WITHOUT a trailing comma on the line before it
        # -- unlike the normal comma-continuation case -- as long as
        # the pending header already has its own bottling code and no
        # lot line has consumed it yet. Confirmed real for "Coche-
        # Dury" after "..., 1er cru, Domaine J.F." (a producer name
        # itself split mid-word across two physical lines).
        lots, _ = _parse_catalog_text(
            "Meursault-Caillerets, AC/MO, Côte de Beaune, 1er cru, "
            "Domaine J.F.\n"
            "Coche-Dury\n"
            "206    1 Flasche, 2011, Kapsel leicht besch.    pro Lot    "
            "CHF    800-1200\n")
        lot = {x["lot_no"]: x for x in lots}["206"]
        self.assertEqual(lot["wine"], "Meursault-Caillerets")
        self.assertEqual(lot["region"], "Côte de Beaune")
        self.assertEqual(lot["producer"], "Domaine J.F. Coche-Dury")

    def test_producer_fragment_is_not_merged_once_a_lot_has_used_the_header(self):
        # Regression (confirmed real): the no-trailing-comma producer-
        # wrap rule above must NOT fire once a lot line has already
        # consumed the pending header -- a later, unrelated code-less
        # line (e.g. a condition-note clause for a DIFFERENT wine)
        # would otherwise be wrongly appended to the already-finished
        # header instead of becoming its own thing. Confirmed real for
        # "Holz/Leder Box mit Karaffe" after a complete "Cognac
        # «Esprit Marcel Ragnaud», AC/MO, Cognac, Ragnaud-Sabourin" --
        # a lot line (395) had already used that header by then.
        lots, _ = _parse_catalog_text(
            "Cognac «Esprit Marcel Ragnaud», AC/MO,\n"
            "Cognac, Ragnaud-Sabourin\n"
            "395    1 Flasche, 1950    pro Lot    CHF    800-1500\n"
            "Holz/Leder Box mit Karaffe\n"
            "Rum «Vieux», Guadeloupe, Domaine de Séverin\n"
            "396    1 Flasche, 1984    pro Lot    CHF    800-1200\n")
        by_no = {x["lot_no"]: x for x in lots}
        self.assertEqual(by_no["395"]["producer"], "Ragnaud-Sabourin")
        self.assertEqual(by_no["396"]["wine"], "Rum «Vieux»")
        self.assertEqual(by_no["396"]["producer"], "Domaine de Séverin")
        self.assertEqual(by_no["396"]["region"], "Guadeloupe")

    def test_multi_line_hint_does_not_spawn_a_fresh_header_mid_wrap(self):
        # Regression (confirmed real): a "Je ..." multi-item hint can
        # itself wrap across SEVERAL physical lines (comma-continued,
        # same as a real header) -- confirmed real: "Je 1 Flasche;
        # Blanc 2021,\nViognier 2022, Syrah 2018,\nSelección Especial
        # 2019" is ONE hint describing a single 4-wine mixed lot. Its
        # own wrapped continuation lines must also be discarded, never
        # merged into pending_raw as if "Viognier 2022" were a fresh
        # wine name -- which would also wrongly clear force_mixed
        # before the lot it was meant to flag is reached.
        lots, _ = _parse_catalog_text(
            "Primitivo «Truppere», MO/IGT, Salento, Leone de Castris\n"
            "1097    6 Flaschen, 2019, OHK    pro Lot    CHF    90-150\n"
            "Je 1 Flasche; Blanc 2021,\n"
            "Viognier 2022, Syrah 2018,\n"
            "Selección Especial 2019\n"
            "1098    4 Flaschen, pro Lot    CHF    120-200\n")
        by_no = {x["lot_no"]: x for x in lots}
        self.assertTrue(by_no["1098"]["mixed_lot"])
        self.assertEqual(
            by_no["1098"]["wine"], "Primitivo «Truppere»")

    def test_force_mixed_does_not_leak_past_a_skipped_lot_onto_a_fresh_header(self):
        # Regression (confirmed real): a pending "Je ..." hint must
        # not leak past a SKIPPED lot line (one whose tail fails to
        # parse, e.g. an unrecognized "OHK Nr. <n>/<n>" clause) onto a
        # later, unrelated lot under a DIFFERENT, freshly-started
        # header -- it must still apply to every lot line up to that
        # fresh header (confirmed real for lots 1299/1300 themselves,
        # see test_je_n_line_discarded_and_flags_next_lot_mixed), but
        # never beyond it.
        lots, _ = _parse_catalog_text(
            "San Leonardo «Selezione Novanta», MO/DOC, Trentino, Tenuta "
            "San Leonardo\n"
            "1298    5 Flaschen, 2018, in OHK    pro Lot    CHF    200-300\n"
            "Je 1 Flasche 1991, 1994, 1995, 1996, 1997, 1999\n"
            "1299    6 Flaschen, OHK Nr. 113/200    pro Lot    CHF    "
            "300-450\n"
            "Amarone della Valpolicella «Riserva», MO/DOCG, Veneto, Az. "
            "Agr. Monte Faustino\n"
            "1301    6 Flaschen, 2010, OC    pro Lot    CHF    120-180\n")
        by_no = {x["lot_no"]: x for x in lots}
        self.assertNotIn("1299", by_no)  # unparseable tail, skipped
        self.assertFalse(by_no["1301"]["mixed_lot"])
        self.assertEqual(
            by_no["1301"]["wine"], "Amarone della Valpolicella «Riserva»")

    def test_backwards_estimate_range_is_dropped(self):
        lots, _ = _parse_catalog_text(
            "Some Wine\n1    1 Flasche, 2000    pro Lot    CHF    900-100")
        self.assertEqual(lots[0]["estimate_low"], None)
        self.assertEqual(lots[0]["estimate_high"], None)

    def test_trailing_star_after_lot_number_is_not_lost(self):
        # Regression (confirmed real, auction #277, 2026-12-19): a
        # trailing "*" directly after the lot number (no catalog
        # legend found explaining it, present on 270 of that real
        # catalog's own lot lines, clustering into whole contiguous
        # lot-number ranges) made the WHOLE line fail _LOT_LINE_RE,
        # not just its tail -- the lot never appeared in the parser's
        # output at all, and wasn't even counted by skipped_count
        # (that counter only fires for a RECOGNIZED lot line with an
        # unparseable tail). The DB's own lot_no for these rows is the
        # bare digits, no star.
        lots, skipped = _parse_catalog_text(
            "Some Wine\n27*    6 Flaschen, 2006, in OHK    pro Lot    CHF"
            "    1320-1560\n")
        by_no = {x["lot_no"]: x for x in lots}
        self.assertEqual(skipped, 0)
        self.assertIn("27", by_no)
        self.assertEqual(by_no["27"]["wine"], "Some Wine")
        self.assertEqual(by_no["27"]["quantity"], 6)


class TestParseCatalogPdf(unittest.TestCase):
    @patch("catalog_sources.denzauktionen.pdfplumber.open")
    def test_extracts_lots_from_pdf_pages(self, mock_open):
        page = MagicMock()
        page.extract_text.return_value = _SAMPLE_TEXT
        mock_pdf = MagicMock()
        mock_pdf.pages = [page]
        mock_open.return_value.__enter__.return_value = mock_pdf

        lots, skipped_count = parse_catalog_pdf(b"%PDF-fake")

        self.assertEqual(len(lots), 7)
        self.assertEqual(skipped_count, 0)
        self.assertEqual(lots[0]["currency"], "CHF")
        # "wine"/"producer"/"region" are the clean, split fields meant
        # for wine_match.suggest_wines; "description" carries the full
        # unsplit raw header instead, kept for storage/display only.
        self.assertEqual(lots[0]["wine"], "Château Léoville Las Cases")
        self.assertEqual(lots[0]["region"], "St. Julien")
        self.assertEqual(lots[0]["producer"], "Château Léoville Las Cases")
        self.assertEqual(
            lots[0]["description"],
            "Château Léoville Las Cases, AC/MC, St. Julien, "
            "2ème grand cru classé")

    @patch("catalog_sources.denzauktionen.pdfplumber.open")
    def test_no_lots_found_raises_422(self, mock_open):
        page = MagicMock()
        page.extract_text.return_value = "nothing resembling a catalog here"
        mock_pdf = MagicMock()
        mock_pdf.pages = [page]
        mock_open.return_value.__enter__.return_value = mock_pdf

        with self.assertRaises(HTTPException) as ctx:
            parse_catalog_pdf(b"%PDF-fake")
        self.assertEqual(ctx.exception.status_code, 422)

    @patch("catalog_sources.denzauktionen.pdfplumber.open")
    def test_unreadable_file_raises_422(self, mock_open):
        mock_open.side_effect = Exception("not a PDF")
        with self.assertRaises(HTTPException) as ctx:
            parse_catalog_pdf(b"garbage")
        self.assertEqual(ctx.exception.status_code, 422)


class TestParseCatalogFile(unittest.TestCase):
    def test_unknown_house_raises_400(self):
        with self.assertRaises(HTTPException) as ctx:
            parse_catalog_file("not-a-house", b"irrelevant")
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()

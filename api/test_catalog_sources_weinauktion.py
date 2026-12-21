import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from catalog_sources.weinauktion import (
    extract_auction_id, fetch_open_lots, _parse_quantity_and_size,
    _parse_producer_and_wine,
)

# Real shape confirmed in the archived pre-endgate-fix backup
# (Steinfels_Weinboerse_PRE_ENDGATE_BACKUP_20261207/weinboerse_303.json
# .bak): an open auction's lot already carries estimate_low/estimate_high
# with hammerPrice null/absent and state != "sold". ``description`` is
# HTML with <br>-separated segments -- producer (bold), wine name,
# vintage, THEN the quantity+format segment (bold), confirmed real; the
# quantity is never at the very start of the description.
_SAMPLE_BODY_PAGE_1 = {
    "items": [
        {
            "number": "1",
            "shortDescription": "CHATEAU MARGAUX . Grand Vin 2015;  4 Flaschen",
            "description": ("<b>CHATEAU MARGAUX</b><br>Grand Vin<br>2015<br>"
                             "<b>4 Flaschen</b><br><br><b></b>"),
            "basePrice": 200.0,
            "upperBasePrice": 300.0,
            "hammerPrice": None,
            "state": "open",
        },
        {
            "number": "2",
            "shortDescription": "CHATEAU MONTROSE . 2018;  1 Magnum",
            "description": ("<b>CHATEAU MONTROSE</b><br>2018<br>"
                             "<b>1 Magnum</b><br><br><b></b>"),
            "basePrice": 150.0,
            "upperBasePrice": 220.0,
            "hammerPrice": None,
            "state": "open",
        },
    ],
    "@related": {"auctions": [{"currency": "CHF"}]},
    "$totalPages": 1,
}


def _fake_response(body):
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=body)
    return resp


class TestExtractAuctionId(unittest.TestCase):
    def test_bare_numeric_id(self):
        self.assertEqual(extract_auction_id("303"), "303")

    def test_id_from_url(self):
        self.assertEqual(
            extract_auction_id(
                "https://auktion.weinauktion.ch/api/lots?cat_id=303&my=false"),
            "303")

    def test_unparseable_raises_422(self):
        with self.assertRaises(HTTPException) as ctx:
            extract_auction_id("not a url at all")
        self.assertEqual(ctx.exception.status_code, 422)


class TestParseQuantityAndSize(unittest.TestCase):
    def test_quantity_segment_after_producer_and_vintage(self):
        # The quantity+format segment is never first -- confirmed real.
        qty, size = _parse_quantity_and_size(
            "<b>BOLLINGER</b><br>James Bond 007 Edition Brut Millesime<br>"
            "2009<br><b>2 Flaschen</b><br><br>1er Etui<br><b></b>")
        self.assertEqual(qty, 2)
        self.assertEqual(size, "Flaschen")

    def test_numeric_wine_code_does_not_false_positive_as_quantity(self):
        # Regression (confirmed real): "11111" is this producer's own
        # cuvée code, not a quantity -- the real quantity segment "6
        # Flaschen" comes later and must win.
        qty, size = _parse_quantity_and_size(
            "<b>DOMINIQUE LEANDRE CHEVALIER</b><br>11111 (Merlot)<br>2020"
            "<br><b>6 Flaschen</b><br><br>OHK<br><b></b>")
        self.assertEqual(qty, 6)
        self.assertEqual(size, "Flaschen")

    def test_diverse_marks_mixed_assortment_with_no_single_size(self):
        qty2, size2 = _parse_quantity_and_size(
            "<b>JACQUESSON</b><br>1x 2009 0.75L Ay Zero Dosage,<br>"
            "1x NV 1.5L Cuvée 745<br><b>2 Diverse</b><br><br><b></b>")
        self.assertEqual(qty2, 2)
        self.assertIsNone(size2)

    def test_fraction_of_standard_bottle(self):
        qty, size = _parse_quantity_and_size(
            "<b>CHATEAU BATAILLEY</b><br>2015<br><b>24 3/8 Flaschen</b>"
            "<br><br>OHK<br><b></b>")
        self.assertEqual(qty, 24)
        self.assertEqual(size, "28.125cl")

    def test_double_magnum_two_words(self):
        qty, size = _parse_quantity_and_size(
            "<b>Château Batailley</b><br>5ème Cru Pauillac, 1977<br>"
            "<b>1 double magnum</b><br>")
        self.assertEqual(qty, 1)
        self.assertEqual(size, "doublemagnum")

    def test_format_word_before_explicit_size(self):
        # "impériale 6-liter" -- format word first, size confirmation
        # after, unlike the usual "<qty> <format>" order; the accented
        # word itself is never matched, the explicit size is.
        qty, size = _parse_quantity_and_size(
            "<b>Château Cap de Faugères</b><br>Côtes de Castillon, 2012<br>"
            "<b>1 impériale 6-liter OWC</b><br>")
        self.assertEqual(qty, 1)
        self.assertEqual(size, "6 liter")

    def test_no_recognizable_format_keeps_quantity_with_raw_fallback_text(self):
        # "piece" never validates against bottle_size's own vocabulary
        # (confirmed real, a decanter/accessory lot) -- the quantity is
        # still reported; the raw word is kept as a diagnostic breadcrumb
        # rather than discarded, but it will fail
        # bottle_size.parse_bottle_size_dl the same as if it were None.
        from bottle_size import parse_bottle_size_dl
        qty, size = _parse_quantity_and_size(
            "<b>WINE ACCESSORIES</b><br>Decanter<br><b>1 piece</b><br>")
        self.assertEqual(qty, 1)
        self.assertIsNone(parse_bottle_size_dl(size))

    def test_empty_description(self):
        self.assertEqual(_parse_quantity_and_size(""), (None, None))
        self.assertEqual(_parse_quantity_and_size(None), (None, None))


class TestParseProducerAndWine(unittest.TestCase):
    def test_producer_wine_and_vintage_are_split(self):
        # Regression (confirmed real via calibration against a real
        # closed auction, weinboerse #303, 2026-12-19): producer was
        # always None and the "wine" text included the quantity
        # segment and everything after it (condition notes, critic
        # scores, provenance marketing prose) -- feeding all of that
        # into wine_match.suggest_wines() scored only 19.6%/37.3%
        # top-1/top-5 against real resolved wine_ref_ids.
        producer, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>BOLLINGER</b><br>La Grande Année Rosé<br>2002<br>"
            "<b>6 Flaschen</b><br><br>OC, aus dem legendären Weinkeller "
            "des Old Swiss House<br><b>WS95</b><br>")
        self.assertEqual(producer, "BOLLINGER")
        self.assertEqual(wine, "La Grande Année Rosé")
        self.assertEqual(vintage, 2002)
        self.assertIsNone(region)
        self.assertFalse(mixed_lot)

    def test_steinfels_region_and_vintage_are_split_from_one_segment(self):
        # Regression (confirmed real, steinfels api-840 lot 551,
        # 2026-12-19): unlike weinboerse, a Steinfels lot usually has
        # no separate wine-name line at all -- producer then ONE
        # segment combining classification/region and vintage, e.g.
        # "Cru Bourgeois Saint-Estèphe, 2014".
        producer, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>Château Phélan Ségur</b><br>Cru Bourgeois Saint-Estèphe, "
            "2014<br><b>6 bottles OWC</b><br><br>Rating: <b>P91/WS91</b><br>",
            house="steinfels")
        self.assertEqual(producer, "Château Phélan Ségur")
        self.assertEqual(wine, "Château Phélan Ségur")
        self.assertEqual(vintage, 2014)
        self.assertEqual(region, "Cru Bourgeois Saint-Estèphe")
        self.assertFalse(mixed_lot)

    def test_steinfels_condition_notes_before_quantity_are_dropped(self):
        # Regression (confirmed real, steinfels api-840 lot 259,
        # 2026-12-19): a condition-note line ("hs, stl, hdl, dc, ...")
        # can appear BEFORE the quantity segment here, unlike
        # weinboerse (always after) -- without filtering it out, it
        # became the "wine" text, pure noise for matching.
        producer, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>Château Lafite Rothschild</b><br>1er Cru Pauillac, 1982<br>"
            "hs, stl, hdl, dc, Signs of seepage, Capsule cut, vintage on "
            "cork clearly visible<br><b>1 bottle</b><br>",
            house="steinfels")
        self.assertEqual(producer, "Château Lafite Rothschild")
        self.assertEqual(wine, "Château Lafite Rothschild")
        self.assertEqual(vintage, 1982)
        self.assertEqual(region, "1er Cru Pauillac")
        self.assertFalse(mixed_lot)

    def test_steinfels_vertical_subitems_flag_mixed_lot(self):
        # Regression (confirmed real, steinfels api-840 lot 57,
        # 2026-12-19): "1x <year>, <condition notes>" sub-items are
        # the same wine across several vintages under one lot number
        # -- ambiguous, same rule as weinboerse's own multi-vintage
        # detection, just a different sub-item shape (condition notes
        # instead of a repeated wine name after the year).
        _, wine, vintage, _, mixed_lot = _parse_producer_and_wine(
            "<b>Château Brane-Cantenac</b><br>2ème Cru Margaux<br>"
            "1x 1978, hs, lstl, ldl<br>2x 1982, 1bn, 1ts, lstl, ldl<br>"
            "1x 1994, lstl, ldl<br><b>4 bottles</b><br>",
            house="steinfels")
        self.assertIsNone(wine)
        self.assertIsNone(vintage)
        self.assertTrue(mixed_lot)

    def test_steinfels_lone_subitem_vintage_is_used_as_fallback(self):
        # A SINGLE "<N>x <year>, ..." sub-item (not a vertical of
        # several -- that's test_steinfels_vertical_subitems_flag_mixed
        # _lot above) still carries this lot's one real vintage, e.g.
        # "12x 1996 OWC" with no other vintage-bearing segment at all --
        # see _STEINFELS_VINTAGE_SUBITEM's own comment for why this
        # needs its own fallback variable rather than being read off
        # wine_parts (_wb_is_real_subwine correctly rejects it, it's
        # not a wine name).
        producer, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>Château Example</b><br>12x 1996 OWC<br><b>12 bottles</b><br>",
            house="steinfels")
        self.assertEqual(producer, "Château Example")
        self.assertEqual(wine, "Château Example")
        self.assertEqual(vintage, 1996)
        self.assertIsNone(region)
        self.assertFalse(mixed_lot)

    def test_steinfels_wine_name_survives_without_a_region_vintage_line(self):
        # Regression: a real wine-name segment that never gets a
        # region+vintage match (no comma+year suffix, e.g. an NV
        # Madeira/Sherry-style name or "Unico Reserva Especial, NV")
        # must survive into wine_parts -- the unconditional "drop
        # everything else in wine_parts" (see _STEINFELS_REGION_VINTAGE's
        # own comment two cases above) only fires AFTER a region+vintage
        # match is actually found; it must never fire, and the real
        # wine text must never be mistaken for condition-note prose,
        # when there is no such match at all.
        _, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>Vega Sicilia</b><br>Unico Reserva Especial, NV<br>"
            "<b>1 bottle</b><br>", house="steinfels")
        self.assertEqual(wine, "Unico Reserva Especial, NV")
        self.assertIsNone(vintage)
        self.assertIsNone(region)
        self.assertFalse(mixed_lot)

    def test_steinfels_pre_1900_vintage_is_recognized(self):
        # Regression (confirmed real, steinfels api-840 lot 236,
        # 2026-12-19): a pre-1900 vintage ("1870") was silently
        # unrecognized -- the year patterns only allowed 19xx/20xx.
        _, wine, vintage, region, mixed_lot = _parse_producer_and_wine(
            "<b>Château Lafite Rothschild</b><br>1er Cru Pauillac, 1870<br>"
            "hs, stl, dl, dc<br><b>1 bottle</b><br>",
            house="steinfels")
        self.assertEqual(wine, "Château Lafite Rothschild")
        self.assertEqual(vintage, 1870)
        self.assertEqual(region, "1er Cru Pauillac")
        self.assertFalse(mixed_lot)

    def test_disgorgement_date_in_wine_text_is_not_a_second_vintage(self):
        # Regression (confirmed real, weinboerse #303 lot 3,
        # 2026-12-19): a Champagne disgorgement date ("dég. 2020")
        # embedded INSIDE otherwise-real wine-identifying text is not
        # a second vintage -- wrongly flagging this mixed would have
        # made a clean, single-wine lot unmatchable (producer/wine
        # both forced to None).
        producer, wine, vintage, _, mixed_lot = _parse_producer_and_wine(
            "<b>CHARTOGNE-TAILLET</b><br>Les Grands Champs Extra Brut #16, "
            "dég. 2020<br>2016<br><b>3 Flaschen</b><br><br><b></b>")
        self.assertEqual(producer, "CHARTOGNE-TAILLET")
        self.assertIn("Les Grands Champs", wine)
        self.assertEqual(vintage, 2016)
        self.assertFalse(mixed_lot)

    def test_ohk_suffix_is_stripped_from_wine_name(self):
        producer, wine, _, _, _ = _parse_producer_and_wine(
            "<b>ELVIO COGNO</b><br>Barolo Ravera, OHK<br>2016<br>"
            "<b>6 Flaschen</b><br><br>VI94<br><b></b>")
        self.assertEqual(producer, "ELVIO COGNO")
        self.assertEqual(wine, "Barolo Ravera")

    def test_mixed_lot_placeholder_producer(self):
        producer, _, _, _, mixed_lot = _parse_producer_and_wine(
            "<b>MIXED LOT</b><br>Assorted Bordeaux<br>"
            "<b>6 Flaschen</b><br><br><b></b>")
        self.assertIsNone(producer)
        self.assertTrue(mixed_lot)

    def test_multi_wine_sub_items_flag_mixed_lot(self):
        # Once flagged mixed, producer/wine/vintage all come back None
        # -- there's no single true wine to match (same convention as
        # catalog_sources.denzauktionen's Total/Mix-Lot handling).
        producer, wine, _, _, mixed_lot = _parse_producer_and_wine(
            "<b>TOSCANA MISTA</b><br>1x Lupicaia Toscana IGT, "
            "Castello del Terriccio, 1x Bolgheri Superiore, "
            "Argentiera<br><b>2 Flaschen</b><br><br><b></b>")
        self.assertIsNone(producer)
        self.assertIsNone(wine)
        self.assertTrue(mixed_lot)

    def test_producer_alone_is_the_wine_when_no_separate_name_line(self):
        # First-growth-style lots: no separate wine-name line at all,
        # just producer then a bare vintage -- the producer itself is
        # the wine. Regression (confirmed real, weinboerse #303 lot
        # 148, 2026-12-19): without this fallback, wine_name ended up
        # None, and fetch_open_lots' OWN "wine is None" fallback then
        # reintroduced the full noisy flattened description instead.
        producer, wine, vintage, _, mixed_lot = _parse_producer_and_wine(
            "<b>OLIVIER BERNSTEIN</b><br>2011<br><b>1 Flasche</b><br><br>"
            "<b>VI95+</b><br>")
        self.assertEqual(producer, "OLIVIER BERNSTEIN")
        self.assertEqual(wine, "OLIVIER BERNSTEIN")
        self.assertEqual(vintage, 2011)
        self.assertFalse(mixed_lot)

    def test_diverse_quantity_with_leading_count_is_mixed(self):
        # Regression (confirmed real, weinboerse #303 lot 226,
        # 2026-12-19): the quantity segment is "2 Diverse", not a
        # bare "Diverse" -- re.match anchors at the very start, so it
        # never matched past the leading "2 ".
        _, _, _, _, mixed_lot = _parse_producer_and_wine(
            "<b>DOMAINE DES LAMBRAYS</b><br>1x 2019 1.5L, OHK (RP95), "
            "Security-Tag,<br>1x 2020 0.75L, OHK (RP96, WS96), "
            "Security-Tag<br><b>2 Diverse</b><br><br><b></b>")
        self.assertTrue(mixed_lot)

    def test_placeholder_producer_with_subitems_after_quantity_is_mixed(self):
        # Regression (confirmed real, weinboerse #303 lot 836,
        # 2026-12-19): a placeholder-producer assortment lists its
        # real sub-items AFTER the quantity segment, not before.
        producer, wine, vintage, _, mixed_lot = _parse_producer_and_wine(
            "<b>CHOIX DE SAUTERNES</b><br><b>3 Flaschen</b><br><br>"
            "2x 1956 Gilette,<br>1x 1975 Suduiraut;<br>"
            "E leicht befleckt<br><b></b>")
        self.assertIsNone(producer)
        self.assertIsNone(wine)
        self.assertIsNone(vintage)
        self.assertTrue(mixed_lot)

    def test_ambiguous_multi_vintage_is_flagged_mixed_not_guessed(self):
        # "2x 2015, 2x 2017, 2x 2019" is the SAME wine across three
        # vintages under one lot number -- more than one bare year
        # among the wine-identifying segments means there's no single
        # correct vintage to report, so the whole lot is mixed rather
        # than silently picking the first year.
        producer, wine, vintage, _, mixed_lot = _parse_producer_and_wine(
            "<b>PROVINS</b><br>Petite Arvine AOC Les Titans:<br>"
            "2x 2015, 2x 2017, 2x 2019<br><b>6 Flaschen</b><br><br>"
            "Aus dem Patrimoines-Tresor von Provins.<br><b></b>")
        self.assertIsNone(producer)
        self.assertIsNone(wine)
        self.assertIsNone(vintage)
        self.assertTrue(mixed_lot)

    def test_no_bold_segments_returns_all_none(self):
        self.assertEqual(
            _parse_producer_and_wine("plain text, no markup at all"),
            (None, None, None, None, False))

    def test_empty_description(self):
        self.assertEqual(
            _parse_producer_and_wine(""), (None, None, None, None, False))
        self.assertEqual(
            _parse_producer_and_wine(None), (None, None, None, None, False))


class TestFetchOpenLots(unittest.TestCase):
    def test_unknown_house_raises_400(self):
        with self.assertRaises(HTTPException) as ctx:
            fetch_open_lots("not-a-house", "303")
        self.assertEqual(ctx.exception.status_code, 400)

    @patch("catalog_sources.weinauktion.httpx.Client")
    def test_fetch_parses_lots_with_no_hammer_price(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.get.return_value = _fake_response(_SAMPLE_BODY_PAGE_1)
        mock_client_cls.return_value.__enter__.return_value = mock_client

        lots, skipped_count = fetch_open_lots("weinboerse", "303")

        self.assertEqual(skipped_count, 0)
        self.assertEqual(len(lots), 2)
        self.assertEqual(lots[0]["lot_no"], "1")
        self.assertEqual(lots[0]["quantity"], 4)
        self.assertEqual(lots[0]["bottle_size"], "Flaschen")
        self.assertEqual(lots[0]["estimate_low"], 200.0)
        self.assertEqual(lots[0]["estimate_high"], 300.0)
        self.assertEqual(lots[0]["currency"], "CHF")
        self.assertEqual(lots[0]["vintage"], 2015)
        self.assertNotIn("hammer_price", lots[0])

    @patch("catalog_sources.weinauktion.httpx.Client")
    def test_page_cap_overflow_raises_502_instead_of_truncating(
            self, mock_client_cls):
        # Regression (confirmed real, 2026-12-19): a real Steinfels
        # auction had more real pages than the (then 50-page) safety cap,
        # silently dropping over 500 real lots. _MAX_PAGES is now 400,
        # but the SAME silent-truncation risk exists for any auction
        # with more pages than that -- must fail loudly (502), never
        # hand back a partial catalog.
        body = dict(_SAMPLE_BODY_PAGE_1)
        body["$totalPages"] = 500
        mock_client = MagicMock()
        mock_client.get.return_value = _fake_response(body)
        mock_client_cls.return_value.__enter__.return_value = mock_client

        with self.assertRaises(HTTPException) as ctx:
            fetch_open_lots("steinfels", "840")
        self.assertEqual(ctx.exception.status_code, 502)

    @patch("catalog_sources.weinauktion.httpx.Client")
    def test_empty_auction_raises_404(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.get.return_value = _fake_response(
            {"items": [], "@related": {}, "$totalPages": 1})
        mock_client_cls.return_value.__enter__.return_value = mock_client

        with self.assertRaises(HTTPException) as ctx:
            fetch_open_lots("steinfels", "999")
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()

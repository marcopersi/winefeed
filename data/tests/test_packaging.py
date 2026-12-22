import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import build_wines  # noqa: E402
from build_db import SCHEMA  # noqa: E402
from wine_resolution.packaging import (  # noqa: E402
    extract_embedded_estimate, strip_oc_marker)


class TestExtractEmbeddedEstimate(unittest.TestCase):
    def test_no_noise_unchanged(self):
        name = ("NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                " Pinot Noir Les Margiles")
        self.assertEqual(
            extract_embedded_estimate(name), (name, None, None))

    def test_embedded_estimate_prefix_single_value_treated_as_high(self):
        # A bare single value is the house's own printed upper estimate
        # (the structured estimate_low column holds the starting bid for
        # this form -- in the live archive, the ratio of the text's own
        # value to estimate_low is exactly 10 for 57% of 8,587 real
        # cases and scattered across 3-50 for the rest, never close to
        # 1), so it fills estimate_high only.
        cleaned, lo, hi = extract_embedded_estimate(
            "Schätzpreis: 80 CHF HOSPICE DE BEAUNE Labouré-Roi,"
            " Pommard Cuvée Cyrot-Chaudron")
        self.assertEqual(
            cleaned,
            "HOSPICE DE BEAUNE Labouré-Roi, Pommard Cuvée Cyrot-Chaudron")
        self.assertIsNone(lo)
        self.assertEqual(hi, 80)

    def test_embedded_estimate_suffix_range_extracted(self):
        cleaned, lo, hi = extract_embedded_estimate(
            "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles Schätzpreis: 900 - 1'800 CHF")
        self.assertEqual(
            cleaned, "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                     " Pinot Noir Les Margiles")
        self.assertEqual(lo, 900)
        self.assertEqual(hi, 1800)

    def test_unrelated_trailing_period_untouched(self):
        self.assertEqual(
            extract_embedded_estimate("R.D."), ("R.D.", None, None))

    def test_none_input(self):
        self.assertEqual(extract_embedded_estimate(None), (None, None, None))

    def test_von_bis_lead_in_variant(self):
        cleaned, lo, hi = extract_embedded_estimate(
            "Viña Ardanza Reserva. je 1x 2007, 2010, 2015."
            " Schätzpreis von/bis:  15 - 90 CHF")
        self.assertEqual(
            cleaned, "Viña Ardanza Reserva. je 1x 2007, 2010, 2015")
        self.assertEqual(lo, 15)
        self.assertEqual(hi, 90)

    def test_period_as_thousands_separator(self):
        # Real steinfels raw_wine text.
        cleaned, lo, hi = extract_embedded_estimate(
            "Schätzpreis:  1.000 CHF    Château Mouton Rothschild"
            "  1er Cru Pauillac 1951 1 Flasche")
        self.assertEqual(
            cleaned,
            "Château Mouton Rothschild 1er Cru Pauillac 1951 1 Flasche")
        self.assertIsNone(lo)
        self.assertEqual(hi, 1000)

    def test_single_value_zero_is_null_sentinel_not_extracted(self):
        # Real steinfels raw_wine text. 0 is the loader's own "no real
        # estimate was ever entered" null sentinel (see module
        # docstring), never a genuine CHF-0 estimate.
        cleaned, lo, hi = extract_embedded_estimate(
            "Schätzpreis:  0 CHF    Weinzubehör,  Weindekanter"
            "    2 Stück 1x gross, 1x klein")
        self.assertEqual(
            cleaned, "Weinzubehör, Weindekanter 2 Stück 1x gross, 1x klein")
        self.assertIsNone(lo)
        self.assertIsNone(hi)

    def test_trailing_footnote_marker_consumed(self):
        # Real steinfels raw_wine shape (165 cases): a trailing
        # "&nbsp;(*)" footnote marker belongs to the estimate note, not
        # the wine name.
        cleaned, lo, hi = extract_embedded_estimate(
            "Pinot Noir Robert Gilliard 2010  12 Flaschen 6er OHK"
            "    Schätzpreis:  500 - 800 CHF    &nbsp;(*)")
        self.assertEqual(
            cleaned, "Pinot Noir Robert Gilliard 2010 12 Flaschen 6er OHK")
        self.assertEqual(lo, 500)
        self.assertEqual(hi, 800)


class TestStripOcMarker(unittest.TestCase):
    def test_no_noise_unchanged(self):
        name = ("NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                " Pinot Noir Les Margiles")
        self.assertEqual(strip_oc_marker(name), (name, None))

    def test_oc_dot_prefix(self):
        cleaned, is_ohk = strip_oc_marker(
            "OC. NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles")
        self.assertEqual(
            cleaned, "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                     " Pinot Noir Les Margiles")
        self.assertEqual(is_ohk, 1)

    def test_in_n_er_oc_dot_prefix(self):
        cleaned, is_ohk = strip_oc_marker(
            "in 6er OC. NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles")
        self.assertEqual(
            cleaned, "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                     " Pinot Noir Les Margiles")
        self.assertEqual(is_ohk, 1)

    def test_bare_oc_suffix_no_dot(self):
        cleaned, is_ohk = strip_oc_marker("Pommard Robert Doucet  OC")
        self.assertEqual(cleaned, "Pommard Robert Doucet")
        self.assertEqual(is_ohk, 1)

    def test_in_n_er_oc_suffix(self):
        cleaned, is_ohk = strip_oc_marker(
            "Il Carbonaione Podere Poggio Scalette in 6-er OC")
        self.assertEqual(cleaned, "Il Carbonaione Podere Poggio Scalette")
        self.assertEqual(is_ohk, 1)

    def test_ohk_marker_left_alone(self):
        # OHK has its own, differently-shaped handling elsewhere
        # (weinboerse's _WB_OHK_PREFIX) -- this function only ever
        # touches the bare "OC" spelling.
        name = "MARCHESI DI GRESY Barbaresco Martinenga Camp Gros 6er OHK"
        self.assertEqual(strip_oc_marker(name), (name, None))

    def test_aoc_word_not_mistaken_for_oc_marker(self):
        # "Pays d'Oc"/"AOC" must never be treated as a case marker --
        # word-boundary anchored to a bare "OC" token only.
        name = "PAYS D'OC Grès Saint Paul, Libertine Muscat sec"
        self.assertEqual(strip_oc_marker(name), (name, None))

    def test_unrelated_trailing_period_untouched(self):
        self.assertEqual(strip_oc_marker("R.D."), ("R.D.", None))

    def test_none_input(self):
        self.assertEqual(strip_oc_marker(None), (None, None))


class TestStripOcMarkerOverridesStaleIsOhkZero(unittest.TestCase):
    def test_explicit_marker_overrides_loader_written_zero(self):
        # Several loaders write is_ohk=0 explicitly whenever THEIR OWN,
        # differently-shaped OC/OHK detection found nothing -- that must
        # not block this marker from being recorded once it IS found.
        conn = sqlite3.connect(":memory:")
        conn.executescript(SCHEMA)
        pid = conn.execute(
            "INSERT INTO providers(name) VALUES ('weinboerse')").lastrowid
        aid = conn.execute(
            "INSERT INTO auctions(provider_id, auction_id, title,"
            " auction_date) VALUES (?,?,?,?)",
            (pid, "a1", "a1", "2020-01-01")).lastrowid
        conn.execute(
            "INSERT INTO lots(auction_id, lot_no, raw_wine, wine, is_ohk)"
            " VALUES (?,?,?,?,?)",
            (aid, "1", "Pommard Robert Doucet  OC",
             "Pommard Robert Doucet  OC", 0))
        conn.commit()

        build_wines._strip_oc_marker(conn)  # pylint: disable=protected-access

        self.assertEqual(
            conn.execute("SELECT wine, is_ohk FROM lots").fetchone(),
            ("Pommard Robert Doucet", 1))
        conn.close()


if __name__ == "__main__":
    unittest.main()

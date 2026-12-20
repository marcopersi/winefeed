"""Unit tests for db.py's Phase 4a "Katalog-Scanner" helpers
(get_fx_rate/_percentile/historical_price_stats) -- review finding: these
had zero coverage despite historical_price_stats' own docstring
describing a confirmed, already-fixed window-anchoring bug."""
import sqlite3
import unittest

import db


def _make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE lots (
            id INTEGER PRIMARY KEY, wine_ref_id INTEGER,
            lot_date TEXT, price_per_bottle_eur REAL,
            lot_kind TEXT, vintage_status TEXT, vintage_final INTEGER,
            price_kind TEXT, bottle_size_dl REAL, sold INTEGER);
        CREATE TABLE fx_rates (
            currency TEXT, date TEXT, per_eur REAL, source TEXT);
    """)
    return conn


def _insert_priceable_lot(conn, lot_id, wine_id, *, vintage, lot_date, price):
    conn.execute(
        "INSERT INTO lots VALUES (?, ?, ?, ?, 'SINGLE', 'STRUCTURED', ?,"
        " NULL, 7.5, 1)",
        (lot_id, wine_id, lot_date, price, vintage))


class TestGetFxRate(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()

    def tearDown(self):
        self.conn.close()

    def test_eur_is_always_1_regardless_of_table_contents(self):
        self.assertEqual(db.get_fx_rate(self.conn, "EUR", "2023-01-01"), 1.0)

    def test_returns_nearest_rate_on_or_before_date(self):
        self.conn.executescript("""
            INSERT INTO fx_rates VALUES ('CHF', '2023-01-01', 1.05, 'x');
            INSERT INTO fx_rates VALUES ('CHF', '2023-02-01', 1.02, 'x');
            INSERT INTO fx_rates VALUES ('CHF', '2023-03-01', 1.01, 'x');
        """)
        self.assertEqual(
            db.get_fx_rate(self.conn, "CHF", "2023-02-15"), 1.02)

    def test_exact_date_match_is_used(self):
        self.conn.execute(
            "INSERT INTO fx_rates VALUES ('CHF', '2023-02-01', 1.02, 'x')")
        self.assertEqual(
            db.get_fx_rate(self.conn, "CHF", "2023-02-01"), 1.02)

    def test_none_when_no_rate_on_or_before_date(self):
        self.conn.execute(
            "INSERT INTO fx_rates VALUES ('CHF', '2023-03-01', 1.01, 'x')")
        self.assertIsNone(db.get_fx_rate(self.conn, "CHF", "2023-01-01"))

    def test_none_for_unsupported_currency(self):
        self.conn.execute(
            "INSERT INTO fx_rates VALUES ('CHF', '2023-03-01', 1.01, 'x')")
        self.assertIsNone(db.get_fx_rate(self.conn, "JPY", "2023-03-01"))


class TestPercentile(unittest.TestCase):
    def test_single_value(self):
        self.assertEqual(db._percentile([42.0], 0.5), 42.0)  # pylint: disable=protected-access

    def test_median_of_odd_count_is_middle_value(self):
        self.assertEqual(db._percentile([1.0, 2.0, 3.0], 0.5), 2.0)  # pylint: disable=protected-access

    def test_median_of_even_count_interpolates(self):
        self.assertEqual(db._percentile([1.0, 2.0, 3.0, 4.0], 0.5), 2.5)  # pylint: disable=protected-access

    def test_p25_and_p75_bracket_the_median(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        p25 = db._percentile(values, 0.25)  # pylint: disable=protected-access
        p75 = db._percentile(values, 0.75)  # pylint: disable=protected-access
        median = db._percentile(values, 0.5)  # pylint: disable=protected-access
        self.assertLess(p25, median)
        self.assertGreater(p75, median)


class TestHistoricalPriceStats(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()

    def tearDown(self):
        self.conn.close()

    def test_no_rows_returns_insufficient_data_shape(self):
        stats = db.historical_price_stats(self.conn, wine_id=1, vintage=2018)
        self.assertEqual(stats["n_obs"], 0)
        self.assertIsNone(stats["median_eur"])
        self.assertIsNone(stats["p25_eur"])
        self.assertIsNone(stats["p75_eur"])
        self.assertIsNone(stats["latest_observation_date"])

    def test_computes_median_and_latest_date_over_priceable_lots(self):
        _insert_priceable_lot(
            self.conn, 1, 1, vintage=2018, lot_date="2022-01-01", price=100.0)
        _insert_priceable_lot(
            self.conn, 2, 1, vintage=2018, lot_date="2022-06-01", price=200.0)
        _insert_priceable_lot(
            self.conn, 3, 1, vintage=2018, lot_date="2023-01-01", price=300.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2024-01-01")
        self.assertEqual(stats["n_obs"], 3)
        self.assertEqual(stats["median_eur"], 200.0)
        self.assertEqual(stats["latest_observation_date"], "2023-01-01")

    def test_before_date_excludes_that_auctions_own_results(self):
        # The calibration scenario this field exists for: a 2023 auction's
        # own lots must not leak into its own comparison baseline.
        _insert_priceable_lot(
            self.conn, 1, 1, vintage=2018, lot_date="2022-01-01", price=100.0)
        _insert_priceable_lot(
            self.conn, 2, 1, vintage=2018, lot_date="2023-06-01", price=999.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 1)
        self.assertEqual(stats["median_eur"], 100.0)

    def test_window_is_anchored_to_before_date_not_today(self):
        # Review finding reproduced: anchoring the trailing window to
        # today() while excluding everything on/after an old before_date
        # would wrongly shrink the usable history down to a sliver
        # between (today - WINDOW_YEARS) and before_date. A lot just
        # inside the window measured from before_date (not from today)
        # must still be counted.
        _insert_priceable_lot(
            self.conn, 1, 1, vintage=2018, lot_date="2019-02-01", price=150.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 1)
        self.assertEqual(stats["median_eur"], 150.0)

    def test_lot_before_the_trailing_window_is_excluded(self):
        _insert_priceable_lot(
            self.conn, 1, 1, vintage=2018, lot_date="2010-01-01", price=150.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 0)

    def test_non_priceable_mixed_lot_is_excluded(self):
        self.conn.execute(
            "INSERT INTO lots VALUES (1, 1, '2022-01-01', 999.0, 'MIXED',"
            " 'STRUCTURED', 2018, NULL, 7.5, 1)")
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 0)

    def test_different_wine_id_is_excluded(self):
        _insert_priceable_lot(
            self.conn, 1, 2, vintage=2018, lot_date="2022-01-01", price=150.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 0)

    def test_different_vintage_is_excluded(self):
        _insert_priceable_lot(
            self.conn, 1, 1, vintage=2019, lot_date="2022-01-01", price=150.0)
        stats = db.historical_price_stats(
            self.conn, wine_id=1, vintage=2018, before_date="2023-06-01")
        self.assertEqual(stats["n_obs"], 0)


if __name__ == "__main__":
    unittest.main()

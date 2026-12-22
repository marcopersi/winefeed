"""analytics.build_analytics -- pure-logic tests for compute_series_metrics
(no DB) plus small in-memory-DB tests for build()'s schema/country rollup."""
import sqlite3
import unittest

from analytics import build_analytics as ba


def _rows(*year_price_pairs):
    return [(str(y), p) for y, p in year_price_pairs]


class ComputeSeriesMetricsTests(unittest.TestCase):
    def test_empty_series_is_fully_null(self):
        m = ba.compute_series_metrics([])
        self.assertEqual(m["n_periods"], 0)
        self.assertFalse(m["eligible_performance"])
        self.assertFalse(m["eligible_volatility"])

    def test_single_lot_year_does_not_count_as_a_valid_period(self):
        # One lot -- a "median" of one observation, not a real period.
        rows = _rows((2018, 100), (2019, 100), (2020, 100), (2021, 100))
        # Each year has exactly 1 lot -> 0 valid periods.
        m = ba.compute_series_metrics(rows)
        self.assertEqual(m["n_periods"], 0)

    def test_fewer_than_3_valid_periods_is_not_eligible_for_performance(self):
        rows = _rows((2018, 100), (2018, 100), (2021, 200), (2021, 200))
        m = ba.compute_series_metrics(rows)
        self.assertEqual(m["n_periods"], 2)
        self.assertFalse(m["eligible_performance"])
        self.assertIsNone(m["performance_cagr"])

    def test_span_under_3_years_is_not_eligible_for_performance(self):
        rows = _rows(
            (2018, 100), (2018, 100),
            (2019, 150), (2019, 150),
            (2020, 200), (2020, 200))
        m = ba.compute_series_metrics(rows)
        self.assertEqual(m["n_periods"], 3)
        self.assertEqual(m["last_period"] - m["first_period"], 2)
        self.assertFalse(m["eligible_performance"])

    def test_peak_one_year_after_first_is_not_eligible_despite_enough_span(self):
        # Guards the "single jump dominates the ranking" trap: overall
        # span is 4 years (>= MIN_SPAN_YEARS), but the peak sits right
        # next to the first valid period (1-year span), which must not
        # produce a CAGR from a single data-point pair.
        rows = _rows(
            (2018, 100), (2018, 100),
            (2019, 500), (2019, 500),  # peak, only 1 year after first
            (2020, 150), (2020, 150),
            (2022, 160), (2022, 160))
        m = ba.compute_series_metrics(rows)
        self.assertEqual(m["n_periods"], 4)
        self.assertFalse(m["eligible_performance"])
        self.assertIsNone(m["performance_cagr"])

    def test_eligible_performance_computes_cagr_from_first_to_peak(self):
        rows = _rows(
            (2018, 100), (2018, 100),
            (2019, 120), (2019, 120),
            (2020, 150), (2020, 150),
            (2021, 200), (2021, 200))  # peak, 3 years after first
        m = ba.compute_series_metrics(rows)
        self.assertTrue(m["eligible_performance"])
        self.assertEqual(m["first_period"], 2018)
        self.assertEqual(m["peak_period"], 2021)
        self.assertAlmostEqual(m["first_median_eur"], 100.0)
        self.assertAlmostEqual(m["max_median_eur"], 200.0)
        expected_cagr = (200.0 / 100.0) ** (1 / 3) - 1
        self.assertAlmostEqual(m["performance_cagr"], expected_cagr)

    def test_peak_before_last_period_is_still_used_not_last_period(self):
        # A wine whose last available year is a trough must still be
        # scored on its real peak, not penalized for not "staying up".
        rows = _rows(
            (2015, 100), (2015, 100),
            (2016, 110), (2016, 110),
            (2018, 400), (2018, 400),  # peak
            (2020, 120), (2020, 120))  # trough, last period
        m = ba.compute_series_metrics(rows)
        self.assertTrue(m["eligible_performance"])
        self.assertEqual(m["peak_period"], 2018)
        self.assertEqual(m["last_period"], 2020)

    def test_volatility_needs_at_least_2_adjacent_year_returns(self):
        rows = _rows(
            (2018, 100), (2018, 100),
            (2019, 120), (2019, 120),
            (2022, 300), (2022, 300))  # not adjacent to 2019 -- no return
        m = ba.compute_series_metrics(rows)
        self.assertEqual(m["n_returns"], 1)  # only 2018->2019
        self.assertFalse(m["eligible_volatility"])
        self.assertIsNone(m["volatility_log_return_stdev"])

    def test_non_adjacent_year_gap_is_excluded_from_returns(self):
        rows = _rows(
            (2010, 100), (2010, 100),
            (2011, 110), (2011, 110),
            (2012, 120), (2012, 120),
            (2020, 100000), (2020, 100000))  # huge multi-year gap
        m = ba.compute_series_metrics(rows)
        # Only 2010->2011 and 2011->2012 are adjacent; 2012->2020 (8-year
        # gap) must be excluded, not treated as a wild 1-year return.
        self.assertEqual(m["n_returns"], 2)
        self.assertTrue(m["eligible_volatility"])

    def test_volatility_is_a_real_stdev_of_log_returns(self):
        import math
        import statistics
        rows = _rows(
            (2010, 100), (2010, 100),
            (2011, 110), (2011, 110),
            (2012, 90), (2012, 90))
        m = ba.compute_series_metrics(rows)
        expected = statistics.stdev(
            [math.log(110 / 100), math.log(90 / 110)])
        self.assertAlmostEqual(m["volatility_log_return_stdev"], expected)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript("""
            CREATE TABLE lots (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER,
                vintage_final INTEGER, lot_date TEXT,
                price_per_bottle_eur REAL, origin_id TEXT,
                lot_kind TEXT, vintage_status TEXT, sold INTEGER,
                price_kind TEXT, bottle_size_dl REAL, ppb_flags TEXT);
            CREATE TABLE wine_origins (
                origin_id TEXT PRIMARY KEY, country_code TEXT,
                country_en TEXT);
        """)

    def tearDown(self):
        self.conn.close()

    def _insert_lot(self, lot_id, wine_ref_id, vintage, lot_date, price,
                    origin_id=None, flags=None):
        self.conn.execute(
            "INSERT INTO lots VALUES (?, ?, ?, ?, ?, ?, 'SINGLE',"
            " 'STRUCTURED', 1, NULL, 7.5, ?)",
            (lot_id, wine_ref_id, vintage, lot_date, price, origin_id,
             flags))

    def test_schema_created_and_idempotent_rerun(self):
        ba.build(self.conn)
        ba.build(self.conn)  # must not raise, must not duplicate
        n = self.conn.execute(
            "SELECT COUNT(*) FROM wine_analytics").fetchone()[0]
        self.assertEqual(n, 0)

    def test_flagged_lots_are_excluded_from_the_series(self):
        for i, (year, price) in enumerate(
                [(2018, 100), (2019, 100), (2020, 100), (2021, 999)]):
            self._insert_lot(i, 1, 2018, f"{year}-01-01", price,
                             flags="OUTLIER" if price == 999 else None)
        # Add a real second lot per non-outlier year so they're valid.
        for i, (year, price) in enumerate(
                [(2018, 100), (2019, 100), (2020, 100)], start=10):
            self._insert_lot(i, 1, 2018, f"{year}-01-01", price)
        ba.build(self.conn)
        row = self.conn.execute(
            "SELECT n_periods FROM wine_analytics"
            " WHERE wine_ref_id = 1 AND vintage = 2018").fetchone()
        self.assertEqual(row[0], 3)

    def test_country_rollup_counts_lots_and_pools_performance(self):
        self.conn.execute(
            "INSERT INTO wine_origins VALUES ('FR-1', 'FR', 'France')")
        # wine 1, vintage 2018: eligible performance series, French origin.
        for lot_id, (year, price) in enumerate([
                (2018, 100), (2018, 100), (2019, 120),
                (2019, 120), (2021, 200), (2021, 200)]):
            self._insert_lot(lot_id, 1, 2018,
                             f"{year}-06-01", price, origin_id="FR-1")
        ba.build(self.conn)
        wine_row = self.conn.execute(
            "SELECT eligible_performance, performance_cagr"
            " FROM wine_analytics WHERE wine_ref_id = 1").fetchone()
        self.assertEqual(wine_row[0], 1)

        country_row = self.conn.execute(
            "SELECT wine_record_count, eligible_series_count,"
            " median_performance_cagr FROM country_analytics"
            " WHERE country_code = 'FR'").fetchone()
        self.assertEqual(country_row[0], 6)  # 6 lots total
        self.assertEqual(country_row[1], 1)  # 1 eligible series
        # Below MIN_COUNTRY_SERIES -> no median shown even though we
        # know the one series' own CAGR.
        self.assertIsNone(country_row[2])

    def test_wine_with_no_origin_is_absent_from_country_votes(self):
        for year, price in [(2018, 100), (2019, 110), (2020, 120)]:
            self._insert_lot(hash((year, price)) % 10**8, 1, 2018,
                             f"{year}-06-01", price, origin_id=None)
            self._insert_lot(hash((year, price, 2)) % 10**8, 1, 2018,
                             f"{year}-07-01", price, origin_id=None)
        ba.build(self.conn)
        total_lots = sum(
            row[0] for row in
            self.conn.execute(
                "SELECT wine_record_count FROM country_analytics"))
        self.assertEqual(total_lots, 0)


if __name__ == "__main__":
    unittest.main()

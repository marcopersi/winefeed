"""Unit tests for catalog_scoring.score_lot -- pure scoring, no HTTP/
FastAPI coupling. Same in-memory fixture pattern as test_db.py (whose
get_fx_rate/historical_price_stats this module calls directly)."""
import sqlite3
import unittest

import catalog_scoring as cs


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


# Baseline, scorable arguments for score_lot -- each test overrides only
# what it's actually exercising.
_BASE_KWARGS = {
    "wine_id": 1, "vintage": 2020, "estimate_high": 700.0, "quantity": 12,
    "currency": "EUR", "bottle_size_dl": 7.5, "premium_rate": 0.1,
    "price_date": "2026-01-01",
}


class TestScoreLot(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()
        for i, price in enumerate([100.0, 110.0, 120.0, 130.0]):
            _insert_priceable_lot(
                self.conn, i + 1, 1, vintage=2020,
                lot_date="2026-01-01", price=price)

    def tearDown(self):
        self.conn.close()

    def _score(self, **overrides):
        kwargs = {**_BASE_KWARGS, **overrides}
        return cs.score_lot(self.conn, **kwargs)

    def test_scorable_lot_returns_no_flags(self):
        result = self._score()
        self.assertEqual(result["flags"], [])
        self.assertIsNotNone(result["undervalued_score"])

    def test_median_p25_p75_pass_through_from_historical_price_stats(self):
        result = self._score()
        self.assertEqual(result["median_eur"], 115.0)
        self.assertEqual(result["n_obs"], 4)

    def test_eur_per_bottle_applies_premium_and_divides_by_quantity(self):
        # estimate_high=700 EUR, premium_rate=0.1, quantity=12, fx=1.0:
        # (700 * 1.1) / 12.
        result = self._score(
            estimate_high=700.0, quantity=12, premium_rate=0.1,
            currency="EUR")
        self.assertAlmostEqual(
            result["estimate_high_eur_per_bottle"], 700 * 1.1 / 12, places=6)

    def test_score_formula_matches_median_minus_estimate_over_median(self):
        result = self._score()
        expected = (
            (115.0 - result["estimate_high_eur_per_bottle"]) / 115.0)
        self.assertAlmostEqual(result["undervalued_score"], expected, places=6)

    def test_non_eur_currency_divides_by_fx_rate_not_multiplies(self):
        # Pin the FX direction bug (plan doc's own pseudocode had this
        # backwards, see catalog_scoring's module docstring): a rate far
        # from 1 (CHF = 2 units per EUR) must roughly HALVE the EUR
        # estimate, not double it. Multiplying instead of dividing would
        # have put the per-bottle price at 700*2*1.1/12 = 128.33, firmly
        # above the 115 median (a false "not undervalued"); dividing
        # puts it at 700/2*1.1/12 = 32.08, firmly below it.
        self.conn.execute(
            "INSERT INTO fx_rates VALUES ('CHF', '2026-01-01', 2.0, 'x')")
        result = self._score(currency="CHF", estimate_high=700.0)
        self.assertAlmostEqual(
            result["estimate_high_eur_per_bottle"], 700 / 2.0 * 1.1 / 12,
            places=6)
        self.assertGreater(result["undervalued_score"], 0)

    def test_non_standard_bottle_size_is_size_mismatch(self):
        result = self._score(bottle_size_dl=15.0)
        self.assertIn(cs.FLAG_SIZE_MISMATCH, result["flags"])
        self.assertIsNone(result["undervalued_score"])

    def test_unknown_bottle_size_is_size_mismatch(self):
        result = self._score(bottle_size_dl=None)
        self.assertIn(cs.FLAG_SIZE_MISMATCH, result["flags"])

    def test_nv_vintage_is_not_scorable(self):
        result = self._score(vintage=None)
        self.assertIn(cs.FLAG_NV_NOT_SCORABLE, result["flags"])
        self.assertIsNone(result["undervalued_score"])
        # No historical_price_stats call at all for NV -- n_obs falls
        # back to 0, not whatever the (irrelevant) vintage=2020 series has.
        self.assertEqual(result["n_obs"], 0)

    def test_missing_quantity_is_quantity_unknown(self):
        result = self._score(quantity=0)
        self.assertIn(cs.FLAG_QUANTITY_UNKNOWN, result["flags"])

    def test_negative_quantity_is_quantity_unknown(self):
        # A negative quantity must never reach the division below --
        # that would flip the sign of estimate_high_eur_per_bottle and
        # produce a bogus, unflagged "bargain" score.
        result = self._score(quantity=-1)
        self.assertIn(cs.FLAG_QUANTITY_UNKNOWN, result["flags"])
        self.assertIsNone(result["undervalued_score"])

    def test_missing_estimate_is_estimate_unavailable(self):
        result = self._score(estimate_high=None)
        self.assertIn(cs.FLAG_ESTIMATE_UNAVAILABLE, result["flags"])

    def test_zero_estimate_is_estimate_unavailable(self):
        # A zero would otherwise divide down to a 100% "undervalued"
        # score and sort first in the ranking -- not caught by the
        # "estimate_high is None" check alone.
        result = self._score(estimate_high=0)
        self.assertIn(cs.FLAG_ESTIMATE_UNAVAILABLE, result["flags"])
        self.assertIsNone(result["undervalued_score"])

    def test_negative_estimate_is_estimate_unavailable(self):
        result = self._score(estimate_high=-50.0)
        self.assertIn(cs.FLAG_ESTIMATE_UNAVAILABLE, result["flags"])

    def test_non_finite_estimate_is_estimate_unavailable(self):
        # Reachable via the CSV path's float() conversion (e.g. a literal
        # "inf"/"nan" cell) before this guard was added there too.
        result = self._score(estimate_high=float("nan"))
        self.assertIn(cs.FLAG_ESTIMATE_UNAVAILABLE, result["flags"])
        result = self._score(estimate_high=float("inf"))
        self.assertIn(cs.FLAG_ESTIMATE_UNAVAILABLE, result["flags"])

    def test_mixed_lot_is_flagged_and_not_scored(self):
        # A mixed lot bundles several distinct wines under one lot_no
        # (catalog_sources' own contract) -- even if an admin manually
        # confirms one of them via a single stable_key, the lot's
        # quantity/estimate still cover ALL the bundled bottles, not
        # just the confirmed wine's share.
        result = self._score(mixed_lot=True)
        self.assertIn(cs.FLAG_MIXED_LOT, result["flags"])
        self.assertIsNone(result["undervalued_score"])

    def test_mixed_lot_combines_with_other_flags(self):
        result = self._score(mixed_lot=True, vintage=None)
        self.assertIn(cs.FLAG_MIXED_LOT, result["flags"])
        self.assertIn(cs.FLAG_NV_NOT_SCORABLE, result["flags"])

    def test_unsupported_currency_is_fx_unavailable(self):
        result = self._score(currency="ZZZ")
        self.assertIn(cs.FLAG_FX_UNAVAILABLE, result["flags"])

    def test_no_currency_at_all_is_fx_unavailable(self):
        result = self._score(currency=None)
        self.assertIn(cs.FLAG_FX_UNAVAILABLE, result["flags"])

    def test_too_few_observations_is_insufficient_data(self):
        conn = _make_conn()
        _insert_priceable_lot(
            conn, 1, 1, vintage=2020, lot_date="2026-01-01", price=100.0)
        result = cs.score_lot(conn, **_BASE_KWARGS)
        self.assertIn(cs.FLAG_INSUFFICIENT_DATA, result["flags"])
        self.assertIsNone(result["undervalued_score"])
        self.assertEqual(result["n_obs"], 1)
        conn.close()

    def test_non_positive_median_is_insufficient_data(self):
        conn = _make_conn()
        for i, price in enumerate([0.0, -5.0, 0.0, 0.0]):
            _insert_priceable_lot(
                conn, i + 1, 1, vintage=2020, lot_date="2026-01-01",
                price=price)
        result = cs.score_lot(conn, **_BASE_KWARGS)
        self.assertIn(cs.FLAG_INSUFFICIENT_DATA, result["flags"])
        conn.close()

    def test_multiple_independent_flags_can_combine(self):
        result = self._score(bottle_size_dl=15.0, vintage=None)
        self.assertIn(cs.FLAG_SIZE_MISMATCH, result["flags"])
        self.assertIn(cs.FLAG_NV_NOT_SCORABLE, result["flags"])

    def test_before_date_excludes_later_observations(self):
        # The auction itself must not leak into its own comparison
        # baseline -- same before_date mechanism historical_price_stats
        # already has, score_lot just passes it through unchanged.
        conn = _make_conn()
        _insert_priceable_lot(
            conn, 1, 1, vintage=2020, lot_date="2020-01-01", price=50.0)
        _insert_priceable_lot(
            conn, 2, 1, vintage=2020, lot_date="2020-02-01", price=60.0)
        _insert_priceable_lot(
            conn, 3, 1, vintage=2020, lot_date="2020-03-01", price=70.0)
        # These three would pull the median way up if not excluded.
        _insert_priceable_lot(
            conn, 4, 1, vintage=2020, lot_date="2026-06-01", price=9999.0)
        result = cs.score_lot(
            conn, **{**_BASE_KWARGS, "before_date": "2020-04-01"})
        self.assertEqual(result["n_obs"], 3)
        self.assertEqual(result["median_eur"], 60.0)
        conn.close()


if __name__ == "__main__":
    unittest.main()

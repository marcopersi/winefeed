"""Integration tests for GET /v1/analytics/wines/top and GET /v1/
analytics/countries -- same fixture-DB convention as test_main.py."""
import os
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

import db
import main


class TestAnalyticsEndpointsWithData(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.tmp_path = tmp.name
        conn = sqlite3.connect(self.tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                producer TEXT, region TEXT);
            CREATE TABLE wine_analytics (
                wine_ref_id INTEGER, vintage INTEGER, n_periods INTEGER,
                n_lots INTEGER, first_period INTEGER, last_period INTEGER,
                peak_period INTEGER, first_median_eur REAL,
                max_median_eur REAL, performance_cagr REAL,
                n_returns INTEGER, volatility_log_return_stdev REAL,
                eligible_performance INTEGER, eligible_volatility INTEGER,
                computed_at TEXT);
            CREATE TABLE country_analytics (
                country_code TEXT PRIMARY KEY, country_name TEXT,
                wine_record_count INTEGER, eligible_series_count INTEGER,
                median_performance_cagr REAL, computed_at TEXT);
            INSERT INTO wines VALUES
                (1, 'sk-1', 'Musigny', 'Domaine Georges Roumier',
                 'Chambolle-Musigny'),
                (2, 'sk-2', 'Barolo Monfortino Riserva',
                 'Giacomo Conterno', 'Barolo'),
                (3, 'sk-3', 'Not Eligible For Performance', NULL, NULL);
            INSERT INTO wine_analytics VALUES
                (1, 2013, 11, 145, 2016, 2026, 2018, 154.47, 5122.16,
                 4.758, 9, 0.42, 1, 1, '2026-12-22T00:00:00+00:00'),
                (2, 1955, 13, 75, 2012, 2024, 2014, 420.0, 12115.24,
                 4.371, 11, 0.55, 1, 1, '2026-12-22T00:00:00+00:00'),
                -- eligible for volatility only, not performance (e.g. the
                -- first-to-peak span guard rejected it).
                (3, 2010, 4, 10, 2015, 2020, NULL, NULL, NULL, NULL,
                 3, 0.12, 0, 1, '2026-12-22T00:00:00+00:00');
            INSERT INTO country_analytics VALUES
                ('FR', 'France', 1000, 50, 0.18, '2026-12-22T00:00:00+00:00'),
                ('IT', 'Italy', 300, 2, NULL, '2026-12-22T00:00:00+00:00');
        """)
        conn.commit()
        conn.close()
        db.DB_PATH = self.tmp_path
        self.client = TestClient(main.app)

    def tearDown(self):
        os.unlink(self.tmp_path)

    def test_top_performance_ranks_descending_and_excludes_ineligible(self):
        resp = self.client.get(
            "/v1/analytics/wines/top", params={"metric": "performance"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["available"])
        wine_ids = [r["wine_id"] for r in body["results"]]
        self.assertEqual(wine_ids, [1, 2])  # 4.758 > 4.371; wine 3 excluded
        self.assertEqual(body["results"][0]["canonical_name"], "Musigny")
        self.assertIsNotNone(body["results"][0]["performance_cagr"])

    def test_top_volatility_includes_the_performance_ineligible_wine(self):
        resp = self.client.get(
            "/v1/analytics/wines/top", params={"metric": "volatility"})
        body = resp.json()
        wine_ids = {r["wine_id"] for r in body["results"]}
        self.assertIn(3, wine_ids)
        entry3 = next(r for r in body["results"] if r["wine_id"] == 3)
        self.assertIsNone(entry3["performance_cagr"])
        self.assertIsNotNone(entry3["volatility_log_return_stdev"])

    def test_invalid_metric_is_422(self):
        resp = self.client.get(
            "/v1/analytics/wines/top", params={"metric": "nonsense"})
        self.assertEqual(resp.status_code, 422)

    def test_limit_is_respected(self):
        resp = self.client.get(
            "/v1/analytics/wines/top",
            params={"metric": "performance", "limit": 1})
        self.assertEqual(len(resp.json()["results"]), 1)

    def test_countries_sorted_by_record_count_desc(self):
        resp = self.client.get("/v1/analytics/countries")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["available"])
        codes = [r["country_code"] for r in body["results"]]
        self.assertEqual(codes, ["FR", "IT"])

    def test_country_below_min_series_has_null_median(self):
        resp = self.client.get("/v1/analytics/countries")
        it_row = next(
            r for r in resp.json()["results"] if r["country_code"] == "IT")
        self.assertEqual(it_row["eligible_series_count"], 2)
        self.assertIsNone(it_row["median_performance_cagr"])


class TestAnalyticsEndpointsWithoutTables(unittest.TestCase):
    """A DB that hasn't had data/analytics/build_analytics.py run against
    it yet (table literally doesn't exist) -- must degrade to
    available=False, not a 503."""

    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.tmp_path = tmp.name
        conn = sqlite3.connect(self.tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                producer TEXT, region TEXT);
        """)
        conn.commit()
        conn.close()
        db.DB_PATH = self.tmp_path
        self.client = TestClient(main.app)

    def tearDown(self):
        os.unlink(self.tmp_path)

    def test_wines_top_reports_unavailable(self):
        resp = self.client.get("/v1/analytics/wines/top")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["results"], [])

    def test_countries_reports_unavailable(self):
        resp = self.client.get("/v1/analytics/countries")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["results"], [])


if __name__ == "__main__":
    unittest.main()

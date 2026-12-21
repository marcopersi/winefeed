"""Unit + integration tests for GET /v1/stats (db.get_stats and the
route itself) -- precomputed stats_summary row takes priority; a DB
without that table falls back to a live, cached computation."""
import datetime
import os
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient

import db
import main


def _make_conn_without_stats_summary():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE wines (id INTEGER PRIMARY KEY);
        CREATE TABLE lots (
            id INTEGER PRIMARY KEY, lot_date TEXT,
            price_per_bottle_eur REAL, lot_kind TEXT, vintage_status TEXT,
            vintage_final INTEGER, price_kind TEXT, bottle_size_dl REAL,
            sold INTEGER);
    """)
    return conn


def _insert_priceable_lot(conn, lot_id, *, lot_date, price=100.0):
    conn.execute(
        "INSERT INTO lots VALUES (?, ?, ?, 'SINGLE', 'STRUCTURED', 2018,"
        " NULL, 7.5, 1)",
        (lot_id, lot_date, price))


class TestGetStatsLiveFallback(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn_without_stats_summary()
        db._stats_cache["identity"] = None  # pylint: disable=protected-access
        db._stats_cache["value"] = None  # pylint: disable=protected-access
        # _db_identity() stats db.DB_PATH on disk, independently of
        # self.conn (an in-memory fixture) -- give it a real file so the
        # cache test below has a stable, non-None identity to key on.
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.db_path_file = tmp.name
        self.original_db_path = db.DB_PATH
        db.DB_PATH = self.db_path_file

    def tearDown(self):
        self.conn.close()
        db.DB_PATH = self.original_db_path
        os.unlink(self.db_path_file)

    def test_no_table_computes_live(self):
        self.conn.execute("INSERT INTO wines VALUES (1)")
        _insert_priceable_lot(self.conn, 1, lot_date="2020-01-01")
        _insert_priceable_lot(self.conn, 2, lot_date="2022-06-01")
        stats = db.get_stats(self.conn)
        self.assertEqual(stats["wine_count"], 1)
        self.assertEqual(stats["price_record_count"], 2)
        self.assertEqual(stats["earliest_price_date"], "2020-01-01")
        self.assertEqual(stats["latest_price_date"], "2022-06-01")

    def test_non_priceable_lot_is_excluded(self):
        self.conn.execute(
            "INSERT INTO lots VALUES (1, '2020-01-01', 999.0, 'MIXED',"
            " 'STRUCTURED', 2018, NULL, 7.5, 1)")
        stats = db.get_stats(self.conn)
        self.assertEqual(stats["price_record_count"], 0)
        self.assertIsNone(stats["earliest_price_date"])
        self.assertIsNone(stats["latest_price_date"])

    def test_date_before_min_clamp_is_excluded(self):
        # A corrupt/sentinel date far outside any real auction history
        # (data/build_stats.py's MIN_DATE mirrors this).
        _insert_priceable_lot(self.conn, 1, lot_date="0001-01-01")
        _insert_priceable_lot(self.conn, 2, lot_date="2020-01-01")
        stats = db.get_stats(self.conn)
        self.assertEqual(stats["price_record_count"], 1)
        self.assertEqual(stats["earliest_price_date"], "2020-01-01")

    def test_future_date_beyond_today_is_excluded(self):
        far_future = str(datetime.date.today().year + 5)
        _insert_priceable_lot(self.conn, 1, lot_date=f"{far_future}-01-01")
        _insert_priceable_lot(self.conn, 2, lot_date="2020-01-01")
        stats = db.get_stats(self.conn)
        self.assertEqual(stats["price_record_count"], 1)
        self.assertEqual(stats["latest_price_date"], "2020-01-01")

    def test_result_is_cached_per_db_identity(self):
        _insert_priceable_lot(self.conn, 1, lot_date="2020-01-01")
        first = db.get_stats(self.conn)
        # Insert more rows on the SAME connection/file identity -- a
        # cached result must not change until the identity (path/mtime/
        # size) changes, i.e. until a real rebuild happens.
        _insert_priceable_lot(self.conn, 2, lot_date="2021-01-01")
        second = db.get_stats(self.conn)
        self.assertEqual(first, second)


class TestGetStatsPrecomputed(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE stats_summary (
                id INTEGER PRIMARY KEY, wine_count INTEGER,
                price_record_count INTEGER, earliest_price_date TEXT,
                latest_price_date TEXT, computed_at TEXT);
            INSERT INTO stats_summary VALUES
                (1, 317502, 1481173, '1998-01-31', '2026-12-10',
                 '2026-12-20T00:00:00+00:00');
        """)

    def tearDown(self):
        self.conn.close()

    def test_precomputed_row_is_used_verbatim_no_live_query(self):
        stats = db.get_stats(self.conn)
        self.assertEqual(stats, {
            "wine_count": 317502, "price_record_count": 1481173,
            "earliest_price_date": "1998-01-31",
            "latest_price_date": "2026-12-10",
        })


class TestStatsEndpoint(unittest.TestCase):
    """Integration test via TestClient, same fixture-DB convention as
    test_main.py -- confirms the route wires db.get_stats's dict into
    the StatsResponse contract the frontend builds against."""

    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.tmp_path = tmp.name
        conn = sqlite3.connect(self.tmp_path)
        conn.executescript("""
            CREATE TABLE stats_summary (
                id INTEGER PRIMARY KEY, wine_count INTEGER,
                price_record_count INTEGER, earliest_price_date TEXT,
                latest_price_date TEXT, computed_at TEXT);
            INSERT INTO stats_summary VALUES
                (1, 42, 100, '2003-01-15', '2026-12-20',
                 '2026-12-20T00:00:00+00:00');
        """)
        conn.commit()
        conn.close()
        db.DB_PATH = self.tmp_path
        self.client = TestClient(main.app)

    def tearDown(self):
        os.unlink(self.tmp_path)

    def test_returns_the_fixed_contract_shape(self):
        resp = self.client.get("/v1/stats")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {
            "wine_count": 42, "price_record_count": 100,
            "earliest_price_date": "2003-01-15",
            "latest_price_date": "2026-12-20",
        })


if __name__ == "__main__":
    unittest.main()

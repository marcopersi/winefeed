"""build_stats.build -- GET /v1/stats' precompute step. Plain top-level
import (no package), same convention as build_db.py/build_wines.py's own
tests."""
import sqlite3
import unittest

import build_stats


def _make_conn():
    conn = sqlite3.connect(":memory:")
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


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.conn = _make_conn()

    def tearDown(self):
        self.conn.close()

    def test_writes_singleton_row_matching_priceable_lots(self):
        self.conn.execute("INSERT INTO wines VALUES (1)")
        self.conn.execute("INSERT INTO wines VALUES (2)")
        _insert_priceable_lot(self.conn, 1, lot_date="2020-01-01")
        _insert_priceable_lot(self.conn, 2, lot_date="2022-06-01")
        build_stats.build(self.conn, as_of="2026-12-22")

        row = self.conn.execute(
            "SELECT wine_count, price_record_count, earliest_price_date,"
            " latest_price_date FROM stats_summary WHERE id = 1").fetchone()
        self.assertEqual(row, (2, 2, "2020-01-01", "2022-06-01"))

    def test_non_priceable_lots_are_excluded(self):
        self.conn.execute(
            "INSERT INTO lots VALUES (1, '2020-01-01', 999.0, 'MIXED',"
            " 'STRUCTURED', 2018, NULL, 7.5, 1)")
        build_stats.build(self.conn, as_of="2026-12-22")
        row = self.conn.execute(
            "SELECT price_record_count, earliest_price_date"
            " FROM stats_summary WHERE id = 1").fetchone()
        self.assertEqual(row, (0, None))

    def test_date_outside_clamp_window_is_excluded(self):
        _insert_priceable_lot(self.conn, 1, lot_date="0001-01-01")
        _insert_priceable_lot(self.conn, 2, lot_date="2099-01-01")
        _insert_priceable_lot(self.conn, 3, lot_date="2020-01-01")
        build_stats.build(self.conn, as_of="2026-12-22")
        row = self.conn.execute(
            "SELECT price_record_count, earliest_price_date,"
            " latest_price_date FROM stats_summary WHERE id = 1").fetchone()
        self.assertEqual(row, (1, "2020-01-01", "2020-01-01"))

    def test_rerun_is_idempotent_not_additive(self):
        _insert_priceable_lot(self.conn, 1, lot_date="2020-01-01")
        build_stats.build(self.conn, as_of="2026-12-22")
        build_stats.build(self.conn, as_of="2026-12-22")
        count = self.conn.execute(
            "SELECT COUNT(*) FROM stats_summary").fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()

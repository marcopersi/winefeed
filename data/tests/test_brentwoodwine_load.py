"""load_brentwoodwine (build_db.py): the fetcher
(ingest/fetchers/brentwoodwine.py) already produces fully-typed, final
values (bottle_size_dl, vintage, hammer_price, ...), so this loader is a
thin, mostly-passthrough mapping -- these tests cover that nothing gets
silently dropped or defaulted wrong on the way into the ``lots`` table,
not the fetcher's own parsing logic (covered by
ingest/tests/test_brentwoodwine.py).

Uses a real in-memory DB (build_db.SCHEMA) + a real ``Builder``, with
``_json_files``/``load_json`` monkeypatched to hand back fixture JSON
without touching the real archive.
"""
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import build_db  # noqa: E402

_AUCTION = {"id": "4-NUTUHF", "name": "Weekly Wine Auction (BWG ~ Napa)",
           "date": "2026-11-27", "currency": "USD", "location": None}
_LOT = {
    "lot_no": "1", "source_lot_key": "brentwoodwine:4-NUU5DI",
    "wine": "00 Wines Pinot Noir VGR 2021 1.5L", "producer": "00 Wines",
    "vintage": 2021, "region": "Oregon", "quantity": 1,
    "bottle_size_dl": 15.0, "estimate_low": 100.0, "estimate_high": 120.0,
    "hammer_price": 110.0, "realised_price": 110.0, "total_price": 110.0,
    "price_basis": "HAMMER", "currency": "USD", "sold": True,
    "mixed_lot": False, "description": "Varietal: Pinot Noir",
    "source_url": "https://auctions.brentwoodwine.com/lots/view/4-NUU5DI/x",
}


def _load(auction, lots):
    conn = sqlite3.connect(":memory:")
    conn.executescript(build_db.SCHEMA)
    b = build_db.Builder(conn)
    data = {"auction": auction, "lots": lots}
    with mock.patch.object(build_db, "_json_files",
                           return_value=["fake/BrentwoodWine/4-NUTUHF.json"]), \
        mock.patch.object(build_db, "load_json", return_value=data):
        build_db.load_brentwoodwine(b, limit=None)
    return conn


class LoadBrentwoodwineTest(unittest.TestCase):
    def test_sold_lot_round_trips_every_field(self):
        conn = _load(_AUCTION, [_LOT])
        row = conn.execute(
            "SELECT wine, producer, vintage, region, quantity,"
            " bottle_size_dl, estimate_low, estimate_high, hammer_price,"
            " realised_price, total_price, price_basis, currency, sold,"
            " mixed_lot, description, source_url, source_lot_key, lot_no"
            " FROM lots").fetchone()
        self.assertEqual(row, (
            "00 Wines Pinot Noir VGR 2021 1.5L", "00 Wines", 2021, "Oregon",
            1, 15.0, 100.0, 120.0, 110.0, 110.0, 110.0, "HAMMER", "USD", 1,
            # Same convention as load_ackerwines (also a straight
            # passthrough of the fetcher's own bool()): a non-mixed lot
            # stores as 0, not NULL.
            0, "Varietal: Pinot Noir",
            "https://auctions.brentwoodwine.com/lots/view/4-NUU5DI/x",
            "brentwoodwine:4-NUU5DI", "1"))

    def test_auction_currency_and_location_round_trip(self):
        conn = _load(_AUCTION, [_LOT])
        row = conn.execute(
            "SELECT title, auction_date, currency, price_basis, location"
            " FROM auctions").fetchone()
        self.assertEqual(row, ("Weekly Wine Auction (BWG ~ Napa)",
                               "2026-11-27", "USD", "HAMMER", None))

    def test_unsold_lot_has_no_price_and_unknown_basis(self):
        lot = dict(_LOT, sold=False, hammer_price=None, realised_price=None,
                  total_price=None, price_basis="UNKNOWN")
        conn = _load(_AUCTION, [lot])
        row = conn.execute(
            "SELECT hammer_price, price_basis, sold FROM lots").fetchone()
        self.assertEqual(row, (None, "UNKNOWN", 0))

    def test_mixed_lot_true_passes_through(self):
        lot = dict(_LOT, mixed_lot=True)
        conn = _load(_AUCTION, [lot])
        row = conn.execute("SELECT mixed_lot FROM lots").fetchone()
        self.assertEqual(row[0], 1)

    def test_named_format_falls_back_to_parse_dl(self):
        """Senior-review finding: a named format the fetcher's own
        ``_dimensions_dl`` can't parse (e.g. "Magnum") used to be
        silently lost (bottle_size_dl=None) instead of falling back to
        parse_dl()'s keyword handling, same second-chance pattern
        load_ackerwines already uses for its own bottle_size_raw."""
        lot = dict(_LOT, bottle_size_dl=None, bottle_size_raw="Magnum")
        conn = _load(_AUCTION, [lot])
        row = conn.execute("SELECT bottle_size_dl FROM lots").fetchone()
        self.assertEqual(row[0], 15.0)


if __name__ == "__main__":
    unittest.main()

"""run_dobiaschofsky_capture.py's pure helpers: merging a still-open
auction's catalog snapshot across runs, the missed-auction gap check, and
joining a finalized catalog against its own Ergebnisliste prices.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from run_dobiaschofsky_capture import (  # noqa: E402
    _finalize, _merge_catalog, _warn_on_skipped_auctions)

LOT_1001 = {"name": "CHATEAU TEST", "vintage": "1997",
           "estimate_chf": 250.0, "description": "Pessac, 1997."}
LOT_9999 = {"name": "NEVER SOLD", "vintage": None,
           "estimate_chf": 10.0, "description": None}


class MergeCatalogTest(unittest.TestCase):
    def test_union_of_both_snapshots(self):
        merged = _merge_catalog({"1001": LOT_1001}, {"1002": LOT_9999})
        self.assertEqual(sorted(merged), ["1001", "1002"])

    def test_fresh_entry_overwrites_an_existing_one_with_the_same_key(self):
        updated = dict(LOT_1001, estimate_chf=300.0)
        merged = _merge_catalog({"1001": LOT_1001}, {"1001": updated})
        self.assertEqual(merged["1001"]["estimate_chf"], 300.0)

    def test_a_smaller_fresh_snapshot_does_not_drop_already_captured_lots(
            self):
        """A still-open auction's catalog only ever gains lots over time
        in practice -- but trusting that blindly (replacing rather than
        merging) would silently lose already-captured names the moment
        it's ever violated (a transient partial page)."""
        merged = _merge_catalog(
            {"1001": LOT_1001, "1002": LOT_9999}, {"1001": LOT_1001})
        self.assertEqual(sorted(merged), ["1001", "1002"])


class WarnOnSkippedAuctionsTest(unittest.TestCase):
    def test_first_ever_run_seeds_without_warning(self):
        entry = {}
        _warn_on_skipped_auctions(entry, "142")
        self.assertEqual(entry["_highest_tracked_auction"], 142)

    def test_consecutive_auction_raises_no_warning(self):
        entry = {"_highest_tracked_auction": 141}
        _warn_on_skipped_auctions(entry, "142")
        self.assertEqual(entry["_highest_tracked_auction"], 142)

    def test_a_gap_advances_the_highwater_mark_regardless(self):
        """Confirmed real risk this guards: an entire auction that went
        live and closed between two runs is unrecoverable (its catalog
        is gone once the next one replaces it) -- the warning alone
        can't fix that, but the high-water mark must still advance so
        the SAME gap isn't reported again every run forever."""
        entry = {"_highest_tracked_auction": 139}
        _warn_on_skipped_auctions(entry, "142")
        self.assertEqual(entry["_highest_tracked_auction"], 142)

    def test_the_tracked_number_never_moves_backward(self):
        entry = {"_highest_tracked_auction": 150}
        _warn_on_skipped_auctions(entry, "142")
        self.assertEqual(entry["_highest_tracked_auction"], 150)


class FinalizeTest(unittest.TestCase):
    def test_joins_catalog_and_prices_by_lot_number(self):
        parsed = _finalize("141", {"1001": LOT_1001}, {"1001": 700.0})
        self.assertEqual(parsed["auction"]["id"], "A141")
        self.assertEqual(len(parsed["lots"]), 1)
        lot = parsed["lots"][0]
        self.assertEqual(lot["lot_nr"], "1001")
        self.assertEqual(lot["name"], "CHATEAU TEST")
        self.assertEqual(lot["hammer_chf"], 700.0)

    def test_a_catalog_lot_never_sold_is_dropped_not_archived_as_unsold(
            self):
        parsed = _finalize("141", {"1001": LOT_1001, "9999": LOT_9999},
                           {"1001": 700.0})
        self.assertEqual([lot["lot_nr"] for lot in parsed["lots"]], ["1001"])

    def test_returns_none_when_nothing_in_the_catalog_matches_a_price(self):
        """A lot-number join bug (e.g. joining on the wrong id) would
        otherwise silently finalize as "zero wine lots sold", archiving
        an empty result indistinguishable from a real, if implausible,
        all-unsold auction."""
        parsed = _finalize("141", {"1001": LOT_1001}, {"9999": 700.0})
        self.assertIsNone(parsed)


if __name__ == "__main__":
    unittest.main()

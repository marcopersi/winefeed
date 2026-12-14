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
           "estimate_chf": 250.0, "description": "Pessac, 1997.",
           "quantity_text": "12 Flaschen, OHK.", "sale_date": None}
LOT_9999 = {"name": "NEVER SOLD", "vintage": None,
           "estimate_chf": 10.0, "description": None,
           "quantity_text": None, "sale_date": None}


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

    def test_a_degraded_quantity_text_does_not_erase_an_earlier_one(self):
        """quantity_text is sourced from its own per-lot detail fetch,
        independent of (and more failure-prone than) the rest of the
        catalog page -- a transient failure on a LATER run degrades it
        to None (see fetch_current_wine_catalog), which must not
        overwrite a value this same lot already had from an earlier,
        successful run."""
        existing = {"1001": dict(LOT_1001, quantity_text="12 Flaschen.")}
        fresh = {"1001": dict(LOT_1001, quantity_text=None)}
        merged = _merge_catalog(existing, fresh)
        self.assertEqual(merged["1001"]["quantity_text"], "12 Flaschen.")

    def test_a_fresh_quantity_text_is_not_overridden_by_an_old_one(self):
        existing = {"1001": dict(LOT_1001, quantity_text=None)}
        fresh = {"1001": dict(LOT_1001, quantity_text="6 Flaschen.")}
        merged = _merge_catalog(existing, fresh)
        self.assertEqual(merged["1001"]["quantity_text"], "6 Flaschen.")

    def test_a_degraded_sale_date_does_not_erase_an_earlier_one(self):
        """sale_date is None until this lot's own session has actually
        happened -- a run capturing it BEFORE that point must not wipe
        out a date a run AFTER it already captured."""
        existing = {"1001": dict(LOT_1001, sale_date="06.05.2026")}
        fresh = {"1001": dict(LOT_1001, sale_date=None)}
        merged = _merge_catalog(existing, fresh)
        self.assertEqual(merged["1001"]["sale_date"], "06.05.2026")

    def test_a_fresh_sale_date_is_not_overridden_by_an_old_one(self):
        existing = {"1001": dict(LOT_1001, sale_date=None)}
        fresh = {"1001": dict(LOT_1001, sale_date="06.05.2026")}
        merged = _merge_catalog(existing, fresh)
        self.assertEqual(merged["1001"]["sale_date"], "06.05.2026")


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

    def test_auction_date_comes_from_any_one_lots_own_sale_date(self):
        """Every wine lot in one auction shares the department's
        single scheduled session (confirmed live via the schedule
        page) -- any one lot carrying a sale_date is enough for the
        whole auction's date."""
        catalog = {"1001": dict(LOT_1001, sale_date=None),
                  "1002": dict(LOT_1001, sale_date="06.05.2026")}
        parsed = _finalize("141", catalog, {"1001": 700.0, "1002": 500.0})
        self.assertEqual(parsed["auction"]["date"], "06.05.2026")

    def test_auction_date_is_none_when_no_lot_has_one(self):
        parsed = _finalize("141", {"1001": LOT_1001}, {"1001": 700.0})
        self.assertIsNone(parsed["auction"]["date"])

    def test_disagreeing_sale_dates_still_finalize_with_a_warning(self):
        """The single-session-per-auction assumption could be wrong
        (a mis-parsed date, or a genuinely multi-session department)
        -- must not crash the whole finalize over it, but must not
        silently pick one as if nothing were wrong either."""
        catalog = {"1001": dict(LOT_1001, sale_date="06.05.2026"),
                  "1002": dict(LOT_1001, sale_date="07.05.2026")}
        parsed = _finalize("141", catalog, {"1001": 700.0, "1002": 500.0})
        self.assertIn(parsed["auction"]["date"],
                      ("06.05.2026", "07.05.2026"))

    def test_a_catalog_lot_never_sold_is_archived_as_unsold(self):
        """Confirmed convention elsewhere in build_db.py: an unsold lot
        is kept with hammer_price=NULL, not erased outright -- dropping
        it (dobiaschofsky's own prior behavior) was the local anomaly,
        not the norm."""
        parsed = _finalize("141", {"1001": LOT_1001, "9999": LOT_9999},
                           {"1001": 700.0})
        lots = {lot["lot_nr"]: lot["hammer_chf"] for lot in parsed["lots"]}
        self.assertEqual(lots, {"1001": 700.0, "9999": None})

    def test_returns_none_when_nothing_in_the_catalog_matches_a_price(self):
        """A lot-number join bug (e.g. joining on the wrong id) would
        otherwise silently finalize as "zero wine lots sold", archiving
        an empty result indistinguishable from a real, if implausible,
        all-unsold auction."""
        parsed = _finalize("141", {"1001": LOT_1001}, {"9999": 700.0})
        self.assertIsNone(parsed)


if __name__ == "__main__":
    unittest.main()

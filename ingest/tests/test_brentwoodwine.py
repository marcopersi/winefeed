import datetime
import json
import unittest
from unittest.mock import patch

from ingest.fetchers.brentwoodwine import (
    BrentwoodwineFetcher, NV_SENTINEL, _desc_fields, _dimensions_dl,
    _extract_viewvars, _map_lot, _vintage)
from ingest.models import AuctionRef


def _page(obj):
    return f"<script>viewVars = {json.dumps(obj)}</script>"


class ExtractViewvarsTest(unittest.TestCase):
    def test_parses_balanced_json_regardless_of_trailing_html(self):
        html = _page({"a": 1, "b": {"c": [1, 2, 3]}}) + "<div>junk</div>"
        self.assertEqual(_extract_viewvars(html), {"a": 1, "b": {"c": [1, 2, 3]}})

    def test_missing_marker_returns_none(self):
        self.assertIsNone(_extract_viewvars("<html>no bootstrap data</html>"))

    def test_malformed_json_returns_none_rather_than_raising(self):
        html = "<script>viewVars = {not valid json</script>"
        self.assertIsNone(_extract_viewvars(html))


class DescFieldsTest(unittest.TestCase):
    def test_extracts_labeled_pairs(self):
        desc = ("<b>Lot contains</b>: 1 x 750ml <br/><b>Vintage</b>: 2021 "
               "<br/><b>Region</b>: Oregon <br/>")
        self.assertEqual(_desc_fields(desc), {
            "Lot contains": "1 x 750ml", "Vintage": "2021",
            "Region": "Oregon",
        })

    def test_empty_or_none_returns_empty_dict(self):
        self.assertEqual(_desc_fields(None), {})
        self.assertEqual(_desc_fields(""), {})


class VintageTest(unittest.TestCase):
    def test_plain_vintage_field(self):
        self.assertEqual(_vintage({"Vintage": "2021"}), 2021)

    def test_nv_sentinel_maps_to_none(self):
        """Confirmed real (2026-11-28): the platform itself uses 1001 as
        its own NV/non-vintage sentinel for e.g. "Alvear Amontillado
        Secular NV 375ml" -- must not be archived as a literal year 1001."""
        self.assertEqual(NV_SENTINEL, 1001)
        self.assertIsNone(_vintage({"Vintage": "1001"}))

    def test_title_embedded_number_is_not_mistaken_for_vintage(self):
        """Confirmed real: "Alvear Pedro Ximenez Solera 1927 NV 375ml" has
        "1927" baked into its free-text title (the solera's founding
        year), but the platform's own structured Vintage field correctly
        reads 1001 (NV) for this lot -- vintage is read from that
        structured field only, never regex'd out of the title, so this
        must resolve to None, not 1927."""
        self.assertIsNone(_vintage({"Vintage": "1001"}))

    def test_distilled_year_fallback_for_spirits_with_no_vintage_label(self):
        """Whisky/spirits lots carry no "Vintage" label at all -- the
        closest analogue, "Distilled year", is used instead, including
        when it's free text like "Spring 1974"."""
        self.assertEqual(_vintage({"Distilled year": "Spring 1974"}), 1974)
        self.assertEqual(_vintage({"Distilled year": "1998"}), 1998)

    def test_no_vintage_or_distilled_year_is_none(self):
        self.assertIsNone(_vintage({"Country": "Scotland"}))
        self.assertIsNone(_vintage({}))


class DimensionsDlTest(unittest.TestCase):
    def test_milliliters(self):
        self.assertEqual(_dimensions_dl("750ml"), 7.5)
        self.assertEqual(_dimensions_dl("375ml"), 3.75)
        self.assertEqual(_dimensions_dl("700ml"), 7.0)

    def test_liters(self):
        self.assertEqual(_dimensions_dl("1.5L"), 15.0)
        self.assertEqual(_dimensions_dl("5L"), 50.0)

    def test_centiliters_not_mistaken_for_liters(self):
        """Senior-review regression: a single "c?l" pattern used to match
        both "L" and "cl" but applied the liters (x10) conversion to
        both, archiving a standard "75cl" (750ml) bottle as 750.0 dl
        instead of 7.5 -- a 100x error."""
        self.assertEqual(_dimensions_dl("75cl"), 7.5)
        self.assertEqual(_dimensions_dl("37.5cl"), 3.75)

    def test_fraction_of_quart_us_customs_label(self):
        """Confirmed real: imported-spirits bottles are sometimes labeled
        by the US customs fraction-of-a-quart convention instead of a
        metric size, e.g. "23/32 quart" for a ~700ml import."""
        dl = _dimensions_dl("23/32 quart")
        self.assertAlmostEqual(dl, 6.7994, places=2)

    def test_bare_quart_count(self):
        """Confirmed real: some lots give a plain quart count with no
        fraction at all, e.g. "1 quart"."""
        dl = _dimensions_dl("1 quart")
        self.assertAlmostEqual(dl, 9.46353, places=3)

    def test_pint_and_ounce_labels(self):
        """Confirmed real (2026-11-28, a "January Spirits Auction"
        sample): pint and ounce are also used, including a mixed-number
        ounce count."""
        self.assertAlmostEqual(_dimensions_dl("1 pint"), 4.73176, places=3)
        self.assertAlmostEqual(_dimensions_dl("23 oz"), 6.8019, places=3)
        self.assertAlmostEqual(_dimensions_dl("26 2/3 oz"), 7.8863, places=3)

    def test_unparseable_returns_none_not_guessed(self):
        self.assertIsNone(_dimensions_dl("a lovely bottle"))
        self.assertIsNone(_dimensions_dl(None))
        self.assertIsNone(_dimensions_dl(""))


_BASE_LOT = {
    "row_id": "4-ABC123",
    "lot_number": 1,
    "title": "00 Wines Pinot Noir VGR 2021 1.5L",
    "artist": "00 Wines",
    "status": "sold",
    "sold_price": "110.00",
    "estimate_low": "100.00",
    "estimate_high": "120.00",
    "currency_code": "USD",
    "quantity": 1,
    "dimensions": "1.5L",
    "is_mixed_lot": False,
    "truncated_description": (
        "<b>Lot contains</b>: 1 x 1.5L <br/><b>Vintage</b>: 2021 "
        "<br/><b>Region</b>: Oregon <br/><b>Varietal</b>: Pinot Noir <br/>"),
    "_detail_url": "/lots/view/4-ABC123/x",
}


class MapLotTest(unittest.TestCase):
    def test_sold_lot_maps_all_fields(self):
        row = _map_lot(_BASE_LOT)
        self.assertEqual(row["lot_no"], "1")
        self.assertEqual(row["source_lot_key"], "brentwoodwine:4-ABC123")
        self.assertEqual(row["wine"], "00 Wines Pinot Noir VGR 2021 1.5L")
        self.assertEqual(row["producer"], "00 Wines")
        self.assertEqual(row["vintage"], 2021)
        self.assertEqual(row["region"], "Oregon")
        self.assertEqual(row["bottle_size_dl"], 15.0)
        self.assertEqual(row["bottle_size_raw"], "1.5L")
        self.assertEqual(row["hammer_price"], 110.0)
        self.assertEqual(row["realised_price"], 110.0)
        self.assertEqual(row["total_price"], 110.0)
        self.assertEqual(row["price_basis"], "HAMMER")
        self.assertEqual(row["currency"], "USD")
        self.assertTrue(row["sold"])
        self.assertFalse(row["mixed_lot"])
        self.assertIn("Varietal: Pinot Noir", row["description"])
        self.assertEqual(row["source_url"],
                        "https://auctions.brentwoodwine.com/lots/view/"
                        "4-ABC123/x")

    def test_unsold_lot_has_no_price(self):
        lot = dict(_BASE_LOT, status="expired", sold_price=None)
        row = _map_lot(lot)
        self.assertFalse(row["sold"])
        self.assertIsNone(row["hammer_price"])
        self.assertEqual(row["price_basis"], "UNKNOWN")
        # Estimates still come through for an unsold lot.
        self.assertEqual(row["estimate_low"], 100.0)

    def test_sold_status_with_unparseable_price_falls_back_to_unsold(self):
        lot = dict(_BASE_LOT, sold_price="n/a")
        row = _map_lot(lot)
        self.assertFalse(row["sold"])
        self.assertIsNone(row["hammer_price"])

    def test_title_embedded_number_never_leaks_into_vintage(self):
        """Regression for the collision class of bug fixed for Koppe: a
        bare integer baked into the free-text title (here a solera
        founding year) must never be picked up as the vintage -- only the
        structured Vintage field (or its NV sentinel) is read."""
        lot = dict(
            _BASE_LOT,
            title="Alvear Pedro Ximenez Solera 1927 NV 375ml",
            dimensions="375ml",
            truncated_description=(
                "<b>Lot contains</b>: 1 x 375ml <br/><b>Vintage</b>: 1001 "
                "<br/><b>Country</b>: Spain <br/>"))
        row = _map_lot(lot)
        self.assertIsNone(row["vintage"])
        self.assertEqual(row["bottle_size_dl"], 3.75)


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.requested = []

    def get(self, url, timeout=30):  # pylint: disable=unused-argument
        self.requested.append(url)
        return FakeResponse(self.pages.get(url, _page({})))


class AlwaysFailsSession:
    """Every GET comes back with a non-200 status."""

    def __init__(self):
        self.calls = 0

    def get(self, url, timeout=30):  # pylint: disable=unused-argument
        self.calls += 1
        return FakeResponse("", status_code=503)


class RaisesThenSucceedsSession:
    """Fails (by raising) the first ``n_failures`` calls, then delegates
    to a real FakeSession -- simulates a transient network error rather
    than an HTTP error status."""

    def __init__(self, n_failures, real_session):
        self.n_failures = n_failures
        self.real_session = real_session
        self.calls = 0

    def get(self, url, timeout=30):
        self.calls += 1
        if self.calls <= self.n_failures:
            raise ConnectionError("simulated transient failure")
        return self.real_session.get(url, timeout=timeout)


def _auction_summary(row_id, title, time_start):
    return {
        "row_id": row_id, "title": title, "time_start": time_start,
        "_detail_url": f"/auctions/{row_id}/slug",
    }


class DiscoverTest(unittest.TestCase):
    def test_paginates_until_an_empty_page(self):
        base = "https://auctions.brentwoodwine.com/auctions/past?page="
        pages = {
            base + "1": _page({"auctions": {"result_page": [
                _auction_summary("4-A", "A", "2026-11-20T00:00:00Z"),
            ]}}),
            base + "2": _page({"auctions": {"result_page": [
                _auction_summary("4-B", "B", "2026-11-10T00:00:00Z"),
            ]}}),
            base + "3": _page({"auctions": {"result_page": []}}),
        }
        f = BrentwoodwineFetcher(cutoff_days=None)
        refs = f.discover(FakeSession(pages))
        self.assertEqual([r.auction_id for r in refs], ["4-A", "4-B"])
        self.assertEqual(
            refs[0].url,
            "https://auctions.brentwoodwine.com/auctions/4-A/slug")

    def test_stops_once_a_whole_page_is_older_than_cutoff(self):
        base = "https://auctions.brentwoodwine.com/auctions/past?page="
        now = datetime.datetime.now(datetime.timezone.utc)
        recent = (now - datetime.timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        old = (now - datetime.timedelta(days=200)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        pages = {
            base + "1": _page({"auctions": {"result_page": [
                _auction_summary("4-A", "A", recent),
            ]}}),
            base + "2": _page({"auctions": {"result_page": [
                _auction_summary("4-B", "B", old),
            ]}}),
            # Would reveal a 3rd auction if pagination wrongly continued.
            base + "3": _page({"auctions": {"result_page": [
                _auction_summary("4-C", "C", old),
            ]}}),
        }
        f = BrentwoodwineFetcher(cutoff_days=60)
        session = FakeSession(pages)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["4-A", "4-B"])
        self.assertNotIn(base + "3", session.requested)


def _auction_lot(row_id, lot_number):
    return dict(_BASE_LOT, row_id=row_id, lot_number=lot_number)


class FetchTest(unittest.TestCase):
    def test_paginates_lots_until_an_empty_page_and_dedupes_by_row_id(self):
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        auction = {"row_id": "4-X", "title": "X", "currency_code": "USD",
                  "effective_end_time": "2020-01-01T00:00:00Z",
                  "location_name": None}
        pages = {
            url: _page({"auction": auction, "lots": {"result_page": [
                _auction_lot("4-L1", 1), _auction_lot("4-L2", 2),
            ]}}),
            url + "?page=2": _page({"auction": auction, "lots": {
                "result_page": [_auction_lot("4-L3", 3)]}}),
            url + "?page=3": _page({"auction": auction,
                                   "lots": {"result_page": []}}),
        }
        f = BrentwoodwineFetcher()
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        result = f.fetch(FakeSession(pages), ref)
        self.assertEqual([l["source_lot_key"] for l in result.data["lots"]],
                         ["brentwoodwine:4-L1", "brentwoodwine:4-L2",
                          "brentwoodwine:4-L3"])
        self.assertEqual(result.data["auction"]["id"], "4-X")
        self.assertEqual(result.data["auction"]["date"], "2020-01-01")

    def test_raises_when_auction_not_closed_yet(self):
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        future = (datetime.datetime.now(datetime.timezone.utc)
                 + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        auction = {"row_id": "4-X", "title": "X",
                  "effective_end_time": future}
        pages = {
            url: _page({"auction": auction, "lots": {"result_page": [
                _auction_lot("4-L1", 1)]}}),
            url + "?page=2": _page({"auction": auction,
                                    "lots": {"result_page": []}}),
        }
        f = BrentwoodwineFetcher()
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        with self.assertRaises(RuntimeError):
            f.fetch(FakeSession(pages), ref)

    def test_raises_rather_than_archiving_when_end_time_unparseable(self):
        """Senior-review regression: a missing/unparseable
        effective_end_time used to silently bypass the not-closed-yet
        guard entirely (fail open) instead of raising (fail safe), same
        class of bug ackerwines.py's own endDate gate guards against."""
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        auction = {"row_id": "4-X", "title": "X",
                  "effective_end_time": None}
        pages = {
            url: _page({"auction": auction, "lots": {"result_page": [
                _auction_lot("4-L1", 1)]}}),
            url + "?page=2": _page({"auction": auction,
                                    "lots": {"result_page": []}}),
        }
        f = BrentwoodwineFetcher()
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        with self.assertRaises(RuntimeError):
            f.fetch(FakeSession(pages), ref)

    def test_lots_missing_row_id_on_every_page_do_not_truncate_pagination(self):
        """Senior-review regression: pagination used to stop as soon as a
        page produced no "new" row_ids -- if row_id were ever missing on
        more than one page, every lot on it looked like a duplicate of
        the first page and was silently dropped. total_num_results is
        now the primary completion signal instead."""
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        auction = {"row_id": "4-X", "title": "X",
                  "effective_end_time": "2020-01-01T00:00:00Z"}
        no_id_lot = dict(_BASE_LOT, row_id=None)
        pages = {
            url: _page({"auction": auction, "lots": {
                "result_page": [dict(no_id_lot, lot_number=1)],
                "query_info": {"total_num_results": 2}}}),
            url + "?page=2": _page({"auction": auction, "lots": {
                "result_page": [dict(no_id_lot, lot_number=2)],
                "query_info": {"total_num_results": 2}}}),
        }
        f = BrentwoodwineFetcher()
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        result = f.fetch(FakeSession(pages), ref)
        self.assertEqual(len(result.data["lots"]), 2)

    @patch("ingest.fetchers.brentwoodwine.time.sleep")
    def test_raises_when_a_page_is_persistently_unreadable(
            self, _mock_sleep):
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        f = BrentwoodwineFetcher()
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)
        self.assertEqual(session.calls, 3)

    @patch("ingest.fetchers.brentwoodwine.time.sleep")
    def test_fetch_recovers_from_a_transient_failure(self, _mock_sleep):
        url = "https://auctions.brentwoodwine.com/auctions/4-X/slug"
        auction = {"row_id": "4-X", "title": "X", "currency_code": "USD",
                  "effective_end_time": "2020-01-01T00:00:00Z",
                  "location_name": None}
        real = FakeSession({
            url: _page({"auction": auction, "lots": {"result_page": [
                _auction_lot("4-L1", 1)]}}),
            url + "?page=2": _page({"auction": auction,
                                    "lots": {"result_page": []}}),
        })
        session = RaisesThenSucceedsSession(n_failures=1, real_session=real)
        f = BrentwoodwineFetcher()
        ref = AuctionRef(provider="brentwoodwine", auction_id="4-X", url=url)
        result = f.fetch(session, ref)
        self.assertEqual(len(result.data["lots"]), 1)


class DiscoverRetryTest(unittest.TestCase):
    @patch("ingest.fetchers.brentwoodwine.time.sleep")
    def test_raises_when_a_page_is_persistently_unreadable(
            self, _mock_sleep):
        f = BrentwoodwineFetcher(cutoff_days=None)
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.discover(session)
        self.assertEqual(session.calls, 3)

    @patch("ingest.fetchers.brentwoodwine.time.sleep")
    def test_discover_recovers_from_a_transient_failure(self, _mock_sleep):
        base = "https://auctions.brentwoodwine.com/auctions/past?page="
        real = FakeSession({
            base + "1": _page({"auctions": {"result_page": [
                _auction_summary("4-A", "A", "2026-11-20T00:00:00Z"),
            ]}}),
            base + "2": _page({"auctions": {"result_page": []}}),
        })
        session = RaisesThenSucceedsSession(n_failures=1, real_session=real)
        f = BrentwoodwineFetcher(cutoff_days=None)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["4-A"])


if __name__ == "__main__":
    unittest.main()

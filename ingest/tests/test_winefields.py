import datetime
import unittest
from unittest.mock import patch

from ingest.fetchers.winefields import WinefieldsFetcher

PAST_PAGE_1 = (
    'viewVars = {"auctions":{"result_page":['
    '{"row_id":"1-AO56VE","title":"WF83 Finest & Rarest Wines",'
    '"time_start":"2026-09-22T16:00:00Z",'
    '"_detail_url":"/auctions/1-AO56VE/wf83-finest-rarest-wines"}],'
    '"query_info":{"total_num_results":1,"next_page":null}}}')

PAST_PAGE_EMPTY = 'viewVars = {"auctions":{"result_page":[],'\
    '"query_info":{"total_num_results":1,"next_page":null}}}'

# Review finding, confirmed real on the live site (2026-12-04): a detail
# page embeds MORE than one "title"/"time_start"-looking pair -- here a
# distractor ("related auctions" style block) appears in the raw JSON
# BEFORE the real ``auction`` object, so a naive first-match regex grabs
# the wrong auction's title/date entirely (not merely a missing value).
# This fixture reproduces that shape to pin the fix: the real "auction"
# key must be read specifically, not a first regex match anywhere on
# the page.
DETAIL_PAGE = (
    'viewVars = {"someOtherWidget":{"relatedAuctions":[{'
    '"title":"WF84 - Fine & Rare Wines - Part I",'
    '"time_start":"2026-11-24T16:55:00Z"}]},'
    '"auction":{"row_id":"1-AO56VE","title":"WF83 Finest & Rarest Wines",'
    '"time_start":"2026-09-22T16:00:00Z",'
    '"effective_end_time":"2026-09-22T19:00:00Z",'
    '"location_name":"Winefield\'s Amsterdam","currency_code":"EUR",'
    '"default_buyers_premium":null},'
    '"lots":{"result_page":[{"lot_number":1,"title":"Marsannay Rouge",'
    '"status":"sold","sold_price":"200.00","currency_code":"EUR",'
    '"quantity":6,"estimate_low":"160.00","estimate_high":"220.00",'
    '"is_mixed_lot":false,"condition":"Excellent"}],'
    '"query_info":{"total_num_results":1}}}')


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.content = b""

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, pages):
        self._pages = pages
        self.requested = []

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.requested.append(url)
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("")


class AlwaysRaisingSession:
    """Every call raises a transport-level exception (DNS/timeout/...),
    never returns a response at all."""

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        raise TimeoutError("connect timed out")


class RaisesThenSucceedsSession:
    """First call raises, the rest are served from the real FakeSession --
    confirms a transient blip is retried and recovered from, not just
    turned into a (still-fatal) RuntimeError."""

    def __init__(self, real_session, n_failures=1):
        self._real = real_session
        self._n_failures = n_failures
        self.calls = 0

    def get(self, url, timeout=None):
        self.calls += 1
        if self.calls <= self._n_failures:
            raise TimeoutError("connect timed out")
        return self._real.get(url, timeout=timeout)


class TestWinefields(unittest.TestCase):
    @patch("ingest.fetchers.winefields.time.sleep")
    def test_discover_raises_rather_than_escaping_as_a_raw_exception(
            self, _mock_sleep):
        # Review finding: every session.get() here was bare -- no retry,
        # no status check, and (unlike every other fetcher in this
        # registry) a raw transport exception would escape uncaught past
        # the one exception type orchestrate.py's per-ref loop guards
        # against (RuntimeError), aborting the WHOLE provider run on a
        # single transient blip instead of degrading to a clean,
        # retriable failure.
        f = WinefieldsFetcher()
        with self.assertRaises(RuntimeError):
            f.discover(AlwaysRaisingSession())

    @patch("ingest.fetchers.winefields.time.sleep")
    def test_discover_recovers_from_a_transient_transport_failure(
            self, _mock_sleep):
        f = WinefieldsFetcher()
        recent = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        real = FakeSession({
            "auctions/past?page=2": PAST_PAGE_EMPTY,
            "auctions/past": PAST_PAGE_1.replace(
                "2026-09-22T16:00:00Z", recent),
        })
        session = RaisesThenSucceedsSession(real, n_failures=1)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["1-AO56VE"])

    @patch("ingest.fetchers.winefields.time.sleep")
    def test_fetch_raises_rather_than_escaping_as_a_raw_exception(
            self, _mock_sleep):
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-AO56VE",
            url="https://auctions.winefields.com/auctions/1-AO56VE/wf77")
        with self.assertRaises(RuntimeError):
            f.fetch(AlwaysRaisingSession(), ref)

    @patch("ingest.fetchers.winefields.time.sleep")
    def test_fetch_raises_with_the_transport_exception_preserved(
            self, _mock_sleep):
        # Review finding (idealwine.py's own #179 precedent): discarding
        # the transport exception on every exhausted attempt left all
        # such failures indistinguishable in the logs ("last status:
        # None") -- a timeout, a DNS failure and a TLS error all looked
        # the same. The final exception's message must survive into the
        # raised error, and as its __cause__.
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-AO56VE",
            url="https://auctions.winefields.com/auctions/1-AO56VE/wf77")
        with self.assertRaises(RuntimeError) as ctx:
            f.fetch(AlwaysRaisingSession(), ref)
        self.assertIn("connect timed out", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, TimeoutError)

    def test_discover_paginates_past_until_empty(self):
        # Review finding, confirmed real and fixed (2026-12-12): discover()
        # used to only follow whatever WordPress "auction-highlight" posts
        # happened to be live, and so could never see a real, closed
        # auction (confirmed live: WF84 Part I, 983 lots) that simply
        # wasn't ever promoted that way. It now paginates /auctions/past
        # directly, same mechanism (and same bug-fix precedent) as
        # brentwoodwine.py's own discover().
        f = WinefieldsFetcher()
        recent = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        session = FakeSession({
            "auctions/past?page=2": PAST_PAGE_EMPTY,
            "auctions/past": PAST_PAGE_1.replace(
                "2026-09-22T16:00:00Z", recent),
        })
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["1-AO56VE"])
        self.assertEqual(
            refs[0].url,
            "https://auctions.winefields.com/auctions/1-AO56VE/"
            "wf83-finest-rarest-wines")

    def test_discover_stops_once_a_whole_page_is_older_than_cutoff(self):
        # Same cutoff-gating as brentwoodwine.py's own discover(), and the
        # same regression shape: page 3 would reveal a 3rd auction if
        # pagination wrongly continued past a page that's entirely older
        # than the cutoff.
        now = datetime.datetime.now(datetime.timezone.utc)
        recent = (now - datetime.timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        old = (now - datetime.timedelta(days=200)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        page_3_url = "https://auctions.winefields.com/auctions/past?page=3"
        pages = {
            # Page 1 has no "?page=" suffix at all -- see discover()'s
            # own "if page > 1" guard.
            "auctions/past?page=2": PAST_PAGE_1.replace(
                "1-AO56VE", "1-B").replace("2026-09-22T16:00:00Z", old),
            page_3_url: PAST_PAGE_1.replace(
                "1-AO56VE", "1-C").replace("2026-09-22T16:00:00Z", old),
            "auctions/past": PAST_PAGE_1.replace(
                "2026-09-22T16:00:00Z", recent),
        }
        f = WinefieldsFetcher(cutoff_days=60)
        session = FakeSession(pages)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["1-AO56VE", "1-B"])
        self.assertFalse(any(page_3_url in u for u in session.requested))

    def test_discover_backfill_paginates_past_until_empty(self):
        f = WinefieldsFetcher()
        session = FakeSession({
            "auctions/past?page=2": PAST_PAGE_EMPTY,
            "auctions/past": PAST_PAGE_1,
        })
        refs = f.discover_backfill(session)
        self.assertEqual([r.auction_id for r in refs], ["1-AO56VE"])
        self.assertEqual(
            refs[0].url,
            "https://auctions.winefields.com/auctions/1-AO56VE/"
            "wf83-finest-rarest-wines")

    def test_fetch_extracts_lots_and_meta(self):
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-AO56VE",
            url="https://auctions.winefields.com/auctions/1-AO56VE/wf77")
        result = f.fetch(FakeSession({"auctions": DETAIL_PAGE}), ref)
        self.assertEqual(len(result.data["lots"]), 1)
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_no"], 1)
        self.assertEqual(lot["hammer"], "200.00")
        self.assertEqual(lot["currency"], "EUR")
        self.assertEqual(lot["is_mixed_lot"], False)
        self.assertEqual(lot["condition"], "Excellent")
        self.assertEqual(result.data["auction"]["auction_id"], "1-AO56VE")
        # Must come from the "auction" object specifically, not whichever
        # title/time_start pair happens to appear first in the raw page.
        self.assertEqual(result.data["auction"]["title"],
                         "WF83 Finest & Rarest Wines")
        self.assertEqual(result.data["auction"]["time_start"],
                         "2026-09-22T16:00:00Z")

    def test_fetch_raises_if_no_auction_block(self):
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-AO56VE",
            url="https://auctions.winefields.com/auctions/1-AO56VE/wf77")
        with self.assertRaises(RuntimeError):
            f.fetch(FakeSession({"auctions": 'viewVars = {"lots":{}}'}), ref)

    def test_fetch_raises_on_retired_header_only_lots(self):
        """Confirmed real (2026-12-04): some historical auctions still
        report a real nonzero lot_count/sold_lot_count/total_hammer_price
        at the summary level, but the platform no longer serves any
        individual lot rows (publication_status "header_only") -- must
        raise, not silently archive as a real 0-lot auction."""
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-4VB3RI",
            url="https://auctions.winefields.com/auctions/1-4VB3RI/x")
        page = (
            'viewVars = {"auction":{"row_id":"1-4VB3RI",'
            '"title":"SG33 - Fine & Rare Wines - Part II",'
            '"time_start":"2021-08-03T10:00:00Z",'
            '"effective_end_time":"2021-08-03T18:00:00Z","lot_count":127,'
            '"sold_lot_count":28,"total_hammer_price":"16710.00",'
            '"publication_status":"header_only"},'
            '"lots":{"result_page":[],"query_info":{"total_num_results":0}}}')
        with self.assertRaisesRegex(RuntimeError, "no lots"):
            f.fetch(FakeSession({"auctions": page}), ref)

    def test_fetch_raises_if_not_closed_yet(self):
        """An in-progress auction's lot statuses/sold_price aren't final
        yet, and once archived the auction_id would never be re-fetched
        (registry.py's dedup() is keyed on auction_id alone). Same
        effective_end_time gate as brentwoodwine.py's fetch()."""
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-ZZZZZZ",
            url="https://auctions.winefields.com/auctions/1-ZZZZZZ/x")
        page = (
            'viewVars = {"auction":{"row_id":"1-ZZZZZZ","title":"Future",'
            '"time_start":"2099-01-01T10:00:00Z",'
            '"effective_end_time":"2099-01-01T18:00:00Z"},'
            '"lots":{"result_page":[{"lot_number":1,"title":"x",'
            '"status":"open"}],"query_info":{"total_num_results":1}}}')
        with self.assertRaisesRegex(RuntimeError, "not closed yet"):
            f.fetch(FakeSession({"auctions": page}), ref)

    def test_fetch_raises_if_effective_end_time_missing(self):
        f = WinefieldsFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef(
            "winefields", "1-AO56VE",
            url="https://auctions.winefields.com/auctions/1-AO56VE/x")
        page = ('viewVars = {"auction":{"row_id":"1-AO56VE","title":"x"},'
                '"lots":{"result_page":[]}}')
        with self.assertRaisesRegex(RuntimeError, "effective_end_time"):
            f.fetch(FakeSession({"auctions": page}), ref)


if __name__ == "__main__":
    unittest.main()

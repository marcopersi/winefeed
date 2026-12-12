import unittest
from unittest.mock import patch

from ingest.fetchers.pandolfini import (
    _MAX_DISCOVER_PAGES, _MAX_RETRIES, PandolfiniFetcher, _get_retrying)
from ingest.models import AuctionRef

CALENDAR_PAGE_1 = (
    '<a href="/uk/auction-1448/smartwine-2-0--fleurs-de-vigne.asp">x</a>'
    '<a href="/uk/auction-1376/spring.asp">y</a>'
    '<a href="/uk/auction-1448/dup.asp">z</a>')

LOT_PAGE = (
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@graph":['
    '{"@type":"SaleEvent","name":"Smartwine 2.0","startDate":"2026-04-08",'
    '"location":{"@type":"Place","name":"Pandolfini Casa d\'Aste"}},'
    '{"@type":"ItemList","itemListElement":['
    '{"@type":"ListItem","position":1,"item":{"@type":"Product",'
    '"name":"Ruinart R de Ruinart","description":"Champagne 1 bt",'
    '"offers":{"@type":"Offer","price":20,"priceCurrency":"EUR",'
    '"availability":"https://schema.org/SoldOut","url":"https://x/lot"}}},'
    '{"@type":"ListItem","position":2,"item":{"@type":"Product",'
    '"name":"Charmes-Chambertin","description":"Bourgogne 2 bt",'
    '"offers":{"@type":"Offer","price":300,"priceCurrency":"EUR",'
    '"availability":"https://schema.org/InStock","url":"https://x/lot2"}}}'
    ']}]}</script>')


def _patched_sleep(test_method):
    return patch("ingest.fetchers.pandolfini.time.sleep")(test_method)


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.content = b""
        self.status_code = status_code

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, pages):
        self._pages = pages

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("", status_code=404)


class AlwaysFails:
    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        return FakeResponse("", status_code=500)


class AlwaysFailsDistinctly:
    """Like AlwaysFails, but every response is its own distinct object
    with a different status code -- for the exhaustion test below,
    where asserting only a status shared by every response would
    still pass even if _get_retrying made a different number of
    attempts, or returned the first failed response instead of the
    last."""
    def __init__(self):
        self.calls = 0
        self.responses = []

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.calls += 1
        resp = FakeResponse("", status_code=500 + self.calls)
        self.responses.append(resp)
        return resp


class FlakyThenSucceeds:
    """Fails (non-200, or raises) a fixed number of times, then returns
    the given good response -- for exercising _get_retrying's actual
    recovery path and its early exit on success, not just its
    immediate-success and permanent-failure ones."""
    def __init__(self, n_failures, good_response, raises=False):
        self.n_failures = n_failures
        self.good_response = good_response
        self.raises = raises
        self.calls = 0

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.calls += 1
        if self.calls <= self.n_failures:
            if self.raises:
                raise ConnectionError("simulated transient failure")
            return FakeResponse("", status_code=503)
        return self.good_response


class TestPandolfini(unittest.TestCase):
    def test_discover_dedupes_auction_ids(self):
        f = PandolfiniFetcher()
        refs = f.discover(FakeSession({
            "pag=1": CALENDAR_PAGE_1, "pag=2": "<html></html>"}))
        self.assertEqual([r.auction_id for r in refs], ["1448", "1376"])

    def test_discover_paginates_until_an_empty_page(self):
        # Review finding, confirmed real and fixed (2026-12-12):
        # discover() used to only scrape the department overview page,
        # which lists a handful of the most recent auctions (5, at the
        # time) -- not the full history, see module docstring. It now
        # paginates the site's own wine-filtered "past auctions"
        # calendar instead.
        f = PandolfiniFetcher()
        session = FakeSession({
            "pag=1": CALENDAR_PAGE_1,
            "pag=2": '<a href="/uk/auction-0006/old-auction.asp">x</a>',
            "pag=3": "<html></html>",
        })
        refs = f.discover(session)
        self.assertEqual(sorted(r.auction_id for r in refs),
                         ["1376", "1448", "6"])

    def test_discover_excludes_the_known_miscategorized_auction(self):
        # Confirmed real (2026-12-12): auction 24 ("Masterpieces from
        # Italian Collections") is tagged under the wine department on
        # Pandolfini's own site despite being a pure fine-art sale --
        # must never be archived as wine data.
        f = PandolfiniFetcher()
        session = FakeSession({
            "pag=1": '<a href="/uk/auction-0024/masterpieces.asp">x</a>'
                    '<a href="/uk/auction-1448/real-wine.asp">y</a>',
            "pag=2": "<html></html>",
        })
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["1448"])

    def test_discover_matches_an_uppercase_slug(self):
        # Review finding: the auction-link regex used to be case-
        # sensitive with no fallback -- a slug with any uppercase
        # character would be silently dropped rather than raising
        # (the "zero links" guard only fires on total emptiness per
        # page, not partial under-matching).
        f = PandolfiniFetcher()
        session = FakeSession({
            "pag=1": '<a href="/uk/auction-1448/Smartwine-2-0.asp">x</a>',
            "pag=2": "<html></html>",
        })
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["1448"])

    @_patched_sleep
    def test_discover_raises_if_it_never_sees_a_terminating_empty_page(
            self, _mock_sleep):
        # Review finding, confirmed real: discover()'s pagination had no
        # upper bound and relied entirely on the server eventually
        # returning an empty page to stop -- live-confirmed this
        # platform does (page 9999 still returns zero links, not a
        # clamp to the last real page), but a future change in that
        # behavior must degrade to a loud, diagnosable failure instead
        # of silently hanging the whole monthly cron run forever.
        class NeverEmpty:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse(
                    '<a href="/uk/auction-1448/x.asp">x</a>')

        f = PandolfiniFetcher()
        with self.assertRaisesRegex(RuntimeError, "still finding auction "
                                                    "links"):
            f.discover(NeverEmpty())

    def test_max_discover_pages_is_generous_but_bounded(self):
        # Guards the cap itself against being silently dropped back to
        # something that would clip the real 2026-12-12 history (60
        # wine auctions, 8/page -- see module docstring).
        self.assertGreaterEqual(_MAX_DISCOVER_PAGES, 20)

    @_patched_sleep
    def test_discover_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = PandolfiniFetcher()
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.discover(AlwaysFails())

    def test_discover_raises_when_no_links_are_found(self):
        """A block/expired-login page or a markup change would
        otherwise silently return an empty list -- indistinguishable
        from genuinely zero auctions ever existing."""
        f = PandolfiniFetcher()
        session = FakeSession({"pag=1": "<html></html>"})
        with self.assertRaisesRegex(RuntimeError, "no auction links "
                                                    "at all"):
            f.discover(session)

    def test_fetch_extracts_lots_and_meta(self):
        f = PandolfiniFetcher()
        ref = AuctionRef("pandolfini", "1448",
                         url="https://www.pandolfini.it/uk/auction-1448/x.asp")
        result = f.fetch(FakeSession({"auction-1448": LOT_PAGE}), ref)
        self.assertEqual(result.data["auction"]["id"], "1448")
        self.assertEqual(result.data["auction"]["name"], "Smartwine 2.0")
        self.assertEqual(len(result.data["lots"]), 2)
        lot = result.data["lots"][0]
        self.assertEqual(lot["name"], "Ruinart R de Ruinart")
        self.assertEqual(lot["lot_nr"], 1)
        self.assertEqual(lot["sold_price"]["class"], "venduto")
        self.assertEqual(lot["sold_price"]["value"], 20)
        self.assertEqual(lot["description"], "Champagne 1 bt")
        self.assertEqual(result.data["lots"][1]["sold_price"]["class"], "")

    @_patched_sleep
    def test_fetch_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = PandolfiniFetcher()
        ref = AuctionRef("pandolfini", "1448",
                         url="https://www.pandolfini.it/uk/auction-1448/x.asp")
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.fetch(AlwaysFails(), ref)

    @_patched_sleep
    def test_get_retrying_recovers_from_a_transient_500(self, _mock_sleep):
        """Review finding, confirmed real: the existing tests cover
        only immediate success and permanent failure -- neither would
        catch _get_retrying making just one request, or giving up on
        the first non-200 instead of retrying."""
        good = FakeResponse("ok")
        session = FlakyThenSucceeds(2, good)
        resp = _get_retrying(session, "https://x/y")
        self.assertIs(resp, good)
        self.assertEqual(session.calls, 3)

    @_patched_sleep
    def test_get_retrying_recovers_from_the_underlying_call_raising(
            self, _mock_sleep):
        good = FakeResponse("ok")
        session = FlakyThenSucceeds(1, good, raises=True)
        resp = _get_retrying(session, "https://x/y")
        self.assertIs(resp, good)
        self.assertEqual(session.calls, 2)

    def test_get_retrying_stops_as_soon_as_it_succeeds(self):
        """Must not keep calling after a 200 -- neither of the above
        two recovery tests would catch an implementation that always
        retries _MAX_RETRIES times regardless of an early success."""
        good = FakeResponse("ok")
        session = FlakyThenSucceeds(0, good)
        _get_retrying(session, "https://x/y")
        self.assertEqual(session.calls, 1)

    @_patched_sleep
    def test_get_retrying_returns_the_last_response_once_exhausted(
            self, _mock_sleep):
        """Low-severity review finding, confirmed real: asserting only
        a status shared by every response would still pass even if
        _get_retrying made a different number of attempts, or
        returned the first failed response rather than the last --
        AlwaysFailsDistinctly's distinct per-call objects close that
        gap."""
        session = AlwaysFailsDistinctly()
        resp = _get_retrying(session, "https://x/y")
        self.assertEqual(session.calls, _MAX_RETRIES)
        self.assertIs(resp, session.responses[-1])

    def test_fetch_raises_on_zero_lots(self):
        """A block page, an expired login session, or a markup change
        would otherwise be archived as a legitimate empty sale --
        since dedup is by auction_id, it would never be re-fetched."""
        f = PandolfiniFetcher()
        ref = AuctionRef("pandolfini", "1448",
                         url="https://www.pandolfini.it/uk/auction-1448/x.asp")
        session = FakeSession({"auction-1448": "<html></html>"})
        with self.assertRaisesRegex(RuntimeError, "zero lots"):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

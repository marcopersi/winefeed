import unittest
from unittest.mock import patch

from ingest.fetchers.dorotheum import DorotheumFetcher
from ingest.models import AuctionRef

OVERVIEW_HTML = (
    '<a href="/de/a/127195/">x</a> <a href="/de/a/125503/">y</a>'
    '<a href="/de/a/127195/">dup</a>')

LOT_PAGE = (
    'var hasResult = true; var lots = {"9515777":{"uid":9515777,'
    '"titel":"Château Mouton Rothschild","postennummer":"139-131145/0001",'
    '"preisFloat":400,"preis1":"EUR 400,-","preis2":"EUR 800,-",'
    '"preis3":"EUR 360,-"}};')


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

    def get(self, url):
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("")


class AlwaysFailsSession:
    """Every GET comes back with a non-200 status."""

    def __init__(self):
        self.calls = 0

    def get(self, url):  # pylint: disable=unused-argument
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

    def get(self, url):
        self.calls += 1
        if self.calls <= self.n_failures:
            raise ConnectionError("simulated transient failure")
        return self.real_session.get(url)


class TestDorotheum(unittest.TestCase):
    def test_discover_dedupes_auction_ids(self):
        f = DorotheumFetcher()
        refs = f.discover(FakeSession(
            {"auktionsergebnisse": OVERVIEW_HTML}))
        self.assertEqual([r.auction_id for r in refs], ["127195", "125503"])

    def test_fetch_extracts_lots(self):
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        result = f.fetch(FakeSession({"/de/a/127195/": LOT_PAGE}), ref)
        self.assertEqual(result.data["auction"]["id"], "127195")
        lots = result.data["lots"]
        self.assertEqual(len(lots), 1)
        lot = lots[0]
        self.assertEqual(lot["name"], "Château Mouton Rothschild")
        self.assertEqual(lot["lot_nr"], "139-131145/0001")
        self.assertEqual(lot["realized_price"], 400)
        self.assertEqual(lot["estimate"], 800)
        self.assertEqual(lot["currency"], "EUR")
        self.assertEqual(lot["sold"], 1)

    def test_parse_price_european_format(self):
        from ingest.fetchers.dorotheum import _parse_price
        self.assertEqual(_parse_price("EUR 800,-"), 800.0)
        self.assertEqual(_parse_price("EUR 1.500,-"), 1500.0)
        self.assertEqual(_parse_price("EUR 12.345,67"), 12345.67)
        self.assertIsNone(_parse_price(""))

    def test_parse_price_range_takes_low_end(self):
        """Confirmed real case: an unsold lot's estimate can be a range
        instead of one value -- broke CI (run 41257477575, 2026-11-01)
        with "could not convert string to float: '8000.10000.'"."""
        from ingest.fetchers.dorotheum import _parse_price
        self.assertEqual(
            _parse_price("EUR 8.000,- bis EUR 10.000,-"), 8000.0)

    @patch("ingest.fetchers.dorotheum.time.sleep")
    def test_discover_raises_when_the_overview_is_unreadable(
            self, _mock_sleep):
        f = DorotheumFetcher()
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.discover(session)
        self.assertEqual(session.calls, 3)

    @patch("ingest.fetchers.dorotheum.time.sleep")
    def test_discover_recovers_from_the_underlying_call_raising(
            self, _mock_sleep):
        f = DorotheumFetcher()
        real = FakeSession({"auktionsergebnisse": OVERVIEW_HTML})
        session = RaisesThenSucceedsSession(n_failures=1, real_session=real)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["127195", "125503"])

    def test_discover_raises_on_an_http_200_page_with_no_auction_links(
            self):
        # Review finding: an HTTP-200 response with an empty body or an
        # unsolved Cloudflare challenge page passes the status check but
        # has no /de/a/{id}/ links at all -- that must not look like a
        # genuine "no auctions" discovery, which never legitimately
        # happens on this site's overview page.
        f = DorotheumFetcher()
        session = FakeSession({
            "auktionsergebnisse": "<html>Just a moment...</html>"})
        with self.assertRaises(RuntimeError):
            f.discover(session)

    @patch("ingest.fetchers.dorotheum.time.sleep")
    def test_fetch_raises_when_the_auction_page_is_unreadable(
            self, _mock_sleep):
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)
        self.assertEqual(session.calls, 3)

    @patch("ingest.fetchers.dorotheum.time.sleep")
    def test_fetch_recovers_from_the_underlying_call_raising(
            self, _mock_sleep):
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        real = FakeSession({"/de/a/127195/": LOT_PAGE})
        session = RaisesThenSucceedsSession(n_failures=1, real_session=real)
        result = f.fetch(session, ref)
        self.assertEqual(len(result.data["lots"]), 1)

    def test_fetch_raises_when_no_lots_marker_is_found(self):
        # Review finding: an unsolved Cloudflare challenge page (or any
        # page with a changed structure) has no "var lots = " marker
        # at all -- previously that silently produced zero lots
        # instead of raising, and dedup-by-id means a bad empty result
        # would never be retried on a future run.
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        session = FakeSession({"/de/a/127195/": "<html>challenge</html>"})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)

    def test_fetch_extracts_a_sold_lot_from_the_new_json_script_block(self):
        # Confirmed real, live (2026-12-11): the site migrated from the
        # inline "var lots = {...}" assignment to a
        # <script type="application/json" id="auction-data"> block with
        # the lots nested under a "lots" key -- this broke EVERY
        # currently-discoverable auction, not just non-wine ones.
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        page = (
            '<script type="application/json" id="auction-data">'
            '{"hasResult": true, "lots": {"9515777": {"uid": 9515777, '
            '"titel": "Ch\\u00e2teau Mouton Rothschild", '
            '"postennummer": "139-131145/0001", "verkauft": true, '
            '"preisFloat": 3900, '
            '"preis1Label": "Realized price: ", "preis1": "EUR 3.900,-", '
            '"preis2Label": "Estimate: ", '
            '"preis2": "EUR 3.000,- to EUR 5.000,-", '
            '"preis3Label": "Starting bid: ", "preis3": "EUR 3.000,-"'
            '}}}'
            '</script>')
        result = f.fetch(FakeSession({"/de/a/127195/": page}), ref)
        lots = result.data["lots"]
        self.assertEqual(len(lots), 1)
        lot = lots[0]
        self.assertEqual(lot["name"], "Château Mouton Rothschild")
        self.assertEqual(lot["lot_nr"], "139-131145/0001")
        self.assertEqual(lot["sold"], 1)
        self.assertEqual(lot["realized_price"], 3900)
        self.assertEqual(lot["estimate"], 3000)

    def test_fetch_extracts_an_unsold_lot_from_the_new_json_script_block(self):
        # Confirmed real, live (2026-12-11): an UNSOLD lot's price slots
        # shift -- preis1 is "Estimate" and preis2 is "Starting bid"
        # (the reverse of a sold lot), and preisFloat holds the
        # starting bid, not a realized price. A positional read
        # (inherited from the old format) would have recorded this
        # lot as sold at its starting bid.
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        page = (
            '<script type="application/json" id="auction-data">'
            '{"hasResult": true, "lots": {"10411159": {"uid": 10411159, '
            '"titel": "Amethystring", "postennummer": "045-197591/0000", '
            '"verkauft": false, "preisFloat": 2800, '
            '"preis1Label": "Estimate: ", '
            '"preis1": "EUR 3.600,- to EUR 4.500,-", '
            '"preis2Label": "Starting bid: ", "preis2": "EUR 2.800,-", '
            '"preis3Label": "", "preis3": ""'
            '}}}'
            '</script>')
        result = f.fetch(FakeSession({"/de/a/127195/": page}), ref)
        lot = result.data["lots"][0]
        self.assertEqual(lot["sold"], 0)
        self.assertIsNone(lot["realized_price"])
        self.assertEqual(lot["estimate"], 3600)

    def test_fetch_raises_when_the_json_block_has_no_lots_key(self):
        f = DorotheumFetcher()
        ref = AuctionRef("dorotheum", "127195",
                         url="https://www.dorotheum.com/de/a/127195/")
        page = ('<script type="application/json" id="auction-data">'
                '{"hasResult": false}</script>')
        session = FakeSession({"/de/a/127195/": page})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

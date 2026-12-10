import unittest
from unittest import mock

from ingest.fetchers.sothebys import SothebysFetcher

RESULTS_HTML = (
    '<a href="/en/buy/auction/2026/finest-whiskies-l26722">x</a>'
    '<a href="/en/buy/auction/2026/fine-wines-n123">y</a>'
    '<a href="/en/buy/auction/2026/finest-whiskies-l26722">dup</a>')

NEXT_DATA = (
    '<script id="__NEXT_DATA__" type="application/json">'
    '{"props":{"pageProps":{"apolloCache":{'
    '"Auction:QXVjdGlvbl9kMTliYmI4ZS03MWM0LTQyYjktYWJhNS0zNjZkMzExODA2YTk=":'
    '{"auctionId":"d19bbb8e-71c4-42b9-aba5-366d311806a9",'
    '"title":"Live from The Macallan Estate",'
    '"currencyV2":"GBP",'
    '"locationV2":{"name":"London"},'
    '"dates":{"closed":"2026-10-09T14:57:00Z"}}}}}}'
    '</script>')

GRAPHQL_RESPONSE = {
    "data": {"auction": {"lotCardsConnection": {
        "lots": [{"title": "The Macallan 42.6",
                  "lotNumber": {"lotDisplayNumber": "1"},
                  "bidState": {"bidAsk": "140000"},
                  "estimateV2": {"lowEstimate": {"amount": "60000"},
                                 "highEstimate": {"amount": "100000"}},
                  "auction": {"currency": "GBP",
                              "locationV2": {"name": "London"},
                              "sapSaleNumber": "L26722",
                              "state": "Closed"}}],
        "totalCount": 1,
    }}}
}


class FakeResponse:
    def __init__(self, text=None, payload=None, status_code=200):
        self.text = text or ""
        self._payload = payload
        self.content = b""
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, pages, graphql=None):
        self._pages = pages
        self._graphql = graphql or {}
        self.cookies = _CookieJar()

    def get(self, url):
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("")

    def post(self, *args, **kwargs):  # pylint: disable=unused-argument
        return FakeResponse(payload=self._graphql)


class AlwaysFailsSession:
    def __init__(self):
        self.calls = 0
        self.cookies = _CookieJar()

    def get(self, url):  # pylint: disable=unused-argument
        self.calls += 1
        return FakeResponse(status_code=503)

    def post(self, *args, **kwargs):  # pylint: disable=unused-argument
        self.calls += 1
        return FakeResponse(status_code=503)


class RaisesThenSucceedsSession:
    def __init__(self, n_failures, real_session):
        self.calls = 0
        self.n_failures = n_failures
        self.real_session = real_session
        self.cookies = real_session.cookies

    def get(self, url):
        self.calls += 1
        if self.calls <= self.n_failures:
            raise ConnectionError("boom")
        return self.real_session.get(url)

    def post(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.n_failures:
            raise ConnectionError("boom")
        return self.real_session.post(*args, **kwargs)


class _CookieJar:
    def __init__(self):
        self._store = {}

    def set(self, name, value, **kwargs):  # pylint: disable=unused-argument
        self._store[name] = value

    def get(self, name):
        return self._store.get(name)


class TestSothebys(unittest.TestCase):
    def test_auth_sets_globid_cookie(self):
        f = SothebysFetcher()
        session = FakeSession({})
        env = {"SOTHEBYS_USER": "u", "SOTHEBYS_PWD": "p"}
        with mock.patch("ingest.fetchers.sothebys.sothebys_login",
                        return_value="jwt-token"):
            self.assertTrue(f.auth(session, env))
        self.assertEqual(session.cookies.get("globid"), "jwt-token")

    def test_discover_dedupes_slugs(self):
        f = SothebysFetcher()
        refs = f.discover(FakeSession({"en/results": RESULTS_HTML}))
        self.assertEqual([r.auction_id for r in refs],
                         ["finest-whiskies-l26722", "fine-wines-n123"])

    def test_fetch_extracts_lots_with_hammer(self):
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")
        session = FakeSession({"auction/x": NEXT_DATA}, GRAPHQL_RESPONSE)
        result = f.fetch(session, ref)
        auction = result.data["auction"]
        self.assertEqual(auction["auction_id"],
                         "d19bbb8e-71c4-42b9-aba5-366d311806a9")
        self.assertEqual(auction["title"], "Live from The Macallan Estate")
        self.assertEqual(auction["currency"], "GBP")
        self.assertEqual(auction["location"], "London")
        lot = result.data["lots"][0]
        self.assertEqual(lot["title"], "The Macallan 42.6")
        self.assertEqual(lot["lot_number"], "1")
        self.assertEqual(lot["hammer_price"], "140000")
        self.assertEqual(lot["final_price"], 175000.0)
        self.assertEqual(lot["estimate_low"], "60000")
        self.assertEqual(lot["sold"], 1)
        self.assertEqual(lot["currency"], "GBP")

    @mock.patch("ingest.fetchers.sothebys.time.sleep")
    def test_discover_raises_when_the_listing_is_unreadable(self, _sleep):
        f = SothebysFetcher()
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.discover(session)
        self.assertEqual(session.calls, 3)

    @mock.patch("ingest.fetchers.sothebys.time.sleep")
    def test_discover_recovers_from_a_transient_failure(self, _sleep):
        f = SothebysFetcher()
        real = FakeSession({"en/results": RESULTS_HTML})
        session = RaisesThenSucceedsSession(2, real)
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs],
                         ["finest-whiskies-l26722", "fine-wines-n123"])

    @mock.patch("ingest.fetchers.sothebys.time.sleep")
    def test_fetch_raises_when_the_landing_page_is_unreadable(self, _sleep):
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)
        self.assertEqual(session.calls, 3)

    @mock.patch("ingest.fetchers.sothebys.time.sleep")
    def test_fetch_raises_when_the_graphql_call_is_unreadable(self, _sleep):
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")

        class GraphqlFailsSession(FakeSession):
            def __init__(self):
                super().__init__({"auction/x": NEXT_DATA})
                self.post_calls = 0

            def post(self, *args, **kwargs):
                self.post_calls += 1
                return FakeResponse(status_code=503)

        session = GraphqlFailsSession()
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)
        self.assertEqual(session.post_calls, 3)

    @mock.patch("ingest.fetchers.sothebys.time.sleep")
    def test_fetch_recovers_from_a_transient_graphql_failure(self, _sleep):
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")

        class GraphqlFlakyOnceSession(FakeSession):
            def __init__(self):
                super().__init__({"auction/x": NEXT_DATA}, GRAPHQL_RESPONSE)
                self.post_calls = 0

            def post(self, *args, **kwargs):
                self.post_calls += 1
                if self.post_calls == 1:
                    raise ConnectionError("boom")
                return super().post(*args, **kwargs)

        session = GraphqlFlakyOnceSession()
        result = f.fetch(session, ref)
        self.assertEqual(
            result.data["lots"][0]["hammer_price"], "140000")

    def test_fetch_raises_on_graphql_errors_in_an_http_200_response(self):
        # Review finding: a GraphQL error payload still arrives with
        # HTTP 200, so the status check alone passes it through. Without
        # this guard, data.get("auction") on a {"data": null, "errors":
        # [...]} body silently resolves to {}, which looks exactly like
        # a genuine empty final page -- any lots already collected from
        # earlier pages get archived and marked fetched, with no retry.
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")
        session = FakeSession(
            {"auction/x": NEXT_DATA},
            {"data": None, "errors": [{"message": "rate limited"}]})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)

    def test_fetch_raises_when_graphql_data_is_null_without_errors(self):
        f = SothebysFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("sothebys", "finest-whiskies-l26722",
                         url="https://x/auction/x")
        session = FakeSession({"auction/x": NEXT_DATA}, {"data": None})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

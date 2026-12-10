import json
import unittest
from unittest.mock import patch

from ingest.fetchers.munichwinecompany import MunichWineCompanyFetcher
from ingest.models import AuctionRef

AUCTIONS_RESPONSE = {
    "success": True,
    "data": {
        "online": {"id": 340, "name": "OA221/ 2026-XV",
                   "date_end": "2026-10-26T21:00:00.000000Z"},
        "upcomingOnline": {"id": 341, "name": "OA222/ 2026-XVI",
                           "date_end": "2026-11-16T21:00:00.000000Z"},
        "live": {"id": 312, "name": "Katalog 2025 IV - A87",
                "desc_en": "Our catalogue auctions have been discontinued"},
        "upcomingLive": None,
    },
}

WINES_RESPONSE = {
    "success": True,
    "items": [
        {"catalogue_nr": 3, "wine": "Pauillac 1er Cru Classe",
         "producer": "Ch. Mouton Rothschild", "year": "2020",
         "area": "Bordeaux", "country": "Frankreich",
         "bottle_count": "1 Flasche", "low": 410, "high": 600,
         "bid": "410.00", "desc": "tasting note"},
        {"catalogue_nr": 4, "wine": "Pauillac 1er Cru Classe",
         "producer": "Ch. Mouton Rothschild", "year": "2019",
         "area": "Bordeaux", "country": "Frankreich",
         "bottle_count": "1 Flasche", "low": 420, "high": 620,
         "bid": None, "desc": "tasting note"},
    ],
}


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.text = json.dumps(payload)
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self):
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        if url.endswith("/auctions"):
            return FakeResponse(AUCTIONS_RESPONSE)
        if "/wines" in url:
            return FakeResponse(WINES_RESPONSE)
        return FakeResponse({})


class AlwaysFailsSession:
    """Every GET comes back with a non-200 status."""

    def __init__(self):
        self.calls = 0

    def get(self, url):  # pylint: disable=unused-argument
        self.calls += 1
        return FakeResponse({}, status_code=503)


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


class TestMunichWineCompany(unittest.TestCase):
    def test_discover_returns_online_and_live_slots_only(self):
        f = MunichWineCompanyFetcher()
        session = FakeSession()
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["340", "312"])
        self.assertEqual(refs[0].date, "2026-10-26")

    def test_discover_skips_slot_without_id(self):
        f = MunichWineCompanyFetcher()
        session = FakeSession()
        session.get = lambda url: FakeResponse({
            "success": True,
            "data": {"online": None, "live": {"id": None}},
        })
        self.assertEqual(f.discover(session), [])

    def test_fetch_maps_lots_and_marks_unsold(self):
        f = MunichWineCompanyFetcher()
        ref = AuctionRef("munich-wine-company", "340",
                         url="https://cms.munichwinecompany.eu/api/"
                             "auctions/340/wines?all=1")
        result = f.fetch(FakeSession(), ref)
        lots = result.data["lots"]
        self.assertEqual(len(lots), 2)
        self.assertEqual(lots[0]["hammer_price"], "410.00")
        self.assertEqual(lots[0]["region"], "Bordeaux, Frankreich")
        self.assertIsNone(lots[1]["hammer_price"])

    @patch("ingest.fetchers.munichwinecompany.time.sleep")
    def test_discover_raises_when_the_cookie_seed_is_unreadable(
            self, _mock_sleep):
        # Review finding: the cookie-seed GET's result was discarded
        # entirely -- a persistent failure there (no PHPSESSID/
        # CSRF-TOKEN cookies) previously went unnoticed instead of
        # failing loud.
        f = MunichWineCompanyFetcher()
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.discover(session)
        self.assertEqual(session.calls, 3)

    @patch("ingest.fetchers.munichwinecompany.time.sleep")
    def test_discover_raises_when_the_auctions_endpoint_is_unreadable(
            self, _mock_sleep):
        real = FakeSession()

        class _FailOnAuctions:
            def __init__(self):
                self.calls = 0

            def get(self, url):
                self.calls += 1
                if url.endswith("/auctions"):
                    return FakeResponse({}, status_code=503)
                return real.get(url)

        f = MunichWineCompanyFetcher()
        with self.assertRaises(RuntimeError):
            f.discover(_FailOnAuctions())

    def test_discover_recovers_from_the_underlying_call_raising(self):
        f = MunichWineCompanyFetcher()
        session = RaisesThenSucceedsSession(
            n_failures=1, real_session=FakeSession())
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["340", "312"])

    @patch("ingest.fetchers.munichwinecompany.time.sleep")
    def test_fetch_raises_when_the_wines_endpoint_is_unreadable(
            self, _mock_sleep):
        f = MunichWineCompanyFetcher()
        ref = AuctionRef("munich-wine-company", "340",
                         url="https://cms.munichwinecompany.eu/api/"
                             "auctions/340/wines?all=1")
        session = AlwaysFailsSession()
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)
        self.assertEqual(session.calls, 3)

    def test_fetch_raises_on_an_explicit_api_failure(self):
        # Review finding: discover() only ever hands fetch() an auction
        # already confirmed closed and still within its aftersale
        # window, so an explicit success=false here is a real problem
        # (e.g. the window closed in between) -- previously this
        # silently fell through to an empty lots list instead.
        real = FakeSession()

        class _FailedWines:
            def get(self, url):
                if "/wines" in url:
                    return FakeResponse({"success": False})
                return real.get(url)

        f = MunichWineCompanyFetcher()
        ref = AuctionRef("munich-wine-company", "340",
                         url="https://cms.munichwinecompany.eu/api/"
                             "auctions/340/wines?all=1")
        with self.assertRaises(RuntimeError):
            f.fetch(_FailedWines(), ref)

    def test_discover_raises_when_the_success_field_is_missing(self):
        # Review finding: an HTTP-200 JSON error body with no "success"
        # field at all (e.g. {"message": "Internal server error"})
        # used to fall through to the same `return []` as the
        # legitimate explicit {"success": false} "no live auction"
        # state, silently reporting success on an actual API error.
        f = MunichWineCompanyFetcher()
        session = FakeSession()
        session.get = lambda url: FakeResponse(
            {"message": "Internal server error"})
        with self.assertRaises(RuntimeError):
            f.discover(session)

    def test_discover_still_returns_empty_on_explicit_success_false(self):
        # The legitimate empty state (confirmed real: ?aftersale=1 on an
        # old id still returns {"success": false}) must keep working.
        f = MunichWineCompanyFetcher()
        session = FakeSession()
        session.get = lambda url: FakeResponse({"success": False})
        self.assertEqual(f.discover(session), [])

    def test_fetch_raises_when_the_success_field_is_missing(self):
        real = FakeSession()

        class _NoSuccessField:
            def get(self, url):
                if "/wines" in url:
                    return FakeResponse({"items": []})
                return real.get(url)

        f = MunichWineCompanyFetcher()
        ref = AuctionRef("munich-wine-company", "340",
                         url="https://cms.munichwinecompany.eu/api/"
                             "auctions/340/wines?all=1")
        with self.assertRaises(RuntimeError):
            f.fetch(_NoSuccessField(), ref)


if __name__ == "__main__":
    unittest.main()

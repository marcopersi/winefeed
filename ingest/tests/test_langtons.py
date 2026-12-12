import os
import unittest
from unittest.mock import patch

from ingest.fetchers.langtons import LangtonsFetcher, _get_retrying
from ingest.models import AuctionRef


def _patched_sleep(test_method):
    return patch("ingest.fetchers.langtons.time.sleep")(test_method)


CLOSED_HTML = """
<a href="Auction-ShowDetails?id=8212&amp;name=F27UR014&amp;title=04%20SUN%3a%20Unreserved">
<a href="Auction-ShowDetails?id=8211&amp;name=F27SY014&amp;title=Shiraz">
"""

# Confirmed real, live response from this environment (Cloudflare
# geo-block, HTTP 403) -- used here so a discover() regression against
# a block page like this is caught, even though it can't be reproduced
# against the real site from here.
GEO_BLOCK_HTML = (
    '<!doctype html><html lang=en><title>Langton\'s</title><main>'
    '<h1>This website is currently not accessible from this location.'
    '</h1></main></html>')

LOT_HTML = """
<tbody class="auction-closed-row-tbody">
  <tr><td class="column-header wine-name-sm"><p>919 WINES Tempranillo</p></td></tr>
  <tr class="auction-closed-sm-data">
    <td class="column-header" data-label="Lot #"><span>1</span></td>
    <td class="column-header hidden-sm-down">
      <p class="wine-name">919 WINES Ella Semmler Tempranillo</p>
      <p class="wine-description">South Australia</p>
    </td>
    <td class="column-header" data-label="Classification"><span></span></td>
    <td class="column-header" data-label="Vintage"><span>2019</span></td>
    <td class="column-header" data-label="Notes"><span>Screwcap Closure</span></td>
    <td class="column-header" data-label="Quantity"><span>1</span></td>
    <td class="column-header" data-label="Winning bid per item"><span>$3.00</span></td>
  </tr>
</tbody>
"""


def _lots_page(n, start=1):
    rows = []
    for i in range(start, start + n):
        rows.append(f"""
<tbody class="auction-closed-row-tbody">
  <tr><td class="column-header wine-name-sm"><p>Lot {i}</p></td></tr>
  <tr class="auction-closed-sm-data">
    <td class="column-header" data-label="Lot #"><span>{i}</span></td>
    <td class="column-header hidden-sm-down">
      <p class="wine-name">Wine {i}</p>
      <p class="wine-description">Region {i}</p>
    </td>
    <td class="column-header" data-label="Classification"><span></span></td>
    <td class="column-header" data-label="Vintage"><span>2019</span></td>
    <td class="column-header" data-label="Notes"><span></span></td>
    <td class="column-header" data-label="Quantity"><span>1</span></td>
    <td class="column-header" data-label="Winning bid per item"><span>${i}.00</span></td>
  </tr>
</tbody>
""")
    return "".join(rows)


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
        self.urls = []

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.urls.append(url)
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("", status_code=404)


class RecordingSession:
    """Records every kwarg get() was called with, so a test can assert
    on whether/how a proxy was passed through."""

    def __init__(self, response):
        self._response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self._response


class TestLangtons(unittest.TestCase):
    def setUp(self):
        # Review finding (code-review this PR): without this, an
        # ambient LANGTONS_PROXY_URL already set in the shell (exactly
        # the scenario the new module docstring tells a developer to
        # set up for local verification) would make _get_retrying pass
        # a proxies= kwarg every one of the OTHER fake Session doubles
        # in this file doesn't accept, breaking most of this suite with
        # a confusing, unrelated-looking error.
        self._env_patcher = patch.dict(os.environ, {}, clear=False)
        self._env_patcher.start()
        os.environ.pop("LANGTONS_PROXY_URL", None)
        self.addCleanup(self._env_patcher.stop)

    def test_discover_parses_closed_auctions(self):
        f = LangtonsFetcher()
        session = FakeSession({"Auction-ClosedAuction": CLOSED_HTML})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["8212", "8211"])
        self.assertEqual(refs[0].title, "04 SUN: Unreserved")

    def test_fetch_parses_lots(self):
        f = LangtonsFetcher()
        ref = AuctionRef("langtons", "8212",
                         url="https://x/Auction-ShowDetails?id=8212"
                             "&name=F27UR014&clearSearch=true&isAjax=true",
                         title="04 SUN: Unreserved")
        session = FakeSession({"isAjax=true": LOT_HTML})
        result = f.fetch(session, ref)
        self.assertEqual(result.data["auction"]["id"], "8212")
        self.assertEqual(result.data["auction"]["name"], "04 SUN: Unreserved")
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot"], "1")
        self.assertEqual(lot["wine"], "919 WINES Ella Semmler Tempranillo")
        self.assertEqual(lot["region"], "South Australia")
        self.assertEqual(lot["vintage"], "2019")
        self.assertEqual(lot["winning_bid"], 3.0)
        self.assertEqual(lot["currency"], "AUD")

    @_patched_sleep
    def test_discover_raises_on_a_block_page(self, _mock_sleep):
        """Confirmed real, live response from this environment: a
        Cloudflare geo-block returns HTTP 403 with no auction links at
        all -- indistinguishable, before this fix, from "no closed
        auctions right now"."""
        f = LangtonsFetcher()

        class Blocked:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse(GEO_BLOCK_HTML, status_code=403)

        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                   "readable response"):
            f.discover(Blocked())

    def test_discover_raises_when_no_links_are_found(self):
        """A page that returns 200 but with no Auction-ShowDetails
        links at all (a markup change, or a genuinely blank results
        page) is still worth raising on -- nothing discovered yet to
        lose by doing so."""
        f = LangtonsFetcher()
        session = FakeSession({"Auction-ClosedAuction": "<html></html>"})
        with self.assertRaisesRegex(RuntimeError, "no Auction-ShowDetails "
                                                   "links"):
            f.discover(session)

    @_patched_sleep
    def test_fetch_raises_when_a_page_is_unreadable(self, _mock_sleep):
        """A transient failure or block partway through pagination
        used to just look like "no more lots" -- an empty page genuinely
        ending the auction and an empty page because the request failed
        look identical unless the status is checked."""
        f = LangtonsFetcher()
        ref = AuctionRef("langtons", "8212",
                         url="https://x/Auction-ShowDetails?id=8212"
                             "&name=F27UR014&clearSearch=true&isAjax=true",
                         title="04 SUN: Unreserved")

        class AlwaysFails:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse("", status_code=500)

        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                   "readable response"):
            f.fetch(AlwaysFails(), ref)

    def test_fetch_recovers_from_a_transient_empty_page_after_a_full_one(self):
        """A full (20-lot) page followed by an empty one is re-checked
        once before being accepted as the genuine end -- this covers a
        transient empty response landing right on a 20-lot boundary."""
        f = LangtonsFetcher()
        ref = AuctionRef("langtons", "8212",
                         url="https://x/Auction-ShowDetails?id=8212"
                             "&name=F27UR014&clearSearch=true&isAjax=true",
                         title="04 SUN: Unreserved")
        calls = {"offset=20": 0}

        class FlakyThenEmpty:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                if "offset=0" in url:
                    return FakeResponse(_lots_page(20, start=1))
                if "offset=20" in url:
                    calls["offset=20"] += 1
                    if calls["offset=20"] == 1:
                        return FakeResponse("")
                    return FakeResponse(_lots_page(5, start=21))
                raise AssertionError(f"unexpected url {url}")

        result = f.fetch(FlakyThenEmpty(), ref)
        self.assertEqual(len(result.data["lots"]), 25)
        self.assertEqual(calls["offset=20"], 2)

    def test_fetch_continues_pagination_after_a_mid_run_recovery(self):
        """The existing transient-empty-page test only covers recovery
        landing on the LAST page (a 5-lot partial that ends the run
        right there) -- this covers recovery landing MID-pagination: a
        full (20-lot) page recovers after the retry, and the loop must
        still go on to fetch the next offset afterward instead of
        stopping as if the recovered page were the end."""
        f = LangtonsFetcher()
        ref = AuctionRef("langtons", "8212",
                         url="https://x/Auction-ShowDetails?id=8212"
                             "&name=F27UR014&clearSearch=true&isAjax=true",
                         title="04 SUN: Unreserved")
        calls = {"offset=20": 0}

        class FlakyFullPageThenMore:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                if "offset=0" in url:
                    return FakeResponse(_lots_page(20, start=1))
                if "offset=20" in url:
                    calls["offset=20"] += 1
                    if calls["offset=20"] == 1:
                        return FakeResponse("")
                    return FakeResponse(_lots_page(20, start=21))
                if "offset=40" in url:
                    return FakeResponse(_lots_page(5, start=41))
                raise AssertionError(f"unexpected url {url}")

        result = f.fetch(FlakyFullPageThenMore(), ref)
        self.assertEqual(len(result.data["lots"]), 45)
        self.assertEqual(calls["offset=20"], 2)
        self.assertEqual(
            [lot["lot"] for lot in result.data["lots"]][-1], "45")

    def test_fetch_raises_when_a_page_repeats_the_one_before_it(self):
        """If the server ignores the offset parameter, every page
        after the first would be identical to it -- without this
        check that loops forever re-appending the same 20 lots."""
        f = LangtonsFetcher()
        ref = AuctionRef("langtons", "8212",
                         url="https://x/Auction-ShowDetails?id=8212"
                             "&name=F27UR014&clearSearch=true&isAjax=true",
                         title="04 SUN: Unreserved")
        page = _lots_page(20, start=1)

        class IgnoresOffset:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse(page)

        with self.assertRaisesRegex(RuntimeError, "identical to the one "
                                                   "before it"):
            f.fetch(IgnoresOffset(), ref)

    def test_no_proxy_kwarg_is_sent_when_langtons_proxy_url_is_unset(self):
        session = RecordingSession(FakeResponse("ok"))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LANGTONS_PROXY_URL", None)
            _get_retrying(session, "https://x/y")
        self.assertEqual(len(session.calls), 1)
        self.assertNotIn("proxies", session.calls[0][1])

    def test_routes_through_langtons_proxy_url_when_set(self):
        # Confirmed real, live (2026-12-12): this development machine's
        # own egress IP is geo-blocked by Cloudflare for langtons.com.au
        # -- LANGTONS_PROXY_URL lets a local run route around that
        # (e.g. a VPN/proxy exit) without CI (which isn't blocked)
        # needing to set anything at all.
        session = RecordingSession(FakeResponse("ok"))
        with patch.dict(os.environ,
                        {"LANGTONS_PROXY_URL": "http://proxy.example:8080"}):
            _get_retrying(session, "https://x/y")
        self.assertEqual(session.calls[0][1]["proxies"],
                         {"http": "http://proxy.example:8080",
                          "https": "http://proxy.example:8080"})


if __name__ == "__main__":
    unittest.main()

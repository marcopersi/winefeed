import unittest
from unittest.mock import patch

from ingest.fetchers.hdh import HdhFetcher
from ingest.models import AuctionRef

ARCHIVE_HTML = (
    '<a href="https://hdhauctions.com/wp-content/uploads/2026/11/'
    '2611_AuctionResults.pdf">Results</a>'
    '<a href="https://hdhauctions.com/wp-content/uploads/2026/09/'
    '2609_AuctionResultsAgg.pdf">Results</a>'
    # a duplicate link to the same sale, as seen live (e.g. a
    # "featured" block repeating the newest sale further down the page)
    '<a href="https://hdhauctions.com/wp-content/uploads/2026/11/'
    '2611_AuctionResults.pdf">Results again</a>'
)

VALID_PDF = b"%PDF-1.7\r\nsome binary pdf bytes\r\n%%EOF"


def _patched_sleep(test_method):
    return patch("ingest.fetchers.hdh.time.sleep")(test_method)


class FakeResponse:
    def __init__(self, text="", content=None, status_code=200):
        self.text = text
        self.content = content if content is not None else text.encode()
        self.status_code = status_code


class FakeSession:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        for key, resp in self.pages.items():
            if key in url:
                return resp
        return FakeResponse("", status_code=404)


class AlwaysFails:
    def __init__(self):
        self.calls = 0

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.calls += 1
        return FakeResponse("", status_code=500)


class FlakyThenSucceeds:
    """Fails (non-200, or raises) a fixed number of times, then returns
    the given good response -- for exercising _get_retrying's actual
    recovery path, not just its final-failure one."""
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


class TestHdh(unittest.TestCase):
    def test_discover_parses_and_dedupes_sale_links(self):
        f = HdhFetcher()
        session = FakeSession(
            {"auction-archives": FakeResponse(ARCHIVE_HTML)})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["2611", "2609"])
        self.assertEqual(
            refs[0].url,
            "https://hdhauctions.com/wp-content/uploads/2026/11/"
            "2611_AuctionResults.pdf")

    @_patched_sleep
    def test_discover_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = HdhFetcher()
        session = AlwaysFails()
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.discover(session)
        self.assertEqual(session.calls, 3)

    @_patched_sleep
    def test_discover_recovers_from_a_transient_non_200(self, _mock_sleep):
        session = FlakyThenSucceeds(
            2, FakeResponse(ARCHIVE_HTML))
        f = HdhFetcher()
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["2611", "2609"])
        self.assertEqual(session.calls, 3)

    @_patched_sleep
    def test_discover_recovers_from_the_underlying_call_raising(
            self, _mock_sleep):
        session = FlakyThenSucceeds(
            1, FakeResponse(ARCHIVE_HTML), raises=True)
        f = HdhFetcher()
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["2611", "2609"])
        self.assertEqual(session.calls, 2)

    def test_discover_raises_when_no_links_are_found(self):
        """A block/challenge page or a markup change would otherwise
        silently return an empty list -- indistinguishable from
        genuinely zero sales ever existing."""
        f = HdhFetcher()
        session = FakeSession(
            {"auction-archives": FakeResponse("<html></html>")})
        with self.assertRaisesRegex(RuntimeError, "no AuctionResults PDF "
                                                    "links"):
            f.discover(session)

    def test_fetch_downloads_pdf(self):
        f = HdhFetcher()
        ref = AuctionRef("hdh", "2611", url="https://example.com/2611.pdf")
        session = FakeSession(
            {"2611.pdf": FakeResponse(content=VALID_PDF)})
        result = f.fetch(session, ref)
        self.assertEqual(result.content, VALID_PDF)
        self.assertEqual(result.filename, "2611_results.pdf")

    @_patched_sleep
    def test_fetch_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = HdhFetcher()
        ref = AuctionRef("hdh", "2611", url="https://example.com/2611.pdf")
        session = AlwaysFails()
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.fetch(session, ref)
        self.assertEqual(session.calls, 3)

    @_patched_sleep
    def test_fetch_recovers_from_a_transient_non_200(self, _mock_sleep):
        f = HdhFetcher()
        ref = AuctionRef("hdh", "2611", url="https://example.com/2611.pdf")
        session = FlakyThenSucceeds(2, FakeResponse(content=VALID_PDF))
        result = f.fetch(session, ref)
        self.assertEqual(result.content, VALID_PDF)
        self.assertEqual(session.calls, 3)

    def test_fetch_raises_on_non_pdf_content(self):
        """Confirmed live: a block page or truncated download would
        otherwise be archived as *.pdf and -- since dedup is by
        auction_id -- never re-fetched."""
        f = HdhFetcher()
        ref = AuctionRef("hdh", "2611", url="https://example.com/2611.pdf")
        session = FakeSession(
            {"2611.pdf": FakeResponse(content=b"<html>blocked</html>")})
        with self.assertRaisesRegex(RuntimeError, "doesn't look like a "
                                                    "valid PDF"):
            f.fetch(session, ref)

    def test_fetch_raises_on_truncated_pdf_missing_eof(self):
        f = HdhFetcher()
        ref = AuctionRef("hdh", "2611", url="https://example.com/2611.pdf")
        session = FakeSession(
            {"2611.pdf": FakeResponse(
                content=b"%PDF-1.7\r\nsome content but cut off")})
        with self.assertRaisesRegex(RuntimeError, "doesn't look like a "
                                                    "valid PDF"):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

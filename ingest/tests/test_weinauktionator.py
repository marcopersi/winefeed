import unittest
from unittest.mock import patch

from ingest.fetchers.weinauktionator import WeinauktionatorFetcher
from ingest.models import AuctionRef

RESULTS_HTML = (
    '<a href="/de/info/results/xlsx/39/weinauktionator_results_39.xlsx">'
    'Excel</a>'
    '<a href="/de/info/results/pdf/39/weinauktionator_results_39.pdf">'
    'PDF</a>'
    '<a href="/de/info/results/xlsx/38/weinauktionator_results_38.xlsx">'
    'Excel</a>'
)

VALID_XLSX = b"PK\x03\x04\x14\x00\x00\x00some-zip-bytes" + b"PK\x05\x06" + b"\x00" * 18


def _patched_sleep(test_method):
    return patch("ingest.fetchers.weinauktionator.time.sleep")(test_method)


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
    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        return FakeResponse("", status_code=500)


class TestWeinauktionator(unittest.TestCase):
    def test_discover_parses_and_dedupes_xlsx_links(self):
        f = WeinauktionatorFetcher()
        session = FakeSession({"de/info/results": FakeResponse(RESULTS_HTML)})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["39", "38"])
        self.assertEqual(
            refs[0].url,
            "https://www.weinauktionator.de/de/info/results/xlsx/39/"
            "weinauktionator_results_39.xlsx")

    @_patched_sleep
    def test_discover_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = WeinauktionatorFetcher()
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.discover(AlwaysFails())

    def test_discover_raises_when_no_links_are_found(self):
        """A block/challenge page or a markup change would otherwise
        silently return an empty list -- indistinguishable from
        genuinely zero results ever existing."""
        f = WeinauktionatorFetcher()
        session = FakeSession(
            {"de/info/results": FakeResponse("<html></html>")})
        with self.assertRaisesRegex(RuntimeError, "no XLSX result "
                                                    "links"):
            f.discover(session)

    def test_fetch_downloads_xlsx(self):
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        session = FakeSession({"39.xlsx": FakeResponse(content=VALID_XLSX)})
        result = f.fetch(session, ref)
        self.assertEqual(result.content, VALID_XLSX)
        self.assertEqual(result.filename, "weinauktionator_results_39.xlsx")

    @_patched_sleep
    def test_fetch_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                    "readable response"):
            f.fetch(AlwaysFails(), ref)

    def test_fetch_raises_on_non_xlsx_content(self):
        """Confirmed live: a block page or truncated download would
        otherwise be archived as *.xlsx and -- since dedup is by
        auction_id -- never re-fetched."""
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        session = FakeSession(
            {"39.xlsx": FakeResponse(content=b"<html>blocked</html>")})
        with self.assertRaisesRegex(RuntimeError, "doesn't look like a "
                                                    "valid XLSX"):
            f.fetch(session, ref)

    def test_fetch_raises_on_truncated_xlsx_missing_eocd(self):
        """A prefix-only check would pass a download truncated
        mid-stream (still starts with the ZIP local-file-header bytes)
        -- it would only fail much later as an uncaught
        zipfile.BadZipFile out of the separate XLSX parsing step,
        aborting the whole provider run instead of just this ref."""
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        session = FakeSession(
            {"39.xlsx": FakeResponse(
                content=b"PK\x03\x04\x14\x00\x00\x00cut off mid-stream")})
        with self.assertRaisesRegex(RuntimeError, "doesn't look like a "
                                                    "valid XLSX"):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

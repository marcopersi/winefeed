import io
import unittest
import zipfile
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


def _real_zip(*, with_content_types=True):
    """A real, structurally valid ZIP -- not just bytes shaped like
    one. Review finding, confirmed real: a magic-byte fixture (the
    ZIP local-file-header prefix plus an EOCD signature glued onto
    some fake bytes) can satisfy a signature-only check without ever
    being openable by zipfile, which would mask the exact gap the
    fetcher's real validation now closes. Carries the mandatory
    ``[Content_Types].xml`` OPC part by default -- an XLSX always has
    one; ``with_content_types=False`` builds a structurally valid ZIP
    that still isn't an XLSX, for the one check that needs that
    distinction."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if with_content_types:
            zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("dummy.txt", "hello world")
    return buf.getvalue()


VALID_XLSX = _real_zip()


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
        with self.assertRaisesRegex(RuntimeError, "not a valid XLSX"):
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
        with self.assertRaisesRegex(RuntimeError, "not a valid XLSX"):
            f.fetch(session, ref)

    def test_fetch_raises_on_xlsx_truncated_within_the_eocd_record(self):
        """Review finding, confirmed real and reproduced directly: the
        End Of Central Directory SIGNATURE can survive truncation even
        when the 22-byte record it only begins is itself incomplete --
        cutting as little as 1 byte off a real, valid ZIP's end still
        leaves that signature within the file's final 1024 bytes, so
        the old signature-only check would have accepted this exact
        content. Only actually opening the archive (zipfile.ZipFile
        itself, which the downstream XLSX parser would do anyway)
        catches it."""
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        truncated = VALID_XLSX[:-3]
        self.assertIn(b"PK\x05\x06", truncated[-1024:])
        session = FakeSession({"39.xlsx": FakeResponse(content=truncated)})
        with self.assertRaisesRegex(RuntimeError, "not a valid XLSX"):
            f.fetch(session, ref)

    def test_fetch_raises_on_a_structurally_valid_zip_that_is_not_an_xlsx(
            self):
        """Review finding, confirmed real and reproduced directly:
        openpyxl.load_workbook() raises a bare KeyError ("no item
        named '[Content_Types].xml'") for a ZIP that opens and
        testzip()s cleanly but just isn't an XLSX package -- a THIRD
        exception type (after BadZipFile and the ValueError below)
        that would escape run_provider's ``except RuntimeError``
        uncaught, aborting the whole provider run."""
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        not_an_xlsx = _real_zip(with_content_types=False)
        session = FakeSession({"39.xlsx": FakeResponse(content=not_an_xlsx)})
        with self.assertRaisesRegex(RuntimeError, "not a valid XLSX"):
            f.fetch(session, ref)

    def test_fetch_raises_on_xlsx_with_corrupted_member_data(self):
        """Review finding, confirmed real and reproduced directly:
        removing ~20 bytes from the MIDDLE of a real XLSX-shaped ZIP's
        one member (a dropped chunk/proxy glitch, as opposed to
        simple end-truncation) still opens without error -- the
        corruption only surfaces on an actual read, as a bare
        ValueError ("negative seek value"), not zipfile.BadZipFile.
        Only zf.testzip() (which forces that read for every member)
        catches this; the open-only check above does not."""
        f = WeinauktionatorFetcher()
        ref = AuctionRef("weinauktionator", "39",
                         url="https://example.com/39.xlsx")
        content = bytearray(VALID_XLSX)
        lfh_idx = content.find(b"PK\x03\x04")
        cut_at = lfh_idx + 60
        del content[cut_at:cut_at + 20]
        session = FakeSession(
            {"39.xlsx": FakeResponse(content=bytes(content))})
        with self.assertRaisesRegex(RuntimeError, "not a valid XLSX"):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

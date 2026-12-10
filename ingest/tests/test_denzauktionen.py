# pylint: disable=protected-access
import datetime
import unittest
from unittest.mock import patch

from ingest.fetchers.denzauktionen import DenzauktionenFetcher
from ingest.models import AuctionRef

_GERMAN_MONTH_NAMES = {
    1: "Januar", 2: "Februar", 3: "März", 4: "April", 5: "Mai", 6: "Juni",
    7: "Juli", 8: "August", 9: "September", 10: "Oktober", 11: "November",
    12: "Dezember",
}


def _german_date(days_ago, now=None):
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    d = now.date() - datetime.timedelta(days=days_ago)
    return f"{d.day}. {_GERMAN_MONTH_NAMES[d.month]} {d.year}"


class _FrozenDateTime(datetime.datetime):
    """Review finding, confirmed real: the boundary tests below build
    their fixture date via _german_date's own independent `now()`
    call, then exercise discover() -> _is_past_revision_window's own,
    SEPARATE `now()` call -- if UTC midnight falls between the two
    (vanishingly rare, but a real flakiness source for a test that is
    specifically about an exact-day boundary), the auction becomes a
    day older than the fixture intended and the assertion fails
    despite correct production behavior. Patching
    ingest.fetchers.denzauktionen.datetime.datetime to this class
    pins _is_past_revision_window's `now()` to the exact same instant
    the fixture itself was built from. The frozen instant is an
    arbitrary fixed date, not the real current time -- computing
    "real now" to freeze to would itself race the very midnight
    rollover this exists to avoid, once datetime.datetime is already
    patched to this class."""
    _frozen = None

    @classmethod
    def now(cls, tz=None):  # pylint: disable=unused-argument
        return cls._frozen

OVERVIEW_HTML = """
<h3><a href="#">Wein Auktion #297 vom 3. September 2026</a></h3>
<div class="box-content"><p>Some press text.</p></div>
<div class="download-pdf">
    <ul><li><a href="https://denzauktionen.ch/wp-content/uploads/2026/09/297-Resultate-Web-update.pdf" download>Resultate</a></li></ul>
</div>
<h3><a href="#">Wein Auktion #296 vom 4. Juni 2026</a></h3>
<div class="box-content"><p>Other press text.</p></div>
<div class="download-pdf">
    <ul><li><a href="https://denzauktionen.ch/wp-content/uploads/2026/06/296-Resultate-WEB-final.pdf" download>Resultate</a></li></ul>
</div>
"""


class FakeResponse:
    def __init__(self, text=None, content=None, status_code=200):
        self.text = text or ""
        self.content = content if content is not None else self.text.encode()
        self.status_code = status_code


class FakeSession:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        for key, resp in self.pages.items():
            if key in url:
                return resp
        return FakeResponse("")


class TestDenzauktionen(unittest.TestCase):
    def test_discover_parses_number_date_and_pdf_url(self):
        f = DenzauktionenFetcher()
        session = FakeSession(
            {"vergangene-auktionen": FakeResponse(OVERVIEW_HTML)})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["297", "296"])
        self.assertEqual(refs[0].date, "2026-09-03")
        self.assertEqual(
            refs[0].url,
            "https://denzauktionen.ch/wp-content/uploads/2026/09/"
            "297-Resultate-Web-update.pdf")

    def test_fetch_downloads_pdf_with_date_encoded_filename(self):
        f = DenzauktionenFetcher()
        ref = AuctionRef("denzauktionen", "297",
                         url="https://example.com/297-Resultate.pdf",
                         date="2026-09-03")
        session = FakeSession(
            {"297-Resultate.pdf": FakeResponse(
                content=b"%PDF-fake\n%%EOF")})
        result = f.fetch(session, ref)
        self.assertEqual(result.content, b"%PDF-fake\n%%EOF")
        self.assertEqual(result.filename, "live/297_03092026_Resultate.pdf")

    def test_fetch_non_pdf_content_raises(self):
        # Review finding: without this, a block page or truncated
        # download would be archived as *.pdf and, since dedup is by
        # auction_id, never re-fetched.
        f = DenzauktionenFetcher()
        ref = AuctionRef("denzauktionen", "297",
                         url="https://example.com/297-Resultate.pdf",
                         date="2026-09-03")
        session = FakeSession(
            {"297-Resultate.pdf": FakeResponse(
                content=b"<html>blocked</html>")})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)

    def test_fetch_truncated_pdf_missing_eof_raises(self):
        f = DenzauktionenFetcher()
        ref = AuctionRef("denzauktionen", "297",
                         url="https://example.com/297-Resultate.pdf",
                         date="2026-09-03")
        session = FakeSession(
            {"297-Resultate.pdf": FakeResponse(
                content=b"%PDF-1.4\nsome content but cut off")})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)

    def test_discover_non_200_raises(self):
        # Review finding: without this, a transient 503/block page
        # would just look like a page with zero "Auktion #" entries --
        # indistinguishable from a genuinely empty result.
        f = DenzauktionenFetcher()
        session = FakeSession({
            "vergangene-auktionen": FakeResponse("", status_code=503)})
        with self.assertRaises(RuntimeError):
            f.discover(session)

    def test_discover_with_zero_entries_on_200_raises(self):
        # The site always server-renders at least the newest few
        # auctions -- zero matches on a 200 page means the markup
        # changed under _ENTRY_RE, not a genuinely empty house.
        f = DenzauktionenFetcher()
        session = FakeSession(
            {"vergangene-auktionen": FakeResponse("<html></html>")})
        with self.assertRaises(RuntimeError):
            f.discover(session)

    def test_discover_excludes_auction_still_within_revision_window(self):
        # Review finding: the Resultate PDF is observed to get
        # re-uploaded after an auction closes (2 of the last 8 files
        # are named "...update"/"...final", and each PDF's own
        # creation date lags its auction date by up to 15 days) --
        # fetching too soon would lock in preliminary numbers forever.
        html = f"""
        <h3><a href="#">Wein Auktion #298 vom {_german_date(5)}</a></h3>
        <div class="download-pdf">
            <ul><li><a href="https://denzauktionen.ch/298-Resultate.pdf"
            download>Resultate</a></li></ul>
        </div>
        """
        f = DenzauktionenFetcher()
        session = FakeSession({"vergangene-auktionen": FakeResponse(html)})
        refs = f.discover(session)
        self.assertEqual(refs, [])

    def test_discover_includes_auction_past_revision_window(self):
        html = f"""
        <h3><a href="#">Wein Auktion #298 vom {_german_date(30)}</a></h3>
        <div class="download-pdf">
            <ul><li><a href="https://denzauktionen.ch/298-Resultate.pdf"
            download>Resultate</a></li></ul>
        </div>
        """
        f = DenzauktionenFetcher()
        session = FakeSession({"vergangene-auktionen": FakeResponse(html)})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["298"])

    @patch("ingest.fetchers.denzauktionen.datetime.datetime",
           _FrozenDateTime)
    def test_discover_excludes_auction_exactly_at_the_21_day_boundary(self):
        """_is_past_revision_window is a strict `<`: an auction dated
        exactly _POST_SALE_DAYS ago has end + 21 days == today, which
        is NOT < today -- still within the window, not yet due for a
        revised Resultate PDF. The clock is frozen (see
        _FrozenDateTime) so the fixture's own "21 days ago" and
        discover()'s own idea of "today" can't disagree across a UTC
        midnight rollover between the two."""
        _FrozenDateTime._frozen = datetime.datetime(
            2026, 6, 15, 12, 0, 0, tzinfo=datetime.timezone.utc)
        html = f"""
        <h3><a href="#">Wein Auktion #298 vom
        {_german_date(21, _FrozenDateTime._frozen)}</a></h3>
        <div class="download-pdf">
            <ul><li><a href="https://denzauktionen.ch/298-Resultate.pdf"
            download>Resultate</a></li></ul>
        </div>
        """
        f = DenzauktionenFetcher()
        session = FakeSession({"vergangene-auktionen": FakeResponse(html)})
        refs = f.discover(session)
        self.assertEqual(refs, [])

    @patch("ingest.fetchers.denzauktionen.datetime.datetime",
           _FrozenDateTime)
    def test_discover_includes_auction_one_day_past_the_21_day_boundary(
            self):
        """The other side of the same strict `<` boundary: one day
        later, end + 21 days is one day BEFORE today, so the window has
        genuinely passed. Clock frozen for the same reason as above."""
        _FrozenDateTime._frozen = datetime.datetime(
            2026, 6, 15, 12, 0, 0, tzinfo=datetime.timezone.utc)
        html = f"""
        <h3><a href="#">Wein Auktion #298 vom
        {_german_date(22, _FrozenDateTime._frozen)}</a></h3>
        <div class="download-pdf">
            <ul><li><a href="https://denzauktionen.ch/298-Resultate.pdf"
            download>Resultate</a></li></ul>
        </div>
        """
        f = DenzauktionenFetcher()
        session = FakeSession({"vergangene-auktionen": FakeResponse(html)})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["298"])

    def test_discover_unrecognised_month_name_raises(self):
        html = """
        <h3><a href="#">Wein Auktion #299 vom 3. Floober 2027</a></h3>
        <div class="download-pdf">
            <ul><li><a href="https://denzauktionen.ch/299-Resultate.pdf"
            download>Resultate</a></li></ul>
        </div>
        """
        f = DenzauktionenFetcher()
        session = FakeSession(
            {"vergangene-auktionen": FakeResponse(html)})
        with self.assertRaises(RuntimeError):
            f.discover(session)

    def test_fetch_non_200_raises(self):
        f = DenzauktionenFetcher()
        ref = AuctionRef("denzauktionen", "297",
                         url="https://example.com/297-Resultate.pdf",
                         date="2026-09-03")
        session = FakeSession({
            "297-Resultate.pdf": FakeResponse(content=b"", status_code=404)})
        with self.assertRaises(RuntimeError):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

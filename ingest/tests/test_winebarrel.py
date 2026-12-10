# pylint: disable=too-many-public-methods
import unittest
from unittest.mock import patch

from ingest.fetchers import winebarrel
from ingest.fetchers.winebarrel import PAGE_SIZE, WinebarrelFetcher

LIST_PAGE_1 = """
<div id="auctionItem1" data-position="1" data-auctionid="5372">
    <a href="/de/weinauktionen/auktionsarchiv/auction/5372">Château Mouton Rothschild 1986</a>
</div>
<div id="auctionItem2" data-position="2" data-auctionid="5371">
    <a href="/de/weinauktionen/auktionsarchiv/auction/5371">Something Else</a>
</div>
"""

# Same as LIST_PAGE_1 but with the pagination control's own "Ende" link,
# confirmed real on the live site -- used wherever a test needs a known
# end_offset.
LIST_PAGE_1_WITH_END_LINK = LIST_PAGE_1 + """
<a title="Ende" href="/de/weinauktionen/auktionsarchiv?start=40"
   class="hasTooltip pagenav">Ende</a>
"""

# A FULL 20-item page (data-auctionid repeated), used to test the
# no-Ende-link-but-full-page raise below.
FULL_PAGE_NO_END_LINK = "".join(
    f'<div data-auctionid="{100 + i}"></div>' for i in range(20))

# Same as above, but WITH an "Ende" link pointing to start=20 -- used
# to test that a normal, successfully-read PARTIAL final page (the
# expected shape whenever the archive's total isn't an exact multiple
# of PAGE_SIZE) is not itself treated as a shortfall.
FULL_PAGE_WITH_END_LINK = FULL_PAGE_NO_END_LINK + """
<a title="Ende" href="/de/weinauktionen/auktionsarchiv?start=20"
   class="hasTooltip pagenav">Ende</a>
"""

# An Ende link with no items on the same page at all -- used to test
# the first-page one-by-one recovery path (a known nonempty listing,
# zero ids on the normal read).
EMPTY_PAGE_WITH_END_LINK = """
<a title="Ende" href="/de/weinauktionen/auktionsarchiv?start=40"
   class="hasTooltip pagenav">Ende</a>
"""

TAIL_PAGE = """
<div data-auctionid="9001">
    <a href="/de/weinauktionen/auktionsarchiv/auction/9001">Tail Wine</a>
</div>
"""

PLACEHOLDER_LOT_PAGE = """
<title>Weinauktionen | Wine auctions by WineBarrel</title>
<strong>Startpreis:</strong> CHF 0.00 (Inkl. MwSt.) <br />
<strong>Auktion beendet um:</strong> 1970-01-01 01:00:00 <br />
Zuschlagspreis (Inkl. MwSt.)<br />
<span id="maxbid">0.00</span>
"""

# Confirmed real (live, id 7748): the epoch "ended at" sentinel also
# appears on a real, properly catalogued lot (real title, real nonzero
# Startpreis) -- unlike PLACEHOLDER_LOT_PAGE above, which has no real
# content at all. Confirmed (21/21 sampled lots, both live and in the
# existing archive): whenever this sentinel appears, maxbid is always
# exactly equal to Startpreis -- what that means is an open question
# (see winebarrel.py's _EPOCH_SENTINEL comment), so the price is
# withheld even though the wine's own identity is real and kept.
REAL_LOT_WITH_BROKEN_DATE_PAGE = """
<title>Château Mouton Rothschild 1987</title>
<strong>Startpreis:</strong> CHF 245.00 (Inkl. MwSt.) <br />
<strong>Auktion beendet um:</strong> 1970-01-01 01:00:00 <br />
Zuschlagspreis (Inkl. MwSt.)<br />
<span id="maxbid">245.00</span>
"""

LOT_PAGE = """
<title>Nit de Nin Mas d en Cacador 2018</title>
<strong>Land:</strong> Spanien <br />
<strong>Region:</strong> Cataluña / Priorat <br />
<strong>Region:</strong> Cataluña <br />
<strong>Weingut:</strong> <a href="/de/weinauktionen/auktionsarchiv/poi/1667-celler-familia-nin-ortiz">Celler Familia Nin Ortiz</a>
<br />
<strong>Flaschengrösse:</strong> 0.75l (Normalflasche) <br />
<strong>Anzahl Flaschen:</strong> 6 <br />
<strong>Auktions Nummer:</strong> 04183 <br />
<strong>Startpreis:</strong> CHF 1.00 (Inkl. MwSt.) <br />
<strong>Auktion beendet um:</strong> 2024-03-02 09:07:07 <br />
Zuschlagspreis (Inkl. MwSt.)<br />
<span id="maxbid">360.00</span>
"""

# Confirmed real (live, id 7402): a still-OPEN auction's page has no
# "Auktion beendet um" field at all -- "Höchstbietende(r)"/
# "Voraussichtliches Ende" instead -- while maxbid still shows the
# current (non-final) bidding state.
STILL_OPEN_LOT_PAGE = """
<title>Some Open Wine 2020</title>
<strong>Weingut:</strong> <a href="#">Some Producer</a>
<strong>Startpreis:</strong> CHF 5.00 (Inkl. MwSt.) <br />
<strong>Höchstbietende(r):</strong> <br />
<strong>Voraussichtliches Ende:</strong> <br />
<span id="maxbid">5.00</span>
"""


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class FakeGetter:
    """Stand-in for winebarrel._get_with_hard_timeout -- that function
    takes just a URL (no session: every real GET now opens its own,
    see the module docstring), so the fake is keyed purely by URL
    substring, with no session-identity concept to simulate at all.
    A list-valued entry is consumed in order (one entry per call
    matching that key) -- used to simulate a transient failure
    followed by a successful retry. An Exception-valued entry is
    raised instead of returned, simulating session.get() itself
    raising (timeout, connection error)."""

    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        for key, value in self.pages.items():
            if key in url:
                if isinstance(value, list):
                    value = value.pop(0) if value else FakeResponse("")
                if isinstance(value, Exception):
                    raise value
                return value
        return FakeResponse("")


def _page(html):
    return FakeResponse(html)


def _broken_page():
    return FakeResponse(
        '<title>403 - Fehler: 403</title><p>COM_WINEBARREL_ITEM_NOT_LOADED'
        '</p>', status_code=403)


def _patched_getter(pages):
    return patch.object(winebarrel, "_get_with_hard_timeout",
                         new=FakeGetter(pages))


class TestWinebarrel(unittest.TestCase):
    def test_discover_paginates_until_empty_page(self):
        """No "Ende" link on this fixture (end_offset unknown), and the
        first page is short (below PAGE_SIZE) -- a short first page
        with no Ende link is fine, nothing to paginate against."""
        f = WinebarrelFetcher()
        with _patched_getter(
                {"start=0": _page(LIST_PAGE_1), "start=20": _page("")}):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs], ["5372", "5371"])
        self.assertEqual(
            refs[0].url,
            "https://www.winebarrel.ch/de/weinauktionen/auktionsarchiv"
            "/auction/5372")

    def test_discover_raises_on_full_first_page_with_no_end_link(self):
        """A full first page with no "Ende" link at all can't be safely
        bounded by anything -- silently stopping at the next short or
        unreadable page would be exactly the original data-loss bug."""
        f = WinebarrelFetcher()
        with _patched_getter({"start=0": _page(FULL_PAGE_NO_END_LINK)}):
            with self.assertRaises(RuntimeError):
                f.discover(None)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_recovers_an_anomalously_empty_first_page(
            self, _mock_sleep):
        """Review finding, confirmed real: start=0's own retry (via
        _retry_page) only covers a non-200/raised failure -- unlike
        every later page (_fetch_page_ids), it never got the one-by-
        one recovery for a 200 response that simply rendered zero
        items despite a KNOWN nonempty listing (the Ende link itself
        says otherwise). Nothing has been discovered yet at this
        point, so recovering it the same way discover() recovers any
        other page is both safe and necessary."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(EMPTY_PAGE_WITH_END_LINK),
                "limit=1&start=5": _page(
                    '<div data-auctionid="100">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/100">'
                    'Recovered Wine</a></div>'),
                "start=20": _page(""),
                "start=40": _page(TAIL_PAGE),
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs], ["100", "9001"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_raises_when_first_page_recovery_finds_nothing(
            self, _mock_sleep):
        """If the one-by-one recovery for an anomalously empty first
        page also comes up empty, there is still nothing discovered
        yet to lose -- raising here, not silently returning zero
        refs, matches the existing non-200 and no-Ende-link raises
        just above."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(EMPTY_PAGE_WITH_END_LINK),
                # every limit=1 probe in 0..19 falls through to the
                # default (empty, 200) -- none of them recover
                # anything.
        }):
            with self.assertRaises(RuntimeError):
                f.discover(None)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_raises_when_recovery_finds_a_full_page_with_no_end_link(
            self, _mock_sleep):
        """High-severity review finding, confirmed real: the
        full-page-but-no-Ende-link guard used to run BEFORE the
        empty-first-page recovery, against the (always empty, in
        that branch) pre-recovery ids -- so a first page that
        recovers a FULL PAGE_SIZE's worth of ids one at a time, still
        with no Ende link, sailed straight past it and into the main
        loop with no bound at all. Per the module's own confirmed
        finding that a page past a known end repeats its trailing
        ids forever rather than ever going empty, an unbounded
        pagination loop here can run forever instead of terminating;
        raising is the same safe choice as the pre-recovery case,
        since nothing has been discovered yet to lose."""
        f = WinebarrelFetcher()
        # "archiv?start=0", not the bare "start=0" used elsewhere in
        # this file: the latter is also a substring of every
        # "limit=1&start=0" probe URL below, which would wrongly
        # short-circuit that one probe to this same empty response.
        pages = {"archiv?start=0": _page("")}
        for offset in range(PAGE_SIZE):
            pages[f"limit=1&start={offset}"] = _page(
                f'<div data-auctionid="{200 + offset}"></div>')
        with _patched_getter(pages):
            with self.assertRaisesRegex(RuntimeError, "no 'Ende' "
                                                       "pagination link"):
                f.discover(None)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_recovers_an_anomalously_empty_first_page_when_end_offset_is_zero(
            self, _mock_sleep):
        """Review finding, confirmed real: end_offset==0 (the Ende
        link itself asserting the archive's last populated page IS
        page 0) is just as much a KNOWN-nonempty signal as any other
        end_offset value -- a guard requiring end_offset > 0 used to
        skip the whole recovery/raise path for exactly this case,
        silently returning zero refs for the entire archive instead."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(
                    '<a title="Ende" '
                    'href="/de/weinauktionen/auktionsarchiv?start=0" '
                    'class="hasTooltip pagenav">Ende</a>'),
                "limit=1&start=5": _page(
                    '<div data-auctionid="100">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/100">'
                    'Recovered Wine</a></div>'),
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs], ["100"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_recovers_an_anomalously_empty_response_at_the_last_page(
            self, _mock_sleep):
        """Review finding, confirmed real and verified live (2026-12):
        the "Ende" link's own start= value IS the last populated page,
        not one past it (confirmed by fetching that exact live offset
        directly: it returns real content, not an empty terminator --
        every offset past it just repeats the same trailing ids). An
        anomalously empty response AT that exact offset must still get
        the same one-by-one recovery attempt every other page gets,
        not be accepted immediately as genuine end-of-listing."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": _page(TAIL_PAGE),
                "start=40": _page(""),
                # Deliberately NOT "limit=1&start=40" -- that string
                # also contains "start=40", which would collide with
                # (and incorrectly match first against) the plain
                # "start=40" key above in FakeGetter's own substring
                # lookup, exactly like the existing recovery test's
                # choice of 23/31 rather than 20/40 themselves.
                "limit=1&start=45": _page(
                    '<div data-auctionid="9999">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/9999">'
                    'Last Wine</a></div>'),
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "9001", "9999"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_warns_without_raising_when_the_last_page_never_recovers(
            self, _mock_sleep):
        """Unlike the first-page case above, nothing here is safe to
        raise over -- a page deep in a crawl must not abort the whole
        run and discard every ref already found (see the module
        docstring). The shortfall must still be reported, though: the
        old ``start >= end_offset`` comparison would have accepted
        this exact case as unconditionally genuine, with no recovery
        attempt AND no warning at all."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": _page(TAIL_PAGE),
                "start=40": _page(""),
                # every limit=1 probe in 40..59 falls through to the
                # default (empty, 200) -- none of them recover
                # anything.
        }), patch("builtins.print") as mock_print:
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs], ["5372", "5371", "9001"])
        # Specifically (40, 0), not just any warning -- page 0 here
        # already triggers its own unrelated shortfall (2 ids, below
        # PAGE_SIZE), so asserting a warning exists at all would pass
        # even without this fix. (40, 0) only appears once the old
        # ``start < end_offset`` (strict) check in discover()'s own
        # shortfall logic becomes ``<=``.
        self.assertTrue(any("(40, 0)" in str(call)
                            for call in mock_print.call_args_list))

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_retries_a_transient_failure(self, _mock_sleep):
        """A page that fails once (non-200) then succeeds on retry must
        not be mistaken for the end of the listing."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": [_broken_page(), _page(
                    '<div data-auctionid="7502">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/7502">'
                    'Some Wine</a></div>')],
                "start=40": _page(TAIL_PAGE),
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "7502", "9001"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_recovers_a_persistently_broken_page_item_by_item(
            self, _mock_sleep):
        """Confirmed real, live (2026-12): a page can 403 persistently
        at the normal page size (Joomla's own
        "COM_WINEBARREL_ITEM_NOT_LOADED"), never recovering on retry,
        yet still be readable item by item (limit=1) -- see the module
        docstring on why ``limit`` only sticks when every request on a
        session (including the first) has asked for it; each one-by-one
        probe here gets its own call, trivially satisfying that. Must
        still go on to read the listing's own known-last page
        afterwards."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": [_broken_page(), _broken_page(), _broken_page()],
                "start=40": _page(TAIL_PAGE),
                # The specific offsets that actually carry a real id in
                # the broken 20-item page (start=20..39) -- every other
                # offset in that range falls through to the default
                # (empty, status 200), matching how a sparsely-populated
                # gap reads live.
                "limit=1&start=23": _page(
                    '<div data-auctionid="8001">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/8001">'
                    'Gap Wine A</a></div>'),
                "limit=1&start=31": _page(
                    '<div data-auctionid="8002">'
                    '<a href="/de/weinauktionen/auktionsarchiv/auction/8002">'
                    'Gap Wine B</a></div>'),
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "8001", "8002", "9001"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_warns_but_does_not_raise_on_a_residual_shortfall(
            self, _mock_sleep):
        """Confirmed real, live: a small number of individual offsets can
        still 403 even item by item, with no further recovery path
        through the listing at all. Must not raise over this
        (discover() returning at all is what lets the rest of this
        run's finds be persisted) -- the shortfall is surfaced as a
        warning instead."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": [_broken_page(), _broken_page(), _broken_page()],
                "start=40": _page(TAIL_PAGE),
                # every limit=1 probe in this range falls through to the
                # default (empty, 200) -- none of them recover anything.
        }), patch("builtins.print") as mock_print:
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "9001"])
        self.assertTrue(any("##[warning]" in str(call)
                            for call in mock_print.call_args_list))

    def test_discover_does_not_warn_about_the_normal_partial_last_page(
            self):
        """Review finding, confirmed real: a partial final page (fewer
        than PAGE_SIZE ids) that reads successfully on the first try
        is the normal, expected shape of pagination whenever the
        archive's total isn't an exact multiple of PAGE_SIZE -- not an
        anomaly, and must not fire the shortfall warning on every
        single healthy run."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(FULL_PAGE_WITH_END_LINK),
                "start=20": _page(TAIL_PAGE),
        }), patch("builtins.print") as mock_print:
            refs = f.discover(None)
        self.assertEqual(len(refs), 21)
        self.assertEqual(refs[-1].auction_id, "9001")
        self.assertFalse(any("##[warning]" in str(call)
                             for call in mock_print.call_args_list))

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_raises_on_an_empty_first_page_with_no_end_link(
            self, _mock_sleep):
        """Review finding, confirmed real: a zero-id, non-full first
        page with no 'Ende' link at all used to fall through every
        guard (the full-page check doesn't apply, and the one-by-one
        recovery was gated on end_offset being known) and silently
        return [] for the whole archive -- indistinguishable from a
        block/maintenance page that happens to omit the pagination
        control too."""
        f = WinebarrelFetcher()
        with _patched_getter({"start=0": _page("")}):
            with self.assertRaisesRegex(RuntimeError, "no 'Ende' "
                                                       "pagination link"):
                f.discover(None)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_raises_when_the_very_first_page_is_unreadable(
            self, _mock_sleep):
        """Nothing has been discovered yet at this point, so failing
        loud is safe -- unlike a page deep in the crawl (see above),
        there is nothing a raise here would cause to be lost."""
        f = WinebarrelFetcher()
        with _patched_getter({"start=0": [
                _broken_page(), _broken_page(), _broken_page()]}):
            with self.assertRaises(RuntimeError):
                f.discover(None)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_tolerates_get_raising_mid_crawl(self, _mock_sleep):
        """A raised timeout/connection error from the underlying GET
        must be treated the same as a non-200 response -- not
        propagate past discover() and abort the whole run, discarding
        every ref already found (see the module docstring)."""
        f = WinebarrelFetcher()
        with _patched_getter({
                "start=0": _page(LIST_PAGE_1_WITH_END_LINK),
                "start=20": ConnectionError("boom"),
                "start=40": _page(TAIL_PAGE),
                # every limit=1 probe in this range also fails/finds
                # nothing (falls through to the default, empty, 200).
        }):
            refs = f.discover(None)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "9001"])

    def test_fetch_extracts_lot_fields(self):
        """Confirmed real case (auction 4183): the Region label appears
        twice (specific then broad) -- the first, more specific value
        wins. Weingut's value sits inside a nested <a> tag, not plain
        text after </strong>, so it needs its own pattern."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "4183",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/4183")
        with _patched_getter({"auction/4183": _page(LOT_PAGE)}):
            result = f.fetch(None, ref)
        lot = result.data["lots"][0]
        self.assertEqual(lot["wine"], "Nit de Nin Mas d en Cacador 2018")
        self.assertEqual(lot["producer"], "Celler Familia Nin Ortiz")
        self.assertEqual(lot["region"], "Cataluña / Priorat")
        self.assertEqual(lot["quantity"], "6")
        self.assertEqual(lot["bottle_size_dl"], 7.5)
        self.assertEqual(lot["hammer_price"], 360.0)
        self.assertEqual(lot["sold"], 1)
        self.assertEqual(lot["auction_end"], "2024-03-02")

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_fetch_raises_on_non_200_detail_page(self, _mock_sleep):
        """A non-200 detail page must not be silently treated as an
        empty/unsold lot -- raising here is safe (isolated per ref by
        data/orchestrate.py's run_provider, which skips and retries just
        this one id on a future run, unlike a raise from discover())."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "1",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/1")
        with _patched_getter({"auction/1": _broken_page()}):
            with self.assertRaises(RuntimeError):
                f.fetch(None, ref)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_fetch_raises_when_get_itself_raises(self, _mock_sleep):
        """A network-level exception from the underlying GET (timeout,
        connection error) must be converted to RuntimeError, not left
        to propagate as some other type -- data/orchestrate.py's
        run_provider only catches RuntimeError around a fetch() call,
        and any other exception type aborts the whole provider run."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "1",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/1")
        with _patched_getter({"auction/1": ConnectionError("boom")}):
            with self.assertRaises(RuntimeError):
                f.fetch(None, ref)

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_fetch_retries_a_transient_failure(self, _mock_sleep):
        """A detail-page GET that fails once (non-200) then succeeds on
        retry must not be treated as a permanent failure -- see
        _get_retrying, shared by discover()'s own page-fetch retry."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "4183",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/4183")
        with _patched_getter(
                {"auction/4183": [_broken_page(), _page(LOT_PAGE)]}):
            result = f.fetch(None, ref)
        self.assertEqual(
            result.data["lots"][0]["wine"],
            "Nit de Nin Mas d en Cacador 2018")

    def test_fetch_returns_no_lot_for_a_still_open_auction(self):
        """Confirmed real (live, id 7402): a still-open auction's page
        has no "Auktion beendet um" field at all -- its maxbid is just
        the current bidding state, not a final price. Returning no lot
        (rather than one with a null price) means
        data/orchestrate.py's _is_valid treats it as not-ready-yet and
        retries it on a future run instead of marking it fetched."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "7402",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/7402")
        with _patched_getter({"auction/7402": _page(STILL_OPEN_LOT_PAGE)}):
            result = f.fetch(None, ref)
        self.assertEqual(result.data["lots"], [])

    def test_fetch_stores_placeholder_record_once_with_no_price(self):
        """Confirmed real (live, id 6099): a soft-404 with no real detail
        content at all (Joomla's generic site title, CHF 0.00) -- never
        a real sale, whatever the epoch "ended at" date might suggest.
        Stored once (not an empty lots list like the still-open case
        above): it will never resolve into something real to retry
        for, so there's no reason to keep re-fetching it forever."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "6099",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/6099")
        with _patched_getter({"auction/6099": _page(PLACEHOLDER_LOT_PAGE)}):
            result = f.fetch(None, ref)
        lot = result.data["lots"][0]
        self.assertIsNone(lot["wine"])
        self.assertIsNone(lot["hammer_price"])
        self.assertEqual(lot["sold"], 0)
        self.assertIsNone(lot["auction_end"])
        self.assertIsNone(lot["raw_start_price"])
        self.assertIsNone(lot["raw_max_bid"])
        self.assertIsNone(lot["raw_auction_end"])

    def test_fetch_drops_price_but_keeps_identity_for_broken_date_lot(self):
        """Confirmed real (live, id 7748): the epoch "ended at" sentinel
        also appears on real, properly catalogued lots -- confirmed
        (21/21 sampled, live and in the existing archive) that maxbid
        always exactly equals Startpreis whenever it does, though what
        that equality means is an open question (see winebarrel.py's
        _EPOCH_SENTINEL comment). The price is withheld either way, but
        the wine's own catalogue identity is real and kept -- unlike the
        true placeholder case above, which has nothing real at all."""
        f = WinebarrelFetcher()
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "7748",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/7748")
        with _patched_getter(
                {"auction/7748": _page(REAL_LOT_WITH_BROKEN_DATE_PAGE)}):
            result = f.fetch(None, ref)
        lot = result.data["lots"][0]
        self.assertEqual(lot["wine"], "Château Mouton Rothschild 1987")
        self.assertIsNone(lot["hammer_price"])
        self.assertEqual(lot["sold"], 0)
        self.assertIsNone(lot["auction_end"])
        # Confirmed-open question (see module docstring): whether this
        # should actually count as a real, zero-competing-bid sale is
        # NOT settled -- so the raw figures are kept, not discarded,
        # for a later pass to reconsider without re-fetching.
        self.assertEqual(lot["raw_start_price"], "CHF 245.00 (Inkl. MwSt.)")
        self.assertEqual(lot["raw_max_bid"], "245.00")
        self.assertEqual(lot["raw_auction_end"], "1970-01-01")


if __name__ == "__main__":
    unittest.main()

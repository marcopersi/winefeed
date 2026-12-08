import unittest
from unittest.mock import patch

from ingest.fetchers.winebarrel import WinebarrelFetcher

LIST_PAGE_1 = """
<div id="auctionItem1" data-position="1" data-auctionid="5372">
    <a href="/de/weinauktionen/auktionsarchiv/auction/5372">Château Mouton Rothschild 1986</a>
</div>
<div id="auctionItem2" data-position="2" data-auctionid="5371">
    <a href="/de/weinauktionen/auktionsarchiv/auction/5371">Something Else</a>
</div>
"""

# Same as LIST_PAGE_1 but with the pagination control's own "Ende" link,
# confirmed real on the live site -- used to test the retry-before-
# trusting-an-empty-page behaviour, which needs this to know the
# listing's real end offset.
LIST_PAGE_1_WITH_END_LINK = LIST_PAGE_1 + """
<a title="Ende" href="/de/weinauktionen/auktionsarchiv?start=40"
   class="hasTooltip pagenav">Ende</a>
"""

LIST_PAGE_2 = """
<div data-auctionid="7502">
    <a href="/de/weinauktionen/auktionsarchiv/auction/7502">Some Wine</a>
</div>
"""

PLACEHOLDER_LOT_PAGE = """
<title></title>
<strong>Startpreis:</strong> CHF 0.00 (Inkl. MwSt.) <br />
<strong>Auktion beendet um:</strong> 1970-01-01 01:00:00 <br />
Zuschlagspreis (Inkl. MwSt.)<br />
<span id="maxbid">0.00</span>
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

UNSOLD_LOT_PAGE = """
<title>Some Unsold Wine 2010</title>
<strong>Weingut:</strong> <a href="#">Some Producer</a>
<strong>Anzahl Flaschen:</strong> 1 <br />
<strong>Startpreis:</strong> CHF 50.00 (Inkl. MwSt.) <br />
"""


class FakeResponse:
    def __init__(self, text):
        self.text = text


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        for key, value in self.pages.items():
            if key in url:
                # A list of pages for one key is consumed in order (one
                # entry per call matching that key) -- used to simulate
                # a transient empty page followed by a successful retry,
                # same pattern as test_drouot_template.py's FakeSession.
                if isinstance(value, list):
                    return FakeResponse(value.pop(0) if value else "")
                return FakeResponse(value)
        return FakeResponse("")


class TestWinebarrel(unittest.TestCase):
    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_paginates_until_empty_page(self, _mock_sleep):
        """No "Ende" link on this fixture (end_offset unknown) -- an
        empty page is still retried, but since there's no known end to
        compare against, it's accepted as genuine end of listing once
        retries are exhausted rather than raising."""
        f = WinebarrelFetcher()
        session = FakeSession({"start=0": LIST_PAGE_1, "start=20": ""})
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs], ["5372", "5371"])
        self.assertEqual(
            refs[0].url,
            "https://www.winebarrel.ch/de/weinauktionen/auktionsarchiv"
            "/auction/5372")

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_retries_a_transient_empty_page(self, _mock_sleep):
        """Confirmed real, live 2026-12: a single offset deep in the
        ~7680-item archive occasionally returns zero auction cards even
        though the listing's own pagination control ("Ende" link) says
        it continues well past it -- a re-fetch moments later returns
        the normal page. Must retry, not treat it as the end."""
        f = WinebarrelFetcher()
        session = FakeSession({
            "start=0": LIST_PAGE_1_WITH_END_LINK,
            "start=20": ["", LIST_PAGE_2],
            "start=40": "",
        })
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs],
                         ["5372", "5371", "7502"])

    @patch("ingest.fetchers.winebarrel.time.sleep")
    def test_discover_raises_when_empty_page_persists_before_known_end(
            self, _mock_sleep):
        """An empty page that NEVER recovers, while the listing's own
        pagination says real items continue past it, must fail loud --
        silently stopping there would be exactly the data-loss bug this
        retry exists to prevent."""
        f = WinebarrelFetcher()
        session = FakeSession({
            "start=0": LIST_PAGE_1_WITH_END_LINK, "start=20": "",
        })
        with self.assertRaises(RuntimeError):
            f.discover(session)

    def test_fetch_extracts_lot_fields(self):
        """Confirmed real case (auction 4183): the Region label appears
        twice (specific then broad) -- the first, more specific value
        wins. Weingut's value sits inside a nested <a> tag, not plain
        text after </strong>, so it needs its own pattern."""
        f = WinebarrelFetcher()
        session = FakeSession({"auction/4183": LOT_PAGE})
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "4183",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/4183")
        result = f.fetch(session, ref)
        lot = result.data["lots"][0]
        self.assertEqual(lot["wine"], "Nit de Nin Mas d en Cacador 2018")
        self.assertEqual(lot["producer"], "Celler Familia Nin Ortiz")
        self.assertEqual(lot["region"], "Cataluña / Priorat")
        self.assertEqual(lot["quantity"], "6")
        self.assertEqual(lot["bottle_size_dl"], 7.5)
        self.assertEqual(lot["hammer_price"], 360.0)
        self.assertEqual(lot["sold"], 1)
        self.assertEqual(lot["auction_end"], "2024-03-02")

    def test_fetch_unsold_lot_has_no_hammer_price(self):
        f = WinebarrelFetcher()
        session = FakeSession({"auction/1": UNSOLD_LOT_PAGE})
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "1",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/1")
        result = f.fetch(session, ref)
        lot = result.data["lots"][0]
        self.assertIsNone(lot["hammer_price"])
        self.assertEqual(lot["sold"], 0)

    def test_fetch_drops_epoch_placeholder_record(self):
        """Confirmed real (live, id 6099): a degenerate record with no
        product name, a CHF 0.00 "Zuschlagspreis" and the literal epoch
        sentinel as its "ended at" date -- never a real sale."""
        f = WinebarrelFetcher()
        session = FakeSession({"auction/6099": PLACEHOLDER_LOT_PAGE})
        from ingest.models import AuctionRef
        ref = AuctionRef("winebarrel", "6099",
                         url="https://www.winebarrel.ch/de/weinauktionen"
                             "/auktionsarchiv/auction/6099")
        result = f.fetch(session, ref)
        lot = result.data["lots"][0]
        self.assertIsNone(lot["hammer_price"])
        self.assertEqual(lot["sold"], 0)
        self.assertIsNone(lot["auction_end"])


if __name__ == "__main__":
    unittest.main()

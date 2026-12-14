# pylint: disable=too-many-public-methods
# -- TestBeschCannes alone covers discover()'s pagination/fail-loud paths
# and fetch()'s many distinct deferral/raise conditions; one test method
# per condition, same convention already used in test_loader_roundtrip.py.
import datetime
import unittest
from unittest.mock import patch

from ingest.fetchers.beschcannes import BeschCannesFetcher, _vintage
from ingest.fetchers.dobiaschofsky import (
    DobiaschofskyFetcher, fetch_current_wine_catalog, fetch_lot_detail,
    fetch_results, resolve_current_auction_id, resolve_results_index)
from ingest.models import AuctionRef


def _patched_sleep(test_method):
    return patch("ingest.fetchers.beschcannes.time.sleep")(test_method)


def _patched_dobias_sleep(test_method):
    return patch("ingest.fetchers.dobiaschofsky.time.sleep")(test_method)

BESCH_LIST = ('<a href="/auctions/408-grands-vins-alcools">x</a>'
              '<a href="/auctions/407-grands-vins-alcools">y</a>'
              '<a href="/auctions/408-dup">z</a>')


def _besch_card(lot_no="401", hammer="Sold 2 650 €",
                 estimate="1 000 € / 1 500 €", url="/en-lots/88069"):
    return (
        f'<div class="shop-item"><div class="thumbnail">'
        f'<a href="{url}" class="shop-item-image"><img alt="Lot : {lot_no}">'
        f'</a><span class="result">{hammer}</span></div>'
        f'<div class="shop-item-summary">'
        f'<h2 class="title-product">Lot : n° {lot_no}</h2>'
        f'<div class="shop-item-price">{estimate}</div></div></div>')


def _besch_page(title, cards, pagination="", sale_date="12/29/25"):
    date_html = (f"<p>Sale on {sale_date} at 10H30</p>"
                 if sale_date else "")
    return (f"<html><head><title>{title}</title></head><body>"
            f"{''.join(cards)}{pagination}{date_html}</body></html>")


def _pagination(last_page):
    links = "".join(f'<a class="page-link">{n}</a>'
                     for n in range(1, last_page + 1))
    return f'<ul class="pagination">{links}</ul>'


BESCH_PAGE = _besch_page("Grands vins &amp; alcools • Besch Cannes Auction •",
                          [_besch_card()])

BESCH_DETAIL = (
    '<p> 1 Bouteille CHAMPAGNE BRUT "DOM PERIGNON RESERVE DE L\'ABBAYE" '
    'Année : 1973 Appellation : Moët et Chandon</p>')

DOBIAS_PAGE = (
    '<form action="/d346-A129-12550-DOMAINE-DE-LA-ROMANEE-Romanee-Conti-'
    'Grand-Cru-1986.html">'
    '<div class="DIV7114treffereiner2 gridtextheightHighlights">'
    '<h3>DOMAINE DE LA ROMANEE</h3><p>Romanee Conti, Grand Cru</p></div>'
    '<div class="DIV7114treffereiner2 gridtextheight2Highlights">'
    'Zuschlag CHF 10\'000</div></form>')


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.content = b""
        self.status_code = status_code
        self.encoding = None

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, pages):
        self._pages = pages
        self.responses = []

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        for key, text in self._pages.items():
            if key in url:
                resp = FakeResponse(text)
                self.responses.append(resp)
                return resp
        resp = FakeResponse("", status_code=404)
        self.responses.append(resp)
        return resp


class TestBeschCannes(unittest.TestCase):
    def test_discover_dedupes(self):
        f = BeschCannesFetcher()

        class PagedSession:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                if "page=1" in url:
                    return FakeResponse(BESCH_LIST)
                return FakeResponse("")  # page 2: genuinely empty, real end

        refs = f.discover(PagedSession())
        self.assertEqual([r.auction_id for r in refs], ["408", "407"])

    def test_discover_follows_pagination_across_pages(self):
        """Confirmed real bug (Phase-2 audit, 2026-11-25): the listing is
        paginated (``?page=N``) 26 pages deep on the real site, but this
        used to only ever read page 1 -- 108+ older auctions were never
        fetched despite being fully available via later pages."""
        f = BeschCannesFetcher()

        class PagedSession:
            def __init__(self):
                self.urls = []

            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                self.urls.append(url)
                if "page=1" in url:
                    return FakeResponse(
                        '<a href="/auctions/408-x">x</a>'
                        '<a href="/auctions/407-x">y</a>')
                if "page=2" in url:
                    return FakeResponse('<a href="/auctions/6-x">z</a>')
                return FakeResponse("")  # page 3+: no new links, stop

        session = PagedSession()
        refs = f.discover(session)
        self.assertEqual([r.auction_id for r in refs],
                         ["408", "407", "6"])
        # Stopped at the first empty page, not after a fixed page count.
        self.assertEqual(len(session.urls), 3)

    def test_discover_raises_when_page_1_has_no_links_at_all(self):
        """A block/challenge page or a markup change would otherwise
        silently return an empty list -- indistinguishable from
        genuinely zero auctions ever existing. Nothing discovered yet
        to lose, so raising here is safe."""
        f = BeschCannesFetcher()
        with self.assertRaises(RuntimeError):
            f.discover(FakeSession({"past-auctions": "<html></html>"}))

    @_patched_sleep
    def test_discover_raises_when_a_later_page_is_unreadable(
            self, _mock_sleep):
        """Confirmed real review finding: a genuine transport/server
        failure on page 2+ used to just `break`, silently returning
        only the earlier pages as a successful discovery -- omitting
        however many older auctions the remaining pages hold, with no
        error of any kind. Confirmed live (2026-12-10) that a page past
        the listing's real end always answers with a clean 200 and zero
        links, never a non-200 -- so exhausting retries on any page is
        never how this listing says "that's everything"."""
        f = BeschCannesFetcher()

        class PagedSession:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                if "page=1" in url:
                    return FakeResponse('<a href="/auctions/408-x">x</a>')
                return FakeResponse("", status_code=500)

        with self.assertRaisesRegex(RuntimeError, "listing page 2 never "
                                                    "returned a readable "
                                                    "response"):
            f.discover(PagedSession())

    @_patched_sleep
    def test_discover_raises_when_page_1_itself_is_unreadable(
            self, _mock_sleep):
        """Dedicated coverage for page 1 specifically: the non-200
        branch above is now one unconditional raise for every page,
        not a page-1-only special case -- this confirms page 1 is
        still covered by it, not just page 2+."""
        f = BeschCannesFetcher()

        class AlwaysFails:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse("", status_code=500)

        with self.assertRaisesRegex(RuntimeError, "listing page 1 never "
                                                    "returned a readable "
                                                    "response"):
            f.discover(AlwaysFails())

    def test_discover_raises_when_a_later_page_repeats_already_seen_ids(
            self):
        """A page that comes back non-empty but with nothing NEW in it
        (e.g. ?page=N quietly re-serving an earlier page's content, the
        same risk already confirmed real on this site's lot-listing
        side -- see fetch()'s own repeated-lot check) looks exactly
        like reaching the end to a check that only counts NEW ids --
        it must be told apart from a genuinely empty page, confirmed
        live to have zero links on it at all, not a page full of ids
        already seen."""
        f = BeschCannesFetcher()

        class PagedSession:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                if "page=1" in url:
                    return FakeResponse('<a href="/auctions/408-x">x</a>')
                # page 2+: repeats page 1's own link, not actually empty
                return FakeResponse('<a href="/auctions/408-x">x</a>')

        with self.assertRaisesRegex(RuntimeError, "repeated only auction "
                                                    "ids already seen"):
            f.discover(PagedSession())

    def test_fetch_extracts_lots(self):
        f = BeschCannesFetcher()
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        result = f.fetch(FakeSession({"auctions/408-x": BESCH_PAGE,
                                      "en-lots/88069": BESCH_DETAIL}), ref)
        self.assertEqual(result.data["auction"]["id"], "408")
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_no"], "401")
        self.assertEqual(lot["lot_id"], "88069")
        self.assertEqual(lot["adjuge"], 2650.0)
        self.assertEqual(lot["estimate"], [1000.0, 1500.0])
        self.assertEqual(lot["appellation"], "DOM PERIGNON RESERVE DE L'ABBAYE")
        self.assertEqual(lot["vintage"], "1973")

    def test_fetch_captures_the_sale_date(self):
        """Confirmed live on both upcoming and long-completed sales,
        wine and non-wine alike: the page's own body text reads
        "<title> on M/D/YY at <time>"."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(url="/en-lots/1")], sale_date="6/15/19")
        result = f.fetch(FakeSession({"auctions/408-x": page,
                                      "en-lots/1": BESCH_DETAIL}),
                         AuctionRef("besch-cannes", "408",
                                    url="https://www.cannesauction.com"
                                        "/auctions/408-x"))
        self.assertEqual(result.data["auction"]["date"], "2019-06-15")

    @_patched_sleep
    def test_fetch_defers_a_sale_less_than_a_week_old(self, _mock_sleep):
        """A sale fetched right after it happens may still be getting
        its results entered lot by lot -- archiving it now would be
        permanent, since the manifest never retries an id once
        fetched."""
        f = BeschCannesFetcher()
        recent = datetime.date.today() - datetime.timedelta(days=2)
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card()],
            sale_date=f"{recent.month}/{recent.day}/{recent.year}")
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "less than a week old"):
            f.fetch(FakeSession({"auctions/408-x": page,
                                  "en-lots/88069": BESCH_DETAIL}), ref)

    def test_fetch_defers_a_sale_with_no_posted_results_at_all(self):
        """A sale with real lots but not one posted result is far more
        likely "fetched before results were entered" than "every lot
        went unsold" -- archiving it now would be permanent. Bounded
        to young sales (see test below) -- this one is 10 days old,
        well inside that window."""
        f = BeschCannesFetcher()
        recent = datetime.date.today() - datetime.timedelta(days=10)
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(hammer=""), _besch_card(hammer="", url="/en-lots/2")],
            sale_date=f"{recent.month}/{recent.day}/{recent.year}")
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "not one has a posted "
                                                   "result"):
            f.fetch(FakeSession({"auctions/408-x": page,
                                  "en-lots/88069": BESCH_DETAIL,
                                  "en-lots/2": BESCH_DETAIL}), ref)

    def test_fetch_archives_an_old_all_unsold_sale(self):
        """Confirmed live: id 348's dated backup (212 lots, 0 sold) is
        over 3 years old and genuinely, permanently all-unsold -- an
        unbounded version of the deferral above would defer a sale
        like it every single run, forever, and never archive it."""
        f = BeschCannesFetcher()
        old = datetime.date.today() - datetime.timedelta(days=365)
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(hammer="")],
            sale_date=f"{old.month}/{old.day}/{old.year}")
        ref = AuctionRef("besch-cannes", "348",
                         url="https://www.cannesauction.com/auctions/348-x")
        result = f.fetch(FakeSession({"auctions/348-x": page,
                                      "en-lots/88069": BESCH_DETAIL}), ref)
        self.assertEqual(len(result.data["lots"]), 1)

    def test_fetch_raises_when_a_page_is_short_before_the_last_page(self):
        """Not just an empty page -- a page returning FEWER cards than
        the first page, while not yet the listing's own last page, is
        the same truncation, just partial instead of total."""
        f = BeschCannesFetcher()
        page1 = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(lot_no="1", url="/en-lots/1"),
             _besch_card(lot_no="2", url="/en-lots/2")],
            pagination=_pagination(3))
        short_page2 = _besch_page(
            "x", [_besch_card(lot_no="3", url="/en-lots/3")])
        ref = AuctionRef("besch-cannes", "400",
                         url="https://www.cannesauction.com/auctions/400-x")
        with self.assertRaisesRegex(RuntimeError, "expected lot cards"):
            f.fetch(FakeSession({
                "auctions/400-x?page=2": short_page2,
                "auctions/400-x": page1,
                "en-lots/1": BESCH_DETAIL, "en-lots/2": BESCH_DETAIL,
                "en-lots/3": BESCH_DETAIL,
            }), ref)

    def test_fetch_raises_when_cards_exist_but_no_date_is_found(self):
        """Confirmed live across all 79 ids with a known-complete,
        non-empty dated archive: a sale with real lots always has a
        date on its own page -- a missing one means something
        unexpected, not a sale that genuinely has no date."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card()], sale_date=None)
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "no sale date"):
            f.fetch(FakeSession({"auctions/408-x": page,
                                  "en-lots/88069": BESCH_DETAIL}), ref)

    def test_fetch_raises_when_a_single_page_repeats_a_lot_url(self):
        """The cross-page overlap check only compares pages against
        each other -- a duplicate (or missing-link) card within ONE
        page needs its own check."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(lot_no="1", url="/en-lots/1"),
             _besch_card(lot_no="2", url="/en-lots/1")])
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "distinct lot URLs"):
            f.fetch(FakeSession({"auctions/408-x": page,
                                  "en-lots/1": BESCH_DETAIL}), ref)

    def test_fetch_raises_fast_when_the_first_page_has_no_description(self):
        """Checked BEFORE spending a detail request on every remaining
        lot: a non-wine full-path sale the denylist misses (confirmed
        live: e.g. id 198, a casino-memorabilia sale with no denylist
        word in its title) and a wine sale broken by a markup change
        look the same here -- either way, not one of page 1's own
        lots coming back with a description is a cheap, early signal
        not worth hundreds more detail requests to confirm."""
        f = BeschCannesFetcher()
        cards = [_besch_card(lot_no=str(i), url=f"/en-lots/{i}")
                 for i in range(1, 6)]
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •", cards)
        session_data = {"auctions/408-x": page}
        for i in range(1, 6):
            session_data[f"en-lots/{i}"] = "<p>no matching paragraph</p>"
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "came back with a "
                                                   "description"):
            f.fetch(FakeSession(session_data), ref)

    def test_fetch_raises_when_a_later_page_has_no_description(self):
        """Page 1 alone isn't enough -- a markup change (or a
        non-wine sale) affecting only a LATER page needs the final,
        whole-sale check, since the fast page-1-only check above
        would miss it."""
        f = BeschCannesFetcher()
        page1_cards = [_besch_card(lot_no=str(i), url=f"/en-lots/{i}")
                       for i in range(1, 6)]
        page1 = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            page1_cards, pagination=_pagination(2))
        page2_cards = [_besch_card(lot_no=str(i), url=f"/en-lots/{i}",
                                    hammer=f"Sold {i} €")
                       for i in range(6, 11)]
        page2 = _besch_page("x", page2_cards)
        session_data = {"auctions/408-x?page=2": page2,
                         "auctions/408-x": page1}
        for i in range(1, 6):
            session_data[f"en-lots/{i}"] = BESCH_DETAIL
        for i in range(6, 11):
            session_data[f"en-lots/{i}"] = "<p>no matching paragraph</p>"
        ref = AuctionRef("besch-cannes", "408",
                         url="https://www.cannesauction.com/auctions/408-x")
        with self.assertRaisesRegex(RuntimeError, "came back with no "
                                                   "description at all"):
            f.fetch(FakeSession(session_data), ref)

    def test_fetch_skips_a_known_non_wine_sale_cheaply(self):
        """Confirmed real bug: a jewellery/art/car/... sale got swept up
        by the same card scraping used for wine, with no category
        check at all (id 197, a musical-automaton auction, archived 4
        lots with full descriptions). Now skipped as soon as the
        auction's own <title> names a known non-wine category -- at
        the cost of a single page-1 request, no pagination, no detail
        fetch for any lot."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Importants diamants, bijoux signés • Besch Cannes Auction •",
            [_besch_card()])

        class CountingSession:
            def __init__(self):
                self.calls = 0

            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                self.calls += 1
                return FakeResponse(page)

        session = CountingSession()
        ref = AuctionRef("besch-cannes", "410",
                         url="https://www.cannesauction.com/auctions/410-x")
        result = f.fetch(session, ref)
        self.assertEqual(result.data["lots"], [])
        self.assertEqual(session.calls, 1)

    def test_fetch_does_not_skip_a_wine_sale_sharing_denylist_wording(self):
        """A hypothetical title matching BOTH the denylist and the
        wine override must stay on the full path, not be guessed away
        -- this house's own vocabulary is not disjoint between its
        wine and non-wine sales (id 250, "Charity's vineyard day - 8th
        wine auction", is a REAL title that names a charity/estate
        theme without any current denylist word; this test's title is
        a synthetic worst case for the override mechanism itself, not
        a live-confirmed collision with the current, trimmed
        denylist)."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Diamants de la Succession wine auction gala • "
            "Besch Cannes Auction •",
            [_besch_card(url="/en-lots/1")])
        result = f.fetch(FakeSession({"auctions/250-x": page,
                                      "en-lots/1": BESCH_DETAIL}),
                         AuctionRef("besch-cannes", "250",
                                    url="https://www.cannesauction.com"
                                        "/auctions/250-x"))
        self.assertEqual(len(result.data["lots"]), 1)

    def test_fetch_raises_when_a_page_repeats_an_earlier_lot(self):
        """?page=N quietly re-serving an earlier page's content would
        otherwise archive the same lots twice -- just as wrong as
        losing them, and easy to miss since the fetch still
        "succeeds"."""
        f = BeschCannesFetcher()
        page1 = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(lot_no="1", url="/en-lots/1")],
            pagination=_pagination(2))
        ref = AuctionRef("besch-cannes", "400",
                         url="https://www.cannesauction.com/auctions/400-x")
        with self.assertRaisesRegex(RuntimeError,
                                     "repeated a lot already seen"):
            f.fetch(FakeSession({
                "auctions/400-x?page=2": page1,  # repeats page 1's lot
                "auctions/400-x": page1,
                "en-lots/1": BESCH_DETAIL,
            }), ref)

    @_patched_sleep
    def test_fetch_raises_when_a_lot_detail_page_is_unreadable(
            self, _mock_sleep):
        """Archiving a lot with no name/vintage because its detail page
        failed would get the whole sale marked fetched and never
        retried. Deferring the sale costs nothing lost, since nothing
        has been archived for it yet."""
        f = BeschCannesFetcher()
        page = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(url="/en-lots/missing")])
        ref = AuctionRef("besch-cannes", "400",
                         url="https://www.cannesauction.com/auctions/400-x")
        with self.assertRaises(RuntimeError):
            f.fetch(FakeSession({"auctions/400-x": page}), ref)

    def test_fetch_follows_pagination_to_the_listings_own_last_page(self):
        """Confirmed real, severe bug: the auction's OWN lot listing is
        itself paginated (fixed page size, confirmed live), and this
        used to only ever read page 1 -- one real auction (id 400) had
        33 list pages (~792 lots); only the first 24 were ever
        captured, a ~97% loss, with no error of any kind."""
        f = BeschCannesFetcher()
        page1 = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(lot_no="1", url="/en-lots/1")],
            pagination=_pagination(3))
        page2 = _besch_page("x", [_besch_card(lot_no="2", url="/en-lots/2")])
        page3 = _besch_page("x", [_besch_card(lot_no="3", url="/en-lots/3")])
        ref = AuctionRef("besch-cannes", "400",
                         url="https://www.cannesauction.com/auctions/400-x")
        result = f.fetch(FakeSession({
            "auctions/400-x?page=2": page2,
            "auctions/400-x?page=3": page3,
            "auctions/400-x": page1,
            "en-lots/1": "<p></p>", "en-lots/2": "<p></p>",
            "en-lots/3": "<p></p>",
        }), ref)
        self.assertEqual([lot["lot_no"] for lot in result.data["lots"]],
                         ["1", "2", "3"])

    def test_fetch_raises_when_a_page_before_the_last_has_no_cards(self):
        """The listing's own pagination control says how many pages
        there really are -- a page short of that returning no cards is
        the same "quietly stop early" bug already fixed for
        winebarrel/koppe, not a sign the auction genuinely ended
        there."""
        f = BeschCannesFetcher()
        page1 = _besch_page(
            "Grands vins &amp; alcools • Besch Cannes Auction •",
            [_besch_card(lot_no="1", url="/en-lots/1")],
            pagination=_pagination(3))
        page3 = _besch_page("x", [_besch_card(lot_no="3", url="/en-lots/3")])
        ref = AuctionRef("besch-cannes", "400",
                         url="https://www.cannesauction.com/auctions/400-x")
        with self.assertRaisesRegex(RuntimeError, "expected lot cards"):
            f.fetch(FakeSession({
                "auctions/400-x?page=2": "<html></html>",
                "auctions/400-x?page=3": page3,
                "auctions/400-x": page1,
                "en-lots/1": BESCH_DETAIL, "en-lots/3": BESCH_DETAIL,
            }), ref)

    @_patched_sleep
    def test_fetch_raises_when_the_auction_page_is_unreadable(self, _mock_sleep):
        f = BeschCannesFetcher()
        ref = AuctionRef("besch-cannes", "999",
                         url="https://www.cannesauction.com/auctions/999-x")
        with self.assertRaises(RuntimeError):
            f.fetch(FakeSession({}), ref)


class TestBeschCannesVintage(unittest.TestCase):
    def test_reads_only_the_first_field_in_a_bundled_lot(self):
        """Confirmed live (auction 400, lot 1704): a lot can bundle two
        different items in one paragraph, each with its own "Année :"
        field -- the ORIGINAL regex's re.search skipped past the first
        field's non-numeric "NM" (non-vintage) to match the SECOND
        item's "2020", misattributing it to the whole lot."""
        text = ("1 Bouteille COGNAGE XO Année : NM Appellation : Hennessy "
                "------------------ 1 Bouteille POMMARD Année : 2020 "
                "Appellation : Domaine X")
        self.assertIsNone(_vintage(text))


def _kat_select(selected=True, has_wine_option=True):
    wine_option = (f'<option VALUE="415"{" SELECTED" if selected else ""}>'
                  'Wein\n' if has_wine_option else "")
    return (f'<select NAME="kat" ID="kat">\n'
            f'<option VALUE="700">Schmuck\n{wine_option}</select>')


def _catalog_lot(auction_id, slug_id, lot_nr, name, extra=None):
    extra = extra or {}
    description = extra.get("description", "")
    estimate_chf = extra.get("estimate_chf")
    zuschlag_chf = extra.get("zuschlag_chf")
    estimate_row = (
        f'<tr><td>Schätzung</td><td>CHF </td>'
        f'<td style="text-align:right">{estimate_chf}</td></tr>'
        if estimate_chf is not None else "")
    zuschlag_row = (
        f'<tr><td style="color:#004e6c">Zuschlag</td>'
        f'<td style="color:#004e6c">CHF</td>'
        f'<td style="color:#004e6c;text-align:right">{zuschlag_chf}</td>'
        f'</tr>' if zuschlag_chf is not None else "")
    return (
        f'<li><form method=POST '
        f'action="/d147-A{auction_id}-{slug_id}-{name.replace(" ", "-")}'
        f'.html" name="no{slug_id}">'
        f'<input type="hidden" name="no" value="1"></form>'
        f'<div><h4>{lot_nr}</h4><h3>{name}</h3>'
        f'{f"<p>{description}</p>" if description else ""}</div>'
        f'<div><table>{estimate_row}{zuschlag_row}</table></div></li>')


def _catalog_page(lots_html, selected=True, has_wine_option=True):
    return (f'<html><body>{_kat_select(selected, has_wine_option)}'
            f'<div class="DIVcontent">{"".join(lots_html)}</div>'
            f'</body></html>')


def _unfiltered_catalog_page(auction_id):
    return (f'<form method=POST action="/d147-A{auction_id}-10001-'
            f'DIAMANT.html" name="no10001"></form>'
            f'<h4>1</h4><h3>DIAMANT</h3>')


def _lot_detail_page(auction_id, lot_nr, name="CHATEAU TEST",
                     quantity_text="12 Flaschen, OHK.", sale_date=None):
    """One lot's own detail page (``/d147-A<n>-<id>.html``) -- same
    DIV7111left shape confirmed live, including the site's own
    malformed markup (the region/vintage line is loose text after the
    first <br>, not its own <p>)."""
    date_html = (
        f'<div class="DIV71112sp">Dieses Lot wurde auf der Auktion '
        f'A-{auction_id} bei DOBIASCHOFSKY AUKTIONEN AG am {sale_date} '
        f'versteigert.</p><p><br>' if sale_date else '')
    return (
        f'<img src="/abblot/A{auction_id}/x.jpg">'
        f'<div class="DIV7111left"><h2>{lot_nr}<br></h2>'
        f'<h1>{name}</h1><br>Some Region, 1990.'
        f'<p>{quantity_text}<br>'
        f'<table cellpadding=0 cellspacing=0>'
        f'<tr><td>Schätzung</td><td>CHF </td>'
        f'<td style="text-align:right">100</td></tr>'
        f'</table></p></div>{date_html}')


def _results_page(auction_id, entries, vorlaeufig=False, nav=(),
                  columns=None):
    """``columns``, if given, overrides ``entries`` (a single-column
    shorthand -- ``columns=[entries]``) and models the real site's
    layout with several columns instead of just one (confirmed live
    across all 43 auctions on site: the full list is always split into
    several ``DIV7132ergebnisspalte`` <ul> columns, each with its own
    "LOT"/"CHF" header row, followed by a site-wide footer whose class
    always literally contains "DIVfootmenu") -- a list of entry-lists,
    one per column."""
    nav_html = "".join(
        f'<a href="/d112.html?auktion={idx}#erg{aid}">x</a>'
        for idx, aid in nav)
    vorl_text = ("Vorläufige Ergebnisliste, ohne Gewähr</p><p>"
                if vorlaeufig else "")
    if columns is None:
        columns = [entries]
    header_row = ('<li><span class="lot">LOT</span>'
                  '<span class="wert">CHF</span></li>')

    def _row(entry):
        # A raw <li>...</li> string is accepted as-is -- for a markup
        # shape (e.g. the two spans swapped) the (lot, price) shorthand
        # below can't express.
        if isinstance(entry, str):
            return entry
        lot, price = entry
        return (f'<li><span class="lot lotbg">{lot}</span>'
                f'<span class="wert lotbg">&nbsp;&nbsp;{price}</span></li>')

    body = "".join(
        f'<div class="DIV7132ergebnisspalte"><ul>{header_row}'
        + "".join(_row(entry) for entry in column)
        + '</ul></div>'
        for column in columns)
    body += '<div class="headrightelements"></div></div>' \
            '<div class="DIVfootmenu2026top"></div>'
    return (f'{nav_html}<div class="DIV7132right">'
            f'<A NAME="erg{auction_id}"></a>'
            f'<h4></h4>{vorl_text}{body}')


class FakePostSession:
    """Like the module's own FakeSession, but also answers POST (the
    Katalog department filter is POST-only -- see
    ``_post_retrying``)."""
    def __init__(self, get_pages=None, post_pages=None):
        self._get_pages = get_pages or {}
        self._post_pages = post_pages or {}

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        for key, text in self._get_pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("", status_code=404)

    def post(self, url, data=None, timeout=None):  # pylint: disable=unused-argument
        for key, text in self._post_pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("", status_code=404)


class TestDobiaschofskyCapture(unittest.TestCase):
    def test_resolve_current_auction_id(self):
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142")})
        self.assertEqual(resolve_current_auction_id(session), "142")

    @_patched_dobias_sleep
    def test_resolve_current_auction_id_raises_with_no_lot_link(
            self, _mock_sleep):
        session = FakePostSession(get_pages={"d147.html": "<html></html>"})
        with self.assertRaisesRegex(RuntimeError, "no auction lot link"):
            resolve_current_auction_id(session)

    def test_fetch_current_wine_catalog_joins_lot_number_not_slug_id(self):
        """Confirmed live (2026-12-13): the join key for
        fetch_results()'s Ergebnisliste is the catalog's own DISPLAYED
        <h4> lot number ("1001"), not the internal slug id embedded in
        the detail-page URL ("11001") -- this must be what gets used as
        the dict key, not the slug id."""
        lot = _catalog_lot("142", "11001", "1001", "CHATEAU TEST",
                           {"description": "Pessac, 1997.",
                            "estimate_chf": "250"})
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142"),
                       "A142-11001": _lot_detail_page("142", "1001")},
            post_pages={"setp=1": _catalog_page([lot]),
                       "setp=2": _catalog_page([])})
        auction_id, lots = fetch_current_wine_catalog(session)
        self.assertEqual(auction_id, "142")
        self.assertEqual(list(lots.keys()), ["1001"])
        self.assertEqual(lots["1001"]["name"], "CHATEAU TEST")
        self.assertEqual(lots["1001"]["vintage"], "1997")
        self.assertEqual(lots["1001"]["estimate_chf"], 250.0)
        self.assertEqual(lots["1001"]["quantity_text"], "12 Flaschen, OHK.")

    def test_fetch_current_wine_catalog_paginates_until_empty(self):
        lot1 = _catalog_lot("142", "11001", "1001", "WINE ONE")
        lot2 = _catalog_lot("142", "11002", "1002", "WINE TWO")
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142"),
                       "A142-11001": _lot_detail_page("142", "1001"),
                       "A142-11002": _lot_detail_page("142", "1002")},
            post_pages={"setp=1": _catalog_page([lot1]),
                       "setp=2": _catalog_page([lot2]),
                       "setp=3": _catalog_page([])})
        _, lots = fetch_current_wine_catalog(session)
        self.assertEqual(sorted(lots), ["1001", "1002"])

    def test_fetch_current_wine_catalog_degrades_a_single_lots_detail_fetch(
            self):
        """One lot's own detail fetch failing is its own independent
        request -- it must not discard every OTHER lot's already-
        parsed name/estimate/description for this run, unlike a
        structural anomaly on the shared page itself."""
        lot1 = _catalog_lot("142", "11001", "1001", "WINE ONE")
        lot2 = _catalog_lot("142", "11002", "1002", "WINE TWO")
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142"),
                       "A142-11002": _lot_detail_page("142", "1002")},
            post_pages={"setp=1": _catalog_page([lot1]),
                       "setp=2": _catalog_page([lot2]),
                       "setp=3": _catalog_page([])})
        _, lots = fetch_current_wine_catalog(session)
        self.assertEqual(sorted(lots), ["1001", "1002"])
        self.assertIsNone(lots["1001"]["quantity_text"])
        self.assertEqual(lots["1002"]["quantity_text"], "12 Flaschen, OHK.")

    def test_fetch_current_wine_catalog_uses_the_lots_own_internal_id(
            self):
        """The internal id used for the detail-page lookup comes
        straight off this lot's own already-validated action URL
        (_lot_id), not reconstructed from the displayed lot number by
        any formula -- confirmed necessary since a jewelry
        department's own lots 1-50 map to internal ids 10001-10050,
        not "1" string-concatenated onto them (which would give
        "11".."150"), and every wine lot seen so far happens to have a
        4-digit displayed number, where a "10000 + n" guess and the
        real id coincide anyway -- a short displayed number (like this
        test's "7") is the only way either guess could be caught
        getting it wrong; reading the real id straight off the page
        avoids the guess entirely."""
        lot = _catalog_lot("142", "10007", "7", "SHORT LOT NUMBER")
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142"),
                       "A142-10007": _lot_detail_page("142", "7")},
            post_pages={"setp=1": _catalog_page([lot]),
                       "setp=2": _catalog_page([])})
        _, lots = fetch_current_wine_catalog(session)
        self.assertEqual(lots["7"]["quantity_text"], "12 Flaschen, OHK.")

    def test_fetch_current_wine_catalog_reads_the_lots_sale_date(self):
        lot = _catalog_lot("142", "10007", "7", "SHORT LOT NUMBER")
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142"),
                       "A142-10007": _lot_detail_page(
                           "142", "7", sale_date="04.11.2026")},
            post_pages={"setp=1": _catalog_page([lot]),
                       "setp=2": _catalog_page([])})
        _, lots = fetch_current_wine_catalog(session)
        self.assertEqual(lots["7"]["sale_date"], "04.11.2026")

    def test_fetch_current_wine_catalog_degrades_a_lot_with_no_internal_id(
            self):
        """A malformed/unexpected action URL that _lot_id's own regex
        doesn't match at all leaves no internal id to look up a detail
        page with -- must degrade that one lot's quantity, not crash
        the whole catalog fetch."""
        lot = _catalog_lot("142", "11001a", "1001A", "ODD LOT NUMBER")
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142")},
            post_pages={"setp=1": _catalog_page([lot]),
                       "setp=2": _catalog_page([])})
        _, lots = fetch_current_wine_catalog(session)
        self.assertIsNone(lots["1001A"]["quantity_text"])

    def test_fetch_current_wine_catalog_returns_empty_when_no_wine_dept(self):
        """A real, expected state -- not every auction includes wine --
        must be a legitimate empty result, not an error."""
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142")},
            post_pages={"setp=1": _catalog_page(
                [], has_wine_option=False)})
        auction_id, lots = fetch_current_wine_catalog(session)
        self.assertEqual(auction_id, "142")
        self.assertEqual(lots, {})

    def test_fetch_current_wine_catalog_raises_when_filter_did_not_take(
            self):
        """Confirmed live: a plain GET with ?kat=415 is silently ignored
        and returns the default unfiltered page -- if the department
        option exists but isn't SELECTED in the response, the filter
        failed and must not be trusted to have scoped the lots to wine
        at all."""
        session = FakePostSession(
            get_pages={"d147.html": _unfiltered_catalog_page("142")},
            post_pages={"setp=1": _catalog_page([], selected=False)})
        with self.assertRaisesRegex(RuntimeError, "did not take"):
            fetch_current_wine_catalog(session)

    def test_resolve_results_index_maps_a_number_to_the_nav_position(self):
        session = FakePostSession(get_pages={
            "d112.html": _results_page(
                "142", [], nav=[("2", "142"), ("3", "141")])})
        self.assertEqual(resolve_results_index(session, "141"), "3")

    def test_resolve_results_index_returns_none_for_an_unknown_auction(
            self):
        session = FakePostSession(get_pages={
            "d112.html": _results_page("142", [], nav=[("2", "142")])})
        self.assertIsNone(resolve_results_index(session, "999"))

    def test_fetch_results_reports_not_final_while_vorlaeufig(self):
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "142", [("1001", "100")], vorlaeufig=True,
                nav=[("2", "142")])})
        is_final, prices = fetch_results(session, "142")
        self.assertFalse(is_final)
        self.assertEqual(prices["1001"], 100.0)

    def test_fetch_results_reports_final_once_vorlaeufig_is_gone(self):
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "141", [("1001", "700")], vorlaeufig=False,
                nav=[("3", "141")])})
        is_final, prices = fetch_results(session, "141")
        self.assertTrue(is_final)
        self.assertEqual(prices["1001"], 700.0)

    def test_fetch_results_raises_when_auction_has_no_entry_at_all(self):
        session = FakePostSession(get_pages={
            "/d112.html": _results_page("142", [], nav=[("2", "142")])})
        with self.assertRaisesRegex(RuntimeError, "no Ergebnisliste "
                                                    "entry"):
            fetch_results(session, "999")

    def test_fetch_results_reads_every_column_not_just_the_first(self):
        """Confirmed live (2026-12-13): the real page always splits the
        full results list across several DIV7132ergebnisspalte columns
        -- a wine lot sitting in the second (or later) column used to
        go missing entirely, since the old code stopped at the first
        column's closing </ul>."""
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129", [], vorlaeufig=False, nav=[("15", "129")],
                columns=[[("1", "100"), ("2", "200")],
                         [("2501", "340"), ("2502", "800")]])})
        _, prices = fetch_results(session, "129")
        self.assertEqual(prices["2501"], 340.0)
        self.assertEqual(prices["2502"], 800.0)
        self.assertEqual(len(prices), 4)

    def test_fetch_results_raises_on_a_non_numeric_non_header_lot_span(
            self):
        """A lot span that is neither the column header ("LOT") nor a
        plain number must fail loud rather than silently be merged into
        a neighbouring lot's own price (the exact failure mode a prior,
        regex-based implementation of this parser was vulnerable to --
        see the DOM-based parsing this now uses instead)."""
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129", [("1", "100"), ("not-a-number", "200")],
                vorlaeufig=False, nav=[("15", "129")])})
        with self.assertRaisesRegex(
                RuntimeError,
                "neither the column header nor a number"):
            fetch_results(session, "129")

    def test_fetch_results_raises_on_a_duplicate_lot_number(self):
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129", [], vorlaeufig=False, nav=[("15", "129")],
                columns=[[("1001", "100")], [("1001", "999")]])})
        with self.assertRaisesRegex(RuntimeError, "more than once"):
            fetch_results(session, "129")

    def test_fetch_results_tolerates_reversed_span_order(self):
        """The lot number and price spans are told apart by their own
        CSS class, not by which one happens to come first in the
        markup -- a row with them swapped must still map lot 5 to
        price 100, not silently produce the reverse."""
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129",
                ['<li><span class="wert lotbg">100</span>'
                 '<span class="lot lotbg">5</span></li>'],
                vorlaeufig=False, nav=[("15", "129")])})
        _, prices = fetch_results(session, "129")
        self.assertEqual(prices, {"5": 100.0})

    def test_fetch_results_raises_on_an_unparseable_price(self):
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129", [("5", "1.200.")], vorlaeufig=False,
                nav=[("15", "129")])})
        with self.assertRaisesRegex(RuntimeError, "isn't a number"):
            fetch_results(session, "129")

    def test_fetch_results_skips_a_row_with_a_genuinely_empty_price(
            self):
        """A row whose price cell is entirely empty must be omitted
        from the result, not archived with a nonsensical null hammer
        price -- unlike any other non-numeric content, which has no
        known real-world meaning on this site and must raise instead
        (see test_fetch_results_raises_on_an_unparseable_price)."""
        session = FakePostSession(get_pages={
            "/d112.html": _results_page(
                "129", [("5", ""), ("6", "100")], vorlaeufig=False,
                nav=[("15", "129")])})
        _, prices = fetch_results(session, "129")
        self.assertEqual(prices, {"6": 100.0})


class TestDobiaschofskyLotDetail(unittest.TestCase):
    def test_fetch_lot_detail_reads_name_and_quantity(self):
        session = FakePostSession(get_pages={
            "A129-12550": _lot_detail_page("129", "2550", "DOM ROMANEE",
                                           "6 Flaschen, OHK.")})
        detail = fetch_lot_detail(session, "129", "12550")
        self.assertEqual(detail["lot_nr"], "2550")
        self.assertEqual(detail["name"], "DOM ROMANEE")
        self.assertEqual(detail["quantity_text"], "6 Flaschen, OHK.")
        self.assertEqual(detail["estimate_chf"], 100.0)
        self.assertIsNone(detail["hammer_chf"])
        # Confirmed real bug, fixed: the region line was read off the
        # FIRST <br> on the page, nested inside <h2>lot_nr<br></h2>,
        # not the one after <h1> that actually precedes it.
        self.assertEqual(detail["region_line"], "Some Region, 1990.")
        self.assertIsNone(detail["sale_date"])

    def test_fetch_lot_detail_reads_the_lots_own_sale_date(self):
        """Confirmed live: present even while this lot's own auction
        is still the site-wide CURRENT one -- a per-lot date, not a
        whole-auction-closed marker (confirmed live: lots in the same
        multi-day auction sold on different days each carry their own
        date here)."""
        session = FakePostSession(get_pages={
            "A141-11597": _lot_detail_page(
                "141", "1597", "DOM ROMANEE", "6 Flaschen, OHK.",
                sale_date="06.05.2026")})
        detail = fetch_lot_detail(session, "141", "11597")
        self.assertEqual(detail["sale_date"], "06.05.2026")

    def test_fetch_lot_detail_ignores_a_sale_date_naming_another_auction(
            self):
        """The sale-date sentence is the only place on the page that
        names both a date and an auction id together -- cross-checked
        against auction_id rather than trusted blindly, in case this
        exact page ever carries a sale-date sentence for some other
        lot's auction (the site's own markup has already shown several
        unrelated surprises elsewhere on this same page shape)."""
        page = _lot_detail_page(
            "141", "1597", "DOM ROMANEE", "6 Flaschen, OHK.",
            sale_date="06.05.2026").replace("A-141", "A-999")
        session = FakePostSession(get_pages={"A141-11597": page})
        detail = fetch_lot_detail(session, "141", "11597")
        self.assertIsNone(detail["sale_date"])

    def test_fetch_lot_detail_returns_none_for_a_nonexistent_lot(self):
        """Confirmed live: probing just past a department's own
        documented range doesn't 404 -- it falls back to a generic
        search page with no DIV7111left block at all."""
        session = FakePostSession(get_pages={
            "A129-19999": "<html><body>no DIV7111left here</body></html>"})
        self.assertIsNone(fetch_lot_detail(session, "129", "19999"))

    def test_fetch_lot_detail_raises_when_the_page_is_unreadable(self):
        session = FakePostSession(get_pages={})
        with self.assertRaisesRegex(RuntimeError, "never returned a "):
            fetch_lot_detail(session, "129", "12550")

    def test_fetch_lot_detail_raises_when_the_auction_marker_is_missing(
            self):
        """Confirmed live: every real lot page carries its own
        auction's /abblot/A<n>/ image path -- its absence means the
        page doesn't actually belong to the requested auction, even
        though a DIV7111left block is present."""
        page = _lot_detail_page("129", "2550").replace("/abblot/A129/", "")
        session = FakePostSession(get_pages={"A129-12550": page})
        with self.assertRaisesRegex(RuntimeError, "image-path marker"):
            fetch_lot_detail(session, "129", "12550")

    def test_fetch_lot_detail_finds_quantity_past_extra_region_text(self):
        """A-128's own format quirk: the bottle-count paragraph has
        extra region/classification text prepended on the same line
        (e.g. "AC/MC Moulis en Medoc. 12 Fl. OHK.") -- the regex must
        still find it rather than assuming the paragraph is only ever
        the bare count."""
        session = FakePostSession(get_pages={
            "A128-13271": _lot_detail_page(
                "128", "3271", "WEIN",
                "AC/MC Moulis en Medoc. 12 Fl. OHK.")})
        detail = fetch_lot_detail(session, "128", "13271")
        self.assertEqual(detail["quantity_text"],
                         "AC/MC Moulis en Medoc. 12 Fl. OHK.")

    def test_fetch_lot_detail_finds_a_hyphenated_bottle_size_word(self):
        """Confirmed live (A-133 lot 1940, A-141 lot 1616): a two-word
        bottle size hyphenates onto "flasche" ("Doppel-Magnumflasche"),
        not just a single compounded word ("Magnumflasche") -- \\w
        alone doesn't match "-"."""
        session = FakePostSession(get_pages={
            "A133-11940": _lot_detail_page(
                "133", "1940", "CHATEAU TEST",
                "1 Doppel-Magnumflasche, OHK.")})
        detail = fetch_lot_detail(session, "133", "11940")
        self.assertEqual(detail["quantity_text"],
                         "1 Doppel-Magnumflasche, OHK.")

    def test_fetch_lot_detail_strips_the_price_table_text_from_the_last_p(
            self):
        """Confirmed live: when the bottle-count paragraph is the last
        <p>, the site's own malformed markup makes the price table a
        DESCENDANT of that same <p> -- get_text() would otherwise glue
        "Schätzung CHF ... Zuschlag CHF ..." onto the condition text."""
        page = (
            '<img src="/abblot/A129/x.jpg">'
            '<div class="DIV7111left"><h2>2524<br></h2>'
            '<h1>DRC</h1><br>Romanee-Conti, 1986.'
            '<p>1 Flasche. OHK.&nbsp;<br>'
            '<table><tr><td>Schätzung</td><td>CHF </td>'
            '<td style="text-align:right">6\'000</td></tr>'
            '<tr><td style="color:#004e6c">Zuschlag</td>'
            '<td style="color:#004e6c">CHF</td>'
            '<td style="color:#004e6c;text-align:right">10\'000</td></tr>'
            '</table></p></div>')
        session = FakePostSession(get_pages={"A129-12524": page})
        detail = fetch_lot_detail(session, "129", "12524")
        self.assertEqual(detail["quantity_text"], "1 Flasche. OHK.")
        self.assertEqual(detail["estimate_chf"], 6000.0)
        self.assertEqual(detail["hammer_chf"], 10000.0)


class TestDobiaschofsky(unittest.TestCase):
    def test_fetch_extracts_lots(self):
        f = DobiaschofskyFetcher()
        ref = AuctionRef("dobiaschofsky", "wein",
                         url="https://www.dobiaschofsky.com/d346.html")
        result = f.fetch(FakeSession({
            "d346.html": DOBIAS_PAGE,
            "A129-12550": _lot_detail_page("129", "2550"),
        }), ref)
        self.assertEqual(result.data["auction"]["id"], "wein")
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_nr"], "12550")
        self.assertEqual(lot["name"], "DOMAINE DE LA ROMANEE")
        self.assertEqual(lot["vintage"], "1986")
        self.assertEqual(lot["hammer_chf"], 10000.0)
        self.assertEqual(lot["description"], "A129 | Romanee Conti, Grand Cru")
        self.assertEqual(lot["quantity_text"], "12 Flaschen, OHK.")

    def test_fetch_sets_the_declared_charset_before_decoding(self):
        """Confirmed live (2026-12-09): the page declares iso-8859-1 in
        its own <meta charset>, but an HTTP client's own guess (utf-8)
        corrupts every non-ASCII name -- "CHÂTEAU" comes back as
        "CH�TEAU". The fake response here doesn't re-decode on an
        encoding change, so this only confirms fetch() sets it; the
        live probe is what confirms it matters."""
        f = DobiaschofskyFetcher()
        ref = AuctionRef("dobiaschofsky", "wein",
                         url="https://www.dobiaschofsky.com/d346.html")
        session = FakeSession({
            "d346.html": DOBIAS_PAGE,
            "A129-12550": _lot_detail_page("129", "2550"),
        })
        f.fetch(session, ref)
        self.assertEqual(session.responses[0].encoding, "iso-8859-1")

    @_patched_dobias_sleep
    def test_fetch_raises_when_the_page_is_unreadable(self, _mock_sleep):
        f = DobiaschofskyFetcher()
        ref = AuctionRef("dobiaschofsky", "wein",
                         url="https://www.dobiaschofsky.com/d346.html")

        class AlwaysFails:
            def get(self, url, timeout=None):  # pylint: disable=unused-argument
                return FakeResponse("", status_code=500)

        with self.assertRaisesRegex(RuntimeError, "never returned a "
                                                   "readable response"):
            f.fetch(AlwaysFails(), ref)

    def test_fetch_raises_on_zero_lots(self):
        """An empty/changed page used to silently archive as a
        legitimate (if tiny) sale -- indistinguishable from the real
        highlights set briefly having zero entries."""
        f = DobiaschofskyFetcher()
        ref = AuctionRef("dobiaschofsky", "wein",
                         url="https://www.dobiaschofsky.com/d346.html")
        session = FakeSession({"d346.html": "<html></html>"})
        with self.assertRaisesRegex(RuntimeError, "zero lots"):
            f.fetch(session, ref)


if __name__ == "__main__":
    unittest.main()

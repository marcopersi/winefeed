import datetime
import unittest

from ingest.fetchers.finarte import FinarteFetcher, _card_date_is_past
from ingest.models import AuctionRef


def _card(title, date, dept, slug):
    return (
        '<div itemscope itemtype="https://schema.org/SaleEvent" '
        f'titolo="{title}"\n'
        f'            tipo="LIVE_SI_CATALOGO_OFFERTE_VISIBILI" data="{date}"\n'
        f'            dipartimento="{dept}" luogo="Milan">\n'
        '            <div class="finarte-aste-asta-immagine product-img">\n'
        f'                <a itemprop="url" href="/auction/{slug}">\n'
        '                    <img src="x.jpg"></a></div></div>'
    )


# Review finding, confirmed real on the live site (2026-12-07): the
# contamination in the archive did NOT come from a differently-tagged
# SaleEvent card -- every real card found live was correctly tagged
# dipartimento="DPT_Vini". It came from a bare "/auction/..." href
# OUTSIDE any SaleEvent card entirely (an unrelated "upcoming sales"
# list section elsewhere on the same page), which the OLD fetcher's
# naive "any href matching /auction/" regex also swept up. Scoping to
# cards (and only extracting an href found NEAR a card's own opening
# tag) excludes this bare href by construction, without needing to
# match on department at all for it.
BARE_HREF_OUTSIDE_ANY_CARD = (
    '<div class="upcoming-sales-widget">'
    '<a href="/auction/modern-contemporary-art-milan-2026-12-01">Art sale</a>'
    '</div>')

LIST_HTML = (
    _card("Fine Wines", "Wednesday 16 September 2026", "DPT_Vini",
          "fine-wines-milan-2026-09-16")
    + _card("Fine Spirits", "Wednesday 18 March 2026", "DPT_Vini",
            "fine-spirits-milan-2026-03-18")
    # duplicate of the first card (two links on the same real page, e.g.
    # a thumbnail + title link both landing on the same /auction/ URL)
    + _card("Fine Wines", "Wednesday 16 September 2026", "DPT_Vini",
            "fine-wines-milan-2026-09-16")
    + BARE_HREF_OUTSIDE_ANY_CARD
    # Defensive case, not yet observed live: a card explicitly tagged a
    # different department must also be excluded, in case the site ever
    # does reuse the SaleEvent card structure for other departments.
    + _card("Modern & Contemporary Art", "Tuesday 1 December 2026",
            "DPT_Arte", "modern-contemporary-art-milan-2026-12-01")
)

LIST_HTML_EMPTY = ""


def _lot_page(lots_json):
    return ('<script id="__DATI_LOTTI__" type="application/json">'
            f'{lots_json}</script>')


SOLD_LOT = ('{"numero_lotto":"1","stringa_filtro_autore_lotto":"Gaja (1 BT)",'
            '"stringa_categoria_lotto":"Barbaresco",'
            # Leading space confirmed real on live data -- must be
            # stripped, not archived verbatim.
            '"stringa_testo_lotto":" Piemonte - Barbaresco","anno":"1981",'
            '"prezzo_aggiudicazione":221.4,"valore_min":"180","valore_max":"220",'
            '"opera_venduta":"True","regime_vendita":"RF15",'
            '"regime_vendita_titolo":"Lot subjected to VAT (if due) or '
            'sold as in-bond","stato":"VENDUTO"}')
UNSOLD_LOT = ('{"numero_lotto":"2","stringa_filtro_autore_lotto":"x",'
              '"opera_venduta":"False","stato":"INVENDUTO"}')
WITHDRAWN_LOT = ('{"numero_lotto":"3","stringa_filtro_autore_lotto":"x",'
                 '"opera_venduta":"False","stato":"NONATTIVO"}')
LIVE_LOT = ('{"numero_lotto":"4","stringa_filtro_autore_lotto":"x",'
            '"opera_venduta":"False","stato":"INASTA","prezzo_aggiudicazione":0}')


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.content = b""
        self.status_code = status_code

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, pages, statuses=None):
        self._pages = pages
        self._statuses = statuses or {}

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        for key, status in self._statuses.items():
            if key in url:
                return FakeResponse("", status_code=status)
        for key, text in self._pages.items():
            if key in url:
                return FakeResponse(text)
        return FakeResponse("")

    def post(self, *args, **kwargs):  # pylint: disable=unused-argument
        return FakeResponse('{"finarte":{"success":true}}')


class TestFinarte(unittest.TestCase):
    def test_auth_success(self):
        f = FinarteFetcher()
        ok = f.auth(FakeSession({}), {"FINARTE_USER": "x",
                                      "FINARTE_PWD": "y"})
        self.assertTrue(ok)

    def test_discover_uses_full_slug_as_id_not_day_of_month(self):
        """Review finding: the old id (day-of-month only) collided across
        unrelated real auctions and even unrelated departments -- the id
        must be the full, globally-unique slug."""
        f = FinarteFetcher()
        refs = f.discover(FakeSession({"past-auctions": LIST_HTML}))
        self.assertEqual([r.auction_id for r in refs],
                         ["fine-wines-milan-2026-09-16",
                          "fine-spirits-milan-2026-03-18"])

    def test_discover_dedupes_repeated_links(self):
        f = FinarteFetcher()
        refs = f.discover(FakeSession({"past-auctions": LIST_HTML}))
        self.assertEqual(len(refs), 2)

    def test_discover_excludes_other_departments(self):
        """Confirmed real: a plain 'any /auction/ href' scan also swept in
        an unrelated, unfiltered department block elsewhere on the page.
        Scoping to dipartimento="DPT_Vini" cards excludes it."""
        f = FinarteFetcher()
        refs = f.discover(FakeSession({"past-auctions": LIST_HTML}))
        self.assertNotIn("modern-contemporary-art-milan-2026-12-01",
                         [r.auction_id for r in refs])

    def test_discover_paginates_until_empty(self):
        f = FinarteFetcher()
        session = FakeSession({
            "pg=2": LIST_HTML_EMPTY,
            "past-auctions": LIST_HTML,
        })
        refs = f.discover(session)
        self.assertEqual(len(refs), 2)

    def test_discover_raises_on_non_200_page(self):
        """Review finding (same gap logged for denzauktionen.py): without
        a status check, a transient 503 or a block page on some later
        page would look exactly like genuinely reaching the end of
        pagination, silently truncating the result instead of raising."""
        f = FinarteFetcher()
        session = FakeSession(
            {"past-auctions": LIST_HTML}, statuses={"pg=2": 503})
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            f.discover(session)

    def test_discover_raises_if_vini_card_has_no_href(self):
        """Fail loud, not silently drop a real wine auction the same way
        the old day-of-month id bug silently did."""
        f = FinarteFetcher()
        no_href_card = (
            '<div itemscope itemtype="https://schema.org/SaleEvent" '
            'titolo="Fine Wines"\n'
            '            tipo="LIVE_SI_CATALOGO_OFFERTE_VISIBILI" '
            'data="Wednesday 16 September 2026"\n'
            '            dipartimento="DPT_Vini" luogo="Milan">\n'
            '            <div>no link here</div></div>')
        with self.assertRaisesRegex(RuntimeError, "no /auction/ href"):
            f.discover(FakeSession({"past-auctions": no_href_card}))

    def test_discover_raises_if_vini_card_has_no_href_even_with_a_neighbour(
            self):
        """Review finding: a fixed-size href search window could reach
        past this card's own markup into the NEXT card's, silently
        grabbing its href instead of raising. Bounding the search to the
        next card's own start closes that."""
        f = FinarteFetcher()
        no_href_card = (
            '<div itemscope itemtype="https://schema.org/SaleEvent" '
            'titolo="Fine Wines"\n'
            '            tipo="LIVE_SI_CATALOGO_OFFERTE_VISIBILI" '
            'data="Wednesday 16 September 2026"\n'
            '            dipartimento="DPT_Vini" luogo="Milan">\n'
            '            <div>no link here</div></div>'
        ) + _card("Fine Spirits", "Wednesday 18 March 2026", "DPT_Vini",
                  "fine-spirits-milan-2026-03-18")
        with self.assertRaisesRegex(RuntimeError, "no /auction/ href"):
            f.discover(FakeSession({"past-auctions": no_href_card}))

    def test_discover_raises_if_card_markup_partially_unparseable(self):
        """Review finding: a markup change (attribute order/spacing)
        could break _CARD_RE's full match for SOME cards while the bare
        opening-tag substring still appears -- that card would silently
        vanish from the parsed list with no error at all otherwise."""
        f = FinarteFetcher()
        broken_card = (
            '<div itemscope itemtype="https://schema.org/SaleEvent" '
            'titolo="Fine Wines" tipo="X" data="Wednesday 16 September '
            '2026">\n'  # missing dipartimento/luogo entirely
            '<a href="/auction/fine-wines-milan-2026-09-16">x</a></div>'
        ) + _card("Fine Spirits", "Wednesday 18 March 2026", "DPT_Vini",
                  "fine-spirits-milan-2026-03-18")
        with self.assertRaisesRegex(RuntimeError, "SaleEvent markers"):
            f.discover(FakeSession({"past-auctions": broken_card}))

    def test_discover_raises_if_card_date_unparseable(self):
        """Fail loud at discover() time -- deferring this to fetch()'s
        "not closed yet" gate would make it indistinguishable from a
        genuinely future sale and silently re-skip it every month
        forever with no visibility into why."""
        f = FinarteFetcher()
        bad_date_card = _card("Fine Wines", "not a real date", "DPT_Vini",
                              "fine-wines-milan-x")
        with self.assertRaisesRegex(RuntimeError, "unparseable"):
            f.discover(FakeSession({"past-auctions": bad_date_card}))

    def test_discover_raises_if_page_one_has_no_cards(self):
        f = FinarteFetcher()
        with self.assertRaisesRegex(RuntimeError, "no SaleEvent cards"):
            f.discover(FakeSession({"past-auctions": LIST_HTML_EMPTY}))

    def test_fetch_extracts_lots_and_tags_department(self):
        f = FinarteFetcher()
        ref = AuctionRef("finarte", "fine-wines-milan-2026-09-16",
                         url="https://www.finarte.it/auction/fine-wines-milan-2026-09-16",
                         title="Fine Wines", date="Wednesday 16 September 2026")
        page = _lot_page(f"[{SOLD_LOT},{UNSOLD_LOT}]")
        result = f.fetch(FakeSession({"auction/fine-wines-milan-2026-09-16": page}), ref)
        self.assertEqual(result.data["auction"]["slug"],
                         "fine-wines-milan-2026-09-16")
        self.assertEqual(result.data["auction"]["dipartimento"], "DPT_Vini")
        self.assertEqual(result.data["auction"]["name"], "Fine Wines")
        self.assertEqual(len(result.data["lots"]), 2)
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_nr"], "1")
        self.assertEqual(lot["name"], "Gaja (1 BT)")
        self.assertEqual(lot["hammer_price"], 221.4)
        self.assertEqual(lot["sold"], 1)
        # Review finding: "stringa_categoria_lotto" (used previously) is
        # only the narrow appellation; "stringa_testo_lotto" carries the
        # fuller "Country - Appellation" text the pre-fix archive had.
        self.assertEqual(lot["region"], "Piemonte - Barbaresco")
        # Review finding: "regime_vendita" (used previously) is a short,
        # often-null code; "regime_vendita_titolo" is the human-readable
        # description the pre-fix archive actually stored here.
        self.assertEqual(lot["vat_regime"],
                         "Lot subjected to VAT (if due) or sold as in-bond")
        self.assertEqual(result.data["lots"][1]["sold"], 0)

    def test_fetch_accepts_nonattivo_lots_as_closed(self):
        """Confirmed real: NONATTIVO is a genuine terminal state seen on
        3 of 47 real closed auctions and never on the one live auction
        checked (2026-12-07) -- not independently confirmed what it
        means, but confirmed not to mean "still open"."""
        f = FinarteFetcher()
        ref = AuctionRef("finarte", "x", url="https://www.finarte.it/auction/x")
        page = _lot_page(f"[{SOLD_LOT},{WITHDRAWN_LOT}]")
        result = f.fetch(FakeSession({"auction/x": page}), ref)
        self.assertEqual(len(result.data["lots"]), 2)

    def test_fetch_raises_if_not_closed_yet(self):
        """Review finding, confirmed live: a sale a few days past its own
        nominal date can still have every lot in stato="INASTA" (in
        auction) -- date alone is not a reliable gate, lot state is."""
        f = FinarteFetcher()
        ref = AuctionRef("finarte", "x", url="https://www.finarte.it/auction/x")
        page = _lot_page(f"[{SOLD_LOT},{LIVE_LOT}]")
        with self.assertRaisesRegex(RuntimeError, "not closed yet"):
            f.fetch(FakeSession({"auction/x": page}), ref)

    def test_fetch_raises_if_no_lots(self):
        f = FinarteFetcher()
        ref = AuctionRef("finarte", "x", url="https://www.finarte.it/auction/x")
        with self.assertRaisesRegex(RuntimeError, "no lots"):
            f.fetch(FakeSession({"auction/x": _lot_page("[]")}), ref)

    def test_fetch_raises_if_card_date_in_the_future(self):
        """Second, independent check alongside the stato allowlist: the
        site currently has no live/upcoming ROOM sale to observe its
        stato values directly (confirmed 2026-12-07), so a sale whose own
        listed date is still ahead must still be rejected even if every
        one of its lots happened to already read as a terminal stato."""
        f = FinarteFetcher()
        ref = AuctionRef("finarte", "x",
                         url="https://www.finarte.it/auction/x",
                         date="Friday 1 January 2099")
        page = _lot_page(f"[{SOLD_LOT}]")
        with self.assertRaisesRegex(RuntimeError, "not closed yet"):
            f.fetch(FakeSession({"auction/x": page}), ref)

    def test_fetch_rejects_card_date_today(self):
        """A sale's own date is a calendar day, not a timestamp (same
        caveat as weinauktion.py's endDate) -- a card dated TODAY must
        still raise, the same lesson weinauktion.py's own margin
        establishes (a same-day sale may not even have started yet,
        let alone closed)."""
        f = FinarteFetcher()
        today = datetime.datetime.now(datetime.timezone.utc).date()
        ref = AuctionRef("finarte", "x",
                         url="https://www.finarte.it/auction/x",
                         date=f"Friday {today.day} {today.strftime('%B')} "
                              f"{today.year}")
        page = _lot_page(f"[{SOLD_LOT}]")
        with self.assertRaisesRegex(RuntimeError, "not closed yet"):
            f.fetch(FakeSession({"auction/x": page}), ref)

    def test_fetch_allows_card_date_yesterday(self):
        f = FinarteFetcher()
        yesterday = (datetime.datetime.now(datetime.timezone.utc)
                     - datetime.timedelta(days=1)).date()
        ref = AuctionRef(
            "finarte", "x", url="https://www.finarte.it/auction/x",
            date=f"Friday {yesterday.day} {yesterday.strftime('%B')} "
                 f"{yesterday.year}")
        page = _lot_page(f"[{SOLD_LOT}]")
        result = f.fetch(FakeSession({"auction/x": page}), ref)
        self.assertEqual(len(result.data["lots"]), 1)


class TestCardDateIsPast(unittest.TestCase):
    def test_past_date(self):
        self.assertTrue(_card_date_is_past("Wednesday 16 September 2020"))

    def test_today_is_not_past(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        text = f"Friday {today.day} {today.strftime('%B')} {today.year}"
        self.assertFalse(_card_date_is_past(text))

    def test_future_date(self):
        self.assertFalse(_card_date_is_past("Friday 1 January 2099"))

    def test_unparseable_returns_none_not_false(self):
        """None is distinct from False -- callers must treat an
        unparseable date as its own failure, not silently as "future"."""
        self.assertIsNone(_card_date_is_past("not a date"))


if __name__ == "__main__":
    unittest.main()

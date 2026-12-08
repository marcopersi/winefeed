# pylint: disable=protected-access
import datetime
import unittest
from unittest import mock

from ingest.fetchers.astebolaffi import (
    DEPARTMENT_URL, START_ID, _MAX_CONSECUTIVE_MISS, AsteBolaffiFetcher,
    MalformedResponse, ReconciliationMismatch, _margin_commission,
)
from ingest.models import AuctionRef

# A fixed reference "today" -- discover() tests patch astebolaffi._today
# to this, rather than computing dates relative to the real wall clock,
# so a test asserting an exact _POST_SALE_DAYS boundary can't flip on a
# run that straddles a midnight UTC rollover.
_TODAY = datetime.date(2026, 12, 8)
# Needs to clear the 30-day post-sale window (_POST_SALE_DAYS) from
# _TODAY for every test that expects an auction to be found closed.
_OLD_DATE = (_TODAY - datetime.timedelta(days=31)).isoformat()


def _auction_page_html(title, start_date, end_date=None):
    end = end_date or start_date
    return (
        f"<title>{title} | Aste Bolaffi</title>"
        "<script>"
        f"$(\"#start_date\").text(getLocationDate('{start_date} 10:00:00'));"
        f"$(\"#end_date\").text('/ ' + getLocationDate('{end} 16:00:00'));"
        "</script>"
    )


def _redirect_html():
    return "<title>Redirecting to https://www.astebolaffi.it</title>"


def _department_page_html(ids):
    cards = "".join(
        f'<a class="btn btn-gray btn-risultati" '
        f'href="https://www.astebolaffi.it/it/auction/{i}">CATALOGO</a>'
        for i in ids)
    return f"<h3>LE ASTE PASSATE</h3><div>{cards}</div>"


def _lot_row(lot_no, desc, base_price=None, hammer_price=None,
            ordinary_vat=None):
    price_bits = ""
    if base_price is not None:
        price_bits += f'Base asta: <span class="asta-euro">&euro; {base_price}</span>'
    if hammer_price is not None:
        price_bits += (
            f' <span class="cms-gold">|</span> Aggiudicato a : '
            f'<span class="asta-euro">&euro; {hammer_price}</span>')
        if ordinary_vat:
            rate, vat_hammer, vat_premium = ordinary_vat
            title = (
                f"Regime di fatturazione con IVA ordinaria.<br />"
                f"Il prezzo di aggiudicazione sarà maggiorato di:<br />"
                f"1. Commissioni d’asta al {rate}%<br />"
                f"2. IVA sul prezzo di aggiudicazione alle seguenti "
                f"aliquote:<br />libri 4%<br />francobolli 10% <br />"
                f"tutte le altre categorie {vat_hammer}%<br />"
                f"3. IVA al {vat_premium}% sulle commissioni")
            price_bits += (
                ' <span style="font-family: \'Wingdings 2\'; color: red;">'
                '&#61617;</span> '
                f'<span data-toggle="tooltip" title="{title}">'
                'Più IVA ordinaria</span>')
    return (
        '<div class="row sezione-news lot-row">'
        '<div class="news-left lot-description">'
        f'<h5 class="asta-title"><a href="/it/lot/x/{lot_no}/detail">'
        f'Lotto {lot_no}</a></h5>'
        f'<p class="lot-dida">{desc}</p>'
        f'<p>{price_bits}</p>'
        '</div></div>'
    )


def _catalogue_html(rows, total_pages=None):
    nav = ""
    if total_pages is not None:
        nav = ("<nav>" + "".join(
            f'<a href="/it/auction/x?page={p}">{p}</a>'
            for p in range(1, total_pages + 1)) + "</nav>")
    return "<html><body>" + nav + "".join(rows) + "</body></html>"


class FakeSession:
    def __init__(self, pages=None, statuses=None):
        self._pages = pages or {}
        self._statuses = statuses or {}
        self.requests = []

    def get(self, url, params=None):
        page = (params or {}).get("page")
        key = (url, page) if page is not None else url
        self.requests.append(key)
        status = self._statuses.get(url, 200)
        default = (_department_page_html([START_ID]) if url == DEPARTMENT_URL
                   else _redirect_html())
        return _FakeResponse(self._pages.get(key, default), status)


class _FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("ingest.fetchers.astebolaffi._today",
                             return_value=_TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_keeps_only_concluded_wine_titled_auctions(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI PREGIATI", "2020-01-01"),
            f"https://www.astebolaffi.it/it/auction/{START_ID + 1}":
                _auction_page_html("ASTA DISTILLATI", "2099-01-01"),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0].auction_id, str(START_ID))
        self.assertEqual(refs[0].date, "2020-01-01")

    def test_stops_after_consecutive_non_wine_misses(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", "2020-01-01"),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(len(refs), 1)
        # START_ID .. START_ID + _MAX_CONSECUTIVE_MISS are all redirects
        # after the one hit -> stop, then one more for the department
        # page (whose default lists only START_ID, already visited).
        self.assertEqual(len(session.requests),
                          _MAX_CONSECUTIVE_MISS + 2)

    def test_upcoming_auction_with_future_end_date_is_skipped(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", "2099-01-01", "2099-01-02"),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(refs, [])

    def test_closed_auction_still_within_post_sale_window_is_skipped(self):
        """Review finding (2026-12-08): a still-unsold lot can be bought
        at the house's "Compra Subito" price for 30 days after the
        auction's own end date (terms §22) -- confirmed real by diffing
        a 6-7 day old CI archive against a fresh re-fetch and finding
        lots that had silently flipped from unsold to sold. An auction
        closed only a few days ago must not be archived yet."""
        recent = (_TODAY
                  - datetime.timedelta(days=5)).isoformat()
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", recent),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(refs, [])

    def test_closed_auction_exactly_30_days_ago_is_still_skipped(self):
        """§22 reads "nei trenta giorni successivi alla data
        dell'asta" -- day 30 itself is still covered, so day 31 is the
        first day an auction may be archived."""
        exactly_30 = (_TODAY
                      - datetime.timedelta(days=30)).isoformat()
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", exactly_30),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(refs, [])

    def test_closed_auction_past_post_sale_window_is_kept(self):
        past = (_TODAY
                - datetime.timedelta(days=31)).isoformat()
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", past),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        self.assertEqual(len(refs), 1)

    def test_wine_auction_with_no_parseable_date_raises(self):
        """Review finding: a confirmed wine title with no
        getLocationDate at all must fail loud, not be silently skipped
        forever (same class of bug fixed in finarte.py's card dates)."""
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                "<title>ASTA VINI | Aste Bolaffi</title>",
        }
        session = FakeSession(pages=pages)
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().discover(session)

    def test_wine_auction_with_invalid_calendar_date_raises(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", "2026-02-30"),
        }
        session = FakeSession(pages=pages)
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().discover(session)

    def test_department_page_recovers_an_id_beyond_the_walk_tolerance(self):
        """Review finding: ids are reserved in per-department blocks,
        not one shared monotonic counter -- a future wine block could
        land further away than _MAX_CONSECUTIVE_MISS covers. The
        department page's own "LE ASTE PASSATE" list is unioned in
        specifically to recover that case."""
        far_id = START_ID + 9000
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", _OLD_DATE),
            DEPARTMENT_URL: _department_page_html([far_id]),
            # Deliberately a title that would NOT match _WINE_TITLE --
            # pins that a department-sourced id is accepted on the
            # department page's own say-so, without re-checking it.
            f"https://www.astebolaffi.it/it/auction/{far_id}":
                _auction_page_html("Asta Smart - Collezione privata",
                                   _OLD_DATE),
        }
        session = FakeSession(pages=pages)
        refs = AsteBolaffiFetcher().discover(session)
        ids = {r.auction_id for r in refs}
        self.assertEqual(ids, {str(START_ID), str(far_id)})

    def test_department_page_non_200_raises(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", _OLD_DATE),
        }
        session = FakeSession(pages=pages,
                              statuses={DEPARTMENT_URL: 503})
        with self.assertRaises(RuntimeError):
            AsteBolaffiFetcher().discover(session)

    def test_non_200_during_the_walk_raises_rather_than_counting_as_a_miss(
            self):
        """Review finding: a dead/unallocated id is confirmed real to
        come back HTTP 200 with a generic body, not a non-200 status
        -- so a non-200 here is a genuine transient failure and must
        not be silently absorbed into the miss-tolerance budget."""
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", _OLD_DATE),
        }
        session = FakeSession(
            pages=pages,
            statuses={f"https://www.astebolaffi.it/it/auction/"
                     f"{START_ID + 1}": 503})
        with self.assertRaises(RuntimeError):
            AsteBolaffiFetcher().discover(session)

    def test_department_page_with_zero_links_raises(self):
        pages = {
            f"https://www.astebolaffi.it/it/auction/{START_ID}":
                _auction_page_html("ASTA VINI", _OLD_DATE),
            DEPARTMENT_URL: "<h3>LE ASTE PASSATE</h3><div>no cards</div>",
        }
        session = FakeSession(pages=pages)
        with self.assertRaises(RuntimeError):
            AsteBolaffiFetcher().discover(session)


class FetchTests(unittest.TestCase):
    def _ref(self, auction_id="606"):
        return AuctionRef(
            provider="astebolaffi", auction_id=auction_id,
            url=f"https://www.astebolaffi.it/it/auction/{auction_id}",
            title="ASTA VINI", date="2017-05-26")

    def test_sold_lot_under_margin_scheme_uses_tiered_commission(self):
        html = _catalogue_html([_lot_row(
            "1", "Barolo Riserva 2009, Cav. Lorenzo Accomasso (1 bt)",
            base_price="100", hammer_price="125")])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)

        self.assertEqual(result.data["auction"], {
            "id": "606", "name": "ASTA VINI", "date": "2017-05-26",
            "currency": "EUR",
        })
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_no"], "1")
        self.assertEqual(lot["vintage"], "2009")
        self.assertEqual(lot["quantity"], 1)
        self.assertEqual(lot["estimate_low"], 100.0)
        self.assertEqual(lot["hammer_price"], 125.0)
        self.assertTrue(lot["sold"])
        self.assertEqual(lot["buyer_premium"], 31.25)  # 25% margin tier
        self.assertEqual(lot["vat_on_hammer"], 0.0)
        self.assertEqual(lot["vat_on_premium"], 0.0)

    def test_sold_lot_under_ordinary_vat_reads_rates_from_tooltip(self):
        html = _catalogue_html([_lot_row(
            "6", "Barolo 2016, Cascina Nuova (4 bts)",
            base_price="200", hammer_price="200",
            ordinary_vat=(18, 22, 22))])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)
        lot = result.data["lots"][0]
        self.assertEqual(lot["buyer_premium"], 36.0)  # 200 * 18%
        self.assertEqual(lot["vat_on_hammer"], 44.0)  # 200 * 22%
        self.assertEqual(lot["vat_on_premium"], 7.92)  # 36 * 22%

    def test_unsold_lot_has_no_hammer_or_premium(self):
        html = _catalogue_html([_lot_row(
            "2", "Barbera d'Alba 2018 (2 bts)", base_price="50")])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)
        lot = result.data["lots"][0]
        self.assertFalse(lot["sold"])
        self.assertIsNone(lot["hammer_price"])
        self.assertIsNone(lot["buyer_premium"])

    def test_total_bottle_count_preferred_over_sub_counts(self):
        desc = ("Barbera d'Alba 2016 (1 bt) Spalla alta 2017 (1 bt) "
               "(Tot. 2 bts)")
        html = _catalogue_html([_lot_row("1", desc, base_price="50")])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertEqual(result.data["lots"][0]["quantity"], 2)

    def test_magnum_and_double_magnum_quantity_units(self):
        html = _catalogue_html([
            _lot_row("1", "Paleo 1998 (1 Mag)", base_price="100"),
            _lot_row("2", "Sassicaia 2001 (2 DMag)", base_price="200"),
        ])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertEqual(result.data["lots"][0]["quantity"], 1)
        self.assertEqual(result.data["lots"][1]["quantity"], 2)

    def test_multiple_sold_vintages_in_one_lot_leaves_vintage_null(self):
        desc = ("Pavillon Rouge 1998 (4 bts) Pavillon Rouge 1988 (1 bt) "
               "(Tot. 5 bts)")
        html = _catalogue_html([_lot_row("1", desc, base_price="200")])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertIsNone(result.data["lots"][0]["vintage"])

    def test_paginates_until_a_short_page(self):
        full_page = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)], total_pages=2)
        short_page = _catalogue_html(
            [_lot_row("11", "Wine 11 (1 bt)", base_price="10")])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): full_page, (ref.url, 2): short_page})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertEqual(len(result.data["lots"]), 11)

    def test_paginates_across_a_full_last_page_with_genuine_empty_next(self):
        """A genuine end-of-catalogue page still carries the auction's
        own title (confirmed real on the live site, pages far past the
        real last page) -- must NOT be mistaken for a truncation."""
        full_page = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)], total_pages=1)
        genuine_empty = "<title>ASTA VINI | Aste Bolaffi</title><html></html>"
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): full_page, (ref.url, 2): genuine_empty})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertEqual(len(result.data["lots"]), 10)

    def test_multi_page_catalogue_with_no_paginator_at_all_raises(self):
        """Review finding: every real multi-page catalogue observed so
        far carries a Laravel paginator with its own last-page number
        -- if a markup change ever dropped it, the stronger
        reconciliation check above would just go quiet (total_pages
        stays None) rather than catching a truncation. Treat a
        genuinely multi-page fetch with NO paginator at all as
        suspicious in itself."""
        page1 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)])  # no total_pages -- no <nav>
        page2 = _catalogue_html(
            [_lot_row("11", "Wine 11 (1 bt)", base_price="10")])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): page1, (ref.url, 2): page2})
        with self.assertRaises(ReconciliationMismatch):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_paginator_total_pages_mismatch_raises(self):
        """Review finding: the catalogue's own paginator (when present)
        states the true total page count -- a stronger check than the
        short-page heuristic, which a truncation could satisfy by
        chance (stopping exactly on what looks like a short last
        page)."""
        page1 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)], total_pages=3)
        page2 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(11, 16)])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): page1, (ref.url, 2): page2})
        with self.assertRaises(ReconciliationMismatch):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_paginator_total_pages_match_succeeds(self):
        page1 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)], total_pages=2)
        page2 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(11, 16)])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): page1, (ref.url, 2): page2})
        result = AsteBolaffiFetcher().fetch(session, ref)
        self.assertEqual(len(result.data["lots"]), 15)

    def test_empty_page_with_lost_title_raises(self):
        """Review finding: a page with zero lot rows AND no trace of
        the auction's own title (e.g. a transient redirect to the
        homepage) must not be mistaken for a genuine end of catalogue
        -- it would silently truncate the lot list."""
        full_page = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): full_page, (ref.url, 2): _redirect_html()})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_non_200_status_raises(self):
        html = _catalogue_html([_lot_row("1", "Wine 1 (1 bt)",
                                         base_price="10")])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html},
                              statuses={ref.url: 503})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_duplicate_lot_numbers_across_pagination_raises(self):
        page1 = _catalogue_html(
            [_lot_row(str(i), f"Wine {i} (1 bt)", base_price="10")
             for i in range(1, 11)], total_pages=2)
        # A short second page that (wrongly) repeats lot 1 -- a
        # pagination bug, not a real auction, must fail loud.
        page2 = _catalogue_html([_lot_row("1", "Wine 1 (1 bt)",
                                          base_price="10")])
        ref = self._ref()
        session = FakeSession(pages={
            (ref.url, 1): page1, (ref.url, 2): page2})
        with self.assertRaises(ReconciliationMismatch):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_lot_row_with_no_parseable_lot_number_raises(self):
        html = _catalogue_html(['<div class="row sezione-news lot-row">'
                                '<div class="news-left lot-description">'
                                '<h5 class="asta-title"><a href="#">'
                                '</a></h5>'
                                '<p class="lot-dida">Wine (1 bt)</p>'
                                '<p>Base asta: '
                                '<span class="asta-euro">&euro; 50</span>'
                                '</p></div></div>'])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_no_lot_rows_raises(self):
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): "<html></html>"})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_sold_lot_with_no_second_price_raises(self):
        # "Aggiudicato a" text present but no second .asta-euro span --
        # malformed/unexpected markup, must fail loud not guess.
        html = _catalogue_html(['<div class="row sezione-news lot-row">'
                                '<div class="news-left lot-description">'
                                '<h5 class="asta-title"><a href="#">'
                                'Lotto 1</a></h5>'
                                '<p class="lot-dida">Wine (1 bt)</p>'
                                '<p>Base asta: '
                                '<span class="asta-euro">&euro; 50</span>'
                                ' Aggiudicato a</p></div></div>'])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)

    def test_unparseable_ordinary_vat_tooltip_raises(self):
        html = _catalogue_html(['<div class="row sezione-news lot-row">'
                                '<div class="news-left lot-description">'
                                '<h5 class="asta-title"><a href="#">'
                                'Lotto 1</a></h5>'
                                '<p class="lot-dida">Wine (1 bt)</p>'
                                '<p>Base asta: '
                                '<span class="asta-euro">&euro; 50</span>'
                                ' Aggiudicato a : '
                                '<span class="asta-euro">&euro; 60</span>'
                                ' <span data-toggle="tooltip" '
                                'title="some unexpected wording">'
                                'Più IVA ordinaria</span>'
                                '</p></div></div>'])
        ref = self._ref()
        session = FakeSession(pages={(ref.url, 1): html})
        with self.assertRaises(MalformedResponse):
            AsteBolaffiFetcher().fetch(session, ref)


class MarginCommissionTests(unittest.TestCase):
    def test_flat_first_tier(self):
        self.assertEqual(_margin_commission(5000), 1250.0)  # 25%

    def test_progressive_across_tiers(self):
        # 250000*0.25 + 50000*0.225 = 62500 + 11250 = 73750
        self.assertEqual(_margin_commission(300000), 73750.0)


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from ingest.fetchers.koppe import KoppeFetcher
from ingest.models import AuctionRef

LIST_HTML = """
<a href="/de/auktionen/13">zur Auktion</a>
<a href="/de/auktionen/12">Ergebnisse ansehen</a>
<a href="/de/auktionen/10">Ergebnisse ansehen</a>
"""


def _lot_card(lot_no="1", *, price="6.000,- EUR", bids="1 Gebot",
              href_next=None, action_html="", lot_nr_text=None):
    bids_html = (f'({bids}) aktuell: <span class="bold">{price}</span>'
                 if price else f'({bids}) aktuell:')
    next_link = (f'<a href="/de/auktionen/10?page={href_next}"></a>'
                 if href_next else "")
    lot_nr_text = lot_nr_text if lot_nr_text is not None else f"LOT {lot_no}"
    return f"""
<div class="card">
  <div class="lot-nr d-flex justify-content-between p-2">{lot_nr_text}</div>
  <div class="artikel p-2">
    <div class="artikel-name bold">
      <p class="lot-card-artikel-name">Chateau Haut-Brion<br>Chateau Haut-Brion 1998</p>
    </div>
    <div class="ursprung">Pessac-Leognan</div>
    <div class="settings pt-2">
      <img title="Weinfarbe Rot">
      <span class="size">6,0 l</span>
      <span class="bundle">1 Imperial </span>
    </div>
  </div>
  <div class="auktion-card-footer mt-auto">
    <div class="all-bids px-2 text-center">
      {bids_html}
    </div>
    <div class="schaetzung text-center bold">6.000,- EUR - 12.000,- EUR</div>
    <div class="action p-2">{action_html}</div>
  </div>
</div>
{next_link}
"""


def _page(declared_total, *cards, final=True):
    suffix = ("– Ergebnisse dieser Weinauktion bei Koppe &amp; Partner."
              if final else "jetzt im Nachverkauf zum Festpreis kaufen.")
    meta = (f'<meta name="description" content="Test – Weinauktion #999 '
            f'(01.01.2026): {declared_total} Lots erlesener Weine '
            f'{suffix}">')
    return meta + "".join(cards)


LOT_HTML = _page(1, _lot_card())


class FakeResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code
        self.content = b""

    def raise_for_status(self):
        return None


class FakeSession:
    """Keyed by URL substring. A list-valued entry is consumed in order
    (one entry per matching call) -- simulates a transient failure
    followed by a successful retry. An Exception-valued entry is
    raised instead of returned, simulating the GET call itself
    raising. A URL with no matching key returns an empty 200 page (no
    lot cards) -- the same shape as a not-yet-real/nonexistent id."""

    def __init__(self, pages):
        self._pages = pages
        self.urls = []

    def get(self, url, timeout=None):  # pylint: disable=unused-argument
        self.urls.append(url)
        # A key only matches if nothing but a query string follows it
        # in url -- otherwise the bare listing key (itself a prefix of
        # every single auction-id's URL) would match an id probe too.
        for key in sorted(self._pages, key=len, reverse=True):
            idx = url.find(key)
            if idx == -1:
                continue
            remainder = url[idx + len(key):]
            if remainder == "" or remainder.startswith("?"):
                return self._resolve(key)
        return FakeResponse("")

    def _resolve(self, key):
        value = self._pages[key]
        if isinstance(value, list):
            value = value.pop(0) if value else FakeResponse("")
        if isinstance(value, Exception):
            raise value
        return value


def _patched_sleep(test_method):
    return patch("ingest.fetchers.koppe.time.sleep")(test_method)


class TestKoppeDiscover(unittest.TestCase):
    def test_returns_listed_results_only(self):
        """"zur Auktion" (still live, id 13) is excluded; ids below the
        listed window (1-9) and id 13 itself default to an empty,
        card-less page here, so neither backfill nor the pending-above
        check adds anything beyond the two "Ergebnisse ansehen" ids."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML)}))
        self.assertEqual([r.auction_id for r in refs], ["10", "12"])

    def test_backfills_an_id_below_the_listed_window(self):
        """Confirmed real, live (2026-12): ids below the listing's own
        lowest "Ergebnisse ansehen" id can still be real, closed
        auctions with a full lots page -- the listing itself no longer
        mentions them, so discover() must probe for them directly."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML),
            "auktionen/9": FakeResponse(_page(1, _lot_card())),
        }))
        self.assertIn("9", [r.auction_id for r in refs])

    def test_backfills_an_unlisted_id_inside_the_window(self):
        """id 11 sits strictly between the two "Ergebnisse ansehen" ids
        (10 and 12) in LIST_HTML but has no card of its own there --
        bounding the backfill by the lowest listed id instead of the
        highest would skip it entirely, never probing it at all."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML),
            "auktionen/11": FakeResponse(_page(1, _lot_card())),
        }))
        self.assertIn("11", [r.auction_id for r in refs])

    def test_does_not_backfill_a_below_window_id_without_the_final_marker(
            self):
        """Confirmed real, live: id order here is NOT date order (id
        5/#518 is chronologically OLDER than id 1/#521 despite being
        numbered lower), so "below the window" alone proves nothing
        about whether an id's own post-sale window has closed -- lot
        cards without the positive _FINAL_MARKER must not be
        backfilled."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML),
            "auktionen/9": FakeResponse(_page(1, _lot_card(), final=False)),
        }))
        self.assertNotIn("9", [r.auction_id for r in refs])

    @patch("builtins.print")
    def test_warns_but_does_not_ingest_an_id_above_the_window_with_cards(
            self, mock_print):
        """Confirmed real, live (2026-12): auction 16/#533 had a full,
        real lots page while still in its "Nachverkauf zum Festpreis"
        window and not yet linked with "Ergebnisse ansehen" -- ingesting
        it here could permanently archive a still-changing snapshot
        (see module docstring), so it must be reported, not fetched."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML),
            "auktionen/13": FakeResponse(_page(1, _lot_card(), final=False)),
        }))
        self.assertNotIn("13", [r.auction_id for r in refs])
        warning = "\n".join(str(c.args[0]) for c in mock_print.call_args_list)
        self.assertIn("13", warning)
        self.assertIn("##[warning]", warning)

    @_patched_sleep
    def test_raises_when_listing_page_unreadable(self, _mock_sleep):
        """Nothing has been discovered yet at this point, so raising is
        safe -- see the module docstring."""
        f = KoppeFetcher()
        with self.assertRaises(RuntimeError):
            f.discover(FakeSession({
                "https://www.weinauktion.de/de/auktionen":
                    FakeResponse("", status_code=500)}))

    def test_raises_when_listing_has_no_results_link_at_all(self):
        """A 200 response with no "Ergebnisse ansehen" link at all (a
        block/challenge page, a markup change) would otherwise silently
        zero out max_results, disabling the historical backfill loop
        too -- for any id the manifest doesn't already hold, that loop
        is the only route back to it. Nothing discovered yet to lose."""
        f = KoppeFetcher()
        with self.assertRaises(RuntimeError):
            f.discover(FakeSession({
                "https://www.weinauktion.de/de/auktionen":
                    FakeResponse("<a href=\"/de/auktionen/13\">zur "
                                 "Auktion</a>")}))

    @_patched_sleep
    @patch("builtins.print")
    def test_warns_when_a_backfill_candidate_is_unreadable(
            self, mock_print, _mock_sleep):
        """A probe that never returns anything readable is not the same
        claim as "genuinely no auction here" -- it must be visible, not
        silently indistinguishable from a confirmed, permanent gap."""
        f = KoppeFetcher()
        refs = f.discover(FakeSession({
            "https://www.weinauktion.de/de/auktionen": FakeResponse(LIST_HTML),
            "auktionen/9": FakeResponse("", status_code=500),
        }))
        self.assertNotIn("9", [r.auction_id for r in refs])
        warning = "\n".join(str(c.args[0]) for c in mock_print.call_args_list)
        self.assertIn("9", warning)
        self.assertIn("##[warning]", warning)


class TestKoppeFetch(unittest.TestCase):
    def _ref(self, aid="10"):
        return AuctionRef("koppe", aid,
                          url=f"https://www.weinauktion.de/de/auktionen/{aid}")

    def test_parses_lots(self):
        f = KoppeFetcher()
        session = FakeSession({"auktionen/10": FakeResponse(LOT_HTML)})
        result = f.fetch(session, self._ref())
        self.assertEqual(result.data["auction"]["id"], "10")
        lots = result.data["lots"]
        self.assertEqual(len(lots), 1)
        lot = lots[0]
        self.assertEqual(lot["lot_no"], "1")
        self.assertEqual(lot["region"], "Pessac-Leognan")
        self.assertEqual(lot["vintage"], "1998")
        self.assertEqual(lot["bottle_size"], "6,0 l")
        self.assertEqual(lot["hammer_price"], 6000.0)
        self.assertEqual(lot["color"], "Rot")

    def test_does_not_mistake_a_marketing_label_for_a_lot_number(self):
        """Confirmed real, live: a handful of cards per auction replace
        "LOT N" in .lot-nr with a marketing label instead ("TOP PRICE",
        "only 4 bottles worldwide" ...) -- a bare digit search over
        that text previously picked up incidental digits ("4") as if
        they were the lot's own number, colliding with the real lot 4.
        With no numeric neighbour on either side here to bracket it
        against (the only lot in this auction), the real number is
        never guessed -- the raw label moves to ``label`` and
        ``lot_no`` instead gets a unique, explicitly non-catalog
        positional id, since two cards sharing the same raw label text
        as their lot_no would otherwise look like the same lot to
        _flag_duplicate_lots (data/build_db.py) if their other fields
        also matched."""
        f = KoppeFetcher()
        card = _lot_card(lot_nr_text="only 4 bottles worldwide")
        session = FakeSession({"auktionen/10": FakeResponse(_page(1, card))})
        result = f.fetch(session, self._ref())
        lot = result.data["lots"][0]
        self.assertEqual(lot["lot_no"], "LABEL-1")
        self.assertEqual(lot["label"], "only 4 bottles worldwide")

    def test_recovers_the_real_number_of_a_bracketed_label_card(self):
        """Confirmed real, live: checked over the full archive at the
        time of this fix, a label card sitting between two numeric
        lot_no values always turns out to sit exactly where the gap
        between them says it does -- recoverable, unlike inferring a
        number from bare list position (a real gap in the site's own
        numbering, confirmed on id 13, shifts every lot after it by
        one)."""
        f = KoppeFetcher()
        cards = [_lot_card(lot_no="1"),
                _lot_card(lot_nr_text="TOP PRICE"),
                _lot_card(lot_no="3")]
        session = FakeSession({
            "auktionen/10": FakeResponse(_page(3, *cards))})
        result = f.fetch(session, self._ref())
        lot = result.data["lots"][1]
        self.assertEqual(lot["lot_no"], "2")
        self.assertEqual(lot["label"], "TOP PRICE")

    def test_does_not_guess_a_number_when_the_bracket_does_not_check_out(
            self):
        """Confirmed real, live (id 13): the site's own numbering can
        have a genuine gap that has nothing to do with a label card --
        a run of label cards must only be renumbered when the gap on
        either side of it exactly matches the run's own length, never
        guessed from a mismatched bracket. The raw label still moves
        to ``label`` and gets a unique positional ``lot_no`` rather
        than keeping the raw label text as lot_no (see the
        no-numeric-neighbour test above for why)."""
        f = KoppeFetcher()
        cards = [_lot_card(lot_no="1"),
                _lot_card(lot_nr_text="TOP PRICE"),
                _lot_card(lot_no="4")]
        session = FakeSession({
            "auktionen/10": FakeResponse(_page(3, *cards))})
        result = f.fetch(session, self._ref())
        lot = result.data["lots"][1]
        self.assertEqual(lot["lot_no"], "LABEL-2")
        self.assertEqual(lot["label"], "TOP PRICE")

    def test_two_unresolved_same_label_cards_get_distinct_lot_numbers(self):
        """Review finding, confirmed real: two separate cards sharing
        the exact same unresolved marketing label (e.g. both "TOP
        PRICE") used to both end up with lot_no equal to that same raw
        text and label=None -- if their other fields also happened to
        match (plausible: two half-cases of the same wine, same
        price), _flag_duplicate_lots (data/build_db.py) keys on
        (auction_id, lot_no) plus content and would wrongly flag the
        second one as a DUP_CANDIDATE, a genuine lot excluded from
        downstream price analysis as if it were a duplicate row."""
        f = KoppeFetcher()
        cards = [_lot_card(lot_nr_text="TOP PRICE"),
                _lot_card(lot_nr_text="TOP PRICE")]
        session = FakeSession({
            "auktionen/10": FakeResponse(_page(2, *cards))})
        result = f.fetch(session, self._ref())
        lot_nos = [lot["lot_no"] for lot in result.data["lots"]]
        self.assertEqual(len(lot_nos), len(set(lot_nos)))
        for lot in result.data["lots"]:
            self.assertEqual(lot["label"], "TOP PRICE")

    def test_captures_price_sold_without_live_bids(self):
        """Confirmed real, live (auction 1/#521): a lot with zero live
        bids has no ".bold" price span at all, but can still have been
        sold afterwards at its own asking price, shown only in the
        card's own action link -- diffing a live fetch against its own
        historical capture caught 121 of 1017 lots silently losing a
        real price this way."""
        f = KoppeFetcher()
        card = _lot_card(price=None, bids="0 Gebote",
                         action_html="Verkauft für 240,- EUR")
        session = FakeSession({"auktionen/10": FakeResponse(_page(1, card))})
        result = f.fetch(session, self._ref())
        lot = result.data["lots"][0]
        self.assertEqual(lot["hammer_price"], 240.0)
        # Kept verbatim, not reconstructed -- "Verkauft" (fixed-price
        # after-sale) vs "Versteigert" (actual hammer price) can't be
        # told apart again once collapsed into a bare number.
        self.assertEqual(lot["hammer_price_raw"], "Verkauft für 240,- EUR")

    def test_leaves_price_none_when_truly_unsold(self):
        f = KoppeFetcher()
        card = _lot_card(price=None, bids="0 Gebote", action_html="Ansehen")
        session = FakeSession({"auktionen/10": FakeResponse(_page(1, card))})
        result = f.fetch(session, self._ref())
        self.assertIsNone(result.data["lots"][0]["hammer_price"])

    def test_raises_on_lot_count_mismatch(self):
        """Confirmed real, live: the auction's own declared total is
        exact (checked against several fully-paginated real auctions)
        -- a collected count that disagrees with it must not be
        silently archived as if nothing were missed."""
        f = KoppeFetcher()
        session = FakeSession({
            "auktionen/10": FakeResponse(_page(2, _lot_card()))})
        with self.assertRaises(RuntimeError):
            f.fetch(session, self._ref())

    @_patched_sleep
    def test_raises_when_a_later_page_request_fails(self, _mock_sleep):
        """A page beyond the first failing (non-200 or a raised
        exception) must not be silently treated as the end of the
        auction's lots -- the original bug this fetcher had."""
        f = KoppeFetcher()
        session = FakeSession({
            "auktionen/10?page=2": FakeResponse("", status_code=500),
            "auktionen/10": FakeResponse(_page(2, _lot_card(href_next="2"))),
        })
        with self.assertRaises(RuntimeError):
            f.fetch(session, self._ref())

    @_patched_sleep
    def test_retries_a_transient_failure(self, _mock_sleep):
        f = KoppeFetcher()
        session = FakeSession({
            "auktionen/10": [FakeResponse("", status_code=500),
                             FakeResponse(LOT_HTML)],
        })
        result = f.fetch(session, self._ref())
        self.assertEqual(len(result.data["lots"]), 1)

    @_patched_sleep
    def test_raises_when_get_itself_raises(self, _mock_sleep):
        f = KoppeFetcher()
        session = FakeSession({"auktionen/10": ConnectionError("boom")})
        with self.assertRaises(RuntimeError):
            f.fetch(session, self._ref())

    def test_raises_when_a_page_with_lots_has_no_declared_total(self):
        """If the auction's own declared-total text ever stops matching
        (a markup change), the count-mismatch check below must not
        just silently switch itself off -- see module docstring."""
        f = KoppeFetcher()
        session = FakeSession({"auktionen/10": FakeResponse(_lot_card())})
        with self.assertRaises(RuntimeError):
            f.fetch(session, self._ref())

    def test_captures_name_and_date_from_the_page(self):
        f = KoppeFetcher()
        session = FakeSession({"auktionen/10": FakeResponse(LOT_HTML)})
        result = f.fetch(session, self._ref())
        self.assertEqual(result.data["auction"]["name"], "Test")
        self.assertEqual(result.data["auction"]["date"], "01.01.2026")


if __name__ == "__main__":
    unittest.main()

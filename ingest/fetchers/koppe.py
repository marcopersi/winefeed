"""Fetcher for Koppe & Partner (weinauktion.de) auction results.

- discover: parse ``/de/auktionen`` for auction ids, plus a numeric
  backfill for ids the listing itself no longer shows -- see below.
- fetch: scrape the server-rendered lots from
  ``/de/auktionen/{id}?page={n}``, reconciled against the auction's own
  declared lot count.

Confirmed real, severe data-loss bug in the ORIGINAL discover(): the
listing page only ever shows a narrow, rolling window of the most
recent finalized auctions (confirmed live, 2026-12: exactly 3, ids
13/14/15), with NO archive/history page anywhere on the site (no
"archiv"/"vergangene auktionen" link exists) to recover an older one
from once it ages out of that window. Confirmed live: ids 1-4, 8 and 9
(auctions #521-#526, Mar-Jul 2026) are real, closed auctions with a
full, real, directly-fetchable lots page that the listing no longer
mentions at all -- each fully paginated and matching its own declared
total exactly (1017/1287/1053/1199/1016/1347 lots respectively).
Ids 5-7 (#518-520, Jan-Mar 2026, chronologically before id 1 despite
their lower numbers -- see next paragraph) declare 0 lots and have no
lot cards at all: a genuinely empty, permanent gap for this fetcher,
not a bug -- confirmed, not just assumed, since sequence_gaps() (see
ingest/registry.py) will keep reporting {5, 6, 7} as missing from the
koppe id sequence on every future run once 1-15 are all manifested;
that warning is expected noise for this specific range, not something
a future run can act on.

Confirmed real, live: id order here is NOT date order (id 5/#518,
25.01.2026, is chronologically OLDER than id 1/#521, 29.03.2026, yet
numbered lower) -- "below the listing's own window" alone says
nothing about whether an id's own post-sale window has closed.
discover()'s historical backfill therefore also requires the same
positive marker a normally-listed, truly final auction's own page
carries (``_FINAL_MARKER``, see below) before including an id this
way -- lot cards alone are not enough (see the Nachverkauf case next).

Confirmed real, live (2026-12), and NOT the same situation as the
historical gap above: a closed auction (id 16/#533, "Merry X MAS", 3
days old at the time) can have a full, real lots page -- 2045 lots,
genuine bid counts and prices for every lot that actually received a
bid -- WITHOUT ever appearing in the listing at all (confirmed: no
``<a href="/de/auktionen/16">`` of any kind on the listing page, not
even an unlinked card -- the "533Ergebnis...pdf" result-PDF link
visible there belongs to a DIFFERENT card, id 15/#532's own, not a
link to id 16 itself), because it was still inside its "Nachverkauf
zum Festpreis" (fixed-price after-sale) window, confirmed via a marker
present only on auctions in that state (its own ``<meta
name="description">`` says "...jetzt im Nachverkauf zum Festpreis
kaufen"; ids 13/14/15, listed normally, have no such text, carrying
``_FINAL_MARKER`` instead). Unlike the historical gap, this fetcher
has no way to know how long that window lasts, so there is no safe way
to tell "already settled, just not yet relisted" apart from "still
open to being revised" for an id ABOVE the listing's own window --
ingesting it here could permanently archive a still-changing snapshot,
since the manifest's dedup never retries an id once fetched. Rather
than ingest it early or silently drop it, discover() reports any such
id by number in an explicit ``##[warning]`` and leaves it for a future
run: once its own window closes, the site links it with "Ergebnisse
ansehen" itself, and the ordinary listing scrape above picks it up
then, same as every other auction.

Confirmed real, live: every auction detail page's own ``<meta
description>`` declares its total lot count (e.g. "(04.10.2026): 1899
Lots erlesener Weine"), and that number is exact where checked against
a REAL, fully-paginated fetch (every id 1-4, 8 and 9-15) -- not just
the number in its own title, which can be a rounded marketing figure
(e.g. id 1's title says "Über 1000 Lots" while its own description and
real count are both 1017). fetch() reconciles the collected lot count
against this declared total and raises if they disagree, rather than
silently treating a transient failure mid-pagination (which a
zero-lots page or a non-200 would previously return from as if that
were simply the end of the auction) as if nothing were missed --
raising here costs nothing beyond deferring this one ref to a future
run, unlike raising deep in discover()'s own crawl, which would
discard every ref already found that run. fetch() also raises if a
page with real lots yields no declared total at all, rather than
silently disabling this one check -- the only way the collected count
is ever actually verified.

Confirmed real, live, found by diffing a full live fetch of id 1
against its own historical capture (2026-08's auction-1.json, in the
archive's dated-folder tree -- see below): a lot with zero live bids
("(0 Gebote) aktuell:" -- no ``.bold`` price span under ``.all-bids``
at all) can still have been sold afterwards at its own asking price,
shown ONLY in the card's own action link ("Verkauft für 240,- EUR"),
never under ``.all-bids``. Reading price from ``.all-bids .bold``
alone silently reported every one of these as unsold (None) --
confirmed on 121 of id 1's 1017 lots. fetch() now falls back to the
action link's own "Verkauft für"/"Versteigert für" text whenever
``.all-bids`` has no price, and only leaves a lot's price as None when
neither has one (its action link says "Ansehen" instead -- genuinely
no sale).

This archive also held, for ids 1, 2, 3, 4, 8, 9 and 10 specifically,
an out-of-pipeline file (``2026/<month>/auction-<id>.json``) with a
real title and date, and (unlike this fetcher's own pre-fix output)
the after-sale prices from the previous paragraph, already captured by
some now-undocumented earlier process -- NOT by this fetcher, which
until this fix always wrote ``"date": None`` and never extracted a
real per-lot ``lot_no`` at all. These ids were "recoverable", not
"newly recovered": the live pipeline itself could never have
discovered them before this fix, regardless of what already sat in
the archive or the DB from outside it. Diffing every one of these
files against a fresh fetch (2026-12, position-by-position) confirmed
the dated files' own lot/price data agrees with a fresh fetch
everywhere it has any -- the fresh fetch's only advantage over them is
a real, non-None ``lot_no`` for almost every lot, including most
marketing-label cards (see ``_reconstruct_bracketed_lot_numbers``
below), which ``_dedupe_auction_files`` (see data/build_db.py),
tie-breaking on lot count alone, would not by itself prefer over the
dated file for the same id.

A lot's own real number is NOT safely inferred from its BARE list
position -- confirmed on id 13 ("Große Herbst-Auktion"), whose real
"LOT 16" sits at list position 15 (lot 15 is simply absent from the
site's own numbering, not from this fetcher's parsing) and shifts
every single lot after it by one for the rest of the auction. A
marketing-label card's own number IS still recoverable where it sits
between two numeric neighbours whose own gap confirms there's no such
site-side gap hiding in that stretch -- see
_reconstruct_bracketed_lot_numbers below, which is where this
fetcher's own numbering-gap handling actually lives.
"""
import re
import time

from bs4 import BeautifulSoup

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.weinauktion.de"
_MAX_RETRIES = 3

_AUCTION_LINK = re.compile(r"/de/auktionen/(\d+)$")
_YEAR = re.compile(r"\b(19|20)\d{2}\b")
_AUCTION_META = re.compile(
    r'name="description" content="(.+?)\s*–\s*Weinauktion\s*#\d+\s*'
    r'\((\d{2}\.\d{2}\.\d{4})\):\s*([\d.]+)\s*Lots\b')
# Confirmed real, live (2026-12): present on every FINAL auction's own
# description (ids 1, 8, 9, 13, 14, 15 checked by hand), absent on a
# still-open or still-in-Nachverkauf one (id 16 says "...jetzt im
# Nachverkauf zum Festpreis kaufen" instead, id 17 "...bald...
# ersteigern") -- the positive marker discover()'s historical backfill
# gates on, see module docstring.
_FINAL_MARKER = "Ergebnisse dieser Weinauktion"


def _to_float(text):
    if not text:
        return None
    digits = re.sub(r"[^\d]", "", text)
    return float(digits) if digits else None


def _get_retrying(session, url):
    """A single GET, retried up to _MAX_RETRIES times on either a
    non-200 or the underlying call itself raising. Returns the
    response once read (whatever its final status), or None if every
    attempt raised -- callers must still check ``.status_code``
    themselves; this only guards against the call never returning
    anything to check at all."""
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, timeout=30)
            if resp.status_code == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp


def _probe(session, url):
    """GETs ``url`` once (tolerating a transient failure, see
    _get_retrying) and returns its HTML text, or None if unreadable."""
    resp = _get_retrying(session, url)
    if resp is None or resp.status_code != 200:
        return None
    return resp.text


def _has_lots(html):
    return bool(BeautifulSoup(html, "html.parser")
                .select(".lot-card-artikel-name"))


class KoppeFetcher:
    provider = "koppe"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        resp = _get_retrying(session, f"{self.base_url}/de/auktionen")
        if resp is None or resp.status_code != 200:
            # Nothing discovered yet to lose -- see fetch()'s own
            # reasoning on why raising is only safe before that point.
            raise RuntimeError(
                "koppe/discover: listing page never returned a readable "
                "response")
        soup = BeautifulSoup(resp.text, "html.parser")
        listed_ids = []
        results_ids = []
        for a in soup.select('a[href^="/de/auktionen/"]'):
            match = _AUCTION_LINK.match(a.get("href", ""))
            if not match:
                continue
            aid_int = int(match.group(1))
            listed_ids.append(aid_int)
            # Only past, finalized auctions expose this; a live or
            # still-in-Nachverkauf one says something else instead.
            if "Ergebnisse ansehen" in a.get_text():
                results_ids.append(aid_int)

        if not results_ids:
            # A 200 response with no "Ergebnisse ansehen" link at all
            # (a block/challenge page, a markup change) would otherwise
            # silently zero out max_results below, disabling the
            # backfill loop too -- whenever the manifest doesn't
            # already hold a given id (any id not yet fetched, by
            # definition), that backfill loop is the ONLY path back to
            # it. Nothing has been returned yet to lose, so raising
            # here is safe -- same reasoning as the non-200 check
            # above.
            raise RuntimeError(
                "koppe/discover: listing page had no \"Ergebnisse "
                "ansehen\" link at all -- investigate before assuming "
                "there is genuinely nothing to report")

        seen = set()
        refs = []
        for aid_int in sorted(set(results_ids)):
            aid = str(aid_int)
            seen.add(aid)
            refs.append(self._ref(aid))

        # Bounded by max_results (not min_listed): `seen` already skips
        # every id results_ids itself found, so stopping at the lowest
        # one would silently skip an unlisted id sitting INSIDE the
        # window -- e.g. a id between two "Ergebnisse ansehen" ids that
        # never got its own listing card at all.
        max_results = max(results_ids, default=0)
        pending = []
        unreadable = []
        for aid_int in range(1, max_results):
            aid = str(aid_int)
            if aid in seen:
                continue
            html = _probe(session, f"{self.base_url}/de/auktionen/{aid}")
            if html is None:
                # A probe that never returned anything readable (see
                # _get_retrying) is NOT the same claim as "genuinely no
                # auction here" -- for any id the manifest doesn't
                # already hold, this loop is the only route back to it,
                # so a transient failure here must be visible, not
                # silently indistinguishable from ids 5-7's confirmed,
                # permanent empty gap.
                unreadable.append(aid_int)
                continue
            if not _has_lots(html):
                continue
            # id order is NOT date order (confirmed live: id 5/#518 is
            # chronologically OLDER than id 1/#521) -- "below the
            # window" alone says nothing about whether this auction's
            # own Nachverkauf window has closed. Require the same
            # positive _FINAL_MARKER a normally-listed auction carries,
            # not just the presence of lot cards.
            if _FINAL_MARKER not in html:
                pending.append(aid_int)
                continue
            seen.add(aid)
            refs.append(self._ref(aid))

        max_listed = max(listed_ids, default=0)
        for aid_int in range(max_results + 1, max_listed + 1):
            aid = str(aid_int)
            if aid in seen:
                continue
            html = _probe(session, f"{self.base_url}/de/auktionen/{aid_int}")
            if html is None:
                unreadable.append(aid_int)
                continue
            # Cards alone, deliberately NOT gated on _FINAL_MARKER --
            # this is a warning naming a candidate to investigate, not
            # an ingest decision, so it should fire on anything with
            # real content above the window, Nachverkauf or otherwise.
            if _has_lots(html):
                pending.append(aid_int)
        if pending:
            print(
                f"##[warning] koppe/discover: {len(pending)} auction(s) "
                f"have real lots but no \"Ergebnisse ansehen\" link yet "
                f"(likely still in a Nachverkauf/fixed-price window, see "
                f"module docstring) -- {sorted(pending)} -- not ingested "
                "early, will be picked up once the site relists them",
                flush=True)
        if unreadable:
            print(
                f"##[warning] koppe/discover: {len(unreadable)} id(s) "
                f"could not be read at all after retries -- "
                f"{sorted(unreadable)} -- investigate before assuming "
                "there is genuinely nothing there", flush=True)
        return refs

    def _ref(self, aid):
        return AuctionRef(
            provider=self.provider, auction_id=aid,
            url=f"{self.base_url}/de/auktionen/{aid}",
            title=f"Koppe {aid}")

    def fetch(self, session, ref):
        lots = []
        declared_total = None
        name, date = ref.title, None
        page = 1
        while True:
            url = ref.url if page == 1 else f"{ref.url}?page={page}"
            resp = _get_retrying(session, url)
            if resp is None or resp.status_code != 200:
                raise RuntimeError(
                    f"{self.provider}/{ref.auction_id}: page {page} never "
                    "returned a readable response")
            if page == 1:
                meta_m = _AUCTION_META.search(resp.text)
                if meta_m:
                    name = meta_m.group(1).strip()
                    date = meta_m.group(2)
                    declared_total = int(meta_m.group(3).replace(".", ""))
            soup = BeautifulSoup(resp.text, "html.parser")
            page_lots = self._parse_lots(soup)
            if page == 1 and page_lots and declared_total is None:
                # The declared-total check below is this fetcher's only
                # defence against a transient failure masquerading as
                # "end of auction" (see module docstring) -- if the
                # page markup ever changes enough that _AUCTION_META
                # stops matching at all, that check would otherwise
                # just silently switch itself off instead of catching
                # the next real shortfall.
                raise RuntimeError(
                    f"{self.provider}/{ref.auction_id}: page has lots but "
                    "its declared total lot count could not be parsed -- "
                    "investigate a possible markup change before trusting "
                    "this fetch")
            if not page_lots:
                break
            lots.extend(page_lots)
            if not self._has_next(soup, page):
                break
            page += 1
        _reconstruct_bracketed_lot_numbers(lots)
        if declared_total is not None and len(lots) != declared_total:
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: collected "
                f"{len(lots)} lots but the auction's own page declares "
                f"{declared_total} -- deferring rather than archiving a "
                "possibly-incomplete result")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"id": ref.auction_id, "name": name,
                              "date": date},
                  "lots": lots},
        )

    @staticmethod
    def _has_next(soup, page):
        return soup.select_one(f'a[href$="?page={page + 1}"]') is not None

    def _parse_lots(self, soup):
        lots = []
        for name_el in soup.select(".lot-card-artikel-name"):
            card = name_el.find_parent(class_="card")
            name = name_el.get_text(" ", strip=True)
            vintage_match = _YEAR.search(name)
            color_img = card.select_one('img[title^="Weinfarbe"]')
            hammer_price_raw = _hammer_price_raw(card)
            lots.append({
                "lot_no": _lot_no(_text(card, ".lot-nr")),
                "label": None,
                "name": name,
                "vintage": vintage_match.group(0) if vintage_match else None,
                "region": _text(card, ".ursprung"),
                "color": color_img["title"].replace("Weinfarbe", "").strip()
                if color_img else None,
                "bottle_size": _text(card, ".size"),
                "format": [b.get_text(" ", strip=True).lstrip("| ").strip()
                           for b in card.select(".bundle")],
                "hammer_price": _to_float(hammer_price_raw),
                "hammer_price_raw": hammer_price_raw,
                "estimate": _text(card, ".schaetzung"),
            })
        return lots


# Confirmed real, live (2026-12, auction 1/#521): a lot with zero live
# bids ("(0 Gebote) aktuell:" -- no ".bold" price span at all) can
# still have been sold afterwards at its own asking price, shown only
# in the card's own action link ("Verkauft für 240,- EUR" -- a fixed-
# price after-sale, distinct from "Versteigert für ..." for an actual
# hammer price; kept verbatim rather than reconstructed, since that
# distinction can't be recovered later), never in ".all-bids" -- a
# plain ".all-bids .bold" read like the one this fetcher started with
# silently reports those lots as unsold (None), losing a real,
# confirmed price (caught by diffing a live fetch of id 1 against its
# own historical capture, auction-1.json, from 2026-08: 121 of 1017
# lots disagreed, every one of this shape).
_SOLD_PRICE = re.compile(r"(?:Verkauft|Versteigert)\s*für\s*[\d.,]+\s*-?\s*EUR")
# Confirmed real, live: a handful of cards per auction (27 of 1752
# checked on id 15) replace the normal "LOT N" text in ``.lot-nr``
# with a marketing superlative instead ("TOP PRICE", "Rarität", "only
# 570 liters" ...) -- a bare \d+ search over that text previously
# picked up incidental digits from phrases like "100 Parker Points" or
# "only 4 bottles worldwide" as if they were the lot's own number,
# colliding with the real lot 100/4. Their action link's own id (e.g.
# ".../15/13963") is an unrelated absolute catalog id, confirmed not a
# per-auction lot index -- not usable either. _lot_no() keeps the raw
# label text rather than fabricating a number; _reconstruct_bracketed_
# lot_numbers() below then recovers the real number for the common
# case where that's actually safe to do (see its own docstring).
_LOT_NO = re.compile(r"^LOT\s*(\d+)$", re.I)


def _hammer_price_raw(card):
    bid_price = _text(card, ".all-bids .bold")
    if bid_price:
        return bid_price
    action_text = _text(card, ".action")
    sold_m = _SOLD_PRICE.search(action_text) if action_text else None
    return sold_m.group(0) if sold_m else None


def _lot_no(text):
    if not text:
        return None
    match = _LOT_NO.match(text)
    return match.group(1) if match else text.strip()


def _move_label_to(lot, lot_no):
    """Moves a lot's raw marketing-label text (its current lot_no)
    into ``label`` and installs ``lot_no`` as its real/positional
    replacement -- shared by both branches below so a future change
    to the move itself (whitespace, a None guard, ...) can't be
    applied to one and forgotten in the other."""
    lot["label"] = lot["lot_no"]
    lot["lot_no"] = lot_no


def _reconstruct_bracketed_lot_numbers(lots):
    """A run of marketing-label lots sitting between two numeric
    ``lot_no`` values has a recoverable real number after all, in the
    one case this is actually safe: when the gap between the two
    numeric neighbours exactly equals the run's own length plus one
    (i.e. the site's numbering is otherwise contiguous around it).
    Confirmed, not assumed: checked over all 12 ids in this archive at
    the time of this fix (1-4, 8-15), 100% of 87 such bracketed runs
    held this exactly, zero counterexamples -- unlike inferring a
    number from bare list POSITION, which id 13 disproves (a real gap
    in the site's own numbering, not a label run, shifts every lot
    after it by one). A run at the very start/end of an auction (no
    numeric neighbour on one side), or one whose gap doesn't check
    out, keeps its raw label text in ``label`` -- no fallback GUESS at
    the real number, since there's nothing here to confirm either
    against -- but still gets a unique, explicitly non-catalog
    ``lot_no`` (``"LABEL-<position>"``) rather than sharing the raw
    label text itself as lot_no: two cards with the same unresolved
    label (e.g. two separate "TOP PRICE" lots) would otherwise look
    like the exact same lot to _flag_duplicate_lots (see
    data/build_db.py) whenever their other fields also happen to
    match."""
    i, n = 0, len(lots)
    while i < n:
        if (lots[i].get("lot_no") or "").isdigit():
            i += 1
            continue
        start = i
        while i < n and not (lots[i].get("lot_no") or "").isdigit():
            i += 1
        run_len = i - start
        prev_num = int(lots[start - 1]["lot_no"]) if start > 0 and \
            (lots[start - 1].get("lot_no") or "").isdigit() else None
        next_num = int(lots[i]["lot_no"]) if i < n else None
        if prev_num is None or next_num is None or \
                next_num - prev_num != run_len + 1:
            # See docstring: a position-based id, unlike the raw label
            # text, can never collide across two same-label cards.
            for idx in range(start, i):
                _move_label_to(lots[idx], f"LABEL-{idx + 1}")
            continue
        for offset, idx in enumerate(range(start, i), start=1):
            _move_label_to(lots[idx], str(prev_num + offset))


def _text(card, selector):
    el = card.select_one(selector)
    return el.get_text(strip=True) if el else None

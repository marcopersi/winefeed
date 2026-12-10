"""Fetcher for Besch Cannes Auction (cannesauction.com) results.

- discover: parse ``/past-auctions-results-lots-catalogues`` for auction
  links (``/auctions/{id}-{slug}``), across EVERY page of its listing
  (``?page=N``) -- confirmed real, substantial bug (Phase-2 audit,
  2026-11-25): the listing is paginated 26+ pages deep, but this only
  ever read page 1 (~12 most recent auctions) with no pagination at
  all, so 108+ older auctions were never fetched despite being fully
  available. Stops at the first page that returns no new auction
  links, rather than a hardcoded page count, so it keeps working as
  the site grows. The numbering is shared across every sale this house
  runs (wine, jewellery, art, cars, legal/seizure sales ...), so it has
  real, permanent gaps of its own (confirmed live: several ids below
  the oldest archived one return a genuine 404 even with a throwaway
  slug) -- not a discovery bug, nothing to backfill.

- fetch: found and fixed a confirmed, severe, live data-loss bug --
  the auction's own lot listing is itself paginated (``?page=N``, a
  fixed page size confirmed live), and this used to only ever read
  page 1. Confirmed live: one auction (id 400) has 33 list pages (~792
  lots); only the first 24 were ever captured, a ~97% loss, with no
  error of any kind (the fetcher returns a normal, non-empty, cleanly
  parsed result either way). Now follows the listing's own last-page
  link, raising if a page before the last one returns no cards (the
  same "quietly stop early" bug already fixed for winebarrel/koppe),
  or if a page repeats a lot URL already seen on an earlier page
  (``?page=N`` quietly re-serving an earlier page's content would
  otherwise archive the same lots twice rather than losing anything,
  just as wrong and easy to miss since the fetch still "succeeds").
  A lot whose own detail page can't be read after retries now defers
  the WHOLE sale (raises) rather than archiving it with no name or
  vintage: with up to ~900 detail requests for one sale, a single
  transient failure is the likeliest way to lose data here, and once
  archived the manifest never retries it. The sale's own date is now
  captured (see ``_sale_date``) and used for two more deferrals, both
  raising rather than archiving: a sale less than a week old (this
  house's December wine sale has historically landed right at month
  end -- confirmed: ids 131 and 400 both on the 28th-29th -- so the
  monthly cron, on the 1st, landing just after it is the expected
  case, not an edge case), and a sale under 60 days old with real
  lots but not ONE posted result at all (a sale fetched before its
  results were entered would otherwise be archived as if every lot
  went unsold, permanently -- bounded to 60 days because id 348's
  dated backup, 212 lots, 0 sold, over 3 years old, is a genuinely,
  permanently all-unsold sale that an unbounded version of this check
  would defer forever and never archive). A sale with real lots but
  NO date on the page raises outright, rather than archiving a
  field that can never be recovered later as simply missing (checked
  live: every sale with real lots has one). Two more checks catch a
  detail-page markup change or a non-wine sale the denylist below
  misses: a raise if none of the FIRST page's own lots come back with
  a description (cheap -- before spending a request on every
  remaining lot), and, for the sale as a whole, if more than 5% of
  all its lots have none (every wine sale of real size checked has
  an empty rate of exactly 0%).

  This house's own numbering also mixes in non-wine sales (jewellery,
  art, cars, legal/judicial seizure sales ...), confirmed to carry
  real lots of their own -- and confirmed, live, to get swept up by
  the SAME ``.shop-item`` scraping used for wine, with no category
  check at all: e.g. id 197 ("Collection du musee des automates", a
  musical-automaton auction) had 4 lots archived with full
  descriptions, scraped from paragraphs whose only "wine" signal was
  the word "Année" (year) used in a completely unrelated sense. Now
  skipped (and printed, not silenced, so a wrong skip still shows in
  a run's own log) at the cost of a single, cheap page-1 request (no
  listing pagination, no per-lot detail fetch) whenever the auction's
  own <title> matches a denylist of this house's own known non-wine
  sale types AND has no wine word of its own -- the second half is a
  deliberate, defensive guard, not a response to an observed
  collision: this house's own vocabulary isn't guaranteed to stay
  disjoint between wine and non-wine sales over time, even though no
  live title checked so far needs the override to stay on the full
  path. Confirmed by calling fetch() itself (not a slug-only check)
  against every one of the 310 auctions live on the site at the time
  of this fix, 79 of them with a known-complete dated archive that
  genuinely holds lots (112 ids have SOME dated archive, but 33 of
  those hold zero lots either there or live -- a pre-existing site
  characteristic, not something this fix can recover): zero denylist
  matches among every title that archive confirms is really wine. So
  the asymmetric risk (missing real wine lots) stays on the safe
  side -- anything NOT confirmed non-wine is treated as wine and
  gets the full, expensive path rather than being guessed away, and
  that matters in practice: one ambiguous, ordinary-looking title
  with no denylist word at all ("Les 28 décembre 2016, lot 1 à 700",
  id 175) turned out to be a genuine, un-backed-up wine sale, cut
  from 700 lots to 24 by the pagination bug described above --
  exactly the kind of sale an aggressive denylist would have skipped
  and permanently lost instead. Released from the manifest in this
  PR and re-fetched (all 700 lots, confirmed against the archive).

  Known, deliberately out of scope for this fix (reported, not lost --
  confirmed by diffing a full live fetch of id 400 against its dated
  backup: identical prices and sold counts, zero text lost, only a
  field-alignment difference): ``_appellation`` takes the first quoted
  string of the matched detail-page paragraph, which is sometimes the
  cuvée name in quotes (e.g. ``CÔTE DE BROUILLY "CUVEE ZACCHARIE"``)
  rather than a true appellation, and ``description``/``appellation``/
  ``remarks`` are split into separate fields by the historical import
  this fetcher's own output still carries as one combined paragraph --
  a pre-existing data-quality difference, not a loss, left for a
  separate, dedicated fix.
"""
import datetime
import re
import time

from bs4 import BeautifulSoup

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.cannesauction.com"

_MAX_RETRIES = 3

# This house's own known non-wine sale categories (confirmed by calling
# fetch() itself against every one of the 310 auctions live on the site at
# the time of this fix, 79 of them with a known-complete dated archive that
# genuinely holds lots: zero false positives against any title-confirmed
# wine sale). Anything
# NOT matching this -- including an ambiguous or title-less sale -- is
# treated as wine (see module docstring): the asymmetric cost of an
# occasional wasted full fetch on a non-wine sale is far cheaper than
# silently losing a real one.
_NON_WINE = re.compile(
    r"diamant|bijou|jewel|jewellery|\bgem\b|pearl|perle|gold coin"
    r"|\bcoins?\b|monnaie|m[ée]daille|numismat"
    r"|montre|\bwatch"
    r"|tableau|peinture|painting|sculpture|art[- ]contempor|art moderne"
    r"|impressionist|decorative art|arts? d[ée]coratif|asian art|tribal"
    r"|c[ée]ramique|\bceramic|gall[ée]|arts[- ]passion"
    r"|voiture|automobile|\bcars?\b|motorcycle|\bmoto\b|rolls[- ]royce"
    r"|harley"
    r"|agrasc|judiciaire|judicial|legal auction|\bmandat"
    r"|\bmode\b|fourrure|\bfurs?\b|leather|maroquinerie|luggage|bagage"
    r"|fashion|griff"
    r"|bande dessin[ée]e|\bbd\b|comics|figurine|maquette|automate"
    r"|\btoys?\b|jouet"
    r"|parfum|perfume"
    r"|orchestre"
    r"|chanel|hermes|vuitton|\bdior\b|gucci|\biran\b|stylo",
    re.I)

# Overrides _NON_WINE when a title matches both (see module docstring):
# this house's own vocabulary for a non-wine category is not disjoint
# from how it titles its own wine sales (a charity wine day at its own
# venue, an estate sale that turns out to be a wine cellar ...).
_WINE = re.compile(
    r"\bvins?\b|wine|alcool|spirit|champagne|whisk|cognac|chartreuse"
    r"|armagnac|\bcave\b|cellar|\bcru\b|\brhum\b|liqueur",
    re.I)


class BeschCannesFetcher:
    provider = "besch-cannes"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        refs = []
        seen = set()
        page = 1
        while True:
            url = (f"{self.base_url}/past-auctions-results-lots-catalogues"
                   f"?page={page}")
            resp = _get_retrying(session, url)
            if resp is None or resp.status_code != 200:
                # Confirmed live (2026-12-10): well past the real last
                # page (checked up to page=100), the listing always
                # answers with a clean 200 and zero links -- it never
                # returns a non-200. So exhausting retries here on ANY
                # page is a genuine transport/server failure, not the
                # listing's own way of saying "that's everything" --
                # unlike page 1, there WAS something to lose: silently
                # `break`-ing used to return only the earlier pages as a
                # successful discovery, omitting however many older
                # auctions the remaining pages hold with no error at all.
                raise RuntimeError(
                    f"besch-cannes/discover: listing page {page} never "
                    "returned a readable response -- investigate before "
                    "assuming the listing genuinely ends here")
            html = resp.text
            raw_ids_this_page = set()
            found_this_page = 0
            for match in re.finditer(r'href="(/auctions/(\d+)-[^"]+)"',
                                      html):
                aid = match.group(2)
                raw_ids_this_page.add(aid)
                if aid in seen:
                    continue
                seen.add(aid)
                found_this_page += 1
                refs.append(AuctionRef(
                    provider=self.provider,
                    auction_id=aid,
                    url=self.base_url + match.group(1),
                ))
            if found_this_page == 0:
                if page == 1:
                    raise RuntimeError(
                        "besch-cannes/discover: listing page 1 had no "
                        "auction links at all -- investigate before "
                        "assuming there is genuinely nothing to report")
                if raw_ids_this_page:
                    # Confirmed real on the LOT-listing side of this
                    # same site (see fetch()'s own repeated-lot check
                    # below) that ?page=N can quietly re-serve an
                    # earlier page's content -- a page that comes back
                    # non-empty but with NOTHING new in it is that same
                    # risk, not confirmed-live confirmation of a
                    # genuine end: a truly empty page (the real end,
                    # checked live up to page=100) has zero links on
                    # it at all, not a full page of links already seen.
                    raise RuntimeError(
                        f"besch-cannes/discover: listing page {page} "
                        "repeated only auction ids already seen on an "
                        "earlier page -- investigate before assuming "
                        "the listing genuinely ends here")
                break
            page += 1
        return refs

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or resp.status_code != 200:
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): auction page "
                "never returned a readable response")
        soup = BeautifulSoup(resp.text, "html.parser")
        title_el = soup.find("title")
        title = title_el.get_text(strip=True) if title_el else ""
        slug = re.search(r"/auctions/(\d+-[a-z0-9\-]+)", ref.url)
        sale_date = _sale_date(soup)
        auction = {"id": ref.auction_id,
                   "slug": slug.group(1) if slug else None,
                   "date": sale_date, "currency": "EUR",
                   "price_basis": "HAMMER"}

        if _NON_WINE.search(title) and not _WINE.search(title):
            # Cheap: one page-1 request, no listing pagination, no
            # per-lot detail fetch -- see module docstring. An empty
            # lots list is never archived (_is_valid in orchestrate.py),
            # so this is retried at the same low cost every run rather
            # than wrongly remembered as "fetched" with nothing in it.
            # The "and not _WINE" guard matters (see module docstring):
            # this house's own non-wine vocabulary is not disjoint from
            # how it titles its own wine sales. Printed (not silenced)
            # so a wrong skip would still show up in a run's own log.
            print(f"besch-cannes/fetch({ref.auction_id}): skipping "
                  f"non-wine sale {title!r}")
            return FetchResult(provider=self.provider,
                                auction_id=ref.auction_id,
                                data={"auction": auction, "lots": []})

        if sale_date is not None and _days_since(sale_date) < 7:
            # A sale that only happened in the last week may still be
            # getting its results entered lot by lot -- fetching it
            # now would archive it as (wrongly) mostly/fully unsold
            # for good, since the manifest never retries an id once
            # fetched. Nothing archived yet to lose by waiting.
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): sale date "
                f"{sale_date} is less than a week old -- deferring "
                "until its results have had time to be entered")

        cards = self._extract_cards(soup)
        if cards and sale_date is None:
            # Confirmed live across every one of the 79 ids with a
            # known-complete, non-empty dated archive: whenever a
            # sale has real lots, its own page gives back a date --
            # the same declared-total reconciliation koppe's fetcher
            # uses, applied here to the one field that can't be
            # recovered after the fact (nothing on the lot cards
            # themselves names it).
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): {len(cards)} "
                "lot(s) found but no sale date on the page -- "
                "investigate before assuming the date is genuinely "
                "unavailable")
        page_size = len(cards)
        seen_urls = {c["url"] for c in cards if c.get("url")}
        last_page = _last_page(soup)
        page = 2
        while page <= last_page:
            url = f"{ref.url}?page={page}"
            page_resp = _get_retrying(session, url)
            if page_resp is None or page_resp.status_code != 200:
                raise RuntimeError(
                    f"besch-cannes/fetch({ref.auction_id}): page {page} "
                    f"of {last_page} never returned a readable response")
            page_soup = BeautifulSoup(page_resp.text, "html.parser")
            page_cards = self._extract_cards(page_soup)
            if not page_cards or (page < last_page
                                   and len(page_cards) < page_size):
                # A page before the listing's own declared last page
                # returning fewer cards than the first page (zero or
                # otherwise) is the same "quietly stop early" bug
                # already fixed for winebarrel/koppe -- the listing's
                # own page links (read above, not guessed) are the
                # only source of truth for how many pages there really
                # are, and only the LAST page is expected to be a
                # partial, remainder-sized page.
                raise RuntimeError(
                    f"besch-cannes/fetch({ref.auction_id}): page {page} "
                    f"of {last_page} had only {len(page_cards)} of "
                    f"{page_size} expected lot cards -- the listing's "
                    "own pagination says there should be more")
            page_urls = {c["url"] for c in page_cards if c.get("url")}
            if page_urls & seen_urls:
                # A page repeating EVEN ONE lot URL already seen on an
                # earlier page (e.g. ?page=N quietly re-serving an
                # earlier page's content, in full or in part) would
                # otherwise archive that lot twice rather than losing
                # anything -- just as wrong, and easy to miss since
                # the auction still "fetches fine".
                raise RuntimeError(
                    f"besch-cannes/fetch({ref.auction_id}): page {page} "
                    f"of {last_page} repeated a lot already seen on an "
                    "earlier page")
            seen_urls |= page_urls
            cards.extend(page_cards)
            page += 1

        card_urls = [c["url"] for c in cards if c.get("url")]
        if len(set(card_urls)) != len(cards):
            # Catches a card with no link at all, or a duplicate within
            # a single page -- the per-page check above only compares
            # ACROSS pages.
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): {len(cards)} lot "
                f"card(s) but only {len(set(card_urls))} distinct lot "
                "URLs -- a card is missing its own link, or repeats one")

        if (cards and not any(c.get("hammer") for c in cards)
                and _days_since(sale_date) < 60):
            # A YOUNG sale with real lots but not a single posted
            # result is far more likely to mean "fetched before
            # results were entered" than "every lot went unsold" --
            # archiving it now would be permanent, since the manifest
            # never retries an id once fetched. Bounded to 60 days:
            # confirmed live, id 348's dated backup (212 lots, 0 sold,
            # over 3 years old) is a genuinely, permanently all-unsold
            # sale -- an unbounded version of this check would defer
            # a sale like it every single run, forever, and never
            # archive it.
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): {len(cards)} "
                "lot(s) found but not one has a posted result, and "
                f"the sale is less than 60 days old ({sale_date}) -- "
                "deferring rather than archiving an all-unsold sale "
                "that may just not have results entered yet")

        first_page_lots = [self._fetch_lot(session, card, ref.auction_id)
                           for card in cards[:page_size]]
        if (len(first_page_lots) > 3
                and not any(l.get("description") for l in first_page_lots)):
            # Checked BEFORE spending a detail request on every
            # remaining lot (a sale can have hundreds): a non-wine
            # sale the denylist doesn't catch (no description pattern
            # ever matches) and a wine sale hit by a markup change
            # (the pattern stops matching) look the same here --
            # either way, archiving these with no name/vintage would
            # get the whole sale marked fetched and never retried.
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): none of the "
                f"first {len(first_page_lots)} lots came back with a "
                "description -- either a non-wine sale the denylist "
                "missed, or a markup change broke detail parsing; "
                "deferring rather than archiving either as wine")

        lots = first_page_lots + [
            self._fetch_lot(session, card, ref.auction_id)
            for card in cards[page_size:]]

        empty = sum(1 for l in lots if not l.get("description"))
        if len(lots) > 3 and empty / len(lots) > 0.05:
            # A detail response that comes back 200 but just doesn't
            # have the paragraph _parse_detail looks for (a markup
            # change) is a soft failure: no error of any kind, just a
            # lot archived with an empty description. Confirmed live:
            # every wine sale of real size checked (the flat archive,
            # and all 775 lots of a full live refetch of id 400) has
            # an empty rate of exactly 0% -- so even a generous margin
            # above that is still a tight, high-confidence tripwire
            # for this whole class of failure.
            raise RuntimeError(
                f"besch-cannes/fetch({ref.auction_id}): {empty} of "
                f"{len(lots)} lots came back with no description at "
                "all -- investigate a possible markup change before "
                "archiving this sale")

        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": auction, "lots": lots},
        )

    def _fetch_lot(self, session, card, auction_id):
        lot = self._map_card(card)
        if card.get("url"):
            detail_resp = _get_retrying(session, self.base_url + card["url"])
            if detail_resp is None or detail_resp.status_code != 200:
                # Archiving this lot anyway, with no name/vintage, would
                # get the whole sale marked fetched and never retried --
                # deferring the full sale costs nothing lost, since
                # nothing has been archived for it yet.
                raise RuntimeError(
                    f"besch-cannes/fetch({auction_id}): detail page for "
                    f"lot {card.get('lot_no')} never returned a "
                    "readable response")
            lot.update(self._parse_detail(detail_resp.text))
        return lot

    @staticmethod
    def _extract_cards(soup):
        cards = []
        for item in soup.select(".shop-item"):
            result = item.select_one(".result")
            title = item.select_one(".title-product")
            estimate = item.select_one(".shop-item-price")
            link = item.select_one("a.shop-item-image")
            href = link.get("href") if link else None
            lot_id = re.search(r"/en-lots/(\d+)", href or "")
            cards.append({
                "lot_no": title.get_text(strip=True) if title else None,
                "hammer": result.get_text(strip=True) if result else None,
                "estimate": estimate.get_text(strip=True)
                if estimate else None,
                "url": href,
                "lot_id": lot_id.group(1) if lot_id else None,
            })
        return cards

    @staticmethod
    def _map_card(card):
        return {
            "lot_no": _lot_no(card.get("lot_no")),
            "lot_id": card.get("lot_id"),
            "appellation": None,
            "vintage": None,
            "estimate": _estimate(card.get("estimate")),
            "adjuge": _hammer(card.get("hammer")),
            "description": None,
            "remarks": None,
        }

    @staticmethod
    def _parse_detail(html):
        soup = BeautifulSoup(html, "html.parser")
        text = None
        for p in soup.find_all("p"):
            candidate = p.get_text(" ", strip=True)
            if candidate and ("Année" in candidate
                              or "Appellation" in candidate
                              or "Bouteille" in candidate):
                text = candidate
                break
        if not text:
            return {}
        return {
            "appellation": _appellation(text),
            "vintage": _vintage(text),
            "description": text,
        }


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


def _last_page(soup):
    """The auction's own lot listing is paginated (confirmed live: a
    fixed page size, 24 cards/page); its own ``ul.pagination`` control
    is the only source of truth for how many pages there really are --
    guessing from the first page's own card count would silently cap
    at whatever that page happens to show. Returns 1 (just the page
    already read) when there's no pagination control at all, which is
    the normal case for a small auction that fits on one page."""
    pagination = soup.select_one("ul.pagination")
    if pagination is None:
        return 1
    pages = [int(a.get_text(strip=True))
             for a in pagination.select("a.page-link")
             if a.get_text(strip=True).isdigit()]
    return max(pages) if pages else 1


_SALE_DATE = re.compile(r"\bon\s+(\d{1,2})/(\d{1,2})/(\d{2,4})\s+at\b")


def _sale_date(soup):
    """Confirmed live on both upcoming and long-completed sales, wine
    and non-wine alike: the page's own body text reads "<title> on
    M/D/YY at <time>" -- an M/D/YY (US-style) date, not the D/M/YY a
    French site might suggest. Returns None (not fabricated) if this
    ever isn't found rather than guessed from e.g. the archive's own
    folder-by-month layout, which only ever has month precision."""
    match = _SALE_DATE.search(soup.get_text(" ", strip=True))
    if not match:
        return None
    month, day, year = match.groups()
    year = int(year)
    if year < 100:
        year += 2000
    try:
        return datetime.date(year, int(month), int(day)).isoformat()
    except ValueError:
        return None


def _days_since(iso_date):
    return (datetime.date.today()
            - datetime.date.fromisoformat(iso_date)).days


def _lot_no(text):
    match = re.search(r"n°\s*(\d+)", text or "")
    return match.group(1) if match else None


def _estimate(text):
    match = re.search(r"([\d\s\.]+)\s*€\s*/\s*([\d\s\.]+)\s*€", text or "")
    if not match:
        return None
    return [_euro(match.group(1)), _euro(match.group(2))]


def _hammer(text):
    match = re.search(r"([\d\s\.]+)\s*€", text or "")
    return _euro(match.group(1)) if match else None


def _euro(text):
    digits = re.sub(r"[^\d.]", "", text or "")
    return float(digits) if digits else None


def _vintage(text):
    """Reads only the FIRST "Année :" field, even if it isn't a plain
    year (e.g. "NM" for non-vintage): a lot can bundle more than one
    item in one paragraph (confirmed live), each with its own "Année
    :" field -- skipping past a non-numeric first field to match a
    LATER one would silently attribute a different item's vintage to
    the lot as a whole."""
    match = re.search(r"Année\s*:\s*(\S+)", text or "")
    if not match or not re.fullmatch(r"\d{4}", match.group(1)):
        return None
    return match.group(1)


def _appellation(text):
    match = re.search(r'"([^"]+)"', text or "")
    return match.group(1) if match else None

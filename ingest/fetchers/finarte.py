"""Fetcher for Finarte auction results.

- auth: POST ``finarte-login.php`` with ``signin-email``/``signin-password``.
  Confirmed live (2026-12-07) that ``__DATI_LOTTI__`` (hammer price, sold
  status) is fully readable on a plain anonymous GET of a closed auction's
  page, with no login at all -- so results no longer require it, whatever
  the case was when this fetcher was first written. Kept (still called by
  orchestrate.py when credentials are configured) in case that changes
  again; not independently re-verified against an actual logged-in session
  in this review, since no working credentials were available to test
  with.
- discover: the ``/auctions/past-auctions/?dip=DPT_Vini&ARCHIVIATA=T``
  listing paginates via ``&pg=N`` (confirmed live: 3 pages, 47 auctions,
  back to 2019; page 4 genuinely empty, not a re-served last page -- the
  PREVIOUS implementation never paginated at all, only ever reading page
  1). Each real result is one ``<div itemscope itemtype=".../SaleEvent"
  ... dipartimento="DPT_Vini" ...>`` card; a plain "any /auction/ href on
  the page" regex (the previous implementation's approach) also swept in
  an unrelated, unfiltered bare href from an "upcoming sales" widget
  elsewhere on the same page, outside any such card -- scoping to these
  cards, and to an href actually found near one, avoids that.

  Review finding, confirmed real and severe (2026-12-07): the auction_id
  used to be ``slug.rsplit("-", 1)[-1]`` -- the slug's trailing component.
  Every real slug ends in a full date (``fine-wines-rome-2026-11-26``), so
  the id was actually just the DAY-OF-MONTH ("26"). Since registry.py's
  dedup() is keyed on (provider, auction_id) alone, whichever sale closed
  on a given day-of-month first permanently blocked every other finarte
  sale -- wine or not -- that ever closed on that same day of any other
  month/year, for as long as the (never-paginating) monthly cron kept
  re-finding it on page 1. Confirmed via the full 47-auction history: 11
  real wine auctions were never archived at all, and 11 of the files that
  WERE archived under a 2-digit id turned out to be a completely
  unrelated department (art, photographs, comics, antiques, toys) that
  happened to grab that day-of-month slot first. Fixed by using the full
  slug as the id (globally unique, confirmed never reused).
- fetch: load the auction page and extract the inline lots (``prezzo di
  aggiudicazione`` = hammer incl. buyer's premium, ``base_asta`` = start,
  ``stima`` = estimate, ``anno`` = vintage).

  Review finding: no closed-auction check existed at all. Confirmed live
  (2026-12-07) that an auction not yet in the archive section (e.g. a
  timed online sale a few days past its nominal date, still gathering
  final bids) has every lot's ``stato`` as "INASTA" (in-auction) with
  ``prezzo_aggiudicazione: 0`` -- NOT a reliable date gate: that specimen's
  own nominal date was 10 days before its real close. Gated on each lot's
  own ``stato`` being a known terminal value instead (ground truth, same
  class of check as weinauktion.py's lot ``state``) -- confirmed terminal
  values across all 47 real auctions: "VENDUTO" (sold), "INVENDUTO"
  (unsold), "NONATTIVO" (meaning not independently confirmed -- the name
  suggests "not active"/withdrawn, seen on 3 of 47 closed auctions, never
  on any open auction checked below). Any other/unknown value fails safe
  (treated as not yet closed). These 3 values were only ever observed on
  auctions the site itself already lists as closed (``ARCHIVIATA=T``);
  checked directly against 2 live, genuinely upcoming ROOM sales of OTHER
  departments (no upcoming wine room sale existed at review time,
  2026-12-07 -- "Fine Watches", Milan, closing 2026-12-14, and "Design
  Heritage", Milan, closing 2026-12-15, both 100% "INASTA", 0 lots in the
  terminal set) and the one live wine auction that did exist (an online
  timed sale, same specimen as the date-unreliability finding above,
  also 100% "INASTA"). As a second, independent check, the card's own
  listed date (see
  ``_card_date_is_past``) must also not be in the future, which can only
  make the gate more conservative, never less (see the comment in
  ``fetch()``).

  The archived auction block now also carries ``dipartimento`` (the
  confirmed-live department tag) -- data/build_db.py's load_finarte skips
  any file missing it, so the old untagged 2-digit/dated-folder files
  (including the 11 non-wine ones) become inert everywhere once every
  real auction has been re-fetched under this fix, with no need to
  physically touch the already-uploaded CI archive artifact.
"""
import datetime
import html
import json
import re

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.finarte.it"
LOGIN_URL = ("https://www.finarte.it/wp-content/themes/finarte2020/assets/"
             "ajax/finarte-login.php")
LIST_URL = "/auctions/past-auctions/?lang=en&dip=DPT_Vini&ARCHIVIATA=T"
DEPARTMENT = "DPT_Vini"
# Confirmed live (2026-12-07) across all 47 real wine/spirits auctions --
# see module docstring. Anything else (e.g. "INASTA" = still in auction)
# means the sale isn't closed yet.
_TERMINAL_STATES = {"VENDUTO", "INVENDUTO", "NONATTIVO"}
# Confirmed live (2026-12-07): the full wine-department history is 47
# auctions across exactly 3 pages. A generous-but-bounded cap so a future
# history several times this size still completes, without an infinite
# loop if the site ever starts re-serving a page instead of going empty.
_MAX_PAGES = 50

_CARD_MARKER = '<div itemscope itemtype="https://schema.org/SaleEvent"'
_CARD_RE = re.compile(
    r'<div itemscope itemtype="https://schema\.org/SaleEvent"[^>]*'
    r'titolo="([^"]*)"\s*\n?\s*tipo="([^"]*)"\s+data="([^"]*)"\s*\n?\s*'
    r'dipartimento="([^"]*)"\s+luogo="([^"]*)">')
_HREF_RE = re.compile(r'href="(/auction/[a-z0-9\-]+)"')
# A card's own href sits inside the same product-wrapper block, well
# within this many characters of the card's opening tag on every sample
# checked (image link, then title link) -- bounded instead of matched to
# a closing </div> so a nesting-depth change in the markup can't silently
# break the search.
_HREF_SEARCH_WINDOW = 2000
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
_CARD_DATE_RE = re.compile(r"(\d{1,2})\s+(\w+)\s+(\d{4})")


class FinarteFetcher:
    provider = "finarte"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def auth(self, session, env):
        user = env.get("FINARTE_USER")
        password = env.get("FINARTE_PWD")
        if not user or not password:
            return False
        resp = session.post(
            LOGIN_URL,
            json={"signin-email": user, "signin-password": password},
            headers={"X-Requested-With": "XMLHttpRequest",
                     "Origin": self.base_url},
        )
        return '"success":true' in resp.text

    def _page_body(self, session, page):
        url = f"{self.base_url}{LIST_URL}" + (
            f"&pg={page}" if page > 1 else "")
        resp = session.get(url, timeout=30)
        # Review finding (same gap logged for denzauktionen.py, same fix
        # pattern as franzwermuth.py's fetch()): with no status check, a
        # transient 503 or a block page on some later page would just
        # look like a card-less page -- indistinguishable from genuinely
        # reaching the end of pagination -- silently truncating the
        # result to whatever had already been found.
        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RuntimeError(
                f"finarte: HTTP {status} for page {page} ({url})")
        return resp.text

    def discover(self, session):
        refs = []
        seen = set()
        page = 1
        while page <= _MAX_PAGES:
            body = self._page_body(session, page)
            cards = list(_CARD_RE.finditer(body))
            if not cards:
                if page == 1:
                    raise RuntimeError(
                        "finarte: no SaleEvent cards found on "
                        "past-auctions page 1 -- listing markup changed?")
                break
            # Review finding: a markup change (attribute order/spacing)
            # could break _CARD_RE's full match for SOME cards while the
            # bare opening-tag substring still appears -- that card would
            # just silently vanish from ``cards`` with no error at all.
            # Comparing against the raw substring count catches that.
            marker_count = body.count(_CARD_MARKER)
            if marker_count != len(cards):
                raise RuntimeError(
                    f"finarte: found {marker_count} SaleEvent markers but "
                    f"only fully parsed {len(cards)} on page {page} -- "
                    "card markup partially changed?")
            new_refs = []
            for i, m in enumerate(cards):
                next_start = (cards[i + 1].start() if i + 1 < len(cards)
                              else len(body))
                ref = self._card_ref(m, body, next_start)
                if ref is not None and ref.auction_id not in seen:
                    seen.add(ref.auction_id)
                    new_refs.append(ref)
            # Defensive, same class of risk bestwineauctions.py's platform
            # has confirmed for real (a page past the true last one
            # re-serves the last page's content forever instead of going
            # empty): a non-empty page that adds nothing new can't be
            # distinguished from an infinite loop otherwise.
            if not new_refs:
                break
            refs.extend(new_refs)
            page += 1
        return refs

    def _card_ref(self, m, body, next_start):
        title, _tipo, date, dept, _luogo = m.groups()
        if dept != DEPARTMENT:
            return None
        # Review finding: a fixed-size window could reach past this
        # card's own markup into the NEXT card's, grabbing its href
        # instead -- a DPT_Vini card genuinely missing its own link would
        # then silently get a wrong-but-valid-looking ref instead of
        # raising below. Bounding the search to the next card's own start
        # (or end of body for the last one) makes that impossible.
        window = body[m.end():min(m.end() + _HREF_SEARCH_WINDOW, next_start)]
        href_m = _HREF_RE.search(window)
        if href_m is None:
            # A DPT_Vini card with no href nearby means the markup has
            # changed in a way the window/regex no longer matches --
            # fail loud rather than silently drop a real wine auction
            # the same way the old day-of-month id bug did.
            raise RuntimeError(
                "finarte: DPT_Vini card with no /auction/ href found "
                f"within {_HREF_SEARCH_WINDOW} chars (titolo={title!r})")
        slug = href_m.group(1)[len("/auction/"):]
        # Review finding: an unparseable card date must fail loudly here,
        # at discover() time -- not be deferred to fetch()'s "not closed
        # yet" gate, where it would look identical to a genuinely future
        # sale and silently re-skip the same real auction every month
        # forever with no visibility into why.
        if _card_date_is_past(date) is None:
            raise RuntimeError(
                f"finarte/{slug}: card date {date!r} unparseable")
        return AuctionRef(
            provider=self.provider, auction_id=slug,
            url=f"{self.base_url}/auction/{slug}",
            title=html.unescape(title), date=date)

    def fetch(self, session, ref):
        # Review finding: no upcoming wine room sale existed at review
        # time (2026-12-07) to check directly; 2 upcoming room sales of
        # other departments were checked instead and confirmed 100%
        # "INASTA" (see module docstring) -- strong but not perfect
        # evidence for wine specifically. As a second, independent check
        # alongside the stato allowlist below (belt-and-suspenders, not
        # a replacement): a sale
        # whose own listed date is still in the future cannot be closed,
        # whatever its lots currently report (e.g. if every lot happened
        # to be withdrawn, "NONATTIVO", before the sale even opened).
        # This can only make the gate MORE conservative, never less -- a
        # genuinely closed sale's own date is always in the past -- so it
        # doesn't reintroduce the date-alone bug the stato gate replaced
        # (that one trusted a single day's margin as sufficient; this one
        # only ever adds a rejection, never a pass, on top of stato).
        if ref.date:
            is_past = _card_date_is_past(ref.date)
            if is_past is None:
                raise RuntimeError(
                    f"finarte/{ref.auction_id}: card date "
                    f"{ref.date!r} unparseable")
            if not is_past:
                raise RuntimeError(
                    f"finarte/{ref.auction_id}: not closed yet "
                    f"(card date {ref.date!r} is in the future)")
        body = session.get(ref.url, timeout=30).text
        lots = self._extract_lots(body)
        if not lots:
            raise RuntimeError(f"finarte/{ref.auction_id}: no lots")
        not_closed = [lot for lot in lots
                      if lot.get("stato") not in _TERMINAL_STATES]
        if not_closed:
            raise RuntimeError(
                f"finarte/{ref.auction_id}: not closed yet "
                f"({len(not_closed)} of {len(lots)} lots not in a "
                f"terminal state, e.g. stato={not_closed[0].get('stato')!r})")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"slug": ref.auction_id, "name": ref.title,
                               "date": ref.date, "dipartimento": DEPARTMENT},
                  "lots": [self._map_lot(lot) for lot in lots]},
        )

    @staticmethod
    def _extract_lots(body):
        marker = body.find('id="__DATI_LOTTI__"')
        if marker == -1:
            return []
        start = body.find("[", marker)
        end = body.find("</script>", start)
        try:
            return json.loads(body[start:end])
        except (ValueError, TypeError):
            return []

    @staticmethod
    def _map_lot(lot):
        sold = lot.get("opera_venduta") in ("True", True) \
            or lot.get("stato") == "VENDUTO"
        return {
            "lot_nr": lot.get("numero_lotto"),
            "name": lot.get("stringa_filtro_autore_lotto"),
            # Review finding: confirmed live (2026-12-07) that
            # "stringa_categoria_lotto" is only the narrow appellation
            # ("Barbaresco"), while "stringa_testo_lotto" carries the
            # fuller "Country - Appellation" text ("Piemonte -
            # Barbaresco") the pre-fix archive actually had for this
            # field.
            "region": (lot.get("stringa_testo_lotto") or "").strip() or None,
            "vintage": lot.get("anno") or None,
            "estimate_min": lot.get("valore_min"),
            "estimate_max": lot.get("valore_max"),
            "hammer_price": lot.get("prezzo_aggiudicazione"),
            "sold": 1 if sold else 0,
            "currency": "EUR",
            # Review finding: confirmed live that "regime_vendita" is a
            # short, often-null code ("RF15", or null entirely) --
            # "regime_vendita_titolo" is the human-readable description
            # that was always present and is what the pre-fix archive
            # actually stored under this field.
            "vat_regime": lot.get("regime_vendita_titolo"),
        }


def _card_date_is_past(text):
    """``text`` like "Friday 27 November 2026" -- a calendar DATE, not a
    real closing timestamp (confirmed live, 10 days early on one
    specimen). Same lesson as weinauktion.py's own endDate margin: a
    card dated TODAY must still count as not yet past -- the sale could
    still be hours from even starting -- so this requires a full day to
    have elapsed since the card's own date, strictly before today, not
    on-or-before. Only used as a secondary check alongside the stato
    allowlist in fetch() (see its comment) -- never as the sole gate.

    Returns None (not False) when ``text`` can't be parsed at all --
    callers must handle that as its own failure, distinct from "in the
    future", or an unparseable date would silently look identical to a
    genuinely future sale and skip forever with no visibility into why
    (see the discover() call site)."""
    m = _CARD_DATE_RE.search(text)
    if m is None:
        return None
    month = _MONTHS.get(m.group(2).lower())
    if month is None:
        return None
    card_date = datetime.date(int(m.group(3)), month, int(m.group(1)))
    today = datetime.datetime.now(datetime.timezone.utc).date()
    return card_date < today

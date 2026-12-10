"""Fetcher for Christie's wine auction results (server-rendered + JSON API).

- discover: parse ``/en/calendar`` (NOT ``/en/results`` -- confirmed real,
  Nov 2026: christies.com was rebuilt on the Next.js App Router since this
  fetcher was first written. ``/en/results`` now only ever embeds ONE
  "featured" sale regardless of department; ``/en/calendar`` is the actual
  comprehensive listing, server-rendering every sale -- past (within a
  retention window), current, and upcoming -- across all departments. Its
  sale cards are streamed via React Server Component payloads
  (``self.__next_f.push([1,"..."])`` script tags carrying single-escaped
  JSON), not the old pages-router double-escaped ``followAnalyticsMetadata``
  string this fetcher originally looked for -- ``_rsc_payload`` decodes
  that back into one plain string first. Sales are filtered to the
  Wine & Spirits department and to ones whose own ``endDate`` has already
  passed: confirmed real, the calendar lists "online" timed sales weeks
  before they close, and fetching one early returns real lots with every
  ``price_realised`` empty (bidding still open), not missing/error data.
- fetch: page through the ``lotsearch`` API for each auction until all lots
  (``total_hits_filtered``) are collected, and map them onto the
  ``load_christies`` format. Confirmed real: "online"-type sale landing
  pages (a newer, fully client-rendered template) embed no sale_number
  anywhere reachable by a plain HTTP GET -- unlike sale_id (ref.auction_id
  is already the fallback), title, location and start_date, which this
  template DOES still render server-side. discover() already knows
  saleNumber from the calendar page, so it rides along as a query param on
  ref.url for _auction_meta to fall back to.

Note: ``discover`` only sees the calendar's current retention window
(observed Nov 2026: roughly the last few days through the next ~2 months),
so historical wine auctions before that are not backfilled this way.
"""
import datetime
import re
import time
from urllib.parse import parse_qs, urlparse

from ..models import AuctionRef, FetchResult


class MetaInvalid(RuntimeError):
    """Required auction meta fields are missing or invalid."""


class ReconciliationMismatch(RuntimeError):
    """Fetched lot count does not match the advertised total."""


class MalformedResponse(RuntimeError):
    """API response is missing expected fields (e.g. total_hits_filtered)."""

BASE_URL = "https://www.christies.com"
LOTSEARCH_URL = ("https://www.christies.com/api/discoverywebsite/"
                 "auctionpages/lotsearch")
PAGE_SIZE = "84"
SITEMAP_INDEX_URL = "https://www.christies.com/LotFinder_Sitemap1.xml"

# /en/calendar's RSC payload embeds, per sale card, a plain (single-escaped)
# JSON object carrying the department, sale id/number, location and
# start/end dates -- field order confirmed stable (live, Nov 2026).
CALENDAR_ENTRY = re.compile(
    r'"followAnalyticsMetadata":\{"department":"([^"]+)","saleNumber":"(\d+)",'
    r'"saleId":"(\d+)","location":"([^"]*)","saleType":"([^"]*)",'
    r'"startDate":"([^"]*)","endDate":"([^"]*)"')

# Legacy (past-sales) pages carry no department field, so the wine/spirits
# filter is a title heuristic.  Three-way classification: WINE (unambiguous),
# AMBIGUOUS (may or may not be wine — logged for manual review), NOT_WINE.
WINE_TITLE = re.compile(
    r"\b(wine|wines|vin|vins|champagne|bordeaux|bourgogne|whisky|whiskey)\b",
    re.I)
AMBIGUOUS_TITLE = re.compile(
    r"\b(spirit|spirits|cellar|cellars|burgundy|palate|"
    r"cognac|port|madeira|sake|grappa|armagnac)\b", re.I)


class ChristiesFetcher:
    provider = "christies"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        html = _get_text_or_raise(
            session, f"{self.base_url}/en/calendar", "christies/discover")
        full = _rsc_payload(html)
        today = datetime.date.today().isoformat()
        refs = []
        seen = set()
        for (dept, sale_number, sale_id, location, _sale_type,
             start_date, end_date) in CALENDAR_ENTRY.findall(full):
            if not (dept.startswith("Wine") or dept.startswith("Spirits")):
                continue
            if end_date and end_date > today:
                continue
            if sale_id in seen:
                continue
            seen.add(sale_id)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=sale_id,
                url=f"{self.base_url}/en/auction/auction-{sale_id}"
                    f"?saleNumber={sale_number}",
                title=f"{dept} ({location})" if location else dept,
                date=start_date or "",
            ))
        return refs

    def discover_backfill(self, session, delay=0.0, max_fail=10):
        """Sitemap index -> all past sales -> wine AuctionRefs (title heuristic).

        Each past-sale URL is loaded once to resolve the numeric ``sale_id`` and
        title; only wine/spirits auctions (title heuristic) are kept. Ambiguous
        titles are collected separately for manual review. Invalid meta is
        skipped, not fatal. Transient network errors are retried with backoff;
        ``max_fail`` consecutive failed URLs abort the run (circuit breaker).

        Returns ``(refs, ambiguous)`` where ``ambiguous`` is a list of
        ``{url, title, sale_id}`` dicts for titles that matched only the
        ambiguous heuristic.
        """
        index = _get_text_or_raise(
            session, SITEMAP_INDEX_URL, "christies/backfill")
        subsites = re.findall(r"<loc>([^<]+)</loc>", index)
        past_sales = [u for u in subsites if "PastSales" in u]
        refs = []
        ambiguous = []
        seen = set()
        consecutive = 0
        for subsite in past_sales:
            xml = _get_text_or_raise(session, subsite, "christies/backfill")
            for url in re.findall(r"<loc>([^<]+)</loc>", xml):
                result = _get_retry(session, url)
                if delay:
                    time.sleep(delay)
                if result is PERMANENT_SKIP:
                    continue
                if result is None:
                    consecutive += 1
                    print(f"christies/backfill: {url}: übersprungen "
                          "(retries erschöpft)", flush=True)
                    if consecutive >= max_fail:
                        raise RuntimeError(
                            f"christies/backfill: {max_fail} konsekutive "
                            "Fehler, Abbruch")
                    continue
                html = result
                consecutive = 0
                meta = _auction_meta(html, AuctionRef(self.provider, "",
                                                      url=url))
                try:
                    _validate_backfill_meta(meta)
                except MetaInvalid as exc:
                    print(f"christies/backfill: {url}: {exc}, übersprungen",
                          flush=True)
                    continue
                title = meta.get("title")
                sale_id = meta["sale_id"]
                if sale_id in seen:
                    continue
                seen.add(sale_id)
                classification = _classify_title(title)
                if classification == "NOT_WINE":
                    continue
                if classification == "AMBIGUOUS":
                    ambiguous.append({"url": url, "title": title,
                                      "sale_id": sale_id})
                    continue
                refs.append(AuctionRef(
                    provider=self.provider,
                    auction_id=sale_id,
                    url=url,
                    title=title,
                ))
        return refs, ambiguous

    def fetch(self, session, ref):
        html = _get_text_or_raise(
            session, ref.url, f"christies/{ref.auction_id}")
        meta = _auction_meta(html, ref)
        if str(meta.get("sale_id")) != str(ref.auction_id):
            # Confirmed real (2026-11-03): a backfill run archived lots
            # for an unrelated non-wine sale (e.g. a furniture auction)
            # under a wine sale_id's filename, because ref.url's landing
            # page briefly served a different sale's content than what
            # discover_backfill() saw when the candidates list was built
            # -- observed both as a one-off (re-fetching the same url
            # immediately after gave the expected sale back) and as a
            # reproducibly stale url->sale mapping for another sale_id.
            # Either way, trusting the fetched page's own embedded
            # sale_id over the caller's ref.auction_id would silently
            # archive the wrong auction's data under the right filename
            # -- raise instead so the backfill records it as a skip
            # (retried next run) rather than archiving it.
            #
            # Known residual gap: _auction_meta() defaults meta["sale_id"]
            # to ref.auction_id itself (by design -- the "online" sale
            # template never embeds sale_id via plain GET at all, and
            # ref.auction_id is already the only source for it then, see
            # the module docstring), so this check is a no-op whenever
            # the regex finds no sale_id on the page. Both real incidents
            # observed happened on the regular template, where the regex
            # does fire and this caught them. A title cross-check would
            # close that gap for discover_backfill() refs (whose title
            # comes from this same _auction_meta extraction) but was
            # rejected here: discover()'s own live refs carry a
            # differently-formatted title ("Wine & Spirits (Hong Kong)",
            # not the sale's real title), so applying it unconditionally
            # would misfire on every live fetch, not just backfill ones.
            raise MetaInvalid(
                f"christies/{ref.auction_id}: landing page returned "
                f"sale_id={meta.get('sale_id')!r} "
                f"(title={meta.get('title')!r}) instead")
        lots = self._all_lots(session, meta)
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {
                "event_id": meta.get("sale_id"),
                "title": meta.get("title"),
                "year": meta.get("year"),
                "month": meta.get("month"),
                "landing_url": meta.get("url") or ref.url,
                "location": meta.get("location"),
            }, "lots": lots},
        )

    @staticmethod
    def _all_lots(session, meta):
        lots = []
        page = 1
        total = None
        while True:
            resp = _response_retrying(
                session, LOTSEARCH_URL,
                params=_lotsearch_params(meta, page),
                headers={"Accept": "application/vnd.christies.v2+json"},
            )
            if resp is None or resp is PERMANENT_SKIP:
                raise MalformedResponse(
                    f"christies/{meta.get('sale_id')}: {LOTSEARCH_URL} "
                    "never returned a readable response")
            try:
                body = resp.json()
            except ValueError as exc:
                raise MalformedResponse(
                    f"christies/{meta.get('sale_id')}: invalid JSON "
                    "response"
                ) from exc
            total = body.get("total_hits_filtered")
            page_lots = _map_lots(body.get("lots") or [])
            lots.extend(page_lots)
            if total is None:
                raise MalformedResponse(
                    f"christies/{meta.get('sale_id')}: "
                    "total_hits_filtered missing")
            if not page_lots or len(lots) >= total:
                break
            page += 1
        if len(lots) != total:
            raise ReconciliationMismatch(
                f"christies/{meta.get('sale_id')}: expected {total} lots, "
                f"got {len(lots)}")
        return lots


def _rsc_payload(html):
    """Decode the Next.js App Router RSC streaming payload embedded via
    ``self.__next_f.push([1,"..."])`` script tags into one plain string.

    The sale cards on /en/calendar are server-rendered React components
    streamed this way, with ordinary (single-escaped) JSON inside -- not
    the old pages-router double-escaped JSON string this fetcher's
    regexes were originally written against.
    """
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    return "".join(c.encode().decode("unicode_escape") for c in chunks)


def _auction_meta(html, ref):
    meta = {"sale_id": ref.auction_id, "url": ref.url}

    def _field(pattern, group=1):
        match = re.search(pattern, html)
        return match.group(group) if match else None

    sale_id = _field(r'"sale_id":"(\d+)"')
    if sale_id:
        meta["sale_id"] = sale_id
    meta["title"] = _field(r'"title":"([^"]+)"') or ref.title or None
    meta["location"] = _field(r'"sale_location":"([^"]+)"')
    meta["sale_number"] = _field(r'"sale_number":"([^"]+)"')
    if not meta["sale_number"]:
        # Confirmed real: "online"-type sale landing pages embed no
        # sale_number anywhere reachable by a plain GET. discover()
        # already knows it from the calendar page and carries it as a
        # query param on ref.url for exactly this case.
        qs = parse_qs(urlparse(ref.url).query)
        if qs.get("saleNumber"):
            meta["sale_number"] = qs["saleNumber"][0]
    meta["saleroomcode"] = _field(r'"sale_room_code":"([^"]+)"')
    match = re.search(r'"start_date":"(\d{4})-(\d{2})', html)
    if match:
        meta["year"] = int(match.group(1))
        meta["month"] = int(match.group(2))
    elif ref.date:
        dm = re.match(r"(\d{4})-(\d{2})", ref.date)
        if dm:
            meta["year"] = int(dm.group(1))
            meta["month"] = int(dm.group(2))
    return meta


def _lotsearch_params(meta, page):
    return {
        "language": "en",
        "pagesize": PAGE_SIZE,
        "geocountrycode": "",
        "saleid": meta.get("sale_id"),
        "salenumber": meta.get("sale_number") or "",
        "saleroomcode": meta.get("saleroomcode") or "",
        "page": str(page),
        "filterids": "",
        "searchphrase": "",
    }


def _map_lots(lots):
    return [_map_lot(lot) for lot in lots]


def _map_lot(lot):
    return {
        "lot_number": lot.get("lot_id_txt"),
        "title": lot.get("title_primary_txt"),
        "estimate_low": lot.get("estimate_low"),
        "estimate_high": lot.get("estimate_high"),
        "price_realised": lot.get("price_realised"),
        "lot_withdrawn": lot.get("lot_withdrawn"),
        "currency": _currency(lot.get("price_realised_txt")
                              or lot.get("estimate_txt")),
        "description": lot.get("title_secondary_txt"),
        "url": lot.get("url"),
    }


def _currency(text):
    match = re.match(r"^([A-Z]{3})\b", (text or "").strip())
    return match.group(1) if match else None


# Sentinel: permanent client error (e.g. 404) — skip, don't count as failure.
PERMANENT_SKIP = object()


def _response_retrying(session, url, max_retries=3, **kwargs):
    """Returns the response object on success, PERMANENT_SKIP for a
    permanent (4xx) client error, or None once ``max_retries`` is
    exhausted on a retryable (429/5xx) status or a raised exception
    (network/server error). Shared retry core behind _get_retry() (the
    text-returning wrapper discover_backfill() already used) and the
    other call sites below -- discover()'s calendar fetch, fetch()'s
    landing-page fetch, and _all_lots()'s lotsearch API calls -- none
    of which had ANY retry before (review finding): a transient
    failure there either crashed with a raw exception or (for
    discover()/fetch(), whose downstream regex/field extraction just
    finds nothing on an empty/error body) silently produced an empty
    result instead of raising."""
    for attempt in range(max_retries):
        try:
            resp = session.get(url, **kwargs)
            status = getattr(resp, "status_code", 200)
            if status in (429, 500, 502, 503, 504):
                print(f"christies: HTTP {status} retry {attempt + 1}/"
                      f"{max_retries} für {url[-40:]}", flush=True)
                time.sleep(2 ** attempt)
                continue
            if status >= 400:
                print(f"christies: HTTP {status} für {url[-40:]}, "
                      "übersprungen", flush=True)
                return PERMANENT_SKIP
            return resp
        except Exception as exc:  # noqa: BLE001
            print(f"christies: retry {attempt + 1}/{max_retries} für "
                  f"{url[-40:]}: {exc}", flush=True)
            time.sleep(2 ** attempt)
    return None


def _get_retry(session, url, max_retries=3):
    """Returns text on success, PERMANENT_SKIP for permanent 4xx, None on
    exhausted retries (network/server error)."""
    resp = _response_retrying(session, url, max_retries=max_retries)
    if resp is PERMANENT_SKIP or resp is None:
        return resp
    return resp.text


def _get_text_or_raise(session, url, context, max_retries=3, **kwargs):
    resp = _response_retrying(session, url, max_retries=max_retries,
                              **kwargs)
    if resp is PERMANENT_SKIP:
        raise RuntimeError(
            f"{context}: {url} returned a permanent client error")
    if resp is None:
        raise RuntimeError(
            f"{context}: {url} never returned a readable response")
    return resp.text


def _classify_title(title):
    """Three-way classify: 'WINE', 'AMBIGUOUS', or 'NOT_WINE'."""
    if WINE_TITLE.search(title or ""):
        return "WINE"
    if AMBIGUOUS_TITLE.search(title or ""):
        return "AMBIGUOUS"
    return "NOT_WINE"


def _is_wine_title(title):
    return _classify_title(title) == "WINE"


def _validate_backfill_meta(meta):
    """Hard-assert required legacy meta fields (NFR-4)."""
    problems = []
    if not re.fullmatch(r"\d+", str(meta.get("sale_id") or "")):
        problems.append("sale_id")
    if not re.fullmatch(r"\d+", str(meta.get("sale_number") or "")):
        problems.append("sale_number")
    if not re.fullmatch(r"[A-Za-z]{2,3}", str(meta.get("saleroomcode") or "")):
        problems.append("saleroomcode")
    current_year = datetime.date.today().year
    year, month = meta.get("year"), meta.get("month")
    if not isinstance(year, int) or not 1900 <= year <= current_year:
        problems.append("year")
    if not isinstance(month, int) or not 1 <= month <= 12:
        problems.append("month")
    if problems:
        raise MetaInvalid(
            f"christies/backfill: invalid meta fields {problems} "
            f"for sale_id={meta.get('sale_id')}")

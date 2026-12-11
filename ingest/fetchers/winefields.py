"""Fetcher for Winefields (Auction Mobility) auction results.

- discover: follow the WordPress ``/auction-highlight/`` posts on the overview
  page to the underlying ``auctions.winefields.com/auctions/{id}/{slug}`` URLs.
  Only ever surfaces recent/currently-promoted auctions (whatever WordPress
  happens to be linking to right now), fine for the monthly CI step.
- discover_backfill: for the one-time full historical crawl
  (``data/run_winefields_backfill.py``), paginate
  ``auctions.winefields.com/auctions/past?page=N`` (1-indexed) instead --
  same platform/mechanism as brentwoodwine.py's own ``discover_backfill``
  (this house runs the SAME white-label "Auction Mobility" platform, just a
  different tenant). The page server-renders its own complete state as a
  ``viewVars = {...}`` JSON blob; the past-auction list lives under
  ``viewVars["auctions"]["result_page"]``, newest-closed-first, 152 total as
  of 2026-12-04 (``viewVars["auctions"]["query_info"]["total_num_results"]``,
  not used directly here -- empty-page termination is both simpler and, per
  brentwoodwine.py's own comment, confirmed safe on this exact platform: a
  page past the real last one returns a genuinely empty ``result_page``,
  unlike bestwineauctions.py's platform which re-serves the last page
  forever). Confirmed real 2026-12-04: page 8 of 8 returns the final 12
  entries (152 total / 20 per page), page 9 returns ``[]``. Each entry's own
  ``_detail_url`` is the ready-made frontend-relative auction URL
  (``/auctions/{row_id}/{slug}``), fed straight into the SAME ``fetch()``
  used by the regular discover() -- fetch() itself needs no changes, since
  it only cares about the ref, never how it was discovered.
- fetch: load the auction page with ``?limit=<large>`` so all lots are
  rendered server-side, then read ``viewVars["auction"]`` (meta: title,
  time_start, location, currency, buyer's premium) and
  ``viewVars["lots"]["result_page"]`` (the lots themselves) -- same
  ``_extract_viewvars`` mechanism as discover_backfill() above. Confirmed
  real 2026-12-04: unlike brentwoodwine's platform tenant (36 lots/page,
  needs real pagination), this tenant's ``?limit=9999`` genuinely returns
  the full lot array in one request even for a 494-lot auction (SG54) -- no
  partial-page silent truncation observed (``lots.query_info.
  total_num_results`` matched ``len(result_page)`` exactly).

  Review finding, confirmed real on the live site (2026-12-04): the
  PREVIOUS implementation grabbed the auction's title/time_start with a
  bare regex over the raw HTML (first ``"title":"...","time_start":"..."``
  pair found anywhere on the page) instead of reading them from the
  ``auction`` object specifically. A detail page embeds more than one such
  pair -- e.g. auction 1-DN7P00's page had an unrelated "WF84 - Fine & Rare
  Wines - Part I" / 2026-11-24 pair appear in the raw text BEFORE the real
  ``auction`` object (whose real title was "SG54 - Fine & Rare Wines -
  Flash Part II", time_start 2026-11-18) -- so every auction fetched this
  way silently got a WRONG title and WRONG auction_date (from some other,
  unrelated auction on the same page), not merely a missing one. This
  affected the 6 winefields auctions already archived before this fix --
  manually re-fetched and the archive files overwritten with this fix in
  place (2026-12-04), confirmed correct. Review finding: registry.py's
  dedup() is keyed on auction_id alone, with no generic "force re-fetch"
  path -- if a bug like this one ever corrupts already-manifested
  auctions again, the same one-off manual re-fetch (not a backfill re-run,
  which would just skip them again) is needed to fix it.

  Confirmed real 2026-12-04 (full historical backfill run): 5 of 146
  back-catalog auctions have ``auction.publication_status ==
  "header_only"`` -- the platform still serves the auction's own summary
  (``lot_count``/``sold_lot_count``/``total_hammer_price`` all genuinely
  nonzero, one as high as 597 lots / SGD 1.17M) but no longer serves any
  individual lot rows at all (``lots.result_page`` empty, ``total_num_
  results: 0``) -- i.e. real historical sales whose lot-level detail is
  gone from this endpoint, not auctions that simply had zero lots. Treated
  the same as brentwoodwine.py's own "no lots" case: raise rather than
  silently archive an empty auction that would otherwise look exactly like
  a real sale with nothing sold.
"""
import datetime
import re
import time

from ._auction_mobility import extract_viewvars as _extract_viewvars
from ._auction_mobility import parse_dt as _parse_dt
from ._auction_mobility import total_num_results as _total_num_results
from ..models import AuctionRef, FetchResult

OVERVIEW_URL = "https://www.winefields.com/auctions/"
AUCTIONS_BASE = "https://auctions.winefields.com"
# Review finding: every session.get() here was bare -- no status check, no
# retry, and (unlike every other fetcher in this registry) a raw transport
# exception from the underlying library would escape uncaught, past the
# one exception type orchestrate.py's per-ref loop guards against
# (RuntimeError), aborting the WHOLE provider run on a single transient
# blip instead of just retrying that one call. Same _get_retrying shape as
# brentwoodwine.py (this platform's other tenant fetcher).
_MAX_RETRIES = 3


def _get_retrying(session, url, context):
    """Returns the response on success (including a non-200 one, left for
    the caller's own status check) or raises RuntimeError -- with the
    final transport exception as its cause -- once every attempt raised.
    Review finding (idealwine.py's own #179 precedent): silently
    discarding that exception left every exhausted-by-exceptions failure
    indistinguishable in the logs ("last status: None"), losing the
    timeout/DNS/TLS diagnostics a bare status code can't carry."""
    resp = None
    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, timeout=30)
            last_exc = None
            if getattr(resp, "status_code", 200) == 200:
                return resp
        except Exception as exc:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
            last_exc = exc
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    if last_exc is not None:
        raise RuntimeError(
            f"{context} never returned a readable response "
            f"({last_exc})") from last_exc
    return resp


def _raise_if_unreadable(resp, context):
    if resp is None or getattr(resp, "status_code", 200) != 200:
        raise RuntimeError(
            f"{context} never returned a readable response (last "
            f"status: {getattr(resp, 'status_code', None)})")


class WinefieldsFetcher:
    provider = "winefields"

    def __init__(self, overview_url=OVERVIEW_URL):
        self.overview_url = overview_url

    def discover(self, session):
        context = f"winefields: {self.overview_url}"
        resp = _get_retrying(session, self.overview_url, context)
        _raise_if_unreadable(resp, context)
        html = resp.text
        highlights = sorted(set(re.findall(
            r'href="(https://www\.winefields\.com/auction-highlight/[^"]+)"',
            html)))
        refs = []
        seen = set()
        for highlight_url in highlights:
            post_context = f"winefields: {highlight_url}"
            post_resp = _get_retrying(session, highlight_url, post_context)
            _raise_if_unreadable(post_resp, post_context)
            post_html = post_resp.text
            match = re.search(
                r'https://auctions\.winefields\.com/auctions/'
                r'([A-Z0-9\-]+)/[a-z0-9\-]+', post_html)
            if not match:
                continue
            auction_id = match.group(1)
            if auction_id in seen:
                continue
            seen.add(auction_id)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=auction_id,
                url=match.group(0),
            ))
        return refs

    def discover_backfill(self, session):
        """Unbounded crawl of every closed auction ever held, via
        ``/auctions/past`` pagination -- see module docstring. Used only by
        ``data/run_winefields_backfill.py``; the regular monthly ``discover()``
        is unaffected."""
        refs = []
        seen = set()
        page = 1
        while True:
            url = f"{AUCTIONS_BASE}/auctions/past"
            if page > 1:
                url += f"?page={page}"
            context = f"winefields: {url}"
            resp = _get_retrying(session, url, context)
            _raise_if_unreadable(resp, context)
            vv = _extract_viewvars(resp.text)
            if vv is None:
                raise RuntimeError(
                    "winefields: viewVars not found on "
                    f"/auctions/past?page={page}")
            entries = (vv.get("auctions") or {}).get("result_page") or []
            if not entries:
                break
            for entry in entries:
                row_id = entry.get("row_id")
                detail = entry.get("_detail_url")
                if not row_id or not detail or row_id in seen:
                    continue
                seen.add(row_id)
                refs.append(AuctionRef(
                    provider=self.provider, auction_id=row_id,
                    url=AUCTIONS_BASE + detail, title=entry.get("title")))
            page += 1
        return refs

    def fetch(self, session, ref):
        url = f"{ref.url}?limit=9999"
        context = f"winefields/{ref.auction_id}: {url}"
        resp = _get_retrying(session, url, context)
        _raise_if_unreadable(resp, context)
        vv = _extract_viewvars(resp.text)
        if vv is None:
            raise RuntimeError(
                f"winefields/{ref.auction_id}: viewVars not found")
        auction_meta = vv.get("auction")
        if not auction_meta:
            raise RuntimeError(
                f"winefields/{ref.auction_id}: no auction block")
        # Review finding: discover()'s regular (non-backfill) path follows
        # whatever WordPress "auction-highlight" post happens to be live
        # right now -- own docstring above, "whatever WordPress happens to
        # be linking to right now" -- with no guarantee that only promotes
        # already-closed sales. discover_backfill() only ever lists
        # /auctions/past entries so this can't fire there, but fetch()
        # itself has no way to know which path found it. Same
        # effective_end_time gate as brentwoodwine.py's fetch(): an
        # in-progress auction's lot statuses/sold_price aren't final yet,
        # and once mark_fetched() records the auction_id it would never be
        # re-fetched (registry.py's dedup() is keyed on auction_id alone).
        end_dt = _parse_dt(auction_meta.get("effective_end_time"))
        if end_dt is None:
            raise RuntimeError(
                f"winefields/{ref.auction_id}: effective_end_time missing "
                "or unparseable, cannot confirm closed")
        if end_dt > datetime.datetime.now(datetime.timezone.utc):
            raise RuntimeError(f"winefields/{ref.auction_id}: not closed yet")
        lots_block = vv.get("lots") or {}
        lots = lots_block.get("result_page") or []
        if not lots:
            raise RuntimeError(
                f"winefields/{ref.auction_id}: no lots (lot_count="
                f"{auction_meta.get('lot_count')!r}, publication_status="
                f"{auction_meta.get('publication_status')!r})")
        # Review finding: ``?limit=9999`` has only ever been confirmed to
        # return every lot in one request for a single 494-lot sample
        # auction -- if some auction's lot count ever exceeds whatever the
        # server's own real cap is, a silent truncation would otherwise
        # look exactly like a complete, successfully fetched sale. The
        # server's own declared total (same completion signal
        # brentwoodwine.py uses for its own pagination) catches that.
        total = _total_num_results(lots_block)
        if total is not None and len(lots) < total:
            raise RuntimeError(
                f"winefields/{ref.auction_id}: got {len(lots)} lots, "
                f"server declared {total} -- likely truncated by "
                "?limit=9999")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"auction_id": ref.auction_id,
                              "title": auction_meta.get("title"),
                              "time_start": auction_meta.get("time_start")},
                  "lots": [self._map_lot(lot) for lot in lots]},
        )

    @staticmethod
    def _map_lot(lot):
        return {
            "lot_no": lot.get("lot_number"),
            "title": lot.get("title"),
            "producer": None,
            "quantity": lot.get("quantity"),
            "size": None,
            "estimate_low": lot.get("estimate_low"),
            "estimate_high": lot.get("estimate_high"),
            "hammer": lot.get("sold_price"),
            "status": lot.get("status"),
            "is_mixed_lot": lot.get("is_mixed_lot"),
            "condition": lot.get("condition"),
            "currency": lot.get("currency_code"),
        }

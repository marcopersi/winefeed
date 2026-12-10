"""Fetcher for winebarrel.ch's auction archive (Joomla, server-rendered).

Not a classic multi-lot batch-sale house: each numbered "auction" on the
site is a single wine lot, continuously consigned and sold one at a time
(a consignment service with a seller-side commission, not a buyer's
premium -- see docs/premium-policy.md). So here, one "auction" (in the
AuctionRef/FetchResult sense) is one lot.

- discover: paginate ``/de/weinauktionen/auktionsarchiv?start={n}`` (20
  items/page, confirmed via each entry's ``data-auctionid="{id}"``
  attribute), bounded by the listing's own pagination control (its
  "Ende" link). ``start`` is confirmed to be a pure item offset,
  independent of ``limit`` (``limit=1&start=7619`` returns exactly the
  20th/last item of ``limit=20&start=7600``'s page) -- used below to
  recover a page that won't render at the normal page size.
- fetch: the lot's own detail page
  (``/de/weinauktionen/auktionsarchiv/auction/{id}``) carries everything
  in server-rendered HTML -- no XHR/JSON API, confirmed by inspecting the
  page's own inline scripts (only bid-placement endpoints under
  ``/fr/enchere/...`` exist on a *different* house, baghera; winebarrel
  has none of those at all).

Confirmed real, severe data-loss bug in the ORIGINAL "stop at the first
empty page" discover(): a page anywhere in the archive's ~7680-item
pagination can return zero ``data-auctionid`` entries (HTTP 403,
Joomla's own body text "COM_WINEBARREL_ITEM_NOT_LOADED") even though
the listing's own "Ende" link says pagination continues past it. The
OLD discover() would have treated any such page as genuine
end-of-listing and silently dropped every real, already-closed,
already-priced auction below it -- the severity depends entirely on
how early the broken page falls, which is not something this fetcher
can assume in advance (the one instance observed live so far happens
to be the second-to-last page, ~20 items from the end -- see "Verified
end to end" below -- but nothing guarantees the next one won't be much
earlier).

Confirmed real, and NOT simple to work around, that there are actually
two distinct phenomena stacked on top of each other here:

1. The full 20-item page itself (``limit=20``) 403s at this offset on
   ANY session, including a brand-new, single-request, cookie-less one
   -- confirmed by issuing that exact request with no prior history at
   all. This part is content-level, not session-level: the page's own
   20-item window contains at least one item that cannot be rendered
   as part of a page at all. A small number of individual offsets 403
   even on a brand-new session, at ``limit=1``, with zero prior
   history at all (confirmed real, live: exactly two offsets,
   ``start=7645`` and ``start=7646``, inside the one
   otherwise-recovered page starting at ``start=7640``) -- the same
   content-level phenomenon, just narrowed down to the specific
   offset(s) actually responsible, with no remaining recovery path
   through the listing at all for those two.
2. Individually (``limit=1``), the large majority of the SAME 20
   offsets DO render fine -- but ``limit`` turns out to be sticky
   SESSION state, not a per-request override: whichever page size a
   session's FIRST list request establishes (the default 20, for any
   plain ``?start=n`` request with no ``limit`` at all) is what every
   later request on that SAME session keeps getting, even one that
   explicitly asks for ``limit=1`` (confirmed: on a session that has
   already made an ordinary, default-size request, ``limit=1`` at a
   completely unrelated, far-away offset still comes back as a full
   20-item page, silently ignoring the ``limit=1``). Every GET in this
   module (see ``_get_with_hard_timeout`` below) already opens its own
   fresh, single-request session -- for an unrelated reason, see below
   -- so this is moot in practice; it's recorded here because it's WHY
   that design also happens to be exactly what this recovery needs: a
   session whose every request, including its first, asks for
   ``limit=1``.

Those two (and any other residual shortfall) are surfaced as an
explicit ``##[warning]`` naming the exact offset(s) and count, not
silently dropped and not raised -- discover() returning at all is what
lets ``data/orchestrate.py``'s ``run_provider`` persist everything else
it found this run; raising deep in a crawl would abort the whole run
and discard every already-discovered ref, turning one page's problem
into total data loss for the house, the opposite of this fix's
purpose. Retries (for a genuinely transient network-level failure, a
different, real failure class already documented for
drouot_template.py's own pagination) are kept ahead of this recovery
path, not instead of it -- and every GET in this module tolerates the
call itself raising (a timeout or connection error), not just a
non-200 response, for the same never-abort-mid-crawl reason. A retry
around EVERY GET, not just the normal-page one (see
``_get_retrying``), is kept as cheap insurance against a transient
30s stall pattern seen a handful of times during one investigation
run -- that run turned out to be affected by the test machine's own
sleep cycling (see below), so that stall rate was never cleanly
reproduced on its own; a later, clean 269.6s/~400-call run's timing is
consistent with at most one retry having fired across the whole
crawl. The retry is harmless either way and costs nothing when it
never triggers.

Every GET in this module goes through ``_get_with_hard_timeout``: a
fresh, short-lived session (``_new_session``, same pattern as
ackerwines.py's parallel-worker sessions) wrapped in a daemon thread
with a hard wall-clock watchdog (``_HARD_TIMEOUT_S`` -- cheap
insurance against the same class of rare, multi-hour, mid-stream wedge
ackerwines.py's own ``HARD_TIMEOUT_S`` comment documents, which
curl's own ``timeout=`` does not reliably bound); a thread that never
reports back is simply abandoned rather than awaited. This also
happens to be exactly what the ``limit``-stickiness recovery above
needs (see item 2), though that is not why it was added. NOTE: an
initial investigation into this fetcher wrongly attributed two
multi-hour-long verification runs to exactly that wedge -- they were
actually the test machine itself going to sleep (clamshell sleep,
confirmed via ``pmset -g log``) mid-run, which freezes everything,
code included, not a code-level stall at all. The watchdog (and the
retry above) are kept as reasonable, low-cost insurance matching an
established precedent in this codebase, not because this
investigation proved either one necessary.

The one case this fetcher still fails loudly on is start=0 itself: a
full first page (PAGE_SIZE ids) with no "Ende" link at all can't be
safely bounded by anything below, so pagination would silently stop at
the first short or unreadable page exactly like the original bug;
raising there is both safe (nothing discovered yet to lose) and
necessary.

Verified end to end against the live site (2026-12), using the same
curl_cffi/impersonate="chrome" client ``data/run_ingest.py`` actually
uses, run under ``caffeinate -i`` (see the sleep note above -- without
it, the test machine itself can corrupt a multi-minute run's timing):
a full crawl completed in 269.6s with zero exceptions and 7660 unique
ids (min 1, max 7792), with exactly one residual shortfall -- 2 ids
short at offset ``start=7640`` -- correctly surfaced by the warning
above rather than silently dropped.

To settle what those 2 (and any other numerically-missing id) actually
are, every id in 1-7792 absent from that 7660-id result (132 of them)
was probed, and the production fetch() itself (not just a standalone
probe) was run against every one of them, validated against two known
controls (a real closed lot and a real still-open one, to confirm the
check actually distinguishes the two). For 120 of the 132, that
production run confirms the same signature as the still-open control
-- no "Auktion beendet um" field, fetch() correctly returns no lot for
every one of them (see _map_lot's ended_m is None case) -- whether
each individually is still literally open or simply never a real,
datable auction, a page with no end date is exactly what the archive
listing is right to exclude, not a discover() gap or a loss either
way. The remaining 12 (ids
506-514, 7521, 7530, 7531) 500/403 on their own detail page directly,
with no recoverable content by any method tried -- including a cross-
check against the pre-existing winebarrel_lots.json archive dump,
where only one of the 12 (7521) appears at all, itself stored there as
an empty placeholder (no name, no winery, epoch date, zero price), not
a rich record. These 12 are reported honestly as an unresolved
residual -- NOT confirmed real losses (nothing substantive exists
behind any of them in any source checked), but also not confidently
ruled out as never having been real auctions.
"""
import queue
import re
import threading
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.winebarrel.ch"
LIST_PATH = "/de/weinauktionen/auktionsarchiv"
PAGE_SIZE = 20
_MAX_PAGE_RETRIES = 3
_HARD_TIMEOUT_S = 35

_AUCTION_ID = re.compile(r'data-auctionid="(\d+)"')
# The pagination control's own "Ende" (end) link -- its start= value is
# an independent, page-supplied upper bound on where the listing
# actually ends, used to tell a genuine end-of-pagination empty page
# apart from one short of it (see module docstring), and to bound the
# discover() loop so a page that keeps returning the same trailing ids
# past the real end (confirmed real: start=7660/7680/7700/7720 all
# return the identical 2 ids) can never spin it forever.
_END_OFFSET = re.compile(r'title="Ende"\s+href="[^"]*start=(\d+)"')
# Confirmed clean across 4 real pages (ids 267, 1966, 3732, 4183): the
# Joomla <title> tag is the bare wine name, with no "- SiteName" suffix
# the CMS commonly appends elsewhere. Not stripping anything here --
# there is nothing to strip.
_TITLE = re.compile(r"<title>([^<]*)</title>")
_FIELD = re.compile(r"<strong>([^<:]+):</strong>\s*([^<\n]*)")
_WEINGUT = re.compile(
    r"<strong>Weingut:</strong>\s*<a[^>]*>([^<]+)</a>")
_MAXBID = re.compile(r'id="maxbid">\s*([\d.,\']+)\s*<')
_ENDED_AT = re.compile(
    r"Auktion beendet um:</strong>\s*(\d{4}-\d{2}-\d{2})")
_LITERS = re.compile(r"(\d+(?:[.,]\d+)?)\s*l\b", re.IGNORECASE)
# The "ended at" sentinel on an otherwise real, catalogued lot --
# confirmed real across 21/21 sampled lots (both in the existing
# archive and live): whenever this date reads as the Unix epoch,
# ``maxbid`` is EXACTLY equal to that lot's own ``Startpreis``, never
# higher -- unlike a genuinely dated, real sale (e.g. id 267: Startpreis
# 200.00, maxbid 326.00), where competitive bidding can and does push
# the two apart.
#
# What that equality actually MEANS is an open question, deliberately
# NOT resolved by this fetcher: it could be "the real close was never
# captured" (this fetcher's working label for it), but it's also
# consistent with Startpreis itself not being a real auction starting
# bid at all for these lots (e.g. a fixed asking price), or with a
# genuine "sold at floor, zero competing bids" outcome -- a handful of
# real, properly-DATED closed lots (not epoch-stamped) show the exact
# same maxbid == Startpreis equality (confirmed real, ids
# 7013/7032/7055, all CHF 1.00 start = CHF 1.00 close), and no bid-
# count/bidder field was found on any sampled page to settle any of
# this either way. Pending that, the price is withheld rather than
# asserted (see is_unresolved below) and the raw figures are archived
# alongside it (see raw_start_price/raw_max_bid/raw_auction_end in
# _map_lot's return value) so a future pass can reconsider this
# without re-fetching. data/build_db.py's own _winebarrel_date
# docstring already flags 680 such lots in the existing archive; how
# many of those were loaded with Startpreis stored as a hammer price
# is a separate, pre-existing data-quality question in the already-
# ingested archive, out of scope for this fetcher fix and reported
# separately rather than silently re-fixed here.
_EPOCH_SENTINEL = "1970-01-01"
# Joomla's own generic site-title fallback -- confirmed real (live,
# ids 6099/7727): a soft-404, HTTP 200 but with no real detail content
# rendered at all (no Weingut/Startpreis/etc. matching a real lot).
# Distinct from an epoch-dated but otherwise real lot (see
# _EPOCH_SENTINEL above): this means nothing real exists for the id at
# all, not just that its final price was never captured. Stored once
# as a nulled-out lot (not skipped like a still-open auction below):
# it will never resolve into something real on a later run, so there
# is no reason to keep re-fetching it forever.
_GENERIC_TITLE = "Weinauktionen | Wine auctions by WineBarrel"


def _new_session():
    """A fresh, single-call session -- every GET in this module opens
    its own (see _get_with_hard_timeout) rather than reusing one across
    calls. Same pattern as ackerwines.py's ``_new_session`` for its
    parallel workers; see the module docstring for why this also
    happens to be exactly what the ``limit`` stickiness recovery
    needs."""
    from curl_cffi import requests  # pylint: disable=import-outside-toplevel
    return requests.Session(impersonate="chrome")


def _get_once(url, result_q):
    try:
        resp = _new_session().get(url, timeout=30)
        result_q.put(("ok", resp))
    except Exception as exc:  # pylint: disable=broad-exception-caught  # noqa: BLE001 -- any curl_cffi/network error
        result_q.put(("err", exc))


def _get_with_hard_timeout(url):
    """GETs ``url`` on a fresh, short-lived session (see _new_session),
    bounded by a hard wall-clock watchdog -- see the module docstring's
    confirmed-real multi-hour wedge. Runs in a daemon thread so a hung
    curl call that never returns cannot block the caller; the thread is
    simply abandoned once _HARD_TIMEOUT_S elapses. Raises on any
    failure (never returns None) -- callers decide how to retry or give
    up, same contract as a plain ``session.get`` call that raised."""
    result_q = queue.Queue(maxsize=1)
    thread = threading.Thread(
        target=_get_once, args=(url, result_q), daemon=True)
    thread.start()
    try:
        kind, payload = result_q.get(timeout=_HARD_TIMEOUT_S)
    except queue.Empty as exc:
        raise TimeoutError(
            f"hard watchdog: no response from {url} within "
            f"{_HARD_TIMEOUT_S}s (curl's own timeout did not fire)"
        ) from exc
    if kind == "err":
        raise payload
    return payload


class WinebarrelFetcher:
    provider = "winebarrel"

    def discover(self, session):  # pylint: disable=unused-argument
        # session is unused: every GET in this module opens its own,
        # short-lived one (see _get_with_hard_timeout) -- the caller's
        # session is accepted only because the Fetcher protocol
        # requires it.
        #
        # No end_offset is known yet to fall back on if THIS page can't
        # be read -- unlike _fetch_page_ids below, failing loudly here
        # is safe rather than wasteful: nothing has been discovered yet
        # for a raise to discard.
        first = self._retry_page(0)
        if first is None:
            raise RuntimeError(
                "winebarrel/discover: start=0 never returned a readable "
                f"page after {_MAX_PAGE_RETRIES} retries")
        end_match = _END_OFFSET.search(first)
        end_offset = int(end_match.group(1)) if end_match else None
        ids = _AUCTION_ID.findall(first)
        if not ids:
            # Review finding, confirmed real: _retry_page already
            # retries start=0 on a non-200/raised failure, but unlike
            # every later page (_fetch_page_ids), it never got the
            # one-by-one recovery for a 200 response that simply
            # rendered zero items -- the exact same shape
            # _fetch_page_ids already recovers for every other page.
            # Nothing has been discovered yet here, so recovering it
            # the same way, and raising if that too comes up empty, is
            # both safe and necessary -- same reasoning as the raise
            # just above, not a new risk.
            #
            # Deliberately not gated on end_offset being known (a
            # second review finding, confirmed real): a zero-id,
            # non-full first page with NO Ende link at all used to
            # fall through every guard here untouched, silently
            # returning [] for the whole archive -- indistinguishable
            # from a block/maintenance page or a transient glitch that
            # happens to omit the pagination control too. end_offset
            # being known only changes which error message applies
            # below, not whether recovery is attempted.
            #
            # Deliberately not "end_offset > 0" either: end_offset==0
            # is ITSELF the known-nonempty signal (the Ende link
            # asserts the archive's last populated page IS page 0), so
            # an empty read right then is exactly as anomalous as at
            # any other known end_offset -- a stricter bound here used
            # to skip this whole recovery/raise path for that one
            # case, silently returning zero refs for the entire
            # archive.
            ids = self._fetch_page_one_by_one(0)
            if not ids and end_offset is not None:
                raise RuntimeError(
                    "winebarrel/discover: start=0 has a known nonempty "
                    f"listing (Ende link advertises up to "
                    f"start={end_offset}) but never returned any ids, "
                    "even one at a time -- investigate before assuming "
                    "there is genuinely nothing at the very start of "
                    "the archive")
            if not ids:
                raise RuntimeError(
                    "winebarrel/discover: start=0 returned zero ids and "
                    "no 'Ende' pagination link, even one item at a time "
                    "-- investigate before assuming the archive is "
                    "genuinely empty")
        if end_offset is None and len(ids) >= PAGE_SIZE:
            # Review finding, confirmed real: this check used to run
            # BEFORE the one-by-one recovery above, against the
            # pre-recovery (always empty, in that branch) `ids` --
            # so a first page that recovered a FULL PAGE_SIZE's worth
            # of ids one at a time, still with no Ende link, sailed
            # straight past this guard. That is exactly the
            # unbounded-pagination shape this check exists to catch
            # (see the module docstring on pages past a known end
            # repeating their trailing ids forever instead of ever
            # going empty) -- running it AFTER recovery, against
            # whichever `ids` the rest of this function will actually
            # use, closes that gap. A SHORT recovered page with no
            # Ende link is still fine: the whole archive just fits on
            # what was recovered, nothing to paginate.
            raise RuntimeError(
                "winebarrel/discover: start=0 returned a full page but "
                "no 'Ende' pagination link -- cannot safely bound "
                "discovery; investigate a possible markup change")

        refs = []
        seen_ids = set()
        shortfalls = []
        start = 0
        # <= end_offset, not <: the loop's own CONDITION decides
        # whether the body below (which records a shortfall) even
        # runs for the current ids/start -- if start==end_offset
        # (the last populated page) comes back empty even after
        # _fetch_page_ids's own recovery, `ids` is falsy and a
        # strict `<` would skip the body entirely, silently losing
        # not just the page's ids but the shortfall warning about it
        # too. The `break` below still fires the first time start
        # reaches end_offset, so this can't add an extra iteration.
        while ids or (end_offset is not None and start <= end_offset):
            for aid in ids:
                if aid not in seen_ids:
                    seen_ids.add(aid)
                    refs.append(AuctionRef(
                        provider=self.provider, auction_id=aid,
                        url=f"{BASE_URL}{LIST_PATH}/auction/{aid}"))
            # Review finding, confirmed real: `start <= end_offset` here
            # (as opposed to `<`) made the LISTING'S OWN LAST PAGE a
            # permanent, every-healthy-run false positive -- a partial
            # final page (fewer than PAGE_SIZE ids) is the normal,
            # expected shape of pagination whenever the archive's total
            # isn't an exact multiple of PAGE_SIZE, not an anomaly.
            # `start < end_offset` restores "short below the known end"
            # as the actual anomaly; `not ids` is kept unconditionally
            # (even AT end_offset) because a completely empty result
            # right at the known-nonempty last page -- surviving even
            # _fetch_page_ids's own one-by-one recovery -- is still as
            # anomalous there as anywhere else, just not merely "short".
            if (end_offset is not None and len(ids) < PAGE_SIZE
                    and (start < end_offset or not ids)):
                shortfalls.append((start, len(ids)))
            # Bounds the loop even if a later run can read straight past
            # this point: once we've processed the page the listing's
            # own pagination calls the end, stop -- a page beyond it is
            # confirmed to just repeat the same trailing ids forever
            # (see _END_OFFSET above), which would otherwise spin this
            # loop indefinitely once seen_ids stops growing.
            if end_offset is not None and start >= end_offset:
                break
            start += PAGE_SIZE
            ids = self._fetch_page_ids(start, end_offset)
        if shortfalls:
            total_short = sum(PAGE_SIZE - n for _, n in shortfalls)
            print(
                f"##[warning] winebarrel/discover: {len(shortfalls)} "
                f"page(s) below the listing's own end returned fewer "
                f"than {PAGE_SIZE} ids ({total_short} id(s) short) -- "
                f"{shortfalls[:20]}{'...' if len(shortfalls) > 20 else ''} "
                "-- investigate before assuming nothing real was missed "
                "there", flush=True)
        return refs

    @classmethod
    def _retry_page(cls, start):
        """Retries a failed GET (non-200, or any raised exception) via
        _get_retrying -- a failure must not propagate uncaught: for any
        page past start=0, that would abort discover() entirely and
        discard every ref already found this run (see the module
        docstring), exactly the failure mode this whole fix exists to
        avoid. Returns the page's HTML once read, or None if it never
        recovers."""
        resp = cls._get_retrying(f"{BASE_URL}{LIST_PATH}?start={start}")
        if resp is not None and getattr(resp, "status_code", 200) == 200:
            return resp.text
        return None

    @classmethod
    def _fetch_page_ids(cls, start, end_offset):
        """Retries a failing page (non-200, or empty) before falling back
        to reading it one item at a time -- see the module docstring
        for the confirmed real, sticky-``limit`` failure this recovers
        from. Never raises: a page that still can't be read even one
        item at a time is skipped (returns however much it could
        recover, possibly none), surfaced by discover()'s own
        shortfall warning rather than aborting the whole run over it.

        Review finding, confirmed real and verified live (2026-12):
        the "Ende" link's own ``start=`` value is the LAST POPULATED
        page, not one past it -- confirmed by fetching that exact
        offset directly (returns 2 real ids, not an empty page; every
        offset past it repeats the same 2). The original ``start >=
        end_offset`` therefore accepted an empty result AT that exact
        offset as unconditionally genuine, with no one-by-one retry
        and no shortfall warning either (discover()'s own shortfall
        check used the same off-by-one) -- a transient empty response
        for the LAST page specifically would have silently dropped
        its ids with no trace anywhere. ``> end_offset`` (strictly
        past the last populated page) is the only offset an empty
        result is safe to accept unconditionally; at or before it,
        emptiness must still earn the same one-by-one recovery
        attempt every other page gets."""
        html = cls._retry_page(start)
        if html is not None:
            ids = _AUCTION_ID.findall(html)
            if ids or (end_offset is not None and start > end_offset):
                return ids
        if end_offset is not None and start <= end_offset:
            return cls._fetch_page_one_by_one(start)
        return []

    @staticmethod
    def _get_retrying(url):
        """A single GET, retried up to _MAX_PAGE_RETRIES times on either
        a non-200 or the underlying call itself raising -- see the
        module docstring on the transient-stall pattern this guards
        every GET in this module against, not just the normal-page
        one. Returns the response once read, or None if it never
        recovers."""
        resp = None
        for attempt in range(_MAX_PAGE_RETRIES):
            try:
                resp = _get_with_hard_timeout(url)
                if getattr(resp, "status_code", 200) == 200:
                    return resp
            except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
                resp = None
            if attempt < _MAX_PAGE_RETRIES - 1:
                time.sleep(2 ** attempt)
        return resp

    @staticmethod
    def _fetch_page_one_by_one(start):
        """Confirmed real, live (2026-12): a page that 403s at the normal
        page size is readable item by item at ``limit=1``, PROVIDED
        every request on that session (including its first) has asked
        for ``limit=1`` -- see the module docstring on why ``limit`` is
        sticky session state, not a per-request override. Each offset
        here gets its own single-request session (via
        _get_with_hard_timeout), trivially satisfying that. A small
        number of individual offsets can still 403 even then -- a
        genuine, permanent per-item failure with no further recovery
        path available; left for the caller's shortfall warning."""
        ids = []
        for offset in range(start, start + PAGE_SIZE):
            resp = WinebarrelFetcher._get_retrying(
                f"{BASE_URL}{LIST_PATH}?limit=1&start={offset}")
            if resp is None or getattr(resp, "status_code", 200) != 200:
                continue
            ids.extend(_AUCTION_ID.findall(resp.text))
        return ids

    def fetch(self, session, ref):  # pylint: disable=unused-argument
        # session is unused -- see discover()'s own note above.
        resp = self._get_retrying(ref.url)
        if resp is None:
            # data/orchestrate.py's run_provider only catches
            # RuntimeError around a fetch() call (skips and retries
            # just this one ref on a future run) -- any other
            # exception type must not propagate uncaught, or it aborts
            # the whole provider run instead of just this one ref.
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: detail page request "
                f"never succeeded after {_MAX_PAGE_RETRIES} attempts")
        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: detail page returned "
                f"status {status}")
        lot = _map_lot(ref.auction_id, resp.text)
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={
                "auction": {"id": ref.auction_id, "name": None, "date": None},
                "lots": [] if lot is None else [lot],
            },
        )


def _map_lot(auction_id, html):
    title_m = _TITLE.search(html)
    wine = title_m.group(1).strip() if title_m else None

    # See _GENERIC_TITLE above: no real detail content at all for this
    # id -- stored once as a nulled-out lot, unlike the still-open case
    # below, since it will never resolve into something real to retry
    # for.
    if wine is None or wine == _GENERIC_TITLE:
        return {
            "lot_no": auction_id, "wine": None, "producer": None,
            "region": None, "quantity": None, "bottle_size_dl": None,
            "hammer_price": None, "sold": 0, "auction_end": None,
            "currency": "CHF",
            "raw_start_price": None, "raw_max_bid": None,
            "raw_auction_end": None,
        }

    # First match wins for a repeated label -- confirmed real case:
    # "Region" appears twice (e.g. "Cataluña / Priorat" then the broader
    # "Cataluña"); the first occurrence is the more specific one.
    fields = {}
    for m in _FIELD.finditer(html):
        label = m.group(1).strip()
        if label not in fields:
            fields[label] = m.group(2).strip()

    weingut_m = _WEINGUT.search(html)
    maxbid_m = _MAXBID.search(html)
    ended_m = _ENDED_AT.search(html)
    liters_m = _LITERS.search(fields.get("Flaschengrösse", ""))

    # No "Auktion beendet um" field at all -- confirmed real (live, id
    # 7402): a still-OPEN auction (its own page has "Höchstbietende(r)"/
    # "Voraussichtliches Ende" instead), whose ``maxbid`` is just the
    # current state of bidding, not a final price. Returning None (not
    # a lot with a null price) is deliberate: data/orchestrate.py's
    # _is_valid treats an empty lots list as "not ready yet" and never
    # marks the id as fetched, so it's retried on a future run once the
    # auction actually closes -- unlike the epoch-sentinel case below,
    # which is stored once (see _EPOCH_SENTINEL above: whatever it
    # means, it isn't "pending").
    if ended_m is None:
        return None

    auction_end = ended_m.group(1)
    # See _EPOCH_SENTINEL above: a real lot can carry this sentinel too
    # -- an open question, not a confirmed cause, so the price is
    # withheld (not asserted as a real hammer price) while the wine's
    # own catalogue metadata is kept, and the raw figures are archived
    # below for whichever way it's eventually resolved.
    is_unresolved = auction_end == _EPOCH_SENTINEL

    hammer = None
    if maxbid_m and not is_unresolved:
        hammer = float(maxbid_m.group(1).replace("'", "").replace(",", ""))

    return {
        "lot_no": auction_id,
        "wine": wine,
        "producer": weingut_m.group(1).strip() if weingut_m else None,
        "region": fields.get("Region"),
        "quantity": fields.get("Anzahl Flaschen"),
        "bottle_size_dl": (float(liters_m.group(1).replace(",", ".")) * 10
                           if liters_m else None),
        "hammer_price": hammer,
        "sold": 1 if hammer is not None else 0,
        "auction_end": None if is_unresolved else auction_end,
        "currency": "CHF",
        # Kept even when hammer_price above is withheld for the
        # epoch-sentinel case -- not read by data/build_db.py's loader
        # today, but preserved in the archived JSON so a later pass can
        # reconsider the open question above (see _EPOCH_SENTINEL) of
        # what these figures actually represent, without needing to
        # re-fetch the live page.
        "raw_start_price": fields.get("Startpreis"),
        "raw_max_bid": maxbid_m.group(1) if maxbid_m else None,
        "raw_auction_end": auction_end,
    }

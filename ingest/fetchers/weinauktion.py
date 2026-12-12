"""Fetcher for the shared 'weinauktion' platform (Steinfels, Weinboerse).

Both houses run the same auction software:

- discover: ``GET /api/auctions`` -> list of auctions, each with one or more
  catalogs whose ``id`` is the ``cat_id`` used to page through lots.
- fetch: ``GET /api/lots?cat_id={id}&...&$page={i}&$maxpagesize=50``, paginated
  until ``$totalPages`` is reached.

Review finding (2026-12-07): ``fetch()`` had no closed-auction gate at all
-- unlike winefields.py/brentwoodwine.py, which both raise if the auction
hasn't reached its ``effective_end_time`` yet. Confirmed real: at least 3
archived auctions (steinfels 840/873, weinboerse 303) were recorded with
0% sold even though the live API now serves real, complete results for
them -- and since ``registry.py``'s ``dedup()`` is keyed on auction_id
alone, they would never be re-fetched once archived. ``_meta()`` already
extracted the auction's own ``endDate``; it just wasn't checked before
archiving. Gated the same way as the other two fetchers now.

Confirmed real, MAJOR data-loss finding, live (2026-12-12): plain
``GET /api/auctions`` only ever returns the current/most-recent auction(s)
(2 for steinfels, 1 for weinboerse) -- it is NOT the full catalogue despite
having no pagination marker at all, so discover() had been missing almost
the entire history. ``GET /api/auctions?archived=true`` returns the rest
(154 catalogs for steinfels, 16 for weinboerse, confirmed by cross-checking
every one of those ids against the manifest: 151/154 and 16/16 respectively
had NEVER been fetched). The two lists don't overlap (verified: neither of
steinfels' 2 current catalog ids appears in its own archived list), so
discover() now combines both rather than switching to just the archived
one.

Live-verified end to end (2026-12-12): with this fix, steinfels discover()
went from 2 refs to 156, and fetching all of them succeeded for 152 with
102554 lots total; weinboerse went from 1 ref to 17, all 17 fetched with
24180 lots. The remaining 4 steinfels ids (158, 161, 163, 326) each come
back from /api/lots with an empty "@related" (no auction metadata at all,
$totalCount 0) despite having a title in the archived list -- these look
like cancelled/never-held auctions whose catalog shell survived in the
archive index. fetch()'s existing "endDate missing" guard already fails
closed on them (raises rather than archiving a fabricated 0-lot result),
which is the right behaviour here -- nothing to fix.
"""
import datetime
import re
import time

from ..models import AuctionRef, FetchResult

API_VERSION = "2.3"
PAGE_SIZE = 50
_MAX_RETRIES = 3


class WeinauktionFetcher:
    def __init__(self, provider, base_url):
        self.provider = provider
        self.base_url = base_url.rstrip("/")

    def _headers(self):
        return {
            "accept": "text/json",
            "x-api-version": API_VERSION,
        }

    def discover(self, session):
        refs = {}
        # Review finding: the archived list is processed FIRST and the
        # current list SECOND so that, if a catalog id ever appears in
        # both (the module docstring's "don't overlap today" claim could
        # stop holding right as a catalog transitions from current to
        # archived), the live current-auctions entry wins the dict
        # overwrite rather than a potentially-stale archived one.
        for url in (f"{self.base_url}/api/auctions?archived=true",
                   f"{self.base_url}/api/auctions"):
            auctions = self._get_json(session, url, list)
            for auction in auctions:
                for catalog in auction.get("catalogs", []):
                    cat_id = catalog.get("id")
                    if cat_id is None:
                        continue
                    # Review finding: normalize to str -- the two
                    # endpoints are different code paths on the same
                    # platform and could plausibly disagree on whether
                    # this comes back as an int or a str, which would
                    # otherwise dedupe-key the same catalog twice and
                    # fetch() it twice in one run.
                    cat_id = str(cat_id)
                    refs[cat_id] = AuctionRef(
                        provider=self.provider,
                        auction_id=cat_id,
                        url=f"{self.base_url}/api/lots?cat_id={cat_id}",
                        title=(auction.get("title") or catalog.get("title")
                              or ""),
                        date=(auction.get("startDate") or "")[:10],
                    )
        return list(refs.values())

    def _get_json(self, session, url, expected_type):
        """GET -> parsed JSON (``expected_type`` list or dict), retried
        up to _MAX_RETRIES times on a non-200, an unparseable/wrongly-
        shaped body, or the call itself raising -- confirmed this
        platform's API had no status/retry handling at all, so a
        transient hiccup would silently produce an empty result,
        indistinguishable from "genuinely nothing here" instead of a
        real fetch problem. A bare ``None`` body is treated as "empty",
        not an error -- a plausible way for this API to spell "nothing
        archived yet" for a house with no history, which must stay as
        harmless as it was before this helper existed."""
        errors = []
        for attempt in range(_MAX_RETRIES):
            try:
                resp = session.get(url, headers=self._headers())
                if resp.status_code == 200:
                    data = resp.json()
                    if data is None:
                        return expected_type()
                    if isinstance(data, expected_type):
                        return data
                    errors.append(ValueError(
                        f"expected a JSON {expected_type.__name__}, got "
                        f"{type(data).__name__}"))
                else:
                    errors.append(RuntimeError(f"HTTP {resp.status_code}"))
            except Exception as exc:  # pylint: disable=broad-exception-caught  # noqa: BLE001
                errors.append(exc)
            if attempt < _MAX_RETRIES - 1:
                time.sleep(2 ** attempt)
        raise RuntimeError(
            f"{self.provider}: {url} never returned a readable response "
            f"after {_MAX_RETRIES} attempts ({errors!r})")

    def fetch(self, session, ref):
        lots = []
        meta = {}
        page = 1
        total_pages = 1
        while page <= total_pages:
            url = (f"{self.base_url}/api/lots"
                   f"?cat_id={ref.auction_id}"
                   f"&my=false&s=&consignments_only=false"
                   f"&$sortby=lot_number&$sortdir=asc"
                   f"&$page={page}&$maxpagesize={PAGE_SIZE}")
            body = self._get_json(session, url, dict)
            lots.extend(body.get("items", []))
            total_pages = int(body.get("$totalPages") or 1)
            if page == 1:
                meta = self._meta(body)
            page += 1

        end_dt = _parse_dt(meta.get("endDate"))
        if end_dt is None:
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: endDate missing or "
                "unparseable, cannot confirm closed")
        # Confirmed real (2026-12-07, live steinfels/weinboerse): endDate is
        # always midnight-exact ("...T00:00:00+00:00") on every auction
        # sampled -- a calendar DATE of closing, not a real timestamp, so an
        # auction's actual close could be any time later that same day. A
        # bare "> now" comparison would pass as soon as midnight UTC ticks
        # over on the closing date itself, which is also exactly when the
        # monthly cron runs (0 0 1 * *) -- requiring a full day past
        # endDate avoids archiving a same-day auction that may still be
        # live for hours yet.
        if end_dt + datetime.timedelta(days=1) > datetime.datetime.now(
                datetime.timezone.utc):
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: not closed yet")

        currency = meta.get("currency")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={
                "auction": {
                    "id": ref.auction_id,
                    "name": meta.get("title") or ref.title,
                    "date": meta.get("startDate") or ref.date,
                    "currency": currency,
                },
                "lots": [self._map_lot(lot, currency) for lot in lots],
            },
        )

    @staticmethod
    def _meta(body):
        related = body.get("@related") or {}
        auctions = related.get("auctions") or []
        catalogs = related.get("catalogs") or []
        auction = auctions[0] if auctions else {}
        catalog = catalogs[0] if catalogs else {}
        return {
            "auction_id": auction.get("id"),
            "title": auction.get("title"),
            "startDate": auction.get("startDate"),
            "endDate": auction.get("endDate"),
            "currency": auction.get("currency"),
            "terms": auction.get("additionalTermsAndConditionsText") or "",
            "catalog_id": catalog.get("id"),
            "catalog_description": catalog.get("description") or "",
        }

    @staticmethod
    def _map_lot(lot, currency):
        text = _strip_html(lot.get("shortDescription")
                            or lot.get("description") or "")
        return {
            "lot_no": lot.get("number"),
            "wine": text or None,
            "vintage": _year_in(text),
            "estimate_low": lot.get("basePrice"),
            "estimate_high": lot.get("upperBasePrice"),
            "hammer_price": lot.get("hammerPrice"),
            "sold": 1 if lot.get("state") == "sold" else 0,
            "currency": currency,
            # Preserved for a future richer re-parse (see
            # data/build_db.py's weinboerse description parser) -- the
            # flattened "wine" text above loses the structured
            # producer/quantity/OHK fields a fuller parse could recover,
            # so the raw HTML is kept rather than discarded at this layer.
            "description": lot.get("description"),
        }


def _parse_dt(text):
    """ISO-8601 timestamp as returned by this platform's API -- confirmed
    live (2026-12-07) with a numeric offset (``"2026-01-31T00:00:00+00:00"``);
    a bare ``Z`` suffix is handled defensively too (the ISO-8601 standard
    allows it) even though only the offset form has actually been observed.
    Not the same platform/format as ``_auction_mobility.parse_dt``
    (winefields/brentwoodwine) -- a different backend, own parser."""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _strip_html(text):
    return re.sub(r"<[^>]+>", " ", text or "").strip()


def _year_in(text):
    match = re.search(r"\b(19|20)\d{2}\b", text or "")
    return match.group(0) if match else None

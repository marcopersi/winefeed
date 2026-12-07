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
"""
import datetime
import re

from ..models import AuctionRef, FetchResult

API_VERSION = "2.3"
PAGE_SIZE = 50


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
        refs = []
        url = f"{self.base_url}/api/auctions"
        auctions = session.get(url, headers=self._headers()).json()
        if not isinstance(auctions, list):
            auctions = []
        for auction in auctions:
            for catalog in auction.get("catalogs", []):
                cat_id = catalog.get("id")
                if cat_id is None:
                    continue
                refs.append(AuctionRef(
                    provider=self.provider,
                    auction_id=str(cat_id),
                    url=f"{self.base_url}/api/lots?cat_id={cat_id}",
                    title=auction.get("title") or catalog.get("title") or "",
                    date=(auction.get("startDate") or "")[:10],
                ))
        return refs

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
            body = session.get(url, headers=self._headers()).json()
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

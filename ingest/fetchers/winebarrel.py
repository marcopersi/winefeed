"""Fetcher for winebarrel.ch's auction archive (Joomla, server-rendered).

Not a classic multi-lot batch-sale house: each numbered "auction" on the
site is a single wine lot, continuously consigned and sold one at a time
(a consignment service with a seller-side commission, not a buyer's
premium -- see docs/premium-policy.md). So here, one "auction" (in the
AuctionRef/FetchResult sense) is one lot.

- discover: paginate ``/de/weinauktionen/auktionsarchiv?start={n}`` (20
  items/page, confirmed via each entry's ``data-auctionid="{id}"``
  attribute) until a page past the listing's own known end (its
  pagination control's "Ende" link) returns no ids.
- fetch: the lot's own detail page
  (``/de/weinauktionen/auktionsarchiv/auction/{id}``) carries everything
  in server-rendered HTML -- no XHR/JSON API, confirmed by inspecting the
  page's own inline scripts (only bid-placement endpoints under
  ``/fr/enchere/...`` exist on a *different* house, baghera; winebarrel
  has none of those at all).

Confirmed real, severe data-loss bug in the ORIGINAL "stop at the first
empty page" discover(): one single offset deep in the archive's
~7680-item pagination occasionally returns a page with ZERO
``data-auctionid`` entries even though the listing is not sorted by id
or date (confirmed: start=20 already includes ids both below and well
above start=0's own highest id) and genuinely continues for thousands
more items past it -- live, 2026-12: a first probe found start=3000
empty while every neighbouring offset (2980, 2990, 3010-3500) was a
normal 20-item page; a second probe moments later found start=3000
fine but start=3010 empty instead. Reproducibly transient, not a
structural gap -- but the OLD discover() would have treated either as
genuine end-of-listing and silently dropped every real, already-closed,
already-priced auction below it (confirmed real past the gap: ids
6132/6852/7502, none reachable from start=0). Same failure class as
drouot_template.py's own documented transient-empty-page retry.
"""
import re
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.winebarrel.ch"
LIST_PATH = "/de/weinauktionen/auktionsarchiv"
PAGE_SIZE = 20
_MAX_PAGE_RETRIES = 3

_AUCTION_ID = re.compile(r'data-auctionid="(\d+)"')
# The pagination control's own "Ende" (end) link -- its start= value is
# an independent, page-supplied upper bound on where the listing
# actually ends, used to tell a genuine end-of-pagination empty page
# apart from a transient one well short of it (see module docstring).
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
# Confirmed real (live, id 6099): a degenerate/placeholder record with
# no product name, a CHF 0.00 "Zuschlagspreis" and this literal epoch
# sentinel as its "ended at" date -- not a real sale, never genuinely
# "sold" at CHF 0.00 on 1 Jan 1970.
_EPOCH_SENTINEL = "1970-01-01"


class WinebarrelFetcher:
    provider = "winebarrel"

    def discover(self, session):
        first = session.get(f"{BASE_URL}{LIST_PATH}?start=0").text
        end_match = _END_OFFSET.search(first)
        end_offset = int(end_match.group(1)) if end_match else None

        refs = []
        start = 0
        ids = _AUCTION_ID.findall(first)
        while ids:
            for aid in ids:
                refs.append(AuctionRef(
                    provider=self.provider, auction_id=aid,
                    url=f"{BASE_URL}{LIST_PATH}/auction/{aid}"))
            start += PAGE_SIZE
            ids = self._fetch_page_ids(session, start, end_offset)
        return refs

    @staticmethod
    def _fetch_page_ids(session, start, end_offset):
        """Retries an empty page before trusting it as genuine end of
        listing -- see the module docstring for the confirmed real,
        transient failure this guards against."""
        for attempt in range(_MAX_PAGE_RETRIES):
            html = session.get(f"{BASE_URL}{LIST_PATH}?start={start}").text
            ids = _AUCTION_ID.findall(html)
            if ids or (end_offset is not None and start >= end_offset):
                return ids
            if attempt < _MAX_PAGE_RETRIES - 1:
                time.sleep(2 ** attempt)
        if end_offset is not None and start < end_offset:
            raise RuntimeError(
                f"winebarrel/discover: start={start} returned no "
                f"auctions after {_MAX_PAGE_RETRIES} retries, but the "
                f"listing's own pagination says it continues to "
                f"start={end_offset} -- this is the transient "
                f"empty-page failure documented in the module "
                f"docstring, not genuine end of listing; investigate "
                f"before trusting a truncated result")
        return []

    def fetch(self, session, ref):
        html = session.get(ref.url).text
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={
                "auction": {"id": ref.auction_id, "name": None, "date": None},
                "lots": [_map_lot(ref.auction_id, html)],
            },
        )


def _map_lot(auction_id, html):
    title_m = _TITLE.search(html)
    wine = title_m.group(1).strip() if title_m else None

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

    auction_end = ended_m.group(1) if ended_m else None
    # A degenerate/placeholder record (see module docstring, id 6099)
    # -- never a real sale, whatever _MAXBID happened to match.
    is_placeholder = auction_end == _EPOCH_SENTINEL

    hammer = None
    if maxbid_m and not is_placeholder:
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
        "auction_end": None if is_placeholder else auction_end,
        "currency": "CHF",
    }

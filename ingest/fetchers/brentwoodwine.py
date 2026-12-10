"""Fetcher for Brentwood Wine (auctions.brentwoodwine.com), a wine- and
spirits-auction house running on the white-label "Auction Mobility"
platform (confirmed via its own footer: "Powered by Auction Mobility").

The platform's real backend API (``production4-server.auctionmobility.com``)
requires an ``access_token``/``client_password`` -- a bare anonymous call
returns 401. But the public-facing website pages themselves render
server-side and embed the COMPLETE API result as one JSON blob
(``viewVars = {...}``, this platform's AngularJS 1.5.8 bootstrap data)
directly in the HTML -- including the realized ``sold_price`` per lot --
with no login needed at all. Confirmed 2026-11-28: a lot's anonymously
fetched ``sold_price`` matched exactly what a logged-in browser displayed as
"SOLD $110". No browser/session cookie is used here, just a plain GET.

- discover: paginate ``/auctions/past?page=N`` (1-indexed). The real
  past-auction list lives under ``viewVars["auctions"]["result_page"]``,
  newest-closed-first, 926 total as of 2026-11-28
  (``viewVars["auctions"]["query_info"]["total_num_results"]``), 20 per
  page. Confirmed real (unlike bestwineauctions.py's platform, which
  re-serves the last page forever past the end): a page past the real last
  one returns a genuinely empty ``result_page``, so "stop on empty" alone
  is a safe, sufficient termination condition -- no clamp-detection needed.
  Each entry's own ``_detail_url`` is the ready-made frontend-relative
  auction page URL (``/auctions/{row_id}/{slug}``). The regular,
  cutoff-gated ``discover()`` stops once a whole page's ``time_start``
  values are all older than ``cutoff_days`` (same convention as
  bestwineauctions.py) -- this house closes several auctions a week across
  multiple sale lines (weekly/weekend wine, spirits, DC), so an unbounded
  scan every month would be needless repeated work once the backlog is
  caught up. ``discover_backfill()`` disables the cutoff for the one-time
  full-history pull (``data/run_brentwoodwine_backfill.py``).
- fetch: load the auction's own detail page, then re-request it with
  ``?page=N`` -- confirmed real: this changes
  ``viewVars["lots"]["result_page"]`` to the next ``page_size``-lot page
  (``page_size`` observed as 36), in ``auction_date+lot_number`` order.
  Paginated the same empty-page-terminates way as discover(), with a
  ``row_id``-based seen-set as a defensive duplicate guard (same reasoning
  as ackerwines.py's cursor pagination) rather than trusting lot_number to
  be gap-free (confirmed real: lot numbers DO skip, e.g. one auction's lots
  went ...70, 73, 74 with no 71/72 at all).
- Per lot, bottle size comes from the lot's own ``dimensions`` field (e.g.
  "750ml", "1.5L", or the US customs fraction-of-a-quart label used for
  imported-spirits bottles, e.g. "23/32 quart" for a 700ml import) -- NOT
  parsed out of the free-text ``title``. This deliberately avoids the same
  title-embedded-number collision class of bug just fixed for Koppe (see
  build_db.py's ``_KOPPE_PDF_TITLE_RE`` comment): confirmed real here too --
  e.g. the lot "Alvear Pedro Ximenez Solera 1927 NV 375ml" has "1927" baked
  into its title (the solera's founding year, nothing to do with a vintage
  year), which a vintage-from-title regex would misread as 1927.
  ``truncated_description`` instead carries the platform's own explicit
  labeled fields (``<b>Vintage</b>: 2021``); for whisky/spirits lots there
  is no "Vintage" label at all -- ``<b>Distilled year</b>: 1974`` (or
  "Spring 1974") is the closest analogue and used as a fallback, never
  guessed from the title either. The platform itself uses **1001** as its
  own NV/non-vintage sentinel (confirmed: "Alvear Amontillado Secular NV
  375ml" has ``Vintage: 1001``) -- mapped to ``None`` here, never archived
  as a literal year 1001.
- A lot's buyer's-premium rate is only ever stated as marketing free text in
  the auction description (e.g. "20% Buyer's Premium") -- the structured
  ``default_buyers_premium``/``minimum_buyers_premium`` fields were ``None``/
  "0.00" on every auction sampled, i.e. not actually populated with the real
  rate. Same convention as every other house with no reliably structured
  rate (e.g. hdh, the legacy baghera JSON): ``buyer_premium``/``total_price``
  are left unset rather than regex-scraped out of promotional text, and
  ``sold_price`` (confirmed to equal the raw winning bid amount, not
  bid+premium -- it matches ``timed_auction_bid.amount`` exactly) is
  archived as ``hammer_price`` with ``price_basis="HAMMER"``.
"""
import datetime
import re
import time

from ._auction_mobility import extract_viewvars as _extract_viewvars
from ._auction_mobility import parse_dt as _parse_dt
from ._auction_mobility import total_num_results as _total_num_results
from ..models import AuctionRef, FetchResult

BASE_URL = "https://auctions.brentwoodwine.com"
# This house closes several auctions a week across multiple sale lines
# (weekly/weekend wine, spirits, DC) -- a generous-but-bounded window so a
# monthly job that's a bit late still sees everything newly closed.
DEFAULT_CUTOFF_DAYS = 60
# Confirmed real (2026-11-28): the platform's own NV/non-vintage sentinel.
NV_SENTINEL = 1001
# Neither discover() nor fetch() checked the response status or
# retried a transient failure before handing the body to
# extract_viewvars() -- a non-200 response already fails loud (no
# "viewVars = {" marker, so extract_viewvars() returns None and the
# existing RuntimeError fires), but with no retry at all, so even a
# single transient blip aborted the whole run for this page instead of
# recovering immediately.
_MAX_RETRIES = 3


def _get_retrying(session, url):
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, timeout=30)
            if getattr(resp, "status_code", 200) == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp

_DESC_FIELD_RE = re.compile(r"<b>([^<]+)</b>:\s*([^<]*)")
_YEAR_RE = re.compile(r"(1[5-9]\d{2}|20\d{2})")
_DIMENSIONS_ML_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*ml\s*$", re.IGNORECASE)
# Confirmed real bug (senior review): a single "c?l" pattern matched BOTH
# "L" and "cl" but applied the liters conversion (x10) to both, so "75cl"
# (a standard 750ml bottle, common European notation) was archived as
# bottle_size_dl=750.0 -- a 100x error -- instead of 7.5. Split into two
# patterns, each with its own conversion.
_DIMENSIONS_CL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*cl\s*$", re.IGNORECASE)
_DIMENSIONS_L_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*l\s*$", re.IGNORECASE)
# US customs size labels used on imported-spirits bottles that have no
# metric size on their own label (confirmed real, 2026-11-28, across a
# "January Spirits Auction" sample): a plain count ("1 pint", "23 oz"), a
# bare fraction ("23/32 quart"), or a mixed number ("26 2/3 oz") are all
# seen, so the numeric part is split off and parsed separately rather than
# handled by one single pattern per unit.
_DIMENSIONS_IMPERIAL_RE = re.compile(
    r"^\s*(?P<amount>.+?)\s*(?P<unit>quarts?|pints?|ounces?|oz)\.?\s*$",
    re.IGNORECASE)
_MIXED_NUMBER_RE = re.compile(
    r"^(?:(\d+(?:\.\d+)?)\s+)?(\d+)\s*/\s*(\d+)$")
_PLAIN_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")
# Deciliters per unit (1 US fl oz = 0.0295735 L = 0.295735 dl).
_DL_PER_IMPERIAL_UNIT = {
    "quart": 9.46353, "pint": 4.73176, "oz": 0.295735, "ounce": 0.295735,
}


class BrentwoodwineFetcher:
    provider = "brentwoodwine"

    def __init__(self, cutoff_days=DEFAULT_CUTOFF_DAYS):
        self.cutoff_days = cutoff_days

    def discover(self, session):
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=self.cutoff_days)
                  if self.cutoff_days else None)
        refs = []
        page = 1
        while True:
            url = f"{BASE_URL}/auctions/past?page={page}"
            resp = _get_retrying(session, url)
            if resp is None or getattr(resp, "status_code", 200) != 200:
                raise RuntimeError(
                    f"brentwoodwine: {url} never returned a readable "
                    f"response (last status: "
                    f"{getattr(resp, 'status_code', None)})")
            vv = _extract_viewvars(resp.text)
            if vv is None:
                raise RuntimeError(
                    "brentwoodwine: viewVars not found on "
                    f"/auctions/past?page={page}")
            entries = (vv.get("auctions") or {}).get("result_page") or []
            if not entries:
                break
            for entry in entries:
                row_id = entry.get("row_id")
                detail = entry.get("_detail_url")
                if not row_id or not detail:
                    continue
                refs.append(AuctionRef(
                    provider=self.provider, auction_id=row_id,
                    url=BASE_URL + detail, title=entry.get("title")))
            if cutoff is not None:
                starts = [d for d in (_parse_dt(e.get("time_start"))
                                      for e in entries) if d is not None]
                if starts and max(starts) < cutoff:
                    break
            page += 1
        return refs

    def discover_backfill(self, session):
        """Unbounded ``discover()`` for the one-time full historical crawl --
        see ``data/run_brentwoodwine_backfill.py``."""
        saved = self.cutoff_days
        self.cutoff_days = None
        try:
            return self.discover(session)
        finally:
            self.cutoff_days = saved

    def fetch(self, session, ref):
        auction_meta = None
        lots_raw = []
        total = None
        page = 1
        while True:
            url = ref.url + (f"?page={page}" if page > 1 else "")
            resp = _get_retrying(session, url)
            if resp is None or getattr(resp, "status_code", 200) != 200:
                raise RuntimeError(
                    f"brentwoodwine/{ref.auction_id}: {url} never "
                    f"returned a readable response (last status: "
                    f"{getattr(resp, 'status_code', None)})")
            vv = _extract_viewvars(resp.text)
            if vv is None:
                raise RuntimeError(
                    f"brentwoodwine/{ref.auction_id}: viewVars not found")
            if auction_meta is None:
                auction_meta = vv.get("auction")
                if not auction_meta:
                    raise RuntimeError(
                        f"brentwoodwine/{ref.auction_id}: no auction block")
            lots_block = vv.get("lots") or {}
            page_lots = lots_block.get("result_page") or []
            if not page_lots:
                break
            lots_raw.extend(page_lots)
            if total is None:
                total = _total_num_results(lots_block)
            # Review finding: ``total_num_results`` (the server's own
            # declared lot count, same completion signal ackerwines.py
            # uses for its own pagination) is the primary stop condition,
            # not a row_id-based "no new lots on this page" check -- a
            # page whose lots all happen to lack row_id would otherwise
            # look identical to "nothing but duplicates" and silently
            # truncate every remaining page of this auction.
            if total is not None and len(lots_raw) >= total:
                break
            page += 1

        if not lots_raw:
            raise RuntimeError(f"brentwoodwine/{ref.auction_id}: no lots")
        # Defensive dedup only (e.g. a server-side repeat of the same
        # page) -- never used to decide when pagination is done, so a
        # missing row_id can at most fail to dedupe, never truncate real
        # lots.
        seen_ids = set()
        deduped = []
        for lot in lots_raw:
            key = lot.get("row_id")
            if key is not None:
                if key in seen_ids:
                    continue
                seen_ids.add(key)
            deduped.append(lot)
        lots_raw = deduped

        end_dt = _parse_dt(auction_meta.get("effective_end_time"))
        if end_dt is None:
            # Confirmed real gap (never actually observed -- discover()
            # only ever returns entries from /auctions/past, which are by
            # definition already closed): a missing/unparseable
            # effective_end_time used to fail OPEN (proceed to archive)
            # instead of failing safe, same class of bug ackerwines.py's
            # own endDate gate guards against.
            raise RuntimeError(
                f"brentwoodwine/{ref.auction_id}: effective_end_time "
                "missing or unparseable, cannot confirm closed")
        if end_dt > datetime.datetime.now(datetime.timezone.utc):
            raise RuntimeError(
                f"brentwoodwine/{ref.auction_id}: not closed yet")

        rows = [_map_lot(lot) for lot in lots_raw]
        return FetchResult(
            provider=self.provider, auction_id=ref.auction_id,
            data={
                "auction": {
                    "id": auction_meta.get("row_id"),
                    "name": auction_meta.get("title"),
                    "date": end_dt.date().isoformat(),
                    "currency": auction_meta.get("currency_code"),
                    "location": auction_meta.get("location_name"),
                },
                "lots": rows,
            })


def _desc_fields(html):
    """"<b>Vintage</b>: 2021 <br/><b>Region</b>: Oregon <br/>" ->
    {"Vintage": "2021", "Region": "Oregon"}."""
    if not html:
        return {}
    return {label.strip(): value.strip()
            for label, value in _DESC_FIELD_RE.findall(html)}


def _vintage(fields):
    raw = fields.get("Vintage")
    if raw is not None:
        year = to_int_or_none(raw)
        return year if year is not None and year != NV_SENTINEL else None
    # Spirits lots have no "Vintage" label at all -- "Distilled year" (free
    # text, e.g. "Spring 1974") is the closest analogue, never read off the
    # title.
    distilled = fields.get("Distilled year")
    if distilled:
        m = _YEAR_RE.search(distilled)
        if m:
            return int(m.group(1))
    return None


def to_int_or_none(text):
    m = re.search(r"\d+", text or "")
    return int(m.group()) if m else None


def _parse_amount(text):
    """A plain count ("23"), a bare fraction ("23/32"), or a mixed number
    ("26 2/3") -> float. Returns None for anything else."""
    text = text.strip()
    m = _MIXED_NUMBER_RE.match(text)
    if m:
        whole, num, den = m.groups()
        return (float(whole) if whole else 0.0) + int(num) / int(den)
    if _PLAIN_NUMBER_RE.match(text):
        return float(text)
    return None


def _dimensions_dl(text):
    """Per-bottle size, in deciliters. "750ml"/"1.5L" are the common case;
    imported-spirits bottles are sometimes labeled with a US customs size
    instead of a metric one ("23/32 quart" for a ~700ml import, "1 pint",
    "26 2/3 oz") -- anything unrecognized is left as None rather than
    guessed, with the raw text preserved separately (``bottle_size_raw``)
    for later investigation."""
    if not text:
        return None
    m = _DIMENSIONS_ML_RE.match(text)
    if m:
        return round(float(m.group(1)) / 100, 4)
    m = _DIMENSIONS_CL_RE.match(text)
    if m:
        return round(float(m.group(1)) / 10, 4)
    m = _DIMENSIONS_L_RE.match(text)
    if m:
        return round(float(m.group(1)) * 10, 4)
    m = _DIMENSIONS_IMPERIAL_RE.match(text)
    if m:
        amount = _parse_amount(m.group("amount"))
        per_unit = _DL_PER_IMPERIAL_UNIT.get(m.group("unit").lower().rstrip("s"))
        if amount is not None and per_unit is not None:
            return round(amount * per_unit, 4)
    return None


def _to_float(text):
    if text is None or text == "":
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _map_lot(lot):
    status = lot.get("status")
    sold = status == "sold"
    hammer = _to_float(lot.get("sold_price")) if sold else None
    if sold and hammer is None:
        # Confirmed never actually seen, but same defensive convention as
        # every other fetcher: a "sold" status with no parseable price is
        # a nonsensical state this schema has no anomaly flag for, so it
        # falls back to not-sold rather than archiving a bogus sale.
        sold = False
    fields = _desc_fields(lot.get("truncated_description"))
    row_id = lot.get("row_id")
    detail_url = lot.get("_detail_url")
    return {
        "lot_no": (str(lot.get("lot_number"))
                  if lot.get("lot_number") is not None else None),
        "source_lot_key": f"brentwoodwine:{row_id}" if row_id else None,
        "wine": lot.get("title"),
        "producer": lot.get("artist"),
        "vintage": _vintage(fields),
        "region": fields.get("Region"),
        "quantity": lot.get("quantity"),
        "bottle_size_raw": lot.get("dimensions"),
        "bottle_size_dl": _dimensions_dl(lot.get("dimensions")),
        "estimate_low": _to_float(lot.get("estimate_low")),
        "estimate_high": _to_float(lot.get("estimate_high")),
        "hammer_price": hammer,
        "realised_price": hammer,
        "total_price": hammer,
        "price_basis": "HAMMER" if hammer is not None else "UNKNOWN",
        "currency": lot.get("currency_code"),
        "sold": sold,
        "mixed_lot": bool(lot.get("is_mixed_lot")),
        "description": _describe(fields),
        "source_url": BASE_URL + detail_url if detail_url else None,
    }


def _describe(fields):
    """A readable free-text summary of every labeled field the lot's own
    description carries ("Country", "Varietal", "Notes", "Proof", "Abv",
    "Age", "Bottle#", "Batch#", ...) beyond what has its own column --
    kept as one text blob rather than forced into a column with a
    different real meaning (e.g. a grape varietal is not a
    "classification" in the sense every other house uses that column
    for)."""
    skip = {"Lot contains", "Vintage", "Region"}
    parts = [f"{k}: {v}" for k, v in fields.items() if k not in skip and v]
    return "; ".join(parts) if parts else None

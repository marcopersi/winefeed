"""Phase 4a "Katalog-Scanner": admin uploads/fetches an upcoming auction's
catalog, every lot gets fuzzy-matched against the live wines table and
stored as needs_review, a human confirms/rejects/rematches, and
confirmed+resolved lots are scored against their own historical price
record (api/catalog_scoring.py) -- never writes to the read-only price
DB (db.py), only to the writable auth DB's own catalog_scans/
catalog_scan_lots tables (auth_db.py).

Admin-only (require_admin) by construction (dependencies=[...] on the
router, same convention as api/admin.py). Every endpoint scopes by
``current_user["id"]`` -- see auth_db.py's own isolation comments on
get_catalog_scan/list_catalog_scan_lots/get_catalog_scan_lot for why a
foreign scan_id/lot_id must 404, never 403 (no oracle).

Ingestion (fetch/upload-file/upload) runs via run_in_threadpool: both
the upstream fetch (httpx, catalog_sources.weinauktion.fetch_open_lots)
and the per-row fuzzy matching (wine_match.suggest_wines, CPU-bound) are
blocking calls that would otherwise stall the whole event loop for
every other concurrent request. Confirmed real and non-trivial: a full
3045-lot Steinfels catalog takes roughly 70-100 seconds end to end
(fetch ~3s, a cold wine-index build ~30s the first time this process
matches anything, then ~20ms/lot of matching) -- callers (eventually
the admin frontend) must expect a long-running request, not a
sub-second response, and show a spinner rather than a short timeout."""
import json
import math
import uuid
from datetime import date

from fastapi import (
    APIRouter, Depends, File, Form, HTTPException, Query, Request,
    UploadFile,
)
from starlette.concurrency import run_in_threadpool

import auth_db
import catalog_scoring
import db
import wine_match
from auth import require_admin
from bottle_size import parse_bottle_size_dl
from catalog_sources.denzauktionen import FILE_PARSERS, parse_catalog_file
from catalog_sources.weinauktion import fetch_open_lots
from csv_upload import read_csv_rows
from schemas import (
    CatalogScanCandidate, CatalogScanDetailResponse, CatalogScanFetchRequest,
    CatalogScanListResponse, CatalogScanLotPatchRequest,
    CatalogScanLotResponse, CatalogScanSummary, CatalogScanUploadResponse,
)

router = APIRouter(
    prefix="/v1/admin/catalog-scans", dependencies=[Depends(require_admin)])

# db.get_fx_rate compares this string lexicographically against
# fx_rates.date ("date <= ?", both ISO) -- a non-ISO auction_date (e.g.
# the German "01.11.2026") wouldn't error, it would just compare as
# garbage against real ISO dates and silently return the wrong rate (or
# none at all, masquerading as FX_UNAVAILABLE). Caught here, once, for
# all three ingestion paths, rather than downstream in scoring. A
# regex alone would accept a shape-valid but calendrically impossible
# date (e.g. "2026-13-45"), so this parses with date.fromisoformat
# instead, which rejects those too.

# A catalog PDF this big has no legitimate reason to exist -- caps
# memory/CPU for a single admin-only upload, same purpose as
# csv_upload.MAX_BODY_BYTES for the CSV path (generous headroom over it
# since a scanned, image-heavy PDF catalog is far bigger than CSV text).
MAX_FILE_BYTES = 25 * 1024 * 1024

_CSV_REQUIRED_COLUMNS = (
    "lot_no", "wine", "producer", "vintage", "quantity", "estimate_low",
    "estimate_high", "currency")
_CSV_OPTIONAL_COLUMNS = ("bottle_size", "description")


def _normalize_raw_lot(raw):
    """Every catalog_sources parser (and the CSV fallback below) returns
    a RawCatalogLot-shaped dict, but not an IDENTICAL one: denzauktionen
    already resolves ``bottle_size_dl`` itself (its unit table is
    resolved at parse time) and leaves ``bottle_size`` always None,
    while weinauktion.fetch_open_lots leaves the raw unit WORD in
    ``bottle_size`` for the caller to resolve uniformly -- see that
    function's own docstring. ``lot.get("bottle_size_dl") or
    parse_bottle_size_dl(...)`` handles both: when the former is
    already a real float, the latter is never even evaluated against
    anything but None (denz's own ``bottle_size`` is always None)."""
    bottle_size_raw = raw.get("bottle_size")
    bottle_size_dl = raw.get("bottle_size_dl") or parse_bottle_size_dl(
        bottle_size_raw)
    return {
        "lot_no": str(raw["lot_no"]),
        "producer_raw": raw.get("producer"),
        "wine_raw": raw.get("wine"),
        "region_raw": raw.get("region"),
        "vintage": raw.get("vintage"),
        "quantity": raw.get("quantity"),
        "estimate_low": raw.get("estimate_low"),
        "estimate_high": raw.get("estimate_high"),
        "currency": raw.get("currency"),
        "bottle_size_raw": bottle_size_raw,
        "bottle_size_dl": bottle_size_dl,
        "description": raw.get("description"),
        "mixed_lot": bool(raw.get("mixed_lot")),
    }


def _parse_csv_row(row, row_index):
    """Turn one CSV row (all-string values from csv_upload.read_csv_rows)
    into the same RawCatalogLot shape the other two input paths produce,
    so every row downstream of this function is handled identically.
    Raises HTTPException(422) naming the offending row -- never a silent
    skip or a generic "upload failed"."""
    def err(msg):
        raise HTTPException(422, f"CSV row {row_index}: {msg}")

    # csv.DictReader's restval fills a row SHORTER than the header
    # (e.g. a trailing column accidentally omitted) with None, not a
    # missing key -- int(None)/float(None) raise TypeError, which must
    # be caught here alongside (KeyError, ValueError) or a plain typo'd
    # row would 500 instead of the documented per-row 422.
    vintage = None
    if row.get("vintage"):
        try:
            vintage = int(row["vintage"])
        except (TypeError, ValueError):
            err("vintage must be a 4-digit year or empty (NV)")
    try:
        quantity = int(row["quantity"])
    except (KeyError, TypeError, ValueError):
        err("quantity must be a positive integer")
    if quantity <= 0:
        err("quantity must be a positive integer")
    try:
        estimate_low = float(row["estimate_low"])
        estimate_high = float(row["estimate_high"])
    except (KeyError, TypeError, ValueError):
        err("estimate_low/estimate_high must be numbers")
    # float() also accepts "-5"/"inf"/"nan" -- catalog_scoring.score_lot
    # independently guards estimate_high (covering the fetch/file paths
    # too), but a garbage estimate_low would otherwise reach storage and
    # display unchallenged, since score_lot never looks at it.
    if not (math.isfinite(estimate_low) and math.isfinite(estimate_high)):
        err("estimate_low/estimate_high must be finite numbers")
    if estimate_low < 0 or estimate_high <= 0:
        err("estimate_low must not be negative, estimate_high must be positive")
    if estimate_low > estimate_high:
        err("estimate_low must not exceed estimate_high")
    currency = (row.get("currency") or "").strip().upper()
    if len(currency) != 3:
        err("currency must be a 3-letter ISO code")
    return {
        "lot_no": row["lot_no"], "wine": row.get("wine") or None,
        "producer": row.get("producer") or None, "region": None,
        "vintage": vintage, "quantity": quantity,
        "estimate_low": estimate_low, "estimate_high": estimate_high,
        "currency": currency, "bottle_size": row.get("bottle_size") or None,
        "description": row.get("description") or None, "mixed_lot": False,
    }


def _validate_auction_date(auction_date):
    """Returns the canonical YYYY-MM-DD string -- date.fromisoformat
    (Python 3.11+) also accepts other ISO 8601 shapes (basic "20261101",
    ISO week dates "2026-W48-1") that parse to a real date but are NOT
    the YYYY-MM-DD shape db.get_fx_rate's string comparison depends on;
    returning ``parsed.isoformat()`` instead of the raw input guarantees
    every caller downstream always gets that one shape, regardless of
    which valid ISO variant the client sent."""
    try:
        parsed = date.fromisoformat(auction_date)
    except ValueError:
        raise HTTPException(
            422, "auction_date must be an ISO date (YYYY-MM-DD)") from None
    return parsed.isoformat()


def _match_lots(normalized_lots):
    """One wine_match.suggest_wines call per non-mixed, non-empty lot,
    all sharing a single price-DB connection (and therefore the SAME
    cached wine index, see wine_match._get_index) -- opening one
    connection per lot would rebuild nothing (the index cache is
    process-global), but would still pay one sqlite3.connect()/UDF-
    registration per row for no benefit. A mixed lot (producer=wine=
    None by catalog_sources' own contract) is never matched at all --
    suggest_wines would return [] for it anyway (no query tokens), so
    skipping the call outright is just as correct and a little
    cheaper over a multi-thousand-lot catalog."""
    def run(conn):
        all_candidates = []
        for lot in normalized_lots:
            if lot["mixed_lot"] or not (lot["producer_raw"] or lot["wine_raw"]):
                all_candidates.append([])
                continue
            suggestions = wine_match.suggest_wines(
                conn, db.DB_PATH, lot["producer_raw"] or "",
                lot["wine_raw"] or "", lot["region_raw"],
                vintage=lot["vintage"])
            all_candidates.append([
                {"stable_key": s.candidate.stable_key,
                 "canonical_name": s.candidate.canonical_name,
                 "producer": s.candidate.producer,
                 "region": s.candidate.region, "score": s.score}
                for s in suggestions])
        return all_candidates
    return db.with_conn(run)


def _ingest_lots(*, current_user, house, source, auction_title,
                  auction_date, premium_rate, label, raw_lots,
                  skipped_count):
    """Shared tail of all three ingestion endpoints, from raw parsed
    lots through matching to storage. Must run off the event loop (see
    this module's own docstring) -- callers wrap this in
    run_in_threadpool, not the other way around, so the fetch/parse step
    above this function's own call site is covered too."""
    if not raw_lots:
        raise HTTPException(422, "no lot rows found in the uploaded data")
    normalized = [_normalize_raw_lot(r) for r in raw_lots]
    candidate_lists = _match_lots(normalized)
    for lot, candidates in zip(normalized, candidate_lists):
        lot["candidates_json"] = json.dumps(candidates, ensure_ascii=False)
    scan_id = str(uuid.uuid4())
    auth_db.with_conn(lambda conn: auth_db.insert_catalog_scan(
        conn, scan_id=scan_id, user_id=current_user["id"], label=label or auction_title,
        house_name=house, source=source, auction_title=auction_title,
        auction_date=auction_date, premium_rate=premium_rate,
        skipped_count=skipped_count, lots=normalized))
    scan = auth_db.with_conn(
        lambda conn: auth_db.get_catalog_scan(conn, scan_id, current_user["id"]))
    lot_rows = auth_db.with_conn(
        lambda conn: auth_db.list_catalog_scan_lots(conn, scan_id, current_user["id"]))
    return CatalogScanUploadResponse(
        scan=_scan_summary(scan),
        lots=[_lot_response_from_row(row) for row in lot_rows])


def _scan_summary(row):
    return CatalogScanSummary(
        id=row["id"], uploaded_at=row["uploaded_at"], label=row["label"],
        house_name=row["house_name"], source=row["source"],
        auction_title=row["auction_title"], auction_date=row["auction_date"],
        premium_rate=row["premium_rate"], row_count=row["row_count"],
        skipped_count=row["skipped_count"], matched_count=row["matched_count"],
        needs_review_count=row["needs_review_count"])


def _parse_candidates(candidates_json):
    if not candidates_json:
        return []
    return [CatalogScanCandidate(**c) for c in json.loads(candidates_json)]


def _lot_response_from_row(row, *, status_override=None, scoring=None,
                            canonical_name=None, matched_producer=None,
                            matched_region=None):
    scoring = scoring or {}
    return CatalogScanLotResponse(
        id=row["id"], lot_no=row["lot_no"], producer_raw=row["producer_raw"],
        wine_raw=row["wine_raw"], region_raw=row["region_raw"],
        vintage=row["vintage"], quantity=row["quantity"],
        estimate_low=row["estimate_low"], estimate_high=row["estimate_high"],
        currency=row["currency"], bottle_size_raw=row["bottle_size_raw"],
        bottle_size_dl=row["bottle_size_dl"], description=row["description"],
        mixed_lot=bool(row["mixed_lot"]),
        status=status_override or row["status"],
        stable_key=row["stable_key"],
        candidates=_parse_candidates(row["candidates_json"]),
        confirmed_at=row["confirmed_at"],
        canonical_name=canonical_name, matched_producer=matched_producer,
        matched_region=matched_region,
        flags=scoring.get("flags", []),
        undervalued_score=scoring.get("undervalued_score"),
        estimate_high_eur_per_bottle=scoring.get("estimate_high_eur_per_bottle"),
        median_eur=scoring.get("median_eur"), p25_eur=scoring.get("p25_eur"),
        p75_eur=scoring.get("p75_eur"), n_obs=scoring.get("n_obs"),
        latest_observation_date=scoring.get("latest_observation_date"))


def _score_lot_response(conn, scan, row):
    """Live-resolves a 'matched' row's stable_key and scores it fresh
    on every call -- never cached/persisted, see this module's own
    docstring and catalog_scoring.score_lot's own for why a score must
    always reflect the CURRENT price DB, not a stale snapshot from
    whenever the lot was confirmed."""
    status = row["status"]
    canonical_name = matched_producer = matched_region = None
    scoring = {}
    if status == "matched":
        candidate = wine_match.resolve_stable_key(conn, row["stable_key"])
        if candidate is None:
            status = "unresolved"
        else:
            canonical_name = candidate.canonical_name
            matched_producer = candidate.producer
            matched_region = candidate.region
            scoring = catalog_scoring.score_lot(
                conn, wine_id=candidate.wine_id, vintage=row["vintage"],
                estimate_high=row["estimate_high"], quantity=row["quantity"],
                currency=row["currency"], bottle_size_dl=row["bottle_size_dl"],
                premium_rate=scan["premium_rate"],
                price_date=scan["auction_date"],
                mixed_lot=bool(row["mixed_lot"]))
    return _lot_response_from_row(
        row, status_override=status, scoring=scoring,
        canonical_name=canonical_name, matched_producer=matched_producer,
        matched_region=matched_region)


@router.post("/fetch", response_model=CatalogScanUploadResponse)
async def fetch_catalog(
        body: CatalogScanFetchRequest, current_user=Depends(require_admin)):
    auction_date = _validate_auction_date(body.auction_date)

    def run():
        raw_lots, skipped_count = fetch_open_lots(
            body.house, body.auction_url_or_id)
        return _ingest_lots(
            current_user=current_user, house=body.house, source="fetch",
            auction_title=body.auction_title, auction_date=auction_date,
            premium_rate=body.premium_rate, label=body.label,
            raw_lots=raw_lots, skipped_count=skipped_count)
    return await run_in_threadpool(run)


@router.post("/upload-file", response_model=CatalogScanUploadResponse)
async def upload_catalog_file(
        request: Request, *, house: str = Form(...),
        premium_rate: float = Form(..., ge=0, le=1),
        auction_title: str = Form(...), auction_date: str = Form(...),
        label: str | None = Form(None), file: UploadFile = File(...),
        current_user=Depends(require_admin)):
    # CSRF guard: multipart/form-data is one of the three CORS "simple"
    # content types, so it cannot be changed to force a browser
    # preflight the way csv_upload.py's text/csv requirement does (see
    # that module's own docstring). Requiring a non-safelisted header
    # instead, and REJECTING its absence HERE (not just adding it on
    # the client, which protects nothing -- a forged request is never
    # built with our frontend's code, so a client-only header checks
    # nothing about who's asking) forces the same effect from the
    # other end: a request without this header is refused outright
    # (blocks a plain cross-site <form>, which cannot set custom
    # headers at all, and any hostile fetch()/XHR that doesn't bother
    # adding it); a request WITH it becomes non-simple, so the browser
    # preflights it, and CORSMiddleware's allowlist (main.py) then
    # blocks the actual request for any origin outside CORS_ORIGINS --
    # including a same-SITE-but-different-origin one that SameSite=Lax
    # alone would not stop (main.py's own CORS comment already flags
    # this gap for a same-site deployment shape).
    if request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(400, "missing required X-Requested-With header")
    auction_date = _validate_auction_date(auction_date)
    if house not in FILE_PARSERS:
        raise HTTPException(
            400, f"no file-upload parser registered for house {house!r}")
    file_bytes = await file.read(MAX_FILE_BYTES + 1)
    if len(file_bytes) > MAX_FILE_BYTES:
        raise HTTPException(413, f"upload exceeds {MAX_FILE_BYTES} bytes")

    def run():
        raw_lots, skipped_count = parse_catalog_file(house, file_bytes)
        return _ingest_lots(
            current_user=current_user, house=house, source="file",
            auction_title=auction_title, auction_date=auction_date,
            premium_rate=premium_rate, label=label,
            raw_lots=raw_lots, skipped_count=skipped_count)
    return await run_in_threadpool(run)


@router.post("/upload", response_model=CatalogScanUploadResponse)
async def upload_catalog_csv(
        request: Request, *, house_name: str = Query(...),
        auction_title: str = Query(...), auction_date: str = Query(...),
        premium_rate: float = Query(..., ge=0, le=1),
        label: str | None = Query(None),
        current_user=Depends(require_admin)):
    auction_date = _validate_auction_date(auction_date)
    csv_rows = await read_csv_rows(
        request, _CSV_REQUIRED_COLUMNS, _CSV_OPTIONAL_COLUMNS)

    def run():
        raw_lots = [
            _parse_csv_row(row, i + 1) for i, row in enumerate(csv_rows)]
        return _ingest_lots(
            current_user=current_user, house=house_name, source="csv",
            auction_title=auction_title, auction_date=auction_date,
            premium_rate=premium_rate, label=label,
            raw_lots=raw_lots, skipped_count=0)
    return await run_in_threadpool(run)


@router.get("/", response_model=CatalogScanListResponse)
def list_scans(current_user=Depends(require_admin)):
    rows = auth_db.with_conn(
        lambda conn: auth_db.list_catalog_scans(conn, current_user["id"]))
    return CatalogScanListResponse(scans=[_scan_summary(r) for r in rows])


@router.delete("/{scan_id}", status_code=204)
def delete_scan(scan_id: str, current_user=Depends(require_admin)):
    deleted = auth_db.with_conn(
        lambda conn: auth_db.delete_catalog_scan(conn, scan_id, current_user["id"]))
    if not deleted:
        raise HTTPException(404, "scan not found")


@router.get("/{scan_id}", response_model=CatalogScanDetailResponse)
def get_scan(scan_id: str, current_user=Depends(require_admin)):
    scan = auth_db.with_conn(
        lambda conn: auth_db.get_catalog_scan(conn, scan_id, current_user["id"]))
    if scan is None:
        raise HTTPException(404, "scan not found")
    lot_rows = auth_db.with_conn(
        lambda conn: auth_db.list_catalog_scan_lots(conn, scan_id, current_user["id"]))
    responses = db.with_conn(
        lambda conn: [_score_lot_response(conn, scan, row) for row in lot_rows])
    ranked = sorted(
        (r for r in responses if r.status == "matched" and not r.flags),
        key=lambda r: r.undervalued_score, reverse=True)
    unscored = [r for r in responses if r.status == "matched" and r.flags]
    review = [r for r in responses if r.status != "matched"]
    return CatalogScanDetailResponse(
        scan=_scan_summary(scan), ranked=ranked, unscored=unscored,
        review=review)


@router.patch("/{scan_id}/lots/{lot_id}", response_model=CatalogScanLotResponse)
def patch_lot(
        scan_id: str, lot_id: int, body: CatalogScanLotPatchRequest,
        current_user=Depends(require_admin)):
    user_id = current_user["id"]
    if body.action == "confirm":
        if not body.stable_key:
            raise HTTPException(422, "stable_key is required to confirm")
        # Live-verified here too, not just trusted because it was one of
        # the lot's own stored candidates -- see wine_match.
        # resolve_stable_key's own docstring (a candidate list generated
        # minutes/hours ago may have drifted since).
        candidate = db.with_conn(
            lambda conn: wine_match.resolve_stable_key(conn, body.stable_key))
        if candidate is None:
            raise HTTPException(
                422, "stable_key does not resolve to a current wine")
        row = auth_db.with_conn(lambda conn: auth_db.update_catalog_scan_lot(
            conn, scan_id=scan_id, user_id=user_id, lot_id=lot_id,
            status="matched", stable_key=body.stable_key))
    elif body.action == "reject":
        row = auth_db.with_conn(lambda conn: auth_db.update_catalog_scan_lot(
            conn, scan_id=scan_id, user_id=user_id, lot_id=lot_id,
            status="rejected", stable_key=None))
    else:  # rematch, validated by CatalogScanLotPatchRequest._valid_action
        if not (body.producer_raw or body.wine_raw or body.region_raw):
            raise HTTPException(
                422, "rematch requires at least one of producer_raw/"
                     "wine_raw/region_raw")
        existing = auth_db.with_conn(lambda conn: auth_db.get_catalog_scan_lot(
            conn, scan_id, user_id, lot_id))
        if existing is None:
            raise HTTPException(404, "lot not found")
        producer_raw = (
            body.producer_raw if body.producer_raw is not None
            else existing["producer_raw"])
        wine_raw = (
            body.wine_raw if body.wine_raw is not None
            else existing["wine_raw"])
        region_raw = (
            body.region_raw if body.region_raw is not None
            else existing["region_raw"])
        suggestions = db.with_conn(lambda conn: wine_match.suggest_wines(
            conn, db.DB_PATH, producer_raw or "", wine_raw or "", region_raw,
            vintage=existing["vintage"]))
        candidates_json = json.dumps([
            {"stable_key": s.candidate.stable_key,
             "canonical_name": s.candidate.canonical_name,
             "producer": s.candidate.producer,
             "region": s.candidate.region, "score": s.score}
            for s in suggestions], ensure_ascii=False)
        row = auth_db.with_conn(lambda conn: auth_db.update_catalog_scan_lot(
            conn, scan_id=scan_id, user_id=user_id, lot_id=lot_id,
            status="needs_review", stable_key=None,
            candidates_json=candidates_json, producer_raw=body.producer_raw,
            wine_raw=body.wine_raw, region_raw=body.region_raw))
    if row is None:
        raise HTTPException(404, "lot not found")
    return _lot_response_from_row(row)

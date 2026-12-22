"""DB access layer for the price API -- read-only SQLite connections.

Split out of main.py (Phase 1 "Fundament" REST/OpenAPI rework) so routes.py
can stay focused on endpoint shape; DB_PATH stays the single source of truth
here, read fresh per-connection, which is what lets tests monkeypatch
``db.DB_PATH`` directly (see test_main.py's setUp()).

Everything below except ``_conn`` is this module's real public API --
routes.py calls ``query``/``with_conn``/``PRICEABLE``/``default_vintage``
directly, so none of them are underscore-prefixed (review finding: an
earlier version of this split kept the old main.py's private-by-convention
names even though routes.py was always meant to call them -- a naming
convention that doesn't match what's actually public invites a future
db.py refactor to break routes.py by accident). ``_conn`` stays private:
only ``with_conn`` calls it.
"""
import datetime
import logging
import os
import sqlite3
import threading

from fastapi import HTTPException

DB_PATH = os.environ.get(
    "DB_PATH", "/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite")

# Literal, not imported -- same reasoning as the "next"/"12m" horizon
# literals in routes.py: the API has no dependency on the heavier forecast
# package. MUST match data/forecast/build_price_forecasts.py's
# MODEL_VERSION. Several model_versions can coexist in price_forecasts
# across a backtest/recalibration transition, so the endpoint must pin
# itself to the one it's meant to serve, not whichever row it reads last.
FORECAST_MODEL_VERSION = "local_level-conformal-v1"

# A lot only contributes a comparable per-bottle price when it's a single
# wine (not a MIXED/UNKNOWN lot_kind -- see data/wine_resolution/
# mixed_lots.py), has a resolved vintage (vintage_status STRUCTURED/
# EXTRACTED, not NV/AMBIGUOUS/CONFLICT/...), and has both a date and a
# price_per_bottle_eur (already FX- and bottle-size-normalized by
# data/build_db.py's _fill_price_per_bottle). Shared by every endpoint
# that counts or charts price observations, so "lot_count" and the chart
# always mean the same thing. Always used against ``lots`` aliased ``l``.
#
# Review fix: price_per_bottle_eur IS NOT NULL also admits idealwine's own
# COTE valuations (price_kind='COTE', data/build_db.py's
# _flag_cote_prices, D11) -- an estimate, not a competitive sale -- which
# would otherwise inflate lot_count, skew the default-vintage pick, and
# plot as if it were a real auction result. Excluded the same way
# data/build_db.py's own forecast_input view already excludes it.
#
# Review fix: price_per_bottle_eur IS NOT NULL does NOT imply a confirmed
# sale -- neither _apply_premium_policy nor _fill_price_per_bottle
# (data/build_db.py) check ``sold`` before deriving realised_price/
# price_per_bottle_eur from a recorded hammer_price, so a lot whose
# reserve was never met but still carries a hammer/highest-bid figure
# would otherwise plot as a completed sale. forecast_input's own ``sold
# = 1`` clause (D14) is the precedent; its own comment there notes ``sold
# IS NULL`` must be checked explicitly (NULL IS NOT 0 in SQL), which
# ``sold = 1`` already does correctly (excludes NULL too).
#
# Review fix: price_per_bottle_eur already normalizes currency and divides
# by bottle_size_dl/7.5, but that conversion does not remove the real
# price premium a large format (magnum, etc.) commands over a standard
# bottle -- mixing sizes into one series is a second "different product,
# not a unit-conversion issue" case, same reasoning as vintage (see
# data/build_db.py's own D15, which scopes a comparable forecast series by
# (wine_ref_id, vintage, size_class=bottle_size_dl), never by vintage
# alone). Restricted to the standard 750ml bottle rather than adding a
# second (format) picker next to the vintage one -- MVP scope; a wine
# whose history is magnum-only will show no chart rather than a
# size-mixed one.
PRICEABLE = (
    "l.lot_kind = 'SINGLE'"
    " AND l.vintage_status IN ('STRUCTURED', 'EXTRACTED')"
    " AND l.sold = 1"
    " AND l.price_per_bottle_eur IS NOT NULL"
    " AND l.price_kind IS NULL"
    " AND l.bottle_size_dl = 7.5"
    " AND l.lot_date IS NOT NULL"
)


def escape_like(value):
    """Escape SQL LIKE metacharacters so literal ``%``/``_`` in user input
    can't be (mis)read as wildcards."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _conn():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    # No longer registers a "ulower" UDF here (removed 2026-12-23,
    # backlog Ticket 6): SQLite's LIKE is case-insensitive only for
    # ASCII letters by default, so routes.py's /search used to register
    # a Unicode-aware lower() (Python's str.lower()) and call it once
    # per row -- a Python callback invoked ~370k times per request
    # (once per row in `wines`, twice per row counting both the name
    # and producer columns) that made concurrent callers contend badly
    # enough for the GIL to stall the whole process, not just /search
    # (confirmed via a real concurrent-load repro). /search now matches
    # against build_db.py's precomputed canonical_name_ci/producer_ci
    # columns instead -- plain SQL, no UDF, nothing left to register.
    conn.row_factory = sqlite3.Row
    return conn


def with_conn(fn):
    """Open one read-only connection, run ``fn(conn)``, always close it.

    Any DB-level failure (unreachable file, locked DB) becomes a clean 503
    instead of an unhandled 500. Shared by every endpoint so a logically
    single request -- even one that needs two statements, like /prices
    picking a default vintage and then fetching its series -- opens only
    one connection (review finding: two ``query()`` calls in one request
    doubled connection/UDF-registration overhead on that path).
    """
    try:
        conn = _conn()
    except sqlite3.Error:
        logging.exception("failed to open %s", DB_PATH)
        raise HTTPException(503, "database unavailable") from None
    try:
        return fn(conn)
    except sqlite3.Error:
        logging.exception("query failed")
        raise HTTPException(503, "database query failed") from None
    finally:
        conn.close()


def query(sql, params=()):
    return with_conn(lambda conn: conn.execute(sql, params).fetchall())


def default_vintage(conn, wine_id):
    """The vintage with the most priceable observations for ``wine_id``,
    or ``None`` if it has none -- the shared "no vintage given" default
    for both /prices and /forecast, so a future fix to this rule (tie-
    break, lot_kind exclusion, ...) can't apply to one and not the
    other (review finding: this used to be copy-pasted per endpoint)."""
    top = conn.execute(
        f"""
        SELECT l.vintage_final AS vintage, COUNT(*) AS n
        FROM lots l
        WHERE l.wine_ref_id = ? AND {PRICEABLE}
        GROUP BY l.vintage_final ORDER BY n DESC LIMIT 1
        """,
        (wine_id,)).fetchone()
    return None if top is None else top["vintage"]


# Phase 4a "Katalog-Scanner": how far back a historical-price comparison
# looks -- an all-time median would mix fundamentally different market
# conditions (a 2010 hammer price next to a 2026 one) into one "is this
# estimate a bargain" baseline, which /prices' own all-time series is
# fine with (it's a chart, not a single verdict) but this feature isn't.
HISTORICAL_PRICE_WINDOW_YEARS = 5


def get_fx_rate(conn, currency, date):
    """Nearest fx_rates.per_eur for ``currency`` on or before ``date`` --
    same "never a future rate" convention as data/build_db.py's own
    _apply_fx_rates. EUR converts 1:1 and is never in fx_rates at all.
    Returns None if no rate exists at or before ``date`` for a non-EUR
    currency (e.g. too early for that currency's cached series, or an
    unsupported currency) -- the caller must treat that as "can't score
    this lot" (FX_UNAVAILABLE), never silently skip the conversion."""
    if currency == "EUR":
        return 1.0
    row = conn.execute(
        "SELECT per_eur FROM fx_rates WHERE currency = ? AND date <= ?"
        " ORDER BY date DESC LIMIT 1", (currency, date)).fetchone()
    return row["per_eur"] if row is not None else None


def _percentile(sorted_values, pct):
    """Linear-interpolation percentile (the common "R type 7" method) --
    good enough for a UI-facing comparison band, not a statistical
    claim. ``sorted_values`` must already be sorted ascending and
    non-empty."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * pct
    low = int(k)
    high = min(low + 1, len(sorted_values) - 1)
    if low == high:
        return sorted_values[low]
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (k - low)


def historical_price_stats(conn, wine_id, vintage, before_date=None):
    """Median/P25/P75/n_obs/latest_observation_date of
    price_per_bottle_eur for (wine_id, vintage) over the trailing
    HISTORICAL_PRICE_WINDOW_YEARS, restricted to PRICEABLE lots (so this
    always means the same "comparable observation" as /prices and
    /wines/top). ``before_date`` (optional, ISO date) additionally
    excludes anything on or after that date -- used ONLY by the catalog
    scanner's calibration check (see docs/price-prediction-plan.md-style
    backtest convention): exporting a real past auction as a test
    catalog and comparing against ITS OWN results would otherwise let
    that auction leak into its own comparison baseline, making the
    "is this a bargain" check circular. In production this stays None --
    "today" is implicitly the upper bound via the trailing window
    itself. The trailing window is anchored to ``before_date`` when
    given, not to today -- confirmed real bug: anchoring to today
    while a 2023 auction's own results were excluded via
    ``before_date`` shrank a nominal 5-year window down to under 2
    years of real coverage (today minus 5 years already lands near
    2021, leaving only 2021-2023 visible instead of 2018-2023),
    understating how much history is actually usable for a
    calibration backtest. Returns n_obs=0 and every other field None
    if there's nothing to compare against (the caller must treat that
    as INSUFFICIENT_DATA, not divide by a None median)."""
    window_end = (
        datetime.date.fromisoformat(before_date) if before_date
        else datetime.date.today())
    window_start = (
        window_end
        - datetime.timedelta(days=365 * HISTORICAL_PRICE_WINDOW_YEARS)
    ).isoformat()
    params = [wine_id, vintage, window_start]
    extra_clause = ""
    if before_date is not None:
        extra_clause = " AND l.lot_date < ?"
        params.append(before_date)
    rows = conn.execute(
        f"""
        SELECT l.price_per_bottle_eur AS price, l.lot_date
        FROM lots l
        WHERE l.wine_ref_id = ? AND l.vintage_final = ? AND {PRICEABLE}
              AND l.lot_date >= ?{extra_clause}
        ORDER BY l.lot_date
        """,
        tuple(params)).fetchall()
    if not rows:
        return {
            "median_eur": None, "p25_eur": None, "p75_eur": None,
            "n_obs": 0, "latest_observation_date": None,
        }
    prices = sorted(r["price"] for r in rows)
    return {
        "median_eur": _percentile(prices, 0.5),
        "p25_eur": _percentile(prices, 0.25),
        "p75_eur": _percentile(prices, 0.75),
        "n_obs": len(prices),
        "latest_observation_date": rows[-1]["lot_date"],
    }


# GET /v1/stats' plausibility clamp on lot_date, shared by the precompute
# build step (data/build_stats.py, which MUST mirror this literal -- same
# decoupling convention as FORECAST_MODEL_VERSION above, data/ never
# imports api/) and this module's own live-fallback path below. No row
# actually violates this on the real DB (verified against the local copy,
# 2026-12-22: zero PRICEABLE rows outside 1998-01-31..2026-12-10) -- this
# is a defensive backstop against a future mis-parsed date (an
# accidental "0001-01-01" sentinel, or an impossible future typo), not a
# fix for an observed problem.
STATS_MIN_DATE = "1900-01-01"

# Measured on the real local DB (~1.48M PRICEABLE rows, EXPLAIN QUERY
# PLAN: index on lot_kind only, not a covering index for the rest of
# PRICEABLE's predicates): COUNT(*) and MIN/MAX(lot_date) each took
# 2-3.5s warm, 20-27s cold (a concurrent DB rebuild was writing to the
# same disk at the time, worst case but not implausible on a monthly-
# rebuild schedule). /v1/stats is meant to back a pre-login hero page
# every visitor hits, on a 2-vCPU server -- too slow to compute per
# request. The real path is data/build_stats.py's precompute into
# stats_summary (same pattern as price_forecasts); this in-process cache
# below is only a fallback for a DB that hasn't had that step run against
# it yet (e.g. right after this feature ships, before the next monthly
# rebuild).
_stats_cache_lock = threading.Lock()
_stats_cache = {"identity": None, "value": None}


def _db_identity():
    """(path, mtime, size) for the current ``DB_PATH`` -- cheap proxy for
    "is this the same DB file as last time", so the live-fallback cache
    below self-invalidates across a rebuild (new file, different mtime/
    size) without needing a TTL. ``None`` if the file can't be stat'd
    (never cache in that case -- next call just tries again)."""
    try:
        st = os.stat(DB_PATH)
    except OSError:
        return None
    return (DB_PATH, st.st_mtime_ns, st.st_size)


def _compute_stats_live(conn):
    wine_count = conn.execute("SELECT COUNT(*) FROM wines").fetchone()[0]
    today = datetime.date.today().isoformat()
    price_record_count, earliest, latest = conn.execute(
        f"""
        SELECT COUNT(*), MIN(l.lot_date), MAX(l.lot_date)
        FROM lots l
        WHERE {PRICEABLE} AND l.lot_date >= ? AND l.lot_date <= ?
        """,
        (STATS_MIN_DATE, today)).fetchone()
    return {
        "wine_count": wine_count,
        "price_record_count": price_record_count,
        "earliest_price_date": earliest,
        "latest_price_date": latest,
    }


def get_stats(conn):
    """GET /v1/stats' data: prefers the precomputed ``stats_summary``
    singleton row (data/build_stats.py); falls back to computing it live
    -- cached per DB file identity, see ``_db_identity`` -- if that table
    doesn't exist yet on this deployment's DB. Unlike /wines/{id}/forecast's
    UNAVAILABLE flag, there's no "unavailable" shape in this endpoint's
    fixed response contract, so a missing table degrades to the slow path
    instead of an error -- correct, cacheable numbers either way, just not
    always instant."""
    try:
        row = conn.execute(
            "SELECT wine_count, price_record_count, earliest_price_date,"
            " latest_price_date FROM stats_summary WHERE id = 1").fetchone()
        if row is not None:
            return dict(row)
    except sqlite3.OperationalError as e:
        if "no such table: stats_summary" not in str(e):
            raise
    identity = _db_identity()
    with _stats_cache_lock:
        if identity is not None and _stats_cache["identity"] == identity:
            return _stats_cache["value"]
        value = _compute_stats_live(conn)
        _stats_cache["identity"] = identity
        _stats_cache["value"] = value
        return value

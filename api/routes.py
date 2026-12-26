"""The price API's 5 endpoints, mounted under /v1 (see main.py).

Split out of main.py (Phase 1 "Fundament" REST/OpenAPI rework) -- db.py owns
connections/queries, schemas.py owns response shapes, this module just wires
the two together per endpoint. Docstrings carried over verbatim from the
pre-split main.py.
"""
import asyncio
import datetime
import statistics
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

import auth_db
import db
import honeypot
import ratelimit
import tarpit
import turnstile
from auth import client_ip, get_current_user_optional
from schemas import (
    AggregatedPricePoint,
    CountryAnalyticsEntry,
    CountryAnalyticsResponse,
    ForecastQuantiles,
    ForecastResponse,
    PriceObservation,
    PricesResponse,
    SearchResponse,
    StatsResponse,
    TopWineAnalyticsResponse,
    TopWinesResponse,
    VintageEntry,
    VintagesResponse,
    WineAnalyticsEntry,
    WineSummary,
)

router = APIRouter(prefix="/v1")


def _is_admin(current_user) -> bool:
    return bool(current_user and current_user["role"] == "admin")


def apply_rate_limit(group: ratelimit.RateLimitGroup):
    """FastAPI dependency FACTORY (Stufe 3.1/3.2, ratelimit.py) -- returns
    a dependency bound to one `group` (SEARCH/PRICES), so /search and
    /prices each get their own independent token bucket instead of
    sharing one. Admin is exempt, same reasoning as apply_tarpit's own
    exemption below.

    Deliberately `async def` with no actual `await` inside, not a sync
    `def` dependency: FastAPI would otherwise dispatch even this trivial
    lock+dict check through Starlette's threadpool, like every sync
    route handler -- a flood of requests this is meant to reject
    outright shouldn't cost a worker thread each to refuse.

    Declared BEFORE `_tarpit=Depends(apply_tarpit)` in every route that
    uses both (not merely alongside it): FastAPI resolves a route's own
    (non-nested) dependencies in declaration order and stops at the
    first one that raises, so a request this rejects never also pays
    apply_tarpit's `asyncio.sleep` -- rejecting fast is the whole point
    of a HARD cutoff existing beside tarpit.py's soft one. This DOES
    fire before tarpit's own delay for a true concurrent burst (its
    burst capacity is deliberately far below tarpit's 60-request burst
    allowance -- see ratelimit.py's module docstring for why that's
    intentional, not an inversion of "soft before hard"); it only stays
    out of a caller's way below that, at tarpit's own sustained free
    rate.

    Also checks honeypot.is_blocked (Backlog Ticket 2 "Honeypots",
    2026-12-24) BEFORE the ratelimit.allow bucket check, for the same
    reason it's declared before apply_tarpit: a device that tripped
    the bait gets a flat 403 immediately, never even spending from its
    own rate-limit budget on the way there. This is also, today, the
    ONLY place the honeypot block is actually enforced (together with
    apply_tarpit below) -- a flagged device can still reach any route
    that declares neither dependency (e.g. /stats, /wines/top,
    /analytics/*, /wines/{id}/vintages, /wines/{id}/forecast all have
    neither today). See honeypot.py's own module docstring for why
    that's a deliberate, bounded scope decision for this slice, not an
    oversight.

    apply_tarpit below ALSO checks honeypot.is_blocked independently
    (review finding, 2026-12-24): relying on THIS dependency's own
    check alone, by declaration order, would make apply_tarpit's
    enforcement depend on an ordering fact apply_tarpit itself doesn't
    guarantee. Both run on every /search and /prices request, so a
    non-admin, non-blocked request pays this lookup twice -- accepted
    deliberately (a dict lookup under a lock, not worth caching across
    dependencies for this), not an oversight."""
    async def _dependency(request: Request,
                           current_user=Depends(get_current_user_optional)
                           ) -> None:
        if _is_admin(current_user):
            return
        ip = client_ip(request)
        if honeypot.is_blocked(ip):
            raise HTTPException(403, "forbidden")
        user_id = current_user.get("id") if current_user else None
        if not ratelimit.allow(group, ip, user_id):
            retry_after = max(1, round(1.0 / group.refill_per_second))
            raise HTTPException(
                429, "rate limit exceeded -- please slow down",
                headers={"Retry-After": str(retry_after)})
    return _dependency


async def apply_turnstile_gate(request: Request,
                                current_user=Depends(get_current_user_optional)
                                ) -> None:
    """FastAPI dependency: Cloudflare Turnstile session-gate (Backlog
    Ticket 2 "Turnstile", docs/backlog.md's "präzisiert" design note,
    turnstile.py). Declared on `/search` only, AFTER `apply_rate_limit`
    (same declaration-order reasoning as that function's own docstring
    on `apply_tarpit`) and BEFORE `apply_tarpit` -- an anonymous caller
    whose session-gate budget is exhausted gets the 428 immediately,
    without also paying the tarpit's own delay on the way there.

    Exempts every LOGGED-IN caller, not just admin (unlike
    apply_rate_limit/apply_tarpit's own `_is_admin`-only exemption):
    the backlog text's own trigger condition is "Requests OHNE Login"
    -- a real account is already a stronger identity than the
    IP-derived device key this gate keys on, so there is nothing for
    it to escalate against once a caller has one.

    Known, accepted gap (review consideration, 2026-12-26): SearchPanel.
    jsx is not the only frontend caller of this endpoint --
    AdminCatalogScanDetail.jsx also calls `searchWines` and has no
    Turnstile-widget handling of its own for a 428. In practice this is
    a non-issue: that page is only reachable from an already
    admin-authenticated session, and an authenticated caller is exempt
    above regardless. It would only matter if that session expired
    mid-use, which is an existing, unrelated rough edge this feature
    doesn't newly create."""
    if current_user:
        return
    ip = client_ip(request)
    if not turnstile.check_and_record(ip):
        raise HTTPException(428, {
            "code": "turnstile_required",
            "site_key": turnstile.SITE_KEY,
        })


async def apply_tarpit(request: Request,
                        current_user=Depends(get_current_user_optional)) -> None:
    """FastAPI dependency: slow down a non-admin caller once their
    request count (shared across /search and /prices, see tarpit.py)
    crosses the free threshold -- never blocks, see tarpit.py's own
    docstring. Admin is exempt: the site owner's own testing/bulk use
    shouldn't trip this.

    Deliberately an async dependency awaiting asyncio.sleep, NOT a
    time.sleep() call inside the (sync def) route body: both /search
    and /prices are sync handlers, which FastAPI runs in Starlette's
    threadpool (a fixed-size pool, default capacity 40) -- a
    synchronous time.sleep() there holds one of those threads for up
    to _MAX_DELAY_SECONDS. Enough concurrent over-threshold requests
    from ONE client would exhaust that pool and stall every other sync
    route (login, admin, ...) too, which is a self-inflicted DoS this
    throttle exists to prevent, not cause (found in review before this
    shipped, confirmed via a parallel-load repro, not assumed). An
    `async def` dependency's `await asyncio.sleep` suspends only the
    one coroutine handling this request, on the event loop -- it holds
    no worker thread at all, so concurrent callers (this one's own
    parallel requests included) are unaffected.

    Also checks honeypot.is_blocked (review finding, 2026-12-24): every
    route that uses this dependency today also declares apply_rate_limit
    first (see that function's own docstring), so this was already
    covered in practice -- but that coverage depended on declaration
    order at each call site, not on anything this function itself
    guarantees. Checking it here too means a future route that adds
    apply_tarpit without apply_rate_limit still gets the documented
    "flat 403 immediately" behavior instead of silently skipping it."""
    if _is_admin(current_user):
        return
    ip = client_ip(request)
    if honeypot.is_blocked(ip):
        raise HTTPException(403, "forbidden")
    delay = tarpit.delay_for(ip)
    if delay:
        await asyncio.sleep(delay)
        try:
            # Monitoring (Stufe 5/Backlog-Ticket 4): record who got
            # throttled, where, how long -- best-effort, same
            # try/except convention as search()'s own record_search
            # call below. auth_db.with_conn is a blocking sqlite3 call
            # -- unlike search()/prices() (sync routes already running
            # in Starlette's threadpool), THIS function runs directly
            # on the event loop (see this function's own docstring), so
            # a bare call here would block every other coroutine the
            # same way a bare time.sleep() would have -- asyncio.
            # to_thread offloads it, same fix as main.py's lifespan
            # prune_old_logs call.
            await asyncio.to_thread(
                auth_db.with_conn,
                lambda conn: auth_db.record_tarpit_hit(
                    conn, ip, request.url.path, delay))
        except Exception:  # pylint: disable=broad-except
            pass


def _empty_forecast():
    return ForecastQuantiles(
        median=None, q025=None, q10=None, q25=None,
        q75=None, q90=None, q975=None,
        flags="INSUFFICIENT_DATA", n_obs=0, last_obs_date=None,
    )


# Distinct from _empty_forecast()'s INSUFFICIENT_DATA: that flag means
# "the Stufe-3 decision rule looked at this wine's data and decided it
# isn't enough" -- a real, data-driven answer. UNAVAILABLE means the
# `price_forecasts` table itself doesn't exist on this deployment's DB
# yet (Stufe 5's build_price_forecasts.py hasn't been run against it --
# e.g. a DB copied straight from the Samsung-disk canonical source,
# bypassing the CI artifact that runs that step). Telling the two apart
# lets the UI say "forecasts aren't live here yet" instead of the
# misleading "this wine doesn't have enough data".
def _unavailable_forecast():
    return ForecastQuantiles(
        median=None, q025=None, q10=None, q25=None,
        q75=None, q90=None, q975=None,
        flags="UNAVAILABLE", n_obs=0, last_obs_date=None,
    )


@router.get("/search", response_model=SearchResponse)
def search(request: Request, q: str = Query(..., min_length=2, max_length=200),
           n: int = Query(20, ge=1, le=100),
           _ratelimit=Depends(apply_rate_limit(ratelimit.SEARCH)),
           _turnstile=Depends(apply_turnstile_gate),
           _tarpit=Depends(apply_tarpit)):
    """Return up to ``n`` wines matching ``q`` in name or producer.

    Ordering: prefix match on name first, then substring, then lot count
    desc. ``lot_count`` here is a raw row count (fast: a plain index
    lookup per matched wine), unlike /wines/top's priceable-only count --
    this endpoint runs on every keystroke, so it can't afford a filter
    that requires fetching every candidate lot row (see the perf note on
    ``PRICEABLE``'s other uses). It's a relevance/tie-break signal here,
    not a promise about what the chart will show.

    The wine-matching filter runs in a CTE, evaluated once per ``wines``
    row, before the join to ``lots`` -- letting the planner evaluate it
    inline on the joined result instead would run it once per *joined*
    row, i.e. once per lot of every matched wine (confirmed: ~40x
    slower for a wine with many lots) instead of once per wine.

    Matches against ``canonical_name_ci``/``producer_ci`` (precomputed
    Unicode-lowercased copies of ``canonical_name``/``producer``, see
    build_db.py's own comment on those columns), not a SQLite UDF
    (``ulower()``, removed 2026-12-23, backlog Ticket 6): a Python
    callback invoked by SQLite once per row -- across all ~370k rows in
    ``wines``, twice per row (name + producer) -- holds/releases the
    GIL that many times per request; concurrent callers (even without
    any tarpit throttling involved) contend for it badly enough to
    stall the whole process, not just this endpoint (confirmed via a
    real concurrent-load repro: ~20 simultaneous callers stalled
    ``/v1/stats`` too, for 15+ seconds). Precomputing the lowercase
    form at build time makes this a plain-SQL ``LIKE``, no callback.

    Phase 3c (docs/data-api-security-plan.md Stufe 5): best-effort logs
    this query to auth_db's search_log (masked IP, truncated query,
    user_id always NULL today -- this endpoint has no auth dependency
    of its own, see ``apply_tarpit``'s below for the one that exempts
    an admin from the Stufe-3.5 tarpit) -- logging failure must never
    break a search, same convention as api/auth.py's touch_last_seen
    call.

    Stufe 3.1/3.2 (2026-12-23, Backlog Ticket 2): ``apply_rate_limit``
    runs BEFORE the tarpit below, own token bucket (``ratelimit.SEARCH``)
    tighter than /prices' -- this is the name->id oracle a scraper would
    actually enumerate through. Turnstile session-gate (2026-12-26,
    Backlog Ticket 2, turnstile.py): ``apply_turnstile_gate`` runs next
    -- an escalation ABOVE 3.1/3.2, not a replacement (see that
    dependency's own docstring) -- /search only, /prices has no
    equivalent. Stufe 3.5 "Teergrube" (2026-12-22): ``apply_tarpit`` is
    a FastAPI dependency, resolved before this body runs (see its own
    docstring for why it isn't a plain call made from inside the body)
    -- it slows down a non-admin caller, shared with /prices below.
    """
    escaped = db.escape_like(q.lower())
    like, prefix = f"%{escaped}%", f"{escaped}%"
    rows = db.query(
        """
        WITH matched AS (
            SELECT id, stable_key, canonical_name, producer, region,
                   canonical_name_ci
            FROM wines
            WHERE canonical_name_ci LIKE ? ESCAPE '\\'
               OR producer_ci LIKE ? ESCAPE '\\'
        )
        SELECT m.id, m.stable_key, m.canonical_name, m.producer, m.region,
               COUNT(l.id) AS lot_count
        FROM matched m
        LEFT JOIN lots l ON l.wine_ref_id = m.id
        GROUP BY m.id
        ORDER BY
          CASE WHEN m.canonical_name_ci LIKE ? ESCAPE '\\' THEN 0
               WHEN m.canonical_name_ci LIKE ? ESCAPE '\\' THEN 1
               ELSE 2 END,
          lot_count DESC
        LIMIT ?
        """,
        (like, like, prefix, like, n))
    results = [
        WineSummary(wine_id=r["id"], stable_key=r["stable_key"],
                    canonical_name=r["canonical_name"],
                    producer=r["producer"], region=r["region"],
                    lot_count=r["lot_count"]) for r in rows]
    try:
        ip = client_ip(request)
        # Short busy_timeout: this is a public, unauthenticated path --
        # a contended admin action holding the auth DB's write lock
        # must never stall search itself, see with_conn's own
        # busy_timeout_ms docstring. 200ms is here to let an
        # UNCONTENDED write still succeed normally, not to simulate an
        # always-immediate failure.
        auth_db.with_conn(
            lambda conn: auth_db.record_search(conn, None, q, len(results), ip),
            busy_timeout_ms=200)
    except Exception:  # pylint: disable=broad-except
        pass
    return SearchResponse(results=results)


@router.get("/stats", response_model=StatsResponse)
def stats():
    """Headline numbers for a pre-login hero-page teaser: total wines,
    total priceable price records (same ``PRICEABLE`` definition as
    every other endpoint -- a lot without a usable price isn't a "price
    record"), and the earliest/latest date among them. See db.get_stats
    for the precomputed-vs-live-fallback split and its caching."""
    data = db.with_conn(db.get_stats)
    return StatsResponse(**data)


_ANALYTICS_COLUMNS = {
    "performance": ("performance_cagr", "eligible_performance"),
    "volatility": ("volatility_log_return_stdev", "eligible_volatility"),
}


@router.get("/analytics/wines/top", response_model=TopWineAnalyticsResponse)
def analytics_wines_top(
        metric: Literal["performance", "volatility"] = Query("performance"),
        limit: int = Query(20, ge=1, le=100)):
    """Top ``limit`` (wine, vintage) series ranked by historical
    performance (CAGR-style, first valid period -> peak) or by
    volatility (std-dev of year-over-year log-returns of yearly median
    prices) -- see docs/analytics-methodology.md for the full
    methodology and eligibility thresholds. Both metrics rank
    descending (highest performance / most volatile first).

    Only series flagged eligible for the requested metric (data/
    analytics/build_analytics.py's own ``eligible_performance``/
    ``eligible_volatility``) are ever returned -- same "no point value
    without a real decision" convention as the forecast endpoint.

    If ``wine_analytics`` doesn't exist yet on this deployment's DB
    (the precompute step never ran against it), ``available=False``
    with an empty ``results`` -- a missing table is deployment state,
    not "zero wines happen to qualify."
    """
    value_column, eligible_column = _ANALYTICS_COLUMNS[metric]

    def run(conn):
        try:
            return conn.execute(
                f"""
                SELECT w.id, w.stable_key, w.canonical_name, w.producer,
                       w.region, wa.vintage, wa.n_periods, wa.n_lots,
                       wa.first_period, wa.last_period, wa.peak_period,
                       wa.first_median_eur, wa.max_median_eur,
                       wa.performance_cagr, wa.n_returns,
                       wa.volatility_log_return_stdev
                FROM wine_analytics wa
                JOIN wines w ON w.id = wa.wine_ref_id
                WHERE wa.{eligible_column} = 1
                ORDER BY wa.{value_column} DESC
                LIMIT ?
                """,
                (limit,)).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table: wine_analytics" not in str(e):
                raise
            return None

    rows = db.with_conn(run)
    if rows is None:
        return TopWineAnalyticsResponse(metric=metric, available=False, results=[])
    return TopWineAnalyticsResponse(metric=metric, available=True, results=[
        WineAnalyticsEntry(
            wine_id=r["id"], stable_key=r["stable_key"],
            canonical_name=r["canonical_name"], producer=r["producer"],
            region=r["region"], vintage=r["vintage"],
            n_periods=r["n_periods"], n_lots=r["n_lots"],
            first_period=r["first_period"], last_period=r["last_period"],
            peak_period=r["peak_period"],
            first_median_eur=r["first_median_eur"],
            max_median_eur=r["max_median_eur"],
            performance_cagr=r["performance_cagr"],
            n_returns=r["n_returns"],
            volatility_log_return_stdev=r["volatility_log_return_stdev"],
        ) for r in rows])


@router.get("/analytics/countries", response_model=CountryAnalyticsResponse)
def analytics_countries():
    """Country-level rollup: priceable lot count (``wine_record_count``)
    and median historical performance across eligible series, per
    country -- see docs/analytics-methodology.md's "Länder-Rollup"
    section, including its documented ~70% origin-resolution coverage
    gap (this only covers lots with a resolved ``origin_id``).
    ``available=False`` (empty ``results``) if ``country_analytics``
    hasn't been built yet on this deployment's DB."""
    def run(conn):
        try:
            return conn.execute(
                "SELECT country_code, country_name, wine_record_count,"
                " eligible_series_count, median_performance_cagr"
                " FROM country_analytics"
                " ORDER BY wine_record_count DESC").fetchall()
        except sqlite3.OperationalError as e:
            if "no such table: country_analytics" not in str(e):
                raise
            return None

    rows = db.with_conn(run)
    if rows is None:
        return CountryAnalyticsResponse(available=False, results=[])
    return CountryAnalyticsResponse(available=True, results=[
        CountryAnalyticsEntry(
            country_code=r["country_code"],
            country_name=r["country_name"],
            wine_record_count=r["wine_record_count"],
            eligible_series_count=r["eligible_series_count"],
            median_performance_cagr=r["median_performance_cagr"],
        ) for r in rows])


@router.get("/wines/top", response_model=TopWinesResponse)
def top_wines(n: int = Query(10, ge=1, le=50)):
    """Return the ``n`` wines with the most priceable observations.

    This is a coverage ranking, not a price ranking: it answers "which
    wines do we have the richest, chartable auction history for," useful
    as a starting point when a reader doesn't already know what to
    search for. Uses the same ``PRICEABLE`` definition as /search and
    the price chart, so this count always matches what the chart plots.
    """
    rows = db.query(
        f"""
        SELECT w.id, w.stable_key, w.canonical_name, w.producer, w.region,
               lc.lot_count
        FROM wines w
        JOIN (
            SELECT l.wine_ref_id, COUNT(*) AS lot_count
            FROM lots l WHERE {db.PRICEABLE}
            GROUP BY l.wine_ref_id
        ) lc ON lc.wine_ref_id = w.id
        ORDER BY lc.lot_count DESC
        LIMIT ?
        """,
        (n,))
    return TopWinesResponse(results=[
        WineSummary(wine_id=r["id"], stable_key=r["stable_key"],
                    canonical_name=r["canonical_name"],
                    producer=r["producer"], region=r["region"],
                    lot_count=r["lot_count"]) for r in rows])


@router.get("/wines/{wine_id}/vintages", response_model=VintagesResponse)
def vintages(wine_id: int):
    """List vintages with priceable observations for a wine, by count desc.

    Lets the UI offer a vintage picker instead of /wines/{id}/prices
    silently mixing every vintage's prices into one undifferentiated
    series.
    """
    rows = db.query(
        f"""
        SELECT l.vintage_final AS vintage, COUNT(*) AS lot_count
        FROM lots l
        WHERE l.wine_ref_id = ? AND {db.PRICEABLE}
        GROUP BY l.vintage_final
        ORDER BY lot_count DESC
        """,
        (wine_id,))
    return VintagesResponse(wine_id=wine_id, vintages=[
        VintageEntry(vintage=r["vintage"], lot_count=r["lot_count"])
        for r in rows])


@router.get("/wines/{wine_id}/forecast", response_model=ForecastResponse)
def forecast(wine_id: int, vintage: int | None = Query(None)):
    """Return Stufe-4-kalibrierte local_level-Prognosebaender fuer ein
    (wine_id, vintage), Flasche 0,75l, ueber beide Horizonte ("next"/
    "12m" -- literal strings, not imported from the ``forecast``
    package: the API intentionally has no dependency on that package's
    heavier requirements (pandas/statsmodels/...), only on the plain
    ``price_forecasts`` table it writes -- see data/forecast/
    build_price_forecasts.py's own module docstring for that contract
    and MUST match its ``HORIZON_NEXT``/``HORIZON_12M`` constants).
    Pinned to ``FORECAST_MODEL_VERSION`` (module-level, same literal-
    constant convention) so a backtest/recalibration run that leaves
    an older model_version's rows behind can't get served instead.

    Values are EUR-per-0.75l, house-neutral estimates (no specific
    future auction house's premium baked in, see build_price_forecasts
    .py's own docstring on why) -- present them as an estimate, not a
    specific house's expected hammer price.

    Same default-vintage pick as /prices (most observations). A
    horizon with no row (table not yet populated for this wine, or the
    Stufe-3 decision rule flagged its density_class INSUFFICIENT_DATA)
    comes back with every quantile ``null`` and
    ``flags: "INSUFFICIENT_DATA"`` -- the plan's own 5.4 wording
    ("Antwort ohne Punktwert bei INSUFFICIENT_DATA"), never a missing
    key the UI would have to special-case.

    If `price_forecasts` itself doesn't exist (Stufe 5 never run against
    this DB), every horizon comes back `flags: "UNAVAILABLE"` instead of
    the generic 503 `db.with_conn()` would otherwise raise for any other
    `sqlite3.Error` -- a missing table is deployment state, not a
    transient query failure a caller should retry.
    """
    def run(conn):
        nonlocal vintage
        if vintage is None:
            vintage = db.default_vintage(conn, wine_id)
            if vintage is None:
                return None
        try:
            return conn.execute(
                """
                SELECT horizon,
                       median_eur AS median, q025_eur AS q025, q10_eur AS q10,
                       q25_eur AS q25, q75_eur AS q75, q90_eur AS q90,
                       q975_eur AS q975,
                       flags, n_obs, last_obs_date
                FROM price_forecasts
                WHERE wine_ref_id = ? AND vintage = ? AND size_class = 7.5
                      AND model_version = ?
                """,
                (wine_id, vintage, db.FORECAST_MODEL_VERSION)).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table: price_forecasts" not in str(e):
                raise
            return "UNAVAILABLE"

    rows = db.with_conn(run)
    if rows == "UNAVAILABLE":
        by_horizon = {h: _unavailable_forecast() for h in ("next", "12m")}
    else:
        by_horizon = {r["horizon"]: ForecastQuantiles(
            median=r["median"], q025=r["q025"], q10=r["q10"],
            q25=r["q25"], q75=r["q75"], q90=r["q90"],
            q975=r["q975"], flags=r["flags"], n_obs=r["n_obs"],
            last_obs_date=r["last_obs_date"],
        ) for r in (rows or [])}
        for horizon in ("next", "12m"):
            by_horizon.setdefault(horizon, _empty_forecast())
    return ForecastResponse(wine_id=wine_id, vintage=vintage, size_class=7.5,
                             forecasts=by_horizon)


def _price_tier(current_user) -> Literal["lot", "week", "quarter"]:
    """Stufe 4.3 of docs/data-api-security-plan.md -- D1's "no raw
    single-lot price data for anyone but admin" made real. Supersedes
    that plan's own earlier "anonymous=monthly/registered=weekly"
    sketch: a named external report (2026-12-22) demonstrated the
    live, pre-fix hole concretely -- 1,573 raw unaggregated points for
    one single (wine, vintage) with zero auth, the full Lafite
    Rothschild series (51,216 lots) harvestable in ~150 queries via
    /search's lot_count -- so anonymous now gets the coarser quarterly
    bucket the report asked for, not the finer monthly one the plan
    had guessed at before anyone had actually measured the exposure.
    "Paid" tier is not implemented (billing is a deferred business
    decision, see AGENTS.md) -- every non-admin registered user gets
    the same weekly tier for now; narrowing this further by plan/role
    is a later, additive change, not a breaking one."""
    if _is_admin(current_user):
        return "lot"
    if current_user:
        return "week"
    return "quarter"


def _quarter_bucket(lot_date: str) -> tuple[str, str]:
    year, month = int(lot_date[:4]), int(lot_date[5:7])
    q = (month - 1) // 3 + 1
    period_start = f"{year:04d}-{(q - 1) * 3 + 1:02d}-01"
    return period_start, f"{year} Q{q}"


def _week_bucket(lot_date: str) -> tuple[str, str]:
    d = datetime.date.fromisoformat(lot_date[:10])
    monday = d - datetime.timedelta(days=d.weekday())
    iso_year, iso_week, _ = d.isocalendar()
    return monday.isoformat(), f"{iso_year}-W{iso_week:02d}"


def _aggregate_prices(rows, granularity: Literal["week", "quarter"]):
    """Collapse raw (lot_date, price, currency) rows into one
    AggregatedPricePoint per period bucket -- median/low/high/n_obs
    only, never an individual row's own date/provider/location (that
    is the entire point of this function existing, see PricesResponse's
    own docstring). Pure/stateless: the caller already fetched the raw
    rows inside its own db.with_conn; no row here is ever serialized
    into a response on its own."""
    bucket_fn = _quarter_bucket if granularity == "quarter" else _week_bucket
    buckets: dict[str, dict] = {}
    for r in rows:
        period_start, period_label = bucket_fn(r["lot_date"])
        b = buckets.setdefault(period_start, {
            "period_label": period_label, "prices": [],
        })
        b["prices"].append(r["price"])
    return [
        AggregatedPricePoint(
            period_start=period_start, period_label=b["period_label"],
            median_price=statistics.median(b["prices"]),
            low=min(b["prices"]), high=max(b["prices"]),
            currency="EUR", n_obs=len(b["prices"]),
        )
        for period_start, b in sorted(buckets.items())
    ]


@router.get("/wines/{wine_id}/prices", response_model=PricesResponse)
def prices(wine_id: int, vintage: int | None = Query(None),
           current_user=Depends(get_current_user_optional),
           _ratelimit=Depends(apply_rate_limit(ratelimit.PRICES)),
           _tarpit=Depends(apply_tarpit)):
    """Return the EUR/per-bottle price series for one (wine, vintage).

    ``price_per_bottle_eur`` already normalizes currency, but a vintage is
    a genuinely different product, not a unit-conversion issue -- mixing
    vintages into one line previously plotted e.g. a 2015 bottle sold in
    HKD right next to a 1982 bottle sold in GBP as if they were one
    comparable series. Defaults to the vintage with the most observations
    when none is given. ``PRICEABLE`` additionally restricts every
    series here to standard 750ml bottles (see its own docstring) -- a
    large-format lot's real price premium survives the currency/divide-
    by-size conversion, so it isn't a comparable point on this line
    either.

    The response's granularity depends on who's asking -- see
    _price_tier/Stufe 4.3. The DB query itself is unchanged (always
    fetches the full raw series on one connection, admin or not): it's
    the response that's tiered, not the data this function reads.

    Stufe 3.1/3.2 (2026-12-23, Backlog Ticket 2): ``apply_rate_limit``
    runs BEFORE the tarpit below, own token bucket (``ratelimit.PRICES``)
    looser than /search' -- this endpoint needs a wine_id already in
    hand. Stufe 3.5 "Teergrube" (2026-12-22): ``apply_tarpit`` is a
    FastAPI dependency, resolved before this body runs (see its own
    docstring), shared with /search above -- this is the endpoint the
    2026-12-22 external report actually harvested raw points from.
    """
    def run(conn):
        nonlocal vintage
        if vintage is None:
            vintage = db.default_vintage(conn, wine_id)
            if vintage is None:
                return None
        return conn.execute(
            f"""
            SELECT l.lot_date, l.price_per_bottle_eur AS price,
                   p.name AS provider, a.location
            FROM lots l
            JOIN auctions a ON a.id = l.auction_id
            JOIN providers p ON p.id = a.provider_id
            WHERE l.wine_ref_id = ? AND l.vintage_final = ? AND {db.PRICEABLE}
            ORDER BY l.lot_date
            """,
            (wine_id, vintage)).fetchall()

    # Both statements (the default-vintage lookup and the series fetch)
    # run on one connection via with_conn -- using query() twice here
    # would open two separate connections for one logical request.
    rows = db.with_conn(run)
    tier = _price_tier(current_user)
    if rows is None:
        result = PricesResponse(wine_id=wine_id, vintage=None,
                                 granularity=tier)
    elif tier == "lot":
        result = PricesResponse(wine_id=wine_id, vintage=vintage,
                                 granularity="lot", prices=[
            PriceObservation(lot_date=r["lot_date"], price=r["price"],
                              currency="EUR", provider=r["provider"],
                              location=r["location"])
            for r in rows])
    else:
        result = PricesResponse(
            wine_id=wine_id, vintage=vintage, granularity=tier,
            aggregated_prices=_aggregate_prices(rows, tier))
    return result

"""Pydantic response models for the price API (Phase 1 "Fundament").

Named per-endpoint so Swagger UI (/v1/docs) shows the real response shape
instead of "any" -- see routes.py for how each is used.

Phase 2 "Auth-Fundament" adds the /auth/* request/response models at the
bottom of this file -- kept in the same module as the rest rather than a
separate auth_schemas.py, since this file's whole purpose is already "the
Pydantic shapes for api/", not "response-only" specifically.
"""
import re

from pydantic import BaseModel, Field, field_validator


class WineSummary(BaseModel):
    """One row of /search or /wines/top -- both endpoints return the same
    shape (id/name/producer/region/lot_count), just ranked differently.

    ``stable_key`` (Phase 4a): additive field -- wine_id rotates across
    every data/build_db.py rebuild (build_wines.py reassigns it via
    DELETE FROM wines + fresh AUTOINCREMENT on every run), so any client
    that lets a user pick a wine from search results and submit that
    choice later (the catalog-scanner/portfolio review UI's "none of
    these, let me search instead" path) needs this stable value, never
    wine_id, to survive the gap between "user picked it" and "server
    re-verifies it"."""
    wine_id: int
    stable_key: str
    canonical_name: str
    producer: str | None
    region: str | None
    lot_count: int


class SearchResponse(BaseModel):
    results: list[WineSummary]


class TopWinesResponse(BaseModel):
    results: list[WineSummary]


class VintageEntry(BaseModel):
    vintage: int | None
    lot_count: int


class VintagesResponse(BaseModel):
    wine_id: int
    vintages: list[VintageEntry]


class ForecastQuantiles(BaseModel):
    """Matches db._empty_forecast()'s shape exactly, including the
    all-null case: a horizon with no row comes back with every quantile
    null and flags="INSUFFICIENT_DATA", never a missing key."""
    median: float | None
    q025: float | None
    q10: float | None
    q25: float | None
    q75: float | None
    q90: float | None
    q975: float | None
    # NULL when the forecast is a real calibrated band (no flag to
    # raise); "INSUFFICIENT_DATA" when the Stufe-3 decision rule flags
    # this horizon's density class; "UNAVAILABLE" when `price_forecasts`
    # itself doesn't exist on this deployment's DB yet (see routes.py's
    # forecast() docstring) -- confirmed against the real data shape in
    # test_main.py's fixture.
    flags: str | None
    n_obs: int
    last_obs_date: str | None


class ForecastResponse(BaseModel):
    wine_id: int
    vintage: int | None
    size_class: float
    # Keys are the literal horizon strings "next"/"12m" -- not valid
    # Python identifiers, so this is a dict, not a model with named
    # fields (see data/forecast/build_price_forecasts.py's HORIZON_NEXT/
    # HORIZON_12M constants, which this API intentionally doesn't import).
    forecasts: dict[str, ForecastQuantiles]


class PriceObservation(BaseModel):
    """Full-fidelity single-lot point -- admin tier only, see
    PricesResponse.granularity."""
    lot_date: str
    price: float
    currency: str
    provider: str | None
    location: str | None


class AggregatedPricePoint(BaseModel):
    """One coarse-grained period bucket (a calendar quarter for an
    anonymous caller, an ISO week for a registered non-admin one -- see
    routes.py's prices()) -- never an exact lot_date, exact price, or a
    provider/location (data-api-security-plan.md D1/Stufe 4.3). ``low``/
    ``high`` are the bucket's own min/max, not a confidence interval.

    ``period_start`` is an ISO date (the bucket's first day) so the
    existing date-axis/date-formatting UI code needs no new code path;
    ``period_label`` is the human-readable form ("2015 Q2"/"2015-W23")
    the UI should actually display instead of formatting period_start
    as if it were a real sale date."""
    period_start: str
    period_label: str
    median_price: float
    low: float
    high: float
    currency: str
    n_obs: int


class StatsResponse(BaseModel):
    """GET /v1/stats -- a handful of headline numbers for a pre-login
    marketing teaser (hero page chips), not a dashboard. Contract fixed
    with the frontend ahead of time; see api/db.py's get_stats() for how
    these are computed/cached and data/build_stats.py for the precompute
    step that normally fills them."""
    wine_count: int
    price_record_count: int
    earliest_price_date: str | None
    latest_price_date: str | None


class WineAnalyticsEntry(BaseModel):
    """One (wine_ref_id, vintage) row of GET /v1/analytics/wines/top --
    see data/analytics/build_analytics.py and docs/analytics-
    methodology.md for exactly how each field is computed/what makes a
    series eligible. ``peak_period``/``first_median_eur``/
    ``max_median_eur``/``performance_cagr`` are only non-null when the
    series is eligible for *performance*; ``volatility_log_return_stdev``
    only when eligible for *volatility* -- a series can be eligible for
    one and not the other."""
    wine_id: int
    stable_key: str
    canonical_name: str
    producer: str | None
    region: str | None
    vintage: int
    n_periods: int
    n_lots: int
    first_period: int
    last_period: int
    peak_period: int | None
    first_median_eur: float | None
    max_median_eur: float | None
    performance_cagr: float | None
    n_returns: int
    # Deliberately NOT "annualized_volatility" -- it's the raw std-dev of
    # year-over-year log-returns, not a classical annualized figure (see
    # docs/analytics-methodology.md point 5). Named to match the DB
    # column exactly so this honesty survives the API boundary.
    volatility_log_return_stdev: float | None


class TopWineAnalyticsResponse(BaseModel):
    metric: str
    # False only when wine_analytics hasn't been built yet on this
    # deployment's DB (precompute step never ran against it) -- same
    # "missing table is deployment state, not an empty result" distinction
    # as /wines/{id}/forecast's UNAVAILABLE flag.
    available: bool
    results: list[WineAnalyticsEntry]


class CountryAnalyticsEntry(BaseModel):
    """See docs/analytics-methodology.md's "Länder-Rollup" section for the
    join path and the known ~70% origin-resolution coverage gap this is
    honest about: country_analytics only covers lots with a resolved
    origin_id, not the whole priceable dataset."""
    country_code: str
    country_name: str | None
    wine_record_count: int
    eligible_series_count: int
    # Null below MIN_COUNTRY_SERIES eligible series -- eligible_series_
    # count stays visible either way so the UI can explain why.
    median_performance_cagr: float | None


class CountryAnalyticsResponse(BaseModel):
    available: bool
    results: list[CountryAnalyticsEntry]


class PricesResponse(BaseModel):
    """Stufe 4.3's tiering fix: exactly one of ``prices``/
    ``aggregated_prices`` is ever non-empty, selected by
    ``granularity`` (never both -- a client must branch on
    ``granularity``, not on which list happens to be non-empty, since
    an empty result for an unknown wine is legitimately `granularity=
    "lot"`, `prices=[]`). ``"lot"`` (admin only) is the original raw,
    unaggregated per-lot series -- do not extend PriceObservation with
    more raw fields, and do not widen which role gets "lot" without a
    plan-doc update (D1)."""
    wine_id: int
    vintage: int | None
    granularity: str
    prices: list[PriceObservation] = []
    aggregated_prices: list[AggregatedPricePoint] = []


# -- Phase 2 "Auth-Fundament" ------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
# bcrypt hard-rejects (ValueError) any input over 72 bytes -- reject it here
# with a clean 422 instead of letting passlib raise an uncaught 500.
MAX_PASSWORD_BYTES = 72


def _check_password_length(v: str) -> str:
    if len(v) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(v.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
    if "\x00" in v:
        # bcrypt (via passlib) raises passlib.exc.PasswordValueError (a
        # ValueError subclass) on an embedded NUL byte -- reject it here
        # with a clean 422 for the same reason as the length checks
        # above, instead of letting passlib's hash() raise an uncaught
        # 500. The verify-side equivalent (login/update_me's *current*
        # password, which has no schema validator) is covered by
        # auth.py's _verify_password catching ValueError directly.
        raise ValueError("password must not contain a NUL byte")
    return v


class RegisterRequest(BaseModel):
    email: str
    password: str
    # Mandatory clickwrap acceptance (docs/data-api-security-plan.md 6.1.3)
    # -- no account without an explicit, recorded "yes", and no pre-ticked
    # default (the field has no default value here on purpose).
    tos_accepted: bool

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v):
        if not _EMAIL_RE.match(v):
            raise ValueError("not a valid email address")
        return v.lower()

    @field_validator("password")
    @classmethod
    def _valid_password(cls, v):
        return _check_password_length(v)

    @field_validator("tos_accepted")
    @classmethod
    def _must_accept_tos(cls, v):
        if not v:
            raise ValueError("tos_accepted must be true to register")
        return v


class LoginRequest(BaseModel):
    email: str
    password: str


class UpdatePasswordRequest(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _valid_new_password(cls, v):
        return _check_password_length(v)


class UserResponse(BaseModel):
    email: str
    role: str
    created_at: str
    mfa_enabled: bool


class TosResponse(BaseModel):
    version: str
    content: str


# -- Phase 3b "MFA/TOTP" ------------------------------------------------


class MfaRequiredResponse(BaseModel):
    """login()'s alternate response shape when the account has MFA
    enabled: no session cookie is set yet, ``pending_token`` must be
    submitted together with a code to POST /v1/auth/mfa/verify."""
    mfa_required: bool = True
    pending_token: str


class MfaVerifyLoginRequest(BaseModel):
    pending_token: str
    code: str


class MfaEnrollStartRequest(BaseModel):
    current_password: str


class MfaEnrollStartResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaVerifyCodeRequest(BaseModel):
    code: str


class DisableMfaRequest(BaseModel):
    current_password: str
    code: str


class MfaBackupCodesResponse(BaseModel):
    """Backup codes in plaintext -- returned exactly once, right after
    enroll/verify or backup-codes/regenerate succeeds; never retrievable
    again afterwards (only their hashes are stored)."""
    backup_codes: list[str]


# -- Phase 3a "Admin-Fundament" ----------------------------------------------


class AdminUserResponse(BaseModel):
    """email_hash_at_deletion is deliberately NOT included here -- it's a
    DB column for a hypothetical future legal need (see auth_db.py's
    soft_delete_user), not a field the admin UI routinely shows."""
    id: int
    email: str
    role: str
    is_locked: bool
    is_deleted: bool
    created_at: str
    # "eingeloggt" (a non-revoked, non-expired session exists -- can stay
    # true for up to 7 days) vs. "online" (last_seen_at within the last 5
    # minutes) are deliberately separate signals -- see auth_db.list_users.
    has_active_session: bool
    is_online: bool
    last_seen_at: str | None


class UpdateUserLockRequest(BaseModel):
    is_locked: bool


# -- Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log" --------------


class SearchLogEntry(BaseModel):
    id: int
    user_id: int | None
    query: str
    result_count: int
    searched_at: str
    # Never the full client IP here -- see auth_db.mask_ip's own
    # docstring for why search_log masks it and admin_action_log below
    # doesn't.
    ip_masked: str | None


class SearchLogResponse(BaseModel):
    total: int
    results: list[SearchLogEntry]


class TarpitHitEntry(BaseModel):
    """One throttled request (Stufe 3.5 "Teergrube"/Backlog-Ticket 4
    monitoring) -- only ever a caller who actually crossed the free
    threshold, never every request."""
    id: int
    ip_masked: str | None
    endpoint: str
    delay_seconds: float
    hit_at: str


class TarpitHitLogResponse(BaseModel):
    total: int
    results: list[TarpitHitEntry]


class HoneypotHitEntry(BaseModel):
    """One honeypot trap hit (Backlog Ticket 2 "Honeypots") -- unlike
    TarpitHitEntry above, every single hit is already the signal, no
    free threshold crossed first."""
    id: int
    ip_masked: str | None
    path: str
    hit_at: str


class HoneypotHitLogResponse(BaseModel):
    total: int
    results: list[HoneypotHitEntry]


class SubnetActivityEntry(BaseModel):
    """One row of Backlog Ticket 4's search_log+tarpit_hits rollup --
    `subnet` is a /24 (IPv4) or /48 (IPv6) *subnet* (auth_db.mask_ip),
    never a single real address, so one row can represent many
    people behind the same NAT/ISP block. Counts are admitted requests
    only (see auth_db.activity_by_subnet's own docstring) -- a request
    rejected outright by rate-limiting never reaches either table."""
    subnet: str
    search_count: int
    tarpit_hit_count: int
    tarpit_delay_total: float
    last_seen: str


class SubnetActivityResponse(BaseModel):
    window_hours: int
    total_subnets: int
    entries: list[SubnetActivityEntry]


class SessionEntry(BaseModel):
    """One session row plus its recorded session_activity timestamps --
    together these are the real multi-point "who was online when"
    picture (see auth_db.list_user_sessions's own docstring)."""
    id: str
    created_at: str
    expires_at: str
    revoked_at: str | None
    user_agent: str | None
    ip: str | None
    activity: list[str]


class UserSessionsResponse(BaseModel):
    sessions: list[SessionEntry]


class AdminActionLogEntry(BaseModel):
    id: int
    actor_user_id: int
    actor_email: str | None
    action: str
    target_user_id: int | None
    target_email: str | None
    occurred_at: str
    ip: str | None


class AdminActionLogResponse(BaseModel):
    total: int
    results: list[AdminActionLogEntry]


# -- Phase 3d "Admin-Dashboard/Import-Trigger" -------------------------------


class DashboardCounts(BaseModel):
    wines: int
    lots: int
    auctions: int
    providers: int


class BuildInfo(BaseModel):
    """The last DB BUILD (data/build_db.py via .github/workflows/
    process.yml), NOT the last INGEST run (ingest.yml only commits the
    manifest/archive, it never writes to the `builds` table) -- the
    dashboard UI must label this clearly as "last DB build" so it isn't
    mistaken for "last ingest".

    ``started_at``/``completed_at``: verbatim from data/build_db.py's
    own ``datetime.now().isoformat()`` -- naive, LOCAL to whatever
    machine ran the build, no "Z"/offset, not normalized here. The
    frontend must render these as opaque strings, never re-parse and
    reformat them as if they carried a UTC timestamp (unlike every
    other timestamp in this file, which really is UTC -- see
    auth_db._iso)."""
    id: str
    started_at: str
    completed_at: str | None
    status: str


class LastImportTrigger(BaseModel):
    triggered_at: str
    triggered_by_email: str
    # "dispatched" (GitHub accepted it), "ambiguous" (GitHub never
    # answered, or answered with a 5xx that doesn't prove nothing was
    # queued) or null (the outcome UPDATE itself never landed -- a
    # process crash, or a swallowed best-effort bookkeeping failure,
    # possibly after an otherwise-successful dispatch -- both accepted,
    # unresolved edge cases) -- the dashboard must not show every row
    # as if it were a confirmed success; see auth_db.
    # mark_import_trigger_outcome's own docstring.
    outcome: str | None


class DashboardResponse(BaseModel):
    counts: DashboardCounts
    last_build: BuildInfo | None
    # Purely computed from the known, fixed monthly cron (ingest.yml's
    # "0 0 1 * *") -- not a promise that a run will actually fire then
    # (a held-open previous run, concurrency: cancel-in-progress: false,
    # could push it later).
    next_scheduled_run: str
    last_manual_trigger: LastImportTrigger | None


class ActiveVisitorsResponse(BaseModel):
    """Backlog Ticket 7 -- visitor_tracker.py's live, in-process count.
    `window_seconds` is returned (not hardcoded in the UI) so the admin
    tile's own label always matches the actual window, even if
    visitor_tracker.WINDOW_SECONDS is ever retuned."""
    count: int
    window_seconds: int


class ImportTriggerResponse(BaseModel):
    triggered_at: str


# -- Phase 4a "Katalog-Scanner" ----------------------------------------------


class CatalogScanFetchRequest(BaseModel):
    """POST /v1/admin/catalog-scans/fetch -- live pre-sale fetch, Wave 1
    houses only (api.catalog_sources.weinauktion.BASE_URLS)."""
    house: str
    auction_url_or_id: str
    auction_title: str
    auction_date: str
    # A published estimate is conventionally ex-premium -- see
    # api/catalog_scoring.py's own docstring for why this matters for
    # every lot's score, not just a display nicety.
    premium_rate: float = Field(ge=0, le=1)
    label: str | None = None


class CatalogScanCandidate(BaseModel):
    stable_key: str
    canonical_name: str
    producer: str | None
    region: str | None
    score: float


class CatalogScanSummary(BaseModel):
    id: str
    uploaded_at: str
    label: str
    house_name: str
    source: str
    auction_title: str
    auction_date: str
    premium_rate: float
    row_count: int
    skipped_count: int
    matched_count: int
    needs_review_count: int


class CatalogScanListResponse(BaseModel):
    scans: list[CatalogScanSummary]


class CatalogScanLotResponse(BaseModel):
    """One lot, as returned by upload/GET-list/GET-detail alike.

    ``status`` is 'needs_review'/'matched'/'rejected' (the stored DB
    value) OR the API-computed 'unresolved' (a stored stable_key that no
    longer resolves against the live wines table, see
    wine_match.resolve_stable_key) -- 'unresolved' is never written back
    to the DB, only ever shown.

    The scoring fields (undervalued_score/median_eur/.../flags) are
    populated ONLY for a currently-resolved 'matched' row -- see
    api/catalog_scoring.py. For such a row, a non-empty ``flags`` always
    means ``undervalued_score is None`` and vice versa; a row that was
    never scored at all (needs_review/rejected/unresolved) instead
    carries an EMPTY ``flags`` alongside ``undervalued_score is None``
    -- that combination means "not scored", not "scored clean"."""
    id: int
    lot_no: str
    producer_raw: str | None
    wine_raw: str | None
    region_raw: str | None
    vintage: int | None
    quantity: int | None
    estimate_low: float | None
    estimate_high: float | None
    currency: str | None
    bottle_size_raw: str | None
    bottle_size_dl: float | None
    description: str | None
    mixed_lot: bool
    status: str
    stable_key: str | None
    candidates: list[CatalogScanCandidate]
    confirmed_at: str | None
    canonical_name: str | None = None
    matched_producer: str | None = None
    matched_region: str | None = None
    flags: list[str] = []
    undervalued_score: float | None = None
    estimate_high_eur_per_bottle: float | None = None
    median_eur: float | None = None
    p25_eur: float | None = None
    p75_eur: float | None = None
    n_obs: int | None = None
    latest_observation_date: str | None = None


class CatalogScanUploadResponse(BaseModel):
    scan: CatalogScanSummary
    lots: list[CatalogScanLotResponse]


class CatalogScanDetailResponse(BaseModel):
    scan: CatalogScanSummary
    # Confirmed, resolved, and scorable (flags empty) -- sorted by
    # undervalued_score descending. Never includes needs_review/
    # rejected/unresolved/flagged rows -- see api/catalog_scan.py.
    ranked: list[CatalogScanLotResponse]
    # Confirmed and resolved, but flagged (SIZE_MISMATCH/NV_NOT_SCORABLE/
    # FX_UNAVAILABLE/INSUFFICIENT_DATA) -- no score possible.
    unscored: list[CatalogScanLotResponse]
    # needs_review / rejected / unresolved.
    review: list[CatalogScanLotResponse]


class CatalogScanLotPatchRequest(BaseModel):
    """``action='confirm'`` requires ``stable_key`` (re-verified live
    against the current wines table, see wine_match.resolve_stable_key
    -- never trusted at face value, whether it came from this lot's own
    stored candidates or a manual search). ``action='rematch'`` requires
    at least one of producer_raw/wine_raw/region_raw (the admin's
    corrected free text) and runs wine_match.suggest_wines again, always
    landing back on 'needs_review'. ``action='reject'`` needs neither."""
    action: str
    stable_key: str | None = None
    producer_raw: str | None = None
    wine_raw: str | None = None
    region_raw: str | None = None

    @field_validator("action")
    @classmethod
    def _valid_action(cls, v):
        if v not in ("confirm", "reject", "rematch"):
            raise ValueError("action must be confirm/reject/rematch")
        return v

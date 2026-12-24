"""Admin endpoints: user list/lock/unlock/soft-delete (Phase 3a
"Admin-Fundament", docs/data-api-security-plan.md Stufe 2.4) plus
search-log/session-history/audit-log (Phase 3c, Stufe 5) plus the
dashboard/import-trigger (Phase 3d).
"""
import logging
import os
import secrets
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

import auth_db
import db
import visitor_tracker
# _pwd_context: reusing auth.py's own bcrypt CryptContext rather than
# creating a second one -- hashing happens in this API layer, same
# convention as auth.py's own register()/update_me(), never in auth_db.py
# (the data layer).
from auth import _pwd_context, client_ip, require_admin  # pylint: disable=protected-access
from schemas import (
    ActiveVisitorsResponse, AdminActionLogEntry, AdminActionLogResponse,
    AdminUserResponse, BuildInfo, DashboardCounts, DashboardResponse,
    HoneypotHitEntry, HoneypotHitLogResponse,
    ImportTriggerResponse, LastImportTrigger, SearchLogEntry,
    SearchLogResponse, SessionEntry, SubnetActivityEntry,
    SubnetActivityResponse, TarpitHitEntry, TarpitHitLogResponse,
    UpdateUserLockRequest, UserSessionsResponse,
)

# Phase 3d: fine-grained PAT scoped to just this one repo, `Actions:
# write` only (see docs/data-api-security-plan.md's STRIDE row for this
# endpoint) -- deliberately not named GITHUB_TOKEN, which would collide
# conceptually with both the `gh` CLI's own env var convention and
# process.yml's built-in, differently-scoped `secrets.GITHUB_TOKEN`.
INGEST_TRIGGER_TOKEN_ENV = "INGEST_TRIGGER_TOKEN"
GITHUB_REPO = "marcopersi/winefeed"
_DISPATCH_URL = (
    f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/ingest.yml/dispatches")

# dependencies=[Depends(require_admin)] on the ROUTER, not per endpoint --
# a single forgotten Depends(require_admin) on one route can't happen this
# way: every route below is admin-only by construction.
router = APIRouter(prefix="/v1/admin", dependencies=[Depends(require_admin)])

# SQLite's INTEGER column type is a signed 64-bit int -- without this
# bound, a user_id outside that range raises OverflowError when bound as
# a query parameter, which isn't a sqlite3.Error subclass (with_conn's
# except clause doesn't catch it), turning what should be a clean 404
# into an unhandled 500.
_USER_ID = Path(ge=1, le=9223372036854775807)

# Phase 3c: shared pagination bounds for the three new log listings below
# -- a high default LIMIT would let a single request pull the whole table.
_LOG_LIMIT = Query(200, ge=1, le=500)
_LOG_OFFSET = Query(0, ge=0)


def _to_response(row):
    return AdminUserResponse(
        id=row["id"], email=row["email"], role=row["role"],
        is_locked=bool(row["is_locked"]), is_deleted=bool(row["is_deleted"]),
        created_at=row["created_at"],
        has_active_session=bool(row["has_active_session"]),
        is_online=bool(row["is_online"]), last_seen_at=row["last_seen_at"])


@router.get("/users", response_model=list[AdminUserResponse])
def get_users():
    rows = auth_db.with_conn(auth_db.list_users)
    return [_to_response(r) for r in rows]


@router.patch("/users/{user_id}", response_model=AdminUserResponse)
def update_user_lock(
        body: UpdateUserLockRequest, request: Request,
        current_user=Depends(require_admin), user_id: int = _USER_ID):
    # PATCH, not a POST .../lock + POST .../unlock pair: a browser always
    # CORS-preflights PATCH, so the existing CORS_ORIGINS allowlist guards
    # this write in addition to the session cookie's SameSite=Lax (a
    # body-less POST would not be preflighted).
    row = auth_db.with_conn(
        lambda conn: auth_db.set_locked(
            conn, user_id, body.is_locked, current_user["id"], client_ip(request)))
    if row is None:
        raise HTTPException(404, "user not found")
    return _to_response(row)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(request: Request, current_user=Depends(require_admin), user_id: int = _USER_ID):
    # Hashed here, BEFORE auth_db.with_conn even opens a connection --
    # bcrypt's hash() is CPU-bound; computing it while
    # soft_delete_user's own BEGIN IMMEDIATE holds the write lock would
    # stall any other writer waiting on that same lock (e.g. a
    # stale-session touch_last_seen() update or an unrelated login()).
    random_hash = _pwd_context.hash(secrets.token_urlsafe(32))
    row = auth_db.with_conn(
        lambda conn: auth_db.soft_delete_user(
            conn, user_id, random_hash, current_user["id"], client_ip(request)))
    if row is None:
        raise HTTPException(404, "user not found")


@router.get("/users/{user_id}/sessions", response_model=UserSessionsResponse)
def get_user_sessions(user_id: int = _USER_ID):
    if auth_db.with_conn(lambda conn: auth_db.get_user_by_id(conn, user_id)) is None:
        raise HTTPException(404, "user not found")
    sessions, activity_by_session = auth_db.with_conn(
        lambda conn: auth_db.list_user_sessions(conn, user_id))
    return UserSessionsResponse(sessions=[
        SessionEntry(
            id=s["id"], created_at=s["created_at"], expires_at=s["expires_at"],
            revoked_at=s["revoked_at"], user_agent=s["user_agent"], ip=s["ip"],
            activity=activity_by_session[s["id"]])
        for s in sessions])


@router.get("/search-log", response_model=SearchLogResponse)
def get_search_log(limit: int = _LOG_LIMIT, offset: int = _LOG_OFFSET):
    rows, total = auth_db.with_conn(
        lambda conn: auth_db.list_search_log(conn, limit, offset))
    return SearchLogResponse(total=total, results=[
        SearchLogEntry(
            id=r["id"], user_id=r["user_id"], query=r["query"],
            result_count=r["result_count"], searched_at=r["searched_at"],
            ip_masked=r["ip_masked"])
        for r in rows])


@router.get("/tarpit-log", response_model=TarpitHitLogResponse)
def get_tarpit_log(limit: int = _LOG_LIMIT, offset: int = _LOG_OFFSET):
    """Stufe 3.5/Backlog-Ticket 4 monitoring slice: who got throttled by
    the Teergrube, where, how long -- same read/pagination shape as
    get_search_log above."""
    rows, total = auth_db.with_conn(
        lambda conn: auth_db.list_tarpit_hits(conn, limit, offset))
    return TarpitHitLogResponse(total=total, results=[
        TarpitHitEntry(
            id=r["id"], ip_masked=r["ip_masked"], endpoint=r["endpoint"],
            delay_seconds=r["delay_seconds"], hit_at=r["hit_at"])
        for r in rows])


@router.get("/honeypot-log", response_model=HoneypotHitLogResponse)
def get_honeypot_log(limit: int = _LOG_LIMIT, offset: int = _LOG_OFFSET):
    """Backlog Ticket 2 "Honeypots": who hit the invisible bait link,
    where, when -- same read/pagination shape as get_tarpit_log above,
    kept as its own small log rather than folded into activity-by-
    subnet (hits are rare/high-signal, a different severity than a
    tarpit soft-delay, see honeypot.py's own module docstring)."""
    rows, total = auth_db.with_conn(
        lambda conn: auth_db.list_honeypot_hits(conn, limit, offset))
    return HoneypotHitLogResponse(total=total, results=[
        HoneypotHitEntry(
            id=r["id"], ip_masked=r["ip_masked"], path=r["path"],
            hit_at=r["hit_at"])
        for r in rows])


_ACTIVITY_WINDOW_HOURS = Query(24, ge=1, le=24 * 14)
_ACTIVITY_TOP_N = Query(50, ge=1, le=200)


@router.get("/activity-by-subnet", response_model=SubnetActivityResponse)
def get_activity_by_subnet(
        hours: int = _ACTIVITY_WINDOW_HOURS, top_n: int = _ACTIVITY_TOP_N):
    """Backlog Ticket 4 ("Auswertung"): search_log + tarpit_hits rolled
    up per subnet (never per single IP -- see SubnetActivityEntry's own
    docstring) over the last `hours`, sorted by tarpit hits first (the
    strongest "this is suspicious" signal), then by search volume.
    `top_n` bounds the response size for the admin UI; `total_subnets`
    reports the real count so the UI can show "N more not shown"."""
    entries = auth_db.with_conn(
        lambda conn: auth_db.activity_by_subnet(conn, hours))
    return SubnetActivityResponse(
        window_hours=hours, total_subnets=len(entries),
        entries=[SubnetActivityEntry(**e) for e in entries[:top_n]])


@router.get("/audit-log", response_model=AdminActionLogResponse)
def get_audit_log(limit: int = _LOG_LIMIT, offset: int = _LOG_OFFSET):
    rows, total = auth_db.with_conn(
        lambda conn: auth_db.list_admin_action_log(conn, limit, offset))
    return AdminActionLogResponse(total=total, results=[
        AdminActionLogEntry(
            id=r["id"], actor_user_id=r["actor_user_id"], actor_email=r["actor_email"],
            action=r["action"], target_user_id=r["target_user_id"],
            target_email=r["target_email"], occurred_at=r["occurred_at"], ip=r["ip"])
        for r in rows])


# -- Phase 3d "Admin-Dashboard/Import-Trigger" ------------------------------


def _dashboard_counts(conn):
    # One static query with four scalar subselects, not four separate
    # round-trips (each paying its own statement-prepare/round-trip
    # overhead) and not an f-string looped over table names either --
    # CI's security-sast Semgrep scan flags dynamic SQL construction on
    # sight even when, as here, nothing attacker-controlled ever reaches
    # the query text (same reasoning as auth_db.list_users's own
    # comment on this).
    row = conn.execute("""
        SELECT
            (SELECT COUNT(*) FROM wines) AS wines,
            (SELECT COUNT(*) FROM lots) AS lots,
            (SELECT COUNT(*) FROM auctions) AS auctions,
            (SELECT COUNT(*) FROM providers) AS providers
    """).fetchone()
    return DashboardCounts(
        wines=row["wines"], lots=row["lots"], auctions=row["auctions"],
        providers=row["providers"])


def _last_build(conn):
    # data/build_db.py's _record_build_metadata runs exactly once, right
    # at the end of main() -- started_at == completed_at always, status
    # is always the literal "OK" (no row at all on a crash). ORDER BY
    # started_at, not rowid: build ids are content hashes, not
    # sequential, so insertion order and id order aren't guaranteed to
    # agree.
    row = conn.execute(
        "SELECT id, started_at, completed_at, status FROM builds"
        " ORDER BY started_at DESC LIMIT 1").fetchone()
    if row is None:
        return None
    return BuildInfo(
        id=row["id"], started_at=row["started_at"],
        completed_at=row["completed_at"], status=row["status"])


def _next_scheduled_run_iso(now=None):
    """Next firing of .github/workflows/ingest.yml's cron ("0 0 1 * *",
    00:00 UTC on the 1st of the month) strictly after ``now`` (defaults
    to the real current time). A closed-form calculation, not a
    cron-parsing library -- the schedule is a single fixed literal, not
    user-configurable input. Any ``now`` within a month is necessarily
    at or after that month's own 00:00-on-the-1st occurrence (the first
    instant of the month IS that occurrence), so the next one is always
    in the following month, regardless of ``now``'s own day/time."""
    now = now or datetime.now(timezone.utc)
    if now.month == 12:
        nxt = now.replace(
            year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0,
            microsecond=0)
    else:
        nxt = now.replace(
            month=now.month + 1, day=1, hour=0, minute=0, second=0,
            microsecond=0)
    return nxt.strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard():
    # One connection for both price-DB reads, not two -- db.with_conn's
    # own docstring is explicit that a logically single request should
    # open exactly one connection (the same reasoning as /prices picking
    # a default vintage and then fetching its series in one call).
    counts, last_build = db.with_conn(
        lambda conn: (_dashboard_counts(conn), _last_build(conn)))
    last_trigger_row = auth_db.with_conn(auth_db.get_last_import_trigger)
    last_manual_trigger = (
        LastImportTrigger(
            triggered_at=last_trigger_row["triggered_at"],
            triggered_by_email=last_trigger_row["email"],
            outcome=last_trigger_row["outcome"])
        if last_trigger_row is not None else None)
    return DashboardResponse(
        counts=counts, last_build=last_build,
        next_scheduled_run=_next_scheduled_run_iso(),
        last_manual_trigger=last_manual_trigger)


@router.get("/active-visitors", response_model=ActiveVisitorsResponse)
def get_active_visitors(request: Request):
    # A SEPARATE, cheap endpoint from /dashboard above on purpose: this
    # one is meant to be polled every few seconds for a "live" feel,
    # while /dashboard runs real COUNT(*) queries against the price DB
    # -- bundling them would mean paying that cost on every poll tick.
    # exclude_ip=client_ip(request): this very request's own IP was
    # already recorded by visitor_tracker.VisitorTrackingMiddleware
    # before this handler ever ran -- without excluding it, an admin
    # watching this exact tile would always see themselves counted.
    # Per-IP, not per-identity (see visitor_tracker.py's own docstring
    # for why, and for the accepted limitation that follows from it).
    return ActiveVisitorsResponse(
        count=visitor_tracker.count_active(exclude_ip=client_ip(request)),
        window_seconds=int(visitor_tracker.WINDOW_SECONDS))


def _finalize_trigger_best_effort(trigger_id, outcome):
    """Called from trigger_import's own except blocks below, which are
    about to raise their own HTTPException(502) regardless -- wrapped
    in try/except so a failure HERE (e.g. the auth DB momentarily
    contended) can't pre-empt that intended 502 with auth_db.with_conn's
    own, less specific HTTPException(503): without this, the admin
    would see an opaque 503 that hides the real GitHub-side cause, AND
    (for the release case) the cooldown reservation would be left in
    place since the DELETE never committed either. ``outcome=None``
    means "release the reservation entirely" (nothing was dispatched);
    any other value is passed straight to mark_import_trigger_outcome."""
    try:
        if outcome is None:
            auth_db.with_conn(
                lambda conn: auth_db.release_import_trigger_cooldown(conn, trigger_id))
        else:
            auth_db.with_conn(
                lambda conn: auth_db.mark_import_trigger_outcome(conn, trigger_id, outcome))
    except HTTPException:
        logging.warning("failed to finalize import trigger %s bookkeeping", trigger_id)


@router.post("/import/trigger", response_model=ImportTriggerResponse, status_code=202)
def trigger_import(current_user=Depends(require_admin)):
    # Phase 3d's whole reason for existing after 3b (MFA), not just
    # alongside it: a real GitHub token sits behind this endpoint, so it
    # must actually be enforced here, not merely documented as a
    # sequencing assumption -- MFA is opt-in (3b), so this check is what
    # makes the sequencing real instead of just a plan note.
    if not current_user["totp_enabled"]:
        raise HTTPException(
            403,
            "two-factor authentication must be enabled on this account "
            "before triggering an import")
    token = os.environ.get(INGEST_TRIGGER_TOKEN_ENV)
    if not token:
        # A clean, explicit 500 -- never a silent no-op that looks to the
        # admin like the workflow was dispatched when nothing happened.
        raise HTTPException(
            500, f"{INGEST_TRIGGER_TOKEN_ENV} is not configured on the server")
    reservation = auth_db.with_conn(
        lambda conn: auth_db.record_import_trigger_if_not_cooling_down(
            conn, current_user["id"]))
    if reservation is None:
        raise HTTPException(
            429, "an import was already triggered recently -- please wait before retrying")
    trigger_id, triggered_at = reservation
    try:
        resp = httpx.post(
            _DISPATCH_URL, json={"ref": "master"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10.0)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        logging.warning("ingest dispatch rejected by GitHub (status %s)", status)
        if status < 500:
            # A 4xx is DEFINITIVE: GitHub rejected the request before
            # queuing it (e.g. a bad/expired/mis-scoped token), so the
            # cooldown reservation above is released rather than making
            # the admin wait the full IMPORT_TRIGGER_COOLDOWN_SECONDS
            # just to retry after fixing the token.
            _finalize_trigger_best_effort(trigger_id, None)
        else:
            # A 5xx does NOT prove the dispatch was never queued
            # server-side -- treat it the same as the ambiguous
            # transport failure below, not as definitive: releasing the
            # cooldown here could let an immediate retry double-dispatch
            # a run GitHub actually accepted before erroring.
            _finalize_trigger_best_effort(trigger_id, "ambiguous")
        raise HTTPException(502, "failed to trigger the ingest workflow") from None
    except httpx.HTTPError as exc:
        # Network/timeout/connection failure -- AMBIGUOUS: GitHub may or
        # may not have received the dispatch, so the cooldown slot is
        # deliberately NOT released (kept via outcome="ambiguous" rather
        # than deleted); a tight retry loop here would risk a double
        # dispatch instead of just a wasted wait.
        logging.warning("ingest dispatch failed: %s", exc)
        _finalize_trigger_best_effort(trigger_id, "ambiguous")
        raise HTTPException(502, "failed to trigger the ingest workflow") from None
    _finalize_trigger_best_effort(trigger_id, "dispatched")
    return ImportTriggerResponse(triggered_at=triggered_at)

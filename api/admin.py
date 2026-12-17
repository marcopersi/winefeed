"""Admin endpoints: user list/lock/unlock/soft-delete (Phase 3a
"Admin-Fundament", docs/data-api-security-plan.md Stufe 2.4) plus
search-log/session-history/audit-log (Phase 3c, Stufe 5).
"""
import secrets

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

import auth_db
# _pwd_context: reusing auth.py's own bcrypt CryptContext rather than
# creating a second one -- hashing happens in this API layer, same
# convention as auth.py's own register()/update_me(), never in auth_db.py
# (the data layer).
from auth import _pwd_context, client_ip, require_admin  # pylint: disable=protected-access
from schemas import (
    AdminActionLogEntry, AdminActionLogResponse, AdminUserResponse,
    SearchLogEntry, SearchLogResponse, SessionEntry, UpdateUserLockRequest,
    UserSessionsResponse,
)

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

"""Admin endpoints: user list/lock/unlock/soft-delete (Phase 3a
"Admin-Fundament", docs/data-api-security-plan.md Stufe 2.4).
"""
import secrets

from fastapi import APIRouter, Depends, HTTPException, Path

import auth_db
# _pwd_context: reusing auth.py's own bcrypt CryptContext rather than
# creating a second one -- hashing happens in this API layer, same
# convention as auth.py's own register()/update_me(), never in auth_db.py
# (the data layer).
from auth import _pwd_context, require_admin  # pylint: disable=protected-access
from schemas import AdminUserResponse, UpdateUserLockRequest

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
def update_user_lock(body: UpdateUserLockRequest, user_id: int = _USER_ID):
    # PATCH, not a POST .../lock + POST .../unlock pair: a browser always
    # CORS-preflights PATCH, so the existing CORS_ORIGINS allowlist guards
    # this write in addition to the session cookie's SameSite=Lax (a
    # body-less POST would not be preflighted).
    row = auth_db.with_conn(
        lambda conn: auth_db.set_locked(conn, user_id, body.is_locked))
    if row is None:
        raise HTTPException(404, "user not found")
    return _to_response(row)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int = _USER_ID):
    # Hashed here, BEFORE auth_db.with_conn even opens a connection --
    # bcrypt's hash() is CPU-bound; computing it while
    # soft_delete_user's own BEGIN IMMEDIATE holds the write lock would
    # stall any other writer waiting on that same lock (e.g. a
    # stale-session touch_last_seen() update or an unrelated login()).
    random_hash = _pwd_context.hash(secrets.token_urlsafe(32))
    row = auth_db.with_conn(
        lambda conn: auth_db.soft_delete_user(conn, user_id, random_hash))
    if row is None:
        raise HTTPException(404, "user not found")

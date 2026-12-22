"""Identity endpoints: register/login/logout/me -- Phase 2 "Auth-Fundament"
(docs/data-api-security-plan.md Stufe 2, decisions D1-D3: own login
session as identity, JWT/session-cookie, no public API-key product).

Session model: a signed JWT carries ``sub``/``jti``/``role``/``exp`` in an
HttpOnly cookie; ``jti`` doubles as the row id in auth_db.sessions, so
logout/lock can revoke server-side (2.2) instead of only clearing the
client's cookie, which a stolen cookie would ignore anyway.
"""
import logging
import os
import time

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from passlib.context import CryptContext

import auth_db
import totp as totp_lib
from schemas import (
    LoginRequest, MfaRequiredResponse, MfaVerifyLoginRequest, RegisterRequest,
    TosResponse, UpdatePasswordRequest, UserResponse,
)

router = APIRouter(prefix="/v1/auth")

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# A fixed, never-matching hash used solely to make login() run a bcrypt
# verify for an unknown email too -- otherwise the unknown-email path
# returns in roughly DB-lookup time while the wrong-password path takes an
# extra bcrypt verify, a timing side-channel that re-enables the exact
# email enumeration the identical error message below is meant to prevent.
_DUMMY_HASH = _pwd_context.hash("not-a-real-password-just-for-timing")


def client_ip(request: Request):
    """Shared by auth.py/admin.py/routes.py -- request.client is None for
    a connection without a real peer (e.g. some ASGI test transports), so
    every caller that logs an IP needs this same fallback."""
    return request.client.host if request.client else None


def _verify_password(plain, password_hash):
    """``_pwd_context.verify`` wrapper -- bcrypt hard-rejects (ValueError)
    any input over 72 bytes. schemas.py's validators block that on
    register/update_password's *new* password, but login's and
    update_me's *current*-password fields are compared against an
    existing hash with no length validator of their own (an attacker
    doesn't owe us a plausible password), so the over-length case must be
    handled here too instead of surfacing as an uncaught 500."""
    try:
        return _pwd_context.verify(plain, password_hash)
    except ValueError:
        return False


def _extract_jti(payload):
    """``jti`` is PyJWT's own registered claim name but isn't in its
    default required-claims set, so a validly-signed token missing it
    (e.g. forged against a leaked/insecure JWT_SECRET) would otherwise
    reach ``payload["jti"]`` and raise an uncaught KeyError -- a plain 500
    instead of a clean "no session" outcome. Single chokepoint so a future
    call site can't reintroduce that bug by indexing the claim directly;
    callers decide what "no session" means for them (401 vs. a no-op)."""
    return payload.get("jti")


COOKIE_NAME = "wf_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600

# Phase 3b "MFA/TOTP": how long a login()-issued pending_token (the
# second-step JWT, see login()/verify_mfa_login() below) stays valid --
# deliberately short, since it's issued right before the user is
# expected to type a 6-digit code from an already-open authenticator
# app, not something meant to survive a long pause.
MFA_PENDING_TTL_SECONDS = 5 * 60

# Synced by hand with docs/tos-anti-scraping-clause.md's own version marker
# (currently v0.2) -- no machine-readable version in that document to read
# instead.
TOS_VERSION = "0.2"
# Served verbatim by GET /tos below so a user can actually read what
# tos_accepted=true on /register means (plan step: Register's checkbox
# links to the ToS text) -- same file TOS_VERSION is hand-synced to, so
# the two can never drift apart from each other, even though both still
# have to be kept in sync with the file by hand.
_TOS_PATH = os.path.join(os.path.dirname(__file__), "..", "docs", "tos-anti-scraping-clause.md")

JWT_ALGORITHM = "HS256"
JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    # >=32 bytes -- PyJWT warns (InsecureKeyLengthWarning) below that for
    # HS256 per RFC 7518 Section 3.2.
    JWT_SECRET = "dev-insecure-secret-change-me-please-32-bytes-plus"
    logging.warning(
        "JWT_SECRET not set -- using an insecure default. Fine for local "
        "dev, never for a real deployment.")

# Only `true` when COOKIE_SECURE=true: local dev runs on http://localhost,
# where a Secure cookie would simply never be sent back by the browser.
# Stufe 1 (TLS-only) of the security plan is the real deployment
# prerequisite for flipping this -- not done yet, not blocking this phase
# (the app isn't publicly deployed at all, see data-api-security-plan.md
# Section 2).
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"


def _set_session_cookie(response, session_id, user_id, role, expires_at_epoch):
    token = jwt.encode(
        # `sub` must be a string -- PyJWT enforces RFC 7519's "StringOrURI"
        # type for the registered `sub` claim and rejects a bare int.
        {"sub": str(user_id), "jti": session_id, "role": role, "exp": expires_at_epoch},
        JWT_SECRET, algorithm=JWT_ALGORITHM)
    response.set_cookie(
        COOKIE_NAME, token, httponly=True, secure=COOKIE_SECURE,
        samesite="lax", max_age=SESSION_TTL_SECONDS)


def get_current_user(request: Request):
    """FastAPI dependency for any endpoint that needs to know who's
    asking -- verifies the JWT signature/expiry AND that the session
    hasn't been server-side revoked (logout, or Phase 3a's admin
    lock/delete), so a cookie copied before a revocation stops working
    immediately instead of surviving until its own `exp`."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(401, "not authenticated")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        raise HTTPException(401, "invalid or expired session") from None
    jti = _extract_jti(payload)
    if jti is None:
        raise HTTPException(401, "invalid or expired session")

    def run(conn):
        session = auth_db.get_active_session(conn, jti)
        if session is None:
            return None
        # Best-effort "last seen" bump for Phase 3a's online-status admin
        # view, on the SAME connection as the session lookup below --
        # not a second auth_db.with_conn() call, which would open/close
        # a whole separate connection for every single authenticated
        # request. is_last_seen_stale() checks the session row already
        # fetched above in Python FIRST, so the ~59/60 up-to-date
        # requests skip touch_last_seen's own UPDATE entirely instead of
        # relying on ITS OWN WHERE clause to turn it into a no-op write
        # -- a no-op UPDATE still takes SQLite's write lock to evaluate.
        # Must never raise and break the request, hence the blanket
        # swallow -- this is a single, cheap statement (not a CPU-bound
        # operation that could hold this connection's write lock for
        # any meaningful time, contrast soft_delete_user's own bcrypt
        # hash, deliberately computed before its BEGIN IMMEDIATE).
        try:
            if auth_db.is_last_seen_stale(session["last_seen_at"]):
                auth_db.touch_last_seen(conn, jti)
                # Phase 3c: same throttled tick as the line above, also
                # recorded as its own append-only row -- see
                # auth_db.record_session_activity's own docstring for
                # why sessions.last_seen_at alone isn't enough.
                auth_db.record_session_activity(conn, jti, session["user_id"])
        except Exception:  # pylint: disable=broad-except
            pass
        # Identity comes from the session row's own user_id, never from
        # the token's `sub` claim -- the session row is the documented
        # source of truth (docs/data-api-security-plan.md's STRIDE
        # matrix for this endpoint group), and `sub` is attacker-visible
        # payload that happens to be signed, not a second independent
        # check. If `sub` were ever trusted instead, a token whose `sub`
        # doesn't match its own session's real owner would authenticate
        # as the wrong user.
        return auth_db.get_user_by_id(conn, session["user_id"])

    user = auth_db.with_conn(run)
    if user is None:
        raise HTTPException(401, "invalid or expired session")
    if user["is_locked"]:
        raise HTTPException(403, "account is locked")
    # Stashed so update_me can revoke every *other* session on a password
    # change without logging the current one out too (sqlite3.Row doesn't
    # support item assignment, hence the dict copy).
    result = dict(user)
    result["_session_id"] = jti
    return result


def get_current_user_optional(request: Request):
    """Like get_current_user, but an anonymous caller (no cookie, or
    one that no longer verifies) gets ``None`` back instead of a 401 --
    for an endpoint that serves anonymous callers on purpose, at a
    deliberately lower tier (data-api-security-plan.md Stufe 4.3's
    anonymous/registered/admin price-aggregation split), not merely one
    that tolerates a missing cookie as an oversight. Must not be used to
    quietly make an otherwise-required login optional elsewhere -- an
    endpoint that actually needs to know who's asking still wants
    get_current_user's 401."""
    if not request.cookies.get(COOKIE_NAME):
        return None
    try:
        return get_current_user(request)
    except HTTPException:
        return None


def require_admin(current_user=Depends(get_current_user)):
    """FastAPI dependency for the /v1/admin/* router. Only checks
    current_user["role"] -- no separate is_deleted check here: a
    soft-deleted row is also is_locked=1 (auth_db.soft_delete_user sets
    both), and get_current_user above already raises 403 for that, so a
    second check here would be dead, never-reachable duplication."""
    if current_user["role"] != "admin":
        raise HTTPException(403, "admin privileges required")
    return current_user


# The file's own appendix ("## Anhang -- Vollstaendigkeits-Check gegen
# das 6.1.2-Abnahmekriterium") is internal review-process documentation
# -- a completeness checklist and a list of open points for the pending
# legal review (6.1.4) -- not part of the clause a user is agreeing to.
# Served content stops there; the clause body above it (including its
# own inline review-finding annotations, which explain the scope of
# specific provisions and are left untouched) is served verbatim.
_TOS_APPENDIX_MARKER = "## Anhang"


@router.get("/tos", response_model=TosResponse)
def get_tos():
    """Public, unauthenticated -- the whole point is that a prospective
    user can read this *before* registering (the checkbox on Register.jsx
    links here), not just after agreeing to it."""
    try:
        with open(_TOS_PATH, encoding="utf-8") as f:
            content = f.read()
    except OSError:
        # A deployment that ships api/ without docs/ alongside it, or a
        # later rename of this file, would otherwise surface as a raw
        # unhandled 500 on a mandatory step of the registration flow --
        # mirror auth_db.with_conn's own clean-503 convention instead.
        logging.exception("failed to read ToS file at %s", _TOS_PATH)
        raise HTTPException(503, "terms of service text unavailable") from None
    content = content.split(_TOS_APPENDIX_MARKER, 1)[0].rstrip()
    return TosResponse(version=TOS_VERSION, content=content)


@router.post("/register", response_model=UserResponse, status_code=201)
def register(body: RegisterRequest):
    password_hash = _pwd_context.hash(body.password)
    user = auth_db.create_user(body.email, password_hash, TOS_VERSION)
    if user is None:
        raise HTTPException(409, "an account with this email already exists")
    return UserResponse(email=user["email"], role=user["role"],
                         created_at=user["created_at"], mfa_enabled=bool(user["totp_enabled"]))


@router.post("/login", response_model=UserResponse | MfaRequiredResponse)
def login(body: LoginRequest, request: Request, response: Response):
    def run(conn):
        return auth_db.get_user_by_email(conn, body.email.lower())

    user = auth_db.with_conn(run)
    # Same "invalid email or password" message whether the email doesn't
    # exist or the password is wrong -- distinguishing the two would let
    # an attacker enumerate registered emails one guess at a time. Always
    # run a bcrypt verify, even for an unknown email (against _DUMMY_HASH),
    # so the unknown-email path doesn't return measurably faster than the
    # wrong-password path -- a timing side-channel that would reopen the
    # same enumeration the identical message is meant to close.
    password_hash = user["password_hash"] if user is not None else _DUMMY_HASH
    password_ok = _verify_password(body.password, password_hash)
    if user is None or not password_ok:
        raise HTTPException(401, "invalid email or password")
    if user["is_locked"]:
        raise HTTPException(403, "account is locked")

    if user["totp_enabled"]:
        # No session created yet -- a password-correct-but-MFA-pending
        # login carries NO session-level privilege until verify_mfa_login
        # below succeeds too. pending_token is returned in the response
        # body, never as a cookie, so it's never confused with (or
        # silently accepted in place of) the real wf_session cookie.
        pending_token = jwt.encode(
            {"sub": str(user["id"]), "purpose": "mfa_pending",
             "exp": int(time.time()) + MFA_PENDING_TTL_SECONDS},
            JWT_SECRET, algorithm=JWT_ALGORITHM)
        return MfaRequiredResponse(pending_token=pending_token)

    def create(conn):
        return auth_db.create_session(
            conn, user["id"], SESSION_TTL_SECONDS,
            request.headers.get("user-agent"), client_ip(request))

    # auth_db.create_session's own expires_at (an ISO string, for the DB
    # row) is intentionally unused here -- the JWT's `exp` claim needs a
    # Unix epoch int instead, computed fresh right below.
    session_id, _expires_at = auth_db.with_conn(create)
    expires_epoch = int(time.time()) + SESSION_TTL_SECONDS
    _set_session_cookie(response, session_id, user["id"], user["role"], expires_epoch)
    return UserResponse(email=user["email"], role=user["role"],
                         created_at=user["created_at"], mfa_enabled=False)


@router.post("/mfa/verify", response_model=UserResponse)
def verify_mfa_login(body: MfaVerifyLoginRequest, request: Request, response: Response):
    """Second login step for an MFA-enabled account -- deliberately public
    (no Depends(get_current_user)/require_admin): no session exists yet at
    this point, there is nothing for either dependency to check."""
    try:
        payload = jwt.decode(body.pending_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        raise HTTPException(401, "invalid or expired code") from None
    if payload.get("purpose") != "mfa_pending":
        raise HTTPException(401, "invalid or expired code")
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(401, "invalid or expired code") from None

    def run(conn):
        # Re-checked fresh from the DB, not trusted from the token's own
        # claims -- an account could have been locked/deleted, or had MFA
        # disabled, in the (short) window since login() issued this token.
        user = auth_db.get_user_by_id(conn, user_id)
        if (user is None or user["is_locked"] or user["is_deleted"]
                or not user["totp_enabled"]):
            raise HTTPException(401, "invalid or expired code")
        # A single undifferentiated 401 for "wrong code" AND "locked out"
        # here (unlike mfa.py's enroll/disable/regenerate, which use 422
        # vs 429) -- deliberately: this endpoint is public/pre-session, so
        # telling an unauthenticated caller "this account is currently
        # locked out" would be an oracle about account state it has no
        # other way to learn yet.
        if totp_lib.verify_active_code(conn, user["id"], body.code) != "success":
            raise HTTPException(401, "invalid or expired code")
        session_id, _expires_at = auth_db.create_session(
            conn, user["id"], SESSION_TTL_SECONDS,
            request.headers.get("user-agent"), client_ip(request))
        return user, session_id

    user, session_id = auth_db.with_conn(run)
    expires_epoch = int(time.time()) + SESSION_TTL_SECONDS
    _set_session_cookie(response, session_id, user["id"], user["role"], expires_epoch)
    return UserResponse(email=user["email"], role=user["role"],
                         created_at=user["created_at"], mfa_enabled=True)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            # Same missing-`jti` edge case as get_current_user above --
            # a session-less token has nothing to revoke, not a crash.
            jti = _extract_jti(payload)
            if jti is not None:
                auth_db.with_conn(lambda conn: auth_db.revoke_session(conn, jti))
        except jwt.InvalidTokenError:
            pass
    response.delete_cookie(COOKIE_NAME)


@router.get("/me", response_model=UserResponse)
def me(current_user=Depends(get_current_user)):
    return UserResponse(email=current_user["email"], role=current_user["role"],
                         created_at=current_user["created_at"],
                         mfa_enabled=bool(current_user["totp_enabled"]))


@router.patch("/me", response_model=UserResponse)
def update_me(body: UpdatePasswordRequest, current_user=Depends(get_current_user)):
    if not _verify_password(body.current_password, current_user["password_hash"]):
        # 400, not 401/403 -- get_current_user's own 401s (missing/
        # expired/revoked session) and 403 (account locked) must both
        # stay distinguishable from "you're properly authenticated and
        # not locked, but that's not your current password"; reusing 403
        # here would collide with the locked-account case above it on
        # the exact same status code.
        raise HTTPException(400, "current password is incorrect")
    new_hash = _pwd_context.hash(body.new_password)
    # A changed password is exactly the moment to kick out any other
    # session (e.g. a stolen cookie on another device) -- the current one
    # is kept so this request's own user isn't logged out by it.
    # auth_db.change_password_and_revoke_others makes these two writes
    # atomic WITH RESPECT TO EACH OTHER: a failure between them can never
    # leave the new password committed while the old sessions it meant to
    # revoke are still live. It does NOT serialize against a login() that
    # is concurrently in flight -- login() verifies the password and
    # creates its session as two separate statements of its own (login(),
    # not update_me), so a login() that already passed the password check right
    # before this transaction commits can still create its new session
    # just after the revoke ran, leaving that one session alive on the
    # new password. Narrow (needs the valid old password plus a login
    # racing the exact commit instant) and out of scope for this fix --
    # noted here so the comment doesn't overclaim.
    auth_db.with_conn(lambda conn: auth_db.change_password_and_revoke_others(
        conn, current_user["id"], new_hash, current_user["_session_id"]))
    return UserResponse(email=current_user["email"], role=current_user["role"],
                         created_at=current_user["created_at"],
                         mfa_enabled=bool(current_user["totp_enabled"]))

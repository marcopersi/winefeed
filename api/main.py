#!/usr/bin/env python3
"""Wine price search + chart API (MVP, read-only).

FastAPI backend reading the master SQLite DB in read-only mode. Endpoints
live under /v1 (see routes.py); this module only wires up the app itself.
"""
import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

import auth_db
from admin import router as admin_router
from auth import router as auth_router
from catalog_scan import router as catalog_scan_router
from honeypot import router as honeypot_router
from mfa import router as mfa_router
from turnstile import router as turnstile_router
from routes import router
from visitor_tracker import VisitorTrackingMiddleware

# Generous headroom over catalog_scan.MAX_FILE_BYTES (25 MiB, the
# largest legitimate body on any route today) for multipart boundaries/
# field overhead -- every other route's real body is KB-sized, so this
# cap is a backstop, not a tuning knob per endpoint.
#
# Needed because FastAPI resolves an UploadFile/Form parameter (see
# catalog_scan.py's upload-file endpoint) by parsing/spooling the FULL
# multipart body as part of binding the path operation's own arguments,
# which happens BEFORE any dependency -- including require_admin --
# runs. Without a cap enforced OUTSIDE routing/dependency resolution,
# an UNAUTHENTICATED client could force an arbitrarily large body to be
# parsed/spooled to disk before ever getting a 401, admin-only or not
# (confirmed in test_main_middleware.py: disabling this middleware
# turns an oversized, cookie-less upload-file POST into a 400 from
# FastAPI's own multipart parser, never the 401 require_admin would
# give -- proof the body is read before auth runs, not after).
#
# RequestBodyLimitMiddleware is Starlette's own (not a FastAPI
# constructor kwarg yet, hence add_middleware rather than
# FastAPI(max_body_size=...)) -- checks Content-Length up front AND
# counts bytes as they actually arrive, catching a chunked-encoding
# request with no Content-Length at all.
MAX_REQUEST_BODY_BYTES = 30 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app):
    # Phase 3c: prune search_log/session_activity/admin_action_log rows
    # older than auth_db.LOG_RETENTION_DAYS once per process start --
    # not on a cron, today's traffic doesn't justify a scheduled job.
    # Best-effort: a prune failure (e.g. the auth DB not yet reachable)
    # must never prevent the API itself from starting up. asyncio.to_thread:
    # auth_db.with_conn is a blocking sqlite3 call -- running it directly
    # inside this async function would block the entire event loop (every
    # concurrent request) for its whole duration, not just this startup
    # path.
    try:
        await asyncio.to_thread(auth_db.with_conn, auth_db.prune_old_logs)
    except Exception:  # pylint: disable=broad-except
        pass
    yield


# Fail-closed, like JWT_SECRET below: a public Swagger UI/OpenAPI
# schema hands a scraper the complete endpoint/parameter map for free
# (confirmed live before this fix -- both were reachable with no auth
# at all). Off unless explicitly opted into (local dev), never the
# other way around.
API_DOCS_ENABLED = os.environ.get("API_DOCS_ENABLED", "false").lower() == "true"

app = FastAPI(
    title="winefeed price API",
    version="1.0.0",
    docs_url="/v1/docs" if API_DOCS_ENABLED else None,
    redoc_url="/v1/redoc" if API_DOCS_ENABLED else None,
    openapi_url="/v1/openapi.json" if API_DOCS_ENABLED else None,
    lifespan=lifespan,
)

# CORS is a browser-only courtesy, never a security control (see
# docs/data-api-security-plan.md's guardrail G1) -- an API client that
# isn't a browser ignores it entirely. Don't mistake tightening this list
# for "securing" the API; the actual access control is Stufe 2-4 of that
# plan, not yet built.
_default_origins = "http://localhost:5173"
# `os.environ.get(..., default)` only falls back when the variable is
# unset entirely -- a present-but-empty `CORS_ORIGINS=` (unresolved CI
# secret, blank .env line) would otherwise silently resolve to
# allow_origins=[], blocking every browser request instead of using the
# documented default.
CORS_ORIGINS = [
    o.strip() for o in
    (os.environ.get("CORS_ORIGINS") or _default_origins).split(",") if o.strip()
]

# Phase 2 "Auth-Fundament": the session cookie needs allow_credentials --
# without it, a browser on a different *subdomain/port* than the API
# (not the vite-dev-proxy case, but a same-site deployment) silently
# drops the Set-Cookie response header. Requires a concrete allow_origins
# list (never "*"), which CORS_ORIGINS already is.
#
# This alone is NOT sufficient for a genuinely cross-SITE deployment
# (frontend and API on different registrable domains): the session
# cookie is set with SameSite=Lax (auth.py's _set_session_cookie), which
# browsers never send on cross-site fetch/XHR requests regardless of
# CORS -- allow_credentials only controls whether the browser is willing
# to send/accept a cookie that SameSite would allow in the first place.
# The assumed deployment shape is therefore same-site (api./app. under
# one registrable domain, or a same-origin reverse-proxy path), not
# "any two arbitrary domains" -- a genuinely cross-site deployment would
# need SameSite=None (plus Secure) instead, not attempted here.
# Registered BEFORE CORSMiddleware so CORSMiddleware ends up OUTERMOST
# (app.add_middleware always wraps around what's already there -- the
# LAST one registered is outermost). This still runs ahead of routing/
# dependency resolution either way, but CORS being outermost means its
# `send` wrapper is the one that ultimately emits the response, so an
# early 413 from this middleware still gets an
# Access-Control-Allow-Origin header attached on its way out -- with
# the order reversed, a cross-origin oversized-upload rejection would
# be invisible to the caller's JS (no CORS headers on a response two
# layers further in than CORSMiddleware), misreported by the frontend
# as a timeout/network error rather than the clean 413 it actually is.
app.add_middleware(
    RequestBodyLimitMiddleware, max_body_size=MAX_REQUEST_BODY_BYTES)

# Backlog Ticket 7 "Live-Besucherzähler" (2026-12-23): pure observe-and-
# pass-through, never produces an early response -- unlike the
# RequestBodyLimitMiddleware/CORSMiddleware pair above, its own
# position relative to them doesn't matter for correctness. Still
# placed BEFORE CORSMiddleware's own add_middleware call below, not
# after, so CORSMiddleware's "last registered = outermost" requirement
# (see its own comment) keeps holding regardless.
app.add_middleware(VisitorTrackingMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(mfa_router)
app.include_router(catalog_scan_router)
app.include_router(honeypot_router)
app.include_router(turnstile_router)

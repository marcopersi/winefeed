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

import auth_db
from admin import router as admin_router
from auth import router as auth_router
from catalog_scan import router as catalog_scan_router
from mfa import router as mfa_router
from routes import router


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


app = FastAPI(
    title="winefeed price API",
    version="1.0.0",
    docs_url="/v1/docs",
    redoc_url="/v1/redoc",
    openapi_url="/v1/openapi.json",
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

#!/usr/bin/env python3
"""Wine price search + chart API (MVP, read-only).

FastAPI backend reading the master SQLite DB in read-only mode. Endpoints
live under /v1 (see routes.py); this module only wires up the app itself.
"""
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from auth import router as auth_router
from routes import router

app = FastAPI(
    title="winefeed price API",
    version="1.0.0",
    docs_url="/v1/docs",
    redoc_url="/v1/redoc",
    openapi_url="/v1/openapi.json",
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
# without it, a browser on a different origin than the API (not the
# vite-dev-proxy case, but any real deployment) silently drops the
# Set-Cookie response header. Requires a concrete allow_origins list (never
# "*"), which CORS_ORIGINS already is.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(auth_router)

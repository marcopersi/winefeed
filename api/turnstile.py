"""Cloudflare Turnstile session-gate for anonymous `/v1/search` traffic
(Backlog Ticket 2 "Scraping/Bots so mühsam wie möglich machen" --
Turnstile sub-item, docs/backlog.md, "präzisiert 2026-12-23").

Explicitly NOT a challenge in front of every single `/search` call --
a Turnstile token is single-use and only valid for ~5 minutes, while
SearchPanel.jsx fires a debounced request on every settled keystroke,
automatically, with no form submit a human could gate. Realistic only
as a SESSION gate: an anonymous caller gets a free budget of
`_FREE_REQUESTS` searches within a `_WINDOW_SECONDS` rolling window;
once that budget is exhausted, the next `/search` call is refused with
428 ("Precondition Required") carrying a machine-readable
`{"detail": {"code": "turnstile_required", "site_key": ...}}` body
instead of the usual result set. The frontend renders the Turnstile
widget inline, the user solves it once, `POST /v1/turnstile/verify`
checks the resulting token against Cloudflare's own `siteverify` API
and, on success, RESETS this device's window -- buying another
`_FREE_REQUESTS`-request budget, not an unlimited bypass. A caller
that keeps going past the budget has to solve again every
`_FREE_REQUESTS` requests within the window; a paced scraper pays that
friction repeatedly, a real browsing session is expected to reach the
threshold rarely if ever (see `_WINDOW_SECONDS`'s own comment -- this
is a judgment call, not a figure measured against real traffic, and
should be revisited against production's `search_log` if it turns out
wrong).

This is explicitly an ESCALATION layer on top of ratelimit.py's own
Stufe 3.1 hard cutoff (docs/backlog.md's own wording), not a
replacement -- a burst within one session is still capped by
ratelimit.SEARCH's token bucket regardless of this module's own,
much longer window.

Logged-in callers (any role, not just admin) are exempt entirely --
"ohne Login" in the backlog text is the trigger condition; a session
with a real account already has a stronger identity than an IP-derived
device key, and this gate exists to push anonymous/bot traffic toward
either slowing down or logging in, not to annoy an authenticated user.

Keyed on net_identity.device_key, not the raw address -- same
dimension tarpit.py/ratelimit.py/honeypot.py already use, for the same
reason (IPv6 /64 collapse so a caller can't buy many independent
free-budgets by rotating within their own /64).

**Kill switch**: if `TURNSTILE_SECRET_KEY` is unset/empty (`ENABLED`
below is `False`), the gate is a permanent no-op -- every `/search`
call is allowed through regardless of count, and
`POST /turnstile/verify` answers 503. This is deliberate, not a bug:
docker-compose.yml does NOT use Compose's `${VAR:?...}` hard-fail form
for this one secret (unlike JWT_SECRET) specifically so operations can
disable this feature from `.env` alone (set it to empty, restart) with
no code change and no risk of locking everyone out of search if
Cloudflare's siteverify is ever unreachable for an extended time. A
missing secret is logged once, loudly, at import time so a genuinely
accidental omission is still visible in `docker compose logs api`.

`TURNSTILE_SITE_KEY` is NOT a secret (Cloudflare's own docs: it's
meant to be embedded in client-side HTML) -- returned directly in the
428 response body instead of hardcoded into the frontend bundle, so
the UI needs no build-time env var and a key rotation only touches
docker-compose.yml/`.env`, never a frontend rebuild.

Single uvicorn process in production, same caveat as every other
in-memory module here (tarpit.py/ratelimit.py/honeypot.py/
visitor_tracker.py): resets on every deploy/restart -- acceptable,
this is a friction layer, not an audit trail.
"""
import logging
import os
import threading
import time
from collections import deque

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import honeypot
import net_identity
import ratelimit
from auth import client_ip as _request_client_ip

router = APIRouter(prefix="/v1")

_logger = logging.getLogger(__name__)

SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")
SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "")
ENABLED = bool(SECRET_KEY)

if not ENABLED:
    _logger.warning(
        "turnstile: TURNSTILE_SECRET_KEY is unset -- the anonymous "
        "/search session-gate is DISABLED (every request is let "
        "through unconditionally). Set it in .env to enable.")

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_VERIFY_TIMEOUT_SECONDS = 5.0
# A real Cloudflare Turnstile token is a few hundred characters; this
# is a generous cap, not a measured exact length -- just enough to stop
# an attacker from pointing a multi-megabyte body at the outbound
# siteverify call this endpoint makes per request.
MAX_TOKEN_LENGTH = 4096

# 120 anonymous searches within 2h is a JUDGMENT CALL, not a measured
# figure (`advisor()` finding, 2026-12-26) -- tarpit.py's own module
# docstring only measured "the low dozens" within ONE 60s window for a
# fast, deliberate comparison session; debounced keystrokes behind that
# (SearchPanel.jsx fires on every settled one, roughly every letter
# typed while narrowing a name) could plausibly put a single real
# multi-wine research session in the same rough range over a longer
# stretch, shared per-IPv4 behind NAT on top of that. This window
# exists to catch a caller paced slowly enough to stay under
# ratelimit.SEARCH's own per-second bucket for hours on end, not to
# re-litigate that bucket's own, much shorter accounting -- if
# production's own `search_log` later shows real anonymous sessions
# approaching this threshold, raise it rather than treat a false
# positive here as acceptable collateral.
_WINDOW_SECONDS = 2 * 3600.0
_FREE_REQUESTS = 120
_SWEEP_INTERVAL_SECONDS = 300.0

_lock = threading.Lock()
_requests: dict[str, deque] = {}
_last_swept_at = 0.0


def _prune(timestamps: deque, now: float) -> None:
    while timestamps and now - timestamps[0] > _WINDOW_SECONDS:
        timestamps.popleft()


def _sweep_stale_locked(now: float) -> None:
    """Drop devices whose whole window has emptied -- same convention
    as tarpit.py's own sweep. Runs at most once per
    _SWEEP_INTERVAL_SECONDS, caller already holds _lock."""
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [device for device, ts in _requests.items()
              if not ts or now - ts[-1] > _WINDOW_SECONDS]
    for device in stale:
        del _requests[device]


def check_and_record(ip: str | None, now: float | None = None) -> bool:
    """Returns whether this request is allowed through. When allowed,
    it is recorded toward the device's rolling-window budget; when
    refused (budget exhausted), nothing is recorded -- a request that
    never happened shouldn't itself count toward the NEXT window once
    the caller eventually solves the challenge and this device's
    window is cleared.

    Disabled (``ENABLED`` is ``False``) or no usable IP: always allowed,
    same acceptance as tarpit.py/ratelimit.py for a caller with no
    identity to key on.

    ``now`` is injectable so tests can drive the window deterministically
    without real sleeping; real callers never pass it."""
    if not ENABLED or not ip:
        return True
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(ip)
    with _lock:
        _sweep_stale_locked(now)
        timestamps = _requests.setdefault(device, deque())
        _prune(timestamps, now)
        if len(timestamps) >= _FREE_REQUESTS:
            return False
        timestamps.append(now)
        return True


def clear(ip: str | None) -> None:
    """Reset `ip`'s device window -- called after a successful
    `/turnstile/verify`, buying the device another `_FREE_REQUESTS`
    budget (see module docstring: a solve resets the counter, it does
    not grant an unlimited or time-unbounded bypass)."""
    if not ip:
        return
    device = net_identity.device_key(ip)
    with _lock:
        _requests.pop(device, None)


async def verify_token(token: str, remote_ip: str | None) -> bool:
    """Checks `token` against Cloudflare's own siteverify endpoint.
    Returns whether Cloudflare reports it as valid. Raises
    ``httpx.HTTPError`` (timeouts included) on a network-level failure
    -- the caller (the /turnstile/verify route) decides what that
    means for its own response; this function does not itself fail
    "closed" or "open", it only reports what happened."""
    async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            SITEVERIFY_URL,
            data={
                "secret": SECRET_KEY,
                "response": token,
                **({"remoteip": remote_ip} if remote_ip else {}),
            },
        )
        resp.raise_for_status()
        return bool(resp.json().get("success"))


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak counts from one
    test into the next."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _requests.clear()
        _last_swept_at = 0.0


class TurnstileVerifyRequest(BaseModel):
    # Capped (review finding): this value goes straight into an
    # outbound POST to Cloudflare on every call -- bounding it here,
    # before that call is ever made, keeps an oversized body from
    # becoming part of the request this endpoint sends onward.
    token: str = Field(..., min_length=1, max_length=MAX_TOKEN_LENGTH)


class TurnstileVerifyResponse(BaseModel):
    cleared: bool


# Own rate-limit group, not routes.py's apply_rate_limit (review
# finding): this endpoint is unauthenticated and makes one outbound
# HTTP call to Cloudflare per hit, so it needs its own, much stricter
# budget than /search's -- a solve is at most a few per session, never
# a burst. Importing apply_rate_limit itself from routes.py here would
# also be circular (routes.py already imports this module for the
# gate dependency below).
VERIFY = ratelimit.RateLimitGroup("turnstile_verify", capacity=5,
                                   refill_per_second=1.0 / 60.0)


@router.post("/turnstile/verify", response_model=TurnstileVerifyResponse)
async def verify_turnstile(payload: TurnstileVerifyRequest,
                            request: Request) -> TurnstileVerifyResponse:
    """Checks a solved Turnstile token and, on success, resets the
    caller's own session-gate window (see ``clear``'s own docstring --
    this buys another ``_FREE_REQUESTS`` budget, not a permanent or
    unlimited bypass).

    Deliberately `async def` (same reasoning as honeypot.py's
    `wines_export` and routes.py's `apply_rate_limit`): this route
    makes a real outbound HTTP call per hit (`verify_token` below), and
    a flood of concurrent hits against a sync route would hold one of
    Starlette's shared threadpool slots each for the full duration of
    that call -- `async def` plus `httpx.AsyncClient` keeps every one
    of those calls off that pool, on the event loop instead.

    No `current_user`/admin-exemption dependency: anyone, logged in or
    not, may call this -- it only ever resets the CALLER's own device
    window, which is a no-op for a caller the gate never applies to in
    the first place (logged-in users are exempt entirely, see module
    docstring)."""
    ip = _request_client_ip(request)
    if honeypot.is_blocked(ip):
        raise HTTPException(403, "forbidden")
    if not ratelimit.allow(VERIFY, ip, None):
        raise HTTPException(
            429, "rate limit exceeded -- please slow down",
            headers={"Retry-After": "60"})
    if not ENABLED:
        # Kill-switch state (see module docstring) -- the gate itself
        # never fires while disabled, so a real client should never
        # reach this branch in practice; guarded anyway so a stray
        # call can't be mistaken for a successful clearance.
        raise HTTPException(503, "turnstile verification is not configured")
    try:
        ok = await verify_token(payload.token, ip)
    except httpx.HTTPError:
        # Explicit choice (review finding): fail CLOSED, not open --
        # a network blip between this server and Cloudflare must never
        # itself grant clearance. A real user can simply retry; this is
        # expected to be rare, not a routine state.
        _logger.warning("turnstile: siteverify call failed (network/timeout)")
        raise HTTPException(
            503, "turnstile verification temporarily unavailable") from None
    if not ok:
        raise HTTPException(400, "turnstile verification failed")
    clear(ip)
    return TurnstileVerifyResponse(cleared=True)

"""Honeypot trap (Backlog Ticket 2 "Scraping/Bots so mühsam wie möglich
machen" — Honeypot-Links sub-item, docs/backlog.md).

A single bait route, ``GET /v1/wines/export``, is linked from the
frontend only via a link no real visitor can see or reach
(``index.html``, ``display:none`` + ``tabindex="-1"``, outside React's
own root so it's never affected by client-side routing). A legitimate
browser user never navigates there; the only way to hit it is to
either ignore that CSS and inspect/follow the DOM directly (a
JS-executing scraper/headless browser) or parse the raw HTML and
follow every ``<a href>`` regardless of visibility (a non-JS text
crawler). Per docs/backlog.md's own honest assessment, this has LOW
value against the actual attacker this project cares most about (one
that calls /v1/* directly, having reverse-engineered the app's own
network traffic, and never parses an HTML page at all) — it only
catches a bot that both crawls broadly AND ignores this path having
been placed somewhere no human link ever points.

A hit is unambiguous: nothing legitimate ever requests this path, so
one request is enough to flag the caller, no threshold needed (unlike
tarpit.py/ratelimit.py, which both tolerate a free allowance first).

Block duration is deliberately NOT permanent (2026-12-24 design note,
`advisor()` finding before this was implemented): the 2026-12-22
decision to prefer tarpit.py's soft delay over a hard block was made
explicitly because of NAT/false-positive collateral risk on a shared
IP — a permanent hard-403 on one IPv4 would reintroduce exactly that
risk, and could even lock out this project's own maintainer (a smoke
test against production from their own address, or another session
hitting the same path by accident). ``_BLOCK_DURATION_SECONDS`` below
bounds the block to a few hours: "immediate flag" from the backlog
text is satisfied (blocked on the FIRST hit, no threshold), "block"
is time-limited rather than forever.

Device-level only, not subnet-level (same scoping decision tarpit.py's
own docstring makes for its own subnet gap): a rotator could evade
this by presenting a fresh device_key after tripping it once, but
blocking an entire shared subnet because of a single invisible-link
click would risk far more collateral than the narrow signal justifies
for this slice. Recorded as a known, accepted gap, not an oversight.

Single uvicorn process in production (same caveat as tarpit.py/
ratelimit.py/visitor_tracker.py): a plain in-process dict is the whole
picture, resets on every deploy/restart. A confirmed-bot event is
still durably visible afterwards via ``auth_db.honeypot_hits``
(admin-only log), even once the live in-memory block itself has
expired or been cleared by a restart.
"""
import threading
import time

from fastapi import APIRouter, Request, HTTPException

import auth_db
import net_identity
from auth import client_ip

router = APIRouter(prefix="/v1")

_BLOCK_DURATION_SECONDS = 4 * 3600  # 4 hours -- see module docstring
_SWEEP_INTERVAL_SECONDS = 300.0
# Defensive cap, same convention/reasoning as visitor_tracker.py's own
# _MAX_TRACKED_IPS -- a real flood of distinct device_keys all hitting
# this path within the block window is not expected in practice (the
# bait is only reachable by finding one specific, invisible link), but
# nothing here should be able to grow unbounded if it somehow happened.
_MAX_TRACKED = 50_000

_lock = threading.Lock()
_blocked_until: dict[str, float] = {}
_last_swept_at = 0.0


def record_hit(client_ip: str | None, now: float | None = None) -> bool:
    """Flag `client_ip`'s device as blocked for _BLOCK_DURATION_SECONDS
    from now. Returns whether this was a NEW block (the device wasn't
    already blocked) -- `advisor()` finding (2026-12-24): the bait
    route itself sits outside apply_rate_limit/apply_tarpit on purpose
    (see its own docstring), so nothing stops one client from looping
    on it; without this return value, every single repeat request
    would also write a honeypot_hits row, which could fill that table
    and contend the auth DB's write lock (shared with login) for no
    added signal once the device is already flagged. The caller only
    logs when this returns True.

    A caller with no usable IP is simply not flaggable, same
    acceptance as tarpit.py/ratelimit.py/visitor_tracker.py."""
    if not client_ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip)
    with _lock:
        _sweep_stale_locked(now)
        already_blocked = device in _blocked_until and now < _blocked_until[device]
        if device not in _blocked_until and len(_blocked_until) >= _MAX_TRACKED:
            oldest = min(_blocked_until, key=_blocked_until.get)
            del _blocked_until[oldest]
        _blocked_until[device] = now + _BLOCK_DURATION_SECONDS
        return not already_blocked


def is_blocked(client_ip: str | None, now: float | None = None) -> bool:
    """Whether `client_ip`'s device is currently within its block
    window. A caller with no usable IP is never blocked (nothing was
    ever recorded for it either)."""
    if not client_ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip)
    with _lock:
        until = _blocked_until.get(device)
        return until is not None and now < until


def _sweep_stale_locked(now: float) -> None:
    """Drop entries whose block has already expired. Without this the
    dict only grows -- an expired entry would otherwise stay forever.
    Runs at most once per _SWEEP_INTERVAL_SECONDS, caller holds _lock."""
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [device for device, until in _blocked_until.items()
             if now >= until]
    for device in stale:
        del _blocked_until[device]


@router.get("/wines/export")
def wines_export(request: Request):
    """The bait itself. Never reachable by a real visitor (see module
    docstring) -- any request here is, by definition, the thing this
    whole module exists to flag. Always 404s with no useful body, both
    to avoid leaking anything and as light camouflage (looks like a
    removed/never-shipped endpoint, not a trap).

    Deliberately NOT behind apply_rate_limit/apply_tarpit (routes.py):
    those exist to let a LEGITIMATE caller through up to some budget
    before acting -- there is no legitimate caller here at all, so
    every single hit must flag immediately, not be rate-limited into
    only flagging some of them.

    EXCEPT when Sec-Fetch-Site says the browser itself knows this
    wasn't same-origin navigation (`advisor()` finding, 2026-12-24):
    "any hit is a bot" is false on its own -- an `<img src="https://
    .../v1/wines/export">` (or any other cross-origin reference) planted
    on an unrelated page makes an innocent visitor's own browser issue
    this exact request, and `client_ip` would then be THEIR real
    address, not an attacker's. A modern browser sets
    `Sec-Fetch-Site: cross-site` for such a request; this project's own
    link is same-origin (served from index.html on this same site), so
    a real crawler/bot following EITHER this site's own link OR a
    planted cross-site one, is the only case Sec-Fetch-Site can't rule
    out (most non-browser HTTP clients send no Sec-Fetch-* headers at
    all) -- precisely the set this module exists to catch. Only the
    specific cross-site-image/cross-site-fetch false-positive case is
    excluded, not weakened for any legitimate bot path."""
    ip = client_ip(request)
    if request.headers.get("sec-fetch-site") != "cross-site" and record_hit(ip):
        try:
            # Same best-effort/try-except convention as routes.py's own
            # record_search/record_tarpit_hit calls -- logging must
            # never affect the response.
            auth_db.with_conn(
                lambda conn: auth_db.record_honeypot_hit(
                    conn, ip, request.url.path),
                busy_timeout_ms=200)
        except Exception:  # pylint: disable=broad-except
            pass
    raise HTTPException(404, "not found")


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak state from one
    test into the next."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _blocked_until.clear()
        _last_swept_at = 0.0

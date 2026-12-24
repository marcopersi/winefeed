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
from collections import OrderedDict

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
# OrderedDict, not a plain dict (review finding, 2026-12-24): neither
# dict below ever resets an already-present device's expiry (see
# _mark_locked), so insertion order == expiry order as long as entries
# are only ever appended, never reordered -- eviction can then just
# popitem(last=False) in O(1) instead of an O(n) min() scan over up to
# _MAX_TRACKED entries while holding _lock, which every concurrent
# /search and /prices request's own is_blocked call also needs.
_blocked_until: "OrderedDict[str, float]" = OrderedDict()
# Separate from _blocked_until (review finding, 2026-12-24): a
# Sec-Fetch-Site: cross-site hit is deliberately never enforced (see
# wines_export's own docstring for why), but it must still be LOGGED --
# otherwise a bot that learns of this exact header check could send it
# on every request and vanish from honeypot_hits entirely, not just
# dodge the block. Logging still needs the same first-hit-only
# throttle as enforcement does, just against its own independent
# "already logged in this window" state, so it can't be the same dict
# used for is_blocked.
_logged_until: "OrderedDict[str, float]" = OrderedDict()
_last_swept_at = 0.0


def _mark_locked(store: "OrderedDict[str, float]", device: str, now: float) -> bool:
    """Shared by record_hit/_should_log below: True + inserts/refreshes
    `device` in `store` only if it wasn't already present with a
    not-yet-expired entry; caller holds _lock. A repeat hit does not
    push an already-active entry's expiry further out -- see
    record_hit's own docstring for why."""
    if device in store and now < store[device]:
        return False
    if device not in store and len(store) >= _MAX_TRACKED:
        store.popitem(last=False)
    store[device] = now + _BLOCK_DURATION_SECONDS
    # move_to_end: a device whose PRIOR entry already expired keeps its
    # old (earlier) dict position otherwise -- insertion order must
    # track expiry order for the O(1) eviction above to evict the
    # actually-soonest-to-expire entry, not an arbitrary one.
    store.move_to_end(device)
    return True


def record_hit(client_ip: str | None, now: float | None = None) -> bool:
    """Flag `client_ip`'s device as blocked for _BLOCK_DURATION_SECONDS
    from now, UNLESS it is already blocked -- a repeat hit from an
    already-blocked device does not push the expiry further out
    (review finding, 2026-12-24: the module docstring and docs/
    backlog.md both say this block must be time-limited, not
    permanent; resetting on every repeat hit would let a device that
    simply keeps re-visiting the bait -- part of a normal recrawl
    cycle, say -- stay blocked indefinitely, exactly the permanent-
    hard-block outcome this design explicitly rejected).

    Returns whether this was a NEW block (the device wasn't already
    blocked) -- the caller (wines_export below) uses this to decide
    whether to write a honeypot_hits row at all, so a device looping
    on the bait while already blocked doesn't also re-log on every
    repeat.

    A caller with no usable IP is simply not flaggable, same
    acceptance as tarpit.py/ratelimit.py/visitor_tracker.py."""
    if not client_ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip)
    with _lock:
        _sweep_stale_locked(now)
        return _mark_locked(_blocked_until, device, now)


def _should_log(client_ip: str | None, now: float | None = None) -> bool:
    """Same first-hit-only throttle as record_hit, but against the
    independent _logged_until store -- used by wines_export for a
    Sec-Fetch-Site: cross-site hit, which is logged but never enforced
    (see that function's own docstring)."""
    if not client_ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip)
    with _lock:
        _sweep_stale_locked(now)
        return _mark_locked(_logged_until, device, now)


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
    """Drop entries whose block has already expired, from both stores.
    Without this they only grow -- an expired entry would otherwise
    stay forever. Runs at most once per _SWEEP_INTERVAL_SECONDS, caller
    holds _lock."""
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    for store in (_blocked_until, _logged_until):
        stale = [device for device, until in store.items() if now >= until]
        for device in stale:
            del store[device]


@router.get("/wines/export", include_in_schema=False)
def wines_export(request: Request):
    """The bait itself. Never reachable by a real visitor (see module
    docstring) -- any request here is, by definition, the thing this
    whole module exists to flag. Always 404s with no useful body, both
    to avoid leaking anything and as light camouflage (looks like a
    removed/never-shipped endpoint, not a trap). `include_in_schema=
    False` (review finding, 2026-12-24): without it, enabling API docs
    (API_DOCS_ENABLED, main.py) would list this exact path AND this
    whole docstring in /v1/openapi.json -- handing any bot the trap's
    existence and its own bypass condition below.

    Deliberately NOT behind apply_rate_limit/apply_tarpit (routes.py):
    those exist to let a LEGITIMATE caller through up to some budget
    before acting -- there is no legitimate caller here at all, so
    every single hit must flag immediately, not be rate-limited into
    only flagging some of them.

    The actual BLOCK is skipped when Sec-Fetch-Site says the browser
    itself knows this wasn't same-origin navigation (`advisor()`
    finding, 2026-12-24, refined after a review finding): "any hit is
    a bot" is false on its own -- an `<img src="https://.../v1/wines/
    export">` (or any other cross-origin reference) planted on an
    unrelated page makes an innocent visitor's own browser issue this
    exact request, and `client_ip` would then be THEIR real address,
    not an attacker's. A modern browser sets `Sec-Fetch-Site: cross-
    site` for such a request; this project's own link is same-origin
    (served from index.html on this same site). The HIT IS STILL
    LOGGED regardless of this header (review finding: the header is
    entirely client-supplied, so a bot that learns of this check could
    otherwise send it on every request and evade detection outright,
    not just the narrow false-positive case the header exists to rule
    out) -- only the enforcement (the 403 on later requests) is
    skipped, not the visibility."""
    ip = client_ip(request)
    if request.headers.get("sec-fetch-site") == "cross-site":
        should_log = _should_log(ip)
    else:
        should_log = record_hit(ip)
    if should_log:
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
        _logged_until.clear()
        _last_swept_at = 0.0

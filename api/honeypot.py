"""Honeypot trap (Backlog Ticket 2 "Scraping/Bots so mühsam wie möglich
machen" — Honeypot-Links sub-item, docs/backlog.md).

A single bait path, ``/v1/wines/export`` (registered for several HTTP
methods, all treated identically -- see wines_export's own docstring),
is linked from the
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

A `Sec-Fetch-Site`-based exemption for a cross-site reference (e.g. an
`<img src="https://.../v1/wines/export">` planted on an unrelated page,
which would otherwise make an innocent visitor's own browser trip this
and get THEIR IP blocked) was considered and deliberately dropped
(review findings, 2026-12-24): the header is entirely client-supplied,
so any bot that learned of the check could just always send it and
never actually get blocked -- defeating the one thing this module
exists to do; and plenty of legitimate traffic (older/non-Chromium
browsers, most non-browser HTTP clients, some native-app webviews)
never sends the header at all, so it wouldn't even reliably protect
the case it was added for. A plain, unconditional block is the more
honest tradeoff: the narrow cross-site-embed scenario above is an
accepted, documented gap (see block duration below for why its blast
radius is already bounded), not a solved one.

Block duration is deliberately NOT permanent (2026-12-24 design note):
the 2026-12-22 decision to prefer tarpit.py's soft delay over a hard
block was made explicitly because of NAT/false-positive collateral
risk on a shared IP (which also covers the cross-site-embed gap just
above) — a permanent hard-403 on one IPv4 would reintroduce exactly
that risk, and could even lock out this project's own maintainer (a
smoke test against production from their own address, or another
session hitting the same path by accident). ``_BLOCK_DURATION_SECONDS``
below bounds the block to a few hours: "immediate flag" from the
backlog text is satisfied (blocked on the FIRST hit, no threshold),
"block" is time-limited rather than forever.

Device-level only, not subnet-level (same scoping decision tarpit.py's
own docstring makes for its own subnet gap): a rotator could evade
this by presenting a fresh device_key after tripping it once, but
blocking an entire shared subnet because of a single invisible-link
click would risk far more collateral than the narrow signal justifies
for this slice. Recorded as a known, accepted gap, not an oversight.

Enforced only where routes.py's apply_rate_limit/apply_tarpit
dependencies already gate (today: /search and /prices) -- NOT on
every public GET route (e.g. /stats, /wines/top, /analytics/*,
/wines/{id}/vintages, /wines/{id}/forecast have neither dependency
today, honeypot or otherwise). A flagged device can still reach those.
Widening coverage would mean adding real rate-limiting to routes that
don't have any today, independent of this feature -- tracked as
possible future work, deliberately out of scope for this slice rather
than silently expanding it here.

Single uvicorn process in production (same caveat as tarpit.py/
ratelimit.py/visitor_tracker.py): a plain in-process dict is the whole
picture, resets on every deploy/restart. A confirmed-bot event is
also best-effort logged to ``auth_db.honeypot_hits`` (admin-only log,
same try/except-and-move-on convention as every other caller of
auth_db.with_conn in this codebase) -- usually still there after the
live in-memory block expires or is cleared by a restart, but, like
every other log table here, not a guaranteed-delivery audit trail: a
contended write can be silently dropped, and (since only the FIRST hit
in a block window logs at all) isn't retried on the next repeat hit.
"""
import asyncio
import threading
import time
from collections import OrderedDict

from fastapi import APIRouter, Depends, Request, HTTPException

import auth_db
import net_identity
from auth import client_ip as _request_client_ip
from auth import get_current_user_optional

router = APIRouter(prefix="/v1")

# Duplicated from routes.py's own _is_admin (not imported: routes.py
# already imports this module, so importing back would be circular).
def _is_admin(current_user) -> bool:
    return bool(current_user and current_user["role"] == "admin")

_BLOCK_DURATION_SECONDS = 4 * 3600  # 4 hours -- see module docstring
_SWEEP_INTERVAL_SECONDS = 300.0
# Defensive cap, same convention/reasoning as visitor_tracker.py's own
# _MAX_TRACKED_IPS -- a real flood of distinct device_keys all hitting
# this path within the block window is not expected in practice (the
# bait is only reachable by finding one specific, invisible link), but
# nothing here should be able to grow unbounded if it somehow happened.
_MAX_TRACKED = 50_000

_lock = threading.Lock()
# OrderedDict, not a plain dict: record_hit never resets an
# already-blocked device's expiry (see its own docstring), so
# insertion order == expiry order as long as entries are only ever
# appended, never reordered -- eviction can then just
# popitem(last=False) in O(1) instead of an O(n) min() scan over up to
# _MAX_TRACKED entries while holding _lock, which every concurrent
# /search and /prices request's own is_blocked call also needs.
_blocked_until: "OrderedDict[str, float]" = OrderedDict()
_last_swept_at = 0.0


def record_hit(ip: str | None, now: float | None = None) -> bool:
    """Flag `ip`'s device as blocked for _BLOCK_DURATION_SECONDS from
    now, UNLESS it is already blocked -- a repeat hit from an
    already-blocked device does not push the expiry further out (the
    module docstring and docs/backlog.md both say this block must be
    time-limited, not permanent; resetting on every repeat hit would
    let a device that simply keeps re-visiting the bait -- part of a
    normal recrawl cycle, say -- stay blocked indefinitely, exactly
    the permanent-hard-block outcome this design explicitly rejected).

    Returns whether this was a NEW block (the device wasn't already
    blocked) -- the caller (wines_export below) uses this to decide
    whether to write a honeypot_hits row at all, so a device looping
    on the bait while already blocked doesn't also re-log on every
    repeat.

    A caller with no usable IP is simply not flaggable, same
    acceptance as tarpit.py/ratelimit.py/visitor_tracker.py.

    Parameter named `ip`, not `client_ip` (review finding, 2026-12-24):
    `client_ip` would shadow this module's own `_request_client_ip`
    import inside this function's scope -- not live today since
    nothing here calls it, but a latent footgun for whoever edits this
    next."""
    if not ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(ip)
    with _lock:
        _sweep_stale_locked(now)
        if device in _blocked_until and now < _blocked_until[device]:
            return False
        if device not in _blocked_until and len(_blocked_until) >= _MAX_TRACKED:
            _blocked_until.popitem(last=False)
        _blocked_until[device] = now + _BLOCK_DURATION_SECONDS
        # move_to_end: a device whose PRIOR block already expired keeps
        # its old (earlier) dict position otherwise -- insertion order
        # must track expiry order for the O(1) eviction above to evict
        # the actually-soonest-to-expire entry, not an arbitrary one.
        _blocked_until.move_to_end(device)
        return True


def is_blocked(ip: str | None, now: float | None = None) -> bool:
    """Whether `ip`'s device is currently within its block window. A
    caller with no usable IP is never blocked (nothing was ever
    recorded for it either)."""
    if not ip:
        return False
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(ip)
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


@router.api_route(
    "/wines/export",
    methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    include_in_schema=False)
@router.api_route(
    # Same path with a trailing slash (review finding, 2026-12-24):
    # Starlette's default redirect_slashes=True 307-redirects THIS path
    # (registered without one) to itself, while a genuinely unmapped
    # path never redirects, just 404s either way -- that redirect would
    # itself be a signature singling this path out for a bot that tries
    # both forms. Registering the slash variant too makes it 404
    # directly, same as the no-slash form, instead of redirecting.
    "/wines/export/",
    methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    include_in_schema=False)
async def wines_export(request: Request,
                        current_user=Depends(get_current_user_optional)):
    """The bait itself. Never reachable by a real visitor (see module
    docstring) -- any request here is, by definition, the thing this
    whole module exists to flag. `include_in_schema=False` (review
    finding, 2026-12-24): without it, enabling API docs
    (API_DOCS_ENABLED, main.py) would list this exact path AND this
    whole docstring in /v1/openapi.json -- handing any bot the trap's
    existence.

    Deliberately NOT behind apply_rate_limit/apply_tarpit (routes.py):
    those exist to let a LEGITIMATE caller through up to some budget
    before acting -- there is no legitimate caller here at all, so
    every single hit must flag immediately, not be rate-limited into
    only flagging some of them.

    `async def`, not a plain sync `def` (review finding, 2026-12-24,
    same reasoning as apply_rate_limit's own docstring on why IT is
    `async def`): a sync route handler is dispatched through
    Starlette's shared, fixed-size threadpool, same as every other sync
    route in this app (search/prices included) -- since this route is
    deliberately open to anyone with the URL and NOT behind
    apply_rate_limit/apply_tarpit, a flood of concurrent hits here
    could exhaust that shared pool and stall every sync route for
    everyone else, a self-inflicted DoS through the very endpoint
    meant to catch bots. Being async keeps it off that pool; the one
    blocking call inside (the DB write below) is offloaded via
    `asyncio.to_thread`, same fix apply_tarpit already uses for its own
    blocking write, so it doesn't block the event loop either.

    Registered for several methods, not just GET (review finding,
    2026-12-24): a route registered GET-only 405s (with an `Allow:
    GET` header) for any other method, while a genuinely unmapped path
    404s regardless of method -- that 405 would itself be a signature
    distinguishing this path from a real unmapped one, for a bot that
    probes with more than GET. Every method here hits the same code
    below and gets the same 404.

    Admin is exempt from being flagged/logged (review finding,
    2026-12-24, mirrors apply_rate_limit/apply_tarpit's own _is_admin
    exemption in routes.py): without this, the site owner opening this
    exact invisible link themselves -- curiosity, view-source, a manual
    check while logged in -- would write a false "confirmed bot" row
    into honeypot_hits for their own address, even though the block
    this writes is never enforced against an admin anyway (same
    exemption, routes.py). Still 404s either way -- only the
    flag/log is skipped, never the camouflage.

    The 404's detail text is `"Not Found"` (capitalized), not e.g. "not
    found" or no detail at all (review finding, 2026-12-24): this app's
    FastAPI instance renders EVERY HTTPException -- including the one
    Starlette itself raises internally for a route that matches
    nothing -- as JSON `{"detail": "..."}` (verified directly: a
    genuinely unmapped path here returns `{"detail": "Not Found"}`,
    not Starlette's bare-Starlette plain-text default). Any other
    detail text, or a bodyless Response instead, would make this
    path's 404 trivially distinguishable from a real unmapped path's,
    handing a bot a reliable signature for exactly this trap."""
    if not _is_admin(current_user):
        ip = _request_client_ip(request)
        if record_hit(ip):
            try:
                # Same best-effort/try-except convention as routes.py's
                # own record_search/record_tarpit_hit calls -- logging
                # must never affect the response. to_thread offloads it,
                # same fix as apply_tarpit's own blocking write (see the
                # docstring above for why this route is async at all).
                await asyncio.to_thread(
                    auth_db.with_conn,
                    lambda conn: auth_db.record_honeypot_hit(
                        conn, ip, request.url.path),
                    busy_timeout_ms=200)
            except Exception:  # pylint: disable=broad-except
                pass
    raise HTTPException(404, "Not Found")


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak state from one
    test into the next."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _blocked_until.clear()
        _last_swept_at = 0.0

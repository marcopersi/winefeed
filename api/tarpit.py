"""Progressive response-delay throttle ("Teergrube") for the two
endpoints the 2026-12-22 external report named as scrape-worthy
(/v1/search's lot_count, /v1/wines/{id}/prices's price series).

Deliberately NOT a hard rate limit itself -- THIS module only slows a
non-admin caller down once their own request count, across both
endpoints combined, crosses a threshold in a short sliding window --
capped at a few seconds, never a hard block. A false positive (a real
visitor who happens to browse quickly) just waits a bit longer; this
module alone never refuses anyone outright. That asymmetry is
deliberate: see the rejected "ZIP-Bombe"/active-countermeasure ideas in
docs/data-api-security-plan.md's review log (2026-12-22), both
discarded for collateral-damage risk against a visitor the heuristic
misidentifies.

Stufe 3.1/3.2 (ratelimit.py, 2026-12-23, Backlog Ticket 2) is the
separate, now-implemented hard cutoff this module's own docstring used
to describe as still-open -- it runs BEFORE this one (see routes.py's
apply_rate_limit/apply_tarpit declaration order) and rejects outright
once a caller's burst budget is actually exhausted, which this
module's soft delay alone cannot do (a 70-concurrent burst from one IP
still saturated the 2-core production server's CPU even after this
tarpit existed, since it only slows each response down, never refuses
one -- see ratelimit.py's own module docstring).

Single uvicorn process in production (deploy/Dockerfile.api has no
--workers flag) -- a plain in-process dict is the whole picture, no
shared store needed. If that ever changes (multiple workers/replicas),
this needs a shared backend (Redis, or auth_db) instead -- each
process would otherwise track its own, smaller count.

Keyed on net_identity.device_key, not the raw address (Backlog Ticket 2
"Fuzzy-IP/Subnetz-Tracking", 2026-12-23, same change as ratelimit.py's
own device dimension) -- IPv4 unchanged, IPv6 collapsed to its /64 so a
caller rotating addresses within their own /64 can't spend many
independent soft-delay windows for free. Deliberately NOT extended with
a subnet-level dimension the way ratelimit.py was: a rotator spread
across many distinct device_keys in one subnet still never accumulates
a shared delay count here, only ratelimit.py's hard subnet bucket
actually sees that aggregate. Recorded as a known, accepted gap (see
ratelimit.py's own module docstring) rather than folded into this
module to keep that change reviewable on its own.
"""

import threading
import time
from collections import deque

import net_identity

_WINDOW_SECONDS = 60.0
# A real browsing session can legitimately burst well past a small
# number: SearchPanel.jsx's query box debounces at 300ms but still
# fires a few /search calls while a name settles, selecting a wine
# fires one /vintages + one /prices call, and multi-selecting several
# vintage chips fires one /prices call PER chip in parallel (Promise.
# all) -- comparing a handful of wines inside one minute easily reaches
# the low dozens. 60 is comfortably above that, while the 2026-12-22
# external report's ~150-request harvest still gets heavily throttled
# (90 requests over threshold -> the 8s cap after the first 16 of
# them, ~10 extra minutes added to the scrape).
_FREE_REQUESTS = 60
_DELAY_STEP_SECONDS = 0.5
_MAX_DELAY_SECONDS = 8.0
_SWEEP_INTERVAL_SECONDS = 300.0

_lock = threading.Lock()
_requests: dict[str, deque] = {}
_last_swept_at = 0.0


def _prune(timestamps: deque, now: float) -> None:
    while timestamps and now - timestamps[0] > _WINDOW_SECONDS:
        timestamps.popleft()


def _sweep_stale_locked(now: float) -> None:
    """Drop IPs whose whole window has expired. Without this the dict
    only grows -- an IP's deque empties out as its requests age past
    the window, but the key itself would stay forever. Runs at most
    once per _SWEEP_INTERVAL_SECONDS, caller already holds _lock."""
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [ip for ip, ts in _requests.items()
             if not ts or now - ts[-1] > _WINDOW_SECONDS]
    for ip in stale:
        del _requests[ip]


def delay_for(client_ip: str | None, now: float | None = None) -> float:
    """Record one request for ``client_ip`` and return the delay (in
    seconds) the caller should sleep before responding -- 0.0 below the
    free threshold or without a usable IP. ``now`` is injectable so
    tests can drive the sliding window without real sleeping; real
    callers never pass it."""
    if not client_ip:
        return 0.0
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip)
    with _lock:
        _sweep_stale_locked(now)
        timestamps = _requests.setdefault(device, deque())
        _prune(timestamps, now)
        timestamps.append(now)
        count = len(timestamps)
    if count <= _FREE_REQUESTS:
        return 0.0
    over = count - _FREE_REQUESTS
    return min(over * _DELAY_STEP_SECONDS, _MAX_DELAY_SECONDS)


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak counts from one
    test into the next."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _requests.clear()
        _last_swept_at = 0.0

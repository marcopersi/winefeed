"""Progressive response-delay throttle ("Teergrube") for the two
endpoints the 2026-12-22 external report named as scrape-worthy
(/v1/search's lot_count, /v1/wines/{id}/prices's price series).

Deliberately NOT a hard rate limit -- Stufe 3.1 in
docs/data-api-security-plan.md (a token-bucket cutoff) is a separate,
still-open item. This only slows a non-admin caller down once their
own request count, across both endpoints combined, crosses a
threshold in a short sliding window -- capped at a few seconds, never
a hard block. A false positive (a real visitor who happens to browse
quickly) just waits a bit longer; nobody is ever refused outright.
That asymmetry is deliberate: see the rejected "ZIP-Bombe"/active-
countermeasure ideas in docs/data-api-security-plan.md's review log
(2026-12-22), both discarded for collateral-damage risk against a
visitor the heuristic misidentifies.

Single uvicorn process in production (deploy/Dockerfile.api has no
--workers flag) -- a plain in-process dict is the whole picture, no
shared store needed. If that ever changes (multiple workers/replicas),
this needs a shared backend (Redis, or auth_db) instead -- each
process would otherwise track its own, smaller count.
"""

import threading
import time
from collections import deque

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
    with _lock:
        _sweep_stale_locked(now)
        timestamps = _requests.setdefault(client_ip, deque())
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

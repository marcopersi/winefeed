"""Hard per-request cutoff ("Stufe 3.1/3.2", docs/data-api-security-plan.md)
for the public read endpoints /search and /wines/{id}/prices -- a classic
token bucket, checked (and consumed) in TWO independent dimensions before a
request is allowed to proceed: per client IP (always) and per logged-in
user id ("Key" -- D3's "no public API-key product, the login session IS
the key" decision), when one is known. Either dimension running dry is a
429, not a delay -- Stufe 3.5's tarpit.py already owns "slow them down";
this module owns "refuse outright" once a dimension's burst budget is
actually exhausted, which a soft delay alone cannot do (Ticket 6: a
70-concurrent burst from ONE IP saturates the production server's 2 real
cores regardless of how politely each individual response is queued).

client_ip() (auth.py) is safe to key a hard reject on in THIS deployment:
deploy/Caddyfile only trusts CF-Connecting-IP from cloudflared's own
pinned compose address and overwrites X-Forwarded-For with that resolved
value before forwarding to the api container; deploy/Dockerfile.api's
`--forwarded-allow-ips` then pins uvicorn to trust only Caddy's address.
A client-supplied X-Forwarded-For is discarded at the first hop, never
reaches here -- confirmed by reading that chain, not assumed.

Capacities (burst) and refill rates (sustained) are deliberately picked,
not guessed -- but the "soft before hard" guarantee below only holds for
SUSTAINED rate, not for a true concurrent burst, and that split is
intentional, not an oversight (a reviewer flagged the module docstring
for overclaiming this before 2026-12-23's fix -- it used to read as an
unqualified "never fires first"):
- Sustained: tarpit's blended free rate is 60 requests/60s across
  /search+/prices COMBINED -- both groups here refill at or above that
  per-GROUP rate on their own, so a caller who is paced like a real
  browsing session (the common case) never sees a 429 from THIS module
  before tarpit's own soft delay would already apply.
- Burst: SEARCH's capacity (10) and PRICES' (15) are each far BELOW
  tarpit's own 60-request burst allowance, on purpose -- a true
  concurrent flood (Ticket 6's 20/70-concurrent repro: many requests
  arriving at once, not paced) is exactly what this module exists to
  refuse outright before tarpit's sliding window even has a chance to
  start delaying it. The burst ceilings are sized against Ticket 6's own
  real measurements: SEARCH+PRICES combined (worst case, one IP
  flooding both at once) tops out at a number this project has ACTUALLY
  load-tested as fine post-GIL-fix (20 concurrent -> /v1/stats ~0.35s, no
  stall) rather than a guessed number -- see the real --cpus=2 Docker
  repro in docs/data-api-security-plan.md's review log for this slice.

Deliberately per-exact-IP, not per-/64-subnet for IPv6 or per-/24 for
IPv4 -- that coarser aggregation is its own, separate backlog item
("Fuzzy-IP/Subnetz-Tracking", docs/backlog.md Ticket 2) with its own
false-positive tradeoffs (shared NAT/corporate ranges), deliberately not
folded into this slice.

Single uvicorn process in production, same caveat as tarpit.py: a plain
in-process dict is the whole picture today; a future multi-worker/
multi-replica deployment would need a shared backend (Redis, or auth_db)
instead, since each process would otherwise track its own, smaller
budget.
"""

import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    """One (group, identity) pair's remaining budget as of `updated_at`
    -- refilled lazily on the next `allow()` call that touches it, see
    `_get_refilled_locked`, not on a background timer."""
    tokens: float
    updated_at: float


@dataclass(frozen=True)
class RateLimitGroup:
    """A named bucket shape (burst `capacity`, sustained
    `refill_per_second`) -- /search and /prices each get their own, see
    SEARCH/PRICES below."""
    name: str
    capacity: float
    refill_per_second: float


# /search is the name->id oracle (sec-plan Established Facts, §2) a
# scraper would use to enumerate every wine; /prices needs a wine_id
# already in hand, hence the looser budget (Stufe 3.2's own AC: /search
# blocks at a lower rate than /prices). See this module's docstring for
# how both numbers were chosen.
SEARCH = RateLimitGroup("search", capacity=10, refill_per_second=1.0)
PRICES = RateLimitGroup("prices", capacity=15, refill_per_second=1.5)

# A bucket sits at (or near) full capacity long before this -- purely to
# bound the dict's size, same convention as tarpit.py's own sweep.
_IDLE_SECONDS = 600.0
_SWEEP_INTERVAL_SECONDS = 300.0

_lock = threading.Lock()
_buckets: dict[tuple[str, str], _Bucket] = {}
_last_swept_at = 0.0


def _sweep_stale_locked(now: float) -> None:
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [key for key, bucket in _buckets.items()
              if now - bucket.updated_at > _IDLE_SECONDS]
    for key in stale:
        del _buckets[key]


def _get_refilled_locked(key: tuple[str, str], group: RateLimitGroup,
                          now: float) -> _Bucket:
    bucket = _buckets.get(key)
    if bucket is None:
        bucket = _Bucket(tokens=group.capacity, updated_at=now)
        _buckets[key] = bucket
        return bucket
    elapsed = now - bucket.updated_at
    bucket.tokens = min(group.capacity,
                         bucket.tokens + elapsed * group.refill_per_second)
    bucket.updated_at = now
    return bucket


def allow(group: RateLimitGroup, client_ip: str | None,
          user_id: int | None, now: float | None = None) -> bool:
    """True iff BOTH the IP bucket and (if `user_id` is given) the Key
    bucket for `group` still have a token -- and if so, consumes one
    from each. Consuming only when BOTH dimensions allow means a
    request refused on one dimension never also drains the other's
    budget for a call that never goes through anyway (so "a Key behind
    rotating IPs" and "an IP running many Keys" each still hit their own
    independent ceiling, per 3.1's own AC, without either dimension's
    counter being thrown off by the other's rejections).

    Without a usable IP (``client_ip`` is ``None`` -- see auth.py's
    ``client_ip()`` docstring for when that happens) there's nothing to
    key the IP bucket on; a request with no IP AND no ``user_id`` is
    allowed outright, same "can't rate-limit an identity we don't have"
    acceptance as tarpit.py's own ``delay_for(None, ...)``.

    ``now`` is injectable so tests can drive the bucket deterministically
    without real sleeping; real callers never pass it."""
    if now is None:
        now = time.monotonic()
    with _lock:
        _sweep_stale_locked(now)
        buckets = []
        if client_ip:
            buckets.append(
                _get_refilled_locked((group.name, f"ip:{client_ip}"),
                                      group, now))
        if user_id is not None:
            buckets.append(
                _get_refilled_locked((group.name, f"user:{user_id}"),
                                      group, now))
        if not buckets:
            return True
        if any(bucket.tokens < 1.0 for bucket in buckets):
            return False
        for bucket in buckets:
            bucket.tokens -= 1.0
        return True


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak counts from one
    test into the next, same convention as tarpit.py's own
    ``_reset_for_tests``."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _buckets.clear()
        _last_swept_at = 0.0

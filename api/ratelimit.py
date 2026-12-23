"""Hard per-request cutoff ("Stufe 3.1/3.2", docs/data-api-security-plan.md)
for the public read endpoints /search and /wines/{id}/prices -- a classic
token bucket, checked (and consumed) in up to THREE independent dimensions
before a request is allowed to proceed: per caller device (always, see
net_identity.device_key), per subnet (always, see net_identity.subnet_key),
and per logged-in user id ("Key" -- D3's "no public API-key product, the
login session IS the key" decision), when one is known. Any dimension
running dry is a 429, not a delay -- Stufe 3.5's tarpit.py already owns
"slow them down"; this module owns "refuse outright" once a dimension's
burst budget is actually exhausted, which a soft delay alone cannot do
(Ticket 6: a 70-concurrent burst from ONE IP saturates the production
server's 2 real cores regardless of how politely each individual response
is queued).

client_ip() (auth.py) is safe to key a hard reject on in THIS deployment:
deploy/Caddyfile only trusts CF-Connecting-IP from cloudflared's own
pinned compose address and overwrites X-Forwarded-For with that resolved
value before forwarding to the api container; deploy/Dockerfile.api's
`--forwarded-allow-ips` then pins uvicorn to trust only Caddy's address.
A client-supplied X-Forwarded-For is discarded at the first hop, never
reaches here -- confirmed by reading that chain, not assumed.

Capacities (burst) and refill rates (sustained) are deliberately picked,
not guessed -- but the "soft before hard" guarantee below only holds for
SUSTAINED rate on the device dimension, not for a true concurrent burst
and not for the subnet dimension (a busy, legitimately shared subnet can
now 429 a well-paced individual caller before tarpit's own delay would
ever kick in for them personally -- see "Fuzzy-IP/Subnetz-Tracking"
below), and that split is intentional, not an oversight (a reviewer
flagged the module docstring for overclaiming this before 2026-12-23's
fix -- it used to read as an unqualified "never fires first"):
- Sustained: tarpit's blended free rate is 60 requests/60s across
  /search+/prices COMBINED -- both groups here refill at or above that
  per-GROUP rate on their own DEVICE dimension, so a caller who is paced
  like a real browsing session (the common case) never sees a 429 from
  THIS module's device bucket before tarpit's own soft delay would
  already apply to them personally.
- Burst: SEARCH's device capacity (10) and PRICES' (15) are each far
  BELOW tarpit's own 60-request burst allowance, on purpose -- a true
  concurrent flood (Ticket 6's 20/70-concurrent repro: many requests
  arriving at once, not paced) is exactly what this module exists to
  refuse outright before tarpit's sliding window even has a chance to
  start delaying it. The burst ceilings are sized against Ticket 6's own
  real measurements: SEARCH+PRICES combined (worst case, one device
  flooding both at once) tops out at a number this project has ACTUALLY
  load-tested as fine post-GIL-fix (20 concurrent -> /v1/stats ~0.35s, no
  stall) rather than a guessed number -- see the real --cpus=2 Docker
  repro in docs/data-api-security-plan.md's review log for this slice.

Fuzzy-IP/Subnetz-Tracking (Backlog Ticket 2, 2026-12-23): the device
dimension above is keyed on net_identity.device_key, not the raw address
-- IPv4 unchanged (one address is one device), IPv6 collapsed to its /64
(a single real device/session commonly owns its whole /64; keying on the
exact address would let one caller spend many independent per-device
budgets for free by just rotating within their own /64). On TOP of the
device dimension, every request also spends from a SUBNET bucket keyed on
net_identity.subnet_key (/24 IPv4, /48 IPv6) -- this is what actually
stops a rotating address pool (e.g. residential-proxy abuse) spread
across many *distinct* device_keys within one subnet, which the device
dimension alone cannot see (each individual address would stay well
under its own device budget).

Subnet capacity/refill are exactly 1x the device dimension's own numbers
for each group -- i.e. a whole subnet shares ONE device's worth of
budget, no more -- and that number came from measuring, not guessing. A
looser 2x multiplier was tried FIRST (giving SEARCH a 20-admitted subnet
ceiling, PRICES 30, 50 combined): a real --cpus=2 Docker load test, built
from this exact code, fired 100 concurrent requests from 100 distinct
fake IPs in one /24 (40 /search + 60 /prices, well over both subnet
ceilings) while a SEPARATE thread polled /v1/stats every 0.5s for the
whole burst (not just once before it started, which had earlier hidden
the problem). Exact admission counts matched the ceilings (20 search,
30 prices let through, the rest 429), but /v1/stats -- a route this
flood has nothing to do with -- spiked to 4.2-4.5s during the burst
twice in a row, far past the ~0.3s Ticket 6 already proved fine. Cause:
the 20+30=50 concurrently admitted sync handlers exceed anyio's default
40-thread pool (api/routes.py's `/v1/stats` is also a sync `def`,
dispatched through that same shared pool), so unrelated requests queue
behind the flood for a thread. Dropping the multiplier to 1x (10+15=25
combined, the exact number Stufe 3.1's own already-proven-safe
combined-device worst case used) and re-running the identical test
(same code, same /24, scaled-down 30 /search + 45 /prices) brought the
worst /v1/stats sample back down to 0.09-0.26s across three repeated
runs, with the refusal log line (below) showing up in `docker logs`
exactly once per group as expected. This means the subnet bucket today
gives a shared subnet NO extra headroom over a single device -- ONE
caller alone can spend an entire subnet's shared budget by itself
(capacity/refill are identical for both dimensions at 1x), leaving
literally zero of it for any other genuinely distinct real user behind
the same NAT until the next refill tick, not merely "splitting" it
between a few of them. That tradeoff is accepted, not hidden: Ticket
4's GET /v1/admin/activity-by-subnet gives an admin visibility into
whether a 429'd subnet looks like real shared traffic rather than a
rotator (and see this module's own refusal log line below), and the
multiplier is a single named constant (`subnet_capacity_multiplier`)
meant to be raised later, once real traffic ever approaches it,
together with a fresh load test at whatever new combined ceiling that
implies -- not assumed safe by extrapolation.
With near-zero production traffic at the time this was sized (33
search_log rows total since launch, confirmed not a broken logger by a
live production search just before writing this), there was no real
*legitimate-usage* peak to calibrate against either way -- the chosen
multiplier is purely a server-capacity argument.

tarpit.py's own per-request delay key was changed the same way in this
ticket (net_identity.device_key, not the raw address) -- so address
rotation within one IPv4 address's own identity or one IPv6 /64 no
longer buys extra tarpit headroom either. What stays open: a rotator
spread across *many distinct* device_keys within one subnet (many IPv4
addresses, or many separate IPv6 /64s) still never accumulates a shared
soft-delay count in tarpit.py -- only THIS module's subnet dimension
actually sees that aggregate, and only as a hard 429, never a tarpit
delay. Recorded as a known, accepted gap rather than silently left
unmentioned -- giving tarpit.py its own subnet dimension is a candidate
follow-up, not folded into this slice to keep it reviewable.

Single uvicorn process in production, same caveat as tarpit.py: a plain
in-process dict is the whole picture today; a future multi-worker/
multi-replica deployment would need a shared backend (Redis, or auth_db)
instead, since each process would otherwise track its own, smaller
budget.
"""

import logging
import threading
import time
from dataclasses import dataclass

import net_identity


@dataclass
class _Bucket:
    """One (group, identity) pair's remaining budget as of `updated_at`
    -- refilled lazily on the next `allow()` call that touches it, see
    `_get_refilled_locked`, not on a background timer."""
    tokens: float
    updated_at: float


@dataclass(frozen=True)
class RateLimitGroup:
    """A named bucket shape -- /search and /prices each get their own,
    see SEARCH/PRICES below. ``capacity``/``refill_per_second`` size the
    per-device bucket; the per-subnet bucket uses
    ``subnet_capacity_multiplier`` times both (see module docstring for
    why 1x, not a replacement for the device dimension)."""
    name: str
    capacity: float
    refill_per_second: float
    subnet_capacity_multiplier: float = 1.0


@dataclass(frozen=True)
class AllowResult:
    """``allow()``'s return value -- ``bool(result)`` behaves exactly
    like the plain ``bool`` this function used to return (so existing
    ``if not ratelimit.allow(...)`` call sites need no change), while
    ``refused_dimension`` ("device"/"subnet"/"user"/None) lets a test or
    the refusal log line below say WHICH dimension actually fired,
    instead of only "something did"."""
    allowed: bool
    refused_dimension: str | None = None

    def __bool__(self) -> bool:
        return self.allowed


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

# Throttled so a sustained attack against one subnet doesn't itself spam
# the log once per rejected request -- this exists to make a 429'd
# subnet VISIBLE in `docker compose logs api` (Backlog Ticket 2's own
# "nothing logs a 429" gap, narrowed here for the one new dimension with
# a real false-positive blast radius), not to log every occurrence.
_SUBNET_REFUSAL_LOG_INTERVAL_SECONDS = 60.0

_lock = threading.Lock()
_buckets: dict[tuple[str, str], _Bucket] = {}
_last_swept_at = 0.0
_subnet_refusal_logged_at: dict[tuple[str, str], float] = {}

_logger = logging.getLogger(__name__)


def _sweep_stale_locked(now: float) -> None:
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [key for key, bucket in _buckets.items()
              if now - bucket.updated_at > _IDLE_SECONDS]
    for key in stale:
        del _buckets[key]
    stale_logged = [key for key, logged_at in _subnet_refusal_logged_at.items()
                     if now - logged_at > _IDLE_SECONDS]
    for key in stale_logged:
        del _subnet_refusal_logged_at[key]


def _get_refilled_locked(key: tuple[str, str], capacity: float,
                          refill_per_second: float, now: float) -> _Bucket:
    bucket = _buckets.get(key)
    if bucket is None:
        bucket = _Bucket(tokens=capacity, updated_at=now)
        _buckets[key] = bucket
        return bucket
    elapsed = now - bucket.updated_at
    bucket.tokens = min(capacity, bucket.tokens + elapsed * refill_per_second)
    bucket.updated_at = now
    return bucket


def _maybe_log_subnet_refusal_locked(group: RateLimitGroup, subnet: str,
                                      now: float) -> None:
    key = (group.name, subnet)
    last_logged = _subnet_refusal_logged_at.get(key)
    if last_logged is not None and now - last_logged < _SUBNET_REFUSAL_LOG_INTERVAL_SECONDS:
        return
    _subnet_refusal_logged_at[key] = now
    _logger.warning(
        "rate limit: subnet bucket exhausted for group=%s subnet=%s "
        "(at most one such line per subnet per %.0fs)",
        group.name, subnet, _SUBNET_REFUSAL_LOG_INTERVAL_SECONDS)


def allow(group: RateLimitGroup, client_ip: str | None,
          user_id: int | None, now: float | None = None) -> AllowResult:
    """Allowed iff EVERY applicable dimension's bucket for `group` still
    has a token -- and if so, consumes one from each. Consuming only
    when ALL dimensions allow means a request refused on one dimension
    never also drains another's budget for a call that never goes
    through anyway (so "a Key behind rotating IPs", "an IP running many
    Keys", and "many IPs in one subnet" each still hit their own
    independent ceiling, without one dimension's counter being thrown
    off by another's rejections).

    Without a usable IP (``client_ip`` is ``None`` -- see auth.py's
    ``client_ip()`` docstring for when that happens) there's nothing to
    key the device/subnet buckets on; a request with no IP AND no
    ``user_id`` is allowed outright, same "can't rate-limit an identity
    we don't have" acceptance as tarpit.py's own ``delay_for(None, ...)``.

    ``now`` is injectable so tests can drive the bucket deterministically
    without real sleeping; real callers never pass it."""
    if now is None:
        now = time.monotonic()
    device = net_identity.device_key(client_ip) if client_ip else None
    subnet = net_identity.subnet_key(client_ip) if client_ip else None
    with _lock:
        _sweep_stale_locked(now)
        dimensions: list[tuple[str, _Bucket, str | None]] = []
        if device is not None:
            dimensions.append((
                "device",
                _get_refilled_locked((group.name, f"device:{device}"),
                                      group.capacity, group.refill_per_second,
                                      now),
                None))
        if subnet is not None:
            dimensions.append((
                "subnet",
                _get_refilled_locked(
                    (group.name, f"subnet:{subnet}"),
                    group.capacity * group.subnet_capacity_multiplier,
                    group.refill_per_second * group.subnet_capacity_multiplier,
                    now),
                subnet))
        if user_id is not None:
            dimensions.append((
                "user",
                _get_refilled_locked((group.name, f"user:{user_id}"),
                                      group.capacity, group.refill_per_second,
                                      now),
                None))
        if not dimensions:
            return AllowResult(allowed=True)
        # Checked independently of which dimension actually decides this
        # call's outcome below: a caller whose OWN device bucket is
        # exhausted in lockstep with the subnet bucket it alone drained
        # (the module docstring's own highlighted accepted-risk case,
        # 1x multiplier) would otherwise never reach the "subnet" branch
        # of the loop below -- the device check comes first and returns
        # first -- so the new subnet-visibility log line would silently
        # never fire for exactly the case it exists to surface.
        for name, bucket, subnet_for_log in dimensions:
            if name == "subnet" and bucket.tokens < 1.0:
                _maybe_log_subnet_refusal_locked(group, subnet_for_log, now)
        for name, bucket, _ in dimensions:
            if bucket.tokens < 1.0:
                return AllowResult(allowed=False, refused_dimension=name)
        for _, bucket, _ in dimensions:
            bucket.tokens -= 1.0
        return AllowResult(allowed=True)


def _reset_for_tests() -> None:
    """Test-only: clear all state between test cases -- this module's
    dict is otherwise process-global and would leak counts from one
    test into the next, same convention as tarpit.py's own
    ``_reset_for_tests``."""
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _buckets.clear()
        _subnet_refusal_logged_at.clear()
        _last_swept_at = 0.0

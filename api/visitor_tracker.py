"""Live "how many visitors are on the site right now" counter (Backlog
Ticket 7) -- admin-dashboard-only display (user decision 2026-12-23: no
public-facing counter in this slice). Counts distinct client IPs with
an API request in the last WINDOW_SECONDS -- NOT "people currently
looking at a page": an idle reader between requests drops out of the
window, and a flood (bot or otherwise) counts just as much as a real
visitor -- INCLUDING a request the server itself goes on to reject or
delay (Stufe 3.1/3.2's 429, the Teergrube's own throttling, a failed
login, a 404 probe): this middleware observes every request before
routing/dependency resolution runs, so it has no way to know yet
whether the request will be served. Accepted as the metric this ticket
actually describes, not silently redefined into something stricter.

Why an in-process counter at all, rather than Cloudflare's own
Analytics: checked first, not assumed (developers.cloudflare.com's own
FAQ, 2026-12-23) -- a Free-plan zone's standard analytics have a
documented 24h data lag, which already rules out anything "right now"
for that path. Cloudflare's separate GraphQL Analytics API wasn't
fully ruled out the same way (no documented per-dataset freshness
figure for a Free-plan zone was found in the time spent on this), but
it would in any case need a NEW, analytics-scoped API token (the
existing one, see docs/backlog.md's Ticket 1 entry, has no analytics
read scope) -- not a decision worth revisiting for this slice unless a
future need specifically calls for it.

IP is the only identity every caller already has, including anonymous
ones -- same assumption tarpit.py/ratelimit.py make. The browser's own
Hero.jsx/StatsChips.jsx calls GET /v1/stats on page mount even for a
logged-out visitor, and that route is never served from Cloudflare's
edge cache (`cf-cache-status: DYNAMIC`, verified live 2026-12-23) -- it
reaches this process on every call, which is the anonymous signal this
ticket asks for.

Deliberately NOT excluded by path (an obvious-looking "skip /v1/
admin/*" in the middleware below would still leave the admin's own
/v1/stats, /v1/search, /v1/auth/me, etc. calls counted while using the
rest of the app) -- excluded by IP instead, at READ time, via
`exclude_ip` below: admin.py's endpoint passes the calling admin's own
IP so a SINGLE admin session viewing this very metric doesn't inflate
it by one.

**Known, accepted limitation** (`/code-review high` finding,
2026-12-23): this excludes an exact IP, not a full identity -- an
admin polling from two tabs/devices (or whose own address flips
between IPv4/IPv6 between polls) can still see themselves
double-counted, and conversely a genuinely different visitor sharing
the admin's own IP/NAT gets incorrectly excluded alongside them.
Fixing this properly would mean keying by the logged-in user's id
instead of IP wherever one exists -- which this pure ASGI middleware
can't do without re-implementing auth.py's own JWT/session validation
a second time outside its one real code path, out of proportion for
what this ticket asks for (a live approximate count on an internal,
admin-only tile, not a security control). Accepted as-is.

Single uvicorn process in production, same caveat as tarpit.py/
ratelimit.py: an in-process dict is the whole picture today; it resets
to 0 on every deploy/restart (acceptable -- see docs/backlog.md's
Ticket 7 entry) and would need a shared backend for a future
multi-worker deployment.
"""
import threading
import time

from starlette.requests import Request

from auth import client_ip

WINDOW_SECONDS = 300.0  # 5 minutes -- "currently on the site"
_SWEEP_INTERVAL_SECONDS = 60.0

# `/code-review high` finding (2026-12-23, "important"): the middleware
# below records EVERY /v1/* request before routing/dependency
# resolution runs -- including a request Stufe 3.1/3.2 (ratelimit.py)
# or the Teergrube (tarpit.py) goes on to reject/delay, and including
# routes neither of those cover at all (e.g. the unauthenticated,
# unthrottled /v1/stats). A source rotating through many real
# addresses (a routed IPv6 /64, for one) could otherwise grow
# `_last_seen` without bound within a single WINDOW_SECONDS -- this cap
# is the actual bound, not "the same upstream protection layers" an
# earlier draft of this docstring (and of docs/data-api-security-
# plan.md's STRIDE row for this endpoint) incorrectly claimed.
_MAX_TRACKED_IPS = 50_000

_lock = threading.Lock()
_last_seen: dict[str, float] = {}
_last_swept_at = 0.0


def record(ip, now=None):
    """Mark `ip` as active as of `now`. A caller with no usable IP (see
    auth.client_ip's own docstring -- some ASGI test transports) is
    simply not countable, same acceptance as tarpit.py/ratelimit.py."""
    if not ip:
        return
    if now is None:
        now = time.monotonic()
    with _lock:
        _sweep_stale_locked(now)
        if ip not in _last_seen and len(_last_seen) >= _MAX_TRACKED_IPS:
            # Cap hit despite the sweep above (a genuine flood across
            # many distinct IPs within one window, not just stale
            # leftovers) -- evict the least-recently-seen entry to make
            # room, rather than let the dict grow past the cap or drop
            # the NEW arrival silently.
            oldest_ip = min(_last_seen, key=_last_seen.get)
            del _last_seen[oldest_ip]
        _last_seen[ip] = now


def _sweep_stale_locked(now):
    global _last_swept_at  # pylint: disable=global-statement
    if now - _last_swept_at < _SWEEP_INTERVAL_SECONDS:
        return
    _last_swept_at = now
    stale = [ip for ip, seen_at in _last_seen.items()
              if now - seen_at > WINDOW_SECONDS]
    for ip in stale:
        del _last_seen[ip]


def count_active(now=None, exclude_ip=None):
    """Distinct IPs seen within the last WINDOW_SECONDS, as of `now`.
    See this module's docstring for why `exclude_ip` exists."""
    if now is None:
        now = time.monotonic()
    with _lock:
        return sum(
            1 for ip, seen_at in _last_seen.items()
            if ip != exclude_ip and now - seen_at <= WINDOW_SECONDS)


def _reset_for_tests():
    global _last_swept_at  # pylint: disable=global-statement
    with _lock:
        _last_seen.clear()
        _last_swept_at = 0.0


class VisitorTrackingMiddleware:
    """Pure ASGI middleware (not Starlette's BaseHTTPMiddleware -- this
    never wraps/buffers the response, it only observes the request and
    passes through), so it marks the caller's IP active on literally
    every HTTP request, across ALL /v1/* routes including /v1/admin/*
    (see module docstring for why admin's own traffic is excluded at
    READ time instead of here). Registered in main.py BEFORE
    CORSMiddleware so CORSMiddleware stays the outermost layer, per
    that file's own comment on why its LAST add_middleware call must
    stay CORSMiddleware's."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            record(client_ip(Request(scope)))
        await self.app(scope, receive, send)

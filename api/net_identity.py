"""Shared IP-key derivation for ratelimit.py and tarpit.py (Backlog
Ticket 2 "Fuzzy-IP/Subnetz-Tracking", docs/data-api-security-plan.md).

Deliberately separate from auth_db.py's ``mask_ip`` even though both
compute network prefixes from an address: ``mask_ip`` produces a
DISPLAY value for logging/aggregation (search_log/tarpit_hits,
Backlog Ticket 4's activity_by_subnet) -- a bug or future change there
should only ever make an admin-facing log less readable, never change
what gets rate-limited. This module's output is instead a KEY an
enforcement dimension is bucketed on; keeping the two independent means
neither can silently break the other.

Two keys, two different jobs:
- ``device_key``: what used to be "just the exact IP" in both
  ratelimit.py and tarpit.py. For IPv4, unchanged -- one address is one
  device. For IPv6, collapsed to the /64: a single device/session
  commonly owns its whole /64 (privacy-extension address rotation,
  multiple sockets), so keying on the exact address would let one real
  caller spend many independent per-IP budgets for free, and would
  leave almost the entire coarser subnet budget below to a single
  real attacker rotating within their own /64 -- neither per-IP nor
  per-subnet would then actually limit them.
- ``subnet_key``: the new, coarser dimension -- a /24 for IPv4, a /48
  for IPv6, encompassing many /64 device_keys. NOT "one ISP customer":
  many ISPs hand out a /56 or even a single /64 per customer, so one
  /48 can span many genuinely distinct households/customers -- a wider
  false-positive surface than a /24 typically is for IPv4 (where a /24
  is closer to one real deployment's worth of NAT). That's the actual
  cost side of this dimension's tradeoff, not a convenience grouping.
  Exists to catch a rotating address pool (e.g. residential-proxy
  abuse) spread across many *distinct* device_keys within one subnet,
  which the per-device dimension alone cannot see. Deliberately NOT a
  replacement for device_key -- see ratelimit.py's own docstring for
  how the two combine.

An IPv4-mapped IPv6 literal (``::ffff:a.b.c.d``, what a dual-stack
socket can report for an IPv4 peer) is unwrapped to the plain IPv4
address before either key is derived, via ``ipaddress``'s own
``ipv4_mapped`` property -- both keys then agree with what a direct
IPv4 connection from the same address would produce.

An address that fails to parse never raises here: ``device_key``
falls back to the original string unchanged (same per-value bucketing
as before this module existed), and ``subnet_key`` returns ``None`` --
skipping the subnet dimension entirely rather than letting an
unparseable value land in a shared bucket with other unparseable
values that happen to be unrelated callers.
"""

import ipaddress


def _parse(ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        parsed = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        return parsed.ipv4_mapped
    return parsed


def device_key(ip: str) -> str:
    """One caller's rate-limit identity: the address itself for IPv4,
    the /64 network for IPv6. Falls back to ``ip`` unchanged if it
    doesn't parse as an IP at all."""
    parsed = _parse(ip)
    if parsed is None:
        return ip
    if isinstance(parsed, ipaddress.IPv6Address):
        network = ipaddress.ip_network(f"{parsed}/64", strict=False)
        return f"v6:{network.network_address}"
    return f"v4:{parsed}"


def subnet_key(ip: str) -> str | None:
    """The coarser subnet an address belongs to: a /24 for IPv4, a /48
    for IPv6. ``None`` if ``ip`` doesn't parse -- callers must treat
    that as "no subnet dimension for this request", never as a shared
    bucket key on its own."""
    parsed = _parse(ip)
    if parsed is None:
        return None
    if isinstance(parsed, ipaddress.IPv6Address):
        network = ipaddress.ip_network(f"{parsed}/48", strict=False)
        return f"v6:{network.network_address}"
    network = ipaddress.ip_network(f"{parsed}/24", strict=False)
    return f"v4:{network.network_address}"

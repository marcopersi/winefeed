"""Shared helper for the white-label "Auction Mobility" platform, used by
more than one tenant fetcher here (brentwoodwine.py, winefields.py --
confirmed real: same platform, different houses). Kept as one place so a
fix to how the bootstrap state is parsed can't silently diverge between
tenants.
"""
import datetime
import json


def extract_viewvars(html):
    """The platform's whole AngularJS bootstrap state is one JSON object
    assigned to the global ``viewVars`` -- too irregular in nesting/field
    order (e.g. a free-text description field varies wildly in length) for
    regex to safely bound, so this parses it properly with ``json``'s own
    balanced-object decoder instead of pattern-matching substrings."""
    idx = html.find("viewVars = {")
    if idx == -1:
        return None
    start = idx + len("viewVars = ")
    try:
        obj, _ = json.JSONDecoder().raw_decode(html, start)
    except ValueError:
        return None
    return obj


def total_num_results(lots_block):
    """The server's own declared lot count for a ``viewVars["lots"]``-shaped
    block -- the completion signal both brentwoodwine.py (pagination-loop
    terminator) and winefields.py (single-shot truncation guard) use to
    detect a silently truncated fetch. Centralized so a tenant fetcher
    copied from either one can't drop this check by missing the
    ``query_info`` indirection."""
    return (lots_block.get("query_info") or {}).get("total_num_results")


def parse_dt(text):
    """The platform's own timestamp format (``"2026-11-18T10:00:00Z"``),
    e.g. an ``auction["effective_end_time"]`` -- shared so both tenants'
    closed-before-archiving gate parses it the same way."""
    if not text:
        return None
    try:
        return datetime.datetime.strptime(
            text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None

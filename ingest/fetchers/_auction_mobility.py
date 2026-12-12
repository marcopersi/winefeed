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


def cutoff_from_days(cutoff_days):
    """``cutoff_days`` (or ``None`` for unbounded) -> the UTC datetime
    before which a page is considered fully stale, or ``None``. Review
    finding (2026-12-12): this cutoff-gated discover()/discover_backfill()
    pagination shape was duplicated almost verbatim between
    brentwoodwine.py and winefields.py -- exactly the kind of silent
    divergence this module exists to prevent (see module docstring)."""
    if not cutoff_days:
        return None
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=cutoff_days))


def page_entirely_before_cutoff(entries, cutoff):
    """True if every entry's ``time_start`` on this page parses and is
    older than ``cutoff`` -- the "whole page is stale, stop paginating"
    signal both tenants' ``discover()`` use. An entry with a missing/
    unparseable ``time_start`` is excluded from the comparison rather than
    treated as either definitely-recent or definitely-stale (an empty
    ``starts`` list, e.g. every entry on the page unparseable, is NOT
    "entirely before cutoff" -- fails safe towards continuing pagination,
    not towards stopping early and silently missing real auctions)."""
    if cutoff is None:
        return False
    starts = [d for d in (parse_dt(e.get("time_start")) for e in entries)
             if d is not None]
    return bool(starts) and max(starts) < cutoff

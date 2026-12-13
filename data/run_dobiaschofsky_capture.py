#!/usr/bin/env python3
"""Capture Dobiaschofsky's live wine catalog and finalize it once closed.

Dobiaschofsky has no single page that is both complete and final at the
same time (see ``ingest/fetchers/dobiaschofsky.py``'s module docstring):
the Katalog shows name/description/estimate but only for whichever
auction is CURRENTLY live, and the Ergebnisliste has the final hammer
price for every auction ever but no name at all. This script is the
capture-while-open / finalize-once-closed pipeline that joins them by lot
number, run as its OWN monthly CI step (like ``run_idealwine_delta.py``)
rather than through ``orchestrate.run_provider``'s generic
discover/dedup/fetch loop, which has no notion of "not ready yet, keep
this and check again next run".

State (``ingest_manifest.json``'s ``dobiaschofsky._pending_catalog``,
keyed by bare A-number, e.g. "142"): the wine-lot catalog snapshot of
every auction seen live at least once but not yet finalized. Each run:

1. Resolve the current site-wide auction and merge its wine catalog into
   the pending snapshot for that A-number (more lots can appear as a
   still-open auction's catalog fills in; a snapshot is only ever grown,
   never shrunk -- see ``_merge_catalog``).
2. For every A-number still pending, re-check its own Ergebnisliste. Once
   it is no longer marked "Vorläufige Ergebnisliste, ohne Gewähr", it is
   finalized: join the pending catalog's lot numbers against the
   Ergebnisliste's final prices, archive the result exactly like every
   other provider's ``{auction, lots}`` JSON (so ``build_db.py``'s
   existing ``load_dobiaschofsky`` needs no change), and mark it fetched
   in the shared manifest so it is never revisited.
3. Persist whatever is still pending for next run.

An auction's own A-number is archived as ``A<number>`` (e.g. "A142"),
not a bare integer -- deliberately not a ``sequence_gaps()``-eligible
numeric id. That check assumes every id between the smallest and largest
one ever fetched SHOULD have been reachable; it is not, for the ids this
script will ever see, since it structurally cannot look further back than
whichever auction happened to be live the first time it ever ran.

Missed-window detection: if the currently-live auction's A-number is more
than one past the highest A-number this script has ever tracked
(``dobiaschofsky._highest_tracked_auction``), at least one entire auction
went live and closed between two runs without ever being captured -- its
catalog is gone for good once a newer one replaces it in the Katalog, the
same kind of permanent, invisible-unless-flagged loss as
weinauktionator's ids 23/27 (see ``ingest/registry.py``'s
``sequence_gaps`` docstring).

Usage:
    python3 run_dobiaschofsky_capture.py [--dry-run]
"""
import argparse
import os
import sys

from curl_cffi import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ingest.fetchers.dobiaschofsky import (  # noqa: E402
    fetch_current_wine_catalog, fetch_results, resolve_results_nav)
from ingest.models import AuctionRef  # noqa: E402
from ingest.registry import load_manifest, mark_fetched, save_manifest  # noqa: E402
from orchestrate import _json_filename, _write_json  # noqa: E402

# AGENTS.md: work against the local working copy, not the Samsung disk
# directly (repeatedly unmounted mid-run in the past, once corrupting its
# GPT table) -- CI always sets ARCHIVE_PATH explicitly, so this default
# only matters for a local run that forgot to.
ARCHIVE = os.environ.get(
    "ARCHIVE_PATH",
    os.path.expanduser(
        "~/development/winefeed-local-data/WeinAuktionspreise"))
MANIFEST_PATH = os.environ.get("MANIFEST_PATH",
                               os.path.join(REPO, "data",
                                            "ingest_manifest.json"))

PROVIDER = "dobiaschofsky"
_PENDING_KEY = "_pending_catalog"
_HIGHEST_KEY = "_highest_tracked_auction"


def _merge_catalog(existing, fresh):
    """Never let a smaller/empty fresh snapshot erase names already
    captured -- a still-open auction's catalog only ever gains lots over
    time in practice, but trusting that blindly (rather than merging)
    would silently lose data the moment it's ever violated (a transient
    partial page, a markup hiccup).

    For a lot_nr present in both, ``fresh`` otherwise wins outright --
    except its own ``quantity_text``, sourced from a per-lot detail
    fetch independent of (and more failure-prone than) the rest of the
    catalog page: a transient failure there degrades it to None (see
    fetch_current_wine_catalog), which must not overwrite a value
    this same lot already had from an earlier, successful run."""
    if len(fresh) < len(existing):
        print(f"##[warning] dobiaschofsky: freshly observed catalog has "
              f"fewer lots ({len(fresh)}) than the one already pending "
              f"({len(existing)}) -- keeping the union, investigate",
              flush=True)
    merged = {**existing, **fresh}
    for lot_nr, data in fresh.items():
        if data.get("quantity_text") is None and lot_nr in existing:
            prior_qty = existing[lot_nr].get("quantity_text")
            if prior_qty is not None:
                merged[lot_nr] = {**data, "quantity_text": prior_qty}
    return merged


def _warn_on_skipped_auctions(provider_entry, current_auction_id):
    highest = provider_entry.get(_HIGHEST_KEY)
    current = int(current_auction_id)
    if highest is not None and current > highest + 1:
        skipped = list(range(highest + 1, current))
        print(f"##[warning] dobiaschofsky: {len(skipped)} auction(s) "
              f"(A{skipped[0]}..A{skipped[-1]}) went live and closed "
              "without ever being captured -- their wine catalog is "
              "permanently unrecoverable, investigate the run cadence",
              flush=True)
    provider_entry[_HIGHEST_KEY] = max(highest or 0, current)


def _finalize(pending_id, catalog, prices):
    # .get(), not [] -- a catalog snapshot carried forward across runs
    # in ingest_manifest.json's _pending_catalog can predate a schema
    # addition like "quantity_text"; a schema gap should degrade that
    # one field to None, not crash the whole finalize.
    lots = [
        {"lot_nr": lot_nr, "name": data["name"], "vintage": data["vintage"],
         "estimate_chf": data["estimate_chf"], "hammer_chf": prices[lot_nr],
         "description": data["description"],
         "quantity_text": data.get("quantity_text")}
        for lot_nr, data in catalog.items() if lot_nr in prices
    ]
    if not lots:
        print(f"##[warning] dobiaschofsky: A{pending_id} finalized with "
              f"ZERO wine lots matched against its own Ergebnisliste "
              f"(had {len(catalog)} candidate lot number(s)) -- almost "
              "certainly a lot-number join bug, not a real empty sale; "
              "investigate before trusting this", flush=True)
        return None
    return {"auction": {"id": f"A{pending_id}", "name": None, "date": None},
            "lots": lots}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    manifest = load_manifest(MANIFEST_PATH)
    provider_entry = manifest.setdefault(PROVIDER, {})
    pending = provider_entry.get(_PENDING_KEY, {})

    session = requests.Session(impersonate="chrome")

    try:
        auction_id, lots = fetch_current_wine_catalog(session)
    except RuntimeError as exc:
        # A transient failure capturing the CURRENTLY-live catalog has
        # nothing to do with finalizing whichever auctions are already
        # pending -- one must not block the other (confirmed real risk:
        # an unguarded call here used to abort before the finalize loop
        # below ever ran, silently delaying a ready finalization by a
        # full month).
        print(f"##[warning] dobiaschofsky: capturing the current live "
              f"catalog failed: {exc}, retrying next run", flush=True)
        auction_id, lots = None, {}
    if auction_id is not None:
        print(f"current auction: A{auction_id}, wine lots in catalog: "
              f"{len(lots)}", flush=True)
        _warn_on_skipped_auctions(provider_entry, auction_id)
        if lots:
            pending[auction_id] = _merge_catalog(
                pending.get(auction_id, {}), lots)

    if args.dry_run:
        print(f"pending auctions (preview only, --dry-run never saves): "
              f"{sorted(pending, key=int)}", flush=True)
        return 0

    finalized = 0
    still_pending = {}
    nav = None
    if pending:
        try:
            nav = resolve_results_nav(session)
        except RuntimeError as exc:
            print(f"##[warning] dobiaschofsky: fetching the results nav "
                  f"failed: {exc}, nothing can be finalized this run",
                  flush=True)
            still_pending = dict(pending)
    for pending_id in sorted(pending, key=int) if nav is not None else []:
        catalog = pending[pending_id]
        try:
            is_final, prices = fetch_results(session, pending_id, nav=nav)
        except RuntimeError as exc:
            print(f"##[warning] dobiaschofsky: A{pending_id} results "
                  f"check failed: {exc}, retrying next run", flush=True)
            still_pending[pending_id] = catalog
            continue
        if not is_final:
            still_pending[pending_id] = catalog
            continue
        parsed = _finalize(pending_id, catalog, prices)
        if parsed is None:
            still_pending[pending_id] = catalog
            continue
        # No stable permalink to one auction's own results exists --
        # /d112.html?auktion=N is a shifting positional index, not this
        # A-number (see resolve_results_index's docstring) -- so this is
        # just the general results page, not a direct link to A141 etc.
        ref = AuctionRef(provider=PROVIDER, auction_id=f"A{pending_id}",
                         url="https://www.dobiaschofsky.com/d112.html")
        _write_json(ARCHIVE, PROVIDER, _json_filename(PROVIDER, ref), parsed)
        mark_fetched(manifest, ref)
        finalized += 1
        print(f"dobiaschofsky: A{pending_id} finalized, "
              f"{len(parsed['lots'])} wine lot(s) archived", flush=True)

    provider_entry[_PENDING_KEY] = still_pending
    save_manifest(MANIFEST_PATH, manifest)
    print(f"finalized {finalized} auction(s); still pending: "
          f"{sorted(still_pending, key=int)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Winefield's Auctioneers (auctions.winefields.com) historical backfill:
discover_backfill() unbounded (every /auctions/past page, no cutoff) across
every closed auction, then fetch and archive every one of them. Analogous to
run_brentwoodwine_backfill.py -- same "Auction Mobility" white-label
platform, just a different tenant.

The regular monthly CI step (run_ingest.py's "winefields" entry) uses the
same fetcher's own discover() instead, which paginates the same
/auctions/past pages but stops once a whole page is older than its
cutoff_days (fine for catching new closes without re-walking the full
multi-hundred-auction history every run). This script calls
discover_backfill() once to find every closed auction ever held -- useful
for an occasional full-history re-verification, not just the one-time
initial pull. Fetched auctions are checked off in the SAME shared manifest
the monthly step uses, so the two never double-fetch.
"""
import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ingest.fetchers import get  # noqa: E402
from ingest.registry import dedup, load_manifest, mark_fetched, save_manifest  # noqa: E402
from orchestrate import ARCHIVE_DIRS  # noqa: E402

# AGENTS.md (standing workflow since 2026-11-27): active work, including a
# long-running backfill like this one, happens against the local staging
# copy, never directly against the mounted Samsung disk.
ARCHIVE = os.environ.get(
    "ARCHIVE_PATH",
    os.path.expanduser(
        "~/development/winefeed-local-data/WeinAuktionspreise"))
MANIFEST_PATH = os.environ.get("MANIFEST_PATH",
                               os.path.join(REPO, "data",
                                            "ingest_manifest.json"))
ARCHIVE_DIR = os.path.join(ARCHIVE, ARCHIVE_DIRS["winefields"])


def _archive(auction_id, data):
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    with open(os.path.join(ARCHIVE_DIR, f"{auction_id}.json"), "w",
              encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, default=str)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="discover only, no fetch")
    parser.add_argument("--limit", type=int, default=None,
                        help="fetch only the first N auctions")
    parser.add_argument("--delay", type=float, default=0.3,
                        help="inter-request delay in seconds")
    parser.add_argument("--max-fail", type=int, default=10,
                        help="circuit-breaker threshold")
    args = parser.parse_args()

    from curl_cffi import requests
    session = requests.Session(impersonate="chrome")

    fetcher = get("winefields")
    print("Discovery (unbounded, every /auctions/past page)...", flush=True)
    refs = fetcher.discover_backfill(session)
    print(f"Auktionen gesamt: {len(refs)}", flush=True)

    manifest = load_manifest(MANIFEST_PATH)
    new_refs = dedup(refs, manifest, "winefields")
    print(f"neu zu fetchen: {len(new_refs)}")

    if args.dry_run:
        return 0

    targets = new_refs[:args.limit] if args.limit else new_refs
    fetched, skipped = 0, 0
    consecutive = 0
    aborted = False
    # Same reasoning as run_brentwoodwine_backfill.py: save_manifest()
    # rewrites the WHOLE shared ingest_manifest.json on every call, so it's
    # saved periodically instead of after every single one -- still often
    # enough that a crash/kill mid-run only re-fetches a small tail next
    # time, and always on the last iteration/circuit-breaker abort so no run
    # ever ends without its final progress persisted.
    SAVE_EVERY = 10
    for i, ref in enumerate(targets, 1):
        try:
            result = fetcher.fetch(session, ref)
            _archive(ref.auction_id, result.data)
            mark_fetched(manifest, ref)
            fetched += 1
            consecutive = 0
            n_lots = len(result.data.get("lots", []))
            print(f"[{i}/{len(targets)}] auction={ref.auction_id} "
                  f"({ref.title!r}) OK, {n_lots} Lose", flush=True)
        except Exception as exc:  # noqa: BLE001
            skipped += 1
            consecutive += 1
            print(f"[{i}/{len(targets)}] auction={ref.auction_id} SKIP {exc}",
                  flush=True)
            if consecutive >= args.max_fail:
                print(f"Circuit-Breaker: {args.max_fail} konsekutive "
                      "Fehler, Abbruch", file=sys.stderr)
                aborted = True
        if i % SAVE_EVERY == 0 or aborted or i == len(targets):
            save_manifest(MANIFEST_PATH, manifest)
        if aborted:
            break
        time.sleep(args.delay)

    print(f"Erfolgreich: {fetched} | Skip: {skipped}")
    return 1 if aborted else 0


if __name__ == "__main__":
    sys.exit(main())

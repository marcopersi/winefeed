#!/usr/bin/env python3
"""Dobiaschofsky historical backfill: A-128..A-141, the only auctions
confirmed to have had a wine department. NOTE: A-128's own catalog PDF
labels its cover page "Wein 1" -- this is NOT "the first ever wine
auction" (A-127's own Schmuck PDF cover page says "Schweizer Kunst 1"
in the exact same spot; it is a generic per-department numbering
placeholder in this site's PDF template, not a historical claim).
What IS confirmed, each by directly reading its own "AUKTIONS-
EINTEILUNG"/"AUKTIONS EINTEILUNG" schedule page (present in every
department PDF for an auction, not just a dedicated Wein one): every
one of A-112..A-127 (every auction in that range with ANY PDF catalog
at all) has NO wine line in its own schedule. A-100..A-111 have NO PDF
catalog of any kind (confirmed via HEAD probes against every known
filename pattern) -- their absence of a wine department is INFERRED
from the unbroken A-112..A-127 pattern immediately preceding A-128,
not directly confirmed the way A-112..A-141 are. If that inference is
ever wrong, the live detail-page permanence (see
``fetch_lot_detail``'s docstring) means it stays recoverable.

Unlike the live capture-while-open/finalize-once-closed pipeline
(``run_dobiaschofsky_capture.py``), every one of these 14 auctions is
long closed, so there is no "not ready yet" state to track across runs
-- this is a one-shot per-auction fetch: for each auction's own wine
lot-number range (RANGES below, each confirmed by reading that
auction's "AUKTIONS-EINTEILUNG" schedule page straight from one of its
own catalog PDFs -- present in EVERY department-specific PDF for an
auction, not just a dedicated Wein one), fetch every lot's own detail
page (``fetch_lot_detail``, confirmed permanently reachable regardless
of how long ago an auction closed) and cross-check its hammer price
against that auction's own Ergebnisliste (``fetch_results``) as a
correctness gate -- any mismatch between the two independent sources
for the same lot means the lot-number join itself is wrong and must be
investigated before trusting ANY lot from that auction.

A-128's own catalog has one quirk not seen in any other year: the
Katalog's ``<h1>`` just says the literal department name "WEIN", not
the actual wine -- the real name only exists glued together with its
vintage/classification in what every other year uses purely for that
classification line (``region_line``, e.g. "Château Poujeaux 1981.").
Handled by using ``region_line`` as the display name whenever ``name``
is literally "WEIN", at the cost of the vintage appearing twice (once
inline in the name, once again in its own parsed ``vintage`` field) --
no worse than how several other providers already format their own
wine names.

Validated before building this (see PR description / commit history):
A-129 (2501-2622) gives exactly 121 sold lots and one unsold one
(2527) against its own Ergebnisliste; A-141 (1597-1634)'s own prices
match ``ORACLE_141.json.notloaded`` (the pre-existing, independently
correct file found before this backfill existed, moved aside and
renamed so it can no longer be loaded by ``build_db.py``) lot-for-lot,
zero mismatches.

``--dry-run`` still fetches everything for real (there is no cheaper
way to validate a historical auction than actually reading its own
lots and cross-checking them) -- it only skips the final archive
write/manifest update, so it costs the same time and requests as a
real run. Already-archived auctions (recorded in the shared manifest)
are skipped on a rerun; use ``--force`` to re-fetch one anyway.

Usage:
    python3 run_dobiaschofsky_historical_backfill.py [--dry-run] [--only A129]
"""
import argparse
import os
import re
import sys
import time

from curl_cffi import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ingest.fetchers.dobiaschofsky import (  # noqa: E402
    _year_in_text, fetch_lot_detail, fetch_results, resolve_results_nav)
from ingest.models import AuctionRef  # noqa: E402
from ingest.registry import dedup, load_manifest, mark_fetched, save_manifest  # noqa: E402
from orchestrate import _json_filename, _write_json  # noqa: E402

ARCHIVE = os.environ.get(
    "ARCHIVE_PATH",
    os.path.expanduser(
        "~/development/winefeed-local-data/WeinAuktionspreise"))
MANIFEST_PATH = os.environ.get("MANIFEST_PATH",
                               os.path.join(REPO, "data",
                                            "ingest_manifest.json"))
PROVIDER = "dobiaschofsky"
DELAY = float(os.environ.get("DOBIASCHOFSKY_BACKFILL_DELAY", "0.3"))

# (lo, hi), confirmed from each auction's own "AUKTIONS-EINTEILUNG"
# schedule page (present in every department PDF for that auction, not
# just a dedicated Wein one).
RANGES = {
    "128": (3271, 3307),
    "129": (2501, 2622),
    "130": (3001, 3094),
    "131": (2073, 2093),
    "132": (2401, 2493),
    "133": (1901, 1951),
    "134": (2401, 2503),
    "135": (1709, 1730),
    "136": (1710, 1720),
    "137": (1652, 1692),
    "138": (1598, 1624),
    "139": (1565, 1597),
    "140": (1690, 1708),
    "141": (1597, 1634),
}


_TRAILING_VINTAGE_RE = re.compile(r"\s*(?:19|20)\d{2}\.?\s*$")


def _lot_from_detail(detail, hammer_chf):
    name = detail["name"]
    description = detail["region_line"]
    if name == "WEIN":
        # A-128's own quirk (see module docstring): the real name only
        # exists inside region_line, glued to its own vintage with no
        # separator (e.g. "Château Monbrison 2002.") -- confirmed real
        # on all 37 of this auction's lots (36 of 37 have a trailing
        # vintage to strip; the one that doesn't, "Mixed Lot.", has no
        # vintage at all, so the regex correctly leaves it untouched).
        # Stripped here rather than left in: it's already captured in
        # its own ``vintage`` field below, so keeping it in the name
        # too is only ever redundant, and every OTHER auction's own
        # name (its real ``<h1>``) never carries one.
        name = _TRAILING_VINTAGE_RE.sub("", description)
    return {
        "lot_nr": detail["lot_nr"],
        "name": name,
        "vintage": _year_in_text(description) or _year_in_text(name),
        "estimate_chf": detail["estimate_chf"],
        "hammer_chf": hammer_chf,
        "description": description,
        "quantity_text": detail["quantity_text"],
    }


def backfill_one(session, auction_id, nav):
    lo, hi = RANGES[auction_id]
    is_final, prices = fetch_results(session, auction_id, nav=nav)
    if not is_final:
        # Not expected for A-128..A-141 (all years closed) -- but
        # fetch_results' own docstring is explicit that a caller must
        # never archive a non-final result as the auction's finished
        # one, so this is checked rather than assumed.
        raise RuntimeError(
            f"dobiaschofsky backfill A{auction_id}: its own Ergebnisliste "
            "is still marked 'Vorläufige Ergebnisliste, ohne Gewähr' -- "
            "this auction isn't actually closed yet, investigate before "
            "archiving anything from it as final")
    lots = []
    sale_dates = set()
    for lot_nr in range(lo, hi + 1):
        lot_nr = str(lot_nr)
        internal_id = str(10000 + int(lot_nr))
        detail = fetch_lot_detail(session, auction_id, internal_id)
        time.sleep(DELAY)
        if detail is None or detail["lot_nr"] != lot_nr:
            raise RuntimeError(
                f"dobiaschofsky backfill A{auction_id}: lot {lot_nr} "
                f"(internal id {internal_id}) is missing or shows a "
                "different lot number -- the schedule page's own range "
                "or the internal-id convention may be wrong for this "
                "auction, investigate before trusting any of it")
        if detail["quantity_text"] is None:
            # Confirmed real, not a range/regex bug: A-130 lot 3033
            # (Maison H. Sempé, a rare old Armagnac) genuinely states
            # no bottle count anywhere on its own page -- degrade this
            # ONE lot's quantity, same as the live pipeline does for a
            # per-lot detail-fetch failure, rather than treat a single
            # lot's own missing data as proof the whole range is wrong.
            print(f"##[warning] dobiaschofsky backfill A{auction_id}: "
                  f"lot {lot_nr} has no bottle-count text -- its "
                  "quantity is left unknown, not aborting the rest of "
                  "this auction", flush=True)
        result_price = prices.get(lot_nr)
        if (detail["hammer_chf"] is not None and result_price is not None
                and detail["hammer_chf"] != result_price):
            raise RuntimeError(
                f"dobiaschofsky backfill A{auction_id}: lot {lot_nr}'s "
                f"own Zuschlag ({detail['hammer_chf']}) disagrees with "
                f"the Ergebnisliste's price ({result_price}) for the "
                "same lot number -- investigate before trusting this "
                "join")
        if (detail["hammer_chf"] is not None) != (result_price is not None):
            # Checked empirically across every already-archived
            # null-hammer lot before this check existed (70 lots, 14
            # auctions): zero real occurrences -- every one genuinely
            # had no Zuschlag on either source. Still worth a loud
            # warning rather than silently trusting one source over
            # the other when they disagree on SOLD vs UNSOLD, not just
            # on the price.
            print(f"##[warning] dobiaschofsky backfill A{auction_id}: "
                  f"lot {lot_nr}'s own page says hammer_chf="
                  f"{detail['hammer_chf']} but the Ergebnisliste says "
                  f"{result_price} -- one source thinks this lot sold "
                  "and the other doesn't; investigate before trusting "
                  "this lot's sold/unsold status", flush=True)
        if detail["sale_date"]:
            sale_dates.add(detail["sale_date"])
        lots.append(_lot_from_detail(detail, result_price))
    if len(sale_dates) > 1:
        raise RuntimeError(
            f"dobiaschofsky backfill A{auction_id}: this auction's own "
            f"wine lots carry more than one sale date ({sale_dates}) -- "
            "the single-session assumption (one department, one day) "
            "is wrong for this auction, investigate before trusting "
            "a single auction-level date")
    date = next(iter(sale_dates), None)
    if date is None:
        print(f"##[warning] dobiaschofsky backfill A{auction_id}: no sale "
              "date on any of its own wine lots -- investigate before "
              "trusting downstream FX/date-dependent columns for this "
              "auction", flush=True)
    sold = sum(1 for lot in lots if lot["hammer_chf"] is not None)
    if sold == 0:
        print(f"##[warning] dobiaschofsky backfill A{auction_id}: ZERO "
              f"of its {len(lots)} wine lot(s) matched a sold price in "
              "its own Ergebnisliste -- almost certainly a wrong range "
              "(misread schedule page) or a join bug, not a real "
              "all-unsold auction; investigate before trusting this",
              flush=True)
    print(f"A{auction_id}: {len(lots)} wine lot(s) in range {lo}-{hi}, "
          f"{sold} sold, date={date}", flush=True)
    return {"auction": {"id": f"A{auction_id}", "name": None, "date": date},
            "lots": lots}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", action="append", default=None,
                        help="restrict to this auction id (e.g. A129), "
                             "repeatable")
    parser.add_argument("--force", action="store_true",
                        help="re-fetch even an auction already recorded "
                             "as archived in the manifest")
    args = parser.parse_args()

    targets = sorted(RANGES, key=int)
    if args.only:
        wanted = {a.upper().lstrip("A") for a in args.only}
        unknown = wanted - set(targets)
        if unknown:
            parser.error(
                f"--only names auction id(s) not in RANGES: {unknown}")
        targets = [a for a in targets if a in wanted]

    manifest = load_manifest(MANIFEST_PATH)
    if not args.force:
        refs = [AuctionRef(provider=PROVIDER, auction_id=f"A{a}")
                for a in targets]
        remaining = {r.auction_id.lstrip("A")
                    for r in dedup(refs, manifest, PROVIDER)}
        already = [a for a in targets if a not in remaining]
        if already:
            print(f"dobiaschofsky backfill: skipping {len(already)} "
                  f"already-archived auction(s) {sorted(already, key=int)} "
                  "-- use --force to re-fetch", flush=True)
        targets = [a for a in targets if a in remaining]

    session = requests.Session(impersonate="chrome")
    nav = resolve_results_nav(session) if targets else None

    done, failed = 0, []
    for auction_id in targets:
        ref = AuctionRef(provider=PROVIDER, auction_id=f"A{auction_id}",
                         url="https://www.dobiaschofsky.com/d112.html")
        try:
            parsed = backfill_one(session, auction_id, nav)
        except RuntimeError as exc:
            # One auction's own correctness gate failing (wrong range,
            # a lot-number join mismatch, a transient fetch failure)
            # says nothing about any of the OTHER 13 auctions -- each
            # is an independent one-shot fetch, so one bad one must
            # not block the rest from being archived.
            print(f"##[warning] dobiaschofsky backfill A{auction_id}: "
                  f"{exc}, skipping this auction", flush=True)
            failed.append(auction_id)
            continue
        if args.dry_run:
            continue
        _write_json(ARCHIVE, PROVIDER, _json_filename(PROVIDER, ref), parsed)
        mark_fetched(manifest, ref)
        save_manifest(MANIFEST_PATH, manifest)
        done += 1
    print(f"backfilled {done}/{len(targets)} auction(s)"
          f"{' (dry-run, nothing written)' if args.dry_run else ''}"
          f"{f', failed: {failed}' if failed else ''}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

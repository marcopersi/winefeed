"""Phase 4a "Katalog-Scanner" scoring: is a catalog lot's estimate a
bargain relative to its own historical price record? Pure, read-only
functions against the price DB (db.py) -- no write side effect, no HTTP
coupling. Called per confirmed/resolved lot by api/catalog_scan.py's
GET /{scan_id}, never persisted (recomputed fresh on every read, see
that endpoint's own docstring for why).

Checked against a real past auction (Denz #283, 2026-12-20) -- NOT a
clean hold-out (the check ran with before_date=None, so #283's own
results could fall inside their own comparison window; this is a
sanity check, not a backtest). Two things were measured:

- Of the lots flagged "undervalued" (score > 0), 97.4% (38/39) actually
  sold below their wine's historical median, vs 24.3% of the lots NOT
  flagged. This is close to tautological rather than independent
  evidence: score > 0 is defined as "estimate below median", and a
  hammer price that tracks its own estimate (as it mostly does) will
  then also tend to land below that same median almost by
  construction -- reported here for completeness, not as validation.
- The more informative, less circular signal: lots flagged undervalued
  were also more likely to sell ABOVE their own estimate -- 3 of 39
  (7.7%) vs 7 of 477 (1.5%) for lots not flagged. Directionally
  consistent with the plan's own calibration criterion (the market
  agreeing the estimate itself was set too low), but n is small on the
  flagged side -- treat as a weak positive signal, not proof.

Review finding (confirmed real via data/build_db.py's own
_fill_price_per_bottle, which divides realised_price by fx_rate to reach
EUR): ``fx_rates.per_eur``/``db.get_fx_rate`` return "units of that
currency per 1 EUR", so converting a foreign-currency estimate to EUR
means DIVIDING by the rate, not multiplying it -- an earlier draft of
this module (and the plan doc's own pseudocode) had this backwards,
which would have silently inverted every non-EUR lot's score (e.g. a
CHF estimate that's actually ~1:1 with EUR would have scored as if it
were already in EUR either way, masking the bug for CHF specifically --
confirmed by testing with a rate far from 1).
"""
import math

from db import get_fx_rate, historical_price_stats

# Same convention as db.PRICEABLE's own 7.5dl definition -- a lot in any
# other format is "a different product" that can't be compared against
# this series (see db.py's own PRICEABLE docstring).
STANDARD_BOTTLE_DL = 7.5

# Below this many priceable observations, a median/P25/P75 is too noisy
# to call a verdict on -- same reasoning as the plan's own "kleine
# Schwelle" note.
MIN_OBSERVATIONS = 3

# Every possible "can't score this" reason -- score_lot never returns
# undervalued_score=None without at least one of these, and never
# returns a score WITH one of these present (the two are mutually
# exclusive by construction below).
FLAG_SIZE_MISMATCH = "SIZE_MISMATCH"
FLAG_NV_NOT_SCORABLE = "NV_NOT_SCORABLE"
FLAG_QUANTITY_UNKNOWN = "QUANTITY_UNKNOWN"
FLAG_ESTIMATE_UNAVAILABLE = "ESTIMATE_UNAVAILABLE"
FLAG_FX_UNAVAILABLE = "FX_UNAVAILABLE"
FLAG_INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
# A mixed lot (several distinct wines under one lot_no, catalog_sources'
# own contract -- producer_raw/wine_raw are both None for it) bundles one
# quantity/estimate across wines that don't share a price history. The
# admin can still confirm one against a single stable_key (e.g. via
# manual search, see api/catalog_scan.py's PATCH), so this is enforced
# here -- unconditionally, regardless of how a row became "matched" --
# rather than only at confirm time.
FLAG_MIXED_LOT = "MIXED_LOT"


def _no_score(flags, n_obs=0):
    return {
        "flags": flags, "undervalued_score": None,
        "estimate_high_eur_per_bottle": None,
        "median_eur": None, "p25_eur": None, "p75_eur": None,
        "n_obs": n_obs, "latest_observation_date": None,
    }


def score_lot(conn, *, wine_id, vintage, estimate_high, quantity,
               currency, bottle_size_dl, premium_rate, price_date,
               mixed_lot=False, before_date=None):
    """Score one CONFIRMED/resolved lot (caller already knows its real
    ``wine_id``, see api/catalog_scan.py). Returns a dict: flags (list,
    empty iff scorable), undervalued_score, estimate_high_eur_per_bottle,
    median_eur/p25_eur/p75_eur, n_obs, latest_observation_date.

    Every check below is independent (a lot can carry more than one
    flag at once, e.g. both SIZE_MISMATCH and NV_NOT_SCORABLE) EXCEPT
    NV_NOT_SCORABLE/INSUFFICIENT_DATA: with no vintage at all there's no
    (wine_id, vintage) series to even ask historical_price_stats about,
    so that call -- and its own, different "not enough data" flag -- is
    skipped entirely rather than piling on a second, misleading flag for
    the same underlying "no vintage" reason.

    ``price_date`` is the catalog's own auction_date (NOT today) -- the
    FX rate that applied when the admin read this estimate off the
    catalog, same "nearest rate on or before a fixed date" convention as
    db.get_fx_rate's every other caller. ``before_date`` (optional) is
    passed straight through to historical_price_stats -- used ONLY by
    this module's own calibration/backtest, never by the real endpoint
    (see historical_price_stats's own docstring for why: a real GET
    request has no "this auction's own results must not leak into its
    comparison baseline" problem, only a backtest replaying a real past
    auction through this code does)."""
    flags = []
    if mixed_lot:
        flags.append(FLAG_MIXED_LOT)
    if bottle_size_dl != STANDARD_BOTTLE_DL:
        flags.append(FLAG_SIZE_MISMATCH)
    if not quantity or quantity < 0:
        flags.append(FLAG_QUANTITY_UNKNOWN)
    # Covers all three ingestion paths (fetch/file/csv) in one place --
    # a zero or negative estimate would otherwise divide/subtract into a
    # bogus 100%+ "undervalued" score that ranks first, and a non-finite
    # one (inf/nan, reachable via the CSV path's float() conversion)
    # would silently poison every downstream arithmetic op.
    if (estimate_high is None or not math.isfinite(estimate_high)
            or estimate_high <= 0):
        flags.append(FLAG_ESTIMATE_UNAVAILABLE)
    fx_rate = get_fx_rate(conn, currency, price_date) if currency else None
    if fx_rate is None:
        flags.append(FLAG_FX_UNAVAILABLE)
    stats = None
    if vintage is None:
        flags.append(FLAG_NV_NOT_SCORABLE)
    else:
        stats = historical_price_stats(
            conn, wine_id, vintage, before_date=before_date)
        # A non-positive median (a charity/token-price lot leaking into
        # the comparison series) can't be divided into meaningfully --
        # treated the same as "not enough real data to compare against".
        if stats["n_obs"] < MIN_OBSERVATIONS or stats["median_eur"] <= 0:
            flags.append(FLAG_INSUFFICIENT_DATA)
    if flags:
        return _no_score(flags, n_obs=stats["n_obs"] if stats else 0)
    estimate_high_eur = estimate_high / fx_rate
    estimate_high_eur_per_bottle = (
        estimate_high_eur * (1 + premium_rate) / quantity)
    undervalued_score = (
        (stats["median_eur"] - estimate_high_eur_per_bottle)
        / stats["median_eur"])
    return {
        "flags": [], "undervalued_score": undervalued_score,
        "estimate_high_eur_per_bottle": estimate_high_eur_per_bottle,
        "median_eur": stats["median_eur"], "p25_eur": stats["p25_eur"],
        "p75_eur": stats["p75_eur"], "n_obs": stats["n_obs"],
        "latest_observation_date": stats["latest_observation_date"],
    }

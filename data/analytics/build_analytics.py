"""Precompute step for the Analytics tab: historical performance
(CAGR-style) and volatility per (wine_ref_id, vintage) -- ``wine_
analytics`` -- plus a country-level rollup -- ``country_analytics``.
Same "a build step fills a table the API only reads" pattern as
data/forecast/build_price_forecasts.py and data/build_stats.py; must
run AFTER a full DB rebuild (``build_db.py`` recreates the file from
scratch every run), in the same place process.yml runs those other two
steps.

Full methodology writeup: docs/analytics-methodology.md. Summary of the
two deliberately-NOT-naive choices and why (see that doc for the full
reasoning):

1. The series point for a (wine_ref_id, vintage) in a given calendar
   year is the MEDIAN of that year's ``price_per_bottle_eur`` lots, not
   any single lot -- a lone mis-captured estimate/hammer price would
   otherwise dominate a "historical max" the way it can't dominate a
   median of >=2 observations.
2. Performance is measured first-period -> PEAK period (not
   first -> last), CAGR-normalized by the years between them -- a 3x in
   3 years and a 3x in 20 years are not "the same performance", and a
   wine whose last available period happens to be a trough must not be
   scored as if it had never recovered.

``PRICEABLE``'s SQL text is a deliberate literal copy of api/db.py's own
``PRICEABLE`` (MUST be kept in sync by hand) -- same decoupling
convention as data/build_stats.py's own copy: data/ and api/ never
import each other's modules.

    python3 -m analytics.build_analytics --db /path/to/wine_auction_prices.sqlite
"""
import argparse
import datetime
import math
import sqlite3
import statistics

PRICEABLE = (
    "l.lot_kind = 'SINGLE'"
    " AND l.vintage_status IN ('STRUCTURED', 'EXTRACTED')"
    " AND l.sold = 1"
    " AND l.price_per_bottle_eur IS NOT NULL"
    " AND l.price_kind IS NULL"
    " AND l.bottle_size_dl = 7.5"
    " AND l.lot_date IS NOT NULL"
)

# Additive to PRICEABLE for this module only (not shared with api/db.py's
# other PRICEABLE consumers, which chart/count raw lots as-is): a known
# data-quality issue (confirmed on the real DB -- ~28k OUTLIER, ~43k
# QTY_SUSPECT, ~84 DUP_CANDIDATE rows among ~1.48M PRICEABLE lots) that
# forecast_input (data/build_db.py's own view) already excludes for the
# same reason -- a single mis-captured quantity/price would otherwise
# corrupt a year's median (or worse, land as a spurious year-over-year
# "return"), exactly the failure mode the task this module serves is
# meant to avoid.
_NOT_FLAGGED = (
    "(l.ppb_flags IS NULL OR (instr(l.ppb_flags, 'OUTLIER') = 0"
    " AND instr(l.ppb_flags, 'QTY_SUSPECT') = 0"
    " AND instr(l.ppb_flags, 'DUP_CANDIDATE') = 0))"
)

# Eligibility thresholds (docs/analytics-methodology.md has the full
# reasoning for each):
MIN_LOTS_PER_PERIOD = 2   # a "median" of 1 lot is just that lot.
MIN_VALID_PERIODS = 3     # need at least 3 yearly points to call
                          # anything "historical".
MIN_SPAN_YEARS = 3        # first valid year to last valid year.
# First-valid-year -> peak-year span: guards against a single one-year
# jump being reported as "the" performance (confirmed risk: a peak in
# year 2 of a 3-year-minimum series would otherwise produce a CAGR from
# exactly one data point pair, the same "one anomalous lot decides the
# ranking" failure mode eligibility is meant to prevent in the first
# place).
MIN_PERFORMANCE_SPAN_YEARS = 2
# Year-over-year log-returns needed before a standard deviation means
# anything at all (stdev of 1 number is undefined/zero, not a real
# measurement).
MIN_RETURNS_FOR_VOLATILITY = 2
# Country rollup: how many eligible (wine_ref_id, vintage) series a
# country needs before its median performance is shown -- one or two
# series would let a single wine's number stand in for "a country".
MIN_COUNTRY_SERIES = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wine_analytics (
    wine_ref_id INTEGER NOT NULL,
    vintage INTEGER NOT NULL,
    n_periods INTEGER NOT NULL,
    n_lots INTEGER NOT NULL,
    first_period INTEGER,
    last_period INTEGER,
    peak_period INTEGER,
    first_median_eur REAL,
    max_median_eur REAL,
    performance_cagr REAL,
    n_returns INTEGER NOT NULL,
    volatility_log_return_stdev REAL,
    eligible_performance INTEGER NOT NULL,
    eligible_volatility INTEGER NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (wine_ref_id, vintage)
);
CREATE INDEX IF NOT EXISTS idx_wine_analytics_performance
    ON wine_analytics (eligible_performance, performance_cagr);
CREATE INDEX IF NOT EXISTS idx_wine_analytics_volatility
    ON wine_analytics (eligible_volatility, volatility_log_return_stdev);

CREATE TABLE IF NOT EXISTS country_analytics (
    country_code TEXT PRIMARY KEY,
    country_name TEXT,
    wine_record_count INTEGER NOT NULL,
    eligible_series_count INTEGER NOT NULL,
    median_performance_cagr REAL,
    computed_at TEXT NOT NULL
);
"""

_SERIES_QUERY = f"""
SELECT l.wine_ref_id, l.vintage_final, substr(l.lot_date, 1, 4),
       l.price_per_bottle_eur
FROM lots l
WHERE {PRICEABLE} AND l.wine_ref_id IS NOT NULL AND {_NOT_FLAGGED}
ORDER BY l.wine_ref_id, l.vintage_final
"""

# Separate from _SERIES_QUERY (no vintage grouping): the country vote is
# per WINE (a producer's country doesn't change across vintages), pooled
# over every priceable, unflagged lot regardless of which vintage it is
# -- more data for the vote than any single vintage's series would give.
_ORIGIN_VOTE_QUERY = f"""
SELECT l.wine_ref_id, l.origin_id, COUNT(*)
FROM lots l
WHERE {PRICEABLE} AND l.wine_ref_id IS NOT NULL AND l.origin_id IS NOT NULL
      AND {_NOT_FLAGGED}
GROUP BY l.wine_ref_id, l.origin_id
"""


def _boundary_scan(cursor, n_key_columns):
    """Yields ``(key, rows)`` for ``cursor``'s rows, already sorted so
    rows sharing the first ``n_key_columns`` columns are contiguous --
    same "sorted scan, not a pandas/dict groupby over the whole result"
    approach as data/forecast/data.py's own ``load_all_series`` (its own
    docstring: measured 40 minutes for a pandas groupby over ~120k tiny
    groups vs. low single-digit seconds for a boundary scan). Streams
    off the cursor rather than ``fetchall()``-ing everything up front,
    so peak memory is one group's rows, not the whole ~1.4M-row result."""
    current_key = None
    current_rows = []
    for row in cursor:
        key = row[:n_key_columns]
        if key != current_key:
            if current_key is not None:
                yield current_key, current_rows
            current_key, current_rows = key, []
        current_rows.append(row[n_key_columns:])
    if current_key is not None:
        yield current_key, current_rows


def compute_series_metrics(rows):
    """``rows`` is a list of ``(year_str, price)`` for one (wine_ref_id,
    vintage) series. Returns the full wine_analytics row (minus the key
    columns) -- see this module's docstring and docs/analytics-
    methodology.md for the formulas. Every numeric field is ``None``
    (not 0/NaN) when its own eligibility condition isn't met -- same
    "no point value without a real decision" convention as
    build_price_forecasts.py's INSUFFICIENT_DATA rows."""
    by_year = {}
    for year, price in rows:
        by_year.setdefault(int(year), []).append(price)

    valid_periods = sorted(
        (year, statistics.median(prices), len(prices))
        for year, prices in by_year.items()
        if len(prices) >= MIN_LOTS_PER_PERIOD
    )
    n_periods = len(valid_periods)
    result = {
        "n_periods": n_periods,
        "n_lots": sum(n for _, _, n in valid_periods),
        "first_period": None, "last_period": None, "peak_period": None,
        "first_median_eur": None, "max_median_eur": None,
        "performance_cagr": None, "n_returns": 0,
        "volatility_log_return_stdev": None,
        "eligible_performance": False, "eligible_volatility": False,
    }
    if n_periods == 0:
        return result

    first_period, first_median, _ = valid_periods[0]
    last_period = valid_periods[-1][0]
    result["first_period"] = first_period
    result["last_period"] = last_period

    if n_periods >= MIN_VALID_PERIODS and last_period - first_period >= MIN_SPAN_YEARS:
        peak_period, peak_median, _ = max(valid_periods, key=lambda p: p[1])
        if peak_period - first_period >= MIN_PERFORMANCE_SPAN_YEARS and first_median > 0:
            years = peak_period - first_period
            result["peak_period"] = peak_period
            result["first_median_eur"] = first_median
            result["max_median_eur"] = peak_median
            result["performance_cagr"] = (peak_median / first_median) ** (1 / years) - 1
            result["eligible_performance"] = True

    # Volatility: only ADJACENT-year pairs count as a real year-over-year
    # return -- a 5-year gap between two valid periods is not a 1-year
    # move, and must never be treated as one.
    returns = [
        math.log(m2 / m1)
        for (y1, m1, _), (y2, m2, _) in zip(valid_periods, valid_periods[1:])
        if y2 - y1 == 1 and m1 > 0 and m2 > 0
    ]
    result["n_returns"] = len(returns)
    if len(returns) >= MIN_RETURNS_FOR_VOLATILITY:
        result["volatility_log_return_stdev"] = statistics.stdev(returns)
        result["eligible_volatility"] = True
    return result


def _wine_origin_votes(conn):
    """``{wine_ref_id: {origin_id: lot_count}}`` -- one query (see
    ``_ORIGIN_VOTE_QUERY``'s own docstring), reused below both to pick
    each wine's majority-vote origin AND to total raw lot counts per
    country, rather than querying the same join twice."""
    votes = {}
    for wine_ref_id, origin_id, count in conn.execute(_ORIGIN_VOTE_QUERY):
        votes.setdefault(wine_ref_id, {})[origin_id] = count
    return votes


def _majority_origin(counts):
    """Ties broken by the smaller ``origin_id`` string -- arbitrary but
    deterministic, same spirit as forecast/eval.py's own documented
    tie-breaks."""
    return min(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]


def _build_wine_analytics(conn, computed_at):
    """Fills ``wine_analytics`` from a full boundary-scan over
    ``_SERIES_QUERY``'s sorted rows. Returns the row count."""
    wine_rows = []
    for (wine_ref_id, vintage), rows in _boundary_scan(
            conn.execute(_SERIES_QUERY), 2):
        metrics = compute_series_metrics(rows)
        wine_rows.append((
            wine_ref_id, vintage, metrics["n_periods"], metrics["n_lots"],
            metrics["first_period"], metrics["last_period"],
            metrics["peak_period"], metrics["first_median_eur"],
            metrics["max_median_eur"], metrics["performance_cagr"],
            metrics["n_returns"], metrics["volatility_log_return_stdev"],
            int(metrics["eligible_performance"]),
            int(metrics["eligible_volatility"]), computed_at,
        ))
    conn.executemany(
        "INSERT INTO wine_analytics (wine_ref_id, vintage, n_periods,"
        " n_lots, first_period, last_period, peak_period,"
        " first_median_eur, max_median_eur, performance_cagr, n_returns,"
        " volatility_log_return_stdev, eligible_performance,"
        " eligible_volatility, computed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        wine_rows)
    return len(wine_rows)


def _country_lot_counts(origin_votes, origin_to_country):
    """Totals priceable, unflagged lots per country from the same
    per-wine origin vote counts used for the majority vote (see
    ``_wine_origin_votes``'s own docstring on why this is one query,
    reused, rather than a second identical one)."""
    counts = {}
    for origin_counts in origin_votes.values():
        for origin_id, n in origin_counts.items():
            country = origin_to_country.get(origin_id)
            if country is not None:
                counts[country] = counts.get(country, 0) + n
    return counts


def _country_performances(conn, wine_country, origin_to_country):
    """``{country_code: [performance_cagr, ...]}`` over eligible-
    performance ``wine_analytics`` rows only, via each wine's majority-
    vote country (``wine_country``, from ``_wine_origin_votes`` +
    ``_majority_origin``) -- a wine absent from ``wine_country`` (no
    resolved-origin lots at all) contributes nothing, per country."""
    performances = {}
    rows = conn.execute(
        "SELECT wine_ref_id, performance_cagr FROM wine_analytics"
        " WHERE eligible_performance = 1")
    for wine_ref_id, performance_cagr in rows:
        origin_id = wine_country.get(wine_ref_id)
        country = origin_to_country.get(origin_id) if origin_id else None
        if country is not None:
            performances.setdefault(country, []).append(performance_cagr)
    return performances


def _build_country_analytics(conn, computed_at):
    """Fills ``country_analytics`` from the just-written
    ``wine_analytics`` table plus the origin-vote queries. Returns the
    row count."""
    origin_votes = _wine_origin_votes(conn)
    wine_country = {
        wine_ref_id: _majority_origin(counts)
        for wine_ref_id, counts in origin_votes.items()
    }
    origin_to_country = dict(conn.execute(
        "SELECT origin_id, country_code FROM wine_origins"))
    country_names = dict(conn.execute(
        "SELECT country_code, country_en FROM wine_origins"
        " WHERE country_en IS NOT NULL"))

    lot_counts = _country_lot_counts(origin_votes, origin_to_country)
    performances = _country_performances(
        conn, wine_country, origin_to_country)

    country_rows = []
    for country in sorted(set(lot_counts) | set(performances)):
        series = performances.get(country, [])
        median_perf = (
            statistics.median(series)
            if len(series) >= MIN_COUNTRY_SERIES else None)
        country_rows.append((
            country, country_names.get(country),
            lot_counts.get(country, 0), len(series), median_perf,
            computed_at,
        ))
    conn.executemany(
        "INSERT INTO country_analytics (country_code, country_name,"
        " wine_record_count, eligible_series_count,"
        " median_performance_cagr, computed_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        country_rows)
    return len(country_rows)


def build(conn, computed_at=None):
    """Computes and writes both tables. Idempotent (DELETE-then-INSERT
    each table wholesale, same convention as build_price_forecasts.py's
    own model_version delete+insert -- simpler here since there's no
    model_version-style partial key, a full rebuild always replaces
    everything).

    Returns ``(n_wine_rows, n_country_rows)`` for the caller to log."""
    computed_at = computed_at or datetime.datetime.now(
        datetime.timezone.utc).isoformat()

    conn.executescript(_SCHEMA)
    conn.execute("DELETE FROM wine_analytics")
    conn.execute("DELETE FROM country_analytics")

    n_wine = _build_wine_analytics(conn, computed_at)
    n_country = _build_country_analytics(conn, computed_at)

    conn.commit()
    return n_wine, n_country


def main():
    """CLI entry point: ``python3 -m analytics.build_analytics --db ...``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Pfad zur Master-DB")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    try:
        n_wine, n_country = build(conn)
    finally:
        conn.close()
    print(f"wrote {n_wine} wine_analytics rows, {n_country} "
         f"country_analytics rows")


if __name__ == "__main__":
    main()

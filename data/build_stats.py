"""Precompute step for ``GET /v1/stats`` (api/routes.py): fills the
``stats_summary`` singleton row (wine_count, price_record_count,
earliest/latest priceable lot_date) directly in the Master-DB -- same
"a build step fills a table the API only reads" pattern as
data/forecast/build_price_forecasts.py's ``price_forecasts``.

Must run AFTER a full DB rebuild (``build_db.py`` recreates the file from
scratch every run, tmp + ``os.replace`` -- ``stats_summary`` never
survives from a previous run), in the same place process.yml already runs
``forecast.build_price_forecasts``.

Measured on the real local DB (~1.48M PRICEABLE rows): the underlying
COUNT(*)/MIN/MAX(lot_date) query took 2-3.5s warm, 20-27s cold (under
concurrent disk I/O) -- too slow to run per request on the project's
2-vCPU server for a page every visitor hits (the pre-login hero page),
hence this precompute step instead of a live query in the API. api/db.py
still has a live-fallback path (cached) for a DB that hasn't had this
step run against it yet; this script is the normal, fast path.

``PRICEABLE``/``MIN_DATE`` are deliberately literal copies of api/db.py's
own ``PRICEABLE``/``STATS_MIN_DATE`` (MUST be kept in sync by hand), not
an import -- same decoupling convention as api/db.py's own
``FORECAST_MODEL_VERSION`` comment: data/ and api/ never import each
other's modules.

    python3 data/build_stats.py --db /path/to/wine_auction_prices.sqlite
"""
import argparse
import datetime
import sqlite3

PRICEABLE = (
    "l.lot_kind = 'SINGLE'"
    " AND l.vintage_status IN ('STRUCTURED', 'EXTRACTED')"
    " AND l.sold = 1"
    " AND l.price_per_bottle_eur IS NOT NULL"
    " AND l.price_kind IS NULL"
    " AND l.bottle_size_dl = 7.5"
    " AND l.lot_date IS NOT NULL"
)

MIN_DATE = "1900-01-01"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stats_summary (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    wine_count INTEGER NOT NULL,
    price_record_count INTEGER NOT NULL,
    earliest_price_date TEXT,
    latest_price_date TEXT,
    computed_at TEXT NOT NULL
);
"""


def build(conn, as_of):
    """Computes and (idempotently: delete-then-insert the single row,
    same convention as build_price_forecasts.build) writes
    ``stats_summary``. ``as_of`` (ISO date, upper clamp on lot_date
    alongside ``MIN_DATE``) is a parameter, not ``datetime.date.today()``
    inline, so a test can pin it."""
    wine_count = conn.execute("SELECT COUNT(*) FROM wines").fetchone()[0]
    price_record_count, earliest, latest = conn.execute(
        f"""
        SELECT COUNT(*), MIN(l.lot_date), MAX(l.lot_date)
        FROM lots l
        WHERE {PRICEABLE} AND l.lot_date >= ? AND l.lot_date <= ?
        """,
        (MIN_DATE, as_of)).fetchone()

    conn.executescript(_SCHEMA)
    conn.execute("DELETE FROM stats_summary WHERE id = 1")
    conn.execute(
        "INSERT INTO stats_summary (id, wine_count, price_record_count,"
        " earliest_price_date, latest_price_date, computed_at)"
        " VALUES (1, ?, ?, ?, ?, ?)",
        (wine_count, price_record_count, earliest, latest,
         datetime.datetime.now(datetime.timezone.utc).isoformat()))
    conn.commit()
    return {
        "wine_count": wine_count, "price_record_count": price_record_count,
        "earliest_price_date": earliest, "latest_price_date": latest,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Pfad zur Master-DB")
    parser.add_argument(
        "--as-of", default=None,
        help="ISO-Datum, oberer Clamp fuer lot_date (Default: heute)")
    args = parser.parse_args()

    as_of = args.as_of or datetime.date.today().isoformat()
    conn = sqlite3.connect(args.db)
    try:
        stats = build(conn, as_of)
    finally:
        conn.close()
    print(f"wrote stats_summary (as_of={as_of}): {stats}")


if __name__ == "__main__":
    main()

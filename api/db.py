"""DB access layer for the price API -- read-only SQLite connections.

Split out of main.py (Phase 1 "Fundament" REST/OpenAPI rework) so routes.py
can stay focused on endpoint shape; DB_PATH stays the single source of truth
here, read fresh per-connection, which is what lets tests monkeypatch
``db.DB_PATH`` directly (see test_main.py's setUp()).

Everything below except ``_conn`` is this module's real public API --
routes.py calls ``query``/``with_conn``/``PRICEABLE``/``default_vintage``
directly, so none of them are underscore-prefixed (review finding: an
earlier version of this split kept the old main.py's private-by-convention
names even though routes.py was always meant to call them -- a naming
convention that doesn't match what's actually public invites a future
db.py refactor to break routes.py by accident). ``_conn`` stays private:
only ``with_conn`` calls it.
"""
import logging
import os
import sqlite3

from fastapi import HTTPException

DB_PATH = os.environ.get(
    "DB_PATH", "/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite")

# Literal, not imported -- same reasoning as the "next"/"12m" horizon
# literals in routes.py: the API has no dependency on the heavier forecast
# package. MUST match data/forecast/build_price_forecasts.py's
# MODEL_VERSION. Several model_versions can coexist in price_forecasts
# across a backtest/recalibration transition, so the endpoint must pin
# itself to the one it's meant to serve, not whichever row it reads last.
FORECAST_MODEL_VERSION = "local_level-conformal-v1"

# A lot only contributes a comparable per-bottle price when it's a single
# wine (not a MIXED/UNKNOWN lot_kind -- see data/wine_resolution/
# mixed_lots.py), has a resolved vintage (vintage_status STRUCTURED/
# EXTRACTED, not NV/AMBIGUOUS/CONFLICT/...), and has both a date and a
# price_per_bottle_eur (already FX- and bottle-size-normalized by
# data/build_db.py's _fill_price_per_bottle). Shared by every endpoint
# that counts or charts price observations, so "lot_count" and the chart
# always mean the same thing. Always used against ``lots`` aliased ``l``.
#
# Review fix: price_per_bottle_eur IS NOT NULL also admits idealwine's own
# COTE valuations (price_kind='COTE', data/build_db.py's
# _flag_cote_prices, D11) -- an estimate, not a competitive sale -- which
# would otherwise inflate lot_count, skew the default-vintage pick, and
# plot as if it were a real auction result. Excluded the same way
# data/build_db.py's own forecast_input view already excludes it.
#
# Review fix: price_per_bottle_eur IS NOT NULL does NOT imply a confirmed
# sale -- neither _apply_premium_policy nor _fill_price_per_bottle
# (data/build_db.py) check ``sold`` before deriving realised_price/
# price_per_bottle_eur from a recorded hammer_price, so a lot whose
# reserve was never met but still carries a hammer/highest-bid figure
# would otherwise plot as a completed sale. forecast_input's own ``sold
# = 1`` clause (D14) is the precedent; its own comment there notes ``sold
# IS NULL`` must be checked explicitly (NULL IS NOT 0 in SQL), which
# ``sold = 1`` already does correctly (excludes NULL too).
#
# Review fix: price_per_bottle_eur already normalizes currency and divides
# by bottle_size_dl/7.5, but that conversion does not remove the real
# price premium a large format (magnum, etc.) commands over a standard
# bottle -- mixing sizes into one series is a second "different product,
# not a unit-conversion issue" case, same reasoning as vintage (see
# data/build_db.py's own D15, which scopes a comparable forecast series by
# (wine_ref_id, vintage, size_class=bottle_size_dl), never by vintage
# alone). Restricted to the standard 750ml bottle rather than adding a
# second (format) picker next to the vintage one -- MVP scope; a wine
# whose history is magnum-only will show no chart rather than a
# size-mixed one.
PRICEABLE = (
    "l.lot_kind = 'SINGLE'"
    " AND l.vintage_status IN ('STRUCTURED', 'EXTRACTED')"
    " AND l.sold = 1"
    " AND l.price_per_bottle_eur IS NOT NULL"
    " AND l.price_kind IS NULL"
    " AND l.bottle_size_dl = 7.5"
    " AND l.lot_date IS NOT NULL"
)


def escape_like(value):
    """Escape SQL LIKE metacharacters so literal ``%``/``_`` in user input
    can't be (mis)read as wildcards."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _conn():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    # SQLite's LIKE is case-insensitive only for ASCII letters by default;
    # register a Unicode-aware lower() (Python's str.lower()) so e.g.
    # "graubünden" matches "GRAUBÜNDEN".
    conn.create_function(
        "ulower", 1, lambda s: s.lower() if s is not None else None)
    conn.row_factory = sqlite3.Row
    return conn


def with_conn(fn):
    """Open one read-only connection, run ``fn(conn)``, always close it.

    Any DB-level failure (unreachable file, locked DB) becomes a clean 503
    instead of an unhandled 500. Shared by every endpoint so a logically
    single request -- even one that needs two statements, like /prices
    picking a default vintage and then fetching its series -- opens only
    one connection (review finding: two ``query()`` calls in one request
    doubled connection/UDF-registration overhead on that path).
    """
    try:
        conn = _conn()
    except sqlite3.Error:
        logging.exception("failed to open %s", DB_PATH)
        raise HTTPException(503, "database unavailable") from None
    try:
        return fn(conn)
    except sqlite3.Error:
        logging.exception("query failed")
        raise HTTPException(503, "database query failed") from None
    finally:
        conn.close()


def query(sql, params=()):
    return with_conn(lambda conn: conn.execute(sql, params).fetchall())


def default_vintage(conn, wine_id):
    """The vintage with the most priceable observations for ``wine_id``,
    or ``None`` if it has none -- the shared "no vintage given" default
    for both /prices and /forecast, so a future fix to this rule (tie-
    break, lot_kind exclusion, ...) can't apply to one and not the
    other (review finding: this used to be copy-pasted per endpoint)."""
    top = conn.execute(
        f"""
        SELECT l.vintage_final AS vintage, COUNT(*) AS n
        FROM lots l
        WHERE l.wine_ref_id = ? AND {PRICEABLE}
        GROUP BY l.vintage_final ORDER BY n DESC LIMIT 1
        """,
        (wine_id,)).fetchone()
    return None if top is None else top["vintage"]

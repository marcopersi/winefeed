#!/usr/bin/env python3
"""Build wine_auction_prices.sqlite from scratch (repeatable, deterministic).

Reads all structured auction data (14 JSON houses in the Google Drive archive
plus the Wermuth and Steinfels Excel/CSV in the winefeed repo) and writes a
single normalized SQLite database.

Every run drops and recreates the schema, so the result is fully reproducible:
    python3 build_db.py            # full build
    python3 build_db.py --limit 20 # dry run on a few files per house
    python3 build_db.py --dry-run  # no write
"""
import argparse
import bisect
import csv
import datetime
import glob
import html
import json
import unicodedata
import math
import os
import re
import hashlib
import sqlite3
import statistics
import subprocess
import sys
import zipfile

import openpyxl
import pdfplumber
from bs4 import BeautifulSoup
from collections import defaultdict

from wine_resolution.bottle import BOTTLE_FORMATS

# Source of raw auction data. Override via env vars:
#   ARCHIVE_PATH=/path/to/archive DB_PATH=/path/to/output.sqlite python3 build_db.py
ARCHIVE = os.environ.get("ARCHIVE_PATH", os.path.expanduser(
    "~/Library/CloudStorage/GoogleDrive-persi.marco@gmail.com/"
    "Meine Ablage/Wein/WeinAuktionspreise"))

# Repo root (contains the Wermuth/Steinfels Excel files). The SQLite output goes
# to the Samsung disk by default (it is the master copy and is not committed).
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(SCRIPT_DIR)
DB_PATH = os.environ.get(
    "DB_PATH", "/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite")

# --------------------------------------------------------------------------- #
# Schema
# --------------------------------------------------------------------------- #

SCHEMA = """
DROP TABLE IF EXISTS provider_effects;
DROP TABLE IF EXISTS wine_varieties;
DROP TABLE IF EXISTS wine_origin_mappings;
DROP TABLE IF EXISTS wine_alias_resolutions;
DROP TABLE IF EXISTS wine_alias_observations;
DROP TABLE IF EXISTS build_metrics;
DROP TABLE IF EXISTS build_inputs;
DROP TABLE IF EXISTS builds;
DROP TABLE IF EXISTS lots;
DROP TABLE IF EXISTS wine_origins;
DROP TABLE IF EXISTS wines;
DROP TABLE IF EXISTS auctions;
DROP TABLE IF EXISTS providers;

CREATE TABLE providers (
  id   INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE auctions (
  id          INTEGER PRIMARY KEY,
  provider_id INTEGER NOT NULL REFERENCES providers(id),
  auction_id  TEXT,
  title       TEXT,
  auction_date TEXT,
  location    TEXT,
  currency    TEXT,
  price_basis TEXT,
  source_url  TEXT,
  scraped_at  TEXT,
  UNIQUE(provider_id, auction_id)
);

-- canonical_name_ci/producer_ci: Unicode-lowercased (Python str.lower(),
-- same semantics as the API's old per-row ulower() SQLite UDF -- see
-- docs/data-api-security-plan.md backlog Ticket 6) but otherwise
-- untouched -- no accent-folding, no punctuation stripping, no
-- abbreviation expansion. Deliberately NOT canonical_key/producer_key
-- (data/wine_resolution/normalize.py's heavier normalization, built for
-- alias-key equality matching, not substring search -- its "ch"->
-- "chateau" word expansion and accent-folding would silently change
-- /v1/search's results). Lets the API's LIKE-based substring search run
-- as plain SQL (case-insensitive compare precomputed once at build
-- time) instead of invoking a Python callback per row per query.
CREATE TABLE wines (
  id               INTEGER PRIMARY KEY,
  stable_key       TEXT NOT NULL UNIQUE,
  canonical_name   TEXT NOT NULL,
  canonical_key    TEXT NOT NULL,
  canonical_name_ci TEXT NOT NULL,
  producer         TEXT,
  producer_key     TEXT,
  producer_ci      TEXT,
  region           TEXT,
  appellation      TEXT,
  classification   TEXT,
  canonical_source TEXT NOT NULL,
  resolver_version TEXT NOT NULL,
  review_status    TEXT NOT NULL,
  CHECK (trim(canonical_name) <> ''),
  CHECK (review_status IN (
    'AUTO_RESOLVED', 'CURATED', 'AMBIGUOUS', 'REVIEW_REQUIRED'
  ))
);

CREATE TABLE wine_origins (
  origin_id              TEXT PRIMARY KEY,
  country_code           TEXT,
  country_de             TEXT,
  country_fr             TEXT,
  country_en             TEXT,
  region_canonical       TEXT,
  region_de              TEXT,
  region_fr              TEXT,
  region_en              TEXT,
  appellation_canonical  TEXT,
  record_level           TEXT,
  appellation_type       TEXT,
  legal_scheme           TEXT,
  legal_status           TEXT,
  source_authority       TEXT,
  source_url             TEXT,
  legal_basis_url        TEXT,
  validated_on           TEXT,
  auction_lots_observed  INTEGER,
  notes_de               TEXT,
  notes_fr               TEXT,
  notes_en               TEXT
);

CREATE TABLE wine_origin_mappings (
  id                  INTEGER PRIMARY KEY,
  source_file         TEXT,
  raw_value           TEXT,
  raw_lots            INTEGER,
  raw_source          TEXT,
  raw_country_code    TEXT,
  normalized_value    TEXT,
  match_status        TEXT,
  match_confidence    REAL,
  target_origin_id    TEXT REFERENCES wine_origins(origin_id),
  target_record_level TEXT,
  match_reason        TEXT
);

CREATE TABLE lots (
  id                  INTEGER PRIMARY KEY,
  auction_id          INTEGER NOT NULL REFERENCES auctions(id),
  lot_no              TEXT,
  lot_date            TEXT,
  source_file         TEXT,
  source_file_sha256  TEXT,
  source_record_locator TEXT,
  source_record_hash  TEXT,
  raw_wine            TEXT,
  raw_producer        TEXT,
  raw_vintage         TEXT,
  source_lot_key      TEXT,
  wine                TEXT,
  wine_ref_id         INTEGER REFERENCES wines(id),
  producer            TEXT,
  vintage             INTEGER,
  region              TEXT,
  appellation         TEXT,
  origin_id           TEXT REFERENCES wine_origins(origin_id),
  origin_status       TEXT,
  classification      TEXT,
  color               TEXT,
  vintage_raw         TEXT,
  vintage_extracted   INTEGER,
  vintage_final       INTEGER,
  vintage_status      TEXT,
  vintage_rule_id     TEXT,
  vintage_evidence_text TEXT,
  lot_kind            TEXT,
  mixed_reason        TEXT,
  mixed_rule_id       TEXT,
  mixed_lot           INTEGER,
  quantity            INTEGER,
  bottle_size_dl      REAL,
  estimate_low        REAL,
  estimate_high       REAL,
  hammer_price        REAL,
  buyer_premium       REAL,
  realised_price      REAL,
  fees                REAL,
  tax_amount          REAL,
  total_price         REAL,
  price_source        TEXT,
  price_basis         TEXT,
  currency            TEXT,
  fx_rate             REAL,
  fx_target_currency  TEXT,
  fx_rate_date        TEXT,
  fx_status           TEXT,
  sold                INTEGER,
  condition_text      TEXT,
  description         TEXT,
  source_url          TEXT,
  scraped_at          TEXT,
  is_ohk              INTEGER,
  note                TEXT,
  price_per_bottle    REAL,
  size_assumed        INTEGER,
  price_per_bottle_eur REAL,
  ppb_flags           TEXT,
  price_kind          TEXT,
  CHECK (vintage_final IS NULL OR vintage_final BETWEEN 1700 AND 2100),
  CHECK (lot_kind IS NULL OR lot_kind IN ('SINGLE', 'MIXED', 'UNKNOWN')),
  CHECK (lot_kind <> 'MIXED' OR wine_ref_id IS NULL),
  CHECK (vintage_status IS NULL OR vintage_status IN (
    'STRUCTURED', 'EXTRACTED', 'NV', 'MV', 'MISSING',
    'AMBIGUOUS', 'CONFLICT', 'INVALID'
  )),
  CHECK (fx_status IS NULL OR fx_status IN ('MISSING')),
  CHECK (size_assumed IS NULL OR size_assumed = 1),
  CHECK (price_kind IS NULL OR price_kind IN ('COTE'))
);

CREATE TABLE wine_alias_observations (
  id                 INTEGER PRIMARY KEY,
  provider_id        INTEGER NOT NULL REFERENCES providers(id),
  alias_raw          TEXT NOT NULL,
  alias_key          TEXT NOT NULL,
  producer_raw       TEXT,
  producer_key       TEXT,
  region_raw         TEXT,
  region_key         TEXT,
  source_lot_id      INTEGER REFERENCES lots(id),
  evidence_count     INTEGER NOT NULL,
  normalizer_version TEXT NOT NULL
);

CREATE TABLE wine_alias_resolutions (
  id                INTEGER PRIMARY KEY,
  scope_key         TEXT NOT NULL,
  alias_key         TEXT NOT NULL,
  discriminator_key TEXT NOT NULL,
  wine_id           INTEGER REFERENCES wines(id),
  resolution_status TEXT NOT NULL,
  resolution_method TEXT NOT NULL,
  confidence        REAL,
  rule_version      TEXT NOT NULL,
  reason            TEXT,
  UNIQUE(scope_key, alias_key, discriminator_key),
  CHECK (resolution_status IN (
    'RESOLVED', 'AMBIGUOUS', 'UNRESOLVED', 'IGNORED'
  ))
);

CREATE TABLE wine_varieties (
  id           INTEGER PRIMARY KEY,
  wine_id      INTEGER NOT NULL REFERENCES wines(id),
  variety_name TEXT NOT NULL,
  color        TEXT,
  UNIQUE(wine_id, variety_name)
);

CREATE TABLE builds (
  id                    TEXT PRIMARY KEY,
  started_at            TEXT NOT NULL,
  completed_at          TEXT,
  input_manifest_sha256 TEXT NOT NULL,
  loader_version        TEXT NOT NULL,
  normalizer_version    TEXT NOT NULL,
  resolver_version      TEXT NOT NULL,
  python_version        TEXT NOT NULL,
  sqlite_version        TEXT NOT NULL,
  status                TEXT NOT NULL
);

CREATE TABLE build_inputs (
  build_id         TEXT NOT NULL REFERENCES builds(id),
  source_file      TEXT NOT NULL,
  source_file_sha256 TEXT NOT NULL,
  file_size        INTEGER NOT NULL,
  PRIMARY KEY (build_id, source_file)
);

CREATE TABLE build_metrics (
  build_id TEXT NOT NULL REFERENCES builds(id),
  provider TEXT NOT NULL,
  metric   TEXT NOT NULL,
  value    INTEGER NOT NULL,
  PRIMARY KEY (build_id, provider, metric)
);

-- Market FX rates (EODHD, cached by fetch_fx.py): units of `currency` per
-- 1 EUR on `date` (calendar days with a quote only; consumers look up as-of).
CREATE TABLE fx_rates (
  currency TEXT NOT NULL,
  date     TEXT NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  per_eur  REAL NOT NULL CHECK (per_eur > 0 AND per_eur < 1e6),
  source   TEXT NOT NULL,
  PRIMARY KEY (currency, date)
) WITHOUT ROWID;

-- D8/D9 (price-prediction-plan.md): house/lot effects, fixed-effects
-- estimated once over all of forecast_input (forecast/models.py's
-- fit_provider_effects) and persisted here so Stufe 1's baselines and
-- Stufe 2's Local-Level model can both subtract the SAME house offset
-- from `y` before fitting ("vorher herausrechnen, Rest geht ins
-- Kalman-Modell") -- not recomputed ad hoc inside either model family,
-- which would risk the two drifting onto different offsets. Populated
-- by build_wines.py (same split as wine_alias_observations/
-- wine_varieties above: schema lives here, population there), not by
-- the forecast package itself (G6: forecast/ is read-only on the
-- master DB).
CREATE TABLE provider_effects (
  provider_id INTEGER PRIMARY KEY REFERENCES providers(id),
  offset      REAL NOT NULL,
  n_obs       INTEGER NOT NULL
);

CREATE INDEX idx_lots_auction ON lots(auction_id);
CREATE INDEX idx_lots_wine ON lots(wine);
CREATE INDEX idx_lots_hammer ON lots(hammer_price);
CREATE INDEX idx_lots_wine_ref ON lots(wine_ref_id);
CREATE INDEX idx_lots_lot_kind ON lots(lot_kind);
CREATE INDEX idx_lots_source_lot_key ON lots(source_lot_key);
-- Backs forecast_input's series-recency window function (PARTITION BY
-- wine_ref_id, vintage_final, bottle_size_dl) -- Gate-G0 review finding:
-- without it, every query of that view re-sorts the whole table.
CREATE INDEX idx_lots_wine_ref_vintage_size
    ON lots(wine_ref_id, vintage_final, bottle_size_dl);

CREATE VIEW single_wine_prices AS
SELECT *
FROM lots
WHERE lot_kind = 'SINGLE'
  AND wine_ref_id IS NOT NULL
  AND vintage_status IN ('STRUCTURED', 'EXTRACTED');

-- 0.7: per-series input for Stufe 1-5's forecasting models. Builds on
-- single_wine_prices (already SINGLE/resolved/clean-vintage) rather than
-- lots directly, so a lot with an unreliable vintage (NV/MV/MISSING/
-- AMBIGUOUS/CONFLICT/INVALID -- see vintage_status's CHECK) never lands
-- in a (wine_ref_id, vintage, size_class) series under some fallback
-- vintage value.
--
-- D14: sold = 1 only (not "IS NOT 0" -- that would also admit
-- sold IS NULL, since NULL IS NOT 0 is true in SQL's three-valued
-- logic; the ~62% sold-unknown rows are deliberately excluded, D14).
-- D11: price_kind='COTE' (idealwine's own valuation, not a competitive
-- sale) excluded -- NOT implied by price_per_bottle_eur IS NOT NULL,
-- since _fill_price_per_bottle computes it for COTE rows too.
-- OUTLIER/QTY_SUSPECT/DUP_CANDIDATE (0.6) excluded via substring match
-- on ppb_flags, not LIKE -- '_' is a single-char wildcard in SQLite
-- LIKE and both flag names contain one (see _report_06_flags's own
-- fix for the same pitfall). fx_status='MISSING' is NOT repeated here:
-- confirmed empirically (0 rows in the live DB) that it can't coexist
-- with a non-NULL price_per_bottle_eur, since both are driven by the
-- same fx_rate IS NULL condition in _apply_fx_rates/_fill_price_per_bottle.
-- lot_date IS NOT NULL: a price observation with no date has no place
-- on a time axis, so it's useless to every Stufe 1-5 model regardless
-- of the 36-month check below.
--
-- D15: a whole series (wine_ref_id, vintage, size_class) is included
-- only while its most recent observation is <= 36 months old. This is
-- evaluated against date('now') (query time), not the DB's own build
-- date or latest lot_date -- intentional: as real time passes without
-- a new sale, a series should fall out of "active" on its own, the
-- same way it would gain new rows on the next monthly ingest, without
-- needing a rebuild to notice the series has gone quiet.
--
-- Gate-G0 review fix: "most recent observation" must be computed over
-- ALL real sales (sold=1/lot_date/price/price_kind -- NOT also the
-- OUTLIER/QTY_SUSPECT/DUP_CANDIDATE flags). The original version
-- computed MAX(lot_date) OVER (...) inside the very same subquery
-- whose WHERE clause already excluded flagged rows; per SQL's standard
-- evaluation order (WHERE before window functions), that MAX() only
-- ever saw rows that had already survived every 0.6 flag filter. A
-- wine whose only recent sale happened to be flagged OUTLIER (still a
-- genuine, if price-anomalous, auction result) or QTY_SUSPECT (a case
-- lot) would then have its recency judged only by its older, unflagged
-- sales -- silently dropping the ENTIRE series, including otherwise-
-- clean older rows that should still qualify, even though the wine is
-- demonstrably still being actively traded.
--
-- Fixed via a `WITH eligible AS (...)` CTE: the window function is
-- computed ONCE, over rows filtered only by sold/lot_date/price/
-- price_kind (not ppb_flags) -- a single pass, no second join/subquery
-- re-scanning single_wine_prices. The ppb_flags exclusion and the
-- 36-month recency check are then both applied together in the outer
-- SELECT, against that one already-computed `series_last_obs`.
CREATE VIEW forecast_input AS
WITH eligible AS (
    SELECT
        s.id AS lot_id,
        s.wine_ref_id,
        s.vintage_final AS vintage,
        s.bottle_size_dl AS size_class,
        s.lot_date,
        s.auction_id,
        a.provider_id,
        s.price_per_bottle_eur,
        s.ppb_flags,
        MAX(s.lot_date) OVER (
            PARTITION BY s.wine_ref_id, s.vintage_final, s.bottle_size_dl
        ) AS series_last_obs
    FROM single_wine_prices s
    JOIN auctions a ON s.auction_id = a.id
    WHERE s.sold = 1
      AND s.lot_date IS NOT NULL
      AND s.price_per_bottle_eur IS NOT NULL
      AND s.price_kind IS NULL
)
SELECT lot_id, wine_ref_id, vintage, size_class, lot_date, auction_id,
       provider_id, price_per_bottle_eur
FROM eligible
WHERE series_last_obs >= date('now', '-36 months')
  AND (ppb_flags IS NULL
       OR (instr(ppb_flags, 'OUTLIER') = 0
           AND instr(ppb_flags, 'QTY_SUSPECT') = 0
           AND instr(ppb_flags, 'DUP_CANDIDATE') = 0));
"""

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"])}


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def to_float(v):
    """Best-effort numeric conversion (US/UK thousands separator)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        return None
    s = str(v).strip()
    s = s.replace("$", "").replace("€", "").replace("£", "")
    s = s.replace("HK$", "").replace("CHF", "").replace("\u00a0", "")
    s = s.replace(" ", "")
    if s in ("", "-", "null", "None", "—"):
        return None
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        # "1,434" -> thousands ; "1,5" -> decimal
        if re.fullmatch(r"\d{1,3},\d{3}(,\d{3})*", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def euro_int(v):
    """European thousands format: '8.060' -> 8060, '10.000' -> 10000."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        return to_float(v.get("value"))
    s = str(v).strip().replace("€", "").replace(" ", "").replace("\u00a0", "")
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def to_int(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, bool):
        return None
    s = str(v).strip()
    if s in ("", "null", "None"):
        return None
    m = re.search(r"-?\d+", s.replace(",", ""))
    return int(m.group()) if m else None


def parse_date(v):
    if not v:
        return None
    if isinstance(v, dict):
        for k in ("closed", "acceptsBids", "startsToClose", "published"):
            if v.get(k):
                v = v[k]
                break
        else:
            return None
    s = str(v).strip()
    if s.startswith("20") and len(s) >= 10 and s[4] == "-":
        return s[:10]
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"(\d{1,2})\s+(\w{3,9})\.?\s+(\d{4})", s)
    if m:
        mon = MONTHS.get(m.group(2).lower()[:3])
        if mon:
            return f"{m.group(3)}-{mon:02d}-{int(m.group(1)):02d}"
    return None


def ym_date(year, month):
    """Year+month -> ISO-ish date (first of month)."""
    if year is None:
        return None
    if month is None:
        return f"{int(year)}-01-01"
    return f"{int(year)}-{int(month):02d}-01"


def parse_dl(v):
    """Bottle size hints -> deciliters (7.5 = 750 ml)."""
    if v is None or v == "":
        return None
    s = str(v).lower()
    # Confirmed real bug: "double magnum" (3L) contains the substring
    # "magnum", so the plain-magnum check below must not run first or
    # every Double Magnum silently resolves to 15.0 (1.5L) instead of
    # 30.0 -- a silent 2x error. Checked before the generic check, not
    # instead of it, since a bare "3l" still needs its own branch for
    # text that doesn't also say "magnum". The SAME silent 2x error
    # recurred under dobiaschofsky's own German spelling (confirmed
    # live, A-133 lot 1940/A-141 lot 1616: "Doppel-Magnumflasche") --
    # "double magnum" alone didn't catch it.
    if ("double magnum" in s or "doppel-magnum" in s or "doppelmagnum" in s
            or "3l" in s or "3000ml" in s):
        return 30.0
    # Senior-review finding: "jeroboam" used to be bundled into the
    # branch above, unconditionally resolving to the Champagne (3l)
    # convention -- inconsistent with every OTHER jeroboam-ambiguity
    # resolution added this session (christies' producer-name
    # heuristic, weinauktion's bare-name fallback), both of which
    # default to the Bordeaux (5l) convention when no producer signal
    # says otherwise. This function has no title/producer parameter at
    # all (5 unrelated generic loaders -- ackerwines, idealwine, hdh,
    # winefields, koppe -- share it), so it can never do the full
    # disambiguation; it can only match those other paths' DEFAULT,
    # which this now does.
    if "jeroboam" in s:
        return 50.0
    if "magnum" in s or "1.5" in s or "1500" in s:
        return 15.0
    if "half" in s or "375" in s or "3.75" in s:
        return 3.75
    # Named large formats beyond magnum/jeroboam -- unambiguous, same dl
    # values already established elsewhere (wine_resolution/bottle.py's
    # BOTTLE_FORMATS). Confirmed real bug: these raw hints (e.g.
    # ackerwines' own ``bottle_size_raw``: "imperial" 3,927x,
    # "methuselah" 1,335x, "salmanazar" 386x, "nebuchadnezzar" 113x,
    # "balthazar" 95x, "melchior" 62x, "rehoboam" 31x) were silently
    # falling through to None -- i.e. the caller's 7.5 dl default --
    # even though the raw data states the size explicitly. Checked
    # before the generic numeric cl/ml/l regex below for the same reason
    # as double-magnum/magnum above: an unrelated number elsewhere in
    # the same raw hint (a case count, a typo) must not silently outrank
    # an unambiguous named-format word.
    if "rehoboam" in s:
        return 45.0
    if "imperial" in s or "impérial" in s or "methuselah" in s:
        return 60.0
    if "salmanazar" in s:
        return 90.0
    if "balthazar" in s:
        return 120.0
    if "nebuchadnezzar" in s:
        return 150.0
    if "melchior" in s:
        return 180.0
    # Senior-review finding: no trailing \b after the unit alternation
    # meant a digit immediately followed by any word merely STARTING
    # with "l" (or "cl"/"ml") matched with zero sanity-checking and
    # returned immediately, bypassing the 1-60 range guard on the
    # fallback path below entirely (e.g. "15lbs" -> wrongly 150.0dl).
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ml|cl|l)\b", s)
    if m:
        n = float(m.group(1))
        unit = m.group(2)
        if unit == "ml":
            return n / 100
        if unit == "cl":
            return n / 10
        return n * 10
    f = to_float(v)
    if f is not None and 1 <= f <= 60:
        return f
    return None


def parse_qty_text(v):
    """'2 Bottles 750ml' -> 2."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"(\d+)", str(v))
    return int(m.group(1)) if m else None


_ZACKY_BARE_COUNT_RE = re.compile(r"\s*\d+(?:\.\d+)?\s*")


def zacky_bottle_size_dl(quantity_text):
    """0.4/D19: confirmed real bug -- zacky's ``quantity`` field is the only
    source of bottle size for this house ("1 Bottle 750ml", "1 Magnum
    1.5L"), but many lots have no size stated at all, just a bare count
    ("1", "6", "12"). Passed straight to ``parse_dl``, its final fallback
    (any bare number 1-60 is a direct dl value -- meant for *other*
    callers that pass an explicit size field, e.g. dorotheum's "size") then
    misreads that bare count as a size: 24,129 lots ended up with
    ``bottle_size_dl=1.0`` ("1" bottle read as 1 deciliter). Bare-count
    text has no size info to extract, so it must not reach that fallback
    at all.

    Review fix: the guard matches an optional decimal part too (not just
    bare digits) -- the archived data's ``quantity`` field is currently
    always a plain JSON ``int`` or a descriptive string, never a decimal
    number, so ``str(int)`` (e.g. "6") always matched the digits-only
    pattern already; but a decimal-shaped bare count (e.g. "6.0", or a
    future scrape generation that emits ``quantity`` as a JSON float)
    would silently slip past a digits-only regex and reach ``parse_dl``'s
    bare-number fallback -- reproducing this exact bug for that shape."""
    if quantity_text is not None and _ZACKY_BARE_COUNT_RE.fullmatch(
            str(quantity_text)):
        return None
    return parse_dl(quantity_text)


# Fixed auction location for houses bound to one physical saleroom. Houses with
# per-auction locations (sothebys, christies) pass ``location`` explicitly.
PROVIDER_LOCATIONS = {
    "weinboerse": "Zürich",
    "steinfels": "Zürich",
    "baghera": "Genf",
    "dobiaschofsky": "Bern",
    "wermuth-sa": "Zürich",
    "franzwermuth": "Dietikon",
    "koppe": "Deutschland",
    "weinauktionator": "Deutschland",
    "finarte": "Italien",
    "pandolfini": "Italien",
    "besch-cannes": "Cannes",
    "dorotheum": "Wien",
    "hdh": "Chicago",
    "langtons": "Sydney",
    "idealwine": "Paris",
    "munich-wine-company": "München",
    "winebarrel": "Zürich",
    "winefields": "Amsterdam",
    "zacky": "New York",
    "bestwineauctions": "Belgien",
    "ackerwines": "New York",
}


# --------------------------------------------------------------------------- #
# Insert helpers
# --------------------------------------------------------------------------- #

class Builder:
    def __init__(self, conn):
        self.conn = conn
        self.provider_ids = {}
        self.source_file = None
        self.source_idx = 0

    def provider(self, name):
        if name not in self.provider_ids:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO providers(name) VALUES (?)", (name,))
            if cur.rowcount == 1:
                self.provider_ids[name] = cur.lastrowid
            else:
                row = self.conn.execute(
                    "SELECT id FROM providers WHERE name = ?",
                    (name,)).fetchone()
                self.provider_ids[name] = row[0]
        return self.provider_ids[name]

    def set_source(self, source_file):
        """Set provenance context for the following add_lot calls."""
        self.source_file = os.path.relpath(source_file, ARCHIVE)
        self.source_idx = 0

    def add_auction(self, provider, auction_id, title=None, date=None,
                    currency=None, price_basis=None, source_url=None,
                    scraped_at=None, location=None):
        pid = self.provider(provider)
        location = location or PROVIDER_LOCATIONS.get(provider)
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO auctions(provider_id, auction_id, title,"
            " auction_date, location, currency, price_basis, source_url,"
            " scraped_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, auction_id, title, date, location, currency, price_basis,
             source_url, scraped_at))
        if cur.rowcount == 1:
            return cur.lastrowid
        row = self.conn.execute(
            "SELECT id FROM auctions WHERE provider_id=? AND auction_id=?",
            (pid, auction_id)).fetchone()
        return row[0]

    def add_lot(self, auction_id, row):
        wine = row.get("wine")
        producer = row.get("producer")
        vintage = row.get("vintage")
        raw_wine = row.get("raw_wine") if "raw_wine" in row else wine
        raw_producer = row.get("raw_producer") if "raw_producer" in row else producer
        raw_vintage = row.get("raw_vintage")
        if raw_vintage is None and vintage is not None:
            raw_vintage = str(vintage)
        source_file = row.get("source_file", self.source_file)
        source_record_locator = row.get("source_record_locator")
        if source_record_locator is None:
            source_record_locator = f"lots[{self.source_idx}]"
            self.source_idx += 1
        cur = self.conn.execute(
            "INSERT INTO lots(auction_id, lot_no, lot_date, source_file,"
            " source_record_locator, raw_wine, raw_producer, raw_vintage,"
            " source_lot_key, wine, wine_ref_id, producer, vintage, region,"
            " appellation, classification, color, quantity, bottle_size_dl,"
            " estimate_low, estimate_high, hammer_price, buyer_premium,"
            " realised_price, fees, tax_amount, total_price, price_source,"
            " price_basis, currency, fx_rate, fx_target_currency,"
            " sold, mixed_lot,"
            " condition_text, description, source_url, scraped_at,"
            " is_ohk, note, price_per_bottle, size_assumed)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?,?)",
            (auction_id, row.get("lot_no"), row.get("lot_date"),
             source_file, source_record_locator,
             raw_wine, raw_producer, raw_vintage,
             row.get("source_lot_key"), wine, row.get("wine_ref_id"),
             producer, vintage, row.get("region"),
             row.get("appellation"), row.get("classification"),
             row.get("color"), row.get("quantity"),
             row.get("bottle_size_dl"), row.get("estimate_low"),
             row.get("estimate_high"), row.get("hammer_price"),
             row.get("buyer_premium"), row.get("realised_price"),
             row.get("fees"), row.get("tax_amount"),
             row.get("total_price"), row.get("price_source"),
             row.get("price_basis"), row.get("currency"),
             row.get("fx_rate"), row.get("fx_target_currency"),
             row.get("sold"),
             row.get("mixed_lot"), row.get("condition_text"),
             row.get("description"), row.get("source_url"),
             row.get("scraped_at"), row.get("is_ohk"), row.get("note"),
             row.get("price_per_bottle"), row.get("size_assumed")))
        return cur.lastrowid


# --------------------------------------------------------------------------- #
# Per-house loaders
# --------------------------------------------------------------------------- #

def _json_files(house, pattern=None):
    base = os.path.join(ARCHIVE, house)
    pat = pattern or "**/*.json"
    files = sorted(glob.glob(os.path.join(base, pat), recursive=True))
    return [f for f in files if not f.endswith("auctions_directory.json")
            and not f.endswith("wines_directory.json")]


def _dedupe_auction_files(files, id_fn, tie_break_key_fn=None):
    """Several houses' archives carry the SAME real auction twice under
    two different paths: an old, pre-manifest dated-folder capture
    (e.g. "HDH/2014/02_Februar/1402.json") and a newer flat-path
    re-fetch from the current automated pipeline (e.g. "HDH/1402.json")
    -- the manifest has no record of these old ids (they predate it
    entirely), so run_ingest.py never recognizes them as "already
    fetched" and keeps refetching the full back-catalog. Each "one file
    = one auction" loader (hdh, finarte, winefields, koppe, besch-
    cannes, the live pandolfini loader) was loading BOTH, doubling
    every lot in 119 confirmed auctions (~240k rows, 94 of them hdh
    alone) -- see .opencode/plans/historical-data-backfill.md, Phase 0,
    for the full audit. Fixed by keeping only the file with the most
    lots per auction id (every case checked by hand was the fuller
    capture strictly matching or exceeding the thinner one -- never a
    disjoint, non-overlapping lot set), instead of changing per-house
    load order/priority, which would need the same fix repeated once
    per loader.

    ``id_fn(d)`` extracts the auction id a parsed file's top-level dict
    would produce (mirroring each loader's own ``aid = str(a.get(...))``
    line) so the grouping matches exactly what ``add_auction`` would
    key on.

    Review finding (confirmed real, live local archive): an EQUAL lot
    count is not actually rare, and on a tie this fell back to
    whichever path glob/sorted() happened to visit first -- an
    accident of string sorting, not an intentional rule either way
    (see ``_koppe_has_lot_no`` for the specific, confirmed-live case
    this matters for). ``tie_break_key_fn(d)``, when given, breaks a
    tie by keeping the file with the HIGHER key value instead of the
    first one visited -- opt-in per caller, not a blanket "newer
    always wins" default, since the right direction has only been
    confirmed for the one caller that passes it, not verified for
    every other house sharing this function.
    """
    best = {}
    for f in files:
        d = load_json(f)
        aid = id_fn(d)
        # Cache the tie-break key rather than keeping `d` itself alive
        # in `best` for the whole dedupe pass -- on archives this size
        # (hundreds of auctions, each file up to several MB), holding
        # every still-live candidate's full parsed JSON simultaneously
        # would needlessly multiply peak memory use.
        # Review finding, confirmed real: .get("lots", []) only falls
        # back to [] when the key is MISSING, not when it's present as
        # an explicit null -- which len() then crashes on.
        key = (len(d.get("lots") or []),
               tie_break_key_fn(d) if tie_break_key_fn else 0)
        if aid not in best or key > best[aid][1]:
            best[aid] = (f, key)
    return sorted(f for f, _ in best.values())


# --- baghera.ch live PDF parsing ------------------------------------- #
# The 29 legacy auctions (ids 25-175) were captured by a now-lost ad-hoc
# script as pre-parsed JSON with hammer/buyer_premium/total_price already
# split out, using Baghera's own stated 22% buyer's premium rate (see
# PREMIUM_POLICY["baghera"]). The live fetcher (ingest/fetchers/baghera.py)
# instead downloads the raw results PDF -- which only ever prints ONE
# number per lot (the combined hammer+premium "RESULT (CHF)"/"PRICE
# (CHF)"), never a hammer/premium breakdown. Reverse-deriving a hammer
# price from that one number via the 22% rate would be inventing data the
# source document doesn't contain, so new auctions are loaded as
# HAMMER_PLUS_BUYERS_PREMIUM (realised_price only, hammer_price left NULL)
# -- the same convention load_zacky/load_hdh already use for "only the
# combined total is known". This means baghera auctions from before vs.
# after this fetcher existed carry different price_basis values; that is
# a real, intentional difference, not a bug.
_BAG_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s{2,}(Unsold|\d[\d'’]*(?:\.\d+)?)\s*$",
    re.IGNORECASE)
_BAG_ROW_FALLBACK_RE = re.compile(r"^\s*(\d+)\s+(.+\S)\s*$")
_BAG_MONEY_RE = re.compile(r"^\d[\d'’]*(?:\.\d+)?$")
_BAG_FILENAME_RE = re.compile(r"(\d+)(?:_(\d{8}))?_results\.pdf$")
_BAG_HEADER_CUR_RE = re.compile(r"\(([A-Z]{3})\)")


def _bag_money(tok):
    if not tok or not _BAG_MONEY_RE.match(tok):
        return None
    return to_float(tok.replace("’", "").replace("'", ""))


def _bag_parse_rows(text):
    """Parse a baghera results PDF's lot rows.

    Confirmed real cases (checked across sales spanning 2018-2026):
    - a sold lot's row ends in an apostrophe-thousands money token
      ("42’700", "7'320.00") -- both the U+2019 and plain ASCII
      apostrophe appear, depending on the sale's PDF generator era;
    - an unsold lot's row ends in the literal word "Unsold" instead of a
      number (confirmed on a ~500-lot mixed-cellar sale; the icon
      single-owner sales checked all sold 100%, so show no "Unsold" rows
      at all);
    - occasionally an unsold lot's row has NO trailing token whatsoever
      (confirmed: a PDF rendering gap, not a different kind of lot --
      it sits among otherwise-identical "Unsold" neighbours in the same
      sale) -- the fallback regex below still captures the lot number and
      description for these, with no price, same as an explicit "Unsold".
    The strict money pattern (no comma) matters: a description ending in
    a bare multi-vintage list like "13,14,15,17,18" must NOT be mistaken
    for a price -- to_float()'s own comma-handling would silently turn
    that into 17.18.
    """
    rows = []
    for line in text.splitlines():
        m = _BAG_ROW_RE.match(line)
        if m:
            lot_no, desc, price_tok = m.groups()
            if price_tok.lower() == "unsold":
                price, sold = None, 0
            else:
                price = _bag_money(price_tok)
                sold = 1 if price is not None else 0
            rows.append({
                "lot_no": lot_no, "description": desc.strip(),
                "realised_price": price, "sold": sold})
            continue
        m2 = _BAG_ROW_FALLBACK_RE.match(line)
        if m2:
            lot_no, desc = m2.groups()
            rows.append({
                "lot_no": lot_no, "description": desc.strip(),
                "realised_price": None, "sold": 0})
    return rows


def _bag_title(text):
    for line in text.splitlines():
        s = line.strip()
        if s and s != "—":
            return s
    return None


def load_baghera(b, limit):
    n = 0
    seen_ids = set()
    for f in _json_files("Baghera", "**/auction-*.json"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        seen_ids.add(aid)
        cur = a.get("currency") or "CHF"
        a_id = b.add_auction(
            "baghera", aid, a.get("title"), ym_date(a.get("year"), a.get("month")),
            cur, "HAMMER", a.get("results_pdf"))
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": None, "description": lot.get("description"),
                "hammer_price": to_float(lot.get("hammer")),
                "realised_price": to_float(lot.get("total_price")),
                "buyer_premium": to_float(lot.get("buyer_premium")),
                "price_basis": "HAMMER", "currency": lot.get("currency") or cur,
            })
        n += 1
        if limit and n >= limit:
            return

    for f in sorted(glob.glob(os.path.join(ARCHIVE, "Baghera", "live", "*.pdf"))):
        fm = _BAG_FILENAME_RE.search(os.path.basename(f))
        if not fm:
            continue
        aid, ymd = fm.groups()
        if aid in seen_ids:
            # Defensive dedup beyond the ingest manifest: never double-load
            # a legacy id even if a live PDF for it somehow also exists.
            continue
        text = _wermuth_pdf_text(f)
        rows = _bag_parse_rows(text)
        if not rows:
            # Confirmed real: a sale whose results aren't published yet
            # still gets a RuntimeError from the fetcher (so it's never
            # archived) -- but guard here too in case a PDF ever has a
            # catalog-only layout with no lot rows.
            continue
        seen_ids.add(aid)
        b.set_source(f)
        title = _bag_title(text)
        cur_m = _BAG_HEADER_CUR_RE.search(text)
        cur = cur_m.group(1) if cur_m else "CHF"
        date = (f"{ymd[0:4]}-{ymd[4:6]}-{ymd[6:8]}" if ymd else None)
        a_id = b.add_auction(
            "baghera", aid, title, date, cur,
            "HAMMER_PLUS_BUYERS_PREMIUM",
            f"https://www.bagherawines.auction/fr/catalogue/voir/{aid}")
        for row in rows:
            b.add_lot(a_id, {
                "lot_no": row["lot_no"], "wine": None,
                "description": row["description"],
                "realised_price": row["realised_price"],
                "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                "currency": cur, "sold": row["sold"],
            })
        n += 1
        if limit and n >= limit:
            return


def load_bestwineauctions(b, limit):
    # One JSON file per lot (the live site has no per-auction listing
    # endpoint, only per-lot detail pages, see
    # ingest/fetchers/bestwineauctions.py) -- add_auction is idempotent
    # (INSERT OR IGNORE), so many files sharing the same parent auction id
    # correctly collapse into one auctions row.
    n = 0
    for f in _json_files("BestWineAuctions"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "bestwineauctions", aid, a.get("name"), a.get("date"),
            "EUR", "HAMMER")
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"),
                "wine": lot.get("wine"),
                "description": lot.get("description"),
                "producer": lot.get("producer"),
                "appellation": lot.get("appellation"),
                "bottle_size_dl": lot.get("bottle_size_dl"),
                "condition_text": lot.get("condition_text"),
                "note": lot.get("note"),
                "estimate_low": lot.get("estimate_low"),
                "estimate_high": lot.get("estimate_high"),
                "hammer_price": lot.get("hammer_price"),
                "buyer_premium": lot.get("buyer_premium"),
                "tax_amount": lot.get("tax_amount"),
                "total_price": lot.get("total_price"),
                "realised_price": lot.get("realised_price"),
                "price_basis": lot.get("price_basis") or "HAMMER",
                "currency": lot.get("currency") or "EUR",
                "sold": lot.get("sold"),
                "source_url": lot.get("source_url"),
            })
        n += 1
        if limit and n >= limit:
            return


_ACKER_BOTTLE_HINT = {"bottle": "750ml"}


def load_ackerwines(b, limit):
    n = 0
    for f in _json_files("Ackerwines"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "ackerwines", aid, a.get("name"), a.get("date"), None, "HAMMER")
        for lot in d.get("lots", []):
            raw_size = lot.get("bottle_size_raw")
            hinted = (_ACKER_BOTTLE_HINT.get(str(raw_size).strip().lower(),
                                             raw_size)
                      if raw_size else None)
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"),
                "source_lot_key": lot.get("source_lot_key"),
                "wine": lot.get("wine"),
                "producer": lot.get("producer"),
                "vintage": lot.get("vintage"),
                "region": lot.get("region"),
                "appellation": lot.get("appellation"),
                "condition_text": lot.get("condition_text"),
                "note": lot.get("note"),
                "quantity": lot.get("quantity"),
                "bottle_size_dl": parse_dl(hinted),
                "estimate_low": lot.get("estimate_low"),
                "estimate_high": lot.get("estimate_high"),
                "hammer_price": lot.get("hammer_price"),
                "buyer_premium": lot.get("buyer_premium"),
                "realised_price": lot.get("realised_price"),
                "total_price": lot.get("total_price"),
                "price_basis": lot.get("price_basis") or "HAMMER",
                "currency": lot.get("currency"),
                "sold": lot.get("sold"),
                "mixed_lot": lot.get("mixed_lot"),
                "source_url": lot.get("source_url"),
            })
        n += 1
        if limit and n >= limit:
            return


def load_brentwoodwine(b, limit):
    n = 0
    for f in _json_files("BrentwoodWine"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "brentwoodwine", aid, a.get("name"), a.get("date"),
            a.get("currency"), "HAMMER", location=a.get("location"))
        for lot in d.get("lots", []):
            # Senior-review finding: the fetcher only resolves
            # bottle_size_dl from a metric/US-customs "dimensions" string
            # ("750ml", "23/32 quart", ...) -- a named format it can't
            # parse (e.g. "Magnum", "Jeroboam") was silently lost with no
            # fallback. Same second-chance pattern as load_ackerwines:
            # re-parse the raw text through parse_dl()'s keyword handling
            # (magnum/jeroboam/half/...) before giving up.
            bottle_size_dl = (lot.get("bottle_size_dl")
                              or parse_dl(lot.get("bottle_size_raw")))
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"),
                "source_lot_key": lot.get("source_lot_key"),
                "wine": lot.get("wine"),
                "producer": lot.get("producer"),
                "vintage": lot.get("vintage"),
                "region": lot.get("region"),
                "quantity": lot.get("quantity"),
                "bottle_size_dl": bottle_size_dl,
                "estimate_low": lot.get("estimate_low"),
                "estimate_high": lot.get("estimate_high"),
                "hammer_price": lot.get("hammer_price"),
                "realised_price": lot.get("realised_price"),
                "total_price": lot.get("total_price"),
                "price_basis": lot.get("price_basis") or "UNKNOWN",
                "currency": lot.get("currency"),
                "sold": lot.get("sold"),
                "mixed_lot": lot.get("mixed_lot"),
                "description": lot.get("description"),
                "source_url": lot.get("source_url"),
            })
        n += 1
        if limit and n >= limit:
            return


def load_hdh(b, limit):
    n = 0
    for f in _dedupe_auction_files(
            _json_files("HDH"),
            lambda d: str(d.get("auction", {}).get("sale_number"))):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("sale_number"))
        a_id = b.add_auction(
            "hdh", aid, a.get("name"), ym_date(a.get("year"), a.get("month")),
            "USD", "HAMMER")
        for lot in d.get("lots", []):
            hammer = to_float(lot.get("hammer"))
            aggregate = to_float(lot.get("aggregate"))
            if hammer is not None:
                basis = "HAMMER"
            elif aggregate is not None:
                basis = "HAMMER_PLUS_BUYERS_PREMIUM"
            else:
                basis = "UNKNOWN"
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("wine"), "producer": lot.get("grower"),
                "vintage": to_int(lot.get("vintage")),
                "quantity": to_int(lot.get("qty")),
                "bottle_size_dl": parse_dl(lot.get("size")),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": hammer,
                "realised_price": aggregate,
                "price_basis": basis, "currency": "USD",
                "mixed_lot": 1 if lot.get("mixed_lot") else None,
                "condition_text": lot.get("condition"),
                "description": lot.get("description"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_weinauktionator(b, limit):
    n = 0
    for f in _json_files("weinauktionator"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        m = re.search(r"results_(\d+)", os.path.basename(f))
        aid = m.group(1) if m else (a.get("id") or a.get("date") or "")
        a_id = b.add_auction(
            "weinauktionator", aid, a.get("name"),
            parse_date(a.get("date")), "EUR", "HAMMER")
        for lot in d.get("lots", []):
            qty, size = _winauktionator_qty_size(lot.get("format"))
            hammer = to_float(lot.get("hammer_price"))
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("wine"),
                "region": lot.get("region"),
                "quantity": qty,
                "bottle_size_dl": size,
                "hammer_price": hammer,
                "price_basis": "HAMMER" if hammer is not None else "UNKNOWN",
                "currency": "EUR",
                "sold": 1 if hammer is not None else 0,
                "description": lot.get("format"),
            })
        n += 1
        if limit and n >= limit:
            break


def _winauktionator_qty_size(fmt):
    """'3 x 0.750 ...' -> (3, 7.5)."""
    m = re.match(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)", fmt or "")
    if m:
        return int(m.group(1)), round(float(m.group(2)) * 10, 2)
    return None, None


def load_winefields(b, limit):
    n = 0
    for f in _dedupe_auction_files(
            _json_files("Winefields"),
            lambda d: str(d.get("auction", {}).get("auction_id"))):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("auction_id"))
        a_id = b.add_auction(
            "winefields", aid, a.get("title"),
            parse_date(a.get("time_start")), None, "HAMMER")
        for lot in d.get("lots", []):
            cur = lot.get("currency")
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("title"),
                "quantity": to_int(lot.get("quantity")),
                "bottle_size_dl": parse_dl(lot.get("size")),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": to_float(lot.get("hammer")),
                "price_basis": "HAMMER", "currency": cur,
                "sold": 1 if lot.get("status") == "sold" else 0,
                "mixed_lot": 1 if lot.get("is_mixed_lot") else 0,
                "condition_text": lot.get("condition"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_beschcannes(b, limit):
    n = 0
    for f in _dedupe_auction_files(
            _json_files("BeschCannes", "**/auction-*.json"),
            lambda d: str(d.get("auction", {}).get("id"))):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        cur = a.get("currency") or "EUR"
        a_id = b.add_auction(
            "besch-cannes", aid, a.get("slug"), parse_date(a.get("date")),
            cur, a.get("price_basis") or "HAMMER")
        for lot in d.get("lots", []):
            sold = 1 if lot.get("adjuge") not in (None, "") else 0
            est = lot.get("estimate")
            est_low = est[0] if isinstance(est, list) and len(est) > 0 else None
            est_high = est[1] if isinstance(est, list) and len(est) > 1 else None
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("appellation"),
                "vintage": to_int(lot.get("vintage")),
                "estimate_low": to_float(est_low),
                "estimate_high": to_float(est_high),
                "hammer_price": to_float(lot.get("hammer") or lot.get("adjuge")),
                "price_basis": "HAMMER", "currency": cur, "sold": sold,
                "description": lot.get("description"),
                "condition_text": lot.get("remarks"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_langtons(b, limit):
    n = 0
    for f in _json_files("Langtons"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "langtons", aid, a.get("name"), parse_date(a.get("date")),
            "AUD", "HAMMER")
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot")),
                "wine": lot.get("wine"), "region": lot.get("region"),
                "classification": lot.get("classification") or None,
                "vintage": to_int(lot.get("vintage")),
                "quantity": to_int(lot.get("quantity")),
                "hammer_price": to_float(lot.get("winning_bid")),
                "price_basis": "HAMMER",
                "currency": lot.get("currency") or "AUD",
                "condition_text": lot.get("notes"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_sothebys(b, limit):
    n = 0
    for f in _json_files("Sothebys"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("auction_id"))
        cur = a.get("currency")
        a_id = b.add_auction(
            "sothebys", aid, a.get("title"), parse_date(a.get("dates")),
            cur, "HAMMER", location=a.get("location"))
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_number")),
                "wine": lot.get("title"),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": to_float(lot.get("hammer_price")),
                "realised_price": to_float(lot.get("final_price")),
                "price_basis": "HAMMER",
                "currency": lot.get("currency") or cur,
                "sold": 1 if lot.get("sold") else 0,
            })
        n += 1
        if limit and n >= limit:
            break


_CHRISTIES_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
    # A handful of files carry German month names instead of English.
    "januar": 1, "februar": 2, "märz": 3, "mai": 5, "juni": 6, "juli": 7,
    "oktober": 10, "dezember": 12,
}
# "13 December" or a multi-day sale "12 – 13 December" (take the first day).
_CHRISTIES_DATE_DISPLAY_RE = re.compile(
    r"^(\d{1,2})(?:\s*[-–]\s*\d{1,2})?\s+([A-Za-zÀ-ÿ]+)$")
# Two archive-wide, always-the-same typos in the older scrape's location
# field (fixed in the richer re-scrape, but not every auction has one).
_CHRISTIES_LOCATION_FIX = {"NewYork": "New York", "HongKong": "Hong Kong"}


def _christies_parse_date_display(dd, year):
    if not dd or not year:
        return None
    m = _CHRISTIES_DATE_DISPLAY_RE.match(dd.strip())
    if not m:
        return None
    month = _CHRISTIES_MONTHS.get(m.group(2).lower())
    if not month:
        return None
    return f"{int(year):04d}-{month:02d}-{int(m.group(1)):02d}"


def _christies_directory():
    """event_id -> directory entry, from the one file excluded from the
    main glob (it's an index, not an auction) -- `start_date` there is a
    clean ISO timestamp for ~97% of auctions, more reliable than parsing
    `date_display` text out of each auction's own file."""
    path = os.path.join(ARCHIVE, "Christies", "wine_auctions_directory.json")
    if not os.path.exists(path):
        return {}
    return {str(e.get("event_id")): e for e in load_json(path)}


_NO_LETTER = re.compile(r"[A-Za-zÀ-ÿ]")


def _resolve_christies_ditto_lots(lots):
    """Christie's own historic catalogs use ditto marks ("same as the lot
    above") instead of reprinting a repeated wine name across consecutive
    lots; the scrape kept the literal ditto glyphs as the lot's title and
    description instead of resolving them. Confirmed on auction 10025
    (2000/01_Januar): lot 11 is "Armagnac--Vintage 1982" (Chateau de
    Lacaze, 1 dozen bottles); lots 12-14 are each literally "1 ^,,^^,,^",
    "1 ^,,^^,,^", "1 ^,,^^,,^" -- their own estimate/hammer price, but no
    wine text at all. This is the single largest cause of unresolved
    SINGLE lots project-wide: 8,549 of 8,713 lots with lot_kind='SINGLE'
    and wine_ref_id IS NULL are christies, and 8,549 of those (100%) have
    a title with zero letters in it (``^,,^``, ``''``, or mixes thereof --
    the archive uses several ditto glyph styles). No real wine name is
    letter-free, so that's the detection rule -- not a guess at any one
    exact symbol sequence. Each ditto lot inherits title+description from
    the nearest *preceding* non-ditto lot in the same auction (lots
    appear in ascending lot_number order in the raw file); a ditto lot
    never becomes the new "last real" reference for lots after it. A
    ditto run with no preceding real lot (none observed, but possible at
    the very start of a sale) is left untouched -- same as before this
    fix, not a regression."""
    last_title = last_desc = None
    out = []
    for lot in lots:
        title = lot.get("title")
        # An empty title (not just a ditto-glyph one) is the same "no wine
        # text" case -- confirmed on auction 5689 (1998/02_Februar): lot
        # 168 "Cote de Beaune. Ramonet", lot 169 title="", description
        # "Above 4 bottles per lot" (a continuation sub-lot, not a
        # withdrawn/blank lot).
        is_ditto = not title or not _NO_LETTER.search(title)
        if is_ditto:
            if last_title is not None:
                lot = dict(lot, title=last_title, description=last_desc)
        else:
            last_title = title
            last_desc = lot.get("description")
        out.append(lot)
    return out


_CHRISTIES_WORDNUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}

# dl per bottle, by format name as Christie's own ``secondary`` field spells
# it -- "jeroboam" is deliberately absent: Bordeaux (5l) and Champagne (3l)
# jeroboams differ, resolved separately below, not guessed one way. Matches
# wine_resolution/bottle.py's own documented values (BOTTLE_FORMATS'
# REHOBOAM=45.0 and the comment on why JEROBOAM is excluded from that
# table: "3 l Champagne vs. 5 l Bordeaux for Jeroboam").
# Derived from the canonical BOTTLE_FORMATS (wine_resolution/bottle.py)
# rather than hand-copied literals -- senior-review finding: this table
# used to duplicate those values independently, exactly the "two
# sources of truth drifting apart" anti-pattern already caught and
# fixed once this session for _WA_FORMAT_DL (jeroboam wrongly given
# 45.0 instead of 50.0 there). Only the spelling variants are new here;
# every value itself already existed in BOTTLE_FORMATS.
_CHRISTIES_FORMAT_DL = {
    "bottle": BOTTLE_FORMATS["BOTTLE"], "magnum": BOTTLE_FORMATS["MAGNUM"],
    "double-magnum": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "imperial": BOTTLE_FORMATS["IMPERIALE"],
    "impériale": BOTTLE_FORMATS["IMPERIALE"],
    "impriale": BOTTLE_FORMATS["IMPERIALE"],
    "impérial": BOTTLE_FORMATS["IMPERIALE"],
    "rehoboam": BOTTLE_FORMATS["REHOBOAM"],
    "methuselah": BOTTLE_FORMATS["METHUSELAH"],
    "salmanazar": BOTTLE_FORMATS["SALMANAZAR"],
    "balthazar": BOTTLE_FORMATS["BALTHAZAR"],
    "nebuchadnezzar": BOTTLE_FORMATS["NEBUCHADNEZZAR"],
}
_CHRISTIES_JEROBOAM_DL_BORDEAUX = 50.0
_CHRISTIES_JEROBOAM_DL_CHAMPAGNE = 30.0

# A finite, named set of Champagne houses -- not a guess: confirmed against
# the live archive that a jeroboam-format lot's title never contains the
# word "Champagne" itself in the overwhelming majority of real cases (only
# 31 of 3,677), so disambiguating Bordeaux- vs Champagne-jeroboam needs the
# producer name instead. This list matches 351 of those 3,677; the
# unmatched remainder's titles are unambiguous still wine (Lafite, Mouton,
# Musigny, Amarone, ...), not a missed Champagne house.
_CHAMPAGNE_HOUSES = (
    "champagne", "moet", "moët", "veuve clicquot", "dom pérignon",
    "dom perignon", "bollinger", "krug", "pol roger", "louis roederer",
    "cristal", "taittinger", "perrier-jouet", "perrier-jouët", "ruinart",
    "laurent-perrier", "deutz", "billecart-salmon", "mumm",
    "piper-heidsieck", "lanson", "heidsieck", "jacquesson", "salon",
    "delamotte", "philipponnat", "bruno paillard", "henriot", "gosset",
    "ayala", "drappier", "pommery", "charles heidsieck",
    "nicolas feuillatte", "de venoge", "canard-duchêne", "canard duchene",
    "duval-leroy", "mercier",
)
# Word-bounded: without it, "mumm" matches as a bare substring inside an
# unrelated word (confirmed real bug: "Chateau Mummius" matched "Mumm",
# mis-sizing a Bordeaux jeroboam to the Champagne 3l convention).
_CHAMPAGNE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(h) for h in _CHAMPAGNE_HOUSES) + r")\b",
    re.I)

# Not a "bottles of wine" unit at all -- a cask (a Burgundy "pièce" or a
# "barrel"), or a cigar lot (Christie's wine sales occasionally include
# cigars). "Price per bottle" has no meaning for these, so they're
# excluded like a genuinely mixed-format lot below (MIXED sentinel).
_CHRISTIES_NOT_BOTTLES_RE = re.compile(r"\b(barrel|pièce|cigars?)\b", re.I)

# A scrape artefact (ditto-glyph leftover -- see
# _resolve_christies_ditto_lots) rather than real text, e.g. "1 ^,,^^,,^".
_CHRISTIES_GARBLED_RE = re.compile(r"\^[,^]+\^?")


def _christies_secondary_num(tok):
    tok = tok.lower()
    if tok in _CHRISTIES_WORDNUM:
        return _CHRISTIES_WORDNUM[tok]
    try:
        return int(tok)
    except ValueError:
        return None


def _christies_format_dl(unit, title):
    """Returns ``(bottle_size_dl, size_assumed)``. ``size_assumed`` is
    ``True`` only for ``jeroboam`` -- the one format word with a real
    Bordeaux(5l)/Champagne(3l) ambiguity, resolved here by a producer-name
    heuristic (``_CHAMPAGNE_RE``) rather than anything the ``secondary``
    text itself states for that specific lot (finding 4, senior review,
    G0.7b round). Every other format resolves to one single, universally
    fixed size -- not a guess."""
    unit = unit.lower().rstrip("s")
    if unit in ("bouteille", "bottle"):
        return 7.5, False
    if "half" in unit and "bottle" in unit:
        return 3.75, False
    if "half" in unit and ("litre" in unit or "liter" in unit):
        return 5.0, False
    # Senior-review finding: the surrounding regexes capture the unit
    # word through an accented character class ([a-zàéèêôîû\-]+?), so a
    # French-spelled "jéroboam" reaches this function -- but this check
    # only matched the ASCII spelling, silently falling through to
    # _CHRISTIES_FORMAT_DL.get (also ASCII-only, so also None), reverting
    # the whole lot to the old 7.5dl QTY_ASSUMED default and defeating
    # exactly the disambiguation this unit was added for.
    if unit in ("jeroboam", "jéroboam"):
        dl = (_CHRISTIES_JEROBOAM_DL_CHAMPAGNE
              if _CHAMPAGNE_RE.search(title or "")
              else _CHRISTIES_JEROBOAM_DL_BORDEAUX)
        return dl, True
    return _CHRISTIES_FORMAT_DL.get(unit), False


def parse_christies_secondary(secondary, title=None):
    """Extract ``(quantity, bottle_size_dl)`` from Christie's own
    ``secondary`` field (e.g. ``"12 Bottles (75cl) per lot"``, ``"1
    impériale per lot"``) -- a structured, templated field Christie's
    itself fills in per lot, never read before this fix even though the
    loader already captured ``description`` (whose tail usually repeats
    this same text, but folded into free narrative alongside condition
    notes etc., which is NOT a reliable parse target -- confirmed real:
    "Three dozen consistent notes" is a tasting remark, not a bottle
    count, docs/price-prediction-plan.md Stufe-1 QTY_ASSUMED
    investigation).

    On success, returns ``(quantity, bottle_size_dl, size_assumed)`` --
    ``size_assumed`` is ``True`` only when the unit word is the
    ambiguous "jeroboam" AND no explicit cl/ml size was given alongside
    it, so the Bordeaux/Champagne convention was picked by a producer-
    name heuristic rather than confirmed by the lot's own text (finding
    4, senior review, G0.7b round) -- see ``_christies_format_dl``.

    Returns ``None`` when there's nothing usable (empty, a ditto-glyph
    scrape artefact, or a phrasing this function doesn't recognise -- the
    caller's existing QTY_ASSUMED default then applies unchanged, same as
    before this fix. Confirmed real residual, ~5% of non-empty secondary
    values: compound multi-unit lots like "2 dozen bottles and 2
    half-bottles per lot", exotic units (gallon jars, miniatures), and a
    handful of scrape typos ("par lat", "er lot").

    Returns ``"MIXED"`` for a lot that isn't "N bottles of ONE thing" at
    all: a cask/cigar lot (not bottles), or a genuinely mixed-format lot
    (e.g. "1 magnum and 34 bottles per lot"). The caller sets
    ``mixed_lot=1`` for this, which ``_classify_lots`` (build_wines.py)
    already turns into ``lot_kind='MIXED'`` for other providers' own
    mixed-lot signals, excluding it from per-bottle pricing the same way.

    "Above N ... per lot" (an explicit floor Christie's itself prints,
    not an exact count) is treated as the point estimate N -- a
    deliberate choice (confirmed with the user): UNDERSTATES quantity,
    so OVERSTATES price_per_bottle_eur if the true count is higher, never
    silently UNDERSTATES the price -- rather than guessing higher or
    discarding the row outright."""
    sec = (secondary or "").strip()
    if not sec:
        return None
    if _CHRISTIES_GARBLED_RE.search(sec):
        return None
    if _CHRISTIES_NOT_BOTTLES_RE.search(sec):
        return "MIXED"

    # Scrape-doubled leading count: "24 24 bottles per lot" -- the real
    # count is the (identically repeated) number, not two separate
    # tokens. Confirmed real archive artefact.
    sec = re.sub(r"^(\w+)\s+\1\b", r"\1", sec, flags=re.I)
    # Decorative qualifier, no quantity meaning of its own: "11 bottles
    # only per dozen" means exactly 11 bottles (a partial dozen), same
    # as if "only" were absent -- confirmed real archive phrasing.
    sec = re.sub(r"\bonly\b\s*", "", sec, flags=re.I)
    # Some lots omit the "per lot"/"per dozen" tail entirely (e.g. "1
    # dozen bottles", "6 magnums") -- confirmed real archive forms,
    # same meaning as the templated ones below, just untemplated.
    if not re.search(r"\bper\b|\bpar\b", sec, re.I):
        sec = sec.rstrip() + " per lot"
    # The denominator is often a decorative restatement of the numerator
    # rather than literally "per lot"/"per dozen" (e.g. "6 magnums per 6
    # magnums", "1 jeroboam per jeroboam", "1 impériale per imperiale")
    # -- confirmed real archive forms, same meaning as "per lot".
    # "per dozen" is a real, separately-handled denominator (see below),
    # so it -- like "per lot" itself -- is left untouched here.
    sec = re.sub(r"\bper\s+(?!lot\b)(?!dozen\b)\S.*$", "per lot", sec,
                 flags=re.I)

    # Bilingual "N1 bouteilles/Above N2 bottles par lot": the French side
    # is an exact count, "Above N2" an English-side floor -- when they
    # disagree (confirmed real archive cases, e.g. "13 bouteilles/Above
    # 14 bottles par lot"), the smaller is the conservative choice (same
    # principle as "Above N" alone, see docstring), not just whichever
    # number happens to come first. Handled directly here, before the
    # generic bilingual normalisation below collapses both numbers down
    # to just the French one.
    m = re.match(
        r"^(?P<n1>\w+)\s+[a-zàéèêôîû]+/above\s+(?P<n2>\w+)\s+"
        r"[a-zàéèêôîû]+\s+p(?:ar|er)\s+lot\b", sec, re.I)
    if m:
        n1 = _christies_secondary_num(m["n1"])
        n2 = _christies_secondary_num(m["n2"])
        if n1 is not None and n2 is not None:
            return (min(n1, n2), 7.5, False)

    # "Above N ..." is the lower-bound wording (see docstring); stripping
    # "above" and parsing N like an exact count is the deliberate choice
    # made here, not a missed distinction.
    body = re.sub(r"^above\s+", "", sec, flags=re.I).strip()
    # "N x <size><unit> ... per lot" -- "x" is just a multiplication-style
    # separator between the count and the size descriptor, same meaning
    # as the plain "N <size><unit> ..." form below. Confirmed real
    # archive form ("1 x 70cl bottle per lot").
    body = re.sub(r"^(\w+)\s+x\s+", r"\1 ", body, flags=re.I)
    # French bilingual slash form: "N bouteilles/bottles par lot" (or,
    # confirmed real archive form, the French/English denominator word
    # itself sometimes stays "per lot" rather than "par lot") -- same
    # meaning twice over (no second number here, just a translated unit
    # word), keep one side.
    body = re.sub(
        r"[a-zàéèêôîû]+/[a-zàéèêôîû]+(?=\s+p(?:ar|er)\s+lot)",
        "bottles", body, flags=re.I)
    body = re.sub(r"\bpar\s+lot\b", "per lot", body, flags=re.I)
    # Space- rather than hyphen-separated compound units -- confirmed
    # real archive forms ("double magnum", "half bottles"), same format
    # as the hyphenated spelling already in the lookup tables.
    body = re.sub(r"\bdouble\s+magnum", "double-magnum", body, flags=re.I)
    body = re.sub(r"\bhalf\s+bottle", "half-bottle", body, flags=re.I)
    # "half-litre bottle(s)" -- the trailing "bottle(s)" is a redundant
    # descriptor, not a second unit; "half-litre" alone is what
    # ``_christies_format_dl`` recognises. Confirmed real archive form.
    body = re.sub(r"\bhalf[\s-]+litre\s+bottles?", "half-litre", body,
                  flags=re.I)

    # "N dozen and M bottles per lot/dozen" (compound dozen count) --
    # tried before the generic mixed-format check below, since "dozen"
    # and "bottles" here are the SAME format, not two different ones.
    m = re.match(
        r"^(?P<doz>\w+)\s+dozen\s+and\s+(?P<extra>\w+)\s+"
        r"(?P<unit>[a-zàéèêôîû\-]+)s?\s+per\s+", body, re.I)
    if m:
        doz = _christies_secondary_num(m["doz"])
        extra = _christies_secondary_num(m["extra"])
        dl, assumed = _christies_format_dl(m["unit"], title)
        if doz is not None and extra is not None and dl is not None:
            return (doz * 12 + extra, dl, assumed)

    # "N dozen <unit>s per lot/dozen"
    m = re.match(
        r"^(?P<n>\w+)\s+dozen\s+(?P<unit>[a-zàéèêôîû\-]+?)s?\s+per\s+",
        body, re.I)
    if m:
        n = _christies_secondary_num(m["n"])
        dl, assumed = _christies_format_dl(m["unit"], title)
        if n is not None and dl is not None:
            return (n * 12, dl, assumed)

    # "N <unit>(s) (Xcl/Xml) per lot" -- explicit size overrides the
    # format table (e.g. "3 Bottles (75cl) per lot", "4 Magnums (150cl)
    # per lot", "1 bottle (700ml) per lot" -- confirmed real archive
    # form for the ml spelling). An explicit size here is never a guess,
    # even for an otherwise-ambiguous unit word like jeroboam.
    m = re.match(
        r"^(?P<n>\w+)\s+[a-zàéèêôîû\-]+?s?\s*"
        r"\((?P<num>[\d.]+)\s*(?P<unit2>cl|ml)\)\s*per\s+", body, re.I)
    if m:
        n = _christies_secondary_num(m["n"])
        if n is not None:
            divisor = 10.0 if m["unit2"].lower() == "cl" else 100.0
            return (n, float(m["num"]) / divisor, False)

    # "N Xcl/Xml <unit>s per lot" -- same size info, no parens
    m = re.match(
        r"^(?P<n>\w+)\s+(?P<num>[\d.]+)\s*(?P<unit2>cl|ml)\s+"
        r"[a-zàéèêôîû\-]+?s?\s*per\s+", body, re.I)
    if m:
        n = _christies_secondary_num(m["n"])
        if n is not None:
            divisor = 10.0 if m["unit2"].lower() == "cl" else 100.0
            return (n, float(m["num"]) / divisor, False)

    # "N <unit>(s) per lot/dozen" -- the plain case, incl. magnum/
    # jeroboam/impériale and the French singular/plural bilingual form
    m = re.match(
        r"^(?P<n>\w+)\s+(?P<unit>[a-zàéèêôîû\-]+?)s?\s+per\s+(?:lot|dozen)\b",
        body, re.I)
    if m:
        n = _christies_secondary_num(m["n"])
        dl, assumed = _christies_format_dl(m["unit"], title)
        if n is not None and dl is not None:
            return (n, dl, assumed)

    # Genuine mixed-format lot: "N <fmt1> and M <fmt2> per lot" with
    # fmt1 != fmt2 (e.g. "1 magnum and 34 bottles per lot") -- not one
    # single size_class, excluded like MIXED (see docstring). Checked
    # last, after every single-format pattern above had its chance.
    m = re.match(
        r"^(?P<n1>\w+)\s+(?P<u1>[a-zàéèêôîû\-]+?)s?\s+and\s+(?P<n2>\w+)\s+"
        r"(?P<u2>[a-zàéèêôîû\-]+?)s?\s+per\s+lot\b", body, re.I)
    if m:
        # Compare the RESOLVED dl, not the raw spelling -- "impériale"
        # and "imperial" are the same 60.0dl format spelled two ways,
        # not a genuine mixed-format lot (confirmed real bug: comparing
        # the literal strings wrongly flagged this MIXED).
        dl1, assumed1 = _christies_format_dl(m["u1"], title)
        dl2, assumed2 = _christies_format_dl(m["u2"], title)
        if dl1 is not None and dl2 is not None:
            same_format = dl1 == dl2
        else:
            same_format = (m["u1"].lower().rstrip("s")
                           == m["u2"].lower().rstrip("s"))
        if not same_format:
            return "MIXED"
        # Same format on both sides (e.g. two spellings of one format,
        # or a genuinely split count like "6 bottles and 2 bottles"):
        # one real lot, combined count.
        n1 = _christies_secondary_num(m["n1"])
        n2 = _christies_secondary_num(m["n2"])
        dl = dl1 if dl1 is not None else dl2
        assumed = assumed1 or assumed2
        if n1 is not None and n2 is not None and dl is not None:
            return (n1 + n2, dl, assumed)

    return None


def load_christies(b, limit):
    directory = _christies_directory()
    # The archive keeps BOTH the project's original flat-path scrape and
    # a later, richer re-scrape of the same sale organized into a year/
    # month subfolder (exact date, sale_total, full lot descriptions) --
    # kept side by side on purpose (re-scraping risks a Cloudflare block,
    # so old scrapes are never deleted), not two different auctions.
    # Confirmed on "20043": identical 1074 lots, same prices, richer
    # metadata only in the year/month copy. Group by sale id, keep one
    # file per id, preferring the subfolder path when both exist.
    by_id = {}
    for f in _json_files("Christies"):
        d = load_json(f)
        a = d.get("auction", {})
        aid = str(a.get("event_id") or a.get("sale_id"))
        has_subdir = re.search(r"/Christies/\d{4}/", f) is not None
        prev = by_id.get(aid)
        if prev is None or (has_subdir and not prev[1]):
            by_id[aid] = (f, has_subdir, d)

    n = 0
    for aid in sorted(by_id):
        f, _, d = by_id[aid]
        b.set_source(f)
        a = d.get("auction", {})
        dir_entry = directory.get(aid, {})
        date = None
        start = dir_entry.get("start_date")
        if start:
            date = start[:10]
        if not date:
            date = _christies_parse_date_display(
                a.get("date_display") or dir_entry.get("date_display"),
                a.get("year") or dir_entry.get("year"))
        if not date:
            date = ym_date(a.get("year"), a.get("month"))
        location = a.get("location") or dir_entry.get("location")
        location = _CHRISTIES_LOCATION_FIX.get(location, location)
        a_id = b.add_auction(
            "christies", aid, a.get("title"), date, None, "HAMMER",
            a.get("landing_url"), location=location)
        for lot in _resolve_christies_ditto_lots(d.get("lots", [])):
            sold = 1 if (lot.get("price_realised") and
                         not lot.get("lot_withdrawn")) else 0
            price = to_float(lot.get("price_realised"))
            currency = lot.get("currency")
            # Christie's "price realised" is gross (incl. buyer's
            # premium); back out the net hammer and keep the gross as
            # realised_price. Historic NLG (pre-euro Amsterdam) lots used
            # 20.825%, not the 25% wine rate -- 6,188 lots carry currency
            # 'NLG' and were silently getting the wrong rate.
            premium_rate = 1.20825 if currency == "NLG" else 1.25
            title = lot.get("title")
            parsed_secondary = parse_christies_secondary(
                lot.get("secondary"), title)
            quantity = bottle_size_dl = mixed_lot = size_assumed = None
            if parsed_secondary == "MIXED":
                mixed_lot = 1
            elif parsed_secondary is not None:
                quantity, bottle_size_dl, assumed = parsed_secondary
                size_assumed = 1 if assumed else None
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_number")),
                "wine": title,
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": round(price / premium_rate, 2)
                if price is not None else None,
                "realised_price": price,
                "price_basis": "HAMMER",
                "currency": currency,
                "sold": sold,
                "quantity": quantity,
                "bottle_size_dl": bottle_size_dl,
                "mixed_lot": mixed_lot,
                "description": lot.get("description"),
                "source_url": lot.get("url"),
                "size_assumed": size_assumed,
            })
        n += 1
        if limit and n >= limit:
            break


def load_zacky(b, limit):
    n = 0
    for f in _json_files("Zacky", "**/auction-*.json"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        # Two scrape generations, both confirmed real: an older wayback
        # archive using Zachys' own small-integer auctionid (235 files,
        # id 19-287), and a later, richer "structured" scrape that
        # carries its own sale_no (e.g. "2409i") plus a small sequential
        # id (97 files, id 56-169) -- that id is an artifact of the newer
        # scrape, not a Zachys auction id, and collides with an unrelated
        # wayback-generation sale for 87 of the 97 files (e.g. id "72" is
        # both "zCollections, June 9-14th" 2020, 25 lots, wayback, and
        # "zCollections, New York, August 19 - September 1" 2024, 957
        # lots, structured) -- both got merged into one auction record.
        # sale_no is present, unique, and collision-free with every
        # wayback id across the whole archive; prefer it when present.
        aid = str(a.get("sale_no") or a.get("id"))
        cur = a.get("currency")
        a_id = b.add_auction(
            "zacky", aid, a.get("name"), ym_date(a.get("year"), a.get("month")),
            cur, "HAMMER_PLUS_BUYERS_PREMIUM",
            a.get("snapshot_url"), a.get("snapshot_timestamp"))
        for lot in d.get("lots", []):
            fp = lot.get("final_price")
            sold = 1 if (fp and fp > 0) else 0
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("name"),
                "quantity": parse_qty_text(lot.get("quantity")),
                "bottle_size_dl": zacky_bottle_size_dl(lot.get("quantity")),
                "realised_price": to_float(fp) if fp else None,
                "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                "currency": cur, "sold": sold,
                "description": lot.get("description"),
            })
        n += 1
        if limit and n >= limit:
            break


# Confirmed real (Phase-2 audit, 2026-11-25): 248 raw "Search Results*.html"
# captures under Zacky/ were assumed to be dead search-form/navigation
# pages (no lot data) based on a single sample. A full scan of all 248
# found that assumption wrong for the majority -- 243 of them are
# paginated (20 lots/page) result listings for just 5 real, named
# auctions (one page each for the smallest, up to 98 pages for the
# largest), none of which exist in the archive's normalized
# ``auction-*.json`` files at all. Each page embeds the selected
# <option value="..."> as the site's own internal auction id -- confirmed
# a real collision risk against load_zacky's existing bare-integer ids
# (e.g. this id "244" already exists there for a wholly different 2023
# auction), so these use an "html-" prefix, same rationale as
# weinboerse-legacy's "legacy-" prefix.
_ZACKY_HTML_OPTION_RE = re.compile(
    r'<option[^>]*selected="selected"[^>]*value="([^"]*)"[^>]*>([^<]+)<')
_ZACKY_HTML_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
}


def _zacky_html_year(path):
    m = re.search(r"Zacky[/\\](\d{4})[/\\]", path)
    return int(m.group(1)) if m else None


def _zacky_html_month(name):
    low = name.lower()
    for word, num in _ZACKY_HTML_MONTHS.items():
        if word in low:
            return num
    return None


def _zacky_html_price(text):
    """'$1,838' / 'HKD17,150' -> (amount, currency); 'Passed'/'Information
    notyet available' (both confirmed real -- unsold/withdrawn) -> (None,
    currency carried separately by the caller, not derivable from these)."""
    text = (text or "").strip()
    m = re.match(r"^\$([\d,]+)$", text)
    if m:
        return float(m.group(1).replace(",", "")), "USD"
    m = re.match(r"^HKD([\d,]+)$", text)
    if m:
        return float(m.group(1).replace(",", "")), "HKD"
    return None, None


def _zacky_html_rows(page_html):
    soup = BeautifulSoup(page_html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        lot_span = tr.find("span", id=re.compile(r"lblLotNo$"))
        if not lot_span:
            continue
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 5:
            continue
        desc_a = tds[2].find("a")
        rows.append({
            "lot_no": lot_span.get_text(strip=True),
            "qty": tds[1].get_text(strip=True),
            "wine": (desc_a or tds[2]).get_text(strip=True),
            "size": tds[3].get_text(strip=True),
            "price_text": tds[4].get_text(strip=True),
        })
    return rows


def load_zacky_html(b, limit):
    # Pass 1: group every page by its selected auction id, keeping first-
    # seen provenance per lot_no -- confirmed real (0 conflicts checked
    # across the whole archive): pages overlap at their page boundary, but
    # a (auction id, lot_no) pair always carries identical content
    # wherever it repeats, so any one occurrence is authoritative.
    by_auction = {}
    for f in sorted(glob.glob(
            os.path.join(ARCHIVE, "Zacky", "**", "*.html"), recursive=True)):
        with open(f, encoding="utf-8", errors="replace") as fh:
            page_html = fh.read()
        m = _ZACKY_HTML_OPTION_RE.search(page_html)
        if not m or not m.group(1).strip():
            continue
        value, name = m.group(1), html.unescape(m.group(2).strip())
        entry = by_auction.setdefault(value, {
            "name": name, "year": _zacky_html_year(f), "lots": {},
        })
        for row in _zacky_html_rows(page_html):
            entry["lots"].setdefault(row["lot_no"], (f, row))

    n = 0
    for value, entry in sorted(by_auction.items()):
        # Currency is confirmed consistent per auction (checked across the
        # whole archive) -- derive it from the first lot that actually has
        # one (skips past any "Passed"/unknown-currency row).
        currency = next((_zacky_html_price(row["price_text"])[1]
                         for _, row in entry["lots"].values()
                         if _zacky_html_price(row["price_text"])[1]), None)
        date = ym_date(entry["year"], _zacky_html_month(entry["name"]))
        a_id = b.add_auction(
            "zacky", f"html-{value}", entry["name"], date, currency,
            "HAMMER_PLUS_BUYERS_PREMIUM")
        for lot_no, (f, row) in sorted(
                entry["lots"].items(), key=lambda kv: int(kv[0])):
            # Lots of one auction come from several different paginated
            # HTML files -- passing source_file/source_record_locator
            # explicitly instead of calling b.set_source(f) per lot
            # (confirmed real bug: that reset source_idx to 0 before
            # every single add_lot, so every lot ended up sharing the
            # one locator "lots[0]" instead of each lot keeping a
            # distinct, traceable one).
            price, _ = _zacky_html_price(row["price_text"])
            size = row["size"]
            mixed = 1 if size.lower() == "mixed" else None
            b.add_lot(a_id, {
                "lot_no": lot_no,
                "source_file": os.path.relpath(f, ARCHIVE),
                "source_record_locator": f"lot_no={lot_no}",
                "wine": row["wine"],
                "quantity": parse_qty_text(row["qty"]),
                "bottle_size_dl": None if mixed else parse_dl(size),
                "mixed_lot": mixed,
                "realised_price": price,
                "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                "currency": currency,
                "sold": 1 if price else 0,
            })
        n += 1
        if limit and n >= limit:
            break


def load_finarte(b, limit):
    n = 0
    # Review finding (2026-12-07, ingest/fetchers/finarte.py): every file
    # archived before the auction_id fix used a day-of-month id, so many
    # real wine auctions were never fetched at all, and several files
    # already here turned out to be a completely different department
    # (art, photographs, comics...) that happened to grab a day-of-month
    # slot first. The fix re-fetches every real auction tagged with the
    # confirmed department marker ("dipartimento": "DPT_Vini") -- filtering
    # on that tag BEFORE _dedupe_auction_files (not after) makes every
    # untagged old file inert here, including the non-wine ones, without
    # needing to also edit the already-uploaded CI archive artifact. Must
    # filter first, not after: on an equal lot count _dedupe_auction_files
    # keeps whichever file sorts first, which could be the stale untagged
    # one.
    all_files = _json_files("Finarte")
    files = [f for f in all_files
             if load_json(f).get("auction", {}).get("dipartimento")
             == "DPT_Vini"]
    # Review finding: the CI archive artifact is only updated by a
    # successful finarte ingest run, not by this code change landing --
    # between merge and that next successful run, the shared archive
    # holds ONLY untagged (pre-fix) files. Loading zero of them silently
    # would publish a DB with finarte quietly removed instead of failing
    # the build and keeping the previous good DB (see main()'s tmp_path/
    # os.replace). A directory with no files at all (e.g. a fresh test
    # environment) is a different, legitimate case and must not raise.
    if not files and all_files:
        raise RuntimeError(
            f"load_finarte: {len(all_files)} file(s) under Finarte/, "
            "none tagged dipartimento=DPT_Vini -- archive not yet "
            "migrated by a successful finarte ingest run")
    for f in _dedupe_auction_files(
            files, lambda d: str(d.get("auction", {}).get("slug"))):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("slug"))
        a_id = b.add_auction(
            "finarte", aid, a.get("name"), parse_date(a.get("date")),
            "EUR", "HAMMER")
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_nr")),
                "wine": lot.get("name"), "region": lot.get("region"),
                "vintage": to_int(lot.get("vintage")),
                "estimate_low": to_float(lot.get("estimate_min")),
                "estimate_high": to_float(lot.get("estimate_max")),
                "hammer_price": to_float(lot.get("hammer_price")),
                "price_basis": "HAMMER",
                "currency": lot.get("currency") or "EUR",
                "sold": 1 if lot.get("sold") else 0,
                "condition_text": lot.get("vat_regime"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_dorotheum(b, limit):
    n = 0
    for f in _json_files("Dorotheum"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "dorotheum", aid, a.get("name"), parse_date(a.get("date")),
            "EUR", "HAMMER")
        for lot in d.get("lots", []):
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_nr")),
                "wine": lot.get("name"),
                "estimate_low": to_float(lot.get("estimate")),
                "estimate_high": to_float(lot.get("estimate")),
                "hammer_price": to_float(lot.get("realized_price")),
                "price_basis": "HAMMER",
                "currency": lot.get("currency") or "EUR",
                "sold": 1 if lot.get("sold") else 0,
                "description": lot.get("description"),
            })
        n += 1
        if limit and n >= limit:
            break


def load_pandolfini(b, limit):
    n = 0
    for f in _dedupe_auction_files(
            _json_files("Pandolfini"),
            lambda d: str(d.get("auction", {}).get("id"))):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction(
            "pandolfini", aid, a.get("name"), parse_date(a.get("date")),
            "EUR", "HAMMER_PLUS_BUYERS_PREMIUM")
        for lot in d.get("lots", []):
            sp = lot.get("sold_price") or {}
            sold = 1 if sp.get("class") == "venduto" else 0
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_nr")),
                "wine": lot.get("name"),
                "estimate_low": euro_int(lot.get("estimate_low")),
                "estimate_high": euro_int(lot.get("estimate_high")),
                "realised_price": euro_int(sp.get("value")) if sp else None,
                "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                "currency": "EUR", "sold": sold,
                "description": lot.get("description"),
            })
        n += 1
        if limit and n >= limit:
            break


def _pdf_lot_price_table(path):
    """Parses a simple multi-column "LOT  PRICE  LOT  PRICE ..." post-
    sale results table (Pandolfini's sold-unsold-list/Resultat/Ottobre
    PDFs; Sothebys' own *-Results.pdf use the same layout) into
    {lot_no: price}. Lot numbers missing from the table are the
    unsold/withdrawn ones -- these tables only ever print sold lots.
    """
    text_parts = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text_parts.append(page.extract_text() or "")
    out = {}
    for line in "\n".join(text_parts).split("\n"):
        for lot_s, price_s in re.findall(r'(\d{1,4})\s+([\d.,]+)\b', line):
            price = euro_int(price_s)
            # A stray extra numeric token on a line would shift every
            # later (lot, price) pairing on it with no way to detect
            # that from the regex alone; a lot number repeating within
            # one table, each time with a DIFFERENT price, is the
            # signature such a shift would leave, so surface it loudly
            # instead of silently keeping whichever pairing matched
            # last. Every real table checked by hand (3 Pandolfini + a
            # spot check) never repeats a lot number at all.
            if price is None:
                continue
            if lot_s in out and out[lot_s] != price:
                print(f"WARN _pdf_lot_price_table: lot {lot_s} in {path} "
                      f"parsed with two different prices "
                      f"({out[lot_s]} then {price}) -- possible column "
                      f"misalignment, keeping the later one")
            # "0" is how a withdrawn/passed lot is sometimes printed in
            # this table rather than being omitted outright (unlike a
            # real sale, which is never literally zero) -- treating it
            # as "no price" avoids recording a false sale at EUR 0.
            if price:
                out[lot_s] = price
    return out


def _pandolfini_catalog_lots(path, col_bounds=(0, 150, 320, 1000),
                              marker_min_size=14):
    """Parses Pandolfini's pre-sale, 3-column photo-catalog PDFs (lot
    name/description/estimate -- no results) into {lot_no: [text lines]}.

    Lot numbers are set in a ~22pt display font, far larger than any
    other text on the page (~8.5pt); using that instead of a monotonic
    digit-sequence heuristic (the first prototype, see
    .opencode/plans/historical-data-backfill.md Phase 1 #1) avoids two
    false-positive classes found by hand: a stray single-digit quantity
    line (e.g. "6 bt" wrapping onto two lines puts a bare "6" on its own
    line) being mistaken for a lot marker and silently truncating the
    PRIOR lot's real content, and an asterisk-suffixed lot number
    ("180*", used for a themed sub-section in at least one catalog) not
    matching a plain-digit marker at all. Both fixes took 255/255 and
    280/280 lots recovered (from 194/255 and 91-of-256-sold) on the two
    catalogs this was built against.
    """
    lots = {}
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            words = page.extract_words()
            size_by_pos = {
                (round(c["x0"], 1), round(c["top"], 1)): c["size"]
                for c in page.chars
            }
            cols = defaultdict(list)
            for w in words:
                for i in range(3):
                    if col_bounds[i] <= w["x0"] < col_bounds[i + 1]:
                        cols[i].append(w)
                        break
            for ws in cols.values():
                ws.sort(key=lambda w: w["top"])
                lines, cur_top, cur = [], None, []
                for w in ws:
                    if cur_top is None or abs(w["top"] - cur_top) < 3:
                        cur.append(w)
                        cur_top = cur_top if cur_top is not None else w["top"]
                    else:
                        lines.append(cur)
                        cur, cur_top = [w], w["top"]
                if cur:
                    lines.append(cur)
                block = None
                for line in lines:
                    texts = [w["text"] for w in sorted(line, key=lambda w: w["x0"])]
                    size = size_by_pos.get(
                        (round(line[0]["x0"], 1), round(line[0]["top"], 1)))
                    is_marker = (len(texts) == 1
                                 and re.match(r'^\d{1,3}\*?$', texts[0])
                                 and size is not None and size >= marker_min_size)
                    if is_marker:
                        if block:
                            _pandolfini_catalog_store(lots, block, path)
                        block = {"lot_no": texts[0].rstrip("*"), "lines": []}
                    elif block:
                        # pylint's type inference doesn't narrow `block`
                        # past "truthy" here, so it still considers None
                        # (block's initial value) a possible type for
                        # the subscript below -- a false positive,
                        # confirmed flaky in CI (passed on master's last
                        # run, failed on an unrelated PR with this exact,
                        # unchanged line): `elif block:` can only be
                        # reached once block holds the dict assigned
                        # above, never None.
                        # pylint: disable-next=unsubscriptable-object
                        block["lines"].append(" ".join(texts))
                if block:
                    _pandolfini_catalog_store(lots, block, path)
    return lots


def _pandolfini_catalog_store(lots, block, path):
    """A lot number repeating within one catalog (e.g. a stray
    large-font digit elsewhere in a column misdetected as a second
    marker) would silently drop the first block's content with no
    warning -- mirrors the analogous check already in
    _pdf_lot_price_table. Not observed in either catalog this was
    built against, but cheap insurance against a future one."""
    lot_no = block["lot_no"]
    if lot_no in lots and lots[lot_no] != block["lines"]:
        print(f"WARN _pandolfini_catalog_lots: lot {lot_no} in {path} "
              f"detected twice with different content -- keeping the "
              f"later one, first was {lots[lot_no]!r}")
    lots[lot_no] = block["lines"]


def _pandolfini_catalog_fields(lines):
    """Lot name is the first 1-2 text lines of a catalog block (producer
    +/- vintage, or a "Selezione ..." collective title +/- category);
    the rest (vintages/quantities/estimate/condition notes) is kept
    verbatim as description rather than hand-splitting further -- same
    "let the downstream normalizer read the free text" convention
    load_pandolfini (the live JSON loader) already relies on."""
    est_low = est_high = None
    for l in lines:
        m = re.search(r'Euro\s+([\d.,]+)(?:\s*/\s*([\d.,]+))?', l)
        if m:
            est_low = euro_int(m.group(1))
            est_high = euro_int(m.group(2)) if m.group(2) else est_low
            break
    wine = " ".join(lines[:2]).strip() or None
    description = " ".join(lines[2:]).strip() or None
    return wine, description, est_low, est_high


def load_pandolfini_legacy(b, limit):
    """Three pre-API Pandolfini auctions, confirmed real and previously
    unparsed by the 2026-11-24 archive-vs-loader audit (see
    .opencode/plans/historical-data-backfill.md, Phase 1 #1). A fourth
    candidate, 29-30.10.2018 ("Catalogo_vini_ottobre_bassa.pdf"), was
    checked and excluded: all 188 pages are pre-sale estimates only
    ("Euro X/Y"), no results of any kind were ever archived for it, so
    there is nothing to recover.

    Two different source shapes:
    - 2015-12-11 and 2016-10-20 (Ottobre2016): the site's post-sale
      "Results" page was never archived at all for these -- only a
      flat post-sale price table (lot number + price, no wine names)
      and the separate pre-sale photo catalog (wine names/descriptions/
      estimates, no prices) survive. Joined by lot number via
      _pdf_lot_price_table + _pandolfini_catalog_lots.
    - 2016-04-15: the site's old static "Results_N.html"/"Result_N.html"
      pages *do* carry name+price together already (no catalog join
      needed) -- cross-checked against Resultat_2016.pdf's own 261-sold-
      lot price table, which matches this source's 261 sold rows
      exactly, confirming it is already the complete sold set.
    """
    n = 0

    CATALOG_AUCTIONS = [
        ("legacy-2015-12-11", "2015-12-11",
         "2015/11.12.2015/sold-unsold-list-2015.pdf",
         "2015/11.12.2015/Catalogo_vini_bassa.pdf"),
        ("legacy-2016-10-20", "2016-10-20",
         "2016/Oktober/Ottobre2016.pdf",
         "2016/Oktober/PANDOLFINI_OTT_2016_-_VINI.pdf"),
    ]
    for aid, date_str, price_rel, catalog_rel in CATALOG_AUCTIONS:
        price_path = os.path.join(ARCHIVE, "Pandolfini", price_rel)
        catalog_path = os.path.join(ARCHIVE, "Pandolfini", catalog_rel)
        if not (os.path.exists(price_path) and os.path.exists(catalog_path)):
            continue
        prices = _pdf_lot_price_table(price_path)
        catalog = _pandolfini_catalog_lots(catalog_path)
        a_id = b.add_auction("pandolfini", aid, f"Pandolfini {date_str}",
                             parse_date(date_str), "EUR",
                             "HAMMER_PLUS_BUYERS_PREMIUM")
        b.set_source(catalog_path)
        # Every lot's name/description/estimate comes from catalog_path
        # (the default set above), but a SOLD lot's realised_price and
        # sold=1 status come from the separate price_path table instead
        # -- pointing every row at catalog_path regardless would make a
        # wrong realised_price impossible to trace back to the file it
        # actually came from.
        price_source = os.path.relpath(price_path, ARCHIVE)
        catalog_source = os.path.relpath(catalog_path, ARCHIVE)
        for lot_no, lines in catalog.items():
            wine, desc, est_low, est_high = _pandolfini_catalog_fields(lines)
            price = prices.get(lot_no)
            b.add_lot(a_id, {
                "lot_no": lot_no,
                "wine": wine,
                "description": desc,
                "estimate_low": est_low,
                "estimate_high": est_high,
                "realised_price": price,
                "source_file": price_source if price is not None else catalog_source,
                "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                "currency": "EUR",
                "sold": 1 if price is not None else 0,
            })
        n += 1
        if limit and n >= limit:
            return

    files = sorted(glob.glob(os.path.join(
        ARCHIVE, "Pandolfini", "2016", "15.04.2016", "Result_*.html")))
    if files:
        a_id = b.add_auction("pandolfini", "legacy-2016-04-15",
                             "Pandolfini 2016-04-15", parse_date("2016-04-15"),
                             "EUR", "HAMMER_PLUS_BUYERS_PREMIUM")
        for f in files:
            b.set_source(f)
            # Declared charset is iso-8859-1 but the euro sign (and other
            # 0x80-0x9F bytes) only decode correctly as cp1252 -- a common
            # mislabel on old Windows-era static pages; utf-8/latin-1
            # both silently mangle "Estimate"/"Price realized" into an
            # unparseable "\x80"/"�", which earlier made euro_int()
            # fail silently and return None for every single lot.
            with open(f, encoding="cp1252") as fh:
                page_html = fh.read()
            soup = BeautifulSoup(page_html, "html.parser")
            for p in soup.select("p.lotItemTiles"):
                num = p.select_one("span.numberLot")
                title = p.select_one("span.title")
                if not num or not title:
                    continue
                desc = p.select_one("span.desc")
                est = p.select_one("span.estimate")
                stato = p.select_one("span.statoLotto b")
                desc_text = desc.get_text(" ", strip=True) if desc else None
                est_low = est_high = None
                if est:
                    est_text = est.get_text(" ", strip=True)
                    est_text = est_text.replace("Estimate", "").strip()
                    parts = est_text.split("/")
                    if len(parts) == 2:
                        est_low = euro_int(parts[0])
                        est_high = euro_int(parts[1])
                    elif len(parts) == 1 and parts[0]:
                        # A handful of lots show one value, not a range
                        # (no "/") -- store it as both bounds rather than
                        # silently dropping a real, parseable estimate.
                        est_low = est_high = euro_int(parts[0])
                sold = 0
                realised = None
                if stato and "venduto" in (stato.get("class") or []):
                    stato_text = stato.get_text(" ", strip=True)
                    stato_text = stato_text.replace("Price realized:", "").strip()
                    realised = euro_int(stato_text)
                    sold = 1
                b.add_lot(a_id, {
                    "lot_no": num.get_text(strip=True),
                    "wine": title.get_text(strip=True),
                    "description": desc_text,
                    "estimate_low": est_low,
                    "estimate_high": est_high,
                    "realised_price": realised,
                    "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                    "currency": "EUR",
                    "sold": sold,
                })
        n += 1
        if limit and n >= limit:
            return


def _koppe_has_lot_no(d):
    """Tie-break key for _dedupe_auction_files: confirmed real on
    Koppe ids 1/2/3/4/8/9/10, every dated (pre-pipeline) capture lacks
    lot_no/label entirely while every flat re-fetch has them -- on an
    equal lot count, prefer the file that actually has it. Counts
    across every lot, not just the first one: a single-lot check
    would silently fall back to the accidental sort-order pick this
    tie-break exists to avoid, for the (unconfirmed but possible --
    the fetcher's own docstring calls lot_no "almost every lot, not
    every lot") case where a fresh capture's own first lot happens to
    be the one missing it."""
    return sum(1 for lot in d.get("lots") or [] if lot.get("lot_no") is not None)


def load_koppe(b, limit):
    n = 0
    for f in _dedupe_auction_files(
            _json_files("Koppe"),
            lambda d: str(d.get("auction", {}).get("id")),
            tie_break_key_fn=_koppe_has_lot_no):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        a_id = b.add_auction("koppe", aid, a.get("name"),
                             parse_date(a.get("date")), "EUR", "HAMMER")
        for idx, lot in enumerate(d.get("lots", []), start=1):
            # A pre-fix archived file (or a dated out-of-pipeline one,
            # see ingest/fetchers/koppe.py's module docstring) can still
            # have no lot_no/position field at all -- str(None) made
            # every lot in an auction share the literal lot_no "None",
            # which collided as a false "duplicate" whenever two
            # genuinely different lots happened to share the same wine
            # text and price. The list position is stable and unique
            # per auction; it's not the real catalog number, but it's a
            # real identifier where none existed before.
            lot_no = lot.get("lot_no")
            b.add_lot(a_id, {
                "lot_no": str(lot_no) if lot_no is not None else str(idx),
                "wine": lot.get("name"),
                "region": lot.get("region"),
                "vintage": to_int(lot.get("vintage")),
                "color": lot.get("color") or None,
                "bottle_size_dl": parse_dl(
                    (lot.get("bottle_size") or "").replace(",", ".") or None),
                "hammer_price": to_float(lot.get("hammer_price")),
                "price_basis": "HAMMER", "currency": "EUR",
                "description": ", ".join(lot.get("format") or []) or None,
                # A marketing label ("TOP PRICE", "only 4 bottles
                # worldwide" ...) the site shows instead of the lot's
                # own number, recovered separately by the fetcher (see
                # ingest/fetchers/koppe.py's _reconstruct_bracketed_
                # lot_numbers) -- kept here rather than folded into
                # description, since it reads nothing like a wine's
                # own bundle/size text and a size/quantity parser over
                # description could misread it as one.
                "note": lot.get("label"),
            })
        n += 1
        if limit and n >= limit:
            break


# Confirmed real (Koppe historical PDF backfill, 2026-11-26): 44
# katalog+ergebnis PDF pairs across 2015-2024 (plus 10 confirmed
# unrecoverable gaps: 8 where only one of the pair exists, documented
# below) were never loaded by load_koppe at all (JSON-only). The
# katalog's own layout is the same hard 2-column "marker mid-block"
# problem that stalled Sothebys (see the plan doc's Phase-1 writeup),
# but unlike Sothebys the marker here has a fully robust, position-
# independent signal: it's the sole bold ~10pt digit-only word
# immediately left of the literal "EUR" on its own data line -- no
# assumed pixel column at all, so it survives both eras' margin
# differences. ergebnis is the simple multi-column Lotnummer/Preis
# table _pdf_lot_price_table already reads for Pandolfini.
#  Review finding: both regexes used to REQUIRE the literal "l" unit
# token after the size number. Confirmed real (23052015/lot 85,
# "Guigal, Etienne Chateauneuf-du-Pape 1999 0,75", no "l" anywhere):
# up to 125 of 51,132 lots lose their vintage/size entirely this way,
# falling back to the raw, unparsed title. The unit token is now
# optional -- it still gets consumed when present, same as before.
#  Review finding: the size group used to accept ANY digit run
# ([\d.,]+), including bare integers. Confirmed real (23042016/1378,
# "Versteigerungswein 2011 1999 0,75 l" -- "2011" is the re-auction
# year, "1999" the wine's real vintage; 23052015/1706, "Elevation
# 1147 1997 0,75 l" -- "1147" a cuvee/block code baked into the name,
# "1997" the real vintage): whenever an extra bare-integer number
# sits between the name and the real vintage+size pair, the lazy
# "name" group stopped at that FIRST 4-digit number as "vintage" and
# then grabbed the NEXT bare integer as "size" -- producing nonsense
# sizes like 1999 l (19990.0 dl). Every real size in this archive
# carries a decimal separator (0,75 / 1,0 / 0,375 / 12,0 ...), so
# requiring one in the size group forces the regex to backtrack past
# the spurious number and bind to the real vintage+size pair instead
# (242 lots fixed across all 44 auctions; 0 lots lost a previously-
# valid size). For a spirit with two number tokens that both look
# like plausible years (18032017/963, "...Bottled 2004 1988 1,0 l" --
# e.g. a bottling year next to a distillation year with the label
# itself not printed), this picks whichever one immediately precedes
# the real size as "vintage" -- a documented best-effort choice for an
# inherently ambiguous case, not a verified-correct one; every WINE
# case checked by hand came out with the actual correct vintage.
# Confirmed real (18032017/955, "...Uigeadaik The Ultimate Traditional
# Strength, 54,2 % Vol. ... 0,7 l Schottland"): a cask-strength
# whisky's ABV is itself a decimal (54,2%, not a round 43%), so it
# passes the decimal-separator check above too -- distinguished from
# a real size by the literal "%" immediately following it, which a
# real size token never has.
_KOPPE_PDF_TITLE_RE = re.compile(
    r"^(?P<name>.*?)\s+(?P<vintage>\d{4})\s+(?P<size>\d+[.,]\d+)(?!\s*%)\s*"
    r"(?:l\b)?\s*(?P<region>.*)$")
# Confirmed real (same file, lot 507: "Guigal, Etienne Cote Rotie La
# Mouline 2007", nothing printed after the vintage at all -- no size
# ever existed to find): tried AFTER the vintage+size regex above, so
# it only ever fires when that one genuinely found no size number,
# not whenever "l" happens to be missing. Without this tier, the
# vintage itself was captured as "size" by the no-vintage regex below.
_KOPPE_PDF_TITLE_VINTAGE_ONLY_RE = re.compile(
    r"^(?P<name>.*?)\s+(?P<vintage>\d{4})\s*(?P<region>.*)$")
# Same decimal-separator requirement (and same ABV-percentage guard)
# as the vintage+size regex above, for titles with no vintage at all
# (e.g. "Quinta do Noval Tawny Port 40 Years NV 0,75 l Douro" -- "40"
# is an age statement, not a size).
_KOPPE_PDF_TITLE_NO_VINTAGE_RE = re.compile(
    r"^(?P<name>.*?)\s+(?P<size>\d+[.,]\d+)(?!\s*%)\s*(?:l\b)?\s*(?P<region>.*)$")
_KOPPE_PDF_EST_RE = re.compile(r"EUR\s+(?P<lo>[\d.,]+)\s*-\s*(?P<hi>[\d.,]+)")
_KOPPE_PDF_SIZE_TOKEN_RE = re.compile(r"\b[\d.,]+\s*l\b")

# (auction_id, date, katalog relpath, ergebnis relpath) -- date is the
# ergebnis header's own "Ergebnis <Ort>, DD.MM.YYYY" line (confirmed
# cross-checked against the katalog's own header date wherever the
# katalog prints one on its first page at all: 0 conflicts found, the
# katalog simply omits it more often than not). auction_id is the
# house's own catalog number where printed on the files themselves
# (2016 September "357" on, found on the 357_Ergebnis.pdf filename
# itself even though its katalog.pdf doesn't repeat the number); the
# older, undated-by-the-house 2015-2019 files use the ergebnis date
# (DDMMYYYY) instead, since the house gave them no number at all.
_KOPPE_PDF_AUCTIONS = [
    ("23052015", "2015-05-23", "Koppe/2015/Auktionskatalog_23052015.pdf",
     "Koppe/2015/Ergebnis_23052015.pdf"),
    ("24102015", "2015-10-24", "Koppe/2015/Auktionskatalog_24102015.pdf",
     "Koppe/2015/Ergebnis_24102015.pdf"),
    ("05122015", "2015-12-05", "Koppe/2015/Dezember2015/katalog.pdf",
     "Koppe/2015/Dezember2015/Ergebnis.pdf"),
    ("27062015", "2015-06-27",
     "Koppe/2015/Juni2015/AuktionskatalogEndeJuni.pdf",
     "Koppe/2015/Juni2015/Ergebnis.pdf"),
    ("23042016", "2016-04-23", "Koppe/2016/April2016/Auktionskatalog.pdf",
     "Koppe/2016/April2016/Ergebnis.pdf"),
    ("11062016", "2016-06-11", "Koppe/2016/Juni2016/katalog.pdf",
     "Koppe/2016/Juni2016/Ergebnis.pdf"),
    ("19032016", "2016-03-19", "Koppe/2016/März2016/katalog.pdf",
     "Koppe/2016/März2016/Ergebnis.pdf"),
    ("22102016", "2016-10-22", "Koppe/2016/Oktober/katalog.pdf",
     "Koppe/2016/Oktober/ergebnis.pdf"),
    ("357", "2016-09-10", "Koppe/2016/September/katalog.pdf",
     "Koppe/2016/September/357_Ergebnis.pdf"),
    ("29042017", "2017-04-29", "Koppe/2017/April/katalog.pdf",
     "Koppe/2017/April/ergebnis.pdf"),
    ("02122017", "2017-12-02", "Koppe/2017/Dezember/katalog.pdf",
     "Koppe/2017/Dezember/ergebnis.pdf"),
    ("28012017", "2017-01-28", "Koppe/2017/Januar/katalog.pdf",
     "Koppe/2017/Januar/Ergebnis.pdf"),
    ("10062017", "2017-06-10", "Koppe/2017/Juni/katalog.pdf",
     "Koppe/2017/Juni/Ergebnis.pdf"),
    ("18032017", "2017-03-18", "Koppe/2017/März/katalog.pdf",
     "Koppe/2017/März/ergebnis.pdf"),
    ("21042018", "2018-04-21", "Koppe/2018/April/katalog.pdf",
     "Koppe/2018/April/ergebnis.pdf"),
    ("08092018", "2018-09-08", "Koppe/2018/September/katalog.pdf",
     "Koppe/2018/September/ergebnis.pdf"),
    ("16032019", "2019-03-16", "Koppe/2019/märz/katalog.pdf",
     "Koppe/2019/märz/ergebnis.pdf"),
    ("427", "2020-12-05", "Koppe/2020/Dezember/427_katalog.pdf",
     "Koppe/2020/Dezember/427_ergebnis.pdf"),
    ("428", "2020-12-27", "Koppe/2020/Dezember/428_katalog.pdf",
     "Koppe/2020/Dezember/428_ergebnis.pdf"),
    ("414", "2020-01-25", "Koppe/2020/Januar/414_katalog.pdf",
     "Koppe/2020/Januar/414_ergebnis.pdf"),
    ("421", "2020-07-12", "Koppe/2020/Juli/421_katalog.pdf",
     "Koppe/2020/Juli/421_ergebnis.pdf"),
    # Confirmed real: this one ergebnis file's own name has a doubled
    # ".pdf.pdf" extension in the archive -- not a typo to silently
    # "fix" by renaming the source, just read it as it exists.
    ("420", "2020-06-20", "Koppe/2020/Juni/420_katalog.pdf",
     "Koppe/2020/Juni/420_ergebnis.pdf.pdf"),
    ("416", "2020-03-07", "Koppe/2020/Maerz/416_katalog.pdf",
     "Koppe/2020/Maerz/416_ergebnis.pdf"),
    ("426", "2020-11-08", "Koppe/2020/November/426_katalog.pdf",
     "Koppe/2020/November/426_ergebnis.pdf"),
    ("425", "2020-10-17", "Koppe/2020/Oktober/425_katalog.pdf",
     "Koppe/2020/Oktober/425_ergebnis.pdf"),
    ("423", "2020-09-05", "Koppe/2020/September/423_katalog.pdf",
     "Koppe/2020/September/423_ergebnis.pdf"),
    ("424", "2020-09-27", "Koppe/2020/September/424_katalog.pdf",
     "Koppe/2020/September/424_ergebnis.pdf"),
    ("429", "2021-01-24", "Koppe/2021/Januar/429_katalog.pdf",
     "Koppe/2021/Januar/429_ergebnis.pdf"),
    ("430", "2021-02-14", "Koppe/2021/Januar/430_katalog.pdf",
     "Koppe/2021/Januar/430_ergebnis.pdf"),
    ("431", "2021-03-07", "Koppe/2021/März/431_katalog.pdf",
     "Koppe/2021/März/431_ergebnis.pdf"),
    ("446", "2022-01-16", "Koppe/2022/446_katalog.pdf",
     "Koppe/2022/446_ergebnis.pdf"),
    ("447", "2022-02-06", "Koppe/2022/447_katalog.pdf",
     "Koppe/2022/447_ergebnis.pdf"),
    ("448", "2022-02-27", "Koppe/2022/448_katalog.pdf",
     "Koppe/2022/448_ergebnis.pdf"),
    ("449", "2022-03-20", "Koppe/2022/449_katalog.pdf",
     "Koppe/2022/449_ergebnis.pdf"),
    ("450", "2022-04-10", "Koppe/2022/450_katalog.pdf",
     "Koppe/2022/450_ergebnis.pdf"),
    ("451", "2022-05-01", "Koppe/2022/451_katalog.pdf",
     "Koppe/2022/451_ergebnis.pdf"),
    ("452", "2022-05-22", "Koppe/2022/452_katalog.pdf",
     "Koppe/2022/452_ergebnis.pdf"),
    ("453", "2022-06-12", "Koppe/2022/453_katalog.pdf",
     "Koppe/2022/453_ergebnis.pdf"),
    ("483", "2024-03-03", "Koppe/2024/483_katalog.pdf",
     "Koppe/2024/483_ergebnis.pdf"),
    ("484", "2024-03-24", "Koppe/2024/484_katalog.pdf",
     "Koppe/2024/484_ergebnis.pdf"),
    ("485", "2024-04-14", "Koppe/2024/485_katalog.pdf",
     "Koppe/2024/485_ergebnis.pdf"),
    ("486", "2024-05-05", "Koppe/2024/486_katalog.pdf",
     "Koppe/2024/486_ergebnis.pdf"),
    ("487", "2024-05-26", "Koppe/2024/487_katalog.pdf",
     "Koppe/2024/487_ergebnis.pdf"),
    ("488", "2024-06-16", "Koppe/2024/488_katalog.pdf",
     "Koppe/2024/488_ergebnis.pdf"),
]
# 10 confirmed, checked gaps -- NOT in the list above, not a parser
# miss: one side of the pair genuinely doesn't exist in the archive.
# Katalog only (no ergebnis anywhere): 2015 KatalogSeptember2015.pdf,
# 2016 Dezember/katalog.pdf, 2016 Februar2016/Auktionskatalog.pdf,
# 2017 November/katalog.pdf, 2017 september/katalog.pdf, 2018
# Oktober/katalog.pdf, 2022 454_katalog.pdf. Ergebnis only (no katalog
# anywhere, so no wine names recoverable at all): 2019
# september/408_ergebnis.pdf.


def _koppe_pdf_is_title_weight(w):
    """Bold, ~10pt -- the title/marker font weight, as opposed to a
    larger bold display number (a rating callout) or the plain/italic
    condition and estimate text."""
    return "Bold" in w.get("fontname", "") and 9.0 <= w["size"] <= 10.5


def _koppe_pdf_marker_candidate(w):
    return (_koppe_pdf_is_title_weight(w)
            and re.fullmatch(r"\d{1,4}", w["text"]))


def _koppe_pdf_line_groups(words):
    lines = defaultdict(list)
    for w in words:
        lines[round(w["top"], 1)].append(w)
    return [(top, sorted(lines[top], key=lambda w: w["x0"]))
            for top in sorted(lines)]


def _koppe_pdf_find_markers(lines):
    """A lot's data line is the one containing the literal word "EUR";
    its marker is the bold ~10pt digit-only word closest to (left of)
    EUR on that line -- a fully position-independent signal (confirmed
    real: an x0-anchor-column approach broke across eras whose column
    margin shifts with digit count). Two different lots (one per
    column) can share the exact same rounded line top, merging into
    one "line" with two "EUR" occurrences -- each needs its own
    search, bounded to start after the previous EUR match, not the
    line's start. The closest-not-leftmost choice matters too: a
    title's own vintage year can land bold on that same merged line,
    to the marker's left."""
    markers = []
    for top, line in lines:
        texts = [w["text"] for w in line]
        eur_idxs = [i for i, t in enumerate(texts) if t == "EUR"]
        prev_idx = 0
        for eur_idx in eur_idxs:
            eur_x0 = line[eur_idx]["x0"]
            candidates = [w for w in line[prev_idx:eur_idx]
                         if _koppe_pdf_marker_candidate(w)
                         and w["x0"] < eur_x0]
            prev_idx = eur_idx + 1
            if not candidates:
                continue
            marker = max(candidates, key=lambda w: w["x0"])
            markers.append({"top": top, "x0": marker["x0"],
                           "val": int(marker["text"])})
    return markers


#  Review finding: splitting on the single largest x0 gap unconditionally
# risked mistaking a digit-count width shift (1-digit vs 2-digit lot
# numbers in the SAME column) for a real column boundary on a page
# that is actually single-column. Checked against the real archive:
# the gap this function actually picks never falls below this
# threshold anywhere in all 44 auctions (measured range 272-279pt,
# matching the physical page's real column gutter) -- a digit-width
# shift is on the order of a few points, nowhere close. Kept as a
# defensive floor for any future auction file, not because it has
# ever fired.
_KOPPE_PDF_MIN_COLUMN_GAP = 100


def _koppe_pdf_assign_columns(markers):
    """Cluster the CONFIRMED markers' x0 into (at most) 2 columns by
    the single largest gap in sorted x0. The boundary used to split
    every OTHER word on the page is a small margin inside column 2's
    own leftmost marker x0, not the midpoint between the two markers
    (confirmed real: column 1's own wrapped title/condition text
    legitimately extends past its own marker, right up near column
    2's)."""
    xs = sorted(set(m["x0"] for m in markers))
    if len(xs) <= 1:
        for m in markers:
            m["col"] = 0
        return markers, None
    gaps = [(xs[i + 1] - xs[i], xs[i + 1]) for i in range(len(xs) - 1)]
    gap_size, right_col_min_x0 = max(gaps)
    if gap_size < _KOPPE_PDF_MIN_COLUMN_GAP:
        for m in markers:
            m["col"] = 0
        return markers, None
    boundary = right_col_min_x0 - 10
    for m in markers:
        m["col"] = 0 if m["x0"] < right_col_min_x0 else 1
    return markers, boundary


def _koppe_pdf_parse_block(block_words, lot_no):
    lines = _koppe_pdf_line_groups(block_words)
    bold_lines, italic_lines, plain_lines, data_line = [], [], [], None
    for _, line in lines:
        texts = [w["text"] for w in line]
        marker_idx = next(
            (i for i, w in enumerate(line)
             if _koppe_pdf_marker_candidate(w) and w["text"] == str(lot_no)
             and "EUR" in texts),
            None)
        if marker_idx is not None:
            data_line = " ".join(t for i, t in enumerate(texts)
                                 if i != marker_idx)
            continue
        if any(_koppe_pdf_is_title_weight(w) for w in line):
            bold_lines.append(" ".join(texts))
        elif any("Italic" in w.get("fontname", "") for w in line):
            italic_lines.append(" ".join(texts))
        elif (all(re.fullmatch(r"_+", t) for t in texts)
              or any(w["size"] > 11 for w in line)):
            continue  # separator line, or a page header -- not content
        else:
            # Confirmed real cross-era format difference: the 2015-era
            # catalogs print the region on its own PLAIN (not bold)
            # line right after the bold title, instead of folding it
            # into the same bold text the 2024-era catalogs use.
            plain_lines.append(" ".join(texts))
    title = " ".join(bold_lines)
    size_tokens = _KOPPE_PDF_SIZE_TOKEN_RE.findall(title)
    mixed_lot = 1 if len(size_tokens) > 1 else None
    if mixed_lot:
        # Confirmed real: a lot bundling several different wines has
        # no single vintage/size/region of its own -- the title regex
        # would otherwise grab the FIRST wine's size as "the" size and
        # dump the SECOND wine's entire title into "region". Keep the
        # full raw text as the name, leave the structured fields empty
        # rather than mis-split them.
        wine = {"name": title or None, "vintage": None, "size": None,
               "region": None}
    else:
        m = _KOPPE_PDF_TITLE_RE.match(title)
        if not m:
            m = _KOPPE_PDF_TITLE_VINTAGE_ONLY_RE.match(title)
        if not m:
            m = _KOPPE_PDF_TITLE_NO_VINTAGE_RE.match(title)
        region = (m.group("region").strip() if m else None) or None
        if not region and plain_lines:
            region = plain_lines[0].strip() or None
        wine = {
            "name": (m.group("name").strip() if m else title) or None,
            "vintage": m.group("vintage")
            if (m and "vintage" in m.groupdict()) else None,
            "size": m.group("size")
            if (m and "size" in m.groupdict()) else None,
            "region": region,
        }
    condition = " ".join(italic_lines).strip()
    qty_text = None
    est_lo = est_hi = None
    if data_line:
        est_m = _KOPPE_PDF_EST_RE.search(data_line)
        if est_m:
            est_lo, est_hi = est_m.group("lo"), est_m.group("hi")
            qty_text = data_line[:est_m.start()].strip()
        else:
            qty_text = data_line.strip()
    return {
        "wine": wine, "condition": condition, "qty_text": qty_text,
        "est_lo": est_lo, "est_hi": est_hi, "mixed_lot": mixed_lot,
    }


def _koppe_pdf_parse_katalog(path):
    """Returns {lot_no: parsed_block} across the whole PDF.

    Review finding, confirmed real and traced to a wrong DB row
    (2015/Auktionskatalog_23052015.pdf, lot 149: a Rayas "Pignan"
    title sitting at the very bottom of one column/page -- physically
    printed there because it's the start of the row the NEXT marker's
    block belongs to -- used to fall after that column's own last
    marker and get silently discarded, leaving lot 149 named only
    after a different, unrelated wine from the SAME multi-bottle lot).
    Every word on a page is assigned a single sortable global key
    ``(page_index, column, top)`` -- lexicographic tuple order is
    exactly page-ascending/column-ascending/top-ascending reading
    order -- and a block is simply every word whose key falls between
    two consecutive markers' own keys in that SAME global order, so
    trailing column/page content is never dropped, only ever handed
    to whichever marker legitimately follows it.
    """
    all_words = []  # (global_key, word)
    all_markers = []  # (global_key, lot_no)
    with pdfplumber.open(path) as pdf:
        for pi, page in enumerate(pdf.pages):
            words = page.extract_words(extra_attrs=["size", "fontname"])
            lines = _koppe_pdf_line_groups(words)
            markers, boundary = _koppe_pdf_assign_columns(
                _koppe_pdf_find_markers(lines))
            for w in words:
                if boundary is None:
                    col = 0
                else:
                    col = 0 if w["x0"] < boundary else 1
                all_words.append(((pi, col, round(w["top"], 1)), w))
            for m in markers:
                all_markers.append(
                    ((pi, m["col"], round(m["top"], 1)), m["val"]))
    all_words.sort(key=lambda kw: kw[0])
    all_markers.sort(key=lambda km: km[0])

    lots = {}
    prev_wine = None
    prev_key = (-1, -1, -1.0)
    word_idx = 0
    n_words = len(all_words)
    for key, lot_no in all_markers:
        block = []
        while word_idx < n_words and all_words[word_idx][0] <= key:
            if all_words[word_idx][0] > prev_key:
                block.append(all_words[word_idx][1])
            word_idx += 1
        parsed = _koppe_pdf_parse_block(block, lot_no)
        if not parsed["wine"]["name"] and prev_wine:
            parsed["wine"] = prev_wine
        else:
            prev_wine = parsed["wine"]
        lots[lot_no] = parsed
        prev_key = key
    return lots


def _koppe_pdf_resolve(path):
    """Review finding: several _KOPPE_PDF_AUCTIONS relpaths contain
    umlauts ("März"/"märz") as literal NFC source strings, which do
    not byte-match the archive's own on-disk NFD-normalized filenames
    on a filesystem that doesn't normalize lookups itself (macOS's own
    HFS+/APFS does, silently papering over this; CI's ext4 would not).
    Falls back to the NFD form before giving up, so a real path
    mismatch is confirmed, not assumed, on every platform."""
    if os.path.exists(path):
        return path
    nfd = unicodedata.normalize("NFD", path)
    if os.path.exists(nfd):
        return nfd
    return None


def load_koppe_legacy(b, limit):
    n = 0
    for aid, date, kat_rel, erg_rel in _KOPPE_PDF_AUCTIONS:
        kat_path = _koppe_pdf_resolve(os.path.join(ARCHIVE, kat_rel))
        erg_path = _koppe_pdf_resolve(os.path.join(ARCHIVE, erg_rel))
        if not (kat_path and erg_path):
            print(f"WARN koppe-legacy {aid}: katalog or ergebnis file not "
                  f"found ({kat_rel!r} / {erg_rel!r}) -- skipping")
            continue
        prices = _pdf_lot_price_table(erg_path)
        # Review finding: _pdf_lot_price_table keys are the raw matched
        # text, not normalized -- a zero-padded lot number in the
        # ergebnis PDF (e.g. "085") would then never match
        # prices.get(str(lot_no)) below, which looks up by the
        # int-normalized form ("85"). Never actually occurs in the real
        # archive (checked: 0 of 44 files), but costs nothing to guard.
        prices = {str(int(k)): v for k, v in prices.items()}
        katalog_lots = _koppe_pdf_parse_katalog(kat_path)
        price_nums = sorted(int(k) for k in prices)
        # Per-auction completeness gate: fail loudly (skip the whole
        # auction) rather than silently add price-only rows for a
        # format variant this parser hasn't actually been validated
        # against -- confirmed real risk, only 2 of the 44 auctions
        # (one per era) were hand-validated this deeply; a real sold
        # lot missing from the katalog here means the marker-detection
        # assumptions above don't hold for this specific file, not
        # that the lot never existed.
        missing = [x for x in price_nums if x not in katalog_lots]
        if price_nums and len(missing) / len(price_nums) > 0.02:
            print(f"WARN koppe-legacy {aid}: {len(missing)}/"
                  f"{len(price_nums)} ergebnis lots missing from the "
                  "katalog (>2%) -- skipping this auction, not "
                  "guessing")
            continue
        b.set_source(kat_path)
        # Review finding: a sold lot's hammer_price/sold come from
        # erg_path, but set_source above (and relying on it alone)
        # would record source_file=kat_path for EVERY row regardless --
        # the same traceability gap load_pandolfini_legacy explicitly
        # avoids (see its own comment above): a wrong hammer_price
        # would be impossible to trace back to the file it actually
        # came from. Pass source_file explicitly per row instead.
        kat_source = os.path.relpath(kat_path, ARCHIVE)
        erg_source = os.path.relpath(erg_path, ARCHIVE)
        a_id = b.add_auction("koppe", f"legacy-{aid}", None, date,
                             "EUR", "HAMMER")
        all_nums = sorted(set(price_nums) | set(katalog_lots))
        for lot_no in all_nums:
            parsed = katalog_lots.get(lot_no) or {}
            wine = parsed.get("wine") or {}
            size = wine.get("size")
            price = prices.get(str(lot_no))
            est_lo = parsed.get("est_lo")
            est_hi = parsed.get("est_hi")
            b.add_lot(a_id, {
                "lot_no": str(lot_no),
                "source_file": erg_source if price else kat_source,
                "wine": wine.get("name"),
                "vintage": to_int(wine.get("vintage")),
                "region": wine.get("region"),
                # Review finding: to_float(size)*10 mis-fires on
                # to_float's own thousands-separator heuristic for a
                # half-bottle size like "0,375" (reads as "375", not
                # 0.375 -- 1,284 lots across the real archive), writing
                # 3750.0dl instead of 3.75dl. parse_dl already handles
                # this (and every other size seen) correctly once the
                # bare number is turned back into the "N l" shape its
                # own unit regex expects -- this group never captured
                # the "l" itself, only the number before it.
                "bottle_size_dl": (parse_dl(size.replace(",", ".") + " l")
                                  if size else None),
                "mixed_lot": parsed.get("mixed_lot"),
                "quantity": parse_qty_text(parsed.get("qty_text")),
                "hammer_price": price,
                "price_basis": "HAMMER", "currency": "EUR",
                "condition_text": parsed.get("condition") or None,
                "estimate_low": to_float(est_lo),
                "estimate_high": to_float(est_hi),
                "sold": 1 if price else 0,
            })
        n += 1
        if limit and n >= limit:
            break


def load_whiskyauction(b, limit):
    """whisky.auction's own wine/champagne sales (see
    ingest/fetchers/whiskyauction.py) -- GBP, hammer price only.

    A lot's ``sold`` flag is set by the fetcher from its CSS class
    (Met/NA/Aftersale vs NotMet): an unsold ("NotMet" -- reserve not
    reached) lot has ``hammer_price=None`` even though the site still
    shows a non-zero ``data-winningbid`` for it (the highest bid placed,
    not a real sale price), so it must not be mistaken for an observed
    price here.
    """
    n = 0
    for f in _json_files("WhiskyAuction"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        if not a.get("id"):
            # Senior-review finding: without this guard, a malformed
            # file (empty/missing "auction" block) would silently become
            # the literal auction_id "None", colliding with -- and
            # corrupting -- any OTHER malformed file's lots under the
            # same phantom auction (the exact class of bug the koppe
            # loader's lot_no-collision comment documents for a
            # different field).
            continue
        aid = str(a["id"])
        a_id = b.add_auction("whiskyauction", aid, a.get("name"),
                             parse_date(a.get("date")), "GBP", "HAMMER")
        for lot in d.get("lots", []):
            bottle_size_cl = lot.get("bottle_size_cl")
            # No dedicated ABV column exists in the schema (no other
            # house reports it) -- folded into the free-text description
            # instead of adding one for this single fetcher.
            abv = lot.get("abv")
            description = lot.get("description")
            if abv is not None:
                abv_text = f"{abv}% ABV"
                description = (f"{description}, {abv_text}"
                               if description else abv_text)
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"),
                "wine": lot.get("wine"),
                "producer": lot.get("producer"),
                "description": description,
                "vintage": to_int(lot.get("vintage")),
                "quantity": lot.get("quantity"),
                "bottle_size_dl": bottle_size_cl / 10
                if bottle_size_cl else None,
                "hammer_price": to_float(lot.get("hammer_price")),
                "price_basis": "HAMMER", "currency": "GBP",
                "sold": 1 if lot.get("sold") else 0,
                "lot_date": lot.get("lot_date"),
            })
        n += 1
        if limit and n >= limit:
            break


def _load_drouot_template_json(b, provider, archive_dir, limit):
    """Independent French houses on Drouot's own white-label CMS
    template (see ingest/fetchers/drouot_template.py) -- EUR, hammer
    price only.

    Unlike every other HAMMER-basis house, the buyer's premium is
    applied directly HERE, per auction, from the rate the fetcher
    itself read off that sale's own catalogue page ("Frais de vente :
    NN% TTC") -- not a guessed static PREMIUM_POLICY entry (there is
    deliberately none for these 4 providers: the rate is quoted per
    SALE on this template, not fixed site-wide, confirmed different
    across the 4 houses' own sampled sales -- 23-28%). A sale whose
    rate text this fetcher's regex didn't find leaves ``buyer_premium``
    NULL, falling through to the same ``NO_PREMIUM_POLICY`` outcome
    ``_fill_price_per_bottle`` already gives winebarrel's provider-wide
    gap -- just decided per sale here instead of per house.
    """
    n = 0
    for f in _json_files(archive_dir):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        if not a.get("id"):
            # Same guard as load_whiskyauction: without it a malformed
            # file would become the phantom auction_id "None", silently
            # merging its lots with any OTHER malformed file's.
            continue
        aid = str(a["id"])
        a_id = b.add_auction(provider, aid, a.get("name"),
                             parse_date(a.get("date")), "EUR", "HAMMER")
        rate = a.get("premium_rate")
        for lot in d.get("lots", []):
            hammer = to_float(lot.get("hammer_price"))
            buyer_premium = realised_price = total_price = None
            price_source = None
            if hammer is not None and rate is not None:
                buyer_premium = round(hammer * rate, 2)
                realised_price = round(hammer * (1 + rate), 2)
                total_price = realised_price
                price_source = "DERIVED"
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"),
                "wine": lot.get("wine"),
                "vintage": to_int(lot.get("vintage")),
                "quantity": lot.get("quantity"),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": hammer,
                "buyer_premium": buyer_premium,
                "realised_price": realised_price,
                "total_price": total_price,
                "price_source": price_source,
                "price_basis": "HAMMER", "currency": "EUR",
                "sold": 1 if lot.get("sold") else 0,
            })
        n += 1
        if limit and n >= limit:
            break


def load_craitmuller(b, limit):
    _load_drouot_template_json(b, "crait-muller", "CraitMuller", limit)


def load_vasari_auction(b, limit):
    _load_drouot_template_json(b, "vasari-auction", "VasariAuction", limit)


def load_maisons_laffitte(b, limit):
    _load_drouot_template_json(b, "maisons-laffitte", "MaisonsLaffitte",
                               limit)


def load_art_richelieu(b, limit):
    _load_drouot_template_json(b, "art-richelieu", "ArtRichelieu", limit)


def load_aguttes(b, limit):
    """Aguttes' "Grands Vins & Spiritueux" department (see
    ingest/fetchers/aguttes.py) -- EUR. Two sale shapes, each carrying its
    own ``auction.price_basis``:

    - "HAMMER" (the current, native Artisio-backed sales): unlike the 4
      Drouot-template houses above, whose quoted "NN% TTC" premium rate
      already includes VAT, Aguttes' own buyer's-premium rate is quoted
      HT (excl. VAT) with VAT charged separately ON TOP of it to reach
      the TTC total -- confirmed real, quoted verbatim from Aguttes' own
      English AND French terms_and_conditions text (e.g. "21% excl.
      taxes + VAT at the current rate, i.e. 25.2% incl. taxes"). The
      fetcher already resolved each lot's own ``premium_rate`` against
      Aguttes' tiered schedule (it can step down above a threshold), so
      only the composition (premium, then VAT on the premium) happens
      here.
    - "HAMMER_PLUS_BUYERS_PREMIUM" (older sales still routed through a
      legacy Drouot-gateway mirror, confirmed real on at least 1 sale):
      the fetcher's own ``realised_price`` is already TTC -- same
      gross-only shape as load_pandolfini, no hammer/premium/VAT to
      derive.
    """
    n = 0
    for f in _json_files("Aguttes"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        if not a.get("id"):
            # Same guard as load_whiskyauction/_load_drouot_template_json:
            # without it a malformed file becomes the phantom auction_id
            # "None", silently merging its lots with any other malformed
            # file's.
            continue
        aid = str(a["id"])
        cur = a.get("currency") or "EUR"
        price_basis = a.get("price_basis") or "HAMMER"
        a_id = b.add_auction("aguttes", aid, a.get("name"),
                             parse_date(a.get("date")), cur, price_basis)
        if price_basis == "HAMMER_PLUS_BUYERS_PREMIUM":
            for lot in d.get("lots", []):
                b.add_lot(a_id, {
                    "lot_no": lot.get("lot_no"), "wine": lot.get("wine"),
                    "vintage": to_int(lot.get("vintage")),
                    "quantity": lot.get("quantity"),
                    "mixed_lot": 1 if lot.get("mixed_lot") else None,
                    "estimate_low": to_float(lot.get("estimate_low")),
                    "estimate_high": to_float(lot.get("estimate_high")),
                    "realised_price": to_float(lot.get("realised_price")),
                    "price_basis": "HAMMER_PLUS_BUYERS_PREMIUM",
                    "currency": cur, "sold": 1 if lot.get("sold") else 0,
                })
            n += 1
            if limit and n >= limit:
                break
            continue

        vat_rate = a.get("vat_rate")
        for lot in d.get("lots", []):
            hammer = to_float(lot.get("hammer_price"))
            rate = lot.get("premium_rate")
            buyer_premium = tax_amount = realised_price = total_price = None
            price_source = None
            # Review fix: only tax_amount/total_price (the TTC figure)
            # actually need vat_rate -- buyer_premium/realised_price
            # (the VAT-EXCLUSIVE, premium-INCLUSIVE price
            # _fill_price_per_bottle actually reads) only need
            # hammer/rate. Gating realised_price behind vat_rate too
            # silently dropped price_per_bottle_eur for every lot with a
            # known premium but no parsed VAT text (see
            # ingest/fetchers/aguttes.py on why VAT is never baked into
            # the quoted premium rate here).
            if hammer is not None and rate is not None:
                buyer_premium = round(hammer * rate, 2)
                realised_price = round(hammer + buyer_premium, 2)
                price_source = "DERIVED"
                if vat_rate is not None:
                    tax_amount = round(buyer_premium * vat_rate, 2)
                    total_price = round(realised_price + tax_amount, 2)
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"), "wine": lot.get("wine"),
                "vintage": to_int(lot.get("vintage")),
                "quantity": lot.get("quantity"),
                "mixed_lot": 1 if lot.get("mixed_lot") else None,
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": hammer,
                "buyer_premium": buyer_premium,
                "tax_amount": tax_amount,
                "realised_price": realised_price,
                "total_price": total_price,
                "price_source": price_source,
                "price_basis": "HAMMER", "currency": cur,
                "sold": 1 if lot.get("sold") else 0,
            })
        n += 1
        if limit and n >= limit:
            break


def load_astebolaffi(b, limit):
    """Aste Bolaffi's "Vini Rari e Pregiati" department (see
    ingest/fetchers/astebolaffi.py) -- EUR, hammer price only.

    The fetcher already resolved, PER LOT, which of the two per-lot fee
    regimes applied (margin scheme -- a progressive, VAT-inclusive
    commission, confirmed per the house's own terms page -- or ordinary
    VAT -- a flat commission plus VAT on both the hammer price and the
    commission, read straight off that lot's own on-page disclosure) and
    already computed the resulting ``buyer_premium``/``vat_on_hammer``/
    ``vat_on_premium`` amounts, so this loader only sums them -- no
    regime logic here.
    """
    n = 0
    for f in _json_files("AsteBolaffi"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        if not a.get("id"):
            # Same guard as load_whiskyauction/_load_drouot_template_json:
            # without it a malformed file becomes the phantom auction_id
            # "None", silently merging its lots with any other malformed
            # file's.
            continue
        aid = str(a["id"])
        # Fetcher now strips " | Aste Bolaffi" from freshly-fetched
        # names (2026-12-08) -- stripped here too so an old archive
        # file (fetched before that fix) and a new one don't disagree
        # on the same auction's own name.
        name = re.sub(r"\s*\|\s*Aste Bolaffi\s*$", "", a.get("name") or "")
        a_id = b.add_auction("astebolaffi", aid, name or None,
                             parse_date(a.get("date")), "EUR", "HAMMER")
        for lot in d.get("lots", []):
            hammer = to_float(lot.get("hammer_price"))
            buyer_premium = to_float(lot.get("buyer_premium"))
            vat_on_hammer = to_float(lot.get("vat_on_hammer"))
            vat_on_premium = to_float(lot.get("vat_on_premium"))
            realised_price = total_price = None
            price_source = None
            if hammer is not None and buyer_premium is not None:
                realised_price = round(hammer + buyer_premium, 2)
                total_price = round(
                    realised_price + (vat_on_hammer or 0)
                    + (vat_on_premium or 0), 2)
                price_source = "DERIVED"
            b.add_lot(a_id, {
                "lot_no": lot.get("lot_no"), "wine": lot.get("wine"),
                "vintage": to_int(lot.get("vintage")),
                "quantity": lot.get("quantity"),
                "estimate_low": to_float(lot.get("estimate_low")),
                "hammer_price": hammer,
                "buyer_premium": buyer_premium,
                "tax_amount": ((vat_on_hammer or 0) + (vat_on_premium or 0))
                if (vat_on_hammer is not None or vat_on_premium is not None)
                else None,
                "realised_price": realised_price,
                "total_price": total_price,
                "price_source": price_source,
                "price_basis": "HAMMER", "currency": "EUR",
                "sold": 1 if lot.get("sold") else 0,
            })
        n += 1
        if limit and n >= limit:
            break


def _load_weinauktion_json(b, provider, limit, aid_prefix=""):
    """Load the weinauktion-platform API JSON (steinfels / weinboerse).

    Only matches ``run_ingest.py``-fetched files (``{auction, lots}``,
    both always present per ``orchestrate._is_valid``) -- NOT this house's
    own raw paginated export (``@related``/``items``), which has neither
    key: ``d.get("auction", {})`` would silently be ``{}``, creating one
    phantom "None"-id auction per file instead of 0 (confirmed: this is
    exactly how the original, broken weinboerse loader produced its
    "1 auction / 0 lots" symptom).

    ``aid_prefix`` disambiguates the platform's own numeric auction id
    from an unrelated id namespace already used for this provider --
    steinfels' 2002-03 XLSX batch is numbered by sequential *file*
    number (e.g. "321"), not a platform auction id, and the platform's
    own ids run low enough (251 for a 2023 sale) to collide with it by
    pure coincidence (confirmed real case: DB auction id 6 ended up with
    both "Château Angélus" from the XLSX and an unrelated "Château de
    Bel-Air" lot from the API under the same auction_id "321", both
    claiming lot_no "1"). weinboerse has no such second namespace, so it
    passes none.

    ``quantity``/``bottle_size_dl`` come from ``_weinauktion_parse_qty_size``
    on the lot's own ``description`` -- the live fetcher's ``_map_lot``
    (ingest/fetchers/weinauktion.py) deliberately keeps this field raw
    rather than flattening it away, exactly so this richer parse could be
    added later (see its own comment). Confirmed real archive pattern
    (steinfels' historical dump, same platform/field shape): 99.4% of
    non-empty ``description`` values resolve to a quantity+format or a
    MIXED sentinel this way.

    Known residual risk (senior review, not fixed -- needs real-archive
    verification before touching it, not a guess): for steinfels, this
    function's ``a.get("id")`` is the live fetcher's own ``cat_id``
    (catalog id -- see ``ingest/fetchers/weinauktion.py``'s ``discover``:
    ``ref.auction_id = str(cat_id)``), while
    ``_load_steinfels_resultfile_json`` resolves ids all the way to the
    platform's true parent ``auctionId``. Both get the same "api-"
    prefix, so a catalog id could in principle still collide with an
    unrelated sale's true auction id. Checked against the live production
    DB after this session's rebuild: every "api-*" steinfels auction_id
    currently has exactly one coherent title and no duplicate lot_no --
    zero actual collisions today -- but that is not a guarantee against a
    future one.
    """
    n = 0
    for f in _json_files(provider):
        d = load_json(f)
        if not d.get("auction") or not d.get("lots"):
            continue
        b.set_source(f)
        a = d.get("auction", {})
        aid = aid_prefix + str(a.get("id"))
        a_id = b.add_auction(provider, aid, a.get("name"),
                             parse_date(a.get("date")),
                             a.get("currency") or "CHF", "HAMMER")
        for lot in d.get("lots", []):
            sold = bool(lot.get("sold"))
            parsed_qty = _weinauktion_parse_qty_size(
                lot.get("description"), lot.get("wine"))
            quantity = bottle_size_dl = mixed_lot = size_assumed = None
            if parsed_qty == "MIXED":
                mixed_lot = 1
            elif parsed_qty is not None:
                quantity, bottle_size_dl, assumed = parsed_qty
                size_assumed = 1 if assumed else None
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("wine"),
                "vintage": to_int(lot.get("vintage")),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
                "hammer_price": to_float(lot.get("hammer_price")),
                "price_basis": "HAMMER" if sold else "UNKNOWN",
                "currency": lot.get("currency") or "CHF",
                "sold": 1 if sold else 0,
                "quantity": quantity,
                "bottle_size_dl": bottle_size_dl,
                "mixed_lot": mixed_lot,
                "description": lot.get("description"),
                "size_assumed": size_assumed,
            })
        n += 1
        if limit and n >= limit:
            break
    return n


# Quantity line: "<N> [<frac> ]<unit word>[ <N.N>L]". The fraction (e.g.
# "12 3/8 Flaschen") is a bottle-SIZE modifier (3/8 of a liter = a 0.375L
# half-bottle), not a quantity modifier; the trailing "<N>L"/"<N.N>L" (e.g.
# "1 Impérial 6L", "1 Jeroboam 5L") is an explicit size that overrides the
# named-format default below -- large-format names are not fixed volumes
# across houses/regions (a Bordeaux vs. Champagne Jeroboam differ), so the
# explicit liters, when given, is authoritative over the name alone.
_WB_QTY_LINE = re.compile(
    r"^(\d+)\s+(?:(\d+)/(\d+)\s+)?([A-Za-zÀ-ÿ.]+)"
    r"(?:\s+(\d+(?:[.,]\d+)?)\s*L?)?$", re.IGNORECASE)
_WB_NAMED_DL = {
    "flasche": 7.5, "flaschen": 7.5, "fl": 7.5, "halbliter": 5.0,
    "magnum": 15.0, "mg": 15.0, "doppelmagnum": 30.0, "dmg": 30.0,
    "jeroboam": 45.0, "imperiale": 60.0, "impériale": 60.0,
    "imperial": 60.0, "impérial": 60.0, "bal": 120.0, "balthazar": 120.0,
    "div": None,
}
_WB_JAHRGANG = re.compile(r"^Jahrgang:\s*(.+)$", re.IGNORECASE)
_WB_YEAR = re.compile(r"^\d{4}$")
# Case-sensitive on purpose: the source always writes these markers
# uppercase, and case-insensitive matching turns "Pays d'Oc" (Languedoc)
# into a false OHK hit ("Oc" at the end, both \b boundaries hold).
_WB_OHK = re.compile(
    r"(?:,|\s+in)?\s*(?:\d+er\s+)?\b(?:OHK|OC|OWC|CBO)\b\.?"
    r"(?:\s*\([^)]*\))?\s*$")
_WB_OHK_PREFIX = re.compile(
    r"^(?:\d+er\s+)?\b(?:OHK|OC|OWC|CBO)\b\.?\s*,?\s*(.*)$")
_WB_MULTI_WINE = re.compile(r"(\d+)x\s+([^,]+?)(?=,|$)")
_WB_SCORE = re.compile(r"^RP\s*[\d.+\-]+$", re.IGNORECASE)
_WB_CM = re.compile(r"^\d+(?:[.,]\d+)?\s*cm$", re.IGNORECASE)
# Condition/fill-level shorthand that mimics the "<N>x <wine>" mixed-wine
# pattern (e.g. "4x befleckt, 1x defekt" = "4 bottles stained, 1 defective
# label", not two different wines) -- excluded from the mixed-lot count so
# a condition-heavy single-wine lot isn't mistaken for a multi-wine one.
_WB_CONDITION_WORDS = {
    "befleckt", "defekt", "geschürft", "angegraut", "kellergrau",
    "zerknittert", "oxidiert", "verfärbt", "beschädigt", "hs", "ts", "vts",
    "ms", "in", "hf", "etikett", "etiketten", "kapsel", "kapseln",
}


_WB_LEADING_SIZE = re.compile(r"^\d+(?:[.,]\d+)?\s*L\s+", re.IGNORECASE)


def _wb_is_real_subwine(group):
    # A sub-item is sometimes "<N>x <size>L <Wine>, ..." (e.g. "1x 0.75L
    # Pinot Noir Monolith, Obrecht") -- strip the size before judging
    # whether what follows looks like a real wine name.
    g = _WB_LEADING_SIZE.sub("", group.strip())
    if not g or not g[0].isupper():
        return False
    first_word = re.split(r"[\s/]", g, maxsplit=1)[0].lower().rstrip(".,")
    return first_word not in _WB_CONDITION_WORDS
# "Mixed Lots / MIXED LOT", "WinePROOF / WinePROOF", any "CHOIX DE
# <region>" (a themed assortment, e.g. "CHOIX DE BORDEAUX") and its German
# equivalent "AUSWAHL <region>" (e.g. "AUSWAHL GRAUBÜNDEN") are not real
# producers -- the house's own catalog category or a third-party
# authentication-service label, repeated as a placeholder where no single
# producer applies (a genuine multi-wine assortment, or the real producer
# is embedded in the wine text itself, e.g. "DRC, Echézeaux Grand Cru, mit
# GA Safety Tag...").
_WB_PLACEHOLDER_PRODUCER = re.compile(
    r"^(MIXED LOT|WINEPROOF|CHOIX DE .+|AUSWAHL\b.*)$", re.IGNORECASE)


def _wb_strip_html(s):
    return re.sub(r"<[^>]+>", " ", s).strip()


def _wb_parse_qty_line(seg):
    """'<N> [<frac> ]<unit>[ <N>L]' -> (quantity, bottle_size_dl) or None."""
    m = _WB_QTY_LINE.match(seg)
    if not m:
        return None
    qty_s, frac_num, frac_den, unit, liters = m.groups()
    quantity = int(qty_s)
    if frac_num:
        dl = (int(frac_num) / int(frac_den)) * 10
    elif liters:
        dl = float(liters.replace(",", ".")) * 10
    else:
        dl = _WB_NAMED_DL.get(unit.lower().rstrip("."))
    return quantity, dl


def _wb_parse_description(desc, key, errors):
    """Parse a Weinbörse lot description into structured fields.

    Two source formats share this field, distinguished by their line
    separator (confirmed empirically: mutually exclusive except one lot
    whose internal sub-item lines borrow the other style -- harmless, both
    separators are normalized away before splitting):

    - Most lots (``<br />``): an optional '<category> / <PRODUCER>' header
      line, the wine name (optional trailing ', OHK' / ', 6er OC' marker,
      or -- for a compound "Mixed Lots" assortment -- several such lines
      joined), an optional 'Jahrgang: <year>' line (absent, or a
      mixed-vintage list like "1x 2011, 6x 2012..." for a same-wine
      multi-vintage lot), a '<N> <unit>' quantity line, then a
      'Schätzpreis: ...' line duplicating the structured
      basePrice/upperBasePrice fields.
    - A Champagne-catalog export (bare ``<br>``, no '<category> /' line at
      all): producer alone as the first line, wine name, a *bare* 4-digit
      vintage (no 'Jahrgang:' prefix), the quantity line, then an optional
      trailing critic-score ('RP97') or condition note ('1.5cm', '1er OHK
      (befleckt und angegraut)').
    """
    is_bare_style = "<br />" not in (desc or "")
    segs = [_wb_strip_html(s) for s in re.split(r"<br\s*/?>", desc or "")]
    segs = [s for s in segs if s]

    producer = None
    region = None
    color = None
    if segs and " / " in segs[0]:
        # rsplit, not split: a US lot's header is "USA / Kalifornien /
        # HEITZ" (country / region / producer) -- the producer is always
        # the text after the LAST slash, not the first.
        region, producer = segs[0].rsplit(" / ", 1)
        region = region.strip() or None
        producer = producer.strip() or None
        if region:
            m_color = re.match(r"^(.*?)\s+(rot|weiss|weiß)$", region,
                                re.IGNORECASE)
            if m_color:
                region = m_color.group(1).strip() or None
                color = "Rot" if m_color.group(2).lower() == "rot" else "Weiß"
        segs = segs[1:]
    elif is_bare_style and segs:
        producer = segs[0] or None
        segs = segs[1:]

    mixed_lot = 0
    if producer and _WB_PLACEHOLDER_PRODUCER.match(producer.strip()):
        if producer.strip().upper() == "MIXED LOT":
            mixed_lot = 1
        producer = None

    vintage = None
    quantity = None
    bottle_size_dl = None
    is_ohk = False
    wine_parts = []
    for seg in segs:
        if seg.lower().startswith("schätzpreis"):
            continue
        if _WB_SCORE.match(seg) or _WB_CM.match(seg):
            continue
        if seg.lower().startswith("winebutler"):
            # A tasting-note blurb ("Winebutler: Der 2009er Château...")
            # appended after the structured fields on some bare-style
            # lots -- marketing prose, never wine-identifying data, and
            # always last, so stop collecting entirely once it starts.
            break
        m = _WB_JAHRGANG.match(seg)
        if m:
            vtext = m.group(1).strip()
            if _WB_YEAR.match(vtext):
                vintage = int(vtext)
            # else: mixed-vintage list for one wine -- not worth a
            # per-vintage split, leave vintage unset rather than guess.
            continue
        if vintage is None and _WB_YEAR.match(seg):
            vintage = int(seg)
            continue
        m = _wb_parse_qty_line(seg)
        if m:
            quantity, bottle_size_dl = m
            continue
        # OHK/OC as a condition-note PREFIX ("OHK ohne Deckel, Etikett
        # ..."), as opposed to the more common wine-name SUFFIX ("Volnay
        # 1er Champans, OC") handled below once the full name is joined.
        m = _WB_OHK_PREFIX.match(seg)
        if m:
            is_ohk = True
            rest = m.group(1).strip()
            if rest:
                wine_parts.append(rest)
            continue
        wine_parts.append(seg)

    wine_name = " ".join(wine_parts).strip()
    if not wine_name:
        # First-growth-style Bordeaux lots: the château name alone is the
        # wine, no separate wine-name line is given at all (confirmed on
        # the source: "Bordeaux rot / CHATEAU ANGELUS<br /><br />Jahrgang:
        # ...") -- fall back to the producer rather than drop a real,
        # priced lot over a formatting quirk.
        if producer:
            wine_name = producer
        else:
            errors.append(f"NO_WINE_NAME{key}: {desc!r}")
            return None

    m = _WB_OHK.search(wine_name)
    if m:
        is_ohk = True
        wine_name = wine_name[:m.start()].strip()

    if not mixed_lot:
        multi = _WB_MULTI_WINE.findall(wine_name)
        real = [g for _, g in multi if _wb_is_real_subwine(g)]
        if len(real) >= 2:
            mixed_lot = 1

    if quantity is None:
        errors.append(f"NO_QUANTITY{key}: {desc!r}")

    return {
        "wine": wine_name, "producer": producer, "vintage": vintage,
        "quantity": quantity, "bottle_size_dl": bottle_size_dl,
        "is_ohk": is_ohk, "mixed_lot": mixed_lot,
        "region": region, "color": color,
    }


def load_weinboerse(b, limit):
    """Weinbörse Zürich: paginated JSON export (20 items/page, 2020-2026).

    Not the old weinauktion-platform API shape ``_load_weinauktion_json``
    expects -- each page is ``{"@related": {auctions, catalogs, parts,
    ...}, "items": [...]}``, with an item linked to its auction via
    auctionCatalogPartId -> parts[].auctionCatalogId -> catalogs[].auctionId
    -> auctions[]. A page embeds only the slice of that graph its own items
    need, not a global directory, so this does two passes: collect the
    graph from every file first, then resolve+load items.

    Items repeat verbatim across re-scraped pages -- same
    (auctionCatalogPartId, id) key, byte-identical content every time
    (confirmed empirically: unique full-record hashes == unique keys) --
    so a seen-set dedup is required or lots would be inserted many times
    over (one key observed 71 times).
    """
    files = _json_files("Weinboerse", "**/Resultfile*.json")

    auctions, catalogs, parts = {}, {}, {}
    for f in files:
        rel = load_json(f).get("@related", {})
        for a in rel.get("auctions", []):
            auctions[a["id"]] = a
        for c in rel.get("catalogs", []):
            catalogs[c["id"]] = c
        for p in rel.get("parts", []):
            parts[p["id"]] = p
    part_to_auction = {
        pid: catalogs[p["auctionCatalogId"]]["auctionId"]
        for pid, p in parts.items() if p.get("auctionCatalogId") in catalogs
    }

    # Auctions the CI fetcher has already written as a file of its own
    # (lowercase "weinboerse/<catalog_id>.json", the ``{auction, lots}``
    # shape -- see ``_load_weinauktion_json`` below). The fetcher's catalog
    # ids do not cleanly partition from this dump's (168->167, 202->200,
    # 235->233, 236->234 collapse to the SAME auction), so without this,
    # the first CI run would double-load every auction it refetches on top
    # of the frozen historical dump. Mirrors ``_wermuth_xlsx_dates``: the
    # fresher source (here, the live fetch) wins, the frozen dump fills in
    # whatever it hasn't covered yet.
    fetched_auction_ids = set()
    for f in _json_files("weinboerse"):
        if os.path.basename(f).lower().startswith("resultfile"):
            continue
        cat_id = os.path.splitext(os.path.basename(f))[0]
        cat = catalogs.get(int(cat_id)) if cat_id.isdigit() else None
        if cat:
            fetched_auction_ids.add(cat["auctionId"])

    errors = []
    seen = set()
    auction_db_id = {}
    n = 0
    for f in files:
        d = load_json(f)
        b.set_source(f)
        for it in d.get("items", []):
            key = (it.get("auctionCatalogPartId"), it.get("id"))
            if key in seen:
                continue
            seen.add(key)
            if part_to_auction.get(key[0]) in fetched_auction_ids:
                continue

            aid = part_to_auction.get(key[0])
            a = auctions.get(aid)
            if a is None:
                errors.append(f"NO_AUCTION{key}")
                continue
            if aid not in auction_db_id:
                auction_db_id[aid] = b.add_auction(
                    "weinboerse", str(aid), a.get("title"),
                    parse_date(a.get("startDate")),
                    a.get("currency") or "CHF", "HAMMER")
            a_id = auction_db_id[aid]

            parsed = _wb_parse_description(it.get("description"), key, errors)
            if parsed is None:
                continue

            sold = 1 if it.get("state") == "sold" else 0
            b.add_lot(a_id, {
                "lot_no": str(it.get("number")),
                "source_lot_key": f"{key[0]}:{key[1]}",
                "wine": parsed["wine"], "producer": parsed["producer"],
                "vintage": parsed["vintage"], "quantity": parsed["quantity"],
                "bottle_size_dl": parsed["bottle_size_dl"],
                "region": parsed["region"], "color": parsed["color"],
                "is_ohk": 1 if parsed["is_ohk"] else 0,
                "mixed_lot": parsed["mixed_lot"] or None,
                "estimate_low": to_float(it.get("basePrice")),
                "estimate_high": to_float(it.get("upperBasePrice")),
                "hammer_price": to_float(it.get("hammerPrice")) if sold else None,
                "price_basis": "HAMMER" if sold else "UNKNOWN",
                "currency": a.get("currency") or "CHF",
                "sold": sold,
                "description": it.get("description"),
            })
        n += 1
        if limit and n >= limit:
            break

    if errors:
        print(f"WARN load_weinboerse: {len(errors)} issues"
              f" (first 5: {errors[:5]})")

    # The historical bulk dump above (this house's own paginated export,
    # "Weinboerse/**/Resultfile*.json") is a one-time, now-frozen snapshot.
    # Going forward, the CI ``WeinauktionFetcher`` (same live API, see
    # ingest/fetchers/weinauktion.py) writes NEW auctions to the lowercase
    # "weinboerse/<auction_id>.json" directory in the simpler {auction,
    # lots} shape -- a genuinely different, non-overlapping directory on a
    # case-sensitive filesystem (CI), even though the two names collide
    # into one folder locally on case-insensitive macOS. Without this
    # call, every month's newly-fetched auction would silently never load.
    remaining = None if limit is None else max(0, limit - n)
    # `_load_weinauktion_json`'s own `if limit and n >= limit` treats 0 as
    # falsy (unlimited), so a used-up budget must skip the call outright
    # rather than pass 0 through.
    if remaining is None or remaining > 0:
        _load_weinauktion_json(b, "weinboerse", remaining)


_WB_LEGACY_HEADER_RE = re.compile(r"Lot\s+(CHF|Fr\.)\s+Anz\.")
# Confirmed real unit abbreviations across the whole 2010-2019 corpus
# (counted directly, not guessed): "Fl."=bottle, "MG"=Magnum,
# "DM"=Doppelmagnum, "Div."/"Div"/"Divers"=mixed assortment (no single
# size), "IMP"/"IM"=Imperiale, "JER"=Jeroboam (Bordeaux/Champagne
# ambiguous, same split as ``_WA_AMBIGUOUS_FORMAT_KEYS``), "ME"=Melchior,
# "BAL"/"BA"=Balthazar. Order matters (longest/most-specific first) so
# e.g. "IMP" isn't swallowed by a premature "IM" match.
_WB_LEGACY_UNIT_ALT = r"(?:Divers|Div\.?|IMP|IM|BAL|BA|JER|ME|MG|DM|Fl\.)"
# CHF thousands separator is sometimes a space, not an apostrophe (e.g.
# "1 140") -- confirmed real, not a parsing artifact: unlike apostrophe
# grouping this reads identically to "a price token, then the Anz.
# column's own number" unless the continuation is required to be exactly
# 3 digits long (a real Anz. is essentially never 3 digits).
_WB_LEGACY_CHF_RE = r"\d{1,3}(?:[\s'’]\d{3})*"
_WB_LEGACY_FULL_ROW_RE = re.compile(
    rf"^\s*(?P<lot>\d{{1,5}})\s+(?P<chf>{_WB_LEGACY_CHF_RE})\s+"
    rf"(?P<anz>\d+(?:\s*\d+/\d+)?)\s*(?P<unit>{_WB_LEGACY_UNIT_ALT})?\s*"
    rf"(?P<jahr>\d{{4}})?\s*(?P<desc>.*)$")
_WB_LEGACY_LOT_PRICE_ONLY_RE = re.compile(
    rf"^\s*(?P<lot>\d{{1,5}})\s+(?P<chf>{_WB_LEGACY_CHF_RE})\s*$")
# A rarer column collision (confirmed real on ~0.5% of lots, not fixable
# with confidence): the CHF and Anz. digit runs render with NO space
# between them at all (e.g. "3006 MG" = CHF 300, 6x MG -- or could just
# as easily be CHF 30, 06x -- genuinely ambiguous which digit belongs to
# which column). Lot number, unit, vintage and description are still
# unambiguous, so this recovers those and leaves price/quantity unset
# rather than guessing a specific split (same principle as the Steinfels
# source-truncation finding: no confident data beats fabricated data).
_WB_LEGACY_AMBIGUOUS_CONCAT_RE = re.compile(
    rf"^\s*(?P<lot>\d{{1,5}})\s+(?P<concat>[\d'’]+)\s+(?P<unit>{_WB_LEGACY_UNIT_ALT})\s*"
    rf"(?P<jahr>\d{{4}})?\s*(?P<desc>.*)$")
# Same column collision, but the Anz. column is a bare fraction (e.g.
# "3/8", fractional-bottle size) instead of a lettered unit.
_WB_LEGACY_AMBIGUOUS_CONCAT_FRAC_RE = re.compile(
    r"^\s*(?P<lot>\d{1,5})\s+(?P<concat>[\d'’]+)\s+(?P<frac>\d+/\d+)\s*"
    r"(?P<jahr>\d{4})?\s*(?P<desc>.*)$")
_WB_LEGACY_CONT_FIELDS_RE = re.compile(
    rf"^\s*(?P<anz>\d+(?:\s*\d+/\d+)?)\s*(?P<unit>{_WB_LEGACY_UNIT_ALT})?\s*"
    rf"(?P<jahr>\d{{4}})?\s*(?P<desc>.*)$")

# (auction_id suffix, auction_date, path relative to the Weinboerse
# archive folder) -- the house's pre-2020 auction series (#78-101,
# 2010-2019), archived as results PDFs never read by any existing loader
# (``load_weinboerse`` only reads the 2020+ weinauktion-platform API
# dumps). Dates confirmed directly from a paired catalog/announcement
# PDF where one exists (78/80/82/84/101 had none archived -- confirmed
# instead from each file's own PDF creation-date metadata, rounded back
# to the preceding Saturday, the house's exclusive auction day; this
# heuristic was independently verified exact against 5 auctions that DID
# have a primary-source date: 86, 87, 91, 96, 98, 99). 93 is a real,
# checked source conflict: auction 90's own catalog (printed ~14 months
# ahead) planned 93 for "05.09.2015", but 93's own results file was
# created "Thu Dec 3 2015" -- a 3-month gap, wildly inconsistent with
# every other auction's confirmed 1-5 DAY creation lag (including 91's,
# created almost exactly a year earlier on "Wed Dec 3 2014" for its own
# confirmed Nov-29 auction) -- kept the metadata-implied 2015-11-28
# instead of the stale forward schedule, on the strength of that pattern,
# but this one date is less certain than the rest.
_WB_LEGACY_AUCTIONS = [
    ("78", "2010-09-04", "2010/78.pdf"),
    ("80", "2011-05-21", "2011/80.pdf"),
    ("82", "2011-11-12", "2011/82.pdf"),
    ("84", "2012-09-08", "2012/84.pdf"),
    ("86", "2013-04-27", "2013/86.pdf"),
    ("87", "2013-09-07", "2013/87.pdf"),
    ("89", "2014-04-12", "2014/89_Resultate.pdf"),
    ("91", "2014-11-29", "2014/wb-91.pdf"),
    ("93", "2015-11-28", "2015/WB 93_Resultate.pdf"),
    ("96", "2017-05-06", "2017/April/8081629_WB_96.pdf"),
    ("98", "2018-05-05", "2018/Mai/8905181-Resultat_WB_98.pdf"),
    ("99", "2018-11-10", "2018/November/9284075-Resultate_WB_99.pdf"),
    ("101", "2019-11-09", "2019/oktober/10062620-Resultate_WB_101.pdf"),
]
# dl per bottle for this house's own abbreviations (distinct from
# ``_WA_FORMAT_DL``'s full German/French words -- same houses' platform,
# but this pre-2020 PDF series abbreviates). "div"/"divers" (mixed
# assortment) deliberately has no entry -- handled via mixed_lot instead.
_WB_LEGACY_UNIT_DL = {
    "fl": BOTTLE_FORMATS["BOTTLE"], "mg": BOTTLE_FORMATS["MAGNUM"],
    "dm": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "imp": BOTTLE_FORMATS["IMPERIALE"], "im": BOTTLE_FORMATS["IMPERIALE"],
    "me": BOTTLE_FORMATS["MELCHIOR"],
    "bal": BOTTLE_FORMATS["BALTHAZAR"], "ba": BOTTLE_FORMATS["BALTHAZAR"],
}


def _wb_legacy_split_halves(path):
    """Split a two-column (side-by-side) results PDF's own text into two
    independent single-column line streams.

    Confirmed real, fixed here (same root cause as the Steinfels legacy
    parser's own page-break fix): ``pdftotext`` prepends the page-break
    form-feed directly onto the next page's first line with no newline,
    which would otherwise merge into whichever half that line's content
    happens to fall in.
    """
    out = subprocess.run(["pdftotext", "-layout", path, "-"],
                         capture_output=True, text=True, check=True).stdout
    out = out.replace("\x0c", "\n")
    left_lines, right_lines = [], []
    right_start = None
    for line in out.split("\n"):
        if _WB_LEGACY_HEADER_RE.search(line):
            lot1 = line.find("Lot")
            lot2 = line.find("Lot", lot1 + 3)
            right_start = lot2 if lot2 > 0 else None
            continue
        if right_start is None:
            continue
        left_lines.append(line[:right_start])
        right_lines.append(line[right_start:])
    return left_lines, right_lines


def _wb_legacy_parse_stream(lines):
    """Parse one half-column's line stream into lot dicts.

    A lot's own Anz./Jahrgang/Beschreibung sometimes wraps onto the next
    line entirely (not just the description text) when the Produkt field
    is long -- confirmed real, handled via ``pending_price_only``/
    ``_WB_LEGACY_CONT_FIELDS_RE`` rather than assumed to always fit on
    the lot's own line like the Steinfels legacy parser could.

    A producer/category section header (e.g. "DOMAINE DE L'ARLOT",
    "Burgund rot") always starts at column 0 (unindented); a wrapped
    continuation of the previous lot is always indented. Distinguishing
    them by case (all-caps) instead was tried first and is WRONG --
    confirmed real: "DOMAINE D'AUVENAY (Leroy)" and "ARTHUR BAROLET et
    Fils" are genuine producer headers with lower-case letters in them.
    """
    rows = []
    cur = None
    producer = None
    pending_price_only = False
    for line in lines:
        if not line.strip():
            continue
        m = _WB_LEGACY_FULL_ROW_RE.match(line)
        if m:
            if cur:
                rows.append(cur)
            cur = m.groupdict()
            cur["producer"] = producer
            pending_price_only = False
            continue
        m = _WB_LEGACY_LOT_PRICE_ONLY_RE.match(line)
        if m:
            if cur:
                rows.append(cur)
            cur = {"lot": m["lot"], "chf": m["chf"], "anz": None,
                   "unit": None, "jahr": None, "desc": "",
                   "producer": producer}
            pending_price_only = True
            continue
        m = _WB_LEGACY_AMBIGUOUS_CONCAT_RE.match(line)
        if m:
            if cur:
                rows.append(cur)
            cur = {"lot": m["lot"], "chf": None, "anz": None,
                   "unit": m["unit"], "jahr": m["jahr"], "desc": m["desc"],
                   "producer": producer}
            pending_price_only = False
            continue
        m = _WB_LEGACY_AMBIGUOUS_CONCAT_FRAC_RE.match(line)
        if m:
            if cur:
                rows.append(cur)
            cur = {"lot": m["lot"], "chf": None, "anz": None,
                   "unit": m["frac"], "jahr": m["jahr"], "desc": m["desc"],
                   "producer": producer}
            pending_price_only = False
            continue
        if pending_price_only:
            m = _WB_LEGACY_CONT_FIELDS_RE.match(line)
            if m:
                cur["anz"] = m["anz"]
                cur["unit"] = m["unit"]
                cur["jahr"] = m["jahr"]
                cur["desc"] = m["desc"]
                pending_price_only = False
                continue
        head = line.strip()
        if not head:
            continue
        if not line[:4].strip():
            if cur is not None:
                cur["desc"] = (cur["desc"] + " " + head).strip()
        else:
            producer = head
    if cur:
        rows.append(cur)
    return rows


def load_weinboerse_legacy(b, limit):
    """Backfill of the Weinbörse pre-2020 raw PDF archive (2010-2019) --
    see ``_WB_LEGACY_AUCTIONS`` for per-auction provenance/dates.

    ``auction_id`` uses a ``legacy-`` prefix, not the bare house auction
    number like the Steinfels legacy loader -- confirmed real and
    different here: the existing ``load_weinboerse``'s own auction_id is
    the weinauktion PLATFORM's internal numeric id, not this house's own
    "WB NN" numbering, and they collide by coincidence (this house's own
    "101" is "WB 101" from 2019-11-09; the platform's id "101" already in
    the DB is "WB 111" from 2024-11-09 -- a bare, unprefixed "101" here
    would have silently merged two completely unrelated real auctions
    under ``add_auction``'s INSERT OR IGNORE collision fallback).
    """
    base = os.path.join(ARCHIVE, "Weinboerse")
    n = 0
    for aid, date, rel in _WB_LEGACY_AUCTIONS:
        path = os.path.join(base, rel)
        if not os.path.exists(path):
            continue
        left, right = _wb_legacy_split_halves(path)
        rows = _wb_legacy_parse_stream(left) + _wb_legacy_parse_stream(right)
        if not rows:
            continue
        a_id = b.add_auction("weinboerse", f"legacy-{aid}",
                             f"Weinbörse WB {aid}", date, "CHF", "HAMMER")
        source_file = os.path.relpath(path, ARCHIVE)
        for row in rows:
            unit_key = (row["unit"] or "").lower().rstrip(".")
            # The Anz. regex itself allows a trailing bottle-size fraction
            # (e.g. "24 3/8" = 24 bottles of 3/8-litre size), the same
            # convention Steinfels' own Menge column uses -- confirmed
            # real (senior-review finding): this version previously only
            # looked at ``row["unit"]`` for a fraction, so a fraction
            # that landed in ``anz`` instead (the far more common case,
            # 707 of 17,493 lots) was silently dropped, understating
            # those lots' bottle size by 2x once the forecast pipeline's
            # own default-size fallback filled the gap.
            anz_m = re.match(r"^(\d+)(?:\s*(\d+)/(\d+))?$", row["anz"] or "")
            qty = int(anz_m.group(1)) if anz_m else None
            anz_frac_dl = ((int(anz_m.group(2)) / int(anz_m.group(3))) * 10
                           if anz_m and anz_m.group(2) else None)
            bottle_size_dl = mixed_lot = size_assumed = None
            if unit_key in ("div", "divers"):
                mixed_lot = 1
            elif unit_key == "jer":
                # Confirmed real (senior-review finding): unlike
                # christies'/steinfels' own Jeroboam lots, this house's
                # own description almost always states the literal size
                # right at the start (e.g. "4.5L, OHK" or "3x 4.5L, ...")
                # -- read that first instead of guessing from the
                # Bordeaux(5L)/Champagne(3L) convention, which was wrong
                # for every one of the 10 "4.5L" cases checked (50.0dl
                # guessed vs. the stated 45.0dl).
                size_m = re.match(r"^\s*(?:\d+x\s*)?(\d+(?:[.,]\d+)?)\s*L\b",
                                  row["desc"] or "")
                if size_m:
                    bottle_size_dl = float(size_m.group(1).replace(",", ".")) * 10
                else:
                    bottle_size_dl = (
                        _CHRISTIES_JEROBOAM_DL_CHAMPAGNE
                        if _CHAMPAGNE_RE.search(row["desc"] or "")
                        else _CHRISTIES_JEROBOAM_DL_BORDEAUX)
                    size_assumed = 1
            elif unit_key in _WB_LEGACY_UNIT_DL:
                bottle_size_dl = _WB_LEGACY_UNIT_DL[unit_key]
            elif row["unit"] and "/" in row["unit"]:
                fn, fd = row["unit"].split("/")
                bottle_size_dl = (int(fn) / int(fd)) * 10
            elif anz_frac_dl is not None:
                bottle_size_dl = anz_frac_dl
            # Confirmed real (same class of finding as the Steinfels
            # legacy loader): a lot spanning several different
            # wines/vintages is spelled out in the description itself,
            # e.g. "1982 - 2002 (1993: 2 Etiketten)" -- rare here (a
            # handful per auction, not flagged further; this house
            # doesn't consistently spell out a "mixed" keyword the way
            # Steinfels does, so detection would be unreliably noisy).
            price_val = None
            if row["chf"]:
                price_val = to_float(
                    row["chf"].replace("'", "").replace("’", "")
                    .replace(" ", ""))
            sold = 1 if price_val else 0
            b.add_lot(a_id, {
                "lot_no": row["lot"],
                "producer": row["producer"],
                "wine": row["desc"].strip() or None,
                "vintage": to_int(row["jahr"]) if row["jahr"] else None,
                "quantity": qty,
                "bottle_size_dl": bottle_size_dl,
                "mixed_lot": mixed_lot,
                "size_assumed": size_assumed,
                "hammer_price": price_val,
                "sold": sold,
                "price_basis": "HAMMER" if sold else None,
                "currency": "CHF",
                "source_file": source_file,
            })
            n += 1
        if limit and n >= limit:
            break


_DOBIASCHOFSKY_HIGHLIGHT_REF = re.compile(r"^(A\d+) \| ")


_DOBIASCHOFSKY_QTY_RE = re.compile(
    r"(\d+)\s*(?:[^\W\d_]|-)*(?:flaschen?|fl\.)", re.IGNORECASE)
_DOBIASCHOFSKY_COMMA_SIZE_RE = re.compile(r"(\d+),(\d+)(\s*(?:ml|cl|l)\b)",
                                          re.IGNORECASE)


def _dobiaschofsky_quantity(quantity_text):
    """Bottle count from dobiaschofsky's own condition text -- anchored
    to the digits immediately before "Flaschen"/"Fl.", NOT the first
    digit anywhere in the string: one auction's own format (A-128)
    prepends extra region/classification text before the count on the
    same line (e.g. "AC/MC Moulis en Medoc. 12 Fl. OHK."), and a
    Bordeaux classification prefix elsewhere ("2ème Cru Classé, ...")
    would contain its own unrelated leading digit. A bottle-size word
    may also compound directly onto "flasche(n)" with no space
    (confirmed live, A-141 lot 1598: "1 Magnumflasche.") or hyphenate
    on as two words (confirmed live, A-133 lot 1940, A-141 lot 1616:
    "1 Doppel-Magnumflasche.") -- the (?:[^\\W\\d_]|-)* between the
    digit and "flasche(n)" allows both (a letter/hyphen run) without
    ever matching a digit itself, so it can't be mistaken for part of
    the count the way a bare [\\w-]* (which includes digits) could."""
    if not quantity_text:
        return None
    m = _DOBIASCHOFSKY_QTY_RE.search(quantity_text)
    return int(m.group(1)) if m else None


def _dobiaschofsky_bottle_size_dl(quantity_text):
    """Bottle-format hint from dobiaschofsky's own condition text.
    parse_dl's own magnum/jeroboam/named-format keyword branches
    already work directly on this raw text; only its numeric regex
    needs help, since it requires a period decimal, not this site's
    own German-locale comma (e.g. "6 Flaschen à 0,5 l.", confirmed
    live on A-129 lot 2527) -- normalized before handing the WHOLE
    text to parse_dl, rather than gating on a narrow regex that would
    otherwise skip parse_dl's own keyword branches entirely (e.g. "1
    Magnum, OHK." has no "<N> l" substring at all)."""
    if not quantity_text:
        return None
    normalized = _DOBIASCHOFSKY_COMMA_SIZE_RE.sub(
        r"\1.\2\3", quantity_text)
    return parse_dl(normalized)


def load_dobiaschofsky(b, limit):
    """``auktion-wein.json`` (the old, still-running highlights fetcher --
    see ``ingest/fetchers/dobiaschofsky.py``) and ``auktion-A<n>.json``
    (the real per-auction capture pipeline, ``data/
    run_dobiaschofsky_capture.py``) can both cover the same real auction
    once the latter catches up to an auction the former already showcased
    -- each highlight lot's own description is prefixed with its auction
    ref (e.g. "A129 | ...", from the highlights fetcher's own
    ``_description()``) specifically so this can be told apart: a
    highlight lot is dropped, not the whole file, whenever its own
    "A<n>" already has a dedicated, more complete archive file -- a
    highlight for an auction NOT yet (or never) captured that way is
    still the only data this DB will ever have for it, and must stay.
    """
    files = list(_json_files("Dobiaschofsky", "**/auktion-*.json"))
    captured_auctions = {
        m.group(1) for f in files
        if (m := re.search(r"auktion-(A\d+)\.json$", f))}
    n = 0
    for f in files:
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        is_highlights = aid == "wein"
        a_id = b.add_auction(
            "dobiaschofsky", aid, a.get("name"), parse_date(a.get("date")),
            "CHF", "HAMMER")
        for lot in d.get("lots", []):
            description = lot.get("description")
            if is_highlights and description:
                ref_match = _DOBIASCHOFSKY_HIGHLIGHT_REF.match(description)
                if ref_match and ref_match.group(1) in captured_auctions:
                    continue
            quantity_text = lot.get("quantity_text")
            hammer_chf = lot.get("hammer_chf")
            sold = hammer_chf is not None
            # Review finding: both capture pipelines now intentionally
            # archive a catalog lot that never sold (hammer_chf=None,
            # see run_dobiaschofsky_capture.py's _finalize and
            # run_dobiaschofsky_historical_backfill.py) -- price_basis
            # must follow that, not stay hardcoded "HAMMER", or an
            # unsold lot reads as a completed sale with an unexplained
            # NULL price (every other loader in this file sets
            # "UNKNOWN"/no sold flag the same way for its own unsold
            # lots).
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_nr")),
                "wine": lot.get("name"),
                "vintage": to_int(lot.get("vintage")),
                "estimate_low": to_float(lot.get("estimate_chf")),
                "estimate_high": to_float(lot.get("estimate_chf")),
                "hammer_price": to_float(hammer_chf),
                "price_basis": "HAMMER" if sold else "UNKNOWN",
                "currency": "CHF",
                "sold": 1 if sold else 0,
                "description": description,
                "quantity": _dobiaschofsky_quantity(quantity_text),
                "bottle_size_dl": _dobiaschofsky_bottle_size_dl(
                    quantity_text),
                "condition_text": quantity_text,
            })
        n += 1
        if limit and n >= limit:
            break


def _dedupe_munich_lots(lots):
    """The raw archive has two scrape artifacts, both confirmed on real
    auctions: some lots are repeated byte-for-byte verbatim (143 rows
    across the archive, e.g. auction-111.json lot "81"), and others are
    scraped twice at different auction states -- once before the sale
    closed (price_text="", hammer_price=None) and once after (both
    populated), otherwise identical (19 cases, e.g. auction-89.json lot
    "101"). Keeping one row per (lot_no, name, count_fill, description),
    preferring the copy with a populated hammer_price, fixes both without
    touching genuinely different lots that happen to share a lot_no --
    e.g. auction-65.json's "9999" catch-all (four unrelated wines) or
    auction-124.json lot "153" (two different vintages in the name
    text) keep their own key and are left alone. ``vintage`` is included
    in the key too: the live fetcher (ingest/fetchers/munichwinecompany.py)
    carries it as its own field rather than baked into ``name``/
    ``description`` text, so two genuinely distinct lots that happen to
    share a lot_no/name/count_fill/description but differ in vintage
    must not collapse into one row."""
    best = {}
    order = []
    for lot in lots:
        key = (lot.get("lot_no"), lot.get("name"), lot.get("count_fill"),
               lot.get("description"), lot.get("vintage"))
        if key not in best:
            best[key] = lot
            order.append(key)
        elif (best[key].get("hammer_price") is None
              and lot.get("hammer_price") is not None):
            best[key] = lot
    return [best[k] for k in order]


def load_munich_wine_company(b, limit):
    n = 0
    for f in _json_files("MunichWineCompany"):
        d = load_json(f)
        b.set_source(f)
        a = d.get("auction", {})
        aid = str(a.get("id"))
        cur = a.get("currency") or "EUR"
        a_id = b.add_auction(
            "munich-wine-company", aid, a.get("title"),
            parse_date(a.get("date")), cur, "HAMMER",
            None, a.get("snapshot_timestamp"))
        for lot in _dedupe_munich_lots(d.get("lots", [])):
            hammer = to_float(lot.get("hammer_price"))
            b.add_lot(a_id, {
                "lot_no": str(lot.get("lot_no")),
                "wine": lot.get("name"), "producer": lot.get("brand") or None,
                "vintage": to_int(lot.get("vintage")),
                "region": lot.get("region"),
                "quantity": parse_qty_text(lot.get("count_fill")),
                "hammer_price": hammer,
                "price_basis": "HAMMER" if hammer is not None else "UNKNOWN",
                "currency": lot.get("currency") or cur,
                "description": lot.get("description"),
                "condition_text": lot.get("count_fill"),
                "estimate_low": to_float(lot.get("estimate_low")),
                "estimate_high": to_float(lot.get("estimate_high")),
            })
        n += 1
        if limit and n >= limit:
            break


_MWC_EUR_RANGE_RE = re.compile(r'EUR\s+([\d.,]+)\s*-\s*([\d.,]+)')
_MWC_ZUSCHLAG_RE = re.compile(r'Zuschlag bei EUR\s+([\d.,]+)')
_MWC_DATE_RE = re.compile(r'Auktionsbeginn am \w+,\s*(\d{1,2})\.(\d{1,2})\.(\d{4})')
_MWC_TITLE_RE = re.compile(r'<title>(.*?)</title>', re.S)


def _mwc_legacy_page_lots(path):
    """Parses one archived page of munich-wine-company's old static
    results listing (``live-wineauction-pN.html`` / ``ResultatfileN.html``
    -- same site/template, two different historical scrape-naming
    conventions) into a list of lot dicts. Each lot's own HTML block is
    terminated by the literal link text "» merken" ("remember/save"),
    which is the one reliable per-lot boundary this page offers --
    unlike Pandolfini/Sothebys, the lot number itself sits as the FIRST
    line of the content following the PRIOR lot's "» merken", not at a
    fixed, independently-detectable position, so blocks are found by
    splitting on that marker and taking each chunk's first (or, for the
    page's very first lot, which is preceded by unrelated sidebar/nav
    text instead of a "» merken", its LAST) bare 1-5 digit line as the
    lot number.

    A small number of pages end with a few "recommended" extra lots
    that the site itself gives the literal placeholder lot number
    "9999" instead of a real one (confirmed in the raw HTML, not a
    parsing artifact) -- these have no real, addressable lot number at
    all and are dropped by the caller.
    """
    with open(path, encoding="cp1252", errors="replace") as fh:
        page_html = fh.read()
    soup = BeautifulSoup(page_html, "html.parser")
    text = soup.get_text("\n")
    lines = [l.strip() for l in text.split("\n") if l.strip()]

    chunks = []
    cur = []
    for line in lines:
        if line == "» merken":
            chunks.append(cur)
            cur = []
        else:
            cur.append(line)

    lots = []
    for ci, chunk in enumerate(chunks):
        # A bare-digit line immediately followed by ANOTHER bare-digit
        # line is a pagination strip ("11" "12" "13" ... "19"), never
        # the real lot marker -- a real one is always followed by a
        # producer-name line. Matters only for the page's first chunk
        # (ci == 0), whose leading sidebar/nav text can contain such a
        # strip; later chunks start right after "» merken", where the
        # first bare-digit line is already reliably the lot number.
        marker_idxs = [
            i for i, l in enumerate(chunk)
            if re.match(r'^\d{1,5}$', l)
            and not (i + 1 < len(chunk) and re.match(r'^\d{1,5}$', chunk[i + 1]))
        ]
        if not marker_idxs:
            continue
        # ci == 0 still takes the LAST surviving candidate, so a stray
        # bare-digit line anywhere later in that same leading chunk
        # (not itself a pagination strip) could in principle outrank
        # the true marker -- checked by hand across all 8 target
        # auctions' first-page lots (none hit this), not hardened
        # further for this one-time, closed backfill.
        start = marker_idxs[-1] if ci == 0 else marker_idxs[0]
        lot_no = chunk[start]
        body = chunk[start + 1:]
        if len(body) < 3:
            continue
        producer, full_name = body[0], body[1]
        rest_lines = body[2:]
        rest = "\n".join(rest_lines)
        est_m = _MWC_EUR_RANGE_RE.search(rest)
        zu_m = _MWC_ZUSCHLAG_RE.search(rest)
        # Region ("(Bordeaux, Frankreich)") and the format/quantity line
        # ("1 Doppelmagnum OHK") sit at a VARIABLE position -- sometimes
        # right after the producer/name, sometimes after an extra
        # appellation line -- never at a fixed body[N] (an earlier
        # version hardcoded body[2]/body[3] and got appellation/region
        # instead of region/quantity on every lot, confirmed by a
        # senior review against real archive files). Found by pattern
        # instead: the region is the first "(...)"-only line, the
        # quantity is the first line starting with a bare count. A
        # standalone "(2015)"-style vintage annotation also matches a
        # bare "(...)" line, so digit-only parens are excluded -- a
        # real region is always text ("Bordeaux, Frankreich"), never
        # just a year.
        region_m = next(
            (re.match(r'^\(([^()]+)\)$', l) for l in rest_lines
             if re.match(r'^\((?!\d+$)[^()]+\)$', l)), None)
        qty_line = next(
            (l for l in rest_lines if re.match(r'^\d+\s', l)), None)
        lots.append({
            "lot_no": lot_no,
            "producer": producer,
            "wine": full_name,
            "region": region_m.group(1) if region_m else None,
            "quantity": parse_qty_text(qty_line) if qty_line else None,
            "estimate_low": euro_int(est_m.group(1)) if est_m else None,
            "estimate_high": euro_int(est_m.group(2)) if est_m else None,
            "hammer_price": euro_int(zu_m.group(1)) if zu_m else None,
            "description": " | ".join(rest_lines),
            "source_file": path,
        })
    return lots


def load_munich_wine_company_legacy(b, limit):
    """8 pre-rebuild munich-wine-company "Präsenz-Weinauktion" sales
    (2016-2019), confirmed real and never parsed before by the
    2026-11-24 archive-vs-loader audit (see
    .opencode/plans/historical-data-backfill.md, Phase 1 #3) -- 673
    archived HTML pages across many more month-folders were checked by
    hand first; most others (April2023, September2020, September2021)
    turned out to be 100%-dead-link error pages (944 bytes, confirmed
    identical placeholder text), not real captures, and are correctly
    left out rather than loaded as empty auctions. März2016/September
    2015/Oktober2018/Maerz2021 (single pdf/xls files, a different
    format entirely) were not pursued here -- lower volume, separate
    follow-up if wanted.

    November2017 is a confirmed-real but INCOMPLETE capture: all 68 of
    its archived pages contain the identical first ~20 lots (a
    pagination bug in the original scrape, not a parsing issue -- the
    rest of that auction's results were simply never actually
    captured). Loaded as-is (its real 20 lots), not skipped entirely.

    Must run AFTER load_munich_wine_company in HOUSES: a senior review
    found 3 of these 8 dates (Juni2016, September2019, November2019)
    ALSO have a sparser JSON capture already loaded by that live
    loader under a different (numeric) auction_id for the same real
    sale -- confirmed by hand (e.g. Juni2016/2016-06-04: the JSON
    captures only 160 of its lots, auction-154.json + auction-156.json,
    every one of them also present in this HTML-based parse). Since
    add_auction's (provider_id, auction_id) key doesn't catch a
    same-date-different-id collision, this loader queries already-
    loaded lot_nos for the SAME auction_date first and skips re-adding
    them, instead of either double-counting them or discarding this
    source's ~7x-more-complete capture of the same sale wholesale.
    Lot numbers are compared with leading zeros stripped on both sides
    (the live JSON and this static-page capture aren't guaranteed to
    format them identically) -- a second senior review pass.

    That same pass also found the title-lookup only tried the
    alphabetically-first file's <title> tag, which can be an index
    page with no date in it, silently disabling the dedup above for
    the whole folder; now kept looking until a title with a matching
    date is found. And when the SAME auction is captured under both
    historical naming conventions in one folder (confirmed real for a
    few folders), the two copies' files sort alphabetically, not
    chronologically, so the lot actually kept is now whichever copy
    has a real hammer price, not just whichever file glob() visits last.
    """
    AUCTIONS = [
        ("Juni2016",),
        ("November2016",),
        ("November2017",),
        ("November2018",),
        ("November2019",),
        ("October2018",),
        ("September2016",),
        ("September2019",),
    ]
    n = 0
    for (folder,) in AUCTIONS:
        base = os.path.join(ARCHIVE, "MunichWineCompany", folder)
        files = sorted(glob.glob(os.path.join(base, "**", "*.html"), recursive=True))
        if not files:
            continue
        title = ""
        date_m = None
        for f in files:
            with open(f, encoding="cp1252", errors="replace") as fh:
                page_html = fh.read()
            m = _MWC_TITLE_RE.search(page_html)
            if not m:
                continue
            # Keep looking past a file whose title has no date (an
            # index/summary page), rather than stopping at the first
            # <title> tag found at all -- otherwise a folder's
            # alphabetically-first file winning here can leave `date`
            # None, silently skipping the cross-loader dedup below.
            cand_date_m = _MWC_DATE_RE.search(m.group(1))
            if cand_date_m:
                title, date_m = m.group(1), cand_date_m
                break
            if not title:
                title = m.group(1)
        date = (f"{date_m.group(3)}-{int(date_m.group(2)):02d}-{int(date_m.group(1)):02d}"
                if date_m else None)
        # Matches on auction_date alone, not auction identity -- a
        # third review pass flagged that munich-wine-company DOES have
        # dates with multiple distinct unrelated auctions elsewhere in
        # its history (e.g. 2012-03-24, 2010-12-11), which a pure-date
        # match could wrongly treat as the same sale. Checked by hand:
        # none of this loader's 8 fixed target dates hit that case (the
        # one date that does have >1 live auction_id, 2016-06-04, is
        # confirmed to be the SAME sale split across two API captures,
        # both titled "49. Präsenz- Weinauktion 2016"), so not hardened
        # further for this one-time, closed backfill.
        already_loaded = set()
        if date:
            already_loaded = {
                row[0].lstrip("0") or "0" for row in b.conn.execute(
                    "SELECT l.lot_no FROM lots l"
                    " JOIN auctions a ON a.id = l.auction_id"
                    " JOIN providers p ON p.id = a.provider_id"
                    " WHERE p.name = 'munich-wine-company'"
                    " AND a.auction_date = ?", (date,)).fetchall()}
        aid = f"legacy-{date or folder}"
        a_id = b.add_auction("munich-wine-company", aid, title.strip() or folder,
                             date, "EUR", "HAMMER")
        lots_by_no = {}
        for f in files:
            for lot in _mwc_legacy_page_lots(f):
                if lot["lot_no"] == "9999":
                    # Site-side "recommended item" placeholder, no real
                    # lot number -- see _mwc_legacy_page_lots docstring.
                    continue
                norm_no = lot["lot_no"].lstrip("0") or "0"
                if norm_no in already_loaded:
                    continue
                # The same auction is sometimes captured under both
                # historical naming conventions in one folder
                # (live-wineauction-pN.html and ResultatfileN.html);
                # sorted(glob...) orders them alphabetically, not
                # chronologically, so prefer whichever copy actually
                # has a hammer price over blindly keeping the last one
                # seen (mirrors the live loader's own
                # _dedupe_munich_lots preference for a populated price).
                existing = lots_by_no.get(norm_no)
                if existing is None or existing["hammer_price"] is None:
                    lots_by_no[norm_no] = lot
        for lot in lots_by_no.values():
            hammer = lot["hammer_price"]
            b.add_lot(a_id, {
                "lot_no": lot["lot_no"],
                "wine": lot["wine"],
                "producer": lot["producer"],
                "region": lot["region"],
                "quantity": lot["quantity"],
                "hammer_price": hammer,
                "price_basis": "HAMMER" if hammer is not None else "UNKNOWN",
                "currency": "EUR",
                "estimate_low": lot["estimate_low"],
                "estimate_high": lot["estimate_high"],
                "description": lot["description"],
                "source_file": os.path.relpath(lot["source_file"], ARCHIVE),
                "sold": 1 if hammer is not None else 0,
            })
        n += 1
        if limit and n >= limit:
            return


def _winebarrel_date(raw):
    """``parse_date`` wrapper for winebarrel's ``auction_end`` (D17):
    confirmed real -- 680 lots carry a literal ``"1970-01-01 01:00:00"``
    placeholder in the archived raw data itself (not a parsing bug here),
    with no second date field on the lot and no usable ``auction_date``
    fallback (winebarrel's single virtual "all" auction has none either).
    Treated as missing rather than parsed into a real-looking ISO date."""
    if isinstance(raw, str) and raw.startswith("1970-01-01"):
        return None
    return parse_date(raw)


def load_winebarrel(b, limit):
    # Not a classic multi-lot batch-sale house: each numbered "auction" on
    # the live site (and in the CI fetcher's output below) is a single
    # wine lot, continuously consigned -- so everything lands in one
    # virtual "all" auction, same as the static dump.
    f = os.path.join(ARCHIVE, "winebarrel", "winebarrel_lots.json")
    # The live fetcher (ingest/fetchers/winebarrel.py) writes one
    # {auction, lots} file per lot, named "<auction_id>.json" -- the same
    # convention _load_weinauktion_json relies on for steinfels/
    # weinboerse.
    fetched_files = [jf for jf in _json_files("winebarrel")
                     if os.path.basename(jf) != "winebarrel_lots.json"]
    if not os.path.exists(f) and not fetched_files:
        # No archive data at all (e.g. ARCHIVE_PATH not mounted) -- don't
        # insert an empty provider/auction row for nothing.
        return

    a_id = b.add_auction("winebarrel", "all", "winebarrel", None, None, "HAMMER")
    n = 0
    seen_lot_nos = set()

    if os.path.exists(f):
        d = load_json(f)
        b.set_source(f)
        for lot in d:
            if limit and n >= limit:
                return
            lot_no = str(lot.get("auction_id"))
            seen_lot_nos.add(lot_no)
            b.add_lot(a_id, {
                "lot_no": lot_no,
                "lot_date": _winebarrel_date(lot.get("auction_end")),
                "wine": lot.get("name"), "producer": lot.get("winery"),
                "vintage": to_int(lot.get("vintage")),
                "quantity": to_int(lot.get("bottles")),
                "region": lot.get("region"),
                "hammer_price": to_float(lot.get("hammer_price")),
                "price_basis": "HAMMER",
            })
            n += 1

    # Skip any id the static dump already has, so a refetch of an
    # already-covered lot is never double-loaded.
    for jf in fetched_files:
        if limit and n >= limit:
            return
        jd = load_json(jf)
        if not jd.get("auction") or not jd.get("lots"):
            continue
        for lot in jd["lots"]:
            lot_no = str(lot.get("lot_no"))
            if lot_no in seen_lot_nos:
                continue
            seen_lot_nos.add(lot_no)
            b.set_source(jf)
            sold = bool(lot.get("sold"))
            b.add_lot(a_id, {
                "lot_no": lot_no,
                "lot_date": _winebarrel_date(lot.get("auction_end")),
                "wine": lot.get("wine"), "producer": lot.get("producer"),
                "quantity": to_int(lot.get("quantity")),
                "bottle_size_dl": to_float(lot.get("bottle_size_dl")),
                "region": lot.get("region"),
                "hammer_price": to_float(lot.get("hammer_price")),
                "sold": 1 if sold else 0,
                "currency": lot.get("currency") or "CHF",
                "price_basis": "HAMMER" if sold else "UNKNOWN",
            })
            n += 1
            if limit and n >= limit:
                return


# --- sylvies (Belgian wine auctions) ---------------------------------------- #
#
# Two disjoint sources, loaded by two separate functions sharing the
# "sylvies" provider (same pattern as load_wermuth / load_wermuth_validated):
#
# - load_sylvies_html: 6 months of 2012, archived as the site's raw HTML
#   (a zip of paginated "Resultatfile<N>.html" per month). Full fidelity --
#   every lot's complete field set, including every wine in a mixed lot.
# - load_sylvies_txt: every other month 2012-2026, archived only as the
#   STDOUT of running sylviesParser.py/sylviesParser2024.py live against
#   the site (the raw HTML itself was never saved). That scraper has two
#   confirmed bugs baked permanently into this capture (the original HTML
#   is gone, so neither is recoverable here):
#     1. `result_element.find_next("p")` is unscoped: for an unsold lot
#        (no <p> after "Result" in the DOM, just a bare text node), it
#        skips into the NEXT auction_item and grabs its lot number --
#        confirmed on a full file: 100% of bare-digit "Result" values
#        equal the following block's lot number. Harmless once known:
#        any Result that isn't "€ <amount>" means no sale, full stop.
#     2. `item.find("div", class_="lot_name")` (singular) only ever reads
#        the FIRST wine of a multi-wine lot (~31% of lots in the one 2012
#        month sampled against both formats) -- the rest of that lot is
#        silently dropped. Unrecoverable from this capture; mixed_lot
#        cannot be set here (stays 0/unknown), not because the lot wasn't
#        mixed, but because this source can no longer tell.
#   Separately: 3 file pairs across the full 2012-2026 archive are
#   byte-identical content saved under two different month names (a
#   capture mistake, not a real double auction) -- deduped by content
#   hash, not filename.

_SYLVIES_MONTHS = {
    "januar": 1, "january": 1, "jan": 1,
    "februar": 2, "february": 2, "feb": 2,
    "märz": 3, "marz": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "mai": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6, "juli": 7, "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "dezember": 12, "december": 12, "dec": 12,
}
_SYLVIES_MONTH_FILE = re.compile(r"^([A-Za-zäöüÄÖÜ]+)(\d{4,5})$")
# Three 2018 files have a typo'd 5-digit year ("August20218.txt" instead
# of "August2018.txt") -- the only copy of that month, not a duplicate of
# a correctly-named file, so skipping them would lose real data.
_SYLVIES_YEAR_TYPOS = {"20218": "2018"}


def _sylvies_month_key(basename):
    """'Februar2024.txt' / 'February2012.zip' -> ('2024', 2), or None."""
    m = _SYLVIES_MONTH_FILE.match(os.path.splitext(basename)[0])
    if not m:
        return None
    year = _SYLVIES_YEAR_TYPOS.get(m.group(2), m.group(2))
    if len(year) != 4:
        return None
    month = _SYLVIES_MONTHS.get(m.group(1).lower())
    return (year, month) if month else None


_SYLVIES_YEAR = re.compile(r"^(\d{4})\s+(.+)$")


def _sylvies_extract_vintage(name):
    name = (name or "").strip()
    m = _SYLVIES_YEAR.match(name)
    return (int(m.group(1)), m.group(2).strip()) if m else (None, name or None)


# Bottling/provenance shorthand, not a producer name -- "Mc" (mise en
# bouteille au château: bottled by the château itself, whose name is
# already the wine field for these lots), bare "Neg"/"Dom" (an unnamed
# négociant/domaine), "Dist" (distributeur). By far the single most
# common value in this field (89,664 of ~267k lots are bare "Mc") --
# storing it as producer would flood the producer index with a
# meaningless 2-letter bucket. "Neg. Jean Theil" etc. (a NAMED
# négociant) is unaffected -- only the bare code is excluded.
_SYLVIES_PROVENANCE_CODE = {"mc", "neg", "neg.", "dom", "dom.", "dist",
                           "dist."}


def _sylvies_split_description(desc):
    """'Italy | la Stoppa' -> (region, producer); order confirmed on the
    source HTML. Not always a true country/region (e.g. '1er Cru |
    Harmand Geoffroy' puts a classification tier there instead) --
    stored as-is, same raw-passthrough policy as every other loader."""
    desc = (desc or "").strip()
    if " | " not in desc:
        return desc or None, None
    region, producer = (p.strip() or None for p in desc.split(" | ", 1))
    if producer and producer.lower() in _SYLVIES_PROVENANCE_CODE:
        producer = None
    return region, producer


# "<N> x <size>[,.]<decimals> L[tr]" (explicit liters, e.g. "12 x 0,5 Ltr")
# takes priority over the named-format table when both could apply --
# consistent with the weinboerse loader's "explicit size wins" rule.
_SYLVIES_BOTTLE_LITER = re.compile(
    r"^(\d+)\s*x\s*(\d+(?:[.,]\d+)?)\s*l(?:tr)?\.?,?\s*(\S+)?",
    re.IGNORECASE)
_SYLVIES_BOTTLE_NAMED = re.compile(
    r"^(\d+)\s+(bott+le|magnum|magum|demi|dmagnum|imperial|"
    # "(s)" (not just a trailing "s"): the literal source text is
    # "Bottle(s)" -- without this alternative, "s?" only ever matches
    # zero characters (the next real char is "(", not "s"), and the
    # unconsumed ", Oc" marker falls through into the WRONG regex group.
    r"jeroboam|jéroboam|jroboam)(?:s|\(s\))?\.?,?\s*(\S+)?", re.IGNORECASE)
_SYLVIES_UNIT_DL = {
    "bottle": 7.5, "botttle": 7.5, "magnum": 15.0, "magum": 15.0,
    "demi": 3.75, "dmagnum": 30.0, "imperial": 60.0, "jeroboam": 50.0,
    "jéroboam": 50.0, "jroboam": 50.0,
}


def _sylvies_parse_bottle(text):
    """'<N> Bottle(s)[, Oc]' / '<N> x <size> Ltr[, Owc]' -> (quantity,
    bottle_size_dl, is_ohk). Markers beyond Oc/Owc (a handful of stray
    digits/words from drift in the source text) are left unflagged --
    an allowlist, not a blocklist, so an unrecognized marker can't cause
    a false OHK positive."""
    text = (text or "").strip()
    m = _SYLVIES_BOTTLE_LITER.match(text)
    if m:
        qty = int(m.group(1))
        dl = float(m.group(2).replace(",", ".")) * 10
        return qty, dl, _sylvies_is_ohk_marker(m.group(3))
    m = _SYLVIES_BOTTLE_NAMED.match(text)
    if m:
        qty = int(m.group(1))
        dl = _SYLVIES_UNIT_DL.get(m.group(2).lower())
        return qty, dl, _sylvies_is_ohk_marker(m.group(3))
    return None, None, False


def _sylvies_is_ohk_marker(marker):
    # "Owc-1"/"Oc-2" etc. (a numbered-case suffix) is by far the MORE
    # common form in this archive, not a rare variant -- 44,557 dash-
    # suffixed hits vs. the plain "Oc"/"Owc" count. Only the part before
    # the dash is the actual case-type marker.
    marker = (marker or "").strip(",.").lower().split("-")[0]
    return marker in ("oc", "owc")


_SYLVIES_ESTIMATE = re.compile(
    r"€\s*([\d.,]+)\s*-\s*€\s*([\d.,]+)")
_SYLVIES_PRICE = re.compile(r"^€\s*([\d.,]+)")


def _sylvies_parse_estimate(text):
    m = _SYLVIES_ESTIMATE.search(text or "")
    if not m:
        return None, None
    return to_float(m.group(1)), to_float(m.group(2))


def _sylvies_parse_result(text):
    """Anything other than a clean '€ <amount>' means no sale -- covers
    the literal "not been sold" text, the scraper's bare-next-lot-number
    bug (see module note above), and the rare untyped garbage alike;
    all three correctly resolve to "no price," not three different
    things to special-case."""
    m = _SYLVIES_PRICE.match((text or "").strip())
    if m:
        return to_float(m.group(1)), 1
    return None, 0


def load_sylvies_html(b, limit):
    """2012's 6 full-fidelity months: raw HTML, zipped, one page per
    'Resultatfile<N>.html'. Every lot_item in a multi-wine lot is read
    (unlike the txt capture, whose scraper only ever read the first)."""
    files = sorted(glob.glob(os.path.join(ARCHIVE, "sylvies", "*.zip")))
    n = 0
    for f in files:
        key = _sylvies_month_key(os.path.basename(f))
        if key is None:
            continue
        year, month = key
        b.set_source(f)
        a_id = b.add_auction("sylvies", f"sylvies_{year}-{month:02d}",
                             f"sylvies {year}-{month:02d}",
                             f"{year}-{month:02d}-01", "EUR", "HAMMER")
        with zipfile.ZipFile(f) as zf:
            for name in zf.namelist():
                if not name.endswith(".html"):
                    continue
                page_html = zf.read(name).decode("utf-8", errors="replace")
                soup = BeautifulSoup(page_html, "html.parser")
                for it in soup.find_all("div", class_="auction_item"):
                    row = _sylvies_parse_html_item(it)
                    if row:
                        b.add_lot(a_id, row)
        n += 1
        if limit and n >= limit:
            break


def _sylvies_parse_html_item(item):
    """Extract one auction_item's raw text per field from BeautifulSoup,
    then hand off to _sylvies_build_lot_row for the actual parsing --
    that half is plain-text in, dict out, with no bs4 dependency, so the
    live fetcher (ingest/fetchers/sylvies.py, same site, same HTML
    structure, but no bs4 import there) can reuse it unchanged instead
    of re-implementing the same vintage/description/bottle/estimate/
    result parsing a second time."""
    lot_nr_el = item.find("p", class_="lot_nr")
    lot_no = lot_nr_el.get_text(strip=True) if lot_nr_el else None
    if not lot_no:
        return None

    subs_raw = []
    for li in item.find_all(
            "div", class_=lambda c: c and c.startswith("lot_item")):
        name_el = li.find("div", class_="lot_name")
        desc_el = li.find("div", class_="lot_description")
        bottle_el = li.find("div", class_="lot_bottle")
        bt_el = li.find("div", class_="lot_bottle_type")
        subs_raw.append({
            "name": name_el.get_text(strip=True) if name_el else None,
            "description": desc_el.get_text(strip=True) if desc_el else None,
            "bottle": bottle_el.get_text(strip=True) if bottle_el else None,
            "bottle_type": bt_el.get_text(strip=True) if bt_el else None,
        })

    est_el = item.find("div", class_="lot_estimate")
    estimate_text = None
    if est_el:
        p = est_el.find_next_sibling("p")
        if p:
            estimate_text = p.get_text(strip=True)
    bid_el = item.find("div", class_="lot_my_bid")
    result_text = None
    if bid_el and bid_el.parent:
        # The unsold case is a bare text node (no <p>) right after this
        # div, inside the SAME parent -- read the whole parent's text,
        # not find_next("p"), which would run past it into other lots.
        result_text = re.sub(r"^\s*Result\s*", "",
                              bid_el.parent.get_text(strip=True),
                              flags=re.IGNORECASE)
    return _sylvies_build_lot_row(lot_no, subs_raw, estimate_text,
                                 result_text)


def _sylvies_build_lot_row(lot_no, subs_raw, estimate_text, result_text):
    """Pure-text parsing shared by load_sylvies_html (bs4) and the live
    fetcher's loader (JSON, no bs4): vintage/description/bottle parsing
    per sub-wine, then single-wine vs. mixed-lot aggregation -- a lot
    with more than one lot_item is a real mixed lot (multiple distinct
    wines sharing one lot number), not a parsing artifact."""
    if not lot_no:
        return None
    subs = []
    for raw in subs_raw:
        # Confirmed real case (auction 145 live, lot 7): a mixed lot's
        # markup carries one extra "lot_item"-prefixed div with every
        # field empty -- not a 6th wine, a template artifact. Every
        # genuine sub-wine has a name; this is the only safe signal to
        # drop it on (not e.g. a fixed max-subs count, which would be a
        # guess).
        if not raw.get("name"):
            continue
        vintage, wine = _sylvies_extract_vintage(raw.get("name"))
        region, producer = _sylvies_split_description(raw.get("description"))
        qty, dl, is_ohk = _sylvies_parse_bottle(raw.get("bottle"))
        subs.append({
            "wine": wine, "vintage": vintage, "region": region,
            "producer": producer, "quantity": qty, "bottle_size_dl": dl,
            "is_ohk": is_ohk,
            "condition_text": raw.get("bottle_type") or None,
        })
    if not subs:
        return None

    estimate_low = estimate_high = None
    if estimate_text:
        estimate_low, estimate_high = _sylvies_parse_estimate(estimate_text)
    hammer, sold = _sylvies_parse_result(result_text)

    if len(subs) == 1:
        s = subs[0]
        return {
            "lot_no": lot_no, "wine": s["wine"], "vintage": s["vintage"],
            "region": s["region"], "producer": s["producer"],
            "quantity": s["quantity"], "bottle_size_dl": s["bottle_size_dl"],
            "is_ohk": 1 if s["is_ohk"] else 0,
            "condition_text": s["condition_text"], "mixed_lot": None,
            "hammer_price": hammer, "sold": sold, "price_basis":
            "HAMMER" if sold else "UNKNOWN", "currency": "EUR",
            "estimate_low": estimate_low, "estimate_high": estimate_high,
        }

    producers = {s["producer"] for s in subs if s["producer"]}
    regions = {s["region"] for s in subs if s["region"]}
    quantities = [s["quantity"] for s in subs if s["quantity"]]
    return {
        "lot_no": lot_no,
        "wine": "; ".join(
            f"{s['vintage']} {s['wine']}" if s["vintage"] else s["wine"]
            for s in subs if s["wine"]),
        "vintage": None,
        "producer": producers.pop() if len(producers) == 1 else None,
        "region": regions.pop() if len(regions) == 1 else None,
        "quantity": sum(quantities) if quantities else None,
        "bottle_size_dl": None,
        "is_ohk": 1 if any(s["is_ohk"] for s in subs) else 0,
        "condition_text": "; ".join(
            s["condition_text"] for s in subs if s["condition_text"]
        ) or None,
        "mixed_lot": 1,
        "hammer_price": hammer, "sold": sold,
        "price_basis": "HAMMER" if sold else "UNKNOWN", "currency": "EUR",
        "estimate_low": estimate_low, "estimate_high": estimate_high,
    }


_SYLVIES_TITLE_WORD = re.compile(r"[A-Za-zäöüÄÖÜ]+")
_SYLVIES_TITLE_YEAR = re.compile(r"\b(\d{4})\b")


def _sylvies_title_month_key(title):
    """"All lots in the auction of 15 - 17 October 2026  | Sylvie's Wine
    Auctions" -> ("2026", 10), or None.

    Confirmed real case: an auction spanning two months ("31 Aug & 1 Sep
    2012") names the SECOND month right before the year, but the
    archive's own month-bucket convention uses the FIRST day's month
    (confirmed: the 2012 archive has "August2012.zip", no
    "September2012.zip" for that exact auction) -- so this takes the
    first recognized month word in the title (full name or the
    abbreviation these cross-month titles use, e.g. "Aug"/"Sep"), not
    whichever word sits next to the year. The year itself is taken from
    anywhere in the title: exactly one 4-digit number ever appears
    there, so position doesn't matter for it."""
    title = title or ""
    year_m = _SYLVIES_TITLE_YEAR.search(title)
    if not year_m:
        return None
    month = None
    for word_m in _SYLVIES_TITLE_WORD.finditer(title):
        month = _SYLVIES_MONTHS.get(word_m.group(0).lower())
        if month:
            break
    if not month:
        return None
    return year_m.group(1), month


def load_sylvies_fetched(b, limit):
    """Live fetcher output (ingest/fetchers/sylvies.py, login required
    since sylvies.be added an Azure WAF + account wall mid-2026 --
    that's why the archive looked frozen at June 2026). Reuses
    ``_sylvies_build_lot_row`` (shared with load_sylvies_html) for the
    actual parsing, so a mixed lot here is read fully too -- the
    historic txt capture's scraper bug (first-wine-only) never applied
    to this source.

    Must run before load_sylvies_txt in HOUSES: both use the same
    "sylvies_<year>-<month>" auction_id convention, and
    _sylvies_html_covered_months (despite its name -- it just queries
    every already-inserted sylvies auction_id, not only html-sourced
    ones) is what makes load_sylvies_txt skip a month this loader
    already covered with the live fetcher's correctly-parsed mixed
    lots, instead of double-loading it from the lower-fidelity capture.

    Must run AFTER load_sylvies_html, for the same reason in reverse:
    the 2026-11-24 archive audit found the live fetcher had re-fetched
    all 6 of load_sylvies_html's "full-fidelity" 2012 months into its
    own .json files too (sylvies_2012-02/03/04/08/10/11, ~12k lots),
    which this loader then loaded a second time on top of html's --
    load_sylvies_html's own docstring already calls those 6 months
    authoritative, so this loader skips any month html already covered
    instead of adding a second, redundant copy (see
    .opencode/plans/historical-data-backfill.md, Phase 0).
    """
    n = 0
    covered = _sylvies_html_covered_months(b.conn)
    for f in _json_files("sylvies"):
        d = load_json(f)
        a = d.get("auction") or {}
        if not a or not d.get("lots"):
            continue
        key = _sylvies_title_month_key(a.get("name"))
        if key is None:
            print(f"WARN load_sylvies_fetched: unparseable title "
                  f"{a.get('name')!r} in {f}")
            continue
        year, month = key
        if (year, month) in covered:
            continue
        b.set_source(f)
        a_id = b.add_auction("sylvies", f"sylvies_{year}-{month:02d}",
                             f"sylvies {year}-{month:02d}",
                             f"{year}-{month:02d}-01", "EUR", "HAMMER")
        for raw_lot in d["lots"]:
            row = _sylvies_build_lot_row(
                raw_lot.get("lot_no"), raw_lot.get("subs") or [],
                raw_lot.get("estimate_text"), raw_lot.get("result_text"))
            if row:
                b.add_lot(a_id, row)
        n += 1
        if limit and n >= limit:
            break


def _sylvies_html_covered_months(conn):
    """(year, month) keys already loaded by load_sylvies_html or
    load_sylvies_fetched, so the txt capture of the same month (lower
    fidelity -- see module note) is skipped rather than double-loading
    it. Mirrors ``_wermuth_xlsx_dates``."""
    rows = conn.execute(
        "SELECT a.auction_id FROM auctions a JOIN providers p"
        " ON a.provider_id = p.id WHERE p.name = 'sylvies'").fetchall()
    covered = set()
    for (aid,) in rows:
        m = re.match(r"^sylvies_(\d{4})-(\d{2})$", aid or "")
        if m:
            covered.add((m.group(1), int(m.group(2))))
    return covered


def load_sylvies_txt(b, limit):
    """Every month 2012-2026 not already covered by load_sylvies_html --
    the STDOUT capture of running the (buggy) sylviesParser live. See the
    module note above for the two bugs baked into this source."""
    files = sorted(glob.glob(
        os.path.join(ARCHIVE, "sylvies", "**", "*.txt"), recursive=True))
    covered = _sylvies_html_covered_months(b.conn)
    seen_hashes = set()
    n = 0
    for f in files:
        with open(f, "rb") as fh:
            raw = fh.read()
        digest = hashlib.sha256(raw).hexdigest()
        # Hash BEFORE the key/covered check, not after: one of a
        # duplicate-content pair is always a zip-covered 2012 month
        # (skipped below), and if that check ran first, the skipped
        # file would never reach seen_hashes -- its byte-identical
        # twin under a different (wrong) month label would then load
        # as if it were a real, separate auction.
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        key = _sylvies_month_key(os.path.basename(f))
        if key is None:
            print(f"WARN load_sylvies_txt: unrecognized filename {f}")
            continue
        if key in covered:
            continue
        year, month = key
        b.set_source(f)
        a_id = b.add_auction("sylvies", f"sylvies_{year}-{month:02d}",
                             f"sylvies {year}-{month:02d}",
                             f"{year}-{month:02d}-01", "EUR", "HAMMER")
        text = raw.decode("utf-8", errors="replace")
        # Per-block dedup, not just a whole-file one: 2 files (2021/
        # October, 2021/December) are their own content twice over end
        # to end (a capture artifact -- the whole scrape run saved
        # twice into one file), and at least one lot elsewhere repeats
        # just once within an otherwise-unique file (a page re-fetched
        # on retry, printed twice). Same mechanism either way -- a
        # scrape/save step ran part of its output twice -- so one
        # dedup catches both instead of two separate special cases.
        seen_blocks = set()
        for block in text.split("-" * 40):
            stripped = block.strip()
            if not stripped or stripped in seen_blocks:
                continue
            seen_blocks.add(stripped)
            row = _sylvies_parse_txt_block(block)
            if row:
                b.add_lot(a_id, row)
        n += 1
        if limit and n >= limit:
            break


def _sylvies_txt_field(block, name):
    # [ \t]*, not \s*: \s matches newline too, so a blank field ("Lot
    # Bottletype: " followed immediately by a newline) would otherwise
    # let the match skip past it and capture the START OF THE NEXT LINE
    # instead of the empty value (confirmed: this leaked "Estimate: € ..."
    # text into condition_text on every lot with no condition notes).
    m = re.search(rf"{re.escape(name)}:[ \t]*(.*)", block)
    return m.group(1).strip() if m else None


def _sylvies_parse_txt_block(block):
    lot_no = _sylvies_txt_field(block, "Lot Number")
    if not lot_no:
        return None
    vintage, wine = _sylvies_extract_vintage(
        _sylvies_txt_field(block, "Lot Name"))
    region, producer = _sylvies_split_description(
        _sylvies_txt_field(block, "Lot Description"))
    qty, dl, is_ohk = _sylvies_parse_bottle(
        _sylvies_txt_field(block, "Lot Bottle"))
    estimate_low, estimate_high = _sylvies_parse_estimate(
        _sylvies_txt_field(block, "Estimate") or "")
    hammer, sold = _sylvies_parse_result(_sylvies_txt_field(block, "Result"))
    is_vat = bool(re.search(r"\bVAT LOT\b|\bBTW LOT\b", block, re.IGNORECASE))

    return {
        "lot_no": lot_no, "wine": wine, "vintage": vintage,
        "region": region, "producer": producer, "quantity": qty,
        "bottle_size_dl": dl, "is_ohk": 1 if is_ohk else 0,
        "condition_text": _sylvies_txt_field(block, "Lot Bottletype") or None,
        "mixed_lot": None, "hammer_price": hammer, "sold": sold,
        "price_basis": "HAMMER" if sold else "UNKNOWN", "currency": "EUR",
        "estimate_low": estimate_low, "estimate_high": estimate_high,
        "note": "VAT LOT" if is_vat else None,
    }


def load_idealwine(b, limit):
    # Defensive dedup: run_idealwine_delta.py's checkpoint is date-only for
    # one pre-existing manifest value (full ISO precision from its first
    # real run on), so the very first run after that migration can
    # re-archive an adjudication already inserted (via the retired direct-
    # DB-insert path) under a second delta file -- code() is the
    # adjudication's own globally unique id (also used as lot_no below),
    # so skip a repeat regardless of which file/path produced it.
    seen_codes = set()
    n = 0
    for f in _json_files("IDealwine_normalized"):
        d = load_json(f)
        b.set_source(f)
        aid = "cote"
        a_id = b.add_auction(
            "idealwine", aid, f"iDealwine Cote {d.get('region')}",
            None, "EUR", None)
        for a in d.get("adjudications", []):
            code = a.get("code")
            # Normalize to str before the set check: the new delta archiver
            # always writes code as str(id), but an older/legacy archive
            # file can hold it as a bare JSON int -- without normalizing,
            # the same adjudication's two representations (int vs str)
            # would both pass the "not in seen_codes" check and insert as
            # two separate rows, double-counting that sale.
            code = str(code) if code is not None else None
            if code is not None:
                if code in seen_codes:
                    continue
                seen_codes.add(code)
            basis = a.get("price_basis")
            b.add_lot(a_id, {
                "lot_no": code,
                "source_lot_key": f"idealwine:{code}" if code else None,
                "lot_date": parse_date(a.get("sold_at")),
                "wine": d.get("wine"), "producer": d.get("estate"),
                "vintage": to_int(d.get("vintage")),
                "region": d.get("region"),
                "appellation": d.get("appellation") or None,
                "classification": d.get("classification") or None,
                "color": d.get("color") or None,
                "quantity": to_int(a.get("number_of_bottles")),
                "bottle_size_dl": parse_dl(a.get("format")),
                # `or` would treat a genuine 0.0 hammer price (a donated/
                # no-reserve lot) as falsy and silently substitute the
                # date-based derived estimate instead of the real value --
                # explicit None-check so an observed 0.0 is kept as-is.
                "hammer_price": (a.get("hammer_per_bottle_eur")
                                 if a.get("hammer_per_bottle_eur") is not None
                                 else a.get("hammer_per_bottle_eur_derived")),
                "realised_price": a.get("total_per_bottle_eur"),
                "price_basis": basis, "currency": "EUR",
            })
        n += 1
        if limit and n >= limit:
            break


# --- Excel/CSV houses ------------------------------------------------------ #

def _is_blank_row(row):
    """True if every cell in an openpyxl row tuple is empty.

    Guards against openpyxl's used-range extending past the real data
    (leftover formatting on deleted/never-filled rows): iter_rows() then
    yields trailing all-None rows that aren't real data. Confirmed on
    "Wermuth SA._14.03.2015" (657 real rows, 341 trailing blanks) and
    "Wermuth SA._06.06.2015" (786 real, 208 blanks) — without this guard
    they become fully-NULL lots.
    """
    return all(v is None or str(v).strip() == "" for v in row)


def load_wermuth(b, limit):
    path = os.path.join(REPO, "VinoImporter", "validatedOutput",
                        "vinoStagingFile2015-2008.xlsx")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    b.set_source(path)
    n = 0
    for ws in wb.worksheets:
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", ws.title)
        date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            continue
        header = [str(c) if c is not None else "" for c in all_rows[0]]
        event = None
        lots = []
        for row in all_rows[1:]:
            if _is_blank_row(row):
                continue
            rec = dict(zip(header, row))
            # Sheets end with a "Total: <sum of hammer prices>" row: no
            # lot_no/name/quantity, just a price. It's not a lot — skip it
            # so it can't double the auction's apparent total if anything
            # ever sums hammer_price directly over `lots`.
            if not str(_v(rec, "name") or "").strip():
                continue
            if event is None:
                ev = _v(rec, "eventIdentifier")
                if ev and str(ev).strip() not in ("", "null", "None"):
                    event = str(ev)
            lots.append(rec)
        a_id = b.add_auction("wermuth-sa", event or ws.title, ws.title,
                             date, "CHF", "HAMMER")
        for rec in lots:
            rp = _v(rec, "realizedPrice")
            b.add_lot(a_id, {
                "lot_no": str(_v(rec, "providerOfferingId")),
                "wine": _v(rec, "name"),
                "classification": _clean(_v(rec, "producer")),
                "region": _clean(_v(rec, "region")),
                "vintage": to_int(_v(rec, "vintage")),
                "quantity": to_int(_v(rec, "noOfBottles")),
                "bottle_size_dl": to_float(_v(rec, "deciliters")),
                "estimate_low": to_float(_v(rec, "priceMin")),
                "estimate_high": to_float(_v(rec, "priceMax")),
                "hammer_price": to_float(rp),
                "price_basis": "HAMMER", "currency": "CHF",
                "sold": 1 if rp not in (None, "", "null", "None") else 0,
                "is_ohk": _to_bool(_v(rec, "isOHK")),
                "note": _clean(_v(rec, "note")),
            })
        n += 1
        if limit and n >= limit:
            break


def _v(rec, key):
    """Header-tolerant field access."""
    if key in rec:
        return rec[key]
    for k in rec:
        if k and k.strip().lower() == key.strip().lower():
            return rec[k]
    return None


def _clean(v):
    """Normalize 'null'/'none' strings and blanks to None."""
    if v is None:
        return None
    s = str(v).strip().lower()
    return None if s in ("", "null", "none") else v


def _to_bool(v):
    """Normalize a boolean-ish value ('true'/'false', 1/0) to 1/0/None."""
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("true", "1", "yes"):
        return 1
    if s in ("false", "0", "no", ""):
        return 0
    return None


def load_steinfels(b, limit):
    base = os.path.join(REPO, "priceData", "import", "steinfels", "prepared")
    files = sorted(glob.glob(os.path.join(base, "**", "results_*.xlsx"),
                             recursive=True))
    # results_316.xlsx (531 lots, an early OCR pass of the 04.05.2002
    # auction) duplicates load_steinfels_staging's "Steinfels_04.05.2002"
    # event (832 lots, same lots -- e.g. lot 1 "Valandraud" 1998 CHF 1850 in
    # both). The staging extraction is the more complete one; skip the
    # standalone file so the auction isn't double-counted.
    files = [f for f in files if os.path.basename(f) != "results_316.xlsx"]
    n = 0
    for f in files:
        wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
        b.set_source(f)
        if "Wines" not in wb.sheetnames:
            continue
        ws = wb["Wines"]
        aid = os.path.basename(f).replace(".xlsx", "").replace("results_", "")
        year = None
        # year from path (e.g. .../2002/results_315.xlsx)
        m = re.search(r"/prepared/(\d{4})/", f)
        if m:
            year = int(m.group(1))
        a_id = b.add_auction("steinfels", aid, aid,
                             f"{year}-01-01" if year else None, "CHF", "HAMMER")
        header = None
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i == 0:
                header = [str(c) if c is not None else "" for c in row]
                continue
            rec = dict(zip(header, row))
            # Most prepared/*.xlsx store the deciliter value directly under
            # "Unit"; 315/316 are the exception, with "Unit" holding the raw
            # label (e.g. "Flaschen") and "Unit_DL" the converted number.
            bottle_size_dl = (to_float(_v(rec, "Unit_DL"))
                               or to_float(_v(rec, "Unit")))
            b.add_lot(a_id, {
                "lot_no": str(_v(rec, "Lot")),
                "wine": _v(rec, "Wine"),
                "producer": _clean(_v(rec, "Producer")),
                "region": _clean(_v(rec, "Region")),
                "vintage": to_int(_v(rec, "Year")),
                "quantity": to_int(_v(rec, "Quantity")),
                "bottle_size_dl": bottle_size_dl,
                "hammer_price": to_float(_v(rec, "Price_CHF")),
                "price_basis": "HAMMER", "currency": "CHF",
            })
        n += 1
        if limit and n >= limit:
            break
    # The Alt-XLSX (2002-03) is numbered by sequential file number, not a
    # platform auction id; the API-JSON/historical-dump ids come from the
    # platform itself and run low enough to collide with it by pure
    # coincidence (see _load_weinauktion_json's aid_prefix docstring) --
    # both need the same prefix to stay in a namespace of their own.
    remaining = None if limit is None else max(0, limit - n)
    # `_load_weinauktion_json`/`_load_steinfels_resultfile_json`'s own
    # `if limit and n >= limit` treats 0 as falsy (unlimited), so a used-up
    # budget must skip the calls outright rather than pass 0 through (see
    # load_weinboerse).
    if remaining is None or remaining > 0:
        _load_weinauktion_json(b, "steinfels", remaining, aid_prefix="api-")
        _load_steinfels_resultfile_json(b, remaining)


# dl per bottle, by format word as the weinauktion platform's own lot
# ``description`` spells it (German/French/English mixed -- both houses on
# this platform write the same templated phrasing). "méthusalem" etc. have
# no Bordeaux-vs-Champagne ambiguity; "jeroboam" DOES (same split as
# christies' own ``secondary`` field) -- confirmed real archive check: 208
# of 218 jeroboam-format lots carry an explicit size (cl/Liter) right
# alongside the format word, so the explicit size (looked up first, below)
# resolves almost all of them, but the <5% bare-name residual needs the
# same disambiguation christies gets, not a silent Bordeaux-only default
# (senior-review finding, see ``_WA_AMBIGUOUS_FORMAT_KEYS`` and
# ``_weinauktion_parse_qty_size``'s own ``wine_text``/``_CHAMPAGNE_RE``
# handling below). This dict's own "jeroboam"/"jéroboam" entries stay at
# the Bordeaux value only as the regex-alternation placeholder that lets
# ``_WA_UNIT_ALT`` recognise the word at all -- the actual bare-name value
# for these two keys is computed by that heuristic instead, never read
# from here.
#
# Built from the canonical ``BOTTLE_FORMATS`` (wine_resolution/bottle.py)
# rather than hand-copied literals -- a second, independent copy of these
# values is exactly how this dict's own first draft got "jeroboam" wrong
# (45.0, the REHOBOAM value, instead of 50.0 -- caught by code review, not
# a guess). Only genuinely new spellings (German/French plurals, German
# "Flasche", alternate "Balthasar"/"Mathusalem" transliterations) and the
# jeroboam Bordeaux-convention exception (absent from BOTTLE_FORMATS for
# the same reason christies' own table excludes it -- see
# ``_CHRISTIES_JEROBOAM_DL_BORDEAUX``) are added on top.
_WA_FORMAT_DL = {
    "flasche": BOTTLE_FORMATS["FLASCHE"], "flaschen": BOTTLE_FORMATS["FLASCHEN"],
    "fl": BOTTLE_FORMATS["FL"],
    "bottle": BOTTLE_FORMATS["BOTTLE"], "bottles": BOTTLE_FORMATS["BOTTLES"],
    "magnum": BOTTLE_FORMATS["MAGNUM"], "magnums": BOTTLE_FORMATS["MAGNUMS"],
    "mg": BOTTLE_FORMATS["MG"],
    "doppelmagnum": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "doppelmagnums": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "double-magnum": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "double-magnums": BOTTLE_FORMATS["DOUBLEMAGNUM"],
    "halfbottle": BOTTLE_FORMATS["HALF"], "halfbottles": BOTTLE_FORMATS["HALF"],
    "jeroboam": 50.0, "jeroboams": 50.0, "jéroboam": 50.0, "jéroboams": 50.0,
    "imperial": BOTTLE_FORMATS["IMPERIALE"], "imperiale": BOTTLE_FORMATS["IMPERIALE"],
    "impérial": BOTTLE_FORMATS["IMPERIALE"], "impériale": BOTTLE_FORMATS["IMPERIALE"],
    "balthazar": BOTTLE_FORMATS["BALTHAZAR"], "balthazars": BOTTLE_FORMATS["BALTHAZAR"],
    "balthasar": BOTTLE_FORMATS["BALTHAZAR"], "balthasars": BOTTLE_FORMATS["BALTHAZAR"],
    "rehoboam": BOTTLE_FORMATS["REHOBOAM"],
    "methusalem": BOTTLE_FORMATS["METHUSELAH"],
    "methusalems": BOTTLE_FORMATS["METHUSELAH"],
    "mathusalem": BOTTLE_FORMATS["METHUSELAH"],
    "mathusalems": BOTTLE_FORMATS["METHUSELAH"],
    "méthusalem": BOTTLE_FORMATS["METHUSELAH"],
    "méthusalems": BOTTLE_FORMATS["METHUSELAH"],
    "methuselah": BOTTLE_FORMATS["METHUSELAH"],
    "salmanazar": BOTTLE_FORMATS["SALMANAZAR"],
    "nebukadnezar": BOTTLE_FORMATS["NEBUCHADNEZZAR"],
    "nebuchadnezzar": BOTTLE_FORMATS["NEBUCHADNEZZAR"],
    "melchior": BOTTLE_FORMATS["MELCHIOR"],
}
_WA_UNIT_ALT = "|".join(
    sorted((re.escape(k) for k in _WA_FORMAT_DL), key=len, reverse=True))
# Finding 4 (senior review, G0.7b round): the bare-name fallback below
# (no explicit cl/Liter size in the text at all) resolves EVERY other key
# to one single, universally fixed format size -- but "jeroboam" is the
# one key with a real Bordeaux(5l)/Champagne(3l) ambiguity (same split as
# christies' own ``_CHRISTIES_JEROBOAM_DL_BORDEAUX``), silently guessed
# here via the Bordeaux-convention default with zero real evidence for
# that specific lot. Flagged ``size_assumed=1`` downstream so this guess
# is never confused with a confirmed size by the forecast model -- same
# reused column/meaning as ``_assume_default_bottle_size``'s "no hint at
# all" default (build_wines.py), broadened to "the lot's own format word
# IS known, but which exact convention applies within it is guessed".
_WA_AMBIGUOUS_FORMAT_KEYS = frozenset({"jeroboam", "jéroboam"})
# Not a "bottle of wine" container at all -- a decorative decanter/carafe
# (often accompanying a limited-edition spirit lot). Confirmed real
# archive: every match is a genuine non-bottle item (e.g. "1 Muranoglas
# Dekanter 70cl OHK"), same spirit as christies' barrel/pièce/cigars check.
# "n?"/"s?" plural suffixes -- without them, "Karaffen" (German plural)
# and "Decanters" (English plural) fail the trailing \b (no boundary
# between a word char and a directly-attached plural letter).
_WA_NOT_BOTTLE_RE = re.compile(
    r"\b(Dekanter|Karaffen?|Decanters?)\b", re.I)
_WA_HALF_BOTTLE_RE = re.compile(r"\bhalf\s+bottles?\b", re.I)
_WA_DOUBLE_MAGNUM_RE = re.compile(r"\bdouble\s+magnums?\b", re.I)
_WA_MAIN_RE = re.compile(
    r"^(?P<n>\d+)\s+(?:(?P<fn>\d+)/(?P<fd>\d+)\s+)?"
    r"(?:(?P<presize>\d+(?:[.,]\d+)?)?\s*-?\s*"
    r"(?P<preunit>liters?|litres?|liter|lt|cl|ml|l)-?\s*)?"
    rf"(?P<unit>{_WA_UNIT_ALT})s?\b", re.I)
# Anchored (``^``), not a bare ``search`` -- the explicit size must be the
# very next token right after the unit word (e.g. "Flasche 70cl"), not just
# any cl/l-ish number anywhere later in the segment. Confirmed real bug:
# an unanchored search picked up an unrelated "2cl" in a damage/shipping
# note or a "1 Liter" olive-oil mention elsewhere in the same free text.
_WA_SIZE_RE = re.compile(
    r"^\s*-?\s*(?P<num>\d+(?:[.,]\d+)?)\s*-?\s*"
    r"(?P<unit2>liters?|litres?|liter|lt|cl|ml|l)\b", re.I)


def _wa_size_from_token(num, unit):
    unit = unit.lower()
    num = float(num.replace(",", ".")) if num else 1.0
    if unit == "cl":
        return num / 10.0
    if unit == "ml":
        return num / 100.0
    # A bare "Liter"/"Litre" with no leading digit means 1 litre.
    return num * 10.0


def _weinauktion_parse_qty_size(description, wine_text=None):
    """Extract ``(quantity, bottle_size_dl)`` from a weinauktion-platform
    lot's own ``description`` (e.g. ``"...4 50cl-Flaschen<BR>"``,
    ``"...1 Jéroboam 300cl OHK<BR>"``) -- a field the loader (both
    ``_load_weinauktion_json`` and ``_load_steinfels_resultfile_json``)
    previously kept around but never parsed for quantity, defaulting every
    such lot to QTY_ASSUMED/``size_assumed`` even though the true count
    and format are stated in plain text right there (confirmed real,
    surfaced by the user directly: "Steinfels liefert definitiv immer die
    Menge und den Preis pro lot" -- this was a gap, not a deliberate
    design choice).

    Returns ``None`` when nothing usable is found (empty description, or
    a phrasing this function doesn't recognise -- confirmed real
    residual, ~0.6% of non-empty descriptions: a bare "N Stück" with no
    format word, assorted "Set"/"Box"/"Kiste" multi-item lots, and a
    handful of exotic containers). The caller's existing QTY_ASSUMED
    default then applies unchanged, same as before this fix.

    Returns ``"MIXED"`` for a lot that isn't "N bottles of ONE thing":
    a decanter/carafe item (see ``_WA_NOT_BOTTLE_RE``), confirmed always
    either a decorative non-bottle item or part of a genuinely mixed
    assortment lot in the real archive.

    On success, returns ``(quantity, bottle_size_dl, size_assumed)`` --
    ``size_assumed`` is ``True`` only for the bare-jeroboam-name fallback
    (see ``_WA_AMBIGUOUS_FORMAT_KEYS``); every other resolution (explicit
    cl/Liter size, fraction modifier, or any other named format) is a
    confirmed size, not a guess.

    ``wine_text`` (optional: the lot's own wine/title text, separate
    from ``description``) feeds the same producer-name Champagne-house
    heuristic (``_CHAMPAGNE_RE``) christies' own jeroboam disambiguation
    already uses -- senior-review finding: this used to default straight
    to the Bordeaux convention with no producer check at all, even
    though the same signal is available in these lots' own wine text,
    giving the identical ambiguity meaningfully different accuracy
    depending on which loader happens to hit it.
    """
    desc = description or ""
    if not desc:
        return None
    if _WA_NOT_BOTTLE_RE.search(desc):
        return "MIXED"
    segs = re.split(r"<BR\s*/?>", desc, flags=re.I)
    segs = [re.sub(r"<[^>]+>", " ", s).strip() for s in segs]
    for seg in segs:
        if not seg:
            continue
        seg = _WA_HALF_BOTTLE_RE.sub("halfbottle", seg)
        seg = _WA_DOUBLE_MAGNUM_RE.sub("double-magnum", seg)
        m = _WA_MAIN_RE.match(seg)
        if not m:
            continue
        n = int(m["n"])
        assumed = False
        if m["fn"]:
            dl = (int(m["fn"]) / int(m["fd"])) * 10
        elif m["preunit"]:
            dl = _wa_size_from_token(m["presize"], m["preunit"])
        else:
            sm = _WA_SIZE_RE.match(seg[m.end():])
            if sm:
                dl = _wa_size_from_token(sm["num"], sm["unit2"])
            else:
                unit_key = m["unit"].lower().rstrip("s")
                if unit_key in _WA_AMBIGUOUS_FORMAT_KEYS:
                    dl = (_CHRISTIES_JEROBOAM_DL_CHAMPAGNE
                          if _CHAMPAGNE_RE.search(wine_text or "")
                          else _CHRISTIES_JEROBOAM_DL_BORDEAUX)
                    assumed = True
                else:
                    dl = _WA_FORMAT_DL.get(unit_key)
                    assumed = False
        if dl:
            return (n, dl, assumed)
    return None


def _load_steinfels_resultfile_json(b, limit):
    """Historical raw export of the weinauktion platform's own paginated
    API response (confirmed: 3,904 files, 2016-2026, e.g. "Auktion 408" --
    CHF 12% Kommission + CHF 10 Lotgebühr, matches docs/premium-policy.md).
    Same ``{"@related": {auctions, catalogs, parts}, "items": [...]}``
    shape ``load_weinboerse`` already handles for weinboerse's identical
    platform -- this is the steinfels-side fix for the same gap: steinfels
    looked "frozen since 2016" only because nothing ever read these files
    or the CI-fetched ones (see the x-api-version fix in
    ingest/fetchers/weinauktion.py), not because the house stopped
    running auctions (it is mid "eAuktion 125" as of 2026-11-01).

    Wine/vintage mapping deliberately stays as flat as the live fetcher's
    own ``_map_lot`` (ingest/fetchers/weinauktion.py) -- wine text + a
    vintage regex, not weinboerse's richer producer/OHK free-text parse --
    consistency with the live path matters more than per-house parsing
    depth there. ``quantity``/``bottle_size_dl`` are the one exception:
    see ``_weinauktion_parse_qty_size``.
    """
    files = _json_files("Steinfels", "**/Resultfile*.json")
    auctions, catalogs, parts = {}, {}, {}
    for f in files:
        rel = load_json(f).get("@related", {})
        for a in rel.get("auctions", []):
            auctions[a["id"]] = a
        for c in rel.get("catalogs", []):
            catalogs[c["id"]] = c
        for p in rel.get("parts", []):
            parts[p["id"]] = p
    part_to_auction = {
        pid: catalogs[p["auctionCatalogId"]]["auctionId"]
        for pid, p in parts.items() if p.get("auctionCatalogId") in catalogs
    }

    # Mirrors load_weinboerse: an auction the CI fetcher has already
    # written as its own "steinfels/<catalog_id>.json" ({auction, lots}
    # shape) wins over this frozen dump, so a future CI refetch of the
    # same catalog is not double-loaded on top of it.
    fetched_auction_ids = set()
    for f in _json_files("steinfels"):
        if os.path.basename(f).lower().startswith("resultfile"):
            continue
        cat_id = os.path.splitext(os.path.basename(f))[0]
        cat = catalogs.get(int(cat_id)) if cat_id.isdigit() else None
        if cat:
            fetched_auction_ids.add(cat["auctionId"])

    seen = set()
    auction_db_id = {}
    n = 0
    for f in files:
        d = load_json(f)
        b.set_source(f)
        for it in d.get("items", []):
            if limit and n >= limit:
                break
            key = (it.get("auctionCatalogPartId"), it.get("id"))
            if key in seen:
                continue
            seen.add(key)
            aid = part_to_auction.get(key[0])
            if aid in fetched_auction_ids:
                continue
            a = auctions.get(aid)
            if a is None:
                continue
            if aid not in auction_db_id:
                auction_db_id[aid] = b.add_auction(
                    "steinfels", f"api-{aid}", a.get("title"),
                    parse_date(a.get("startDate")),
                    a.get("currency") or "CHF", "HAMMER")
            a_id = auction_db_id[aid]

            text = _wb_strip_html(
                it.get("shortDescription") or it.get("description") or "")
            m = re.search(r"\b(19|20)\d{2}\b", text)
            sold = it.get("state") == "sold"
            # upperBasePrice==0.0 is a null sentinel, not a real CHF-0
            # estimate -- confirmed: it's exactly 0 for 26% of a random
            # sample, and on those same lots basePrice always equals
            # startingBid (no real estimate was ever entered, only a
            # starting bid), while recent auctions (e.g. "Auktion 408",
            # 2023) use both fields as a genuine low/high estimate range.
            # That evidence covers upperBasePrice only -- basePrice has no
            # equivalent sentinel pattern, so a genuine CHF-0 low estimate
            # is kept rather than squashed to None.
            estimate_low = to_float(it.get("basePrice"))
            estimate_high = to_float(it.get("upperBasePrice")) or None
            parsed_qty = _weinauktion_parse_qty_size(
                it.get("description"), text)
            quantity = bottle_size_dl = mixed_lot = size_assumed = None
            if parsed_qty == "MIXED":
                mixed_lot = 1
            elif parsed_qty is not None:
                quantity, bottle_size_dl, assumed = parsed_qty
                size_assumed = 1 if assumed else None
            b.add_lot(a_id, {
                "lot_no": str(it.get("number")),
                "source_lot_key": f"{key[0]}:{key[1]}",
                "wine": text or None,
                "vintage": to_int(m.group(0)) if m else None,
                "estimate_low": estimate_low,
                "estimate_high": estimate_high,
                "hammer_price": to_float(it.get("hammerPrice")),
                "sold": 1 if sold else 0,
                "price_basis": "HAMMER" if sold else "UNKNOWN",
                "currency": a.get("currency") or "CHF",
                "quantity": quantity,
                "bottle_size_dl": bottle_size_dl,
                "mixed_lot": mixed_lot,
                "description": it.get("description"),
                "size_assumed": size_assumed,
            })
            n += 1
        if limit and n >= limit:
            break


def load_steinfels_staging(b, limit):
    """Steinfels staging workbook (16-col normalized structure, 2 events)."""
    path = os.path.join(REPO, "data", "vinoStagingFileSteinfels.xlsx")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    b.set_source(path)
    n = 0
    for ws in wb.worksheets:
        if ws.title == "nonRecordLines":
            continue
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            continue
        header = [str(c) if c is not None else "" for c in all_rows[0]]
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", ws.title)
        date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
        event = None
        lots = []
        for row in all_rows[1:]:
            if _is_blank_row(row):
                continue
            rec = dict(zip(header, row))
            # See load_wermuth: a trailing "Total" row with a price but no
            # name/lot_no isn't a lot.
            if not str(_v(rec, "name") or "").strip():
                continue
            if event is None:
                ev = _v(rec, "eventIdentifier")
                if ev and str(ev).strip() not in ("", "null", "None"):
                    event = str(ev)
            lots.append(rec)
        a_id = b.add_auction("steinfels", event or ws.title, ws.title,
                             date, "CHF", "HAMMER")
        # The 04.05.2002 sheet has 57 lot numbers whose row is repeated
        # verbatim 11 or 12 times in the raw file itself (confirmed: one
        # worksheet, read once -- not a loader bug, a transcription
        # artifact in this staging workbook). Keep only the first
        # occurrence per (lot_no, wine, vintage, quantity, region, price).
        seen = set()
        deduped = []
        for rec in lots:
            key = (str(_v(rec, "providerOfferingId")), _v(rec, "name"),
                   to_int(_v(rec, "vintage")), to_int(_v(rec, "noOfBottles")),
                   _clean(_v(rec, "region")),
                   to_float(_v(rec, "realizedPrice")))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(rec)
        for rec in deduped:
            rp = _v(rec, "realizedPrice")
            b.add_lot(a_id, {
                "lot_no": str(_v(rec, "providerOfferingId")),
                "wine": _v(rec, "name"),
                "classification": _clean(_v(rec, "origin")),
                "region": _clean(_v(rec, "region")),
                "vintage": to_int(_v(rec, "vintage")),
                "quantity": to_int(_v(rec, "noOfBottles")),
                "bottle_size_dl": to_float(_v(rec, "deciliters")),
                "estimate_low": to_float(_v(rec, "priceMin")),
                "estimate_high": to_float(_v(rec, "priceMax")),
                "hammer_price": to_float(rp),
                "lot_date": _clean(_v(rec, "offeringDate")),
                "price_basis": "HAMMER", "currency": "CHF",
                "sold": 1 if rp not in (None, "", "null", "None", 0) else 0,
                "is_ohk": _to_bool(_v(rec, "isOHK")),
                "note": _clean(_v(rec, "note")),
            })
        n += 1
        if limit and n >= limit:
            break


_STEINFELS_LEGACY_HEADER_RE = re.compile(r"Produkt.*Zuschlag")
_STEINFELS_LEGACY_FOOTER_RE = re.compile(
    r"^(STEINFELS WEINAUKTIONEN|Ergebnisliste (Steinfels|Auktion)|Steinfels Auktionen,)")

# (auction_id, auction_date, path relative to the Steinfels archive folder)
# -- the house's traditional in-person numbered auction series, archived
# as one results PDF per auction and never read by any existing loader
# (``load_steinfels`` only reads the 2002-2003 prepared xlsx and the 2016+
# weinauktion-platform API dumps; this fills the 2004-2020 gap between
# them). Dates confirmed from the PDF's own header text (2004-2015 era,
# "Samstag/Sonntag, DD. Month YYYY") or, where the newer "Ergebnisliste
# Auktion NNN" header dropped the date, from the paired Katalog PDF's own
# "Samstag, DD.M.YYYY" line. Three auctions (372, 375, 376) had neither --
# confirmed instead from the immediately preceding auction's own Katalog,
# which always announces the next 1-2 planned dates ("Die nächsten
# Auktionen sind wie folgt geplant: Samstag, 14. Juni" for 372's date,
# found in 371's Katalog) -- primary-source-confirmed, not inferred from
# file-system metadata alone (metadata agreed, but was corroborating
# evidence, not the basis). 355's own header literally says "Sonntag,
# 14. März 2010" (a Sunday) while its filename says 13.03.2010 (the
# preceding Saturday, consistent with every other auction's exclusively-
# Saturday convention) -- kept the filename/Saturday date, treating the
# header text as the results-compilation date rather than the auction
# date; a real, checked source quirk, not a parsing bug.
#
# Two auctions in this same numbering series are deliberately NOT
# included here, both checked and found not worth the extra effort right
# now (same class of decision as the Sothebys/Koppe catalog deferral):
# - 371 (08.03.2014): its only "Resultate" file is a bare Lot-Nr/CHF price
#   grid with no wine names at all -- would need a join against its own
#   Lotliste_08032014.xlsx catalog, the same two-document-join problem as
#   Sothebys/Koppe, just for one auction instead of ~10/40.
# - 380 (11.06.2016): its "Resultate" folder (23 files) is not a results
#   table at all -- it's a browser screenshot-to-PDF capture of the
#   website's lot-search page, and the one checked in depth shows content
#   for a DIFFERENT auction (381) under the 380 filename, i.e. the
#   capture itself is unreliable, not just differently formatted.
# Auction 378 (21.11.2015) has a Katalog but genuinely no results file
# anywhere in the archive (checked) -- not recoverable, not a parser gap.
_STEINFELS_LEGACY_AUCTIONS = [
    ("325", "2004-03-06", "2004/325.pdf"),
    ("326", "2004-05-08", "2004/326.pdf"),
    ("327", "2004-06-26", "2004/327.pdf"),
    ("328", "2004-09-18", "2004/328.pdf"),
    ("329", "2004-11-20", "2004/329.pdf"),
    ("330", "2005-02-26", "2005/330.pdf"),
    ("331", "2005-04-23", "2005/331.pdf"),
    ("332", "2005-06-25", "2005/332.pdf"),
    ("333", "2005-09-17", "2005/333.pdf"),
    ("334", "2005-11-26", "2005/334.pdf"),
    ("335", "2006-02-18", "2006/335.pdf"),
    ("336", "2006-04-29", "2006/336.pdf"),
    ("337", "2006-06-24", "2006/337.pdf"),
    ("338", "2006-09-16", "2006/338.pdf"),
    ("339", "2006-11-25", "2006/339.pdf"),
    ("340", "2007-02-17", "2007/340.pdf"),
    ("341", "2007-04-23", "2007/341.pdf"),
    ("342", "2007-06-24", "2007/342.pdf"),
    ("343", "2007-09-08", "2007/343.pdf"),
    ("344", "2007-11-17", "2007/344.pdf"),
    ("345", "2008-02-16", "2008/345.pdf"),
    ("346", "2008-04-19", "2008/346.pdf"),
    ("347", "2008-06-29", "2008/347.pdf"),
    ("348", "2008-09-13", "2008/348.pdf"),
    ("349", "2008-11-22", "2008/349.pdf"),
    ("350", "2009-02-28", "2009/350.pdf"),
    ("351", "2009-04-25", "2009/351.pdf"),
    ("352", "2009-06-20", "2009/352.pdf"),
    ("353", "2009-09-19", "2009/353.pdf"),
    ("354", "2009-11-21", "2009/354_Resultate_21112009.pdf"),
    ("355", "2010-03-13", "2010/355_Resultate_13032010.pdf"),
    ("356", "2010-06-14", "2010/356_Resultate_14062010.pdf"),
    ("357", "2010-09-11", "2010/357_Resultate_11092010.pdf"),
    ("358", "2010-11-27", "2010/358_Resutate.pdf"),
    ("361", "2011-09-10", "2011/361_Resultate.pdf"),
    ("362", "2011-11-26", "2011/362_Resultate.pdf"),
    ("363", "2012-03-10", "2012/363_Resultate_2012310181914.pdf"),
    ("364", "2012-06-23", "2012/364_Resultate_2012623173212.pdf"),
    ("365", "2012-09-08", "2012/365_Resultate_20129817270.pdf"),
    ("366", "2012-11-24", "2012/366_Resultate_2012112418293.pdf"),
    ("367", "2013-03-09", "2013/367_Resultate_201339175049.pdf"),
    ("368", "2013-06-22", "2013/368_Resultate.pdf"),
    ("369", "2013-08-31", "2013/369_Resultate_2013831164220.pdf"),
    ("372", "2014-06-14", "2012/372_Resultate.pdf"),
    ("373", "2014-08-30", "2014/373_30082014_Resultate.pdf"),
    ("374", "2014-11-22", "2014/374_22112014_Resultate.pdf"),
    ("375", "2015-03-07", "2015/375_Resultate.pdf"),
    ("376", "2015-06-13", "2015/376_Resultate.pdf"),
    ("377", "2015-08-29", "2015/377_29082015_Resultate.pdf"),
    ("379", "2016-03-05", "2016/März/379_05032016_Resultate.pdf"),
    ("381", "2016-09-03", "2016/September/381_03092016_Resultate.pdf"),
    ("382", "2016-11-26", "2016/November/Ergebnis_382_471.pdf"),
    ("383", "2017-03-04", "2017/März/383_Ergebnisliste_481.pdf"),
    ("384", "2017-06-10", "2017/Juni/Ergebnis_384_491.pdf"),
    ("385", "2017-09-02", "2017/September/385_Ergebnis_501.pdf"),
    ("387", "2018-03-03", "2018/märz/387_Ergebnis_521.pdf"),
    ("388", "2018-06-09", "2018/Juni/Resultate_388_531.pdf.pdf"),
    ("389", "2018-09-01", "2018/September/389_Ergebnis_541.pdf.pdf"),
    ("391", "2019-03-02", "2019/März/391_Ergebnis_Liste_561.pdf"),
    ("392", "2019-06-08", "2019/Juni/392_Ergebnissliste1_561.pdf"),
    ("393", "2019-08-31", "2019/September/393_Ergebnis_571.pdf"),
    ("394", "2019-11-23", "2019/November/394_Ergebnisliste_581.pdf"),
    ("395", "2020-03-07", "2020/Maerz/395_Ergebnisliste_591.pdf"),
]


def _steinfels_legacy_pdf_rows(path):
    """Parse one Steinfels historical results PDF into
    ``(lot_no, name, menge_text, vintage_text, price_text)`` tuples.

    Column positions are derived fresh from each page's own repeated
    header line (``[Lot Nr.] Produkt [Gebiet] Menge Jahrgang Zuschlag``)
    rather than assumed fixed -- confirmed real: the header's rendered
    character offsets drift by a few columns between files AND between
    pages of the very same file (``pdftotext -layout`` approximates
    column widths from actual glyph widths, which varies with the
    longest line present on that specific page).

    Confirmed real, not fixable here: when a product name is as wide as
    or wider than the Produkt column's own budget, the SOURCE PDF itself
    (not this function's slicing, and not ``pdftotext``) has already
    truncated it at the content/glyph level -- e.g. auction 379's lot 14
    renders as "...Grand Cru Saint-Emili" with no "on" anywhere in the
    PDF's own text layer (checked directly with ``pdfplumber``'s word
    positions, not just this function's output). Affects the whole
    2004-2020 range, not only the older bare-numbered (2004-2008) files
    the first version of this comment called out -- there is no more
    text to recover for a lot hit by this, in any era.
    """
    out = subprocess.run(["pdftotext", "-layout", path, "-"],
                         capture_output=True, text=True, check=True).stdout
    # pdftotext prepends a page-break form-feed directly onto the next
    # page's first line, with no newline in between -- confirmed real bug
    # found while building this parser: that extra leading character
    # shifts the header's own apparent column offsets one character to
    # the right relative to the (unshifted) data lines below it on the
    # same page, silently misaligning every column slice for that whole
    # page if left in.
    out = out.replace("\x0c", "\n")
    cols = None
    rows = []
    for line in out.split("\n"):
        if not line.strip():
            continue
        if _STEINFELS_LEGACY_HEADER_RE.search(line):
            gebiet = line.find("Gebiet")
            cols = {
                "produkt": line.find("Produkt"),
                "gebiet": gebiet if gebiet >= 0 else None,
                "menge": line.find("Menge"),
                "jahr": line.find("Jahrgang"),
                "preis": line.find("Zuschlag"),
            }
            continue
        if cols is None or _STEINFELS_LEGACY_FOOTER_RE.match(line.strip()):
            continue
        lot_no = line[:cols["produkt"]].strip()
        if not re.match(r"^\d{1,5}$", lot_no):
            continue
        name_end = cols["gebiet"] if cols["gebiet"] else cols["menge"]
        name = line[cols["produkt"]:name_end].strip()
        menge = line[cols["menge"]:cols["jahr"]].strip()
        jahr = line[cols["jahr"]:cols["preis"]].strip()
        preis = line[cols["preis"]:].strip()
        rows.append((lot_no, name, menge, jahr, preis))
    return rows


def load_steinfels_legacy(b, limit):
    """Backfill of the Steinfels traditional-auction raw PDF archive,
    2004-2020 -- see ``_STEINFELS_LEGACY_AUCTIONS`` for per-auction
    provenance/dates and the two deliberately-excluded auctions.

    ``quantity``/``bottle_size_dl`` reuse ``_weinauktion_parse_qty_size``
    on the Menge column's own text (e.g. "12 Flaschen OHK") -- the same
    free-text format/convention the live weinauktion-platform loaders
    already parse, not a new ad-hoc parser.

    Price convention matches this session's Koppe/Pandolfini-legacy
    precedent: a literal "0" or blank Zuschlag means unsold/withdrawn,
    not a genuine CHF-0 hammer price.
    """
    base = os.path.join(ARCHIVE, "Steinfels")
    # Auction 379 is ALSO (incompletely) covered by load_steinfels_staging
    # under the very same auction_id "379" -- add_auction's INSERT OR
    # IGNORE collision means both loaders' lots land in the same auction
    # row, so the 464 lot_nos staging already inserted (of this auction's
    # real ~2062) must be skipped here, or they'd be duplicated. Checked:
    # no other auction in this list collides with an existing steinfels
    # auction_id (379 is the only one) -- a plain date-based dedup (the
    # pattern MunichWineCompany-legacy used) would have been WRONG here,
    # since 393 (2019-08-31) coincidentally shares its calendar date with
    # an unrelated small online "eAuktion 39" -- two genuinely different
    # real auctions, not a duplicate.
    existing_379 = {
        str(row[0]).lstrip("0") or "0" for row in b.conn.execute(
            "SELECT l.lot_no FROM lots l JOIN auctions a ON l.auction_id=a.id"
            " JOIN providers p ON a.provider_id=p.id"
            " WHERE p.name='steinfels' AND a.auction_id='379'")
    }
    n = 0
    for aid, date, rel in _STEINFELS_LEGACY_AUCTIONS:
        path = os.path.join(base, rel)
        if not os.path.exists(path):
            continue
        rows = _steinfels_legacy_pdf_rows(path)
        if not rows:
            continue
        a_id = b.add_auction("steinfels", aid, f"Steinfels Weinauktion {aid}",
                             date, "CHF", "HAMMER")
        skip = existing_379 if aid == "379" else frozenset()
        source_file = os.path.relpath(path, ARCHIVE)
        for lot_no, name, menge, jahr, preis in rows:
            if (lot_no.lstrip("0") or "0") in skip:
                continue
            qty = bottle_size_dl = mixed_lot = None
            # Confirmed real (senior-review finding): a lot spanning
            # several different wines/vintages is spelled out in the
            # Produkt text itself, e.g. "1975-1982 mixed" or "CHAMPAGNE
            # mixed" -- not caught by ``_weinauktion_parse_qty_size``'s
            # own (unrelated) decanter/carafe MIXED check, and without
            # this the whole year-range string would otherwise be stored
            # as if it were one single wine's name.
            if re.search(r"\bmixed\b", name, re.I):
                mixed_lot = 1
            parsed = _weinauktion_parse_qty_size(menge, name)
            if parsed == "MIXED":
                mixed_lot = 1
            elif parsed is not None:
                qty, bottle_size_dl, _assumed = parsed
            price_val = to_float(preis.replace("'", "").replace("’", "")) \
                if preis else None
            sold = 1 if price_val else 0
            b.add_lot(a_id, {
                "lot_no": lot_no,
                "wine": name or None,
                "vintage": to_int(jahr) if jahr else None,
                "quantity": qty,
                "bottle_size_dl": bottle_size_dl,
                "mixed_lot": mixed_lot,
                "hammer_price": price_val if price_val else None,
                "sold": sold,
                "price_basis": "HAMMER" if sold else None,
                "currency": "CHF",
                "source_file": source_file,
            })
            n += 1
        if limit and n >= limit:
            break


def _wermuth_xlsx_dates(conn):
    """Dates already covered by ``load_wermuth`` (the 42-sheet xlsx).

    ``load_wermuth_validated`` runs after ``load_wermuth`` in ``HOUSES``, so
    this reflects the xlsx import for the current build. The xlsx and the
    validatedOutput CSVs independently digitize the same real-world Wermuth
    auctions for 2014-12 through 2015-11 (confirmed: identical lot numbers,
    wine names and hammer prices under different auction_id spellings — the
    xlsx uses its own ``eventIdentifier`` column, the CSV loader uses the
    filename). Without this check both get loaded as separate auctions,
    silently duplicating ~3,500 lots.
    """
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT a.auction_date FROM auctions a"
        " JOIN providers p ON a.provider_id = p.id"
        " WHERE p.name = 'wermuth-sa'")}


def load_wermuth_validated(b, limit):
    """Wermuth validated CSV outputs (VinoImporter, 2014-2018, no header).

    Semicolon-separated, 10 or 11 columns. 11 columns carry an ``origin``
    (classification) at index 2; 10 columns put ``producer`` there (usually
    "null"). Filename encodes the event date: output_WermuthSA_DDMMYYYY.csv.

    Skips any date already covered by ``load_wermuth`` (see
    ``_wermuth_xlsx_dates``) — purely additive for the 2016-2018 events the
    xlsx doesn't have.
    """
    base = os.path.join(REPO, "VinoImporter", "validatedOutput")
    files = sorted(glob.glob(os.path.join(base, "output_WermuthSA_*.csv")))
    xlsx_dates = _wermuth_xlsx_dates(b.conn)
    n = skipped = unexpected_width = 0
    for f in files:
        m = re.search(r"(\d{2})(\d{2})(\d{4})", os.path.basename(f))
        date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
        if date is not None and date in xlsx_dates:
            skipped += 1
            continue
        event = os.path.basename(f).replace("output_WermuthSA_", "").replace(
            ".csv", "")
        with open(f, encoding="utf-8") as fh:
            rows = list(csv.reader(fh, delimiter=";"))
        if not rows:
            continue
        b.set_source(f)
        a_id = b.add_auction("wermuth-sa", event, event, date, "CHF", "HAMMER")
        for row in rows:
            # A trailing empty field ("...;340;") is a CSV artifact, not
            # a real 11th/12th column -- confirmed real case: two rows
            # (e.g. "Hermitage;Chave;2009;11;7.5;false;220;330;340;")
            # have exactly 10 meaningful fields plus one blank one, and
            # counting the blank toward the column count misread them as
            # an 11-column row (off=1), corrupting vintage/quantity/size/
            # hammer_price exactly like the bug below, just for a
            # different input shape. Strip trailing blanks before
            # counting; a genuinely-blank *leading/interior* field (e.g.
            # ``classification`` itself being "") is untouched, since
            # only the row's own length determines `off` either way.
            while row and row[-1] == "":
                row = row[:-1]
            if len(row) < 10:
                continue
            # The offset depends only on column COUNT, not on whether
            # column 2 happens to be filled: an 11-column row always
            # carries a column-2 value (origin, producer, or "null" with
            # the 3rd field holding region text instead -- all three
            # shapes seen live, see 0.4/Gate-G0 sample verification), so
            # vintage is always at index 4 for 11+ columns. The earlier
            # content-based check (`row[2]` non-empty) misdetected every
            # "column 2 empty, region in column 3" row as 10-column,
            # shifting vintage/quantity/bottle_size_dl AND the realized
            # price itself by one column (confirmed: 215 wermuth-sa rows,
            # e.g. hammer_price silently read from the estimate_high field).
            if len(row) not in (10, 11):
                # Only 10 and 11 (post-trim) have ever been observed live
                # -- a new width would silently reuse the off=0/off=1
                # mapping for a shape nobody has checked, reproducing
                # this same bug class for data this function has never
                # seen. Not fatal (an unseen house-export quirk
                # shouldn't abort the whole build), but loud, so it gets
                # noticed and verified against the real file.
                unexpected_width += 1
            off = 1 if len(row) >= 11 else 0
            rp = to_float(row[9 + off])
            b.add_lot(a_id, {
                "lot_no": str(row[0]),
                "wine": row[1],
                "classification": _clean(row[2]) if off else None,
                "vintage": to_int(row[3 + off]),
                "quantity": to_int(row[4 + off]),
                "bottle_size_dl": to_float(row[5 + off]),
                "is_ohk": _to_bool(row[6 + off]),
                "estimate_low": to_float(row[7 + off]),
                "estimate_high": to_float(row[8 + off]),
                "hammer_price": rp,
                "lot_date": date,
                "price_basis": "HAMMER", "currency": "CHF",
                "sold": 1 if rp not in (None, "", "null", "None", 0) else 0,
            })
        n += 1
        if limit and n >= limit:
            break
    if skipped:
        print(f"  wermuth-validated: skipped {skipped} file(s) already"
              f" covered by the xlsx import")
    if unexpected_width:
        print(f"WARN: wermuth-validated: {unexpected_width} row(s) with a"
              f" column count other than 10/11 (post-trim) -- verify the"
              f" off=0/off=1 mapping against the real file, see"
              f" load_wermuth_validated")


# --- Denz archive (Wermuth PDF/HTML catalogs+results, 2003-2026) ----------- #
#
# Despite the folder name "Denz", every file here is a Wermuth auction
# document -- "Wermuth_WZ-156.pdf", internal footer path ".../Wein/
# Wermuth/2003/WZ_156.html" -- loaded into the SAME "wermuth-sa" provider
# as load_wermuth/load_wermuth_validated above, not a new house.
#
# Two eras, forced by what actually survives in the archive:
# - ~2003-2011: a pre-sale catalog PDF (wine name/region as a STICKY
#   header shared by however many numbered lot lines follow, estimate
#   only) plus a SEPARATE results HTML table (lot number + price only,
#   no wine text at all) -- joined by lot/catalog number.
# - ~2012-2026: a single self-contained "*Resultate*.pdf": wine
#   description, estimate AND the realized price ("Zuschlag") in one row,
#   no join needed.
#
# Decades of ad-hoc filenames (two dozen+ distinct conventions observed,
# e.g. "280_Nachverkaufsliste.pdf", "WZ-255_14112015_Resultate_
# ManuallyImproved.pdf", "Resultate_Denz_Auktion_263.pdf") make a strict
# glob unreliable; files are classified by what their name CONTAINS
# ("resultat"/"ergebnisliste"/"nachverkauf", case-insensitive) rather
# than a fixed pattern. "Nachverkaufsliste" (after-sale list) is loaded
# alongside the main "Resultate" file for the same catalog, not instead
# of it -- it covers lots that didn't sell at the auction itself.
#
# Dates 2008-02-28 through 2018-03-13 (51 auctions) are already covered
# by the xlsx/CSV Wermuth sources above -- skipped by auction date, the
# same dedup pattern load_wermuth_validated uses against load_wermuth.

_WERMUTH_UNIT_DL = {
    "flasche": 7.5, "flaschen": 7.5,
    "magnumflasche": 15.0, "magnumflaschen": 15.0, "magnum": 15.0,
    "doppelmagnum": 30.0, "doppelmagnumflasche": 30.0,
    "jeroboam": 50.0, "jeroboamflasche": 50.0,
}
_WERMUTH_UNIT_PAT = (r"Dutzend\s+Flaschen|Flaschen?|Magnumflaschen?|Magnum|"
                     r"Doppelmagnum(?:flaschen?)?|Jeroboam(?:flaschen?)?")
_WERMUTH_RESULT_RE = re.compile(r"(?:SFr\.?|CHF)\s*([\d'’.,]+)\s*$",
                                re.IGNORECASE)
_WERMUTH_ESTIMATE_RE = re.compile(
    r"(?:Sfr\.?|CHF)\s*([\d'’.,]+)\s*-\s*([\d'’.,]+)\s*$", re.IGNORECASE)
_WERMUTH_PRO_UNIT_RE = re.compile(r"\bpro\s+\S+\s*$", re.IGNORECASE)
_WERMUTH_OHK_RE = re.compile(
    r",?\s*(?:in\s+)?(?:\d+er\s+)?\b(OHK|OC|MS)\b\.?\s*$", re.IGNORECASE)
_WERMUTH_VINTAGE_RE = re.compile(r",?\s*(\d{4})\s*$")
_WERMUTH_QTY_UNIT_RE = re.compile(
    # The bottle-size fraction (half-/eighth-bottles) appears both
    # space- and hyphen-joined to the unit word across this archive --
    # "12 3/8 Flaschen" and "12 3/8-Flaschen" are both real. Missing
    # either joiner here used to make the whole fraction fall through
    # unmatched, so the regex instead matched a bare "8 Flaschen" at the
    # tail (misreading the fraction's denominator as the quantity) and
    # left "12 3/" stuck in the wine/producer text.
    r"(\d+)\s*(?:(\d+)/(\d+)[\s-])?(" + _WERMUTH_UNIT_PAT + r")\s*,?\s*$",
    re.IGNORECASE)


def _wermuth_money(tok):
    return to_float(tok.replace("’", "").replace("'", ""))


def _wermuth_parse_tail(text):
    """Strip, right to left, whatever of '<wine desc> <qty> <unit>,
    <vintage>[, OHK] pro <X> Sfr. <low>-<high> SFr. <result>' is present.
    A catalog line has no result; an early-era line has no wine desc
    (it's a sticky header elsewhere) -- same parser handles both, each
    simply leaving its missing piece as None/empty."""
    m = _WERMUTH_RESULT_RE.search(text)
    hammer = None
    if m:
        hammer = _wermuth_money(m.group(1))
        text = text[:m.start()].strip()
    m = _WERMUTH_ESTIMATE_RE.search(text)
    est_low = est_high = None
    if m:
        est_low, est_high = _wermuth_money(m.group(1)), _wermuth_money(m.group(2))
        text = text[:m.start()].strip()
        if est_low is not None and est_high is not None and est_high < est_low:
            # A narrow PDF column truncates the high estimate's last
            # digit in the original source (confirmed: "Sfr. 2100-300"
            # is the literal text, not a parse error) -- not
            # recoverable, and a backwards range is worse than none.
            est_low = est_high = None
    m = _WERMUTH_PRO_UNIT_RE.search(text)
    if m:
        text = text[:m.start()].strip()
    is_ohk = False
    m = _WERMUTH_OHK_RE.search(text)
    if m:
        is_ohk = m.group(1).upper() in ("OHK", "OC")
        text = text[:m.start()].strip()
    vintage = None
    m = _WERMUTH_VINTAGE_RE.search(text)
    if m:
        vintage = int(m.group(1))
        text = text[:m.start()].strip()
    quantity = bottle_size_dl = None
    m = _WERMUTH_QTY_UNIT_RE.search(text)
    if m:
        quantity = int(m.group(1))
        if m.group(2):
            bottle_size_dl = (int(m.group(2)) / int(m.group(3))) * 10
        else:
            unit = m.group(4).lower()
            if "dutzend" in unit:
                quantity *= 12
                bottle_size_dl = 7.5
            else:
                bottle_size_dl = _WERMUTH_UNIT_DL.get(unit)
        text = text[:m.start()].strip()
    return (text.strip(), quantity, bottle_size_dl, vintage, is_ohk,
            est_low, est_high, hammer)


_WERMUTH_ESTATE_PREFIX = re.compile(
    r"^(Château|Chateau|Clos|Domaine|Weingut)\b", re.IGNORECASE)
# A Bordeaux classification rank ("5e grand cru classé", "cru bourgeois",
# "grand cru exceptionnel", a bare "3e grand" where the rest wrapped onto
# the PDF's next line and was lost) -- never a producer, even though it
# sits in the same trailing comma slot a real producer name would.
_WERMUTH_CLASSIFICATION_WORD = re.compile(
    r"grand\s+cru|cru\s+class|cru\s+bourgeois|cru\s+exceptionnel|^\d+e?r?\b",
    re.IGNORECASE)
_WERMUTH_TRAILING_TOTAL = re.compile(r"\s+Total$")
_WERMUTH_MIXLOT_PREFIX = re.compile(r"^Mix[-\s]?[Ll]ot\b", re.IGNORECASE)
# Usually "<wine>, <code>, <region>..." (comma before the code) -- but on
# some files the comma before the code is simply missing ("Château Rol
# Valentin                      AC/ MC, St. Em ilion, grand cru"),
# gluing the appellation code onto the end of the wine name itself.
_WERMUTH_EMBEDDED_CODE_RE = re.compile(
    r"\s+((?:AC|AOC|MO|DOCG?|VdT|IGT|DO)(?:\s*/\s*[A-Z]{1,6})?)\s*$")


def _wermuth_split_wine_desc(desc):
    """'Dom Pérignon, AC/MO, Champagne, Moët & Chandon' -> (wine, producer,
    region, classification); order confirmed on the source. A bare
    château name (no commas at all) has no separate producer given --
    the château itself is implicitly the producer."""
    desc = _WERMUTH_TRAILING_TOTAL.sub("", desc).strip()
    parts = [p.strip() for p in desc.split(",") if p.strip()]
    if parts:
        m = _WERMUTH_EMBEDDED_CODE_RE.search(parts[0])
        if m and len(parts[0][:m.start()].strip()) >= 3:
            code = re.sub(r"\s*/\s*", "/", m.group(1))
            parts[0] = parts[0][:m.start()].strip()
            parts.insert(1, code)
    wine = parts[0] if parts else None
    producer = parts[-1] if len(parts) >= 3 else None
    region = parts[-2] if len(parts) >= 3 else None
    classification = ", ".join(parts[1:-2]) if len(parts) >= 4 else None
    if producer and _WERMUTH_CLASSIFICATION_WORD.search(producer):
        classification = (f"{classification}, {producer}" if classification
                          else producer)
        producer = None
    if producer is None and wine and _WERMUTH_ESTATE_PREFIX.match(wine):
        producer = wine
    return wine, producer, region, classification


_WERMUTH_SKIP_LINE = re.compile(
    # "Seite"/"file:///"/"^WZ[-\s]"/"^\x0c": repeating page header/footer.
    # ".html": the SAME page-footer's very first occurrence has no
    # leading form-feed to anchor on (it's the top of the file, not a
    # page break) and no "file:///" prefix either on some PDFs -- just
    # the bare "<date>  <file>.html" -- so catch it by what never
    # otherwise appears in a wine line instead.
    # "<t[dr]>": one PDF's text layer is literally unrendered HTML
    # markup for a few lines (print-to-PDF artifact), not real text.
    r"^\s*$|Seite|file:///|^WZ[-\s]|^\x0c|\.html\b|</?t[dr]>")
_WERMUTH_HEADER2_RE = re.compile(
    r"^[A-Z]{1,6}(?:\s*/\s*[A-Z]{1,6})?,\s*(.+)$")


def _wermuth_parse_catalog_pdf(text):
    """Pre-sale catalog: a wine-name line, an optional '<code>, <region>
    [, <classification>][, <producer>]' line, then one or more numbered
    lot lines that inherit that sticky header until the next wine name."""
    wine = producer = region = classification = None
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _WERMUTH_SKIP_LINE.search(line):
            continue
        lot_m = re.match(r"^(\d+)\s+(.+)$", line)
        if lot_m:
            _rest, qty, dl, vintage, is_ohk, est_low, est_high, _ = (
                _wermuth_parse_tail(lot_m.group(2)))
            if qty is None:
                continue  # not actually a lot line (e.g. a page number)
            yield {
                "lot_no": lot_m.group(1), "wine": wine, "producer": producer,
                "region": region, "classification": classification,
                "quantity": qty, "bottle_size_dl": dl, "vintage": vintage,
                "is_ohk": is_ohk, "estimate_low": est_low,
                "estimate_high": est_high,
                "mixed_lot": (1 if wine and _WERMUTH_MIXLOT_PREFIX.match(wine)
                              else None),
            }
            continue
        h2 = _WERMUTH_HEADER2_RE.match(line)
        if h2:
            parts = [p.strip() for p in line.split(",") if p.strip()]
            region = parts[1] if len(parts) >= 2 else None
            producer = parts[-1] if len(parts) >= 3 else None
            classification = (", ".join(parts[2:-1])
                              if len(parts) >= 4 else None)
            if producer and _WERMUTH_CLASSIFICATION_WORD.search(producer):
                classification = (f"{classification}, {producer}"
                                  if classification else producer)
                producer = None
            if producer is None and wine and _WERMUTH_ESTATE_PREFIX.match(wine):
                producer = wine
            continue
        wine = _WERMUTH_TRAILING_TOTAL.sub("", line).strip()
        producer = region = classification = None
        if _WERMUTH_ESTATE_PREFIX.match(wine):
            producer = wine


def _wermuth_parse_result_pdf(text):
    """Self-contained ~2012+ result PDF: one fully-formed lot per line."""
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _WERMUTH_SKIP_LINE.search(line):
            continue
        lot_m = re.match(r"^(\d+)\s+(.+)$", line)
        if not lot_m:
            continue
        desc, qty, dl, vintage, is_ohk, est_low, est_high, hammer = (
            _wermuth_parse_tail(lot_m.group(2)))
        if qty is None or hammer is None or not desc:
            continue
        wine, producer, region, classification = _wermuth_split_wine_desc(desc)
        yield {
            "lot_no": lot_m.group(1), "wine": wine, "producer": producer,
            "region": region, "classification": classification,
            "quantity": qty, "bottle_size_dl": dl, "vintage": vintage,
            "is_ohk": is_ohk, "estimate_low": est_low,
            "estimate_high": est_high, "hammer_price": hammer,
            "mixed_lot": (1 if wine and _WERMUTH_MIXLOT_PREFIX.match(wine)
                          else None),
        }


# --- Denz/Wermuth result-PDF robust parser (v2) ----------------------------
#
# Confirmed real, severe data-loss bug in _wermuth_parse_result_pdf above:
# across most of WZ-256..297 (and much of 223..250), one of several
# per-file quirks -- a reversed currency/number order ("<range> <hammer>
# CHF" instead of "CHF <hammer>"), a bare "Fr."/"Fr" label instead of
# "SFr."/"CHF", or a per-lot "<wz> " line prefix that the lot-number
# regex above either fails to match at all or mis-swallows as the lot
# number itself -- collapses hundreds of real lots into 1-3 DB rows per
# auction (confirmed directly against the production DB: WZ-297 stored
# 1 lot of 870+ real priced ones). `pdftotext -raw`
# (unlike the `-layout` mode the rest of this file uses) also keeps
# each lot's own line intact instead of interleaving wrapped columns
# from adjacent lots -- confirmed the single biggest win, independent
# of all the quirks above. Used only as one candidate parse that
# load_denz_wermuth compares against the original above and keeps
# whichever recovers more distinct priced lots -- never the only
# attempt, so a file this can't improve on still loads exactly as it
# does today. Scoped to the ~2012+ self-contained result-PDF path
# only; _wermuth_pdf_text/_wermuth_parse_tail/the catalog+HTML path
# below are untouched.
#
# Known residual gaps, deliberately not chased further (verified
# against the xlsx/CSV digitizations and the master-branch lot-level
# diff -- hammer prices match in ~99.9%+ of cross-checked shared
# lots):
#  - A composite lot mixing two bottle formats in one line ("Total 7
#    Flaschen & 2 Magnumflaschen pro Lot") stores only the FIRST
#    format's quantity/bottle_size -- confirmed rare (~0.4% of lots),
#    pre-existing grammar limit, not something this pass's qty/vintage
#    rewrite introduced.
#  - A lot listing more than one vintage ("2005, 2006 pro Lot") stores
#    vintage=NULL rather than guessing one of them.
#  - WZ-260's "Resultate-Nachverkauf" addendum is correctly recognised
#    as the same auction already covered by the xlsx import (13032017,
#    98.9% (lot_no, hammer) overlap) and skipped whole -- but 6 of its
#    553 lots sold in the POST-sale window the xlsx's own digitization
#    doesn't reflect (it has them as unsold). Those 6 real late-sale
#    prices aren't stored anywhere; recovering them needs a lot-level
#    merge into an already-loaded auction, not attempted here.
# The currency label can precede the hammer value, trail it, or (most
# often) do neither -- all three confirmed real, so both sides are
# optional here.
_WERMUTH_RAW_HAMMER_TAIL_RE = re.compile(
    r"(?:CHF|S?Fr\.?)?\s*([\d'’.,]+\.\d{2})\s*(?:CHF|S?Fr\.?)?\s*$",
    re.IGNORECASE)
_WERMUTH_RAW_UNSOLD_TAIL_RE = re.compile(
    r"(?:CHF|S?Fr\.?)?\s*[-‐–]\s*(?:CHF|S?Fr\.?)?\s*$", re.IGNORECASE)
# The currency label before the estimate range is sometimes entirely
# absent -- a single trailing "CHF" after the hammer price then covers
# both the estimate and hammer columns (confirmed real on multiple
# files; some of those also drop the "pro <unit>" marker, so that
# can't be relied on as a substitute anchor either). Left unlabelled,
# it's just "<low>-<high>" wherever it falls in the tail.
_WERMUTH_RAW_ESTIMATE_RE = re.compile(
    r"(?:CHF|S?Fr\.?)?\s*([\d'’.,]+)\s*[-‐–]\s*([\d'’.,]+)\s*$", re.IGNORECASE)
# Counts complete decimal prices ("1'234.00", never used elsewhere in
# this tail -- a vintage is a bare 4-digit year, a "Niv." note has only
# one decimal) anywhere in the block, unanchored, to tell a clean
# one-lot block from one that silently swallowed a whole extra lot (a
# missed start inside it): a real lot has at most one (zero if
# unsold).
_WERMUTH_RAW_PRICE_COUNT_RE = re.compile(r"[\d'’.,]*\d\.\d{2}\b")
_WERMUTH_RAW_UNIT_WORD_RE = re.compile(
    r"^\d+\s*(?:\d+/\d+[\s-])?(Flasche|Flaschen|Magnum|Magnumflasche|"
    r"Doppelmagnum|Dutzend|Imperial|et)\b", re.IGNORECASE)
_WERMUTH_RAW_PAGE_HEADER_RE = re.compile(
    r"Bezeichnung.*Sch.tzung|Resultate Denz Auktion"
    r"|Ergebnisse\s+Weinauktion", re.IGNORECASE)
# An orphaned ordinal suffix ("er"/"ème"/"e") left at the very start of
# a block's description -- confirmed real on WZ-265 lots 257-261: the
# PDF wraps "1er grand cru classé" as "1er" at the end of the PREVIOUS
# physical line and "grand cru classé" at the start of the NEXT, but
# occasionally only the suffix survives there with the leading digit
# lost entirely. _WERMUTH_CLASSIFICATION_WORD's own "^\d+e?r?\b"
# alternative requires that digit, so it misses this -- and without
# a real wine name, _wermuth_split_wine_desc would otherwise store
# "er grand cru classé" itself as the wine.
_WERMUTH_RAW_ORPHAN_SUFFIX_RE = re.compile(r"^(?:er|ère|ème|e)\b")
# "N Dutzend x/y Flaschen" (a dozen of a fractional bottle size, e.g.
# half-bottles) is its own composite notation, confirmed real --
# _WERMUTH_QTY_UNIT_RE's single optional fraction group can't express
# BOTH the dozen multiplier AND the fraction at once.
_WERMUTH_RAW_DUTZEND_FRACTION_RE = re.compile(
    r"(\d+)\s+Dutzend\s+(\d+)/(\d+)[\s-]*Flaschen", re.IGNORECASE)
# Same quantity+unit grammar as _WERMUTH_QTY_UNIT_RE, but unanchored --
# see _wermuth_parse_raw_tail for why.
_WERMUTH_RAW_QTY_UNIT_RE = re.compile(
    r"(\d+)\s*(?:(\d+)/(\d+)[\s-])?(" + _WERMUTH_UNIT_PAT + r")\b",
    re.IGNORECASE)
# Review finding: confirmed real, legitimate pre-1900 vintages (old
# cognac/armagnac lots, VinoImporter/validatedOutput/output_WermuthSA_
# 14032015.csv:408-412 -- 1830, 1836 (x2), 1842, 1848) were silently
# lost entirely with a 19xx/20xx-only pattern (no match at all, not a
# wrong one) -- and, worse, a genuinely mixed-vintage lot naming BOTH
# an 18xx and a 19xx/20xx year (e.g. "1890, 1900") looked like a single
# unambiguous vintage below, since only the second year was ever seen
# by this pattern at all.
_WERMUTH_RAW_VINTAGE_RE = re.compile(r"\b(18\d{2}|19\d{2}|20\d{2})\b")
_WERMUTH_RAW_OHK_RE = re.compile(r"\b(OHK|OC|MS)\b", re.IGNORECASE)


def _wermuth_pdf_text_raw(pdf_path):
    out = subprocess.run(
        ["pdftotext", "-raw", "-enc", "UTF-8", pdf_path, "-"],
        capture_output=True, encoding="utf-8", check=True)
    # A page break is an inline form-feed character here, not its own
    # line -- left alone, the next page's repeating column header ends
    # up glued onto the end of whatever lot's price happened to fall
    # right before the page boundary.
    return out.stdout.replace("\x0c", "\n")


def _wermuth_raw_lot_blocks(text, wz):
    """Segment a -raw-mode result PDF into (lot_no, block_text) pairs.
    Real lot numbers are confirmed strictly consecutive bar occasional
    withdrawn lots -- tracking the expected next number and tolerating
    small forward gaps is what lets this reject wrapped continuation
    lines (quantities, descriptions) that also start with a digit."""
    lines = text.split("\n")
    prefix_re = re.compile(rf"^#?{re.escape(wz)}\s+")
    # Whether every lot line repeats the auction number as a literal
    # line prefix is a per-FILE convention, not per-line -- deciding it
    # line-by-line let a line whose real lot number happens to equal
    # the auction number itself (e.g. lot 287 in auction 287) be
    # misread as a prefixed line and swallowed.
    uses_prefix = any(
        re.match(rf"^#?{re.escape(wz)}\s+1(?:\s+\S|\s*$)", l.strip())
        for l in lines[:40])
    starts = []  # (line_idx, lot_no, first_line_rest)
    expected = 1
    for i, raw in enumerate(lines):
        line = raw.strip()
        if (not line or _WERMUTH_SKIP_LINE.search(line)
                or _WERMUTH_RAW_PAGE_HEADER_RE.search(line)):
            continue
        if uses_prefix:
            candidate, n_subs = prefix_re.subn("", line, count=1)
            # Review finding: a continuation line with no prefix of its
            # own (e.g. a wrapped "6 Flaschen, ..." quantity line) was
            # left UNCHANGED by prefix_re.sub, then still matched the
            # bare-digit lot-start regex below as if it carried a real
            # lot number -- the unit-word guard that would normally
            # catch it was (deliberately, for the OTHER branch) disabled
            # whenever uses_prefix is true. Confirmed real: this
            # advances `expected` past several genuine lot numbers,
            # which then fail the forward-gap check and get swallowed
            # into the wrong block. A file-wide "every lot line carries
            # the prefix" convention means a line that doesn't is never
            # a real lot start, full stop -- require it here instead of
            # falling through to the generic digit match.
            if n_subs == 0:
                continue
        else:
            candidate = line
            if _WERMUTH_RAW_UNIT_WORD_RE.match(candidate):
                continue
        # Not "\s+\S": a lot that repeats the exact same wine as the
        # one above it sometimes prints with NO wine name at all on its
        # own line ("265 257" alone, the name resuming on the next
        # physical line) -- a real "ditto" row, not a miss.
        m = re.match(r"^(\d+)(?:\s+(\S.*)|\s*$)", candidate)
        if not m:
            continue
        lot_no = int(m.group(1))
        if 0 <= lot_no - expected <= 20:
            # The lot number (and, for a prefixed file, the "<wz> "
            # ahead of it) must come off the first line here, not just
            # at detection time above -- otherwise it ends up baked
            # into the wine description text downstream.
            starts.append((i, lot_no, m.group(2) or ""))
            expected = lot_no + 1
    blocks = []
    for idx, (line_idx, lot_no, first_rest) in enumerate(starts):
        end_idx = starts[idx + 1][0] if idx + 1 < len(starts) else len(lines)
        rest_lines = [
            l.strip() for l in lines[line_idx + 1:end_idx] if l.strip()
            and not _WERMUTH_SKIP_LINE.search(l.strip())
            and not _WERMUTH_RAW_PAGE_HEADER_RE.search(l.strip())]
        block = " ".join([first_rest] + rest_lines) if first_rest else (
            " ".join(rest_lines))
        blocks.append((str(lot_no), block))
    return blocks


def _wermuth_parse_raw_tail(text):
    """Like _wermuth_parse_tail, but for -raw-mode result-PDF text: the
    hammer price's currency label can precede OR trail it ("CHF 480.00"
    and "480.00 CHF" both confirmed real), the label is sometimes a
    bare "Fr."/"Fr" instead of "SFr."/"CHF", and the estimate range's
    hyphen is sometimes a non-ASCII dash. Hammer/estimate/"pro <unit>"
    strip right to left as in _wermuth_parse_tail; quantity/vintage/OHK
    do NOT -- confirmed real (WZ-279 and others) that a trailing note
    after the vintage or OHK ("(Parker 99+)", "Niv. 5.5cm", a
    multi-vintage list) breaks _wermuth_parse_tail's own end-anchored
    OHK/vintage regexes, which then makes the qty match fail too and
    drops the whole lot. Finding the quantity+unit UNANCHORED and
    reading vintage/OHK from whatever follows it tolerates any such
    trailing note instead of requiring it to be absent."""
    m = _WERMUTH_RAW_HAMMER_TAIL_RE.search(text)
    hammer = None
    is_unsold = False
    if m:
        hammer = _wermuth_money(m.group(1))
        text = text[:m.start()].strip()
    else:
        m = _WERMUTH_RAW_UNSOLD_TAIL_RE.search(text)
        if m:
            is_unsold = True
            text = text[:m.start()].strip()
    m = _WERMUTH_RAW_ESTIMATE_RE.search(text)
    est_low = est_high = None
    if m:
        est_low = _wermuth_money(m.group(1))
        est_high = _wermuth_money(m.group(2))
        text = text[:m.start()].strip()
        if est_low is not None and est_high is not None and est_high < est_low:
            est_low = est_high = None
    m = _WERMUTH_PRO_UNIT_RE.search(text)
    if m:
        text = text[:m.start()].strip()
    quantity = bottle_size_dl = vintage = None
    is_ohk = False
    desc = text
    after = ""
    m = _WERMUTH_RAW_DUTZEND_FRACTION_RE.search(text)
    if m:
        quantity = int(m.group(1)) * 12
        bottle_size_dl = (int(m.group(2)) / int(m.group(3))) * 10
        desc, after = text[:m.start()], text[m.end():]
    else:
        m = _WERMUTH_RAW_QTY_UNIT_RE.search(text)
        if m:
            quantity = int(m.group(1))
            if m.group(2):
                bottle_size_dl = (int(m.group(2)) / int(m.group(3))) * 10
            else:
                unit = m.group(4).lower()
                if "dutzend" in unit:
                    quantity *= 12
                    bottle_size_dl = 7.5
                else:
                    bottle_size_dl = _WERMUTH_UNIT_DL.get(unit)
            desc, after = text[:m.start()], text[m.end():]
    if quantity is not None:
        vintages = {int(y) for y in _WERMUTH_RAW_VINTAGE_RE.findall(after)}
        if len(vintages) == 1:
            vintage = vintages.pop()
        om = _WERMUTH_RAW_OHK_RE.search(after)
        if om:
            is_ohk = om.group(1).upper() in ("OHK", "OC")
    return (desc.strip().rstrip(","), quantity, bottle_size_dl, vintage,
            is_ohk, est_low, est_high, hammer, is_unsold)


def _wermuth_parse_result_pdf_v2(text, wz):
    """Robust -raw-mode replacement for _wermuth_parse_result_pdf -- see
    the module comment above for why. A block whose own wine name is
    blank, or reduces to nothing but a trailing classification
    fragment ("grand cru classé", a bare ordinal rank), is NOT
    necessarily the same wine as the lot above -- confirmed real on
    WZ-265: lot 257's own estimate (2140-2700) doesn't match lot 255's
    Climens estimate (540-720) at all, it's a different wine whose
    name is lost to a DIFFERENT layout quirk. Safer to drop such a lot
    than guess wrong -- it stays residue, not a silently wrong price."""
    for lot_no, block in _wermuth_raw_lot_blocks(text, wz):
        if len(_WERMUTH_RAW_PRICE_COUNT_RE.findall(block)) > 1:
            # More than one complete decimal price in this block means
            # a lot start was missed somewhere inside it -- the tail
            # this would extract could easily belong to the WRONG lot.
            # Safer to drop the whole block than guess.
            continue
        (desc, qty, dl, vintage, is_ohk, est_low, est_high, hammer,
         is_unsold) = _wermuth_parse_raw_tail(block)
        if qty is None or (hammer is None and not is_unsold):
            continue
        if (not desc or _WERMUTH_CLASSIFICATION_WORD.match(desc)
                or _WERMUTH_RAW_ORPHAN_SUFFIX_RE.match(desc)):
            continue
        wine, producer, region, classification = (
            _wermuth_split_wine_desc(desc))
        if not wine:
            continue
        if hammer is None:
            continue  # unsold -- dropped by design, same as v1 above
        yield {
            "lot_no": lot_no, "wine": wine, "producer": producer,
            "region": region, "classification": classification,
            "quantity": qty, "bottle_size_dl": dl, "vintage": vintage,
            "is_ohk": is_ohk, "estimate_low": est_low,
            "estimate_high": est_high, "hammer_price": hammer,
            "mixed_lot": (1 if wine and _WERMUTH_MIXLOT_PREFIX.match(wine)
                          else None),
        }


def _wermuth_parse_results_html(html_text):
    """Early-era results table: Lot | Preis | Menge | Total -> {lot_no:
    hammer_price}, keyed off the lot-level Total (not the per-unit
    Preis)."""
    soup = BeautifulSoup(html_text, "html.parser")
    out = {}
    for tr in soup.find_all("tr")[1:]:
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if len(cells) < 4:
            continue
        total = to_float(cells[3])
        if total:
            out[cells[0]] = total
    return out


_GERMAN_MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "april": 4, "mai": 5, "juni": 6,
    "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11,
    "dezember": 12,
}
_WERMUTH_DATE_TEXT_RE = re.compile(
    r"\b(\d{1,2})\.\s*(Januar|Februar|März|April|Mai|Juni|Juli|August|"
    r"September|Oktober|November|Dezember)\s+(\d{4})\b", re.IGNORECASE)


def _wermuth_date_from_text(text):
    m = _WERMUTH_DATE_TEXT_RE.search(text)
    if not m:
        return None
    month = _GERMAN_MONTHS[m.group(2).lower()]
    return f"{int(m.group(3)):04d}-{month:02d}-{int(m.group(1)):02d}"


def _wermuth_date_from_filename(path):
    m = re.search(r"(\d{2})(\d{2})(\d{4})", os.path.basename(path))
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def _wermuth_catalog_number(path):
    name = os.path.basename(path)
    m = re.search(r"WZ[-_\s]?(\d+)", name, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"Auktion[-_\s]?(\d{2,3})(?=[-_\s.]|$)", name, re.IGNORECASE)
    if m:
        return m.group(1)
    # Not \b: "265_Resultate Web.pdf" has a digit run directly followed
    # by "_", and \w (which \b straddles) includes the underscore, so a
    # word-boundary assertion never holds there -- every bare-leading-
    # number filename ("261-Resultate.pdf", "280_Nachverkaufsliste.pdf")
    # silently failed to match and fell back to using the whole filename
    # as the catalog number instead, splitting one real auction across
    # two different auction_ids (one per filename convention).
    m = re.match(r"^(\d{2,3})(?=[-_\s.]|$)", name)
    return m.group(1) if m else None


def _wermuth_pdf_text(pdf_path):
    # -enc UTF-8 is not pdftotext's default -- without it, a PDF whose
    # internal font encoding isn't already UTF-8 comes out mis-decoded
    # (confirmed: "Côte" -> "CÃ´te" on some files, correct on others,
    # depending on that PDF's own font metadata).
    out = subprocess.run(
        ["pdftotext", "-layout", "-enc", "UTF-8", pdf_path, "-"],
        capture_output=True, encoding="utf-8", check=True)
    return out.stdout


def _wermuth_existing_lots_by_auction(conn):
    """{auction_id: {(lot_no, hammer_price), ...}} for every wermuth-sa
    auction loaded so far (the xlsx import and the validated CSVs, both
    of which run before load_denz_wermuth in HOUSES). A same-date match
    against _wermuth_xlsx_dates misses a sale resolved to the WRONG or
    a NULL date (confirmed real for several Denz result PDFs): this is
    the independent check that catches those by content instead --
    comparing a candidate's own (lot_no, hammer) pairs against each
    existing auction's, regardless of what date either one carries.
    """
    out = defaultdict(set)
    rows = conn.execute(
        "SELECT a.id, l.lot_no, l.hammer_price FROM lots l"
        " JOIN auctions a ON l.auction_id = a.id"
        " JOIN providers p ON a.provider_id = p.id"
        " WHERE p.name = 'wermuth-sa' AND l.hammer_price IS NOT NULL")
    for auction_id, lot_no, hammer in rows:
        out[auction_id].add((lot_no, hammer))
    return out


def _wermuth_is_already_loaded(lots, existing_by_auction):
    """True if `lots`' own (lot_no, hammer) pairs substantially overlap
    an auction already in the DB -- see
    _wermuth_existing_lots_by_auction for why this check exists
    alongside (not instead of) the date-based one.

    Review finding, confirmed real: `existing_by_auction` only ever
    holds priced (hammer_price IS NOT NULL) pairs -- an unsold lot in
    `lots` can therefore never appear in the intersection, yet used to
    still inflate the denominator below. A catalog with many unsold
    lots and only a few sold ones could match every one of those sold
    lots exactly and still fall under the 0.3 threshold purely because
    of how many unsold lots padded `pairs`, letting a genuine duplicate
    load. Restricting `pairs` to priced lots makes the ratio reflect
    only what the two sides can actually agree on."""
    pairs = {(lot["lot_no"], lot["hammer_price"]) for lot in lots
             if lot["hammer_price"] is not None}
    if not pairs:
        return False
    best = max(
        (len(pairs & existing) for existing in existing_by_auction.values()),
        default=0)
    return best / len(pairs) >= 0.3


def _wermuth_record_existing(existing_by_auction, a_id, lot_no, hammer):
    """Keeps existing_by_auction current as load_denz_wermuth inserts
    new auctions, so a later candidate compared against it in the SAME
    call sees this one too -- see the call sites below for why."""
    if hammer is not None:
        existing_by_auction[a_id].add((lot_no, hammer))


def load_denz_wermuth(b, limit):
    covered_dates = _wermuth_xlsx_dates(b.conn)  # all wermuth-sa dates so far
    existing_by_auction = _wermuth_existing_lots_by_auction(b.conn)
    base = os.path.join(ARCHIVE, "Denz")
    seen_hashes = set()
    processed_wz = set()
    n = 0
    for year_dir in sorted(glob.glob(os.path.join(base, "*"))):
        if not os.path.isdir(year_dir):
            continue
        files = sorted(glob.glob(os.path.join(year_dir, "**", "*.pdf"),
                                 recursive=True))
        htmls = sorted(glob.glob(os.path.join(year_dir, "**", "*.html"),
                                 recursive=True))
        result_pdfs = [f for f in files if re.search(
            r"resultat|ergebnisliste|nachverkauf", os.path.basename(f),
            re.IGNORECASE)]
        catalog_pdfs = [f for f in files if f not in result_pdfs]
        result_htmls = [f for f in htmls if re.search(
            r"resultat", os.path.basename(f), re.IGNORECASE)]
        # A self-contained result PDF (2012+) never prints the auction
        # date anywhere in its own text -- confirmed empirically, not
        # just a parse miss. Resolve the date from WHATEVER file shares
        # its catalog number, not just the one file that happens to
        # supply the lots: filename-date-bearing files ("WZ-264_
        # 13032018_Resultate.pdf") and bare ones ("264-Resultate.pdf",
        # no date anywhere) both exist for the same real auction, and
        # alphabetical sort can put either one first.
        files_by_wz = {}
        for f in files:
            fwz = _wermuth_catalog_number(f)
            if fwz:
                files_by_wz.setdefault(fwz, []).append(f)

        def _resolve_date(wz):
            # False positive below: files_by_wz is built by the for loop
            # above, not reassigned inside one; this closure is defined
            # once, not recreated per loop iteration.
            for cand in files_by_wz.get(wz, []):  # pylint: disable=cell-var-from-loop
                d = _wermuth_date_from_filename(cand)
                if d:
                    return d
            for cand in files_by_wz.get(wz, []):  # pylint: disable=cell-var-from-loop
                d = _wermuth_date_from_text(_wermuth_pdf_text(cand))
                if d:
                    return d
            return None

        # ~2012+: self-contained result PDFs. Decades of ad-hoc
        # re-exports mean the SAME auction often exists under 2-3
        # differently-named files (e.g. "WZ-265_05052018_Resultate.pdf"
        # and the separately re-published "265_Resultate Web.pdf"), and
        # occasionally under a short post-sale addendum alongside the
        # full one ("280_Nachverkaufsliste.pdf" next to its own
        # "280_Resultate.pdf") -- not caught by the exact-bytes hash
        # dedup below since the files genuinely aren't byte-identical.
        # Grouping by catalog number and trying every candidate file
        # with BOTH parsers (the original above and the more robust
        # -raw one, see its own module comment), keeping whichever
        # (file, parser) combination recovers the most distinct priced
        # lots, replaces the old "first file alphabetically wins" rule
        # -- which, for 280, meant the 19-lot addendum sorted first and
        # silently ate the whole auction.
        result_by_wz = {}
        for f in result_pdfs:
            wz = _wermuth_catalog_number(f) or os.path.basename(f)
            result_by_wz.setdefault(wz, []).append(f)
        for wz, candidates in sorted(result_by_wz.items()):
            if wz in processed_wz:
                continue
            best_lots = best_file = best_digest = None
            best_n = -1
            for f in candidates:
                with open(f, "rb") as fh:
                    digest = hashlib.sha256(fh.read()).hexdigest()
                for lots in (
                        list(_wermuth_parse_result_pdf(_wermuth_pdf_text(f))),
                        list(_wermuth_parse_result_pdf_v2(
                            _wermuth_pdf_text_raw(f), wz))):
                    n_priced = len({lot["lot_no"] for lot in lots})
                    if n_priced > best_n:
                        best_lots, best_file, best_digest, best_n = (
                            lots, f, digest, n_priced)
            if not best_lots or best_digest in seen_hashes:
                continue
            seen_hashes.add(best_digest)
            date = _resolve_date(wz)
            if date and date in covered_dates:
                continue
            if _wermuth_is_already_loaded(best_lots, existing_by_auction):
                continue
            processed_wz.add(wz)
            b.set_source(best_file)
            a_id = b.add_auction("wermuth-sa", f"denz-{wz}", f"WZ-{wz}",
                                 date, "CHF", "HAMMER")
            seen_lots = set()
            for lot in best_lots:
                if lot["lot_no"] in seen_lots:
                    continue
                seen_lots.add(lot["lot_no"])
                b.add_lot(a_id, {**lot, "price_basis": "HAMMER",
                                 "currency": "CHF", "sold": 1})
                # Review finding: existing_by_auction was a snapshot
                # taken once before this loop started and never updated
                # -- two differently-exported files for the SAME real
                # sale, filed under different (unresolved or mismatched)
                # WZ numbers, would both load in the same call, since
                # the second one's _wermuth_is_already_loaded check
                # below only ever saw the DB's state from BEFORE this
                # call, not this call's own just-inserted lots.
                _wermuth_record_existing(existing_by_auction, a_id,
                                         lot["lot_no"], lot.get("hammer_price"))
            n += 1
            if limit and n >= limit:
                return

        # ~2003-2011: catalog PDF + separate results HTML, joined by the
        # shared catalog (WZ) number. A catalog with no matching results
        # file is skipped -- no price data survives for it.
        for cat in catalog_pdfs:
            wz = _wermuth_catalog_number(cat)
            if wz is None or wz in processed_wz:
                continue
            html_match = next(
                (h for h in result_htmls
                 if _wermuth_catalog_number(h) == wz), None)
            if html_match is None:
                continue
            with open(cat, "rb") as fh:
                cat_raw = fh.read()
            digest = hashlib.sha256(cat_raw).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            cat_text = _wermuth_pdf_text(cat)
            lots = list(_wermuth_parse_catalog_pdf(cat_text))
            if not lots:
                continue
            date = _resolve_date(wz)
            if date and date in covered_dates:
                continue
            with open(html_match, encoding="utf-8", errors="replace") as fh:
                prices = _wermuth_parse_results_html(fh.read())
            priced_lots = [{**lot, "hammer_price": prices.get(lot["lot_no"])}
                           for lot in lots]
            # Review finding, confirmed real: unlike the result-PDF
            # loop above, this loop never ran its own candidate past
            # _wermuth_is_already_loaded at all -- not a staleness gap
            # introduced by that loop's own fix, a PRE-EXISTING one.
            # The date-based check just above misses a sale resolved to
            # the WRONG or a NULL date (the exact case
            # _wermuth_is_already_loaded exists for -- see its own
            # docstring); without this, a catalog+HTML pair filed under
            # a mismatched WZ number for a sale already loaded (by
            # either loop, this run or an earlier one) would still
            # double-load here.
            if _wermuth_is_already_loaded(priced_lots, existing_by_auction):
                continue
            processed_wz.add(wz)
            a_id = b.add_auction("wermuth-sa", f"denz-{wz}", f"WZ-{wz}",
                                 date, "CHF", "HAMMER")
            b.set_source(cat)
            seen_lots = set()
            for lot in priced_lots:
                if lot["lot_no"] in seen_lots:
                    continue
                seen_lots.add(lot["lot_no"])
                hammer = lot["hammer_price"]
                b.add_lot(a_id, {
                    **lot,
                    "price_basis": "HAMMER" if hammer else "UNKNOWN",
                    "currency": "CHF", "sold": 1 if hammer else 0,
                })
                # Same staleness fix as the result-PDF loop above --
                # keeps existing_by_auction current for any later
                # candidate compared against it in this same call.
                _wermuth_record_existing(existing_by_auction, a_id,
                                         lot["lot_no"], hammer)
            n += 1
            if limit and n >= limit:
                return


# --- Franz Wermuth Auktionen (franzwermuth.ch) ----------------------------- #
#
# Confirmed real: a separate, still fully active auction house from
# "Wermuth S.A." / Denz Weine above -- shares the "Wermuth" surname (the
# person) but is legally and operationally distinct (own domain, own
# auctioneer "Dr. Spengler & Partner AG"). Own provider, not merged with
# wermuth-sa.
#
# Results PDF layout: one line per lot, but confirmed real across the
# 2015-2023 archive that this house used at least three different
# column conventions over the years (not even cleanly chronological --
# collection 1 and collections 8+ already use the "modern" layout,
# while 3/5/6/7 in between still use an older one):
# - hammer price sometimes trails the lot line ("850,00 CHF"),
#   sometimes leads its own tail ("CHF 260,00", "CHF   1 840,00" --
#   the latter with a SPACE thousands separator, not period), and
#   sometimes has no "CHF" at all (a bare "1050");
# - vintage is sometimes its own column before the quantity, sometimes
#   baked into the wine name with no separator ("Château Figeac
#   1982"), and sometimes comma-joined right after the quantity+unit
#   ("6 Flaschen, 2002");
# - a long description makes pdftotext -layout wrap the tail starting
#   at the quantity/OHK/Lot-Dz. marker onto its own physical line
#   (confirmed: real lines 23/24 of the Collection 17 PDF), so a
#   logical row can span two physical lines;
# - the "Lot"/"Dz." per-unit-price marker is sometimes replaced
#   outright by a condition marker ("OC", confirmed real lots
#   127-132) instead of appearing alongside it;
# - an unsold lot's hammer is a literal "-", or the word "fehlt" for a
#   lot withdrawn after the catalog was printed (confirmed real, both
#   with and without a trailing "CHF" on that line).
#
# Given that spread, the row regex only anchors on the one thing every
# era agrees on -- "CHF <low>-<high>" for the estimate -- and treats
# everything before it as one "description+quantity+vintage" blob and
# everything after it as a free-form "hammer" tail, both torn apart by
# dedicated helpers below instead of a second fixed column pattern.

_FW_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s+CHF\s*([\d'.,]+)\s*-\s*([\d'.,]+)\s+(.*)$")
_FW_ROW_START_RE = re.compile(r"^\s*\d+\s+\S")
_FW_TRAILING_MARKER_RE = re.compile(
    r"\s*(?:pro\s+)?(?:Lot|Dz\.?|\d*er-?OHK|OHK|OC|MS)\s*$", re.IGNORECASE)
_FW_TRAILING_COMMA_VINTAGE_RE = re.compile(r",\s*(\d{4})\s*$")
_FW_TRAILING_VINTAGE_RE = re.compile(r"\b(\d{4})\s*$")
_FW_TRAILING_DIV_RE = re.compile(r"\bDiv\.\s*$", re.IGNORECASE)


def _fw_money(tok):
    """"1.050,00" -> 1050.0 (period = thousands, comma = decimal) and
    "1 840,00" -> 1840.0 (an older era's results PDFs use a SPACE as
    the thousands separator instead -- both confirmed real). Also
    confirmed real: Collection 16's hammer prices use an apostrophe
    thousands separator instead ("1'990 CHF"), the same convention
    Denz's own PDFs use -- stripped the same way _wermuth_money does,
    or to_float would ValueError on the leftover "'" and silently
    turn a real hammer price into None. A literal "-"/"fehlt"
    (unsold/withdrawn lot) has no digits left after cleanup and
    correctly falls through to_float's own None return."""
    cleaned = (tok.replace(" ", "").replace("'", "").replace("’", "")
               .replace(".", "").replace(",", "."))
    return to_float(cleaned)


def _fw_hammer_from_tail(tail):
    """The free-form text after "CHF <low>-<high>" on a row: strips
    any "CHF" token (confirmed real in both a leading "CHF 260,00" and
    a trailing "850,00 CHF" position) and parses whatever's left."""
    cleaned = re.sub(r"CHF", "", tail, flags=re.IGNORECASE).strip()
    return _fw_money(cleaned) if cleaned else None


def _fw_strip_trailing_markers(text):
    """Repeatedly strips a trailing "Lot"/"Dz."/OHK-ish token (in
    whatever order/combination the PDF actually prints them in --
    confirmed real combinations: "OHK Dz.", a bare "OC" standing in
    for the Lot/Dz. marker entirely, "12er-OHK" alone) until only the
    quantity+unit (and possibly vintage) text remains, tracking
    whether any OHK-equivalent marker was seen along the way."""
    is_ohk = False
    while True:
        m = _FW_TRAILING_MARKER_RE.search(text)
        if not m:
            break
        if "ohk" in m.group(0).lower() or "oc" in m.group(0).lower():
            is_ohk = True
        text = text[:m.start()].rstrip()
    return text, is_ohk


def _fw_split_middle_blob(blob):
    """Tears apart the "<desc> <qty+unit> [, <vintage>] [<vintage>]
    [OHK/Lot/Dz.]" blob into (description, vintage, quantity,
    bottle_size_dl, is_ohk) -- no fixed column order assumed, each
    piece is found and stripped from the right instead (mirroring
    _wermuth_parse_tail's approach for Denz's own equally
    inconsistent older-era catalogs)."""
    text, is_ohk = _fw_strip_trailing_markers(blob)
    vintage = None
    m = _FW_TRAILING_COMMA_VINTAGE_RE.search(text)
    if m:
        vintage = int(m.group(1))
        text = text[:m.start()].rstrip()
    quantity = bottle_size_dl = None
    qm = _WERMUTH_QTY_UNIT_RE.search(text)
    if qm:
        quantity = int(qm.group(1))
        if qm.group(2):
            bottle_size_dl = (int(qm.group(2)) / int(qm.group(3))) * 10
        else:
            unit = qm.group(4).lower()
            if "dutzend" in unit:
                quantity *= 12
                bottle_size_dl = 7.5
            else:
                bottle_size_dl = _WERMUTH_UNIT_DL.get(unit)
        text = text[:qm.start()].rstrip()
    if vintage is None:
        m = _FW_TRAILING_VINTAGE_RE.search(text)
        if m:
            vintage = int(m.group(1))
            text = text[:m.start()].rstrip()
        elif _FW_TRAILING_DIV_RE.search(text):
            text = _FW_TRAILING_DIV_RE.sub("", text).rstrip()
    desc = text.strip().rstrip(",").strip()
    return desc, vintage, quantity, bottle_size_dl, is_ohk


def _fw_parse_rows(text):
    lines = [l for l in text.splitlines() if l.strip()]
    merged = []
    for line in lines:
        if _FW_ROW_START_RE.match(line):
            merged.append(line)
        elif merged and not _FW_ROW_RE.match(merged[-1]):
            merged[-1] = merged[-1].rstrip() + " " + line.strip()
    rows = []
    for line in merged:
        m = _FW_ROW_RE.match(line)
        if not m:
            continue
        lot_no, middle, low, high, tail = m.groups()
        desc, vintage, quantity, bottle_size_dl, is_ohk = \
            _fw_split_middle_blob(middle)
        hammer_price = _fw_hammer_from_tail(tail)
        rows.append({
            "lot_no": lot_no, "wine": desc, "vintage": vintage,
            "quantity": quantity, "bottle_size_dl": bottle_size_dl,
            "is_ohk": is_ohk, "condition_text": middle.strip(),
            "price_basis": "HAMMER" if hammer_price is not None
            else "UNKNOWN",
            "estimate_low": _fw_money(low), "estimate_high": _fw_money(high),
            "hammer_price": hammer_price, "currency": "CHF",
        })
    return rows


# Confirmed real (Phase-2 audit, 2026-11-25): this one 2016 results file's
# own name carries no "Coll<n>" marker at all (unlike every other
# collection's results file), so _fw_collection_number below would
# otherwise return None and load_franzwermuth would silently skip it --
# 629 real, fully parseable lots with hammer prices were sitting unloaded
# in the archive for this reason alone. The site's own Archiv.html page
# explicitly labels this exact file "Collection 2 Ergebnisse (pdf)", and
# the date (23.4.2016) falls precisely between Collection 1 (confirmed
# "Collection1_Ergebnisliste.pdf") and Collection 3 (confirmed "Weinauktion
# ... (Collection 3)" in its own header text, 29.10.2016) in the house's
# normal semi-annual (spring/autumn) cadence -- not a coincidental guess.
_FW_COLLECTION_NUMBER_OVERRIDES = {
    "fjwermuth_23.4.2016_ergebnisliste.pdf": "2",
}


def _fw_collection_number(path):
    override = _FW_COLLECTION_NUMBER_OVERRIDES.get(
        os.path.basename(path).lower())
    if override:
        return override
    m = re.search(r"[Cc]oll(?:ection)?_?(\d+)", os.path.basename(path))
    return m.group(1) if m else None


def load_franzwermuth(b, limit):
    # The archive mixes pre-sale catalog PDFs in with the results PDFs
    # under the same tree (confirmed real: Collections 12/19 only have
    # a "..._Katalog.pdf", no results file at all) -- a catalog PDF
    # has no Zuschlag column, so _fw_parse_rows naturally returns no
    # rows for one; skipped before add_auction so it can't create a
    # phantom 0-lot auction. Some collections also have more than one
    # PDF (e.g. Collection 6's catalog AND its results PDF side by
    # side) -- processed_colls stops a second real-results file for an
    # already-loaded collection from double-counting its lots.
    n = 0
    processed_colls = set()
    for f in sorted(glob.glob(
            os.path.join(ARCHIVE, "FranzWermuth", "**", "*.pdf"),
            recursive=True)):
        coll = _fw_collection_number(f)
        if not coll or coll in processed_colls:
            continue
        text = _wermuth_pdf_text(f)
        rows = _fw_parse_rows(text)
        if not rows:
            continue
        processed_colls.add(coll)
        date = _wermuth_date_from_text(text)
        b.set_source(f)
        a_id = b.add_auction("franzwermuth", f"coll-{coll}",
                             f"Collection {coll}", date, "CHF", "HAMMER")
        for row in rows:
            b.add_lot(a_id, row)
        n += 1
        if limit and n >= limit:
            return


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

HOUSES = [
    ("baghera", load_baghera),
    ("bestwineauctions", load_bestwineauctions),
    ("ackerwines", load_ackerwines),
    ("brentwoodwine", load_brentwoodwine),
    ("hdh", load_hdh),
    ("winefields", load_winefields),
    ("besch-cannes", load_beschcannes),
    ("langtons", load_langtons),
    ("sothebys", load_sothebys),
    ("christies", load_christies),
    ("zacky", load_zacky),
    ("zacky-html", load_zacky_html),
    ("finarte", load_finarte),
    ("dorotheum", load_dorotheum),
    ("pandolfini", load_pandolfini),
    ("pandolfini-legacy", load_pandolfini_legacy),
    ("koppe", load_koppe),
    ("koppe-legacy", load_koppe_legacy),
    ("dobiaschofsky", load_dobiaschofsky),
    ("munich-wine-company", load_munich_wine_company),
    ("munich-wine-company-legacy", load_munich_wine_company_legacy),
    ("winebarrel", load_winebarrel),
    ("idealwine", load_idealwine),
    ("weinauktionator", load_weinauktionator),
    ("wermuth-sa", load_wermuth),
    ("wermuth-validated", load_wermuth_validated),
    ("denz-wermuth", load_denz_wermuth),
    ("franzwermuth", load_franzwermuth),
    ("steinfels", load_steinfels),
    ("steinfels-staging", load_steinfels_staging),
    ("steinfels-legacy", load_steinfels_legacy),
    ("weinboerse", load_weinboerse),
    ("weinboerse-legacy", load_weinboerse_legacy),
    ("sylvies-html", load_sylvies_html),
    ("sylvies-fetched", load_sylvies_fetched),
    ("sylvies-txt", load_sylvies_txt),
    ("whiskyauction", load_whiskyauction),
    ("crait-muller", load_craitmuller),
    ("vasari-auction", load_vasari_auction),
    ("maisons-laffitte", load_maisons_laffitte),
    ("art-richelieu", load_art_richelieu),
    ("aguttes", load_aguttes),
    ("astebolaffi", load_astebolaffi),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", type=str, default=None,
                    help="comma-separated house names to include")
    ap.add_argument("--skip-resolution", action="store_true",
                    help="load raw lots only, skip Stufe 2 resolution")
    args = ap.parse_args()

    if args.dry_run:
        conn = sqlite3.connect(":memory:")
        conn.execute("PRAGMA foreign_keys = ON")
        _build(conn, args)
        return

    lock_path = os.path.join(SCRIPT_DIR, ".wine-db-build.lock")
    lock_fd = _acquire_lock(lock_path)
    if lock_fd is None:
        print("Build already running (lock held).", file=sys.stderr)
        sys.exit(1)
    tmp_path = f"{DB_PATH}.tmp.{os.getpid()}"
    try:
        conn = sqlite3.connect(tmp_path)
        conn.execute("PRAGMA foreign_keys = ON")
        _build(conn, args)
        _validate_gates(conn)
        conn.commit()
        conn.close()
        os.replace(tmp_path, DB_PATH)
        print(f"published: {DB_PATH}")
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    finally:
        os.close(lock_fd)
        if os.path.exists(lock_path):
            os.remove(lock_path)


def _build(conn, args):
    conn.executescript(SCHEMA)
    b = Builder(conn)

    totals = {}
    houses = HOUSES
    if args.only:
        wanted = {h.strip() for h in args.only.split(",") if h.strip()}
        houses = [(n, f) for n, f in HOUSES if n in wanted]
    for name, fn in houses:
        before = conn.execute("SELECT count(*) FROM lots").fetchone()[0]
        try:
            fn(b, args.limit)
        except Exception as e:
            print(f"ERROR {name}: {type(e).__name__}: {e}", file=sys.stderr)
            raise
        after = conn.execute("SELECT count(*) FROM lots").fetchone()[0]
        totals[name] = after - before
        print(f"  {name:22} +{after - before} lots")

    na = conn.execute("SELECT count(*) FROM auctions").fetchone()[0]
    nl = conn.execute("SELECT count(*) FROM lots").fetchone()[0]
    np_ = conn.execute("SELECT count(*) FROM providers").fetchone()[0]
    print(f"\nproviders={np_} auctions={na} lots={nl}")

    _load_fx_rates(conn)
    _annotate_fx(conn)
    _apply_premium_policy(conn)
    _apply_tax(conn)
    _fill_lot_date(conn)
    _apply_fx_rates(conn)

    # _flag_cote_prices only joins auctions/providers on provider name, so
    # it doesn't need resolve_wines()'s output and can run unconditionally.
    _flag_cote_prices(conn)

    if not args.skip_resolution:
        from build_wines import run as resolve_wines
        resolve_wines(conn)
        # _fill_price_per_bottle depends on resolve_wines() having finalized
        # lot_kind (MIXED exclusion) and bottle_size_dl/quantity (0.4's
        # _parse_bottle_formats/_assume_default_bottle_size); with
        # --skip-resolution those never run, so lot_kind stays NULL
        # (MIXED lots would never be excluded) and bottle_size_dl/quantity
        # stay at their raw, un-resolved loader values.
        _fill_price_per_bottle(conn)
        # _flag_duplicate_lots must run AFTER _fill_price_per_bottle, not
        # before: _fill_price_per_bottle's own UPDATE writes ppb_flags
        # with a plain ``=``, replacing the column outright for every row
        # it touches (any row with a price). Confirmed by rebuilding with
        # it the other way round: DUP_CANDIDATE came out at 14395 total
        # (sylvies=1985) instead of the correct 23636 (sylvies=10994,
        # matching _check_duplicate_lot_numbers's own count on the same
        # final table state) -- _fill_price_per_bottle had silently wiped
        # out most of the DUP_CANDIDATE flags _flag_duplicate_lots had just
        # set, for every duplicate row that also carries a price. Running
        # it after means _append_ppb_flag's CASE-WHEN appends onto
        # whatever _fill_price_per_bottle already wrote instead of the
        # other way round. Also needs resolve_wines()'s cleaned fields
        # (wine/quantity/vintage_final) to match _check_duplicate_lot_
        # numbers's own result -- confirmed real gap on raw pre-resolution
        # columns for sylvies, see git history for the full writeup.
        _flag_duplicate_lots(conn)
        # _flag_price_outliers needs price_per_bottle_eur from this step.
        _flag_price_outliers(conn)
        # D8/D9 (price-prediction-plan.md): persist house offsets for
        # Stufe 1/2's models (forecast/data.py's house-adjusted `y`).
        # Must run here, not inside resolve_wines() -- confirmed real
        # bug: fit_provider_effects reads forecast_input, which also
        # needs price_per_bottle_eur (0.5) and the OUTLIER/DUP_CANDIDATE/
        # QTY_SUSPECT flags (0.6) that don't exist yet at the point
        # resolve_wines() runs (before this block); persisting there
        # wrote zero rows every time against the live DB, since
        # forecast_input was still entirely empty.
        _persist_provider_effects(conn)

    _record_build_metadata(conn)


from fetch_fx import FX_CACHE  # noqa: E402  (single default for cache dir)


def _load_fx_rates(conn, cache_dir=None):
    """Load cached EODHD rates (``fetch_fx.py``) into ``fx_rates``; offline.

    Every ``EUR<CCY>.json`` is validated (ISO date, finite positive rate,
    ticker matches filename); a malformed file aborts the build rather than
    silently producing wrong conversions. Returns the number of rows loaded.

    An EMPTY cache dir aborts the build too (2026-12-24 fix, confirmed real:
    this used to only ``print`` a WARN and return 0, leaving ``fx_rates``
    permanently empty and every non-EUR-priced lot -- practically all of
    Steinfels/Weinboerse/most international houses -- with no
    ``price_per_bottle_eur`` at all, ~1.3M lots on the live DB, 387k
    "priceable" instead of the ~1.43M this fixes it back to). That WARN sat
    unnoticed in CI's build log for as long as this mechanism has existed --
    FX_CACHE now defaults to a path INSIDE this repo (``fetch_fx.py``'s own
    comment), so a genuinely empty cache dir should not happen in a normal
    checkout; raising surfaces it immediately instead of risking a repeat."""
    cache_dir = cache_dir or FX_CACHE
    files = sorted(glob.glob(os.path.join(cache_dir, "EUR*.json")))
    if not files:
        raise ValueError(
            f"no FX cache in {cache_dir} (run data/fetch_fx.py, or check "
            "FX_CACHE_PATH/data/reference/fx/ -- an empty FX cache used to "
            "silently leave fx_rates empty, see this function's docstring)")
    conn.execute("DELETE FROM fx_rates")  # the cache is the source of truth
    loaded = 0
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            ccy = doc["currency"]
            if os.path.basename(path) != f"EUR{ccy}.json":
                raise ValueError(f"currency {ccy!r} does not match filename")
            if not doc["rows"]:
                raise ValueError("no rows")
            rows, seen = [], set()
            for d, rate in doc["rows"]:
                if datetime.date.fromisoformat(d).isoformat() != d:
                    raise ValueError(f"non-canonical date {d!r}")
                if d in seen:
                    raise ValueError(f"duplicate date {d}")
                seen.add(d)
                if (isinstance(rate, bool)
                        or not isinstance(rate, (int, float))
                        or not 0 < rate < 1e6):
                    raise ValueError(f"bad rate {rate!r} on {d}")
                rows.append((ccy, d, float(rate), doc.get("source", "EODHD")))
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise ValueError(f"{path}: {type(e).__name__}: {e}") from e
        conn.executemany(
            "INSERT INTO fx_rates(currency, date, per_eur, source)"
            " VALUES (?, ?, ?, ?)", rows)
        loaded += len(rows)
    return loaded


# Legal euro fix rates for pre-euro currencies (D3): 1 EUR = rate units.
# EUR itself (D16) belongs here too, not in the market-rate path below: it
# needs no lookup, and fixing it at 1.0 (rather than leaving it NULL) means
# stage 0.5's price_eur = price_ccy / fx_rate formula works uniformly for
# every currency with no EUR special case to forget.
_FX_FIX = {
    "NLG": 2.20371,
    "EUR": 1.0,
}


def _annotate_fx(conn):
    """Annotate historical currencies with their legal fix rate (D3).

    Raw currency is kept; ``fx_rate`` (units per 1 EUR) and
    ``fx_target_currency`` are stored so FX/arbitrage logic can convert.
    """
    for currency, rate in _FX_FIX.items():
        conn.execute(
            "UPDATE lots SET fx_rate = ?, fx_target_currency = 'EUR'"
            " WHERE currency = ?", (rate, currency))


def _apply_fx_rates(conn):
    """Annotate market currencies (whatever ``fetch_fx.CURRENCIES`` covers --
    AUD/USD/GBP/CHF/HKD/SGD/CNY/TWD as of 2026-11-05) with their historical
    EUR rate on ``lot_date`` (Issue #97). This function itself is
    currency-agnostic -- it loops over whatever currency/date rows are
    actually present in ``fx_rates``, so extending ``CURRENCIES`` and
    re-running ``fetch_fx.py`` is the only change needed to cover a new
    market currency; nothing here needs to change.

    ``fx_rates`` (loaded by ``_load_fx_rates`` from the EODHD cache) has one
    row per currency per *trading* day -- weekends/holidays have no row.
    For each lot, uses the nearest available rate on or before ``lot_date``
    (the standard FX convention: never a future rate) and records which
    date that rate actually came from in ``fx_rate_date``, since it can
    differ from ``lot_date`` itself. A lot dated before that currency's
    earliest cached rate (e.g. EURAUD only starts 2006-03-01, but langtons
    has AUD lots from the 1990s) gets no rate -- extrapolating backwards
    would be a guess, not a lookup. Symmetrically (2026-12-24 fix,
    `/code-review high` finding): a lot dated AFTER that currency's latest
    cached rate ALSO gets no rate, rather than silently reusing the most
    recent one no matter how stale -- `bisect_right` would otherwise happily
    return the cache's last entry for any later date, with nothing to ever
    flag it, since the lookup "succeeded". The cache is refreshed by hand
    (``fetch_fx.py``, see its own docstring), so its ``last_date`` lags
    behind today by however long it's been since the last refresh; without
    this bound, every lot dated after that silently drifts further from the
    real rate the longer the cache goes unrefreshed, with no signal telling
    anyone this is happening -- the exact kind of silent gap this whole
    function exists to flag instead of hide. Only currencies already in _FX_FIX
    (fixed legal rates, not market-quoted) are excluded; NLG is not in
    ``fx_rates`` at all, so the WHERE clause already leaves it alone.
    Must run after ``_fill_lot_date`` (so the auction-date fallback is
    already applied) and after ``_annotate_fx`` (so EUR/NLG already have
    their fixed ``fx_rate`` and are correctly excluded from the
    ``fx_status`` flagging below by the ``fx_rate IS NULL`` condition).

    D18 (2026-11-05, confirmed real): the 99% coverage AC in
    docs/price-prediction-plan.md §5/0.3 is not reachable -- live
    measurement came to 96.04%, almost entirely AUD lots dated before
    EODHD's AUD series starts (2006-03-01; langtons has AUD lots from the
    1990s) plus a few pre-1999-12-31 HKD ones and any currency
    ``fetch_fx.CURRENCIES`` doesn't cover yet (e.g. TWD until its cache is
    fetched). None of these are a lookup bug -- there is no rate to find.
    Rather than leave them silently NULL (guardrail G3: no silent
    unflagged gap), every remaining ``fx_rate IS NULL`` row with a known
    currency *and a* ``lot_date`` is marked ``fx_status='MISSING'``
    below, for ``forecast_input`` (0.7) to exclude or report on
    explicitly. Rows with a known currency but no ``lot_date`` at all
    (e.g. some zacky/dobiaschofsky/wermuth-sa/franzwermuth lots, where
    even the auction-date fallback in ``_fill_lot_date`` has nothing to
    fall back to) are a separate, pre-existing date gap -- there is no
    date to look a rate up against, so they are intentionally out of
    scope here, same as the AC in docs/price-prediction-plan.md §5/0.3
    ("jede Zeile mit `lot_date` und bekannter Währung").
    """
    by_currency = {}
    for currency, date, per_eur in conn.execute(
            "SELECT currency, date, per_eur FROM fx_rates ORDER BY currency, date"):
        by_currency.setdefault(currency, ([], []))
        dates, rates = by_currency[currency]
        dates.append(date)
        rates.append(per_eur)

    for currency, (dates, rates) in by_currency.items():
        updates = []
        for lot_id, lot_date in conn.execute(
                "SELECT id, lot_date FROM lots WHERE currency = ?"
                " AND lot_date IS NOT NULL AND fx_rate IS NULL", (currency,)):
            i = bisect.bisect_right(dates, lot_date) - 1
            if i >= 0 and lot_date <= dates[-1]:
                updates.append((rates[i], dates[i], lot_id))
        conn.executemany(
            "UPDATE lots SET fx_rate = ?, fx_target_currency = 'EUR',"
            " fx_rate_date = ? WHERE id = ?", updates)

    conn.execute(
        "UPDATE lots SET fx_status = 'MISSING' WHERE lot_date IS NOT NULL"
        " AND fx_rate IS NULL AND currency IS NOT NULL")


def _fill_price_per_bottle(conn):
    """0.5: ``price_per_bottle_eur`` = D1's target (brutto incl. buyer's
    premium, ohne MwSt, je 0.75l, in EUR) = ``realised_price / fx_rate``
    (EUR-ified, D16: fx_rate=1.0 for EUR already, so no special case) /
    ``quantity`` / (``bottle_size_dl`` / 7.5).

    Runs after ``resolve_wines()`` (called just before this in ``main()``)
    because ``bottle_size_dl``/``quantity`` can still change there (0.4's
    ``_parse_bottle_formats``/``_assume_default_bottle_size``) -- using
    their pre-resolution state here would silently compute against a
    since-overwritten value.

    ``quantity`` defaults to 1 (flag ``QTY_ASSUMED``) rather than being
    skipped when NULL, since "how many bottles" is knowable (1, by far
    the most common case) even when a loader didn't record it; 0
    (a data error -- a lot can't hold zero bottles) and >12 (likely a
    case/carton lot, not priced per bottle) are flagged ``QTY_SUSPECT``,
    but still computed when possible (except =0: can't divide by it) --
    ``forecast_input`` (0.7) decides whether to filter on the flag, not
    this function.

    Confirmed real: 7,544 of 7,546 lots with a hammer price but no
    computed ``realised_price`` are winebarrel, the one house with no
    entry in ``PREMIUM_POLICY`` at all -- there is no documented premium
    rate to derive one from, and guessing one would silently violate D1's
    premium-inclusive definition (G3), so these get ``NO_PREMIUM_POLICY``
    and no ``price_per_bottle_eur`` instead. A *different* lot can reach
    this same ``realised_price IS NULL`` branch with ``buyer_premium``
    already set by the loader itself (e.g. bestwineauctions/ackerwines
    pass both fields independently from source JSON; a VAT-text parse
    failure can leave ``total_price``/``realised_price`` NULL while
    ``buyer_premium`` is already known) -- that case is NOT a missing
    premium policy, so it gets its own ``NO_REALISED_PRICE`` flag instead
    of being mistaken for the ``NO_PREMIUM_POLICY`` case (or, before this
    fix, silently getting no flag at all -- a G3 violation this function
    otherwise exists to prevent).

    MIXED lots (``lot_kind='MIXED'``, set by ``_classify_lots`` in
    ``resolve_wines()``, which runs before this) are excluded from the
    price-per-bottle computation entirely (flag ``MIXED_LOT``): several
    distinct wines/sizes share one lot number, so dividing the lot's
    total price by one ``bottle_size_dl`` (real or
    ``_assume_default_bottle_size``'s 7.5dl default) would produce a
    fabricated, meaningless "per bottle" figure indistinguishable from a
    real single-wine price.

    Gate-G0 review fix: ``lot_kind='UNKNOWN'`` (a spirit mislabeled as
    wine, or a lot with no wine name at all -- never resolved to any
    ``wine_ref_id``, see ``_classify_lots``) is excluded the same way,
    flag ``UNKNOWN_LOT``. The original check (``lot_kind == 'MIXED'``)
    let UNKNOWN lots fall through into the normal computation below --
    306,722 rows in the live DB got a confident-looking, unflagged
    ``price_per_bottle_eur`` for a lot that was never even identified as
    a specific wine. ``forecast_input`` itself was never exposed to this
    (built on ``single_wine_prices``, which requires ``lot_kind=
    'SINGLE'``), but any other direct reader of ``lots`` was.

    ``bottle_size_dl <= 0`` (never produced by ``parse_dl``, which floors
    at 1, but several loaders pass a raw archive field straight through
    with no validation) is flagged ``SIZE_SUSPECT`` rather than divided
    by -- dividing by zero would otherwise crash the whole build, and a
    negative size would silently produce a negative price, violating this
    step's own "keine Werte <= 0" AC.

    A lot with no price information at all (``realised_price`` and
    ``hammer_price`` both NULL -- unsold or simply never priced) is left
    completely untouched: nothing to compute, and no flag is meaningful
    without a price question to flag. Rows where nothing could be
    computed and no flag applies either (e.g. the D18 FX gap --
    ``fx_status='MISSING'`` already explains those) are likewise not
    written at all, since every lot already starts with
    ``price_per_bottle_eur``/``ppb_flags`` NULL and writing NULL over NULL
    is a no-op.

    Review fix: ``fx_status`` is only ever set to ``'MISSING'`` when
    ``lot_date IS NOT NULL`` (D18, ``_apply_fx_rates`` -- a row with no
    ``lot_date`` at all is a separate date gap, deliberately out of scope
    for that flag). A priced lot with a known currency but no ``lot_date``
    (confirmed real, single_wine_prices scope: 3,060 wermuth-sa/
    franzwermuth lots in the live DB) therefore has ``fx_rate IS NULL``
    *and* ``fx_status IS NULL`` -- the
    "fx_status already explains those" assumption above does not hold for
    this case, and without a flag of its own here the row silently ends
    up with no ``price_per_bottle_eur`` and no explanation at all, a G3
    violation this function otherwise exists to prevent. Flagged
    ``NO_FX_RATE`` instead, but only when ``fx_status`` doesn't already
    cover it, so a D18 ``'MISSING'`` row isn't double-flagged."""
    updates = []
    for (lot_id, realised_price, _hammer_price, buyer_premium, quantity,
         bottle_size_dl, fx_rate, fx_status, lot_kind) in conn.execute(
            "SELECT id, realised_price, hammer_price, buyer_premium,"
            " quantity, bottle_size_dl, fx_rate, fx_status, lot_kind"
            " FROM lots"
            " WHERE realised_price IS NOT NULL OR hammer_price IS NOT NULL"):
        if lot_kind == "MIXED":
            updates.append((None, "MIXED_LOT", lot_id))
            continue
        if lot_kind == "UNKNOWN":
            updates.append((None, "UNKNOWN_LOT", lot_id))
            continue

        if realised_price is None:
            flag = ("NO_PREMIUM_POLICY" if buyer_premium is None
                     else "NO_REALISED_PRICE")
            updates.append((None, flag, lot_id))
            continue

        flags = []
        qty = quantity
        if qty is None:
            qty = 1
            flags.append("QTY_ASSUMED")
        elif qty <= 0:
            flags.append("QTY_SUSPECT")
        elif qty > 12:
            flags.append("QTY_SUSPECT")

        if bottle_size_dl is not None and bottle_size_dl <= 0:
            flags.append("SIZE_SUSPECT")

        # Confirmed real (single_wine_prices scope, re-verified after this
        # session's wermuth-sa/bottle-format fixes: ackerwines 56,600 of
        # 66,726 total): a lot can be marked sold=1 with hammer_price/
        # realised_price literally 0.0 --
        # not a donated/no-reserve lot (those are a genuine >0 price), but
        # a zero-value "sale" that would otherwise divide through to a
        # price_per_bottle_eur of exactly 0, violating this step's own
        # "keine Werte <= 0" AC. Flagged instead of computed; a deeper
        # per-house audit of why belongs in 0.6, not here.
        if realised_price <= 0:
            flags.append("ZERO_PRICE")

        if fx_rate is None and fx_status != "MISSING":
            flags.append("NO_FX_RATE")

        ppb = None
        if (fx_rate is not None and bottle_size_dl is not None
                and bottle_size_dl > 0 and qty > 0 and realised_price > 0):
            price_eur = realised_price / fx_rate
            ppb = price_eur / qty / (bottle_size_dl / 7.5)

        if ppb is None and not flags:
            continue
        updates.append((ppb, ",".join(flags) or None, lot_id))
    conn.executemany(
        "UPDATE lots SET price_per_bottle_eur=?, ppb_flags=? WHERE id=?",
        updates)


def _append_ppb_flag(conn, flag, lot_ids):
    """Shared helper for 0.6's two flagging passes below: appends ``flag``
    to each row's ``ppb_flags`` instead of overwriting it (a row may
    already carry a flag from ``_fill_price_per_bottle``), since nothing
    in 0.6 ever deletes or merges rows -- only marks them for
    ``forecast_input`` (0.7) to decide on."""
    conn.executemany(
        "UPDATE lots SET ppb_flags = CASE WHEN ppb_flags IS NULL THEN ?"
        " ELSE ppb_flags || ',' || ? END WHERE id = ?",
        [(flag, flag, lot_id) for lot_id in lot_ids])


def _flag_cote_prices(conn):
    """0.6/D11: idealwine's recorded price is a cote/valuation (the
    house's own market estimate read off its price-history page), not a
    competitive auction hammer price -- see ``PREMIUM_POLICY``'s own note
    just above, "are a cote/valuation price rather than an auction
    (idealwine)". Flagged ``price_kind='COTE'`` (a separate column, not
    ``ppb_flags`` -- this is a statement about what KIND of price it is,
    true regardless of whether a price_per_bottle_eur could be computed,
    not a reason a computation failed) so ``forecast_input`` (0.7) can
    exclude it from the auction-price series without confusing it with
    any other missing-data case."""
    conn.execute(
        "UPDATE lots SET price_kind = 'COTE' WHERE auction_id IN"
        " (SELECT a.id FROM auctions a JOIN providers p"
        " ON a.provider_id = p.id WHERE p.name = 'idealwine')")


def _flag_duplicate_lots(conn):
    """0.6 Dubletten: confirmed real risk live -- a wine-identity-based
    heuristic (same wine_ref_id/vintage/lot_date/price/provider) was
    tried first and produced false positives even tightened to an exact
    field match plus "loaded from a different source_file": a paginated
    auction (e.g. steinfels' per-auction ResultfileN.json pages) makes
    every lot's row look like it came from "a different source" than
    every other lot in the same sale, and two genuinely different lots
    (e.g. two single-bottle consignments of the same obscure wine,
    sold back-to-back for the same hammer in a thin market -- observed
    live, repeatedly, for langtons) are indistinguishable from a true
    duplicate under that key.

    Reuses the definition ``_check_duplicate_lot_numbers`` already
    validates instead: the SAME ``(auction_id, lot_no)`` with the SAME
    full content tuple appearing more than once. ``(auction_id, lot_no)``
    is already close to unique by itself (it's the house's own lot
    numbering within one sale); requiring the full content to match too
    makes a false positive practically impossible -- two independently
    real lots sharing a lot number AND wine AND vintage AND quantity AND
    region AND condition_text AND is_ohk AND hammer_price would be an
    extraordinary coincidence, not a believable alternative explanation.

    Keeps exactly one row per duplicate group untouched (the first by
    ``id``, an arbitrary but stable tie-break since the rows are
    content-identical anyway) and flags every other one
    ``ppb_flags += 'DUP_CANDIDATE'`` -- never deletes or merges rows."""
    seen = {}
    dup_lot_ids = []
    for (lot_id, auction_id, lot_no, wine, vintage, quantity, region, cond,
         ohk, hammer) in conn.execute(
            "SELECT id, auction_id, lot_no, wine,"
            " COALESCE(vintage_final, vintage), quantity, region,"
            " condition_text, is_ohk, hammer_price FROM lots"
            " WHERE lot_no IS NOT NULL ORDER BY id"):
        key = (auction_id, lot_no)
        content = (wine, vintage, quantity, region, cond, ohk, hammer)
        bucket = seen.setdefault(key, set())
        if content in bucket:
            dup_lot_ids.append(lot_id)
        else:
            bucket.add(content)
    _append_ppb_flag(conn, "DUP_CANDIDATE", dup_lot_ids)


def _flag_price_outliers(conn):
    """0.6 Ausreisser: robust z-score on ln(price_per_bottle_eur) within
    each (wine_ref_id, vintage) group -- the natural "same wine, should
    be in the same ballpark" comparison set. Uses the median and MAD
    (median absolute deviation, scaled by 0.6745 so it estimates a normal
    distribution's std dev) rather than mean/stddev specifically because
    those are themselves dragged around by the very outliers being
    looked for; |z| > 5 is flagged ``ppb_flags += 'OUTLIER'``.

    A group needs >= 5 observations before this is attempted at all --
    median/MAD on fewer points is noise, not a measurement, and with a
    MAD of exactly 0 (every price in the group identical) there is
    nothing to measure against (and dividing by it would crash), so that
    case is skipped too, not forced to a vacuous "everything is an
    outlier" result. Never deletes or merges rows -- the model (stage
    2+) decides what to do with a flagged row, not this step.

    Review fix: excludes ``price_kind='COTE'`` rows (``_flag_cote_prices``,
    D11, runs before this) from the comparison group entirely -- idealwine's
    cote/valuation price is not a competitive sale, so mixing it into the
    same (wine_ref_id, vintage) group as real hammer prices would pull the
    group's median/MAD toward the valuation level, either masking a genuine
    auction-price outlier or wrongly flagging a normal auction price purely
    because the comparison set was contaminated with a different kind of
    price that 0.7 is separately excluding from the series anyway.

    Gate-G0 review fix: reads from ``single_wine_prices`` (lot_kind=
    'SINGLE', ``vintage_status IN ('STRUCTURED','EXTRACTED')``) instead of
    raw ``lots``, and groups on ``vintage_final`` directly instead of
    ``COALESCE(vintage_final, vintage)``. The COALESCE fallback meant a row
    with an unreliable vintage (NV/MV/MISSING/AMBIGUOUS/CONFLICT/INVALID --
    ``vintage_final`` is NULL for exactly those, see
    ``wine_resolution/vintage.py``) still joined a comparison group keyed
    by its raw, unvetted ``vintage`` column, contaminating the very group
    ``forecast_input``'s own rows (all STRUCTURED/EXTRACTED) are judged
    against. Also excludes ``QTY_SUSPECT`` rows (quantity<=0 or >12, likely
    a case/mixed lot still priced as a single bottle) from the group the
    same way COTE already was: a bulk-lot price is a different economics,
    not a comparable single-bottle sale."""
    rows = conn.execute(
        "SELECT id, wine_ref_id, vintage_final,"
        " price_per_bottle_eur FROM single_wine_prices"
        " WHERE price_per_bottle_eur IS NOT NULL"
        " AND price_kind IS NULL"
        " AND (ppb_flags IS NULL OR instr(ppb_flags, 'QTY_SUSPECT') = 0)")
    _append_ppb_flag(conn, "OUTLIER", list(_outlier_lot_ids(rows)))


def _outlier_lot_ids(rows):
    """Core median/MAD test from ``_flag_price_outliers`` above, pulled
    out as a pure function (no DB access) of an iterable of
    ``(lot_id, wine_ref_id, vintage, price)`` rows -- reused by
    ``forecast/eval.py``'s ``_origin_outlier_lot_ids`` (Copilot review
    2026-11-11, Finding B) to recompute the SAME test restricted to
    pre-origin data only, rather than duplicating the median/MAD logic.
    Returns the set of flagged lot_ids; see ``_flag_price_outliers``
    for every threshold's rationale."""
    groups = {}
    for lot_id, wine_ref_id, vintage, price in rows:
        groups.setdefault((wine_ref_id, vintage), []).append((lot_id, price))

    flagged = set()
    for group_rows in groups.values():
        if len(group_rows) < 5:
            continue
        logs = [math.log(price) for _, price in group_rows]
        med = statistics.median(logs)
        mad = statistics.median([abs(x - med) for x in logs])
        if mad == 0:
            continue
        for (lot_id, _), lx in zip(group_rows, logs):
            if abs(0.6745 * (lx - med) / mad) > 5:
                flagged.add(lot_id)
    return flagged


# Buyer's premium policy per house. ``rate`` = flat premium fraction of the
# hammer; ``fees`` = flat per-lot fee in the house currency.
#
# Approximation (documented, not exact): tiered rates are flattened to their
# first tier, and time-varying rates (langtons 16.5%->18%, winefields
# 22%->24%) use the current rate for all lots — a temporal policy would be a
# follow-up. Houses not listed: include the premium in their recorded price
# (pandolfini, zacky, hdh), are a cote/valuation price rather than an auction
# (idealwine), or are a consignment service with a seller-side fee rather than
# a buyer's premium (winebarrel). Source: docs/premium-policy.md.
PREMIUM_POLICY = {
    "sothebys": {"rate": 0.25},
    "langtons": {"rate": 0.18},
    "dorotheum": {"rate": 0.25},
    "winefields": {"rate": 0.24},
    "baghera": {"rate": 0.22},
    "steinfels": {"rate": 0.12, "fees": 10.0},
    "finarte": {"rate": 0.23},
    "weinboerse": {"rate": 0.15, "fees": 10.0},
    "koppe": {"rate": 0.10, "fees": 5.0},
    "weinauktionator": {"rate": 0.15},
    "dobiaschofsky": {"rate": 0.25},
    "wermuth-sa": {"rate": 0.10, "fees": 8.0},
    "besch-cannes": {"rate": 0.24},
    "munich-wine-company": {"rate": 0.15, "fees": 5.0},
    "sylvies": {"rate": 0.20},
    # franzwermuth's own Auktionsbedingungen.pdf: "ein einheitliches
    # Aufgeld von 9 %" + a flat CHF 8.00 "Abwicklungsgebühr" per lot.
    "franzwermuth": {"rate": 0.09, "fees": 8.0},
    # whisky.auction's own /our-fees page, "Buyers Fees > Commission fee":
    # "15% (+VAT) of the hammer price" -- flat, no tiering and no wine/
    # whisky split (confirmed: the tiered table on that page is the
    # SELLER's commission, not this). The one-off GBP 5 buyer registration
    # fee is account-level, not per-lot, so no `fees` entry here. VAT is
    # destination-dependent (charged on UK-domestic orders only, per the
    # same page) with no single numeric rate to derive, same as sylvies --
    # left untracked rather than guessed.
    "whiskyauction": {"rate": 0.15},
    # crait-muller / vasari-auction / maisons-laffitte / art-richelieu
    # (the 4 Drouot-template houses) are deliberately NOT here:
    # _load_drouot_template_json applies each sale's OWN buyer's-premium
    # rate directly (read off that sale's catalogue page), since this
    # template quotes it per sale, not fixed site-wide.
}


def _apply_premium_policy(conn):
    """Derive buyer_premium/fees/total_price from the per-house premium policy.

    Applies only to hammer-price lots that do not already carry an observed
    buyer_premium. Marks ``price_source = DERIVED`` (hammer is OBSERVED).
    """
    for provider, policy in PREMIUM_POLICY.items():
        rate = policy["rate"]
        fees = policy.get("fees")
        conn.execute(
            "UPDATE lots SET"
            " buyer_premium = ROUND(hammer_price * ?, 2),"
            " realised_price = ROUND(hammer_price * (1 + ?), 2),"
            " fees = ?,"
            " total_price = ROUND(hammer_price * (1 + ?) + COALESCE(?, 0), 2),"
            " price_source = 'DERIVED'"
            " WHERE hammer_price IS NOT NULL AND buyer_premium IS NULL"
            " AND price_basis = 'HAMMER'"
            " AND auction_id IN (SELECT id FROM auctions WHERE provider_id ="
            " (SELECT id FROM providers WHERE name = ?))",
            (rate, rate, fees, rate, fees, provider))


_DMY_DATE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")


def _normalize_lot_date(conn):
    """Rewrite ``dd.mm.yyyy`` lot dates to ISO ``yyyy-mm-dd``.

    Some fetchers (steinfels) emit German-formatted dates; string min/max and
    time-series work need a single ISO format. Unparseable values (e.g.
    31.02.2020) are left untouched and counted. One scan of ``lots`` (no index
    on lot_date). Returns ``(converted, invalid)``.
    """
    mapping = {}
    for (raw,) in conn.execute(
            "SELECT DISTINCT lot_date FROM lots WHERE lot_date LIKE '__.__.____'"
    ).fetchall():
        m = _DMY_DATE.match(raw)
        try:
            mapping[raw] = datetime.date(int(m.group(3)), int(m.group(2)),
                                         int(m.group(1))).isoformat()
        except (AttributeError, ValueError):
            pass
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS dmy_map("
                 "raw TEXT PRIMARY KEY, iso TEXT NOT NULL)")
    conn.execute("DELETE FROM dmy_map")
    conn.executemany("INSERT INTO dmy_map VALUES (?, ?)", mapping.items())
    converted = conn.execute(
        "UPDATE lots SET lot_date = (SELECT iso FROM dmy_map WHERE raw = lot_date)"
        " WHERE lot_date IN (SELECT raw FROM dmy_map)").rowcount
    conn.execute("DROP TABLE dmy_map")
    invalid = conn.execute(
        "SELECT COUNT(*) FROM lots WHERE lot_date LIKE '__.__.____'"
    ).fetchone()[0]
    if invalid:
        print(f"WARN: {invalid} lots with unparseable dd.mm.yyyy lot_date")
    return converted, invalid


def _fill_lot_date(conn):
    """Normalize lot_date to ISO, then backfill from auctions.auction_date (D3).

    Only fills NULL lot_date; existing values are never overwritten (apart
    from the format normalization above).
    """
    _normalize_lot_date(conn)
    conn.execute(
        "UPDATE lots SET lot_date ="
        " (SELECT auction_date FROM auctions WHERE auctions.id = lots.auction_id)"
        " WHERE lot_date IS NULL")


# VAT/USt on the buyer's premium for houses with a clearly documented legal
# rate. ``tax_amount`` is derived as a fraction of the buyer's premium (not the
# hammer). Houses whose premium already includes VAT (finarte, besch-cannes,
# dorotheum, baghera) or whose rate is not numerically documented (sothebys,
# langtons, christies, sylvies -- VAT is destination-dependent) are
# intentionally absent.
TAX_POLICY = {
    "winefields": 0.21,
    "steinfels": 0.081,
    "weinboerse": 0.081,
    "wermuth-sa": 0.081,
    "dobiaschofsky": 0.081,
    "koppe": 0.19,
    "weinauktionator": 0.19,
    "munich-wine-company": 0.19,
    # franzwermuth's own terms PDF says "8 %", but that figure reads as
    # a stale pre-2024 printing -- wermuth-sa (same CH jurisdiction) is
    # already correctly 0.081, so using the current real rate here too
    # rather than the PDF's unverified wording.
    "franzwermuth": 0.081,
}


def _apply_tax(conn):
    """Derive tax_amount (VAT/USt on the buyer's premium) per TAX_POLICY.

    Applies only to lots that already carry a buyer_premium (derived by
    ``_apply_premium_policy`` or observed). ``total_price`` is extended by the
    tax amount: total_price = realised + fees + tax.
    """
    for provider, rate in TAX_POLICY.items():
        conn.execute(
            "UPDATE lots SET"
            " tax_amount = ROUND(buyer_premium * ?, 2),"
            " total_price = total_price + ROUND(buyer_premium * ?, 2)"
            " WHERE buyer_premium IS NOT NULL"
            " AND auction_id IN (SELECT id FROM auctions WHERE provider_id ="
            " (SELECT id FROM providers WHERE name = ?))",
            (rate, rate, provider))


def _acquire_lock(lock_path):
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        return fd
    except FileExistsError:
        return None


def _validate_gates(conn):
    problems = []
    ic = conn.execute("PRAGMA integrity_check").fetchone()
    if ic and ic[0] != "ok":
        problems.append(f"integrity_check: {ic[0]}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        problems.append(f"foreign_key_check: {len(fk)} violations")
    mixed_ref = conn.execute(
        "SELECT count(*) FROM lots WHERE lot_kind='MIXED'"
        " AND wine_ref_id IS NOT NULL").fetchone()[0]
    if mixed_ref:
        problems.append(f"mixed lots with wine_ref_id: {mixed_ref}")
    conflict_final = conn.execute(
        "SELECT count(*) FROM lots WHERE vintage_status='CONFLICT'"
        " AND vintage_final IS NOT NULL").fetchone()[0]
    if conflict_final:
        problems.append(f"conflict lots with vintage_final: {conflict_final}")
    load_dups, source_dups = _check_duplicate_lot_numbers(conn)
    if load_dups:
        # Not a hard gate YET: several houses besides christies (now
        # fixed) still carry this same bug, or an unresolved residual
        # (see _check_duplicate_lot_numbers's docstring) -- raising here
        # would break every build until all of them are cleaned up too,
        # which is separate, not-yet-scheduled work. Promote this to
        # `problems.append(...)` once that cleanup lands.
        print(f"WARN: duplicate-lot-number LOAD bug (same auction_id, "
              f"lot_no, wine, vintage, quantity, region, condition_text "
              f"AND is_ohk more than once): {load_dups} case(s) -- not "
              f"gated yet, see _validate_gates")
    if source_dups:
        print(f"WARN: {source_dups} case(s) of the same lot_no shared by "
              f"genuinely different rows within one auction -- either a "
              f"source data error (confirmed example: load_wermuth lot "
              f"299 on 19.10.2013, 'Contador' vs 'Giusto di Notri') or, "
              f"for langtons, that house's convention of grouping several "
              f"distinct sub-lots under one lot number. Not gated; needs "
              f"a per-house review, not a build failure.")
    _report_06_flags(conn)
    _report_07_forecast_input(conn)
    if problems:
        raise RuntimeError("validation gates failed: " + "; ".join(problems))


def _report_06_flags(conn):
    """0.6 AC: "Anzahl markierter Zeilen pro Haus im Report" for
    DUP_CANDIDATE/OUTLIER (``_flag_duplicate_lots``/
    ``_flag_price_outliers``) and COTE (``_flag_cote_prices``, D11).

    Review fix: uses ``instr()`` on the comma-delimited string rather than
    ``LIKE '%,' || ? || ',%'`` -- a bare ``LIKE`` pattern treats ``_`` as a
    single-character wildcard, and ``DUP_CANDIDATE`` contains one, so the
    old pattern would silently match any other same-length flag that
    happened to differ only in that position (e.g. a future
    ``DUPXCANDIDATE``). ``instr`` does a plain substring search, not
    pattern matching, so flag names are compared literally."""
    for flag in ("DUP_CANDIDATE", "OUTLIER"):
        rows = conn.execute(
            "SELECT p.name, COUNT(*) FROM lots l"
            " JOIN auctions a ON l.auction_id = a.id"
            " JOIN providers p ON a.provider_id = p.id"
            " WHERE instr(',' || l.ppb_flags || ',', ',' || ? || ',') > 0"
            " GROUP BY p.name ORDER BY 2 DESC", (flag,)).fetchall()
        total = sum(c for _, c in rows)
        if total:
            per_house = ", ".join(f"{name}={c}" for name, c in rows)
            print(f"0.6: {flag} {total} row(s) -- {per_house}")
    cote = conn.execute(
        "SELECT COUNT(*) FROM lots WHERE price_kind = 'COTE'").fetchone()[0]
    if cote:
        print(f"0.6/D11: price_kind='COTE' {cote} row(s) (idealwine)")


def _report_07_forecast_input(conn):
    """0.7 AC: row balance from raw ``lots`` down to ``forecast_input``,
    loss broken down by cause -- each stage's WHERE clause mirrors one
    of the view's own filters, applied in the same order the view
    applies them, so the final stage's count must equal a direct
    ``SELECT COUNT(*) FROM forecast_input`` (the "Summen stimmen" check:
    a mismatch here would mean this report drifted from the view's
    actual definition, not that the data is wrong)."""
    total_lots = conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0]
    stages = [
        ("single_wine_prices (SINGLE, wine_ref_id aufgeloest, "
         "vintage_status sauber)", "1=1"),
        ("sold = 1 (D14)", "sold = 1"),
        ("lot_date vorhanden", "lot_date IS NOT NULL"),
        ("price_per_bottle_eur vorhanden (0.5)",
         "price_per_bottle_eur IS NOT NULL"),
        ("price_kind IS NULL, nicht 'COTE' (D11)", "price_kind IS NULL"),
        ("ohne OUTLIER/QTY_SUSPECT/DUP_CANDIDATE (0.6)",
         "(ppb_flags IS NULL OR (instr(ppb_flags, 'OUTLIER') = 0"
         " AND instr(ppb_flags, 'QTY_SUSPECT') = 0"
         " AND instr(ppb_flags, 'DUP_CANDIDATE') = 0))"),
    ]
    print(f"0.7: Zeilenbilanz forecast_input (Rohdaten {total_lots} Zeilen)")
    cond = []
    prev = total_lots
    for label, clause in stages:
        cond.append(clause)
        where = " AND ".join(cond)
        n = conn.execute(
            f"SELECT COUNT(*) FROM single_wine_prices WHERE {where}"
        ).fetchone()[0]
        print(f"  -> {label}: {n} ({prev - n} verloren)")
        prev = n
    # Gate-G0 review fix: one query instead of two -- forecast_input's
    # own definition (window function + two filter stages) is not free
    # to re-evaluate, so n_final and n_assumed are read off the same
    # pass rather than running the whole view twice back-to-back.
    #
    # _assume_default_bottle_size's own docstring promises 0.7 "can
    # report on or exclude assumed sizes separately" -- n_assumed is the
    # "report on" half. NOT excluded here: size_assumed=1 means
    # ``bottle_size_dl`` was derived by a guess rather than confirmed by
    # the source data -- either no size hint found anywhere (750ml
    # default, the overwhelmingly common case) or, since finding 4
    # (senior review, G0.7b round), a known format whose exact
    # Bordeaux/Champagne-convention size was itself guessed (christies'
    # jeroboam producer-name heuristic, weinauktion's bare-jeroboam-name
    # fallback). Neither is "size is wrong" -- both are well-justified
    # guesses for most of these rows, and excluding all of them would
    # drop a large share of otherwise-good data for no demonstrated
    # benefit. Open decision (D21, see docs/price-prediction-plan.md) if
    # this ever needs to become an exclusion/flag instead of an
    # informational count.
    n_final, n_assumed = conn.execute(
        "SELECT COUNT(*), SUM(l.size_assumed = 1) FROM forecast_input fi"
        " JOIN lots l ON l.id = fi.lot_id").fetchone()
    n_assumed = n_assumed or 0
    print(f"  -> Serie aktiv, letzte Beobachtung <= 36 Monate (D15): "
          f"{n_final} ({prev - n_final} verloren, inaktive Serie)")
    print(f"0.7: forecast_input total {n_final} Zeilen "
          f"({total_lots - n_final} verloren von {total_lots} Rohdaten-"
          f"Zeilen)")
    if n_assumed:
        print(f"  -> davon size_assumed=1 (Groesse geraten -- kein Hinweis "
              f"in den Rohdaten ODER Format bekannt, exakte Grossflaschen-"
              f"Konvention geraten, D21 offen): {n_assumed} "
              f"({n_assumed / n_final:.1%})")


def _check_duplicate_lot_numbers(conn):
    """(load_dups, source_dups): same (auction_id, lot_no) seen more than
    once, split by whether the repeated rows are byte-for-byte the same
    lot (a loader double-loading it -- the bug this session hit 6 times,
    in weinboerse/weinauktionator/sylvies/steinfels/denz-wermuth/christies,
    always from a second source or a second file naming the same real
    auction) or genuinely different rows sharing a reused lot_no (either
    a data error already in the xlsx/CSV Wermuth sources -- see
    docs/premium-policy.md's sibling note -- or, for langtons, that
    house's own cataloging convention of grouping several distinct
    sub-lots under one lot number).

    Content includes vintage, quantity, region and condition_text, not
    just wine+price -- each addition justified by a confirmed real
    langtons case where that field alone told two rows apart:
    - vintage: sale 1737 lot "1" -- three different vintages (1993/94/95)
      of the same wine share one lot number and winning bid.
    - quantity: sale 1746 lot "1197" -- 10 bottles vs. 2 "Stained Labels"
      bottles, same wine/vintage/price.
    - region: sale 1766 lot "2895" -- a mixed DRC lot with six different
      appellations (Echezeaux, La Tache, Richebourg, ...) sharing one lot
      number, vintage and price.
    - condition_text: sale 1763 lot "838" -- four ROCKFORD Black Sparkling
      Shiraz sub-lots, same wine/vintage/quantity/price, told apart only
      by disgorgement date in the notes.
    - is_ohk: wermuth-sa 13.03.2018 lot "331" -- "Trebbian d'Abruzzo"
      2009, same quantity/estimate/price, told apart only by whether the
      case is in its original wooden box (``is_ohk``).
    A small residual still lands in load_dups for langtons (e.g. sale
    1810 lot "2030"): rows that are byte-identical in every one of these
    fields too. Those are genuine raw-archive row repeats (no further
    field distinguishes them) rather than a loader bug -- the loader
    reads each sale from exactly one file, one row per raw lot entry.

    Uses COALESCE(vintage_final, vintage), not the raw loader column
    alone: several houses (winefields, zacky, munich-wine-company) embed
    the vintage in the free-text title instead of a separate field, so
    ``vintage`` is NULL at load time -- it's ``build_wines.py``'s
    ``_separate_vintage`` that extracts it into ``vintage_final`` and
    strips it out of ``wine``. Confirmed real case: winefields auction
    244 lot "170" has 7 raw rows for "Kopke Vintage Port"/"Kopke Colheita
    Port" that collapse onto one content tuple under the raw ``vintage``
    column (always NULL) -- comparing ``vintage_final`` instead resolves
    them into the correct 1960/1997/1997/1997/1999/1999 groups, the same
    class of false positive vintage already fixed for langtons. This
    check runs (via ``_validate_gates``, in ``main()``) after
    ``resolve_wines`` has populated ``vintage_final``, so the column is
    available; call sites that run it earlier see NULL and fall back to
    the raw ``vintage`` column, same as before."""
    rows = conn.execute(
        "SELECT auction_id, lot_no, wine, COALESCE(vintage_final, vintage),"
        " quantity, region, condition_text, is_ohk, hammer_price"
        " FROM lots WHERE lot_no IS NOT NULL").fetchall()
    seen = {}
    load_dups = source_dups = 0
    for auction_id, lot_no, wine, vintage, quantity, region, cond, ohk, \
            hammer in rows:
        key = (auction_id, lot_no)
        content = (wine, vintage, quantity, region, cond, ohk, hammer)
        if key not in seen:
            seen[key] = {content}
        elif content in seen[key]:
            load_dups += 1
        else:
            seen[key].add(content)
            source_dups += 1
    return load_dups, source_dups


def _persist_provider_effects(conn):
    """D8/D9 (price-prediction-plan.md): persists
    ``forecast.models.fit_provider_effects``' house offsets into
    ``provider_effects`` so Stufe 1's baselines and Stufe 2's
    Local-Level model both subtract the SAME house offset from `y`
    (``forecast/data.py``'s ``load_series``/``load_all_series``)
    instead of each model family computing its own -- which would risk
    the two drifting onto different offsets, or one adjusting and the
    other not.

    Must run after 0.5/0.6 (price_per_bottle_eur + OUTLIER/DUP_CANDIDATE/
    QTY_SUSPECT flags) -- see this function's own call site for the
    confirmed real bug this fixes (an earlier version lived inside
    build_wines.run(), which executes before those two steps, so
    forecast_input was always still empty there). Replaces the table
    wholesale each build (``DELETE`` then re-``INSERT``) -- these
    offsets are a function of the CURRENT ``forecast_input`` contents,
    not an incremental or historical record to append to."""
    from forecast.models import fit_provider_effects
    offsets, _report = fit_provider_effects(conn)
    conn.execute("DELETE FROM provider_effects")
    if offsets.empty:
        return
    provider_ids = dict(conn.execute("SELECT name, id FROM providers"))
    rows = [(provider_ids[p], float(off), int(n))
            for p, off, n in offsets.itertuples(index=False)
            if p in provider_ids]
    conn.executemany(
        "INSERT INTO provider_effects(provider_id, offset, n_obs)"
        " VALUES (?,?,?)", rows)


def _record_build_metadata(conn):
    import platform

    from wine_resolution import (LOADER_VERSION, NORMALIZER_VERSION,
                                 RESOLVER_VERSION)

    files = sorted(glob.glob(os.path.join(ARCHIVE, "**", "*.json"),
                             recursive=True))
    files += sorted(glob.glob(os.path.join(REPO, "VinoImporter",
                                           "validatedOutput", "*.xlsx")))
    files += sorted(glob.glob(os.path.join(REPO, "priceData", "import",
                                           "steinfels", "prepared", "**",
                                           "*.xlsx"), recursive=True))
    files = [f for f in files if "/IDealwine/" not in f
             and "wines_directory" not in f and "auctions_directory" not in f]

    build_id = hashlib.sha256(
        repr(sorted(files)).encode("utf-8")).hexdigest()[:32]
    entries = []
    for f in files:
        with open(f, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        size = os.path.getsize(f)
        entries.append((os.path.relpath(f, ARCHIVE), sha, size))
    entries.sort()
    manifest_sha = hashlib.sha256(repr(entries).encode("utf-8")).hexdigest()

    now = __import__("datetime").datetime.now().isoformat()
    conn.execute(
        "INSERT INTO builds(id, started_at, completed_at,"
        " input_manifest_sha256, loader_version, normalizer_version,"
        " resolver_version, python_version, sqlite_version, status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (build_id, now, now, manifest_sha, LOADER_VERSION, NORMALIZER_VERSION,
         RESOLVER_VERSION, platform.python_version(),
         sqlite3.sqlite_version, "OK"))
    for rel, sha, size in entries:
        conn.execute(
            "INSERT INTO build_inputs(build_id, source_file,"
            " source_file_sha256, file_size) VALUES (?,?,?,?)",
            (build_id, rel, sha, size))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Stufe 2: canonical wine resolution.

Runs after ``build_db.py`` has loaded raw lots. Fills ``wines``,
``wine_alias_observations``, ``wine_alias_resolutions`` and backfills
``lots.wine_ref_id`` / ``lots.vintage_final``.

Pure resolution rules live in the ``wine_resolution`` package; this module
orchestrates them against the SQLite database. Deterministic and idempotent for
identical inputs.
"""
import csv
import os

from wine_resolution import NORMALIZER_VERSION, RESOLVER_VERSION
from wine_resolution.normalize import normalize, is_valid_name
from wine_resolution.vintage import resolve_vintage
from wine_resolution.mixed_lots import classify_group, \
    has_repeated_vintage_separator, has_multi_item_breakdown, lot_text, \
    matches_keyword, KIND_SINGLE, KIND_MIXED, KIND_UNKNOWN
from wine_resolution.resolver import resolve_group, stable_key, \
    STATUS_RESOLVED, STATUS_AMBIGUOUS

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OVERRIDES_PATH = os.path.join(SCRIPT_DIR, "reference",
                              "wine_alias_overrides.csv")
PRODUCER_OVERRIDES_PATH = os.path.join(SCRIPT_DIR, "reference",
                                       "producer_alias_overrides.csv")

BATCH = 10000


def load_overrides():
    with open(OVERRIDES_PATH, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def load_producer_overrides():
    """Curated EXACT producer-string aliases, kept out of
    ``ProducerMatcher``/``producers.csv`` on purpose (see
    ``_match_producer_and_wine``'s docstring): an alias registered there
    also joins the module's token-coverage index, so a short/common-word
    alias (confirmed real case: "Jacques Tatasciore" -- "Jacques" alone
    collides with Jacques Prieur, Jacques Selosse, Jacquesson, Jean
    Jacques Confuron, ... at exactly the 0.5 coverage threshold) would
    silently reattribute unrelated producers' wines. This table is only
    ever compared against the *whole* producer string, never used for
    substring/token extraction, so it carries no such risk."""
    with open(PRODUCER_OVERRIDES_PATH, encoding="utf-8") as fh:
        return {normalize(row["alias_raw"]): row["canonical_name"]
                for row in csv.DictReader(fh)}


def run(conn):
    _set_source_lot_key(conn)
    _separate_vintage(conn)
    _strip_bottle_format_from_wine(conn)
    _extract_embedded_estimates(conn)
    _clean_wine_text(conn)
    _strip_oc_marker(conn)
    _classify_lots(conn)
    _parse_bottle_formats(conn)
    _assume_default_bottle_size(conn)
    observations = _build_observations(conn)
    idealwine_ref = _idealwine_reference(conn)
    _resolve(conn, observations, load_overrides(), idealwine_ref)
    _backfill_wine_ref(conn)
    _match_varieties(conn)
    _link_origins(conn)
    # _persist_provider_effects (D8) deliberately does NOT run here --
    # see build_db.py's own call site. fit_provider_effects reads
    # forecast_input, which also needs price_per_bottle_eur (0.5) and
    # the OUTLIER/DUP_CANDIDATE/QTY_SUSPECT flags (0.6), neither of
    # which exist yet at this point in the pipeline (build_db.py's
    # main() calls resolve_wines() = this function BEFORE
    # _fill_price_per_bottle/_flag_price_outliers). Confirmed real bug:
    # running it here persisted zero rows against the live DB --
    # forecast_input was still entirely empty every time this ran.


# --------------------------------------------------------------------------- #
# Source-lot identity + vintage separation
# --------------------------------------------------------------------------- #

def _auction_year_map(conn):
    out = {}
    for aid, date in conn.execute(
            "SELECT id, auction_date FROM auctions").fetchall():
        if date and date[:4].isdigit():
            out[aid] = int(date[:4])
    return out


def _set_source_lot_key(conn):
    conn.execute("""
        UPDATE lots
        SET source_lot_key = (
            SELECT p.name || '|' || a.auction_id || '|' ||
                   COALESCE(lots.lot_no, '')
            FROM auctions a JOIN providers p ON a.provider_id = p.id
            WHERE a.id = lots.auction_id
        )
    """)


def _separate_vintage(conn):
    auction_year = _auction_year_map(conn)
    conn.execute(
        "CREATE TEMP TABLE vintage_map (lot_id INTEGER PRIMARY KEY,"
        " cleaned TEXT, final INTEGER, status TEXT, extracted INTEGER,"
        " rule_id TEXT, evidence TEXT)")
    cache = {}
    batch = []
    rows = conn.execute(
        "SELECT id, raw_wine, vintage, auction_id FROM lots"
        " WHERE raw_wine IS NOT NULL AND raw_wine != ''").fetchall()
    for lot_id, raw_wine, structured, aid in rows:
        ckey = (raw_wine, structured)
        if ckey not in cache:
            cache[ckey] = resolve_vintage(raw_wine, structured, None)
        r = cache[ckey]
        batch.append((lot_id, r["cleaned_name"], r["final"], r["status"],
                      r["extracted"], r["rule_id"], r["evidence"]))
        if len(batch) >= BATCH:
            conn.executemany(
                "INSERT INTO vintage_map VALUES (?,?,?,?,?,?,?)", batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT INTO vintage_map VALUES (?,?,?,?,?,?,?)", batch)
    conn.execute("""
        UPDATE lots SET
          wine = (SELECT cleaned FROM vintage_map vm WHERE vm.lot_id = lots.id),
          vintage_final = (SELECT final FROM vintage_map vm
                           WHERE vm.lot_id = lots.id),
          vintage_status = (SELECT status FROM vintage_map vm
                            WHERE vm.lot_id = lots.id),
          vintage_extracted = (SELECT extracted FROM vintage_map vm
                               WHERE vm.lot_id = lots.id),
          vintage_rule_id = (SELECT rule_id FROM vintage_map vm
                             WHERE vm.lot_id = lots.id),
          vintage_evidence_text = (SELECT evidence FROM vintage_map vm
                                   WHERE vm.lot_id = lots.id)
    """)
    # Year-after-auction check (separate pass over distinct extraction).
    for aid, ayear in auction_year.items():
        conn.execute(
            "UPDATE lots SET vintage_status='INVALID', vintage_final=NULL,"
            " vintage_rule_id='year-after-auction'"
            " WHERE vintage_status='EXTRACTED' AND vintage_extracted > ?"
            " AND auction_id = ?", (ayear, aid))
    conn.execute("DROP TABLE vintage_map")


def _strip_bottle_format_from_wine(conn):
    """Strip '(6 BT)'-style name hints out of ``lots.wine`` so they never
    pollute ``alias_key`` (confirmed real case: "Sassicaia" vs.
    "Sassicaia (2 BT)" vs. "Sassicaia Magnum" fragmenting into separate
    wines rows for the same real wine -- 17,226 wines / 22,888 lots
    before this fix). ``_separate_vintage`` already strips a *trailing*
    qty bracket for the STATUS_EXTRACTED case; this covers every other
    vintage status too (STRUCTURED, MISSING, NV, MV, AMBIGUOUS, ... --
    cleaned_name is left untouched there, so a mid-name or non-trailing
    hint survived).

    Deliberately split out from ``_parse_bottle_formats`` (which also
    used to do this) and kept running BEFORE ``_classify_lots``: this
    text cleanup must happen first so ``_classify_lots``' own multi-lot
    group classification groups by ``wine_key = normalize(wine)``
    correctly -- "Sassicaia (2 BT)" and "Sassicaia Magnum" would
    otherwise normalize to different keys and fragment one real SINGLE
    group into a false MULTIPLE-WINES MIXED classification. (Extracting
    quantity/bottle_size_dl, the other half of the original function,
    has the opposite ordering requirement -- see ``_parse_bottle_formats``.)
    """
    from wine_resolution.bottle import strip_bottle_format
    wine_updates = []
    for lot_id, wine in conn.execute(
            "SELECT id, wine FROM lots WHERE wine IS NOT NULL"):
        stripped = strip_bottle_format(wine)
        if stripped != wine:
            wine_updates.append((stripped, lot_id))
    conn.executemany(
        "UPDATE lots SET wine=? WHERE id=?", wine_updates)


def _extract_embedded_estimates(conn):
    """Strip an embedded Schätzpreis estimate out of ``lots.wine`` (see
    ``wine_resolution.packaging``), backfilling ``estimate_low``/
    ``estimate_high`` when still NULL so stripping it loses nothing a
    loader's own, already-structured value hadn't already captured
    (confirmed real case: steinfels' "... Pinot Noir Les Margiles
    Schätzpreis: 900 - 1'800 CHF" -- the ONLY place that lot's upper
    estimate exists at all, its own ``upperBasePrice`` column NULL).

    Runs BEFORE ``_clean_wine_text`` -- confirmed real collision
    otherwise (1,233 steinfels lots): a condition remark immediately
    followed by a Schätzpreis note in the same raw text (e.g. "Château
    Ausone 1er Cru A Saint-Emilion 1999 in, glv 2 Magnum Schätzpreis:
    1'300 - 1'800 CHF") would have the estimate silently swallowed into
    ``condition_text`` along with the condition note by
    ``strip_condition_notes``'s own right-to-left regex, before this
    function ever saw it. Also runs before
    ``_classify_lots`` for the same reason as ``_strip_bottle_format_
    from_wine``: that group classification groups by ``wine_key =
    normalize(wine)``, which must already be noise-free."""
    from wine_resolution.packaging import extract_embedded_estimate
    updates = []
    rows = conn.execute(
        "SELECT id, wine, estimate_low, estimate_high FROM lots"
        " WHERE wine IS NOT NULL")
    for lot_id, wine, estimate_low, estimate_high in rows:
        cleaned, new_low, new_high = extract_embedded_estimate(wine)
        if cleaned != wine:
            # Never fill a high estimate that would be at or below the
            # lot's own existing low estimate -- a genuinely unrelated
            # or malformed number is more useful left NULL than wrong.
            if (estimate_high is None and new_high is not None
                    and estimate_low is not None and new_high <= estimate_low):
                new_high = None
            updates.append((
                cleaned,
                estimate_low if estimate_low is not None else new_low,
                estimate_high if estimate_high is not None else new_high,
                lot_id))
    conn.executemany(
        "UPDATE lots SET wine=?, estimate_low=?, estimate_high=?"
        " WHERE id=?", updates)


def _clean_wine_text(conn):
    """Strip catalog-photo pointers and condition/label-damage remarks out
    of ``lots.wine`` into ``condition_text`` (see
    ``wine_resolution.condition``) so they never pollute ``alias_key``
    (confirmed real case: "Pinot Noir Les Margiles" vs. "Pinot Noir Les
    Margiles (FOTO: Katalog)" vs. "... Les Margiles, 2011. 2glv." --
    three separate ``wines`` rows for the same real wine before this fix).

    Runs BEFORE ``_classify_lots`` for the same reason as
    ``_strip_bottle_format_from_wine``: the multi-lot group classification
    there groups by ``wine_key = normalize(wine)``, which must already be
    noise-free. Only ever touches ``condition_text`` when it is still
    NULL, so a loader's own, already-structured condition value is never
    overwritten."""
    from wine_resolution.condition import strip_condition_notes
    updates = []
    for lot_id, wine, condition_text in conn.execute(
            "SELECT id, wine, condition_text FROM lots WHERE wine IS NOT NULL"):
        cleaned, note = strip_condition_notes(wine)
        if cleaned != wine:
            new_condition = condition_text if condition_text else note
            updates.append((cleaned, new_condition, lot_id))
    conn.executemany(
        "UPDATE lots SET wine=?, condition_text=? WHERE id=?", updates)


def _strip_oc_marker(conn):
    """Strip a bare OC-case marker out of ``lots.wine`` (see
    ``wine_resolution.packaging``) so it never pollutes ``alias_key``
    (confirmed real case: steinfels' "NEUCHÂTEL Dom. de la Rochette, ...
    Pinot Noir Les Margiles" fragmented into separate ``wines`` rows for
    a bare copy, an "in 6er OC." prefix and an "OC." prefix of the exact
    same wine before this fix).

    Runs after ``_clean_wine_text`` -- no vocabulary overlap with it (an
    OC marker is never also a condition keyword), so the ordering
    constraint that forces ``_extract_embedded_estimates`` to run BEFORE
    it does not apply here. An explicit marker found here overwrites an
    existing ``is_ohk`` of ``0`` just as readily as a NULL one: several
    loaders write ``0`` whenever THEIR OWN, differently-shaped OC/OHK
    detection found nothing, which does not mean this marker is
    confirmed absent."""
    from wine_resolution.packaging import strip_oc_marker
    updates = []
    for lot_id, wine, is_ohk in conn.execute(
            "SELECT id, wine, is_ohk FROM lots WHERE wine IS NOT NULL"):
        cleaned, new_ohk = strip_oc_marker(wine)
        if cleaned != wine:
            updates.append((cleaned, 1 if new_ohk else is_ohk, lot_id))
    conn.executemany(
        "UPDATE lots SET wine=?, is_ohk=? WHERE id=?", updates)


def _parse_bottle_formats(conn):
    """Derive quantity + bottle_size_dl from '(6 BT)'-style name hints in
    ``raw_wine``/``description``.

    0.4/D19 (2026-11-05), confirmed real: ``bottle_size_dl`` was only ever
    written here when ``quantity`` was *also* still NULL -- but most
    houses' loaders already set ``quantity`` (often just 1, the common
    single-bottle case), so this never fired for them at all. langtons
    alone: a "2 Magnum Set"-style hint sat unused in 13,155 lots' own
    ``wine`` text (confirmed: ``parse_bottle_format`` correctly extracts
    it) because every one of them already had a loader-set ``quantity``.
    ``bottle_size_dl`` now updates whenever it is itself still NULL,
    independent of ``quantity`` -- the two are different questions (how
    many bottles vs. how big each one is) and conflating their NULL-ness
    silently discarded a size hint whenever a count happened to already be
    known. ``quantity`` keeps its original, more conservative gate (only
    fill it in when the loader didn't already supply one) since
    overwriting an already-known count with this regex's guess is a
    separate, not-yet-evaluated risk.

    Runs AFTER ``_classify_lots`` (``run()`` reordered) and gates on the
    final ``lot_kind != 'MIXED'`` -- confirmed real bug (senior review):
    the previous version gated on the loader's own raw ``mixed_lot``
    flag, which only covers provider-flagged mixed lots (e.g. a
    decanter sentinel). A lot ``_classify_lots`` itself later marks
    MIXED via keyword evidence ("assortment", "mixed case", ...) or
    multi-sub-lot group logic never had ``mixed_lot=1`` set at all, so
    the old guard missed it -- the regex could then match an UNRELATED
    number elsewhere in the free text (e.g. "1 of 410 bottles" on a
    limited-edition decanter is a numbered-edition count, not the lot's
    own quantity) and fabricate it via the COALESCE update below. A
    deny-list (``!= 'MIXED'``), not an allow-list on ``SINGLE``, is
    deliberate here -- unlike ``_assume_default_bottle_size`` (which
    FABRICATES a default with no basis and so must also exclude
    UNKNOWN), this function only EXTRACTS a hint already present in the
    lot's own text, which is just as real for an UNKNOWN (e.g. a spirit
    whose description happens to say "1 Liter") as for a SINGLE lot."""
    from wine_resolution.bottle import parse_bottle_format
    qty_dl_updates = []
    for lot_id, raw_wine, description in conn.execute(
            "SELECT id, raw_wine, description FROM lots"
            " WHERE (raw_wine IS NOT NULL OR description IS NOT NULL)"
            " AND lot_kind != 'MIXED'"):
        qty, dl = parse_bottle_format(raw_wine, description)
        # Gate-G0 review fix: qty and dl are independent hints -- the
        # bare-word fallback in parse_bottle_format (e.g. a trailing
        # "... Magnum" with no leading count) returns qty=None precisely
        # because no real count was found, so this must not require
        # qty to be set before recording the dl hint, or that fallback's
        # whole point (still catch the SIZE even with no count) would be
        # silently discarded here.
        if qty is not None or dl is not None:
            qty_dl_updates.append((qty, dl, lot_id))
    # COALESCE(column, ?) only overwrites a column that is currently NULL,
    # reproducing both independent gates (quantity IS NULL / bottle_size_dl
    # IS NULL) in one pass; when dl or qty is None, that COALESCE(x, NULL)
    # is a no-op, so it's never cleared/fabricated.
    conn.executemany(
        "UPDATE lots SET quantity=COALESCE(quantity, ?),"
        " bottle_size_dl=COALESCE(bottle_size_dl, ?) WHERE id=?",
        qty_dl_updates)


def _assume_default_bottle_size(conn):
    """0.4's Default-Regel (docs/price-prediction-plan.md): a lot with no
    recognised format hint anywhere (not caught by _parse_bottle_formats
    above, nor by a loader's own dedicated size field) is assumed to be a
    standard 750ml bottle -- but flagged ``size_assumed=1`` so a real
    confirmed size is never confused with a guess downstream (0.7's
    forecast_input can report on or exclude assumed sizes separately).
    Must run after _parse_bottle_formats so an actual hint always wins
    over this default.

    ``size_assumed=1`` is not unique to this "no hint at all" case:
    since finding 4 (senior review, G0.7b round), a loader can also set
    it directly when the lot's format WAS identified but the exact size
    within an ambiguous named format (e.g. jeroboam: 5l Bordeaux vs. 3l
    Champagne convention) had to be guessed -- see
    ``build_db._christies_format_dl`` / ``_weinauktion_parse_qty_size``.
    This function only ever touches rows where ``bottle_size_dl IS
    NULL``, so it never overwrites or duplicates such a loader-set flag.

    Confirmed real bug, fixed here: a MIXED lot (several distinct
    wines/sizes sharing one lot number -- sylvies' multi-sub-lot groups
    being the most common case) must not get a single fabricated
    "confirmed-looking" ``bottle_size_dl``. Review fix (first version):
    runs after ``_classify_lots`` (moved earlier in ``run()``, which does
    not read ``bottle_size_dl``/``quantity`` at all, so the reorder is
    safe) and guards on the final ``lot_kind`` rather than the raw
    provider ``mixed_lot`` flag -- the original version ran *before*
    ``_classify_lots`` and only checked ``mixed_lot``, so the 28,125 lots
    ``_classify_lots`` itself classifies MIXED via keyword/group evidence
    (not a provider-set ``mixed_lot=1``) still got the fake 7.5dl default
    written here, even though ``_fill_price_per_bottle`` (0.5,
    build_db.py) correctly excluded them from the price computation via
    ``lot_kind`` -- the fabricated size was left sitting on the row for
    any *other* consumer (GUI, exports) that reads ``bottle_size_dl``
    without also filtering ``lot_kind``.

    Gate-G0 review fix (second version): guards on ``lot_kind = 'SINGLE'``
    (allow-list) rather than ``<> 'MIXED'`` (deny-list) -- the deny-list
    let a ``lot_kind='UNKNOWN'`` row (a spirit mislabeled as wine, or a
    lot with no wine name at all, never resolved to any ``wine_ref_id`` --
    see ``_classify_lots``) through the same gap this fix already closed
    for MIXED: a fabricated 7.5dl size with no basis whatsoever, since an
    UNKNOWN lot was never even identified as one single wine, let alone
    sized."""
    conn.execute(
        "UPDATE lots SET bottle_size_dl = 7.5, size_assumed = 1"
        " WHERE bottle_size_dl IS NULL AND lot_kind = 'SINGLE'")


# --------------------------------------------------------------------------- #
# Lot classification
# --------------------------------------------------------------------------- #

def _exclude_spirits(conn):
    """Mark spirit lots UNKNOWN so they never reach wine resolution.

    ``wine_resolution.spirits`` is a curated detector (Armagnac, Cognac,
    brandy...) that existed but was never wired into the pipeline — spirit
    lots flowed straight into producer/wine matching and picked up false
    wine identities (e.g. "Marquis de Montdidier Armagnac" resolving a
    producer purely from "Marquis de ..." word overlap).
    """
    from wine_resolution.spirits import is_spirit, load_terms
    terms = load_terms()
    updates = []
    for lot_id, wine, description in conn.execute(
            "SELECT id, wine, description FROM lots WHERE lot_kind IS NULL"):
        text = " ".join(x for x in (wine or "", description or "") if x)
        if text and is_spirit(text, terms):
            updates.append((lot_id,))
    conn.executemany(
        "UPDATE lots SET lot_kind=?, mixed_reason=?, mixed_rule_id=?"
        " WHERE id=?",
        [(KIND_UNKNOWN, "spirit", "spirit-terms", lot_id)
         for (lot_id,) in updates])


def _apply_text_rule(conn, prefilter_sql, predicate, reason, rule_id):
    """Classify every not-yet-classified lot whose own wine/description
    text satisfies ``predicate`` as MIXED.

    ``prefilter_sql`` is only a cheap SQL LIKE narrowing step (no word
    boundaries, so e.g. "%mixed%" also matches "intermixed") -- ``predicate``
    makes the real decision, so it must never be looser than the SQL filter.

    Classifies by ``source_lot_key``, not by individual row id: a bundled
    catalog lot's text evidence can land on just one of several sibling
    rows sharing that key (#93 senior-review finding), and the
    group-classification pass below only sees -- and would otherwise
    silently fall through to SINGLE for -- siblings still lot_kind IS NULL.
    """
    candidates = conn.execute(
        "SELECT source_lot_key, wine, description FROM lots"
        " WHERE lot_kind IS NULL AND (" + prefilter_sql + ")").fetchall()
    matched_keys = {source_lot_key for source_lot_key, wine, description
                    in candidates if predicate(lot_text(wine, description))}
    _mark_mixed_by_source_lot_key(conn, matched_keys, reason, rule_id)


def _mark_mixed_by_source_lot_key(conn, keys, reason, rule_id):
    if keys:
        conn.executemany(
            "UPDATE lots SET lot_kind=?, mixed_reason=?, mixed_rule_id=?"
            " WHERE source_lot_key=? AND lot_kind IS NULL",
            [(KIND_MIXED, reason, rule_id, k) for k in keys])


def _classify_lots(conn):
    _exclude_spirits(conn)
    conn.execute("UPDATE lots SET lot_kind=?, mixed_reason=?, mixed_rule_id=?"
                 " WHERE mixed_lot=1",
                 (KIND_MIXED, "provider-flag", "provider-flag"))
    # Propagate to siblings sharing the same source_lot_key: the provider
    # flag can land on only one row of a bundled lot (same fall-through
    # gap _apply_text_rule's docstring describes, confirmed by
    # senior-review reproduction for this rule too).
    flagged_keys = {k for (k,) in conn.execute(
        "SELECT DISTINCT source_lot_key FROM lots WHERE mixed_lot=1")}
    _mark_mixed_by_source_lot_key(conn, flagged_keys, "provider-flag",
                                  "provider-flag")
    _apply_text_rule(
        conn,
        "wine LIKE '%mixed%' OR description LIKE '%mixed%'"
        " OR wine LIKE '%assortment%' OR description LIKE '%assortment%'"
        " OR wine LIKE '%selection%' OR description LIKE '%selection%'",
        matches_keyword, "keyword-evidence", "keyword-evidence")

    # Catalog-style bundled lots arrive as ONE raw row whose own wine/
    # description text concatenates several sub-lots (e.g. several
    # Chateaux, each with its own "--Vintage YYYY (n)" marker) -- no
    # sibling row exists to reveal this via the group-based checks below,
    # so it needs its own text-only pass across every not-yet-classified
    # lot (#93 Nebenfund: these were silently kept as SINGLE).
    _apply_text_rule(
        conn, "wine LIKE '%--%' OR description LIKE '%--%'",
        has_repeated_vintage_separator, "repeated-vintage-separator",
        "repeated-vintage-separator")

    # Same idea, different marker: a "1x <item>" enumeration repeated two
    # or more times within one raw record concatenates several distinct
    # sub-lots (different vintages or different cuvees) under one hammer
    # price (confirmed real case: "Pinot Noir Les Margiles: 1x 2016, 1x
    # 2017" and "... 1x Les Rissieux, 1x Les Margiles, 1x Les Chypres, ...").
    # Must run BEFORE producer/wine reference matching ever gets a chance
    # to canonicalize this text against a single real cuvee -- see
    # wine_resolution.condition's module docstring.
    _apply_text_rule(
        conn, "wine LIKE '%x%' OR description LIKE '%x%'",
        has_multi_item_breakdown, "multi-item-breakdown",
        "multi-item-breakdown")

    # multi-lot groups need per-group classification
    multi = [r[0] for r in conn.execute(
        "SELECT source_lot_key FROM lots WHERE lot_kind IS NULL"
        " GROUP BY source_lot_key HAVING count(*) > 1").fetchall()]
    for sk in multi:
        lot_rows = []
        for row in conn.execute(
                "SELECT id, wine, mixed_lot, description, vintage FROM lots"
                " WHERE source_lot_key=? AND lot_kind IS NULL", (sk,)):
            lot_rows.append({
                "lot_id": row[0],
                "wine": row[1],
                "wine_key": normalize(row[1]),
                "mixed_lot": row[2],
                "description": row[3],
                "vintage": row[4],
            })
        kind, reason, rule_id = classify_group(
            [{"wine": r["wine"], "wine_key": r["wine_key"],
              "mixed_lot": r["mixed_lot"], "description": r["description"],
              "vintage": r["vintage"]} for r in lot_rows])
        for r in lot_rows:
            conn.execute(
                "UPDATE lots SET lot_kind=?, mixed_reason=?, mixed_rule_id=?"
                " WHERE id=?", (kind, reason, rule_id, r["lot_id"]))

    # remaining single-name groups: SINGLE if valid name, else UNKNOWN
    conn.execute(
        "UPDATE lots SET lot_kind=?, mixed_rule_id=? WHERE lot_kind IS NULL"
        " AND wine IS NOT NULL AND wine != ''",
        (KIND_SINGLE, "single-wine"))
    conn.execute(
        "UPDATE lots SET lot_kind=?, mixed_reason=?, mixed_rule_id=?"
        " WHERE lot_kind IS NULL",
        (KIND_UNKNOWN, "no-wine-name", "no-wine-name"))


# --------------------------------------------------------------------------- #
# Observations + resolution
# --------------------------------------------------------------------------- #

# Classification/state/provenance codes that land in a loader's raw
# ``producer`` field but are not a producer name at all: VdT (Vino da
# Tavola classification), OHK (Original-Holzkiste state marker), SBE/AGE
# (Rioja ageing-category abbreviations), plus pure parse junk ("(B)",
# "0") -- confirmed real cases, none of them resolve to any canonical
# producer in producers.csv (verified: zero exact-alias matches). Same
# category as sylvies' own bare "Mc"/"Neg"/"Dom"/"Dist" provenance codes
# (build_db._SYLVIES_PROVENANCE_CODE, filtered at load time for that one
# house only) -- generalized here so every house benefits, not just
# sylvies. Rejecting these falls back to extracting a producer from the
# wine text instead (§4.2), which can only be neutral-or-better: none of
# them were ever a usable producer value in the first place.
_JUNK_PRODUCER_CODES = {
    "vdt", "ohk", "sbe", "age", "b", "0",
    "mc", "neg", "dom", "dist",
}


def _match_producer_and_wine(matcher, wine, producer, producer_overrides):
    """Apply §4.2/§4.3 to one (wine, producer) pair, return the resolved pair."""
    if producer and normalize(producer) in _JUNK_PRODUCER_CODES:
        producer = None
    if not producer:
        # §4.2: if the producer is missing, extract it from the name via
        # the reference-list token index.
        matched = matcher.match_producer(wine)
        if matched:
            producer = matched
    else:
        # A curated exact override (see load_producer_overrides) outranks
        # ProducerMatcher -- it exists specifically for raw producer
        # strings that must NOT be added to producers.csv itself.
        override = producer_overrides.get(normalize(producer))
        if override:
            producer = override
        else:
            # The source producer may be a raw variant ("Ch. Margaux")
            # that isn't the key match_wine's producer_wines index is
            # built on (the canonical name) — canonicalize it first, or
            # §4.3 below silently finds no wines and skips the fuzzy match.
            canonical = matcher.canonical_producer(producer)
            if canonical:
                producer = canonical
    if producer:
        # §4.3: if the producer is known, normalize the wine name against
        # its reference list (fuzzy).
        matched_wine = matcher.match_wine(producer, wine)
        if matched_wine:
            wine = matched_wine
    return wine, producer


def _build_observations(conn):
    from wine_resolution.producer_match import ProducerMatcher
    matcher = ProducerMatcher()
    producer_overrides = load_producer_overrides()
    observations = []
    lot_updates = []
    cache = {}
    rows = conn.execute("""
        SELECT l.id, p.id, l.wine, l.producer, l.region
        FROM lots l
        JOIN auctions a ON l.auction_id = a.id
        JOIN providers p ON a.provider_id = p.id
        WHERE l.wine IS NOT NULL AND l.wine != '' AND l.lot_kind = 'SINGLE'
    """).fetchall()
    for lot_id, provider_id, wine, producer, region in rows:
        if not is_valid_name(wine):
            continue
        ckey = (wine, producer)
        if ckey not in cache:
            cache[ckey] = _match_producer_and_wine(
                matcher, wine, producer, producer_overrides)
        wine, producer = cache[ckey]
        # Persist the matched values: _backfill_wine_ref (and any other
        # consumer) reads lots.wine/lots.producer directly, so they must
        # agree with the alias_key/producer_key written below for this
        # same alias — otherwise every lot that benefits from matching
        # loses its wine_ref_id, the exact silent-data-loss failure §4.1
        # exists to prevent.
        if (wine, producer) != ckey:
            lot_updates.append((wine, producer, lot_id))
        observations.append({
            "source_lot_id": lot_id,
            "provider_id": provider_id,
            "alias_raw": wine,
            "alias_key": normalize(wine),
            "producer_raw": producer,
            "producer_key": normalize(producer),
            "region_raw": region,
            "region_key": normalize(region),
        })
    if lot_updates:
        conn.executemany(
            "UPDATE lots SET wine=?, producer=? WHERE id=?", lot_updates)
    return observations


def _idealwine_reference(conn):
    ref = {}
    for (wine,) in conn.execute("""
        SELECT DISTINCT l.wine
        FROM lots l
        JOIN auctions a ON l.auction_id = a.id
        JOIN providers p ON a.provider_id = p.id
        WHERE p.name = 'idealwine' AND l.wine IS NOT NULL AND l.wine != ''
    """).fetchall():
        ref.setdefault(normalize(wine), wine)
    return ref


def _resolve(conn, observations, overrides, idealwine_ref):
    override_map = {}
    for ov in overrides:
        if ov.get("action") == "MERGE" and ov.get("canonical_name"):
            override_map[normalize(ov.get("alias_raw") or "")] = \
                ov.get("canonical_name")

    conn.execute("DELETE FROM wine_alias_resolutions")
    conn.execute("DELETE FROM wine_alias_observations")
    conn.execute("DELETE FROM wines")

    groups = {}
    for o in observations:
        groups.setdefault(o["alias_key"], []).append(o)

    wine_ids = {}
    for alias_key in sorted(groups):
        obs = groups[alias_key]
        # AMBIGUOUS-splitting (§4.1): split by producer_key so each
        # (alias_key, producer_key) pair resolves to its own wine instead of
        # silently dropping the lots.
        by_producer = {}
        for o in obs:
            by_producer.setdefault(o["producer_key"] or "", []).append(o)

        # Absorption rule (confirmed real case: "Sassicaia" splits into
        # producer=NULL and producer="Tenuta San Guido" -- the same real
        # wine, wines_by_producer.csv already lists Sassicaia under Tenuta
        # San Guido). When an alias_key group has exactly one *known*
        # producer, its producer-less siblings almost certainly belong to
        # that same producer too; merge them into the one sub-group so
        # resolve_group sees them together (it already discards "" when
        # checking for a producer conflict, so this does not change
        # anything about how >=2 distinct producers are kept apart -- that
        # AMBIGUOUS-splitting, §4.1, is untouched).
        known = [k for k in by_producer if k]
        if len(known) == 1 and "" in by_producer:
            by_producer[known[0]].extend(by_producer.pop(""))

        forced = override_map.get(alias_key)
        idealwine_name = idealwine_ref.get(alias_key)

        for sub_obs in by_producer.values():
            evidence = {}
            for o in sub_obs:
                evidence[o["alias_raw"]] = evidence.get(o["alias_raw"], 0) + 1
            agg = []
            for alias_raw, cnt in evidence.items():
                producer_raw = next((o.get("producer_raw") for o in sub_obs
                                     if o["alias_raw"] == alias_raw), None)
                region_raw = next((o.get("region_raw") for o in sub_obs
                                   if o["alias_raw"] == alias_raw), None)
                agg.append({
                    "alias_raw": alias_raw,
                    "alias_key": alias_key,
                    "producer_raw": producer_raw,
                    "producer_key": normalize(producer_raw),
                    "region_raw": region_raw,
                    "region_key": normalize(region_raw),
                    "evidence_count": cnt,
                })

            for o in sub_obs:
                conn.execute(
                    "INSERT INTO wine_alias_observations(provider_id, alias_raw,"
                    " alias_key, producer_raw, producer_key, region_raw,"
                    " region_key, source_lot_id, evidence_count,"
                    " normalizer_version) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (o["provider_id"], o["alias_raw"], o["alias_key"],
                     o["producer_raw"], o["producer_key"], o["region_raw"],
                     o["region_key"], o["source_lot_id"], 1,
                     NORMALIZER_VERSION))

            # Precedence: a curated MERGE override is a human decision about
            # this specific alias and outranks idealwine (an automatic
            # source) — consistent with §4.5 ("CURATED = höchste
            # Vertrauensstufe, nie vom Auto-Resolver überschrieben").
            # ``res["canonical_name"]`` is the one place the name is
            # decided, so ``canonical_source``/``resolution_method`` below
            # just need to describe *that* choice instead of re-deriving it
            # (the previous code re-derived it inconsistently: the name
            # followed curated>idealwine>auto but the logged
            # canonical_source checked idealwine first).
            res = resolve_group(agg, forced or idealwine_name)

            if res["status"] == STATUS_RESOLVED:
                canonical_name = res["canonical_name"]
                canonical_key = normalize(canonical_name)
                source = ("curated" if forced else
                          ("idealwine" if idealwine_name else "auto"))
                skey = stable_key(canonical_key, res["discriminator_key"])
                if skey not in wine_ids:
                    cur = conn.execute(
                        "INSERT INTO wines(stable_key, canonical_name,"
                        " canonical_key, canonical_name_ci, producer,"
                        " producer_key, producer_ci, region, classification,"
                        " canonical_source, resolver_version, review_status)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (skey, canonical_name, canonical_key,
                         canonical_name.lower(), res["producer"],
                         normalize(res["producer"]),
                         res["producer"].lower() if res["producer"] else None,
                         res["region"], None, source, RESOLVER_VERSION,
                         "AUTO_RESOLVED"))
                    wine_ids[skey] = cur.lastrowid
                conn.execute(
                    "INSERT INTO wine_alias_resolutions(scope_key, alias_key,"
                    " discriminator_key, wine_id, resolution_status,"
                    " resolution_method, confidence, rule_version, reason)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    ("global", alias_key, res["discriminator_key"],
                     wine_ids[skey], STATUS_RESOLVED, source,
                     1.0, RESOLVER_VERSION, res["reason"]))
            else:
                conn.execute(
                    "INSERT INTO wine_alias_resolutions(scope_key, alias_key,"
                    " discriminator_key, wine_id, resolution_status,"
                    " resolution_method, confidence, rule_version, reason)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    ("global", alias_key, res["discriminator_key"], None,
                     STATUS_AMBIGUOUS, "auto", None, RESOLVER_VERSION,
                     res["reason"]))


def _backfill_wine_ref(conn):
    resolved = list(conn.execute(
        "SELECT alias_key, discriminator_key, wine_id"
        " FROM wine_alias_resolutions WHERE wine_id IS NOT NULL").fetchall())
    key_to_wine = {(alias_key, disc): wid for alias_key, disc, wid in resolved}
    # Mirror of the absorption rule in _resolve(): an alias_key with
    # exactly one resolved wine (regardless of its discriminator) is the
    # target for a lot whose OWN producer is unknown -- the producer-less
    # observation was merged into that single wine there, so the lot must
    # be able to find it here too, not just the (key, "") exact match
    # that no longer exists once it was absorbed away.
    by_alias = {}
    for alias_key, _, wid in resolved:
        by_alias.setdefault(alias_key, set()).add(wid)
    alias_to_single_wine = {k: next(iter(v)) for k, v in by_alias.items()
                            if len(v) == 1}
    cache = {}
    updates = []
    for lot_id, wine, producer in conn.execute(
            "SELECT id, wine, producer FROM lots WHERE wine_ref_id IS NULL"
            " AND wine IS NOT NULL AND wine != '' AND lot_kind = 'SINGLE'"):
        key = cache.get(wine)
        if key is None:
            key = normalize(wine)
            cache[wine] = key
        pk = normalize(producer)
        wid = key_to_wine.get((key, pk)) or key_to_wine.get((key, ""))
        if wid is None and not pk:
            wid = alias_to_single_wine.get(key)
        if wid is not None:
            updates.append((wid, lot_id))
    conn.executemany("UPDATE lots SET wine_ref_id=? WHERE id=?", updates)


def _match_varieties(conn):
    from wine_resolution.variety import (default_varieties_path,
                                         load_varieties, match_varieties)
    varieties = load_varieties(default_varieties_path())
    variety_keys = [normalize(v) for v, _ in varieties]
    key_to_meta = {normalize(v): (v, c) for v, c in varieties}
    conn.execute("DELETE FROM wine_varieties")
    for wine_id, name in conn.execute(
            "SELECT id, canonical_name FROM wines").fetchall():
        for key in match_varieties(name, variety_keys):
            vname, color = key_to_meta[key]
            conn.execute(
                "INSERT INTO wine_varieties(wine_id, variety_name, color)"
                " VALUES (?,?,?)", (wine_id, vname, color))


def _link_origins(conn):
    from wine_resolution.origin import link_origins, load_mappings, \
        load_origins
    load_origins(conn)
    load_mappings(conn)
    link_origins(conn)

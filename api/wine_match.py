"""Fuzzy wine matching against the live ``wines`` table -- the single
matching stage shared by the catalog scanner (4a) and the portfolio
upload (4b).

Deliberately a SINGLE fuzzy-match stage, never an automatic "matched"
decision: an earlier design considered an exact "Tier 1" lookup against
data/build_wines.py's wine_alias_resolutions table, keyed by
normalize(lots.wine)/normalize(lots.producer). That table's alias_key is
built AFTER data/build_wines.py's _build_observations() rewrites
lots.wine/lots.producer through ProducerMatcher's fuzzy canonicalization
-- so an exact lookup from a catalog's own, uncanonicalized free text
would systematically miss real matches whose spelling differs from the
curated reference list (accents, abbreviations, château prefixes) in any
way ProducerMatcher's fuzzy pass would have fixed during a real build.
Reproducing that canonicalization step here would mean importing
ProducerMatcher AND data/reference/*.csv, exactly the data//api coupling
this module avoids. A single fuzzy pass directly against the live,
human-readable wines.canonical_name/producer is more forgiving of this
exact mismatch, and -- just as importantly -- a confident-looking fuzzy
match to the WRONG wine would silently corrupt the catalog scanner's
"most undervalued" ranking. So suggest_wines() below never returns a
binary accept/reject: it always returns ranked candidates, and the
caller (api/catalog_scan.py / api/portfolio.py) must treat every result
as "needs_review" until a human explicitly confirms one via its
stable_key.

An earlier version of this module fed classification/bottling-code
jargon ("ac"/"mc"/"classé", ...) into the query text as if it were part
of the wine's own identity, because the catalog parsers (see
api/catalog_sources/denzauktionen.py) hadn't yet split it out of the
raw header line. That jargon turned out to be rare enough across the
370k+-row live table (hundreds of matching rows, not tens of thousands)
to carry real IDF weight on its own, occasionally letting a bare
region/classification fragment (e.g. a row whose entire canonical_name
was "AC/MC Pauillac classé", no producer at all) outscore the real
château it was meant to disambiguate -- no stopword list or scoring
scheme fixes that downstream without losing real signal elsewhere (a
flat stoplist would also strip "grand" out of a genuine château name
like Grand-Puy-Lacoste, confirmed tried and rejected). The real fix was
upstream, not here: callers must pass clean wine/producer/region text
with that jargon already stripped (confirmed live, 2026-12-19: Château
Margaux/Latour/Mouton Rothschild/Palmer all score 100 once the Denz
parser stops including it).
"""
import math
import os
import threading
from dataclasses import dataclass

from db import PRICEABLE
from normalize import normalize

# Below this score a candidate isn't worth suggesting at all -- an
# arbitrary-looking fuzzy hit (e.g. two short, mostly-stopword producer
# names) would otherwise clutter the review UI with noise that's
# obviously not a real candidate.
MIN_SUGGESTION_SCORE = 40.0
DEFAULT_TOP_N = 5
# Candidate retrieval keeps adding query tokens, rarest (lowest
# document-frequency) first, until the union of their id lists reaches
# this many rows -- see suggest_wines()'s own comment. A per-token
# document-frequency CEILING was tried first and rejected: it can
# exclude a perfectly decent token (confirmed real: "margaux" has df
# 2,727 out of 372,885 rows, under 1%) from retrieval entirely just
# because a few OTHER query tokens happened to be even rarer, which
# silently dropped the one correct candidate from the retrieved set
# before scoring ever got a chance to rank it.
CANDIDATE_ID_BUDGET = 5000


@dataclass(frozen=True)
class WineCandidate:
    wine_id: int
    stable_key: str
    canonical_name: str
    producer: str | None
    region: str | None


@dataclass(frozen=True)
class WineSuggestion:
    candidate: WineCandidate
    score: float


class _WineIndex:
    """Inverted token index over every wines row's normalized
    producer+name text, built once per (db_path, inode, mtime) and
    reused across requests -- rebuilding this from scratch on every
    single upload row would mean one full ``wines`` table scan per row.

    ``token_idf`` is a weight per token, log((N+1)/df) -- df is how many
    of the table's rows carry that token. A token like "grand"/"cru"/
    "ac"/"mc" appears in a huge share of the 370k+ real rows, so its
    weight collapses toward 0; a genuine proper noun like "margaux" or
    "palmer" that appears in only a handful of rows keeps a high
    weight. This is what makes the overlap score below resistant to
    auction-catalog classification boilerplate, confirmed necessary via
    a 50-lot spot-check of real parsed Denz lots (2026-12-19) -- see
    _score()'s own docstring for why a flat stoplist was tried first
    and rejected.

    ``priceable_by_wine``/``priceable_by_wine_vintage`` are PRICEABLE
    (see db.PRICEABLE) observation counts per wine_id and per
    (wine_id, vintage_final) -- used ONLY as a tie-break among
    candidates that otherwise score identically (see suggest_wines'
    own comment), never as part of the score itself. A real backtest
    (catalog #285, 2026-12-19) found 119/670 lots with an exact tie at
    the top score, 93 of which included the true row among the tied
    set -- without a deterministic tie-break, which candidate "wins"
    depends on set/dict iteration order (hash-seed-dependent for
    strings across process restarts), making the same query return a
    different top-1 pick from one run to the next."""

    __slots__ = (
        "rows_by_id", "token_to_ids", "token_idf", "max_idf",
        "priceable_by_wine", "priceable_by_wine_vintage")

    def __init__(self, rows_by_id, token_to_ids, token_idf, max_idf,
                 priceable_by_wine, priceable_by_wine_vintage):
        self.rows_by_id = rows_by_id
        self.token_to_ids = token_to_ids
        self.token_idf = token_idf
        self.max_idf = max_idf
        self.priceable_by_wine = priceable_by_wine
        self.priceable_by_wine_vintage = priceable_by_wine_vintage


_cache_lock = threading.Lock()
_cache_key = None
_cache_index = None


def _combined_key(producer, canonical_name):
    """Producer+name only -- NOT region, see _build_index's own
    comment for why region is scored separately as a matched-only
    bonus rather than folded into this base key."""
    return normalize(f"{producer or ''} {canonical_name or ''}")


def _build_index(conn):
    rows_by_id = {}
    token_to_ids = {}
    for row in conn.execute(
            "SELECT id, stable_key, canonical_name, producer, region"
            " FROM wines"):
        wine_id = row["id"]
        base_tokens = frozenset(
            _combined_key(row["producer"], row["canonical_name"]).split())
        region_tokens = frozenset(normalize(row["region"] or "").split())
        rows_by_id[wine_id] = {
            "wine_id": wine_id, "stable_key": row["stable_key"],
            "canonical_name": row["canonical_name"],
            "producer": row["producer"], "region": row["region"],
            "base_tokens": base_tokens, "region_tokens": region_tokens,
        }
        # The retrieval index still spans base+region tokens together
        # (recall matters more than precision here -- a candidate
        # budget-capped shortlist, not the final ranking) so a query
        # naming only a distinctive region term can still retrieve the
        # right candidate at all.
        for token in base_tokens | region_tokens:
            token_to_ids.setdefault(token, []).append(wine_id)
    total_rows = len(rows_by_id)
    token_idf = {
        token: math.log((total_rows + 1) / len(ids))
        for token, ids in token_to_ids.items()
    }
    # Every candidate row's own tokens are, by construction, all keys
    # of token_idf already -- precompute each row's base mass (the
    # candidate_mass used by _score below, BEFORE any region bonus)
    # once here rather than resumming it on every suggest_wines() call
    # that considers this row. Likewise max_idf is computed once, not
    # via max() inside the scoring hot loop (that alone, called per
    # unseen query token per candidate, is what made an early version
    # of this module take minutes over a 50-lot real batch -- confirmed
    # by timing it).
    max_idf = max(token_idf.values(), default=1.0)
    for row in rows_by_id.values():
        row["base_mass"] = sum(token_idf[t] for t in row["base_tokens"])
    priceable_by_wine = {}
    priceable_by_wine_vintage = {}
    for wine_id, vintage, count in conn.execute(
            f"SELECT l.wine_ref_id, l.vintage_final, COUNT(*) FROM lots l"
            f" WHERE l.wine_ref_id IS NOT NULL AND {PRICEABLE}"
            f" GROUP BY l.wine_ref_id, l.vintage_final"):
        priceable_by_wine[wine_id] = priceable_by_wine.get(wine_id, 0) + count
        priceable_by_wine_vintage[(wine_id, vintage)] = count
    return _WineIndex(
        rows_by_id, token_to_ids, token_idf, max_idf,
        priceable_by_wine, priceable_by_wine_vintage)


def _query_weights(query_tokens, token_idf, max_idf):
    # A query token the index has never seen at all (df=0, e.g. a typo
    # or a word unique to this catalog) is at least as informative as
    # the rarest token the index DOES know -- never silently worth 0,
    # or an otherwise-irrelevant candidate sharing only common tokens
    # could out-score a candidate that's missing just this one token.
    return {t: token_idf.get(t, max_idf) for t in query_tokens}


def _score(query_weights, query_mass, candidate_tokens, candidate_mass):
    """IDF-weighted overlap, scaled like an F1 score (0..100).

    Replaces an earlier rapidfuzz.fuzz.token_set_ratio design: that
    scorer returns 100 whenever one token set is a subset of the
    other, with NO regard for token rarity -- a candidate whose whole
    text is "Pauillac" (subset of almost any Pauillac-region query) and
    a 300-word multi-lot historical record that happens to CONTAIN the
    right château amid a dozen other châteaux both scored a tied 100
    against a real "Château Latour, AC/MC, Pauillac, 1er grand cru
    classé" query, confirmed via a live spot-check against the real
    wines table (2026-12-19) -- the correct single-wine candidate was
    buried or missing from the top-3 entirely. A flat stoplist of
    classification jargon ("ac", "mc", "grand", "cru", ...) was tried
    first and rejected: it still didn't fix the subset-match defect
    above (confirmed empirically), AND it would have wrongly stripped
    "grand" out of a real château name like Grand-Puy-Lacoste.

    coverage_query = how much of the QUERY's informative content the
    candidate accounts for; coverage_candidate = how much of the
    CANDIDATE's own content the query accounts for. Requiring both to
    be high (harmonic mean) is what penalizes both failure shapes: a
    short candidate (high coverage_query, trivially low
    coverage_candidate is impossible for a subset match, so this alone
    doesn't catch "Pauillac" -- candidate_mass is tiny AND fully
    covered) is instead caught because the query's own distinctive
    tokens (margaux, chateau) are NOT in "pauillac" at all, so
    coverage_query stays low; a long multi-wine candidate has plenty of
    irrelevant mass diluting coverage_candidate even when it happens to
    contain the right proper noun as a substring.

    ``query_weights``/``query_mass`` are precomputed once per
    suggest_wines() call (not once per candidate) -- see its own
    comment for why that matters for real-world performance.
    """
    intersection = query_weights.keys() & candidate_tokens
    if not intersection:
        return 0.0
    inter_mass = sum(query_weights[t] for t in intersection)
    if query_mass <= 0 or candidate_mass <= 0:
        return 0.0
    coverage_query = inter_mass / query_mass
    coverage_candidate = inter_mass / candidate_mass
    denom = coverage_query + coverage_candidate
    if denom <= 0:
        return 0.0
    return 100.0 * 2 * coverage_query * coverage_candidate / denom


def _current_cache_key(db_path):
    st = os.stat(db_path)
    # Not builds.id (a hash of sorted input FILENAMES, not file
    # contents -- a rebuild that only changes resolver logic without
    # adding/removing input files keeps the same builds.id, see
    # data/build_db.py's _record_build_metadata). os.replace()'s atomic
    # swap reliably changes inode+mtime on every real rebuild instead.
    return (db_path, st.st_ino, st.st_mtime)


def _get_index(conn, db_path):
    global _cache_key, _cache_index  # pylint: disable=global-statement
    key = _current_cache_key(db_path)
    with _cache_lock:
        if _cache_key == key and _cache_index is not None:
            return _cache_index
    index = _build_index(conn)
    with _cache_lock:
        _cache_key = key
        _cache_index = index
    return index


def suggest_wines(conn, db_path, producer_text, wine_text, region_text=None,
                   vintage=None, top_n=DEFAULT_TOP_N,
                   min_score=MIN_SUGGESTION_SCORE):
    """Return up to ``top_n`` ranked WineSuggestion objects for the given
    free-text producer/wine/region, or an empty list if nothing scores
    above ``min_score``. Never raises for "no match" -- that's a
    legitimate, expected outcome (the row stays needs_review with no
    candidates, s. api/catalog_scan.py). ``region_text`` is optional --
    many catalog sources don't separate it out, in which case it's
    usually already folded into ``wine_text`` (e.g. "Château Montrose,
    AC/MC, St. Estèphe, ..."). ``vintage`` (optional) is used ONLY to
    break an exact score tie among otherwise-indistinguishable
    candidates (see the tie-break comment below) -- it never
    contributes to the score itself."""
    index = _get_index(conn, db_path)
    query_base_tokens = set(_combined_key(producer_text, wine_text).split())
    query_region_tokens = frozenset(normalize(region_text or "").split())
    all_query_tokens = query_base_tokens | query_region_tokens
    if not all_query_tokens:
        return []
    # Candidate generation adds query tokens, rarest (lowest document-
    # frequency) first, until the union reaches CANDIDATE_ID_BUDGET --
    # with 370k+ real rows, a common token like "chateau"/"1er"/"cru"
    # can appear in tens of thousands of rows (confirmed real: "chateau"
    # alone is in 40k+ rows); unioning every query token's full id list
    # unconditionally (the original approach) made a single
    # suggest_wines() call take minutes over a 50-lot batch, timed
    # against the real database. Always including at least the single
    # rarest known token (even alone it may exceed the budget) means a
    # query built entirely from common words still returns something
    # instead of silently zero candidates. Region tokens are included
    # here (recall only, see _build_index's own comment) even though
    # they're excluded from the base score below.
    known_by_df = sorted(
        ((t, len(index.token_to_ids[t])) for t in all_query_tokens
         if t in index.token_to_ids),
        key=lambda pair: pair[1])
    candidate_ids = set()
    for token, _df in known_by_df:
        candidate_ids.update(index.token_to_ids[token])
        if len(candidate_ids) >= CANDIDATE_ID_BUDGET:
            break
    query_base_weights = _query_weights(
        query_base_tokens, index.token_idf, index.max_idf)
    query_base_mass = sum(query_base_weights.values())
    # Region tokens on EITHER side only ever add to the score, never
    # subtract -- see _build_index's own comment for why region can't
    # be folded unconditionally into candidate_mass/query_mass the way
    # producer/name tokens are. A region token counts only once it's
    # confirmed to be meaningful for THIS (query, candidate) pair:
    # present on the OTHER side somewhere (base text or region field),
    # not just nominally "a region token" -- confirmed real motivating
    # case: wines.region="Red Bordeaux" (a broad colour/category tag,
    # not a specific appellation) on the true Grand-Puy-Lacoste row
    # was diluting coverage_candidate relative to a near-empty,
    # condition-note-junk candidate row with no region text to dilute
    # at all (lot 3, catalog #285, 2026-12-19) -- the junk row should
    # never have been rewarded just for having nothing to lose points
    # on. A second confirmed case goes the other way: a catalog's own
    # wine_text often already names the appellation that wines.region
    # holds verbatim (e.g. "1er cru «...», Chambolle-Musigny" matching
    # a candidate whose region is "Chambolle-Musigny") -- that overlap
    # IS real signal and should count, just not as an unconditional
    # mass addition that penalizes a candidate for a region mismatch.
    #
    # The two sides' bonuses are computed SEPARATELY, not from one
    # shared ``matched_region`` set -- confirmed real bug in an earlier
    # version of this block: a query region token that happens to sit
    # in the CANDIDATE's own base tokens (e.g. query region
    # "Chambolle-Musigny" against a candidate named "Chambolle-Musigny
    # Les Amoureuses") was excluded from the shared set entirely
    # (correctly, for the candidate side, since it's already counted
    # in base_mass) -- but that same exclusion then ALSO dropped it
    # from the query-side bonus, so it was missing from query_weights
    # altogether and the real overlap never reached the intersection
    # at all, not even as a wash. Every token added to either bonus is
    # by construction already one of the CANDIDATE's own base_tokens/
    # region_tokens, so it's already a key in index.token_idf -- no
    # separate per-query idf lookup table needed.
    scored = []
    for wine_id in candidate_ids:
        row = index.rows_by_id[wine_id]
        cand_region_bonus = (
            (row["region_tokens"] & all_query_tokens) - row["base_tokens"])
        query_region_bonus = (
            (query_region_tokens & (row["base_tokens"] | row["region_tokens"]))
            - query_base_tokens)
        candidate_tokens = row["base_tokens"] | cand_region_bonus
        candidate_mass = row["base_mass"] + sum(
            index.token_idf[t] for t in cand_region_bonus)
        query_weights = query_base_weights
        query_mass = query_base_mass
        if query_region_bonus:
            query_weights = {
                **query_base_weights,
                **{t: index.token_idf[t] for t in query_region_bonus}}
            query_mass = query_base_mass + sum(
                index.token_idf[t] for t in query_region_bonus)
        score = _score(query_weights, query_mass, candidate_tokens, candidate_mass)
        if score >= min_score:
            scored.append((row, score))
    # Deterministic tie-break: sort key is (rounded score, priceable
    # observation count, stable_key) -- see _WineIndex's own docstring
    # for why ties are common (identical producer+name token sets) and
    # why leaving the order to set/dict iteration is a real bug, not a
    # cosmetic one (it can flip which candidate lands in/out of
    # top_n). The priceable count breaks ties toward the candidate with
    # more real market history to compare against -- vintage-specific
    # count first when the caller passed a vintage (the more relevant
    # number when it's known), falling back to the vintage's own count
    # being 0/absent, then the wine's total count; stable_key is the
    # final, purely-for-determinism tiebreaker (never a quality signal).
    def _tie_break(pair):
        row, score = pair
        wine_id = row["wine_id"]
        vintage_count = (
            index.priceable_by_wine_vintage.get((wine_id, vintage), 0)
            if vintage is not None else 0)
        total_count = index.priceable_by_wine.get(wine_id, 0)
        return (round(score, 6), vintage_count, total_count, row["stable_key"])

    scored.sort(key=_tie_break, reverse=True)
    return [
        WineSuggestion(
            candidate=WineCandidate(
                wine_id=row["wine_id"], stable_key=row["stable_key"],
                canonical_name=row["canonical_name"],
                producer=row["producer"], region=row["region"]),
            score=float(score))
        for row, score in scored[:top_n]
    ]


def resolve_stable_key(conn, stable_key):
    """Live-verify a client-supplied stable_key against the current
    ``wines`` table -- used by PATCH confirm/rematch, which must NEVER
    accept a raw wine_id (unstable across rebuilds, see data/
    build_wines.py) and must never trust a stable_key the client sent
    without checking it still resolves to a real wine right now (it may
    have drifted via absorption or a curated MERGE override since the
    candidate list was generated). Returns a WineCandidate or None."""
    row = conn.execute(
        "SELECT id, stable_key, canonical_name, producer, region"
        " FROM wines WHERE stable_key = ?", (stable_key,)).fetchone()
    if row is None:
        return None
    return WineCandidate(
        wine_id=row["id"], stable_key=row["stable_key"],
        canonical_name=row["canonical_name"], producer=row["producer"],
        region=row["region"])

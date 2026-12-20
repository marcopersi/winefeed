"""Live, read-only fetch of an OPEN (not-yet-closed) auction's lots from
the shared 'weinauktion' platform (Steinfels, Weinboerse.ch) -- Phase 4a
Wave-1 pilot houses for the Katalog-Scanner.

Adapted from ingest/fetchers/weinauktion.py's own JSON parsing (same
platform, same ``GET /api/lots?cat_id=...`` endpoint), but deliberately
NOT importing that module: ingest/ has its own requirements.txt and is a
separate CI job from api/, same isolation rationale as api/normalize.py's
own docstring.

Structurally different from that module's ``fetch()``, by design:
- NO closed-auction gate -- the whole point here is to read an auction
  BEFORE it closes (see ingest/fetchers/weinauktion.py's own docstring:
  a real archived pre-fix backup proved this exact endpoint already
  returns estimate_low/estimate_high with hammer_price null for an open
  auction; only the ARCHIVING step was ever gated on close).
- Never archives/persists anything -- a transient read for one admin's
  scan, no write to anything outside the caller's own response.
"""
import re

import httpx
from fastapi import HTTPException

from bottle_size import parse_bottle_size_dl

API_VERSION = "2.3"
PAGE_SIZE = 50
# Safety cap against a malformed/hostile upstream $totalPages looping
# this request indefinitely -- NOT just a theoretical concern: the
# previous value (50, i.e. 2500 lots) was itself silently truncating a
# real auction (confirmed real, steinfels api-840, 2026-12-19:
# $totalCount=3045 across $totalPages=61, more than a third of a page
# over the old cap, dropped with no signal at all). fetch_open_lots
# raises instead of truncating silently if even this generous a cap
# is somehow exceeded.
_MAX_PAGES = 400

# Exact base URLs registered for these two houses in
# ingest/fetchers/__init__.py -- hand-synced, not imported (see module
# docstring).
BASE_URLS = {
    "steinfels": "https://auktionen.steinfelsweine.ch",
    "weinboerse": "https://auktion.weinauktion.ch",
}

_AUCTION_ID_RE = re.compile(r"[?&]cat_id=(\d+)")
_STRIP_HTML_RE = re.compile(r"<[^>]+>")
# 1500-2099, not just 1900-2099 -- these are collectible-wine
# auctions, pre-1900 vintages are real lots (confirmed, steinfels
# api-840 lot 236: Château Lafite Rothschild 1870).
_YEAR_RE = re.compile(r"\b(1[5-9]|20)\d{2}\b")
_BR_SPLIT_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_QTY_SEG_RE = re.compile(r"^(\d+)\s+(.+)$")
_EXPLICIT_SIZE_RE = re.compile(
    r"^(\d+(?:[.,]\d+)?)\s*(cl|ml|l)\b[-\s]*", re.IGNORECASE)
# A trailing explicit size anywhere later in the segment (e.g. "impériale
# 6-liter OWC" -- the format word comes first here, unlike the usual
# "<qty> <format>" order), tried only after the leading-word match fails
# bottle_size's own vocabulary check.
_SIZE_ANYWHERE_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)[-\s]*(cl|ml|l|liter|litre)\b", re.IGNORECASE)
_FORMAT_WORD_RE = re.compile(r"^([A-Za-z]+)")
# "double magnum"/"double magnums" -- two separate words for a format
# bottle_size.py's vocabulary only knows as one concatenated word
# ("doublemagnum"), confirmed real and common (steinfels).
_DOUBLE_MAGNUM_RE = re.compile(r"^double\s+magnums?\b", re.IGNORECASE)
# "24 3/8 Flaschen" -- a fraction-of-a-standard-bottle format, confirmed
# real and common (live-verified 2026-12-19 against the same archived
# weinboerse catalog, ~60% of that catalog's size-less residual lots).
# Resolved to a synthesized "<cl>cl" text rather than a dl value
# directly, so it still flows through bottle_size.parse_bottle_size_dl
# like every other bottle_size_text this module returns.
_FRACTION_FLASCHE_RE = re.compile(r"^(\d+)/(\d+)\s+Flaschen?\b", re.IGNORECASE)
_STANDARD_BOTTLE_CL = 75.0

# Producer/wine/vintage splitting, vendored (not imported, same
# isolation rationale as this module's own docstring) from data/
# build_db.py's _wb_parse_description -- confirmed real need
# (calibration backtest against a real closed auction, weinboerse
# #303, 2026-12-19): leaving producer/region always None and feeding
# the WHOLE flattened description -- quantity text, condition notes,
# critic scores, provenance marketing blurbs ("aus dem legendären
# Weinkeller des Old Swiss House") all included -- straight into
# wine_match.suggest_wines() scored only 19.6%/37.3% top-1/top-5
# against a real past auction's resolved wine_ref_ids, far below the
# plan's 80% top-5 gate; Denz's dedicated catalog parser strips the
# equivalent noise before ever calling suggest_wines(), and this
# source needs the same treatment, not a scorer change.
#
# Unlike _wb_parse_description's own two-source dispatch (an
# optional "<category> / <PRODUCER>" header line vs. a bare producer
# first line), the live API's own ``description`` field is confirmed
# bare-style always (plain ``<br>``, never ``<br />``, across all
# 1,838 lots of a real closed auction) -- so only that branch is
# vendored here.
_WB_JAHRGANG = re.compile(r"^Jahrgang:\s*(.+)$", re.IGNORECASE)
_WB_YEAR = re.compile(r"^\d{4}$")
# Case-sensitive on purpose: the source always writes these markers
# uppercase, and case-insensitive matching turns "Pays d'Oc"
# (Languedoc) into a false OHK hit ("Oc" at the end, both \b
# boundaries hold).
_WB_OHK = re.compile(
    r"(?:,|\s+in)?\s*(?:\d+er\s+)?\b(?:OHK|OC|OWC|CBO)\b\.?"
    r"(?:\s*\([^)]*\))?\s*$")
_WB_MULTI_WINE = re.compile(r"(\d+)x\s+([^,]+?)(?=,|$)")
_WB_SCORE = re.compile(r"^RP\s*[\d.+\-]+$", re.IGNORECASE)
_WB_CM = re.compile(r"^\d+(?:[.,]\d+)?\s*cm$", re.IGNORECASE)
# Condition/fill-level shorthand that mimics the "<N>x <wine>"
# mixed-wine pattern (e.g. "4x befleckt, 1x defekt" = "4 bottles
# stained, 1 defective label", not two different wines) -- excluded
# from the mixed-lot count so a condition-heavy single-wine lot isn't
# mistaken for a multi-wine one.
_WB_CONDITION_WORDS = {
    "befleckt", "defekt", "geschürft", "angegraut", "kellergrau",
    "zerknittert", "oxidiert", "verfärbt", "beschädigt", "hs", "ts",
    "vts", "ms", "in", "hf", "etikett", "etiketten", "kapsel",
    "kapseln",
}
_WB_LEADING_SIZE = re.compile(r"^\d+(?:[.,]\d+)?\s*L\s+", re.IGNORECASE)
# A sub-item is often "<N>x <year> <Wine>, ..." (e.g. "1x 2014
# Lupicaia Toscana IGT, Castello del Terriccio") -- confirmed real,
# without stripping this the leading year made the whole sub-item
# fail the uppercase-first-letter check below and silently miss a
# genuine multi-wine lot (weinboerse #303 lot 1360, 2026-12-19).
_WB_LEADING_YEAR = re.compile(r"^(?:1[5-9]|20)\d{2}\s+")
# A segment that is PURELY a list of years (optionally "<N>x "-
# prefixed), e.g. "2x 2015, 2x 2017, 2x 2019" -- deliberately narrow:
# a year mentioned INSIDE otherwise-real wine-identifying text (e.g.
# "Les Grands Champs Extra Brut #16, dég. 2020" -- a Champagne
# disgorgement date, not a second vintage) must never be swept into
# the ambiguous-multi-vintage count below, confirmed real regression
# (weinboerse #303 lot 3, 2026-12-19: wrongly flagged mixed_lot).
_WB_YEAR_LIST_RE = re.compile(
    r"^(?:\d+x\s*)?(?:1[5-9]|20)\d{2}(?:\s*,\s*(?:\d+x\s*)?(?:1[5-9]|20)\d{2})*[,.:;]?$",
    re.IGNORECASE)
# Steinfels-only (see _parse_producer_and_wine's docstring): a
# classification/region segment ending in its vintage, e.g. "Cru
# Bourgeois Saint-Estèphe, 2014" or "1er Cru Pauillac, 1982" (comma
# before the year optional, confirmed real both ways).
_STEINFELS_REGION_VINTAGE = re.compile(r"^(.+?),?\s+((?:1[5-9]|20)\d{2})$")
# "<N>x <year>, <condition notes>" -- a vertical sub-item whose
# "wine name" position is just condition shorthand, not a real
# subwine (see _wb_is_real_subwine); still carries a real vintage
# that must count toward the ambiguous-vertical check.
_STEINFELS_VINTAGE_SUBITEM = re.compile(r"^\d+x\s+(?:1[5-9]|20)\d{2}\b")
# "Mixed Lots / MIXED LOT", "WinePROOF / WinePROOF", any "CHOIX DE
# <region>" (a themed assortment) and its German equivalent "AUSWAHL
# <region>" are not real producers -- the house's own catalog
# category, repeated as a placeholder where no single producer
# applies.
_WB_PLACEHOLDER_PRODUCER = re.compile(
    r"^(MIXED LOT|WINEPROOF|CHOIX DE .+|AUSWAHL\b.*)$", re.IGNORECASE)
_BOLD_SEG_RE = re.compile(r"<b>(.*?)</b>", re.IGNORECASE | re.DOTALL)


def _wb_is_real_subwine(group):
    # A sub-item is sometimes "<N>x <size>L <Wine>, ..." (e.g. "1x
    # 0.75L Pinot Noir Monolith, Obrecht") or "<N>x <year> <Wine>,
    # ..." -- strip either before judging whether what follows looks
    # like a real wine name.
    g = _WB_LEADING_YEAR.sub("", _WB_LEADING_SIZE.sub("", group.strip()))
    if not g or not g[0].isupper():
        return False
    first_word = re.split(r"[\s/]", g, maxsplit=1)[0].lower().rstrip(".,")
    return first_word not in _WB_CONDITION_WORDS


def _parse_producer_and_wine(raw_description, house=None):
    """Split a lot's raw HTML ``description`` into (producer, wine,
    vintage, region, mixed_lot).

    Weinboerse (``house != "steinfels"``) always carries the vintage
    as its OWN separate ``<br>`` segment, and ``region`` is always
    None here -- this source's bare-style description never carries a
    separate region header line (unlike data/build_db.py's other,
    "<category> / <PRODUCER>"-style source) -- kept in the return
    shape anyway for parity with catalog_sources.denzauktionen's own
    lot dict.

    Steinfels (``house == "steinfels"``) uses a DIFFERENT layout for
    the same underlying JSON API -- confirmed real via a 30-lot census
    of a real closed auction (api-840, 2026-12-19): there is usually
    no separate wine-name line at all, just producer then ONE segment
    combining classification/region and vintage together (e.g. "Cru
    Bourgeois Saint-Estèphe, 2014", "1er Cru Pauillac, 1982"). Only
    for this house, a trailing ", <year>" on a wine-identifying
    segment is peeled into vintage+region instead of staying in the
    wine text -- gated on ``house`` rather than applied unconditionally
    because weinboerse wine names can themselves end in a year that is
    NOT the vintage (a Champagne disgorgement date, e.g. "dég. 2020"),
    and there this fallback only ever runs when weinboerse's own
    separate vintage segment was never found, i.e. for a true NV wine
    -- it would misread "dég. 2020" as the vintage.

    The producer is always the FIRST ``<br>``-separated segment, in
    caps; everything up to (not including) the FIRST segment after it
    that's itself bold (the quantity segment, e.g. "<b>6
    Flaschen</b>") is wine-identifying text; everything AFTER the
    quantity segment (condition notes, critic scores, provenance
    marketing prose) is dropped -- confirmed regular across all 1,838
    lots of a real closed auction (weinboerse #303, 2026-12-19), see
    this module's own comment above _WB_JAHRGANG for why.

    A lot gets ``mixed_lot=True`` (and producer/wine/vintage all
    None -- there's no single true wine to match, same convention as
    catalog_sources.denzauktionen's own Total/Mix-Lot handling) when
    ANY of: the producer is a known placeholder (MIXED LOT/CHOIX DE
    .../AUSWAHL ...); the quantity segment says "Diverse"; two or more
    real (not a condition-word or bare year) "<N>x <wine>" sub-items
    appear; or more than one bare year appears among the wine-
    identifying segments (an ambiguous vertical -- confirmed real,
    e.g. "2x 2015, 2x 2017, 2x 2019" naming the SAME wine across three
    vintages under one lot number, so neither "pick the first year"
    nor "drop the vintage but still match the wine text" is safe).

    Confirmed real, needing the placeholder case specifically
    (2026-12-19): a placeholder-producer assortment lists its real
    sub-items AFTER the quantity segment, not before (e.g. "<b>CHOIX
    DE SAUTERNES</b><br><b>3 Flaschen</b><br><br>2x 1956 Gilette,<br>
    1x 1975 Suduiraut;<br>..."), unlike every other lot -- without
    this, the "everything after quantity is noise" rule would leave
    both producer and wine None here, and fetch_open_lots' own "wine
    is None" fallback would then reintroduce the full flattened
    description (quantity text, condition notes and all) instead of
    recognizing it as the mixed lot it is."""
    segments = re.split(r"<br\s*/?>", raw_description or "", flags=re.IGNORECASE)
    texts = [_strip_html(seg) for seg in segments]
    bold_indices = [
        i for i, seg in enumerate(segments) if _BOLD_SEG_RE.search(seg) and texts[i]]
    if not bold_indices:
        return None, None, None, None, False
    producer_text = texts[bold_indices[0]] or None
    quantity_idx = bold_indices[1] if len(bold_indices) > 1 else len(texts)
    quantity_text = texts[quantity_idx] if quantity_idx < len(texts) else ""
    middle = [t for t in texts[bold_indices[0] + 1:quantity_idx] if t]
    tail = [t for t in texts[quantity_idx + 1:] if t]

    is_placeholder = bool(
        producer_text and _WB_PLACEHOLDER_PRODUCER.match(producer_text.strip()))
    is_diverse_qty = bool(
        re.search(r"diverse\b|div\.?\s*$", quantity_text.strip(), re.IGNORECASE))
    content_segments = (middle + tail) if is_placeholder else middle

    vintage = None
    lone_subitem_vintage = None
    years_found = 0
    multi_wine_hits = 0
    wine_parts = []
    for seg in content_segments:
        if _WB_SCORE.match(seg) or _WB_CM.match(seg):
            continue
        multi_wine_hits += sum(
            1 for _, g in _WB_MULTI_WINE.findall(seg) if _wb_is_real_subwine(g))
        match = _WB_JAHRGANG.match(seg)
        if match:
            vtext = match.group(1).strip()
            if _WB_YEAR.match(vtext):
                years_found += 1
                if vintage is None:
                    vintage = int(vtext)
            else:
                # A mixed-vintage "Jahrgang: 1x 2011, 1x 2012" list --
                # not worth a per-vintage split, just count it toward
                # the ambiguity check below.
                years_found += len(_YEAR_RE.findall(vtext))
            continue
        # A segment that's PURELY a year-list (see _WB_YEAR_LIST_RE's
        # own comment) counts every year it carries toward the
        # ambiguity check -- confirmed real gap this catches: "2x
        # 2015, 2x 2017, 2x 2019" (a same-wine vertical, one single
        # <br> segment) carries three years but never matches
        # _WB_YEAR's stricter whole-segment "^\d{4}$" pattern.
        if _WB_YEAR_LIST_RE.match(seg):
            seg_years = [m.group(0) for m in _YEAR_RE.finditer(seg)]
            years_found += len(seg_years)
            if vintage is None and len(seg_years) == 1 and _WB_YEAR.match(seg):
                vintage = int(seg)
            continue
        # A "<N>x <year>, <condition notes>" sub-item (Steinfels'
        # vertical-lot sub-item shape, e.g. "1x 1978, hs, lstl, ldl")
        # is NOT a real subwine (_wb_is_real_subwine correctly rejects
        # it, condition abbreviations aren't a wine name) and isn't a
        # pure year-list either (the trailing condition notes aren't
        # years) -- without this it fell through to wine_parts
        # untouched, silently missing the ambiguous-vertical signal
        # entirely (confirmed real, api-840 lot 57: "1x 1978...<br>2x
        # 1982...<br>1x 1994..." never got flagged mixed).
        sub_item_year = _STEINFELS_VINTAGE_SUBITEM.match(seg)
        if sub_item_year:
            years_found += 1
            # A SINGLE such sub-item (not a vertical -- that's caught
            # by years_found/multi_wine_hits >= 2 below) still carries
            # a real, single vintage, e.g. "12x 1996 OWC" with no
            # other vintage-bearing segment in the lot -- track it
            # separately so it can be used as a fallback below without
            # misreading an actual multi-vintage lot's FIRST year as
            # the vintage.
            lone_subitem_vintage = int(sub_item_year.group(0)[-4:])
            continue
        wine_parts.append(seg)

    mixed_lot = (
        is_placeholder or is_diverse_qty
        or multi_wine_hits >= 2 or years_found >= 2)
    if mixed_lot:
        return None, None, None, None, True
    if vintage is None and years_found == 1 and lone_subitem_vintage is not None:
        vintage = lone_subitem_vintage

    region = None
    if house == "steinfels" and vintage is None:
        for i, part in enumerate(wine_parts):
            match = _STEINFELS_REGION_VINTAGE.match(part)
            if match:
                vintage = int(match.group(2))
                region = match.group(1).strip().rstrip(",") or None
                del wine_parts[i]
                # Everything else in wine_parts at this point is
                # condition notes, not wine-identifying text --
                # confirmed real via a 30-lot census of a real closed
                # auction (api-840, 2026-12-19): once a lot's
                # region+vintage line is found, there is never a
                # separate genuine wine-name line left alongside it,
                # only prose like "hs, stl, hdl, dc, Signs of seepage,
                # Capsule cut, vintage on cork clearly visible" or
                # "mn (Nicolas?) bn, lstl, neutral capsule". An
                # earlier, abbreviation-token-shaped regex here was a
                # near no-op (an unbounded repeated optional group
                # matches any plain-letter word by splitting it into
                # several short chunks) and left prose like this in
                # the wine text -- dropping the whole remainder is
                # simpler and, since no counter-example without a
                # region+vintage match has been seen, safe.
                wine_parts = []
                break

    wine_name = " ".join(wine_parts).strip() or None
    if wine_name is None:
        # First-growth-style lots: the producer name alone is the
        # wine, no separate wine-name line at all (confirmed real,
        # same pattern data/build_db.py's own _wb_parse_description
        # handles) -- fall back to the producer rather than let the
        # caller's own "wine is None" fallback reintroduce the whole
        # noisy flattened description.
        wine_name = producer_text
    if wine_name:
        match = _WB_OHK.search(wine_name)
        if match:
            wine_name = wine_name[:match.start()].strip() or None
    return producer_text, wine_name, vintage, region, False


def extract_auction_id(url_or_id):
    """Accept either a bare numeric id or a full URL containing
    ``cat_id=<n>`` (the catalog/lots API URL, or a page the admin copied
    that query param from) and return the numeric id as a string.
    Raises HTTPException(422) if neither form is recognized."""
    text = str(url_or_id).strip()
    if text.isdigit():
        return text
    match = _AUCTION_ID_RE.search(text)
    if match:
        return match.group(1)
    raise HTTPException(
        422, "could not find an auction/catalog id (cat_id=...) in the "
             "given value")


def _strip_html(text):
    return _STRIP_HTML_RE.sub(" ", text or "").strip()


def _year_in(text):
    match = _YEAR_RE.search(text or "")
    return int(match.group(0)) if match else None


def _parse_quantity_and_size(raw_description):
    """Best-effort 'N <format>' extraction from a lot's own RAW (HTML)
    ``description`` field -- NOT the already-flattened ``wine`` display
    text. Confirmed real, live-verified 2026-12-19 against an archived
    weinboerse lot (Steinfels_Weinboerse_PRE_ENDGATE_BACKUP_20261207/
    weinboerse_303.json.bak): the quantity+format is its own ``<br>``-
    separated segment, e.g. ``"<b>BOLLINGER</b><br>James Bond 007
    Edition Brut Millesime<br>2009<br><b>2 Flaschen</b><br>..."`` -- the
    producer/wine-name/vintage segments come BEFORE it, so matching at
    the very start of the whole (flattened) description -- what an
    earlier version of this function did -- never finds it. Mirrors
    data/build_db.py's own ``_weinauktion_parse_qty_size``: split on
    ``<br>``, try each stripped segment in turn, return on the first
    one that looks like '<qty> <format>'.

    A "Diverse" quantity segment (e.g. "5 Diverse", "2 Diverse") marks a
    mixed assortment of different wines/formats under one lot number,
    confirmed real -- quantity is still meaningful, but no single bottle
    format applies, so ``bottle_size_text`` stays ``None`` rather than
    guessing "Flasche".

    Returns ``(quantity, bottle_size_text)`` -- ``bottle_size_text`` is
    the matched RAW fragment (e.g. "Magnum"), left for the caller to run
    through bottle_size.parse_bottle_size_dl uniformly, the same as
    every other catalog input path (file/CSV upload). Returns ``(None,
    None)`` when no segment matches at all (a known, accepted residual
    -- confirmed ~0.6% in data/build_db.py's own docstring for the
    equivalent real-data case).

    Regression (confirmed real, live-verified 2026-12-19): a segment
    that merely STARTS with a digit is not necessarily the real
    quantity+format segment -- e.g. a producer's own numeric cuvée code
    ("11111 (Merlot)<br>2020<br><b>6 Flaschen</b>") also matches '<N>
    <rest>' and, naively taken on first match, would wrongly report
    quantity=11111 for a lot whose real catalog-stated quantity is 6.
    Every candidate segment is therefore validated against
    bottle_size.parse_bottle_size_dl before being accepted; an
    unvalidated candidate is kept only as a last-resort fallback
    (quantity still reported, size left unknown) if no later segment
    validates."""
    if not raw_description:
        return None, None
    fallback = None
    for seg in _BR_SPLIT_RE.split(raw_description):
        text = _strip_html(seg)
        if not text:
            continue
        match = _QTY_SEG_RE.match(text)
        if not match:
            continue
        quantity = int(match.group(1))
        rest = match.group(2).strip()
        if rest.lower().startswith("diverse"):
            return quantity, None  # explicit, authoritative "mixed" marker
        fraction_match = _FRACTION_FLASCHE_RE.match(rest)
        if fraction_match:
            cl_value = (_STANDARD_BOTTLE_CL * int(fraction_match.group(1))
                        / int(fraction_match.group(2)))
            return quantity, f"{cl_value:g}cl"
        double_magnum_match = _DOUBLE_MAGNUM_RE.match(rest)
        if double_magnum_match:
            return quantity, "doublemagnum"
        size_match = _EXPLICIT_SIZE_RE.match(rest)
        if size_match:
            return quantity, size_match.group(0).strip(" -")
        word_match = _FORMAT_WORD_RE.match(rest)
        candidate = word_match.group(1) if word_match else None
        if candidate and parse_bottle_size_dl(candidate) is not None:
            return quantity, candidate
        anywhere_match = _SIZE_ANYWHERE_RE.search(rest)
        if anywhere_match:
            # e.g. "6-liter" -- the hyphen confuses
            # bottle_size.parse_bottle_size_dl's own "<N> l" regex,
            # which only tolerates whitespace between the number and
            # the unit, not a hyphen.
            return quantity, anywhere_match.group(0).replace("-", " ").strip()
        if fallback is None:
            fallback = (quantity, candidate)
    return fallback if fallback is not None else (None, None)


def fetch_open_lots(house, auction_url_or_id):
    """Fetch every lot of the given (possibly still-open) auction, live,
    with no archival side effect. Returns (lots, skipped_count) -- the
    same return contract as catalog_sources.denzauktionen's file parser
    (skipped_count is always 0 here, see below). Each returned dict is
    the shared RawCatalogLot shape: lot_no, wine, producer, region,
    vintage, quantity, estimate_low, estimate_high, currency,
    bottle_size, description, mixed_lot. ``producer``/``wine``/
    ``vintage``/``mixed_lot`` are split out of the raw HTML description
    via _parse_producer_and_wine (see its own docstring) -- an earlier
    version of this function left producer/region always None and fed
    the whole flattened description as "wine", which calibration
    against a real closed auction showed performs far below the plan's
    80% top-5 gate (see _parse_producer_and_wine's own comment).
    ``region`` stays None -- this source's description never carries a
    separate region line.

    Raises HTTPException(400) for an unregistered house, (422) for an
    unparseable auction id, (502) if the upstream API can't be reached
    or returns something unparseable, (404) if the auction has no lots
    at all."""
    base_url = BASE_URLS.get(house)
    if base_url is None:
        raise HTTPException(
            400, f"no live-fetch source registered for house {house!r}")
    auction_id = extract_auction_id(auction_url_or_id)
    headers = {"accept": "text/json", "x-api-version": API_VERSION}
    lots = []
    currency = None
    page = 1
    total_pages = 1
    try:
        with httpx.Client(timeout=20.0) as client:
            while page <= total_pages and page <= _MAX_PAGES:
                url = (f"{base_url}/api/lots?cat_id={auction_id}"
                       f"&my=false&s=&consignments_only=false"
                       f"&$sortby=lot_number&$sortdir=asc"
                       f"&$page={page}&$maxpagesize={PAGE_SIZE}")
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                body = resp.json()
                if not isinstance(body, dict):
                    raise HTTPException(
                        502, f"unexpected response shape from {house}")
                items = body.get("items") or []
                if page == 1:
                    related = body.get("@related") or {}
                    auctions = related.get("auctions") or []
                    if auctions:
                        currency = auctions[0].get("currency")
                    total_pages = int(body.get("$totalPages") or 1)
                for item in items:
                    raw_desc = item.get("description")
                    quantity, bottle_size = _parse_quantity_and_size(raw_desc)
                    producer, wine, vintage, region, mixed_lot = (
                        _parse_producer_and_wine(raw_desc, house=house))
                    # A bare fallback to the flattened description
                    # ONLY when _parse_producer_and_wine found no bold
                    # markup at all to split on -- NOT for a
                    # recognized mixed lot (wine/producer are None
                    # there ON PURPOSE, see that function's own
                    # docstring; falling back would silently
                    # reintroduce the quantity/condition-note noise it
                    # was built to drop).
                    if wine is None and not mixed_lot:
                        wine = _strip_html(
                            item.get("shortDescription") or raw_desc or "") or None
                        # Only trust a lone year as the vintage -- two
                        # or more (a vertical/assortment) is
                        # ambiguous, same rule as the structured path.
                        found_years = [m.group(0) for m in _YEAR_RE.finditer(wine or "")]
                        vintage = int(found_years[0]) if len(found_years) == 1 else None
                    lots.append({
                        "lot_no": str(item.get("number") or ""),
                        "wine": wine,
                        "producer": producer,
                        "region": region,
                        "vintage": vintage,
                        "quantity": quantity,
                        "estimate_low": item.get("basePrice"),
                        "estimate_high": item.get("upperBasePrice"),
                        "currency": currency,
                        "bottle_size": bottle_size,
                        "description": raw_desc,
                        "mixed_lot": mixed_lot,
                    })
                page += 1
    except httpx.HTTPError as exc:
        raise HTTPException(
            502, f"failed to fetch {house} auction {auction_id}: {exc}") from None
    if not lots:
        raise HTTPException(
            404, f"no lots found for {house} auction {auction_id}")
    if page <= total_pages:
        # The loop stopped at _MAX_PAGES with more real pages left --
        # fail loudly rather than silently hand back a truncated
        # catalog (confirmed real risk, see _MAX_PAGES' own comment).
        raise HTTPException(
            502, f"{house} auction {auction_id} has {total_pages} pages, "
                 f"exceeding the {_MAX_PAGES}-page safety cap -- only "
                 f"{len(lots)} lots were fetched")
    # Every item becomes a lot here (unlike catalog_sources.denzauktionen's
    # file parser, a structured JSON source never drops a whole row) --
    # skipped_count instead counts lots with no quantity recognized at
    # all, the same "real row this parser couldn't fully handle" signal,
    # for the same (lots, skipped_count) return contract.
    skipped_count = sum(1 for lot in lots if lot["quantity"] is None)
    return lots, skipped_count

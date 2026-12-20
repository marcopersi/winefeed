"""PDF catalog parser for Denz Weine / Wermuth S.A. (Phase 4a Wave-1
pilot house) -- the one Wave-1 house with no live pre-sale API/HTML to
read (unlike Steinfels/Weinboerse.ch, see catalog_sources/weinauktion
.py): denzauktionen.ch only ever publishes a downloadable pre-sale
catalog PDF/Excel for the next auction, under /bevorstehende-auktionen/.

Vendored and adapted from data/build_db.py's own
``_wermuth_parse_catalog_pdf`` -- confirmed, live-verified 2026-12-19:
Denz's CURRENT pre-sale catalog PDF (auction #298, fetched from
denzauktionen.ch) uses EXACTLY the layout that function was written for:
a sticky wine-name header line, an optional appellation/producer line,
then one or more numbered lot lines inheriting that header, each ending
in "<qty> <unit>, <vintage>[, OHK] pro Lot CHF <low>-<high>" with no
hammer price (the auction hasn't happened yet).

Deliberately NOT importing data/build_db.py (a large script with its own
heavy numpy/pandas/scipy dependency chain api/ intentionally doesn't
carry) -- the regex-based line parser is vendored/adapted instead, same
isolation rationale as api/normalize.py's own docstring.

The header line is split at its bottling-code token (AC/MC, MO/DAC,
...) into clean wine/producer/region fields -- see _split_wine_header
-- rather than left as one blob: passing the classification jargon
that always follows the code into wine_match.suggest_wines's "wine
text" diluted real matching weight enough to bury marquee châteaux
(Margaux, Latour, ...) out of the top-N entirely (confirmed live
against the real wines table). The full, unsplit header is still kept
per lot (as ``description``, see parse_catalog_pdf) for storage/
display. Mix-Lot detection is kept too, since that's a useful signal
for the review UI (a mixed-assortment lot is never going to
fuzzy-match a single real wine well, but flagging it explicitly is
cheaper than relying on that implicitly).

Text extraction uses pdfplumber (pure Python, pip-installable), NOT
pdftotext/poppler-utils like the original data/build_db.py path -- that
would add a system-binary dependency this admin-only, locally-run
feature doesn't need. The vendored parser below works on already-
extracted plain text lines and never relies on exact column
x-coordinates, only on line content/order, so this extraction-tool swap
is expected to be safe -- but has not been exhaustively cross-checked
against every historical Denz PDF layout. The calibration step (api/
test_catalog_sources_denzauktionen.py, run against a real downloaded
catalog before merge) is what actually verifies this on a real
document, not this module's own unit tests alone.
"""
import io
import re

import pdfplumber
from fastapi import HTTPException

_UNIT_DL = {
    "flasche": 7.5, "flaschen": 7.5,
    "magnumflasche": 15.0, "magnumflaschen": 15.0, "magnum": 15.0,
    "doppelmagnum": 30.0, "doppelmagnumflasche": 30.0,
    "jeroboam": 50.0, "jeroboamflasche": 50.0,
    "impériale": 60.0, "imperiale": 60.0,
}
_UNIT_PAT = (r"Dutzend\s+Flaschen|Flaschen?|Magnumflaschen?|Magnum|"
             r"Doppelmagnum(?:flaschen?)?|Jeroboam(?:flaschen?)?|"
             r"Impériale|Imperiale")
_ESTIMATE_RE = re.compile(
    r"(?:Sfr\.?|CHF)\s*([\d'’.,]+)\s*-\s*([\d'’.,]+)\s*$",
    re.IGNORECASE)
_PRO_UNIT_RE = re.compile(r"\bpro\s+\S+\s*$", re.IGNORECASE)
_QTY_UNIT_RE = re.compile(
    r"^(\d+)\s*(" + _UNIT_PAT + r")\s*$", re.IGNORECASE)
# A whole comma-separated clause that is an OHK/condition/critic-score
# note rather than part of the qty/unit or the vintage -- confirmed
# real, live-verified 2026-12-19 against denzauktionen.ch's actual
# pre-sale catalog PDF (auction #298): "OHK"/"OC"/"MS" (original wooden
# case), "Niv. ..." (fill level/ullage, e.g. "Niv. 3 cm", "Niv. 4x VTS,
# 2x TS" -- itself sometimes containing an internal comma, which is why
# these are matched and dropped as WHOLE clauses rather than via a
# single end-anchored regex over the full remaining string), "Kapsel"/
# "E-" (capsule/label
# condition), "Etui" (presentation case), "Deg." (champagne disgorgement
# date), "Distilled"/"Vol%" (spirits-specific), or a bare parenthetical
# critic score like "(Parker 100)".
_OHK_CODE_RE = re.compile(
    r"^(?:in\s+)?(?:\d+\s*e\s*r\s+)?(?:OHK|OC|MS)\.?$", re.IGNORECASE)
_ANNOTATION_CLAUSE_RE = re.compile(
    r"^\([^)]*\)$|Niv\.|Kapsel|Etui|Deg\.|Distilled|Vol%|^E-", re.IGNORECASE)
_VINTAGE_CLAUSE_RE = re.compile(r"^(\d{4})$")
# A critic score is often glued directly onto the end of the vintage
# or OHK-code clause with no comma of its own (e.g. "1989 (Parker
# 100)", "3er OHK (Parker 100)") -- peeled off before judging that
# clause, rather than requiring it to be its own whole clause.
_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")

_ESTATE_PREFIX = re.compile(
    r"^(Château|Chateau|Clos|Domaine|Weingut)\b", re.IGNORECASE)
_CLASSIFICATION_WORD = re.compile(
    r"grand\s+cru|cru\s+class|cru\s+bourgeois|cru\s+exceptionnel|^\d+e?r?\b",
    re.IGNORECASE)
_TRAILING_TOTAL = re.compile(r"\s+Total$")


def _classification_word_too_close_to_start(line):
    """True if _CLASSIFICATION_WORD matches within the first 10 chars of
    ``line`` -- rules out a producer-continuation line that's actually
    a region/classification clause instead."""
    m = _CLASSIFICATION_WORD.search(line)
    return bool(m and m.start() <= 10)


def _looks_like_producer_continuation(line, pending_raw, has_code,
                                       header_used):
    """True when a code-less ``line`` arriving while ``pending_raw``
    already has its own bottling code (no lot line having consumed it
    yet) is a producer-name continuation wrapped onto its own line
    without a trailing comma -- see the call site's own comment for
    confirmed real examples."""
    simple_continuation = (
        not has_code and not header_used and not line.endswith(","))
    already_has_code = bool(_BOTTLING_CODE_RE.search(pending_raw or ""))
    not_a_new_header = (
        not _ESTATE_PREFIX.match(line) and not _MIXLOT_PREFIX.match(line)
        and not _classification_word_too_close_to_start(line))
    return simple_continuation and already_has_code and not_a_new_header
_MIXLOT_PREFIX = re.compile(r"^Mix[-\s]?[Ll]ot\b", re.IGNORECASE)
# A "Je <n> ..." ("each <n> ...") line between a header and its lot
# number describes that lot's composition as several distinct items
# rather than one -- confirmed real for both a genuine mixed
# assortment of different wines (e.g. "Je 1 Magnum Syrah «Rätsel» und
# Grenache «Dirt Vernacular»", following a "... Assortment Set Box"
# header) and a vertical of several vintages of the SAME wine (e.g.
# "Je 1 Flasche 1991, 1994, 1995, 1996, 1997, 1999", for a lot whose
# own tail carries no single vintage to score against). Neither case
# is safely scoreable as one wine/vintage, so the following lot is
# flagged mixed_lot too, same as an explicit "Mix-Lot" header -- and
# the line itself must never overwrite the sticky header (it's never
# itself a wine name), same treatment as _NOTE_RE below.
_MULTI_ITEM_HINT_RE = re.compile(
    r"^Je\s+\d+\b|Assortment|Set Box", re.IGNORECASE)
# A lot line starting with "Total" (distinct from the "*" marker also
# stripped in _parse_tail) is NOT a plain single-wine lot -- confirmed
# real, live-verified 2026-12-19: it sums several immediately preceding
# wine-header lines, each itself ending in a per-wine "(<n>)" bottle
# count that adds up to the stated total (e.g. three headers ending
# "...2019 (2)" followed by "72 Total 6 Flaschen, 2019, in OHK pro Lot
# ..."). Flagged as mixed_lot the same as an explicit "Mix-Lot" header
# (see _MIXLOT_PREFIX above) -- there is no single wine identity to
# attribute this lot to, only whichever header happened to be sticky
# last, which is why it's additionally cleared below rather than kept
# as a misleading false-precision guess.
_TOTAL_LOT_PREFIX = re.compile(r"^Total\s+", re.IGNORECASE)
# The per-wine bottle count suffix on a header line that's part of such
# a group, e.g. "..., 2019 (2)" -- stripped wherever found so it never
# leaks into a wine name used for fuzzy matching.
_WINE_COUNT_SUFFIX_RE = re.compile(r"\s*\(\d+(?:x\s*[A-Z]{1,3})?\)\s*$")
# "Seite"/"^WZ[-\s]"/form-feed/stray HTML: repeating page header/footer
# noise in the extracted text, same categories data/build_db.py's own
# _WERMUTH_SKIP_LINE filters. "LOT EINHEIT SCHÄTZUNG" is the repeating
# table-header row (confirmed real, ~90 occurrences, one per page); a
# bare page number is the standalone page-number line. Neither is a
# lot line (_LOT_LINE_RE requires text after the leading number) nor a
# real wine header -- on the live PDF, every occurrence happened to be
# immediately followed by another real header before any lot line
# could reference it, so this had no effect on that document's output,
# but relying on that is fragile (a layout where a page break falls
# right after a wine header, before its own lot lines, would let one
# of these silently become the sticky wine) -- skipped explicitly.
_SKIP_LINE = re.compile(
    r"^\s*$|Seite|file:///|^WZ[-\s]|^\x0c|\.html\b|</?t[dr]>"
    r"|^LOT\s+EINHEIT\b|^\d+$")
# The "bottling code" token (AC/MC, MO/DAC, AC/MO, MO/IGT, EA/MO, ...)
# that always separates a wine's own name from its region/classification
# /producer tail -- confirmed real, live-verified 2026-12-19 across the
# whole downloaded catalog. Splitting here (see _split_wine_header)
# matters for more than display: passing the WHOLE unsplit header line
# into wine_match.suggest_wines() as "wine text" would put real
# matching weight on this classification jargon, which in turn would
# bury or exclude the correct château from the top-N entirely for
# marquee wines like Château Margaux/Latour (confirmed via a live
# spot-check against the real wines table).
#
# The PREFIX is a closed vocabulary, not "any 1-6 uppercase letters" --
# that pattern breaks on real wine names that happen to BE short
# all-caps acronyms, e.g. "DVO, MO, Napa Valley, Dalla Valle &
# Ornellaia" and "PSI, MO/DO, Ribera del Duero, ..." -- "DVO"/"PSI"
# would match the code pattern first and swallow the whole wine name
# into nothing. AC/EA/MO are the only prefixes
# observed in the downloaded catalog (counted via regex over every
# header line, 2026-12-19). The SUFFIX (after "/") is a real
# classification code, always followed by a comma then a genuine
# region/producer tail, so it's safe to open wider than the closed
# list of suffixes actually seen so far (MC/MO/DOCG/DOCa/DOQ/DOC/DO/
# DAC/AOC/IGT/VT) to any short letter token -- a second catalog will
# very likely use a classification abbreviation not yet observed here.
_KNOWN_CODE = r"(?:AC|EA|MO)(?:\s*/\s*[A-Za-z]{2,5})?"
_BOTTLING_CODE_RE = re.compile(rf"\b{_KNOWN_CODE}\s*,\s*(.+)$")
# A trailing "*" directly after the lot number (no catalog legend
# found explaining it, but the DB's own lot_no for these rows is the
# bare digits, confirmed via the real price DB) is a real, separate
# catalog convention -- confirmed real coverage gap (auction #277,
# 2026-12-19): 270 of that catalog's own lot lines carry it, and
# without the "\*?" every one of those lots silently never matched
# this regex at all (not even counted as "skipped" -- that counter
# only fires for a RECOGNIZED lot line with an unparseable tail, see
# _parse_catalog_text), clustering into whole contiguous lot-number
# ranges missing from the parser's output entirely.
_LOT_LINE_RE = re.compile(r"^(\d+)\*?\s+(.+)$")


def _split_wine_header(raw):
    """Split an accumulated, possibly multi-line-merged header string
    into (wine, producer, region). The bottling code (see
    _BOTTLING_CODE_RE) is the anchor: everything before it is the
    wine's own name, the first comma-part after it is the region, and
    the LAST comma-part after it is the producer -- UNLESS that last
    part is itself classification wording ("1er grand cru classé",
    "2ème grand cru classé (B)", ...), in which case there's no
    separately-named producer and, for an estate-prefixed wine name
    (Château/Clos/Domaine/Weingut), the wine name IS its own producer.
    Falls back to a plain last-comma split when no bottling code is
    found at all (rare, e.g. a bare "Champagne, Moët & Chandon" NV
    line) -- imperfect there (the split may land in "region" instead
    of "producer"), but both fields feed the same matching key either
    way, so nothing is silently dropped."""
    if raw is None:
        return None, None, None
    match = _BOTTLING_CODE_RE.search(raw)
    if match:
        wine = raw[:match.start()].rstrip(", ").strip()
        rest_parts = [p.strip() for p in match.group(1).split(",") if p.strip()]
    else:
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        wine, rest_parts = (parts[0], parts[1:]) if len(parts) >= 2 else (raw, [])
    region = rest_parts[0] if rest_parts else None
    producer = rest_parts[-1] if len(rest_parts) >= 2 else None
    if producer and _CLASSIFICATION_WORD.search(producer):
        producer = None
    if producer is None and wine and _ESTATE_PREFIX.match(wine):
        producer = wine
    return (wine or None), producer, region


# Annotation/condition-note wording that can appear as part of a
# multi-line-wrapped header block (confirmed real: a whisky lot's
# header can run "«Cask Strength», AC/MO, Schottland," / "Gordon &
# Company Ltd., Glasgow" / "Nr. 103/241, Distilled December 1971," /
# "Bottled January 2017 (45 Years)" across FOUR physical lines), as an
# orphaned note with nothing to attach to (confirmed real: a bare
# "Niv. TS (Parker 98)" or "Gute Farbe, Etiketten leicht beschädigt/
# beschmutzt, Kapseln leicht korrodiert" line), OR stapled directly
# onto the end of an otherwise real, COMPLETE header line (confirmed
# real: "Château Beychevelle, AC/MC, St. Julien, 1990, 2x Niv. IN, 2x
# Niv. TS" -- condition notes for each of several bottles in one lot).
# On its own this text is never itself a real wine name -- but a line
# that ALSO carries its own bottling code (see _BOTTLING_CODE_RE) is
# not "on its own": it's a real header with trailing note clauses
# glued on, and must not be discarded wholesale (see
# _strip_trailing_note_clauses and its use in _parse_catalog_text).
# "Etikette(n)" (label condition -- confirmed real, e.g. a bare
# "Etikette leicht befleckt" line) and "Magnum(flasche) Nr. <n>" (a
# numbered-bottle identifier, e.g. "Magnumflasche Nr. 1132," --
# confirmed real, never itself a wine name) are both included. So is
# a bare OHK/OC/MS condition code (see _OHK_CODE_RE) with an optional
# trailing critic-score parenthetical, appearing as its OWN physical
# line AFTER the lot line it belongs to (confirmed real on a second,
# different catalog: "267 1 Magnumflasche, 2016, pro Lot CHF
# 1200-1500" / "OHK (Parker 100)" / "268 1 Magnumflasche, 2017, pro
# Lot CHF 750-900" -- without this, "OHK (Parker 100)" wrongly became
# lot 268's own fresh header).
_NOTE_RE = re.compile(
    r"^\([^)]*\)$|Niv\.|\bKapsel|Etui|Deg\.|Distilled|Vol%|^E-|^Bottled\b"
    r"|Etikett|^Magnum\w*\s+Nr\."
    r"|^(?:in\s+)?(?:\d+\s*e\s*r\s+)?(?:OHK|OC|MS)\.?(?:\s*\([^)]*\))?$",
    re.IGNORECASE)


def _strip_trailing_note_clauses(text):
    """Pop comma-separated clauses off the end of ``text`` while each
    one matches _NOTE_RE or is a bare parenthetical (e.g. "(Parker
    98)") -- cleans a real header line with inline condition-note
    clauses stapled onto its end (see _NOTE_RE's docstring) before
    it's split into wine/producer/region, so that junk never lands in
    the producer slot via _split_wine_header's "last comma part"
    rule. Returns ``text`` unchanged if stripping would empty it out
    entirely (a defensive fallback; in practice the wine name itself
    never matches _NOTE_RE, so this shouldn't trigger)."""
    clauses = [c.strip() for c in text.split(",")]
    kept = list(clauses)
    while kept and (
            re.fullmatch(r"\([^)]*\)", kept[-1]) or _NOTE_RE.search(kept[-1])):
        kept.pop()
    return ", ".join(kept) if kept else text


def _is_header_continuation(line, pending_raw, has_code=False):
    """True when ``line`` continues the still-open ``pending_raw``
    header rather than starting a fresh new one. Three signals, most
    reliable first: (1) the header accumulated so far ends in a comma
    OR an en dash "–" -- the PDF wrapped mid-clause, confirmed
    real for a wrapped classification, bottling code, bare producer
    name (e.g. "Champagne «Cristal», AC/MO, Champagne," / "Louis
    Roederer"), or an artist-collaboration credit line ending in an en
    dash rather than a comma (e.g. "... Ferran Adrià & Carsten Höller
    –" / "Magnum Nr. 26") -- deliberately the Unicode en dash
    only, not a plain ASCII hyphen, which this same catalog's cover/
    terms-page body text uses constantly for ordinary line-wrapped
    hyphenation (confirmed real: "... an Zuver-" continuing
    "lässigkeit ..." two pages before any lot even starts) and would
    false-positive on if included; (2) the line carries classification
    wording very close to its own start AND isn't itself an estate
    name AND doesn't carry its own bottling code -- the original,
    narrower heuristic, kept as a fallback for a wrap that (rarely)
    doesn't leave a trailing comma. The ``has_code`` guard on (2)
    matters: confirmed real for "Riesling Grand cru «Clos St. Hune»,
    AC/MO, Elsass, Maison Trimbach" -- a COMPLETE, self-sufficient
    fresh header whose own cuvée name happens to start with
    classification wording ("Grand cru") -- wrongly swallowed into the
    unrelated, already-finished "Château Malartic-Lagravière blanc,
    AC/MC, Pessac-Léognan, cru classé" before this guard was added.

    Deliberately does NOT treat a note/annotation line (see _NOTE_RE)
    as a continuation to append here, even though it's never a real
    wine name either -- appending it onto an already-COMPLETE header
    (one that doesn't end in a comma) corrupts the last-comma-part
    producer extraction in _split_wine_header (confirmed real: "Gute
    Farbe, ..., Kapseln leicht korrodiert" following the complete
    "Musigny Blanc, AC/MO, Côte de Nuits, Grand cru, Comte de Vogüe"
    header wrongly became that lot's "producer" when appended). The
    caller discards such a line outright instead -- see
    _parse_catalog_text."""
    if pending_raw is None:
        return False
    if pending_raw.rstrip().endswith((",", "–")):
        return True
    if has_code or _ESTATE_PREFIX.match(line):
        return False
    match = _CLASSIFICATION_WORD.search(line)
    return bool(match and match.start() <= 10)


def _to_float(tok):
    """Minimal numeric parser for a Sfr./CHF-prefixed money token with a
    thousands-separator apostrophe (e.g. "1'500"/"1’500") --
    sufficient for this parser's own already end-anchored money tokens,
    unlike data/build_db.py's own general-purpose to_float."""
    if tok is None:
        return None
    text = str(tok).replace("’", "").replace("'", "").strip()
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _parse_tail(text):
    """Strip, right to left, whatever of '<wine desc> <qty> <unit>,
    <vintage>[, OHK/condition/critic-score clauses] pro <X> CHF
    <low>-<high>' is present in one catalog lot line. Returns (quantity,
    bottle_size_dl, vintage, estimate_low, estimate_high) -- any missing
    piece stays None.

    A leading "Total" (a lot aggregating several preceding single
    entries into one, confirmed real) or a leading "*" (a special-
    condition marker, confirmed real, meaning differs per auction and
    is irrelevant to parsing) is dropped first -- neither carries
    parseable information of its own, same as a page number. After the
    estimate and "pro Lot" are stripped from the end, the remainder is
    split on commas and walked from the right, dropping OHK-code/
    annotation clauses (see _OHK_CODE_RE/_ANNOTATION_CLAUSE_RE), then a
    single trailing bare-4-digit clause as the vintage, then any further
    OHK-code/annotation clauses that followed the vintage in the
    original text -- whatever clause(s) remain are the qty+unit."""
    text = re.sub(r"^(?:Total|\*)\s+", "", text.strip())
    est_low = est_high = None
    match = _ESTIMATE_RE.search(text)
    if match:
        est_low, est_high = _to_float(match.group(1)), _to_float(match.group(2))
        text = text[:match.start()].strip(" ,")
        if est_low is not None and est_high is not None and est_high < est_low:
            # A narrow PDF column can truncate the high estimate's last
            # digit -- not recoverable, and a backwards range is worse
            # than none (same reasoning as the original data/build_db.py
            # parser).
            est_low = est_high = None
    match = _PRO_UNIT_RE.search(text)
    if match:
        text = text[:match.start()].strip(" ,")

    clauses = [c.strip() for c in text.split(",")]

    def _drop_trailing_noise():
        while clauses:
            last = clauses[-1]
            peeled = _TRAILING_PAREN_RE.sub("", last).strip()
            if peeled != last:
                if peeled:
                    clauses[-1] = peeled
                else:
                    clauses.pop()
                continue
            if _OHK_CODE_RE.match(last) or _ANNOTATION_CLAUSE_RE.search(last):
                clauses.pop()
            else:
                return

    _drop_trailing_noise()
    vintage = None
    if clauses and _VINTAGE_CLAUSE_RE.match(clauses[-1]):
        vintage = int(clauses.pop())
    _drop_trailing_noise()

    quantity = bottle_size_dl = None
    match = _QTY_UNIT_RE.match(", ".join(clauses).strip())
    if match:
        quantity = int(match.group(1))
        unit = match.group(2).lower()
        if "dutzend" in unit:
            quantity *= 12
            bottle_size_dl = 7.5
        else:
            bottle_size_dl = _UNIT_DL.get(unit)
    return quantity, bottle_size_dl, vintage, est_low, est_high


_HAS_PRICE_RE = re.compile(r"CHF|Sfr\.?", re.IGNORECASE)


def _parse_catalog_text(text):
    """A wine-name line, an optional '<code>, <region>[, <producer>]'
    line, then one or more numbered lot lines that inherit that sticky
    header until the next wine-name line. Returns (lots, skipped_count)
    -- ``lots`` has one dict per numbered lot line that actually parsed.
    ``skipped_count`` only counts a lot-NUMBERED line that also quotes a
    CHF/Sfr. price yet still failed to parse (a real catalog row this
    parser couldn't handle) -- NOT a bare page number, nor a row of a
    vintage-rating chart or legend footnote that happens to start with a
    number too (neither carries a price at all, confirmed real: Denz's
    catalog ends with exactly such a chart/footnote), so those never
    inflate this count."""
    pending_raw = None
    wine = producer = region = None
    force_mixed = False
    lots = []
    skipped_count = 0
    # Whether the CURRENT pending_raw/wine/producer/region has already
    # been consumed by a priced lot-numbered line -- a code-less line
    # arriving before that happens is still a continuation candidate
    # for the open header (see the header-still-open branch below);
    # one arriving after is not (confirmed real: appending it there
    # corrupted an already-finished, unrelated header instead, e.g.
    # "Holz/Leder Box mit Karaffe" after a COMPLETE "Cognac «Esprit
    # Marcel Ragnaud», AC/MO, Cognac, Ragnaud-Sabourin" that a lot line
    # had already used).
    header_used = True
    # The text of an in-progress "Je ..." multi-item hint (see
    # _MULTI_ITEM_HINT_RE), tracked separately from pending_raw: the
    # hint itself can wrap across several physical lines just like a
    # real header can -- confirmed real: "Je 1 Flasche; Blanc 2021,\n
    # Viognier 2022, Syrah 2018,\nSelección Especial 2019" is ONE hint
    # describing a single 4-wine mixed lot, not a fresh header for
    # "Viognier 2022" -- so its wrapped continuation lines must be
    # discarded the same way, never merged into pending_raw.
    hint_tail = None
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _SKIP_LINE.search(line):
            continue
        lot_match = _LOT_LINE_RE.match(line)
        if lot_match:
            quantity, bottle_size_dl, vintage, est_low, est_high = (
                _parse_tail(lot_match.group(2)))
            header_used = True
            if quantity is None:
                if _HAS_PRICE_RE.search(line):
                    skipped_count += 1
                continue  # not actually a lot line (e.g. a page number)
            is_total_lot = bool(_TOTAL_LOT_PREFIX.match(lot_match.group(2)))
            lots.append({
                "lot_no": lot_match.group(1),
                # A "Total" lot's sticky wine/producer/region is only
                # the LAST of several summed wines (a misleading
                # false-precision guess, see _TOTAL_LOT_PREFIX above)
                # -- cleared rather than kept, same as _MIXLOT_PREFIX's
                # own None below.
                "wine": None if is_total_lot else wine,
                "producer": None if is_total_lot else producer,
                "region": None if is_total_lot else region,
                # The unsplit, full raw header text -- kept for
                # storage/display, never fed to wine_match.suggest_wines
                # (that's what wine/producer/region above are for).
                "raw_header": None if is_total_lot else pending_raw,
                "vintage": vintage,
                "quantity": quantity, "bottle_size_dl": bottle_size_dl,
                "estimate_low": est_low, "estimate_high": est_high,
                "mixed_lot": is_total_lot or force_mixed or bool(
                    wine and _MIXLOT_PREFIX.match(wine)),
            })
            continue
        cleaned = _WINE_COUNT_SUFFIX_RE.sub(
            "", _TRAILING_TOTAL.sub("", line)).strip()
        has_code = bool(_BOTTLING_CODE_RE.search(cleaned))
        if (not has_code and hint_tail is not None
                and _is_header_continuation(line, hint_tail)):
            hint_tail = hint_tail.rstrip(", –") + ", " + cleaned
            continue
        if _is_header_continuation(line, pending_raw, has_code):
            pending_raw = pending_raw.rstrip(", –") + ", " + cleaned
        elif not has_code and (
                _NOTE_RE.search(line) or _MULTI_ITEM_HINT_RE.search(line)):
            # Pure annotation/note wording -- never a real wine name,
            # so it must not become a fresh sticky header. Discarded
            # outright rather than appended even when a header IS
            # still open, whether that header is a genuinely orphaned
            # one (no preceding comma-ending line, e.g. a stray "Niv.
            # TS (Parker 98)") or already COMPLETE (e.g. "Gute Farbe,
            # ..., Kapseln leicht korrodiert" following the finished
            # "Musigny Blanc, AC/MO, Côte de Nuits, Grand cru, Comte
            # de Vogüe") -- appending it would corrupt the latter's
            # producer extraction (see _is_header_continuation). A
            # _MULTI_ITEM_HINT_RE match additionally marks every
            # following lot mixed_lot, until the next fresh header,
            # not just the first one -- confirmed real for a "Je 1
            # Flasche 1991, 1994, ..." hint covering TWO separate
            # lots (1299 and 1300), not one.
            if _MULTI_ITEM_HINT_RE.search(line):
                force_mixed = True
                hint_tail = cleaned
            continue
        elif _looks_like_producer_continuation(
                line, pending_raw, has_code, header_used):
            # A code-less line arriving while the pending header
            # ALREADY has its own bottling code, with no lot line
            # having consumed it yet, is a producer-name continuation
            # wrapped onto its own line without a trailing comma --
            # confirmed real for three cases: "Coche-Dury" after "...,
            # 1er cru, Domaine J.F.", "Jacques-Frédéric Mugnier" after
            # "..., Côte de Nuits, Domaine", and "Ferran Adrià &
            # Carsten Höller –" after "..., Bodegas Mas Gil"
            # (itself then further continued by _is_header_continuation
            # above via its own trailing en dash). Joined with a space,
            # not a comma -- unlike the trailing-comma case, there's no
            # comma in the source to reconstruct. Excluding a line that
            # itself ends in a comma matters: that signals the START of
            # a DIFFERENT, still-unfolding header whose own code is on
            # the next line (confirmed real: "Brunello di Montalcino
            # Riserva «Vigna Paganelli»," wrongly absorbed into the
            # unrelated, already-resolved "Château Lafleur" header
            # before this exclusion was added).
            pending_raw = pending_raw.rstrip() + " " + cleaned
        else:
            pending_raw = cleaned
            force_mixed = False
            header_used = False
            hint_tail = None
        # Always re-strip trailing note clauses from the FINAL merged
        # pending_raw, not just a freshly-assigned, code-bearing line
        # -- a note-like clause can also arrive via the continuation
        # branch above (confirmed real: "... Clos d'Agon, Bodegas Mas
        # Gil" + "Ferran Adrià & Carsten Höller –" + "Magnum Nr.
        # 26", each merged in turn by the en-dash/comma continuation
        # rule, would otherwise leave "Magnum Nr. 26" -- a bottle
        # identifier, never a wine name -- sitting in the producer
        # slot via _split_wine_header's "last comma part" rule).
        pending_raw = _strip_trailing_note_clauses(pending_raw)
        wine, producer, region = _split_wine_header(pending_raw)
    return lots, skipped_count


def parse_catalog_pdf(file_bytes):
    """Extract every page's text (pdfplumber) and run it through the
    parser above. Returns (lots, skipped_count) -- ``lots`` is a list of
    RawCatalogLot dicts (lot_no, wine, producer, region, vintage,
    quantity, estimate_low, estimate_high, currency, bottle_size,
    description -- currency is always "CHF", Denz's only currency,
    confirmed live). ``wine``/``producer``/``region`` are the clean,
    bottling-code-split fields meant for wine_match.suggest_wines (see
    _split_wine_header); ``description`` carries the full, UNSPLIT raw
    header text instead, kept only for storage/display. ``skipped_count``
    is the number of real catalog rows (priced, lot-numbered) this
    parser recognized but still couldn't fully parse -- callers should
    surface this to the admin rather than silently dropping those rows
    from view. Raises HTTPException(422) if the file can't be opened as
    a PDF at all, or if nothing resembling a catalog lot line was found
    anywhere in it (e.g. a results PDF with no estimate column, or a
    wholly different layout)."""
    try:
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            full_text = "\n".join(
                (page.extract_text() or "") for page in pdf.pages)
    except Exception as exc:  # pylint: disable=broad-except
        raise HTTPException(422, f"could not read PDF: {exc}") from None
    raw_lots, skipped_count = _parse_catalog_text(full_text)
    lots = [{
        "lot_no": raw["lot_no"],
        "wine": raw["wine"],
        "producer": raw["producer"],
        "region": raw["region"],
        "vintage": raw["vintage"],
        "quantity": raw["quantity"],
        "estimate_low": raw["estimate_low"],
        "estimate_high": raw["estimate_high"],
        "currency": "CHF",
        "bottle_size": None,
        "bottle_size_dl": raw["bottle_size_dl"],
        "description": raw["raw_header"],
        "mixed_lot": raw["mixed_lot"],
    } for raw in raw_lots]
    if not lots:
        raise HTTPException(
            422,
            "no lot lines with a recognizable CHF estimate were found in "
            "this PDF -- is this a pre-sale catalog (with 'Schätzung'), "
            "not a post-sale 'Resultate' PDF?")
    return lots, skipped_count


FILE_PARSERS = {
    "denzauktionen": parse_catalog_pdf,
}


def parse_catalog_file(house, file_bytes):
    """Dispatch to the registered parser for ``house``, returning its
    (lots, skipped_count) tuple unchanged. Raises HTTPException(400)
    for a house with no registered file parser -- never a silent
    fallback to a generic (non-existent) parser."""
    parser = FILE_PARSERS.get(house)
    if parser is None:
        raise HTTPException(
            400, f"no file-upload parser registered for house {house!r}")
    return parser(file_bytes)

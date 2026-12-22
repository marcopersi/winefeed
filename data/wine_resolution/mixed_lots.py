"""Mixed-lot classification.

A mixed lot is a single auction lot that contains several different wines or
vintages. Its single hammer price cannot be attributed to one wine, so mixed
lots are excluded from price analysis (``wine_ref_id IS NULL``).

Classification operates on a *source lot group*: all rows sharing
``provider_id + auction_id + lot_no`` (or ``source_file`` + locator when
``lot_no`` is missing).
"""
import re

from .condition import CONDITION_WORD

KIND_SINGLE = "SINGLE"
KIND_MIXED = "MIXED"
KIND_UNKNOWN = "UNKNOWN"

_KEYWORD = re.compile(
    r"\b(mixed\s+lots?|mixed\s+cases?|assortments?|selections?)\b",
    re.IGNORECASE)

# Catalog-style bundled lots (Christie's "--Vintage"/French "--Millésime/
# Vintage" sub-lot separator) repeat the separator once per bundled item --
# a single occurrence is just one wine's own vintage marker, but two or more
# means several distinct sub-lots were concatenated into one raw record.
_VINTAGE_SEPARATOR = re.compile(r"--\s*(?:mill[ée]sime\s*/\s*)?vintage",
                                re.IGNORECASE)


def has_repeated_vintage_separator(text):
    return len(_VINTAGE_SEPARATOR.findall(text or "")) >= 2


# A "1x <something>" enumeration marker repeated two or more times means
# several distinct sub-items (different vintages or different cuvées) were
# concatenated into one raw record -- confirmed real case: "Pinot Noir Les
# Margiles: 1x 2016, 1x 2017" (two vintages, one hammer price) and "Pinot
# Noir, 2019. 1x Les Rissieux, 1x Les Margiles, 1x Les Chypres, 1x Les
# Virgas, 1x La Rochette" (five different cuvées, one hammer price). A
# single occurrence is just that lot's own bottle count ("6x 75cl") and
# must not be flagged.
_ITEM_ENUMERATION = re.compile(r"\b\d+\s*x\b", re.IGNORECASE)

# But weinboerse/steinfels/wermuth-sa also report PER-BOTTLE ullage/fill-
# level/label condition using the exact same "Nx <token>" shape for bottles
# that are all the same wine and vintage -- confirmed real, full-DB audit:
# "Chambertin Clos de Bèze Grand Cru, 1x 2.5cm, 4x 1cm, Etiketten ganz
# leicht gewellt..." (one Jahrgang 1996 lot, 5 bottles graded individually),
# "6x TS, 6x TS/VTS" (one Jahrgang 1986 lot), and "Etiketten: 2x stark
# befleckt, 2x leicht befleckt" / "1x leicht abgelöst, 1x angerissen" (a
# severity adverb -- "leicht"/"stark", optionally "ganz"/"sehr" intensified
# -- can sit between the count and the condition word; a first version of
# this exclusion missed that and still misclassified these as mixed lots).
# Counting these as "distinct sub-items" silently lost real price data for
# thousands of otherwise-clean single-wine lots. A "Nx <token>" occurrence
# is only real multi-item evidence when the token after it is NOT one of
# these standard ullage codes (HS/TS/VTS/MS/IN, including their
# "/"-combinations), a fill-level measurement ("2.5cm", "0.5cm"), or a
# label/capsule condition word (reusing condition.py's own vocabulary,
# since it is the same noise class) -- not a year, not a cuvée/wine name,
# which this must not touch.
_SEVERITY_ADVERB = r"(?:ganz\s+|sehr\s+)?(?:leicht|stark)\s+"
_NON_ITEM_FOLLOWER = re.compile(
    r"\b\d+\s*x\s*(?:"
    r"(?:HS|TS|VTS|MS|IN)(?:\s*/\s*(?:HS|TS|VTS|MS|IN))*\b"
    r"|\d+(?:[.,]\d+)?\s*cm\b"
    rf"|(?:{_SEVERITY_ADVERB})?(?:{CONDITION_WORD})"
    r")",
    re.IGNORECASE)


def has_multi_item_breakdown(text):
    text = text or ""
    total = len(_ITEM_ENUMERATION.findall(text))
    non_item = len(_NON_ITEM_FOLLOWER.findall(text))
    return (total - non_item) >= 2


def lot_text(wine, description):
    return " ".join(x for x in (wine or "", description or "") if x)


def matches_keyword(text):
    return bool(_KEYWORD.search(text or ""))


def classify_group(lots):
    """Classify a source-lot group.

    ``lots`` is a list of dicts with keys: ``wine``, ``wine_key``, ``vintage``,
    ``mixed_lot`` (provider flag), ``description``.

    Returns ``(lot_kind, reason, rule_id)``.
    """
    # 1. Provider flag wins.
    if any(l.get("mixed_lot") == 1 for l in lots):
        return KIND_MIXED, "provider-flag", "provider-flag"

    # 2. Keyword evidence across the whole group.
    for l in lots:
        if matches_keyword(lot_text(l.get("wine"), l.get("description"))):
            return KIND_MIXED, "keyword-evidence", "keyword-evidence"

    # 3. Distinct valid wine keys in the group.
    keys = set(l.get("wine_key") or "" for l in lots)
    keys.discard("")
    if len(keys) > 1:
        return KIND_MIXED, "multiple-wines", "multiple-wines"

    # 4. Single wine name but multiple vintages.
    if len(keys) == 1:
        vintages = set(l.get("vintage") for l in lots
                       if l.get("vintage") is not None)
        if len(vintages) > 1:
            return KIND_MIXED, "multiple-vintages", "multiple-vintages"
        return KIND_SINGLE, None, "single-wine"

    return KIND_UNKNOWN, "no-wine-name", "no-wine-name"

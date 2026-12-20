"""Bottle-size parsing for a clean, single free-text field (e.g. a CSV
``bottle_size`` column or a catalog line's unit word) -- a different,
simpler problem than data/wine_resolution/bottle.py's bracket-hint
extraction from a whole auction title (``"... (6 BT)"``): this module
only normalizes one already-isolated word/phrase to deciliters, it never
scans a longer string for an embedded count+format hint.

Standard 750ml bottle == 7.5 dl -- the unit db.PRICEABLE and the rest of
this feature's scoring are built around (see api/db.py's PRICEABLE
docstring: a different format is "a different product", not a unit
conversion).
"""
import re

# German terms (Denz/Steinfels/Weinboerse catalogs) and common
# English/French ones, each mapped to deciliters. Intentionally small:
# this is a closed vocabulary for a single clean field, not a free-text
# scanner.
_FORMATS_DL = {
    "flasche": 7.5, "flaschen": 7.5, "bottle": 7.5, "bottles": 7.5,
    "bouteille": 7.5, "bouteilles": 7.5,
    "halbflasche": 3.75, "halbflaschen": 3.75, "half": 3.75,
    "halfbottle": 3.75, "demi": 3.75,
    "halbliter": 5.0, "halbliters": 5.0,
    "magnumflasche": 15.0, "magnumflaschen": 15.0, "magnum": 15.0,
    "magnums": 15.0,
    "doppelmagnum": 30.0, "doppelmagnumflasche": 30.0,
    "doppelmagnumflaschen": 30.0, "doppelmagnums": 30.0,
    "doublemagnum": 30.0, "doublemagnums": 30.0,
    # Jeroboam == 50.0 dl, confirmed live against a real Denz catalog
    # (see catalog_sources/denzauktionen.py's own _UNIT_DL) -- review
    # finding: this table previously had jeroboam at 45.0, silently
    # disagreeing with that live-verified value (45.0 is actually
    # rehoboam's distinct, smaller size, not jeroboam's).
    "jeroboam": 50.0, "jeroboamflasche": 50.0, "jeroboams": 50.0,
    "rehoboam": 45.0, "rehoboams": 45.0,
    "imperiale": 60.0, "imperial": 60.0, "imperiales": 60.0,
    "methusalem": 60.0, "methusalems": 60.0, "methuselah": 60.0,
    "methuselahs": 60.0,
    "salmanazar": 90.0, "salmanazars": 90.0,
    # "Balthazar"/"Balthasar": both spellings confirmed real (live
    # catalog text uses the German "Balthasar"); likewise "Nebukadnezar"
    # is the German spelling of "Nebuchadnezzar", both confirmed real.
    "balthazar": 120.0, "balthazars": 120.0,
    "balthasar": 120.0, "balthasars": 120.0,
    "nebuchadnezzar": 150.0, "nebuchadnezzars": 150.0,
    "nebukadnezar": 150.0, "nebukadnezars": 150.0,
    "melchior": 180.0, "melchiors": 180.0,
    "melchor": 180.0, "melchors": 180.0,
}

# "750ml"/"75cl"/"0.75l" -- a bare numeric size, no format word.
_ML_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*ml\s*$", re.IGNORECASE)
_CL_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*cl\s*$", re.IGNORECASE)
_L_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*l(?:iter|itre|tr)?\s*$",
                    re.IGNORECASE)
_WORD_RE = re.compile(r"[a-zA-Z]+")


def parse_bottle_size_dl(text):
    """Return the bottle size in deciliters, or ``None`` if ``text`` is
    empty/unrecognized. Never guesses -- an unrecognized format must
    surface as "no score possible" (see the catalog-scanner's
    SIZE_MISMATCH flag), not silently default to 7.5."""
    if not text:
        return None
    s = text.strip()
    if not s:
        return None
    m = _ML_RE.match(s)
    if m:
        return round(float(m.group(1).replace(",", ".")) / 100, 4)
    m = _CL_RE.match(s)
    if m:
        return round(float(m.group(1).replace(",", ".")) / 10, 4)
    m = _L_RE.match(s)
    if m:
        return round(float(m.group(1).replace(",", ".")) * 10, 4)
    word = _WORD_RE.search(s)
    if word:
        return _FORMATS_DL.get(word.group(0).lower())
    return None

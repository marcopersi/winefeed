"""Text normalization for wine-name matching -- vendored copy.

Verbatim from data/wine_resolution/normalize.py (NORMALIZER_VERSION below
must be hand-synced to that module's own version any time its logic
changes). Vendored, not imported: api/ and data/ are deliberately isolated
siblings with non-overlapping requirements.txt and separate CI jobs (see
db.py's FORECAST_MODEL_VERSION / auth.py's TOS_VERSION for the same
precedent). Drift between the two copies is caught by
data/tests/test_normalize.py and api/test_normalize.py both checking the
same shared fixture, data/tests/fixtures/normalize_parity_cases.json.

The normalized form is a *technical matching key*, not a display name. It
removes diacritics, case, apostrophes, punctuation and whitespace
differences so that ``Chateau Margaux`` and ``Château Margaux`` produce
the same key.
"""
import re
import unicodedata

NORMALIZER_VERSION = "1"

_PUNCT = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")

_ABBREV = {
    "ch": "chateau",
}


def normalize(value):
    """Return a normalized matching key for a raw name.

    ``None`` and blank values yield ``""`` (never a key for a real wine).
    """
    if value is None:
        return ""
    s = str(value)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = s.replace("--", " ").replace("_", " ")
    s = s.replace("'", " ").replace("’", " ")
    s = _PUNCT.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    s = " ".join(_ABBREV.get(w, w) for w in s.split())
    return s


def is_valid_name(value):
    """True if the value is a plausible wine name (not noise/empty)."""
    key = normalize(value)
    if not key:
        return False
    return bool(re.search(r"[a-z]", key))

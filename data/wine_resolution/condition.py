"""Condition-note / catalog-reference removal from wine-name text.

Some providers bury a bottle-condition remark or a bare catalog-photo
pointer inside the wine-name field itself instead of a dedicated column.
Left in, "Pinot Noir Les Margiles" and "Pinot Noir Les Margiles (FOTO:
Katalog)" fragment into two different ``wines`` rows for the same real
wine. This module extracts that noise before ``alias_key`` is computed.

Anchored on an explicit condition-vocabulary allow-list (German/French
label- and capsule-damage terms, confirmed real cases) -- never on a bare
``\\d+x`` pattern, which also appears in legitimate quantity-breakdown text
("1x 2016, 1x 2017") that is not a condition remark at all (see
``mixed_lots.has_multi_item_breakdown`` for that case).

A catalog-photo pointer ("(FOTO: Katalog)") carries no information about
the wine and is dropped outright. A genuine condition remark (label/
capsule state) is real information and is preserved in ``condition_text``
rather than discarded, same treatment as a provider's own dedicated
condition column.
"""
import re

# Some providers' raw source text is truncated right after the FOTO
# marker (confirmed real, weinboerse: "... (FOTO" / "FOTO: Katalog" with
# no closing paren at all) -- the balanced-parens form is tried first,
# falling back to an unclosed "(FOTO"/bare "FOTO:" fragment.
#
# The fallback is deliberately narrow, not a greedy "foto to end of
# string": a full-DB audit (post-merge) found other providers using
# "Foto"/"(Foto)" mid-sentence with real information afterwards --
# e.g. "Grands-Echézeaux 1959, DRC, Foto (Niv. 6 cm)", where "(Niv. 6
# cm)" is a fill-level note that must survive. A prior version of this
# fallback matched "foto" anywhere (no word boundary, no bound on what
# follows) and would have both destroyed that note and mis-fired on
# unrelated words like "Fotorahmen"/"Fotoalbum" (non-wine lots that
# happen to share the `lots` table). So it only fires when nothing but
# an optional ":"/"Katalog" follows "foto" to the end of the string --
# exactly the two confirmed truncated forms -- and requires a word
# boundary so "Fotorahmen" etc. never matches at all.
_FOTO = re.compile(
    r"\(\s*foto\s*:?[^)]*\)"
    r"|\(?\s*\bfoto\b\s*:?\s*(?:katalog)?\s*$",
    re.IGNORECASE)

# Condition/label-damage vocabulary, confirmed real (steinfels/weinboerse):
# label state (Etikett*), capsule state (Kapsel*), seepage (Ausfluss),
# crusted/stained/torn/damaged/detached capsule or label, a signed vintage
# label, and the houses' own short codes ("glv", "glz", "lstl") -- the
# codes are frequently glued directly to a leading bottle count ("1glv",
# "2glv") with no space, so the digits are matched as part of the same
# token rather than required to be a separate word.
#
# Exported (not module-private) because mixed_lots.py's per-bottle
# breakdown exclusion ("2x stark befleckt, 2x leicht befleckt") needs the
# identical vocabulary -- it is the same noise class, just encountered
# after a "Nx" bottle-count marker instead of directly in a wine name.
# Keeping one shared list avoids the two modules' vocabularies drifting
# apart (a real past bug: mixed_lots.py's own copy was missing several of
# these words).
CONDITION_WORD = (
    r"etikett\w*|kapsel\w*|ausfluss\w*|verkrustet\w*|befleckt\w*|"
    r"gesch[üu]rft\w*|gerissen\w*|besch[äa]digt\w*|angerissen\w*|"
    r"abgel[öo]st\w*|defekt\w*|signierte?|jahrgangsetikette\w*"
)
_CONDITION_KEYWORD = re.compile(
    rf"\b(?:\d*(?:glv|glz|lstl)|{CONDITION_WORD})\b", re.IGNORECASE)

# A separator (";", ",", ".") or a leading quantity marker ("1x ")
# immediately preceding the condition text belongs to it, not to the wine
# name -- backed up over here so it is removed together with the note
# rather than left dangling.
_TRAILING_SEPARATOR = re.compile(r"(?:[;,.]\s*)?(?:\d+\s*x\s*)?\Z")

_LEAD_PUNCT = re.compile(r"^[\s.,;:]+")
_TRAIL_PUNCT = re.compile(r"[\s.,;:]+$")
_WS = re.compile(r"\s+")


def _tidy_punctuation(name):
    name = _LEAD_PUNCT.sub("", name)
    name = _TRAIL_PUNCT.sub("", name)
    return _WS.sub(" ", name).strip()


def strip_condition_notes(name):
    """Remove a FOTO/catalog pointer and a condition remark from ``name``.

    Returns ``(cleaned_name, condition_note)``; ``condition_note`` is
    ``None`` when nothing was extracted (a FOTO pointer alone yields a
    cleaned name but no note -- it carries no information worth keeping).
    """
    if not name:
        return name, None
    cleaned = _FOTO.sub(" ", name)

    note = None
    m = _CONDITION_KEYWORD.search(cleaned)
    if m:
        head = cleaned[:m.start()]
        back = _TRAILING_SEPARATOR.search(head)
        start = back.start() if back else m.start()
        note = cleaned[start:].strip(" \t;,.") or None
        cleaned = cleaned[:start]

    cleaned = _tidy_punctuation(cleaned)
    return cleaned, note

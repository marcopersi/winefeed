"""OC-case-marker and embedded-estimate-price removal from wine-name text.

Two more noise shapes that bury extra information inside the wine-name
field itself instead of a dedicated column, confirmed real on the live
archive (same root cause as ``condition.py``'s FOTO/condition remarks).
Deliberately two separate functions, run at two different points in
``build_wines.run()`` (see their call sites) rather than one combined
pass: ``extract_embedded_estimate`` must run BEFORE ``_clean_wine_text``
(``condition.strip_condition_notes``) -- confirmed real collision
otherwise, 1,233 steinfels lots whose raw text has a condition remark
immediately followed by a Schätzpreis estimate (e.g. "Château Ausone 1er
Cru A Saint-Emilion 1999 in, glv 2 Magnum Schätzpreis: 1'300 - 1'800
CHF"): condition.py's own regex runs right-to-left
from the first condition keyword to the end of the string, so running it
first would silently swallow the trailing estimate into
``condition_text`` along with the real condition note, before this
module ever saw it.

- An embedded "Schätzpreis[ von/bis]: <low>[ - <high>] CHF" estimate
  (steinfels' weinauktion-platform JSON only -- its own catalog display
  text, confirmed real, two lead-in phrasings found in the live archive:
  "Schätzpreis:" for 16,673 of 16,996 real cases, "Schätzpreis von/bis:"
  for the other 323, both meaning the same thing), as a prefix
  ("Schätzpreis: 80 CHF HOSPICE DE BEAUNE ...") or a suffix ("... Pinot
  Noir Les Margiles Schätzpreis: 900 - 1'800 CHF"). The structured
  ``estimate_low``/``estimate_high`` columns come from the same source
  JSON's own ``basePrice``/``upperBasePrice`` fields (``build_db.py``'s
  ``_load_steinfels_resultfile_json``) -- for a genuine two-sided range,
  ``basePrice`` always matches the text's own low bound exactly (checked
  against all 8,084 real range-form cases with a non-NULL
  ``estimate_low``, zero mismatches), but ``upperBasePrice`` is
  frequently NULL (16,673 of 16,996 real cases checked) -- the loader's
  own comment is consistent with why: on an ``upperBasePrice==0`` lot,
  ``basePrice`` is the starting bid, not a real estimate, for about a
  quarter of a random sample. A bare single value ("Schätzpreis: 100
  CHF", no range) fits the same pattern, checked the same way: for the
  8,588 single-value cases with a non-NULL ``estimate_low`` (excluding
  the exactly-0 case below), the ratio of the text's own number to
  ``estimate_low`` is exactly 10 for 57% of them and scattered across a
  long tail of other ratios (3 to 50) for the rest -- only 1 of the
  8,588 has ``estimate_low`` at or above the text's own value (that one
  is left unfilled, see the fill guard below), consistent with (though
  not independently confirmed beyond this one inference from)
  ``estimate_low`` holding a human-set starting bid rather than a real
  low estimate here, while the text's own
  single number would then be the real (upper) estimate the house
  printed in its own catalog -- so it is treated the same as a range's
  own high bound, filled in only when ``estimate_high`` is still NULL and
  the value is strictly greater than any existing ``estimate_low`` (see
  ``build_wines._extract_embedded_estimates``'s fill guard), producing
  the same (low=starting-bid, high=printed-estimate) shape a genuine
  two-sided range already has. A single value of exactly 0 is excluded
  from this fill: the loader's own ``upperBasePrice==0`` null-sentinel
  convention (see above) applies here too, so "Schätzpreis: 0 CHF" is
  treated as noise with no real estimate, not a genuine CHF-0 estimate.

- A bare "OC" case marker ("Original-Karton"/"Original Case": sold in its
  original wooden/cardboard case) -- a prefix on the weinauktion-platform
  JSON source ("OC. Château du Retout...", "in 6er OC. NEUCHÂTEL...") or
  a suffix on steinfels' 2002-03 OCR'd xlsx and on weinboerse/finarte's
  own free text ("Pommard Robert Doucet  OC", "... in 6-er OC"). This
  project's own wermuth loader (``build_db.py``'s ``_WERMUTH_OHK_RE``)
  already treats a bare "OC" as equivalent to "OHK" ("Originalholzkiste"),
  so a marker found here is folded into the same ``is_ohk`` column rather
  than a new field -- confirmed real: ``quantity`` is already parsed
  separately wherever this marker appears (the xlsx's own "Quantity"
  column, or a leading "<N> Flaschen"/"<N> bottles" stripped earlier by
  ``bottle.strip_bottle_format``), so removing it loses nothing not
  already captured elsewhere. Deliberately narrower than the full OC/OHK
  vocabulary: a bare "OHK" mention is left alone here -- it is far more
  widespread (weinboerse/dorotheum, thousands of lots) and already has
  its own, differently-shaped handling in ``_wb_parse_description``
  (``_WB_OHK_PREFIX``); conflating the two risks interfering with that
  existing logic for a vocabulary item this fix was never asked to cover.
"""
import re

# Thousands grouped in either style seen in the archive: apostrophe
# ("1'800") or period ("1.000") -- always exactly 3 digits per group, so
# this can never be mistaken for a decimal-cents amount (none exist in
# this corpus, which only ever prints whole-CHF amounts).
_NUM = r"\d{1,3}(?:[.']\d{3})*"

_ESTIMATE = re.compile(
    rf"Sch[äa]tzpreis(?:\s+von/bis)?:\s*({_NUM})(?:\s*-\s*({_NUM}))?\s*CHF"
    # A trailing "&nbsp;(*)" footnote marker (165 real cases) belongs to
    # the estimate note, not the wine name -- consumed as part of the
    # same match so it is removed along with it, not left behind.
    r"(?:\s*&nbsp;?\s*\(\*\))?",
    re.IGNORECASE)

_OC_MARKER = re.compile(
    rf"(?:^(?:in\s+)?(?:{_NUM}-?er\s+)?OC\.?\s+)"
    rf"|(?:\s+(?:in\s+)?(?:{_NUM}-?er\s+)?OC\.?\s*$)")

_WS = re.compile(r"\s+")


def _to_int(text):
    return int(text.replace("'", "").replace(".", ""))


def _tidy(name):
    return _WS.sub(" ", name).strip(" \t;,.")


def extract_embedded_estimate(name):
    """Remove an embedded Schätzpreis note from ``name``.

    Returns ``(cleaned_name, estimate_low, estimate_high)``; both are
    ``None`` unless a Schätzpreis note was found (see module docstring
    for when a bare single value still yields an ``estimate_high``). The
    caller decides whether to use either -- only to fill an otherwise-
    NULL column, never to overwrite a real value, same convention as
    ``condition.strip_condition_notes``.
    """
    if not name:
        return name, None, None
    m = _ESTIMATE.search(name)
    if not m:
        return name, None, None
    if m.group(2):
        estimate_low = _to_int(m.group(1))
        estimate_high = _to_int(m.group(2))
    else:
        estimate_low = None
        single = _to_int(m.group(1))
        # 0 is the loader's own null-sentinel value, never a real
        # estimate (see module docstring) -- strip the noise, yield no
        # estimate.
        estimate_high = single or None
    # Remove only the matched span (not "everything before/after it") --
    # the regex itself already consumes the one trailing footnote marker
    # seen in the real archive ("&nbsp;(*)", 165 cases), so nothing is
    # left behind there; a span-only removal also can't lose a genuine
    # trailing condition remark in some other shape not yet seen.
    name = name[:m.start()] + name[m.end():]
    return _tidy(name), estimate_low, estimate_high


def strip_oc_marker(name):
    """Remove a bare "OC" case marker from ``name``.

    Returns ``(cleaned_name, is_ohk)``; ``is_ohk`` is ``1`` when a marker
    was found, else ``None`` (never ``0`` -- this function only ever
    confirms the marker's presence, not its absence). The caller decides
    whether to use it -- an explicit marker found here should win over an
    existing ``0`` just as readily as over a NULL, since a loader writing
    ``0`` only means IT found no marker by its own, differently-shaped
    logic, not that this specific marker is confirmed absent.
    """
    if not name or not _OC_MARKER.search(name):
        return name, None
    return _tidy(_OC_MARKER.sub(" ", name)), 1

"""Fetcher for Dobiaschofsky (dobiaschofsky.com) wine results.

The wine page (``/d346.html``) is NOT a rolling results feed -- its own
breadcrumb is "Highlights vergangener Auktionen" (highlights of past
auctions), a small, largely static set of ~14 all-time showcase lots
(confirmed live: a lot on it was sold in 2019, still listed today). It is
scraped here only because it is the one source currently wired into this
pipeline; it is NOT auction results coverage for this house.

Real per-auction results coverage (2026-12-13, see
``data/run_dobiaschofsky_capture.py``): neither the Katalog
(``/d147.html``, name + description + estimate, but only for whichever
auction is CURRENTLY live -- an already-closed edition's catalog is gone,
replaced by the next one's) nor the Ergebnisliste (``/d112.html``, lot
number + final hammer price for every auction back to A-100, but with NO
name at all) is complete on its own. ``fetch_current_wine_catalog``/
``fetch_results`` below are the two halves a capture-while-open /
finalize-once-closed pipeline joins by lot number: capture the live
auction's wine catalog now (while it's still reachable at all), then once
its own Ergebnisliste stops being marked "Vorläufige Ergebnisliste, ohne
Gewähr" (confirmed live: present only for the currently-running auction,
absent on every already-finalized one checked), merge the two by lot
number and archive. The run script owns the cross-run state (which
auction's catalog is pending finalization) -- this module only knows how
to fetch each half for a given auction, not when to combine them.

Confirmed live (2026-12-13), load-bearing for the join: the lot number
that must be used is the catalog's own DISPLAYED ``<h4>`` number (e.g.
"1001"), not the lot's internal id embedded in its detail-page URL slug
(``/d147-A142-11001-...`` -- "11001"). Verified directly: A-142 lot 1001
already showed a preliminary "Zuschlag CHF 100" in the Katalog, and
``/d112.html``'s own results list for A-142 has exactly one entry with
that shape -- ``lot=1001, CHF=100`` -- confirming the Ergebnisliste's
"LOT" column is the same displayed number, not the internal slug id.

- discover: return the single highlights page as one auction ref.
- fetch: scrape the lots (``<form>`` cards) for name, hammer, lot number
  and the embedded per-lot auction reference (e.g. "A129").
"""
import re
import time

from bs4 import BeautifulSoup

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.dobiaschofsky.com"
WINE_PAGE = "/d346.html"
CATALOG_PAGE = "/d147.html"
RESULTS_PAGE = "/d112.html"
# "Wein" department id (confirmed live, stable across auctions: the same
# <select name="kat"> option id picks the wine department on every
# edition of the Katalog page).
WINE_DEPARTMENT_ID = "415"
_CATALOG_PAGE_SIZE = 100
# Generous safety cap on Katalog pagination -- no single auction has come
# close to this many wine lots; exists only so a markup change that broke
# the "empty page" stop condition degrades to a loud failure instead of
# an unbounded loop.
_MAX_CATALOG_PAGES = 20

_MAX_RETRIES = 3
# The page declares iso-8859-1 (confirmed via its own <meta charset>); the
# HTTP client's own encoding guess (utf-8) corrupts every non-ASCII name
# ("CHÂTEAU" -> "CH�TEAU") without this.
_ENCODING = "iso-8859-1"


def _get_retrying(session, url):
    """A single GET, retried up to _MAX_RETRIES times on either a
    non-200 or the underlying call itself raising. Returns the
    response once read (whatever its final status), or None if every
    attempt raised -- callers must still check ``.status_code``
    themselves; this only guards against the call never returning
    anything to check at all."""
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, timeout=30)
            if resp.status_code == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp


def _post_retrying(session, url, data):
    """Same contract as ``_get_retrying``, for the Katalog's POST-only
    department filter (confirmed live: filtering by ``kat`` via a plain
    GET query string is silently ignored -- it keeps returning the
    default unfiltered page -- only a POST with the same fields the
    site's own form submits actually applies it)."""
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.post(url, data=data, timeout=30)
            if resp.status_code == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp


def resolve_current_auction_id(session):
    """The site-wide currently-live auction's A-number (e.g. "142"), read
    off the unfiltered Katalog's own lot URLs -- independent of whether
    this edition has any wine lots at all, so a wine-less edition still
    resolves an id instead of returning nothing."""
    url = f"{BASE_URL}{CATALOG_PAGE}?phase=2"
    resp = _get_retrying(session, url)
    if resp is None or resp.status_code != 200:
        status = getattr(resp, "status_code", None)
        raise RuntimeError(
            f"dobiaschofsky/resolve_current_auction_id: {url} never "
            f"returned a readable response (last status: {status})")
    resp.encoding = _ENCODING
    match = re.search(r"/d147-A(\d+)-", resp.text)
    if not match:
        raise RuntimeError(
            "dobiaschofsky/resolve_current_auction_id: no auction lot "
            "link found at all -- investigate before assuming there is "
            "genuinely nothing live")
    return match.group(1)


def fetch_current_wine_catalog(session):
    """The currently-live auction's wine-department (kat=415) Katalog,
    paginated. Returns ``(auction_id, {lot_nr: {name, vintage,
    estimate_chf, description}})`` for whichever auction is live
    site-wide right now, or ``(auction_id, {})`` if that edition simply
    has no wine department at all -- confirmed live this is a real,
    legitimate state (the department <option> itself is absent from the
    filter's own menu, not merely unselected), not an error.
    """
    auction_id = resolve_current_auction_id(session)
    lots = {}
    for page in range(1, _MAX_CATALOG_PAGES + 1):
        url = f"{BASE_URL}{CATALOG_PAGE}?setp={page}"
        resp = _post_retrying(session, url, {
            "searchstart": "1", "kat": WINE_DEPARTMENT_ID,
            "setn": str(_CATALOG_PAGE_SIZE), "phase": "2"})
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                f"dobiaschofsky/fetch_current_wine_catalog({auction_id}): "
                f"{url} never returned a readable response (last "
                f"status: {status})")
        resp.encoding = _ENCODING
        if f'VALUE="{WINE_DEPARTMENT_ID}"' not in resp.text:
            if page == 1:
                # No wine department option at all this edition -- a
                # real, expected state, not every auction includes wine.
                return auction_id, {}
            raise RuntimeError(
                f"dobiaschofsky/fetch_current_wine_catalog({auction_id}): "
                f"the wine department option disappeared on page {page} "
                "after being present on page 1 -- investigate before "
                "trusting any lot already captured from earlier pages")
        if f'VALUE="{WINE_DEPARTMENT_ID}" SELECTED' not in resp.text:
            raise RuntimeError(
                f"dobiaschofsky/fetch_current_wine_catalog"
                f"({auction_id}): the wine department filter did not "
                f"take on page {page} (option present but not marked "
                "SELECTED in the response) -- would otherwise silently "
                "capture a different department's lots as wine")
        soup = BeautifulSoup(resp.text, "html.parser")
        forms = soup.select('form[action*="/d147-A"]')
        if not forms:
            break
        for form in forms:
            action = form.get("action") or ""
            match = re.search(r"/d147-A(\d+)-", action)
            if not match or match.group(1) != auction_id:
                raise RuntimeError(
                    f"dobiaschofsky/fetch_current_wine_catalog: a lot on "
                    f"the kat={WINE_DEPARTMENT_ID} page belongs to a "
                    f"different auction than the one just resolved "
                    f"({auction_id}) -- the site-wide current auction "
                    "likely rotated mid-crawl")
            li = form.find_parent("li")
            if li is None:
                continue
            h4 = li.select_one("h4")
            lot_nr = h4.get_text(strip=True) if h4 else None
            if not lot_nr:
                continue
            h3 = li.select_one("h3")
            name = h3.get_text(strip=True) if h3 else None
            p = li.select_one("p")
            description = p.get_text(" ", strip=True) if p else None
            estimate_text = _schaetzung_chf(li)
            try:
                estimate_chf = _swiss_number(estimate_text)
            except ValueError as exc:
                raise RuntimeError(
                    f"dobiaschofsky/fetch_current_wine_catalog"
                    f"({auction_id}): lot {lot_nr}'s estimate "
                    f"{estimate_text!r} isn't a number this can parse "
                    "-- investigate before trusting this catalog") \
                    from exc
            # Degraded, not raised: each lot's detail fetch is its own
            # independent request, so one lot's transient failure (or
            # a missing/unparseable internal id for just that one lot)
            # says nothing about any other lot already parsed from
            # this same page -- unlike a structural anomaly ON this
            # page, which would cast doubt on everything from it.
            # Losing this run's name/estimate/description for every
            # OTHER lot over a single quantity lookup would itself be
            # a data-loss regression, not a safety improvement.
            #
            # internal_id comes straight off this lot's own already-
            # validated action URL (_lot_id, the same helper the
            # highlights fetcher uses below) -- NOT reconstructed as
            # "10000 + displayed lot number" the way fetch_lot_detail's
            # own docstring describes that id, since the real value is
            # already sitting right here and needs no guessing.
            quantity_text = None
            sale_date = None
            internal_id = _lot_id(action)
            try:
                detail = (fetch_lot_detail(session, auction_id, internal_id)
                          if internal_id else None)
            except RuntimeError as exc:
                print(f"##[warning] dobiaschofsky/fetch_current_wine_"
                      f"catalog({auction_id}): lot {lot_nr}'s own detail "
                      f"page fetch failed ({exc}) -- its quantity is left "
                      "unknown, not aborting the rest of the catalog",
                      flush=True)
            else:
                if detail is None or detail["lot_nr"] != lot_nr:
                    print(f"##[warning] dobiaschofsky/fetch_current_wine_"
                          f"catalog({auction_id}): lot {lot_nr}'s own "
                          "detail page is missing or shows a different lot "
                          "number even though its internal id came "
                          "straight from the lot's own action URL; its "
                          "quantity is left unknown", flush=True)
                else:
                    quantity_text = detail["quantity_text"]
                    sale_date = detail["sale_date"]
            lots[lot_nr] = {
                "name": name,
                "vintage": _year_in_text(description) or _year_in_text(name),
                "estimate_chf": estimate_chf,
                "description": description,
                "quantity_text": quantity_text,
                # None until this specific lot's own session has
                # actually happened (confirmed live: absent from the
                # detail page before then) -- every wine lot in one
                # auction shares the department's single scheduled
                # session, so any one lot's date stands for the whole
                # auction once finalized (see _finalize).
                "sale_date": sale_date,
            }
    else:
        raise RuntimeError(
            f"dobiaschofsky/fetch_current_wine_catalog({auction_id}): "
            f"still finding wine lots after {_MAX_CATALOG_PAGES} pages -- "
            "either the real catalog has grown far past what this cap "
            "expects, or the 'no forms left' stop condition broke "
            "(e.g. a markup change); investigate before raising the cap "
            "blindly or trusting a catalog this loop never finished")
    return auction_id, lots


def fetch_lot_detail(session, auction_id, internal_id):
    """One lot's own detail page -- confirmed live permanently
    reachable (an auction years closed, e.g. A-129, still resolves)
    regardless of whether its own auction is still the site-wide
    CURRENT one, unlike the Katalog LIST view
    (``fetch_current_wine_catalog``), which only ever shows whichever
    auction is live right now. ``internal_id`` is the lot's own
    internal id -- confirmed live as ``10000 + displayed lot number``
    (e.g. "11001" for displayed lot "1001", but "10001" for displayed
    lot "1"; a jewelry department's own lots 1-50 confirmed this
    across every one of them, not just the 4-digit wine lot numbers
    that happen to coincide with the superficially simpler "'1' +
    displayed number" string-concat reading) -- see the module
    docstring's join-key finding, NOT the displayed lot
    number itself.

    Confirmed live: the display slug after the id is ignored entirely
    by the server -- only ``/d147-A<auction_id>-<internal_id>.html``
    itself (no further path segment needed) is what resolves the lot,
    and the OLD ``/d346-A<n>-<id>-...`` highlights-page URL shape
    resolves to byte-identical content.

    Returns ``None`` if this exact (auction_id, internal_id) pair has
    no lot at all (the page falls back to a generic search page with
    no "DIV7111left" block) -- a legitimate state (e.g. probing just
    past a department's own documented range), not an error.

    Today's two callers only ever consume ``quantity_text`` and
    ``sale_date`` (plus ``lot_nr`` for a sanity check) --
    ``region_line``/``estimate_chf``/``hammer_chf`` are parsed and
    returned anyway because this same one-page-per-lot fetch is the
    data source for the historical backfill
    (``run_dobiaschofsky_historical_backfill.py``, A-128..A-141),
    which needs all of them together; deliberately not stripped down
    to only what today's two live-pipeline callers use.
    """
    url = f"{BASE_URL}/d147-A{auction_id}-{internal_id}.html"
    resp = _get_retrying(session, url)
    if resp is None or resp.status_code != 200:
        status = getattr(resp, "status_code", None)
        raise RuntimeError(
            f"dobiaschofsky/fetch_lot_detail(A{auction_id}, "
            f"{internal_id}): {url} never returned a readable response "
            f"(last status: {status})")
    resp.encoding = _ENCODING
    text = resp.text
    soup = BeautifulSoup(text, "html.parser")
    left = soup.find("div", class_="DIV7111left")
    if left is None:
        return None
    if f"/abblot/A{auction_id}/" not in text:
        raise RuntimeError(
            f"dobiaschofsky/fetch_lot_detail(A{auction_id}, "
            f"{internal_id}): page doesn't carry this auction's own "
            "image-path marker -- investigate before trusting its "
            "content as belonging to this auction")
    h2 = left.find("h2")
    lot_nr = h2.get_text(strip=True) if h2 else None
    h1 = left.find("h1")
    name = h1.get_text(strip=True) if h1 else None
    # The region/classification/vintage line sits as loose text right
    # after the <br> following <h1> -- NOT its own <p> (confirmed
    # live: the site's own markup here is malformed, missing that
    # opening tag). The FIRST <br> on the page is a different one,
    # nested inside <h2>lot_nr<br></h2>.
    br = h1.find_next_sibling("br") if h1 is not None else None
    region_line = (br.next_sibling.strip()
                   if br is not None and isinstance(br.next_sibling, str)
                   else None)
    # Scanned across every <p>, not assumed to be a fixed one -- one
    # auction's own format (A-128) prepends extra region text before
    # the bottle count on the same line, and some lots have additional
    # condition-note <p> tags before or after it. Confirmed live: the
    # price table itself is sometimes a DESCENDANT of the same <p> as
    # the last condition note (the site's own malformed markup again),
    # so get_text() on that <p> would otherwise glue "Schätzung CHF
    # ... Zuschlag CHF ..." onto the end -- split off before that label
    # rather than risk it being mistaken for part of the condition text.
    paragraphs = [p.get_text(" ", strip=True).split("Schätzung")[0].strip()
                  for p in left.find_all("p")]
    # A letter/hyphen run between the digit and "flasche(n)"/"fl." --
    # confirmed real, not hypothetical (A-141 lot 1598): a bottle-size
    # word compounds directly onto it with no space ("1
    # Magnumflasche."), which the plain "Flaschen?" alternative alone
    # would silently miss entirely (not even falling back to a WRONG
    # number -- quantity_text itself would end up None for a lot that
    # plainly has one). Also confirmed real (A-133 lot 1940, A-141 lot
    # 1616): a two-word bottle size hyphenates onto it instead ("1
    # Doppel-Magnumflasche."/"1 Doppel-Magnumflasche, OHK."). Review
    # finding: an earlier version of this used [\w-]*, which (since \w
    # includes digits) could in principle swallow a stray digit run
    # right before the keyword -- (?:[^\W\d_]|-)* allows letters and
    # hyphens only, never a digit, so the bottle-size word itself can
    # never be mistaken for part of the count.
    quantity_text = next(
        (p for p in paragraphs
         if re.search(r"\d+\s*(?:[^\W\d_]|-)*(?:[Ff]laschen?|Fl\.)", p)),
        None)
    estimate_text = _schaetzung_chf(left)
    hammer_text = _zuschlag_chf(left)
    try:
        estimate_chf = _swiss_number(estimate_text)
        hammer_chf = _swiss_number(hammer_text)
    except ValueError as exc:
        raise RuntimeError(
            f"dobiaschofsky/fetch_lot_detail(A{auction_id}, "
            f"{internal_id}): a price on this page isn't a number this "
            "can parse -- investigate before trusting this lot") from exc
    # Confirmed live: present even while the lot's own auction is
    # still the site-wide CURRENT one -- this is this specific lot's
    # own sale date, not a whole-auction-closed marker, and it can
    # differ by lot within the same multi-day auction (confirmed: an
    # art lot sold Thursday, a wine lot from the same auction sold
    # Wednesday). Scoped to its own DIV71112sp block (a SIBLING of
    # ``left``, not a descendant -- it sits outside DIV7111left
    # entirely) rather than the whole raw page text, and its own
    # "A-<n>" segment is cross-checked against auction_id rather than
    # trusted blindly: this sentence is the only place on the page
    # that names BOTH a date and an auction id together, so verifying
    # it names THIS auction is a free, real check against a sale-date
    # sentence that -- however unlikely -- belongs to some other lot.
    date_div = soup.find("div", class_="DIV71112sp")
    date_match = re.search(
        rf"auf der Auktion A-{re.escape(auction_id)} .* am "
        r"(\d{2}\.\d{2}\.\d{4}) versteigert",
        date_div.get_text(" ", strip=True)) if date_div else None
    sale_date = date_match.group(1) if date_match else None
    return {
        "lot_nr": lot_nr,
        "name": name,
        "region_line": region_line,
        "quantity_text": quantity_text,
        "estimate_chf": estimate_chf,
        "hammer_chf": hammer_chf,
        "sale_date": sale_date,
    }


def _price_row_chf(li, label):
    """One labeled row's CHF value from a lot's price table (the table
    also lists EUR/USD conversions) -- shared by both ``Schätzung``
    (estimate, always present) and ``Zuschlag`` (hammer, present only
    once a lot has actually sold -- absent entirely, not a zero/blank
    row, for a withdrawn or unsold lot, confirmed live e.g. A-129 lot
    2527)."""
    table = li.select_one("table")
    if table is None:
        return None
    for tr in table.select("tr"):
        tds = [td.get_text(strip=True) for td in tr.select("td")]
        if len(tds) >= 3 and tds[0] == label and "CHF" in tds[1]:
            return tds[2]
    return None


def _schaetzung_chf(li):
    return _price_row_chf(li, "Schätzung")


def _zuschlag_chf(li):
    return _price_row_chf(li, "Zuschlag")


def _year_in_text(text):
    if not text:
        return None
    match = re.search(r"(?:19|20)\d{2}", text)
    return match.group(0) if match else None


def resolve_results_nav(session):
    """``{auction_id: positional index}`` for every auction
    ``/d112.html``'s own nav currently lists -- one GET, reusable across
    every pending auction in a single caller's run instead of each
    resolving it separately (the mapping is identical for all of them
    within one page load; see ``resolve_results_index``'s docstring for
    why it can never be cached ACROSS runs)."""
    url = f"{BASE_URL}{RESULTS_PAGE}"
    resp = _get_retrying(session, url)
    if resp is None or resp.status_code != 200:
        status = getattr(resp, "status_code", None)
        raise RuntimeError(
            f"dobiaschofsky/resolve_results_nav: {url} never returned "
            f"a readable response (last status: {status})")
    resp.encoding = _ENCODING
    return {aid: index for index, aid in re.findall(
        rf"{re.escape(RESULTS_PAGE)}\?auktion=(\d+)#erg(\d+)", resp.text)}


def resolve_results_index(session, auction_id):
    """The current positional index (e.g. "3") ``/d112.html?auktion=N``
    needs to show ``auction_id``'s own results -- confirmed live this
    index is NOT the A-number itself and shifts every time a new auction
    is added (A-142 was index "2" on 2026-12-13; it becomes "3" once
    A-143 goes live), so it must be re-resolved from the page's own nav
    links every call rather than ever cached by auction_id. Returns
    ``None`` if ``auction_id`` has no Ergebnisliste entry at all (not yet
    reached that far back / not yet created).

    A thin single-id convenience wrapper over ``resolve_results_nav`` --
    callers resolving more than one id in the same run should call that
    directly once and reuse its mapping instead of calling this
    repeatedly (each call re-fetches the same page)."""
    return resolve_results_nav(session).get(auction_id)


def fetch_results(session, auction_id, nav=None):
    """``auction_id``'s own Ergebnisliste: ``(is_final, {lot_nr:
    hammer_chf})`` across every department (callers intersect against
    their own wine lot numbers -- see module docstring). ``is_final`` is
    False while the list is still marked "Vorläufige Ergebnisliste, ohne
    Gewähr" (confirmed live: present only for the currently-running
    auction); callers must not archive a non-final result as the
    auction's finished one.

    ``nav``, if given, is a pre-fetched ``resolve_results_nav`` mapping
    -- pass one in when resolving several auctions in the same run to
    avoid a redundant nav-page fetch per auction; left as ``None`` this
    resolves its own (single-auction callers, tests).

    Raises if ``auction_id`` has no Ergebnisliste entry at all yet (not
    in ``nav``/``resolve_results_nav``) -- a pending catalog snapshot
    with nothing to join against yet is a caller bug (this auction can't
    have been seen as "live" -- the only way a snapshot is ever taken --
    without also already having an Ergebnisliste entry; confirmed live,
    A-142 had one while still the live auction).
    """
    index = (nav if nav is not None else resolve_results_nav(session)) \
        .get(auction_id)
    if index is None:
        raise RuntimeError(
            f"dobiaschofsky/fetch_results(A{auction_id}): no "
            "Ergebnisliste entry at all for this auction -- a pending "
            "catalog snapshot should never exist for an auction that "
            "was never live")
    url = f"{BASE_URL}{RESULTS_PAGE}?auktion={index}"
    resp = _get_retrying(session, url)
    if resp is None or resp.status_code != 200:
        status = getattr(resp, "status_code", None)
        raise RuntimeError(
            f"dobiaschofsky/fetch_results(A{auction_id}): {url} never "
            f"returned a readable response (last status: {status})")
    resp.encoding = _ENCODING
    text = resp.text
    anchor_name = f"erg{auction_id}"
    soup = BeautifulSoup(text, "html.parser")
    anchor = soup.find("a", attrs={"name": anchor_name})
    right = anchor.find_parent("div", class_="DIV7132right") \
        if anchor is not None else None
    if right is None:
        raise RuntimeError(
            f"dobiaschofsky/fetch_results(A{auction_id}): results block "
            "not found, or anchor doesn't match the requested auction -- "
            "resolve_results_index's positional mapping may be stale")
    # Confirmed live across all 43 auctions on site (A-100..A-142): the
    # full results list is paginated into 4 "DIV7132ergebnisspalte"
    # columns (one <ul> each, matching the printed catalog's own
    # multi-column layout), not one -- a result list long enough to
    # span beyond the first column used to go silently missing here
    # (only the first ~500 of up to ~2900 lots were ever read). Parsed
    # structurally (DOM, not a string offset into raw HTML) so nothing
    # between the last column and the page footer -- e.g. the sibling
    # "headrightelements" box this page always has right there -- can
    # ever be mistaken for part of this auction's own results.
    columns = right.find_all("div", class_="DIV7132ergebnisspalte")
    if not columns:
        raise RuntimeError(
            f"dobiaschofsky/fetch_results(A{auction_id}): no results "
            "columns found inside the auction's own results block")
    # "Vorläufige Ergebnisliste, ohne Gewähr", when present, always sits
    # between the anchor/heading and the first column -- scoped to that
    # header region (not an arbitrary character count, nor the whole,
    # possibly thousands-of-rows-long "right" subtree re-serialized just
    # to search it) by walking the DOM only up to the first column.
    header_parts = []
    for node in anchor.next_elements:
        if node is columns[0]:
            break
        if isinstance(node, str):
            header_parts.append(node)
    is_final = "Vorläufige" not in "".join(header_parts)
    prices = {}
    for column in columns:
        for li in column.find_all("li"):
            # Anchored on the "lot"/"wert" CSS class, not span position
            # -- confirmed live this always holds, but a row with its
            # two spans swapped would otherwise silently produce a
            # wrong lot->price mapping with no error at all.
            lot_span = li.find("span", class_="lot")
            wert_span = li.find("span", class_="wert")
            if lot_span is None or wert_span is None:
                raise RuntimeError(
                    f"dobiaschofsky/fetch_results(A{auction_id}): a "
                    "results row is missing its lot-number or price "
                    "span -- investigate before trusting any price "
                    "already parsed from this page")
            # Confirmed live: one auction (A-132) has a lot number span
            # with a stray leading control character ("\x0c\n1") --
            # get_text(strip=True) already discards that, same as any
            # ordinary whitespace.
            lot_nr = lot_span.get_text(strip=True)
            if lot_nr == "LOT":
                continue  # the column's own header row, not a lot
            # re.fullmatch, not str.isdigit() -- isdigit() also accepts
            # non-ASCII "digit" characters (e.g. "²") that would
            # never match the catalog's own plain-ASCII lot numbers.
            if not re.fullmatch(r"[0-9]+", lot_nr):
                raise RuntimeError(
                    f"dobiaschofsky/fetch_results(A{auction_id}): a lot "
                    f"span is neither the column header nor a number "
                    f"({lot_nr!r}) -- investigate before trusting this "
                    "page")
            price_text = wert_span.get_text(strip=True)
            # Required to be digits/apostrophes/whitespace only (the
            # only shape ever seen live) before calling _swiss_number,
            # whose own digit-stripping regex would otherwise silently
            # glue two separate numeric fragments (e.g. a stray
            # footnote number) into one bogus price with no error.
            if price_text and not re.fullmatch(r"[\d'.\s\xa0]*",
                                               price_text):
                raise RuntimeError(
                    f"dobiaschofsky/fetch_results(A{auction_id}): lot "
                    f"{lot_nr}'s price {price_text!r} isn't a number "
                    "this can parse -- investigate before trusting any "
                    "price already parsed from this page")
            try:
                price = _swiss_number(price_text)
            except ValueError as exc:
                raise RuntimeError(
                    f"dobiaschofsky/fetch_results(A{auction_id}): lot "
                    f"{lot_nr}'s price {price_text!r} isn't a number "
                    "this can parse -- investigate before trusting any "
                    "price already parsed from this page") from exc
            if price is None:
                continue  # blank/dash price cell -- not a real result
            # Checked only once a lot's price is known to be real --
            # otherwise a lot's SECOND, blank/withdrawn occurrence
            # would falsely raise this for what is actually its only
            # real result, depending on which occurrence came first.
            if lot_nr in prices:
                raise RuntimeError(
                    f"dobiaschofsky/fetch_results(A{auction_id}): lot "
                    f"{lot_nr} appears more than once in the results -- "
                    "ambiguous which price is real, investigate")
            prices[lot_nr] = price
    return is_final, prices


class DobiaschofskyFetcher:
    provider = "dobiaschofsky"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):  # pylint: disable=unused-argument
        return [AuctionRef(
            provider=self.provider,
            auction_id="wein",
            url=self.base_url + WINE_PAGE,
        )]

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or resp.status_code != 200:
            raise RuntimeError(
                f"dobiaschofsky/fetch({ref.auction_id}): page never "
                "returned a readable response")
        resp.encoding = _ENCODING
        lots = self._extract_lots(session, resp.text)
        if not lots:
            raise RuntimeError(
                f"dobiaschofsky/fetch({ref.auction_id}): page returned "
                "zero lots -- a markup change or a genuinely empty page "
                "would otherwise be archived as a legitimate empty sale")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"id": ref.auction_id, "name": None,
                              "date": None},
                  "lots": lots},
        )

    @staticmethod
    def _extract_lots(session, html):
        soup = BeautifulSoup(html, "html.parser")
        lots = []
        for form in soup.select("form[action*='d346-']"):
            action = form.get("action") or ""
            h3 = form.select_one("h3")
            description = form.select_one("p")
            zuschlag = form.select_one("div.gridtextheight2Highlights")
            internal_id = _lot_id(action)
            auction_ref = _auction_ref(action)
            quantity_text = None
            if internal_id and auction_ref and auction_ref.startswith("A"):
                # Degraded, not raised -- same reasoning as the sibling
                # per-lot lookup in fetch_current_wine_catalog: one
                # lot's own detail fetch is an independent request, and
                # this fetcher's single "wein" ref covers every
                # highlight lot at once, so letting it raise here would
                # lose ALL of them over one lot's quantity lookup.
                try:
                    detail = fetch_lot_detail(
                        session, auction_ref[1:], internal_id)
                except RuntimeError as exc:
                    print(f"##[warning] dobiaschofsky/fetch: lot "
                          f"{internal_id}'s own detail page fetch failed "
                          f"({exc}) -- its quantity is left unknown, not "
                          "aborting the rest of the highlights",
                          flush=True)
                    detail = None
                quantity_text = detail["quantity_text"] if detail else None
            lots.append({
                "lot_nr": internal_id,
                "name": h3.get_text(strip=True) if h3 else None,
                "vintage": _year(action),
                "estimate_chf": None,
                "hammer_chf": _swiss_number(
                    zuschlag.get_text(strip=True) if zuschlag else None),
                "description": _description(
                    description.get_text(strip=True) if description else None,
                    auction_ref),
                "quantity_text": quantity_text,
            })
        return lots


def _lot_id(action):
    match = re.search(r"-A\d+-(\d+)-", action)
    return match.group(1) if match else None


def _year(action):
    match = re.search(r"-((?:19|20)\d{2})\.html", action)
    return match.group(1) if match else None


def _auction_ref(action):
    match = re.search(r"-(A\d+)-", action)
    return match.group(1) if match else None


def _description(description, auction_ref):
    if auction_ref and description:
        return f"{auction_ref} | {description}"
    return description


def _swiss_number(text):
    if not text:
        return None
    digits = re.sub(r"[^\d.]", "", text.replace("'", ""))
    return float(digits) if digits else None

"""Fetcher for Pandolfini auction results (server-rendered, login required).

Pandolfini requires a logged-in session (``codiceutente_pandolfini`` cookie)
to reveal results; the results are server-side rendered with the lots embedded
as JSON-LD (``ItemList``).

- discover: paginate ``/uk/calendar/calendar.asp?astePass=true&dip=47&pag={n}``
  (1-indexed, ``dip=47`` is the site's own "wine" department filter, confirmed
  via the department page's own markup) for ``/uk/auction-{id}/{slug}.asp``
  links, stopping on the first page with none.
- fetch: load the auction page and extract the JSON-LD ``SaleEvent`` (meta)
  and ``ItemList`` (lots: ``name``, ``offers.price`` = sold price incl.
  buyer's premium, ``offers.priceCurrency``, ``availability``).

Review finding, confirmed real: unlike every other recently-hardened
fetcher in this package (hdh, koppe, winebarrel, langtons,
dobiaschofsky, weinauktionator), neither discover() nor fetch() here
checked HTTP status or retried a transient failure, and neither
raised on an empty result -- a block page, a login/session expiry, or
a markup change would have silently discovered zero auctions or
archived a zero-lot sale as a legitimate one, indistinguishable from
there genuinely being nothing. Both now go through the same
``_get_retrying`` pattern and fail loud on an empty result, matching
the rest of the package.

Confirmed real, MAJOR data-loss finding, live (2026-12-12): discover()
used to instead parse ``/uk/departments/fine-and-collectible-wines.asp``,
which (like several other houses fixed in this campaign) only ever lists
a handful of the most recent auctions -- 5, at the time this was checked
-- not the full history. The site's own "past auctions" calendar, filtered
to the wine department (``dip=47``) and paginated, lists 60 wine auctions
spanning id 6 through 1480; 53 of those had never been fetched at all.
Every one of the 59 genuinely wine auctions sampled (full fetch, first
lots inspected by hand) returned real, plausible wine lots. The one
exception, auction 24 ("Masterpieces from Italian Collections"), is
miscategorized under ``dip=47`` on Pandolfini's own site despite being a
pure fine-art/decorative-objects sale (lots like "COPPA BACCELLATA",
"GRANDE SCULTURA DI MORO") -- excluded explicitly below rather than
archived as wine data, since ``load_pandolfini()`` in build_db.py takes
every lot's raw ``name`` as its wine field with no content filtering at
all. The several "charity auction" sales (ids 1108/1192/1264/1341) do
mix in a handful of non-wine donated items (seen: "Cuccinelli", "Doriani
Cashmere") alongside mostly-wine lots -- NOT excluded, since they're
still overwhelmingly real wine data and this is the same kind of
occasional off-category lot any auction house's own listings can contain,
not a wholesale miscategorization like auction 24's.

Live-verified end to end: of the 52 newly-discovered auctions actually
fetched (full run, not just the inspection sample above), 51 succeeded;
auction 155 ("Vini pregiati e da collezione") is old enough that the
server no longer returns any ``ItemList`` lots on its own detail page at
all (confirmed: the page itself loads fine, 200, with other JSON-LD
present) -- correctly rejected by fetch()'s existing "zero lots" guard
rather than archived as an empty sale, same failure shape as winefields'
own "header_only" back-catalog auctions.
"""
import json
import re
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.pandolfini.it"
LOGIN_PAGE = f"{BASE_URL}/uk/my-panel/index.asp"
LOGIN_URL = f"{BASE_URL}/uk/controller.asp?action=community-login"
WINE_DEPARTMENT_ID = 47
# Confirmed real (2026-12-12): auction 24 is tagged under the wine
# department (dip=47) on Pandolfini's own site but is a pure fine-art
# sale -- see module docstring. A manual, explicit exclusion rather than
# a content heuristic, since this is a one-off site miscategorization,
# not a pattern worth guessing at generically.
_MISCATEGORIZED_AUCTION_IDS = {"24"}

_MAX_RETRIES = 3
# Review finding: discover()'s pagination has no upper bound otherwise,
# relying entirely on an empty page to stop -- confirmed live that a
# page far past the real last one (tried 50 and 9999) still correctly
# returns zero links rather than clamping to repeat the last real page,
# but a safety cap means a future change in that behavior degrades to a
# loud, diagnosable failure instead of an infinite loop hanging the
# whole monthly cron run. 8 pages cover the full history as of
# 2026-12-12 (60 wine auctions, 8/page); this leaves generous headroom.
_MAX_DISCOVER_PAGES = 50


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


class PandolfiniFetcher:
    provider = "pandolfini"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def auth(self, session, env):
        """Log in with ``PANDOLFINI_USER``/``PANDOLFINI_PWD``.

        Sets the ``codiceutente_pandolfini`` session cookie. Returns True on
        success.
        """
        user = env.get("PANDOLFINI_USER")
        password = env.get("PANDOLFINI_PWD")
        if not user or not password:
            return False
        session.get(LOGIN_PAGE)
        session.post(
            LOGIN_URL,
            data={"usr": user, "psw": password, "remember": "checked",
                  "formName": "userPanel",
                  "_success": f"{self.base_url}/uk/my-panel/index.asp"},
            headers={"Referer": LOGIN_PAGE, "Origin": self.base_url},
        )
        return bool(session.cookies.get("codiceutente_pandolfini"))

    def discover(self, session):
        refs = {}
        page = 1
        while page <= _MAX_DISCOVER_PAGES:
            url = (f"{self.base_url}/uk/calendar/calendar.asp"
                   f"?astePass=true&dip={WINE_DEPARTMENT_ID}&pag={page}")
            resp = _get_retrying(session, url)
            if resp is None or resp.status_code != 200:
                status = getattr(resp, "status_code", None)
                raise RuntimeError(
                    f"pandolfini/discover: {url} never returned a "
                    f"readable response (last status: {status})")
            matches = list(re.finditer(
                r'/uk/auction-(\d+)/([a-z0-9\-]+)\.asp', resp.text,
                re.IGNORECASE))
            if not matches:
                break
            for match in matches:
                # The calendar's own markup zero-pads small ids
                # ("auction-0024"); normalized to match the un-padded
                # ids already recorded in the manifest (e.g. "1376").
                aid = str(int(match.group(1)))
                if aid in _MISCATEGORIZED_AUCTION_IDS:
                    continue
                refs[aid] = AuctionRef(
                    provider=self.provider,
                    auction_id=aid,
                    url=(f"{self.base_url}/uk/auction-{match.group(1)}/"
                         f"{match.group(2)}.asp?action=reset"),
                )
            page += 1
        else:
            raise RuntimeError(
                f"pandolfini/discover: still finding auction links after "
                f"{_MAX_DISCOVER_PAGES} pages -- either the real history "
                "has grown far past what this cap expects, or the "
                "calendar stopped returning an empty terminating page "
                "(e.g. clamping to repeat the last page); investigate "
                "before raising the cap blindly")
        if not refs:
            raise RuntimeError(
                "pandolfini/discover: wine calendar had no auction "
                "links at all -- investigate before assuming there is "
                "genuinely nothing to report")
        return list(refs.values())

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                f"pandolfini/fetch({ref.auction_id}): page never "
                f"returned a readable response (last status: {status})")
        meta, lots = self._extract(resp.text)
        if not lots:
            raise RuntimeError(
                f"pandolfini/fetch({ref.auction_id}): page returned "
                "zero lots -- a markup change, an expired login "
                "session, or a genuinely empty page would otherwise "
                "be archived as a legitimate empty sale")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"id": ref.auction_id,
                              "name": meta.get("name"),
                              "date": meta.get("start_date")},
                  "lots": lots},
        )

    @staticmethod
    def _extract(html):
        meta = {}
        lots = []
        for block in re.finditer(
                r'<script type="application/ld\+json">(.*?)</script>',
                html, re.S):
            data = re.sub(r"[\x00-\x1f]", " ", block.group(1))
            try:
                doc = json.loads(data)
            except (ValueError, TypeError):
                continue
            for entry in doc.get("@graph", []):
                etype = entry.get("@type")
                if etype == "SaleEvent":
                    location = entry.get("location") or {}
                    meta = {
                        "name": entry.get("name"),
                        "start_date": entry.get("startDate"),
                        "location": location.get("name"),
                    }
                elif etype == "ItemList":
                    for item in entry.get("itemListElement", []):
                        product = item.get("item", {})
                        offers = product.get("offers", {})
                        sold = str(offers.get("availability", "")) \
                            .endswith("SoldOut")
                        lots.append({
                            "lot_nr": item.get("position"),
                            "name": (product.get("name") or "").strip(),
                            "estimate_low": None,
                            "estimate_high": None,
                            "sold_price": {
                                "class": "venduto" if sold else "",
                                "value": offers.get("price"),
                            },
                            "description": (product.get("description")
                                            or "").strip() or None,
                        })
        return meta, lots

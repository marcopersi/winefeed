"""Fetcher for Langtons closed-auction results.

- discover: parse ``Auction-ClosedAuction`` for ``Auction-ShowDetails?id=…``
  entries (closed auctions).
- fetch: load ``Auction-ShowDetails?…&isAjax=true`` pages and scrape the
  ``auction-closed-row-tbody`` lot rows (incl. ``Winning bid per item``).

NOT fully hardened against live data loss, unlike the other houses fixed
in this campaign -- this particular development machine's egress IP is
behind a Cloudflare geo-block that returns HTTP 403 with "This website
is currently not accessible from this location" for langtons.com.au
(confirmed via its own ``/cdn-cgi/trace``: this Mac's IP geolocates to
CH, not AU). This is specific to this Mac, not a general "langtons is
unreachable outside Australia" constraint -- CI's own scheduled run on
2026-12-01 fetched new langtons auctions successfully. Set
``LANGTONS_PROXY_URL`` to route around this Mac's own block for local
verification (e.g. a proxy/VPN exit that isn't geo-blocked) -- every
request goes through it when set, CI needs it unset. Everything below
is an OFFLINE finding (manifest + local archive only), not a
live-confirmed one:

- ``discover()`` reads a single page with no pagination and no HTTP
  status check at all -- a block/challenge page (or a genuine transient
  failure) currently returns zero refs with no error, indistinguishable
  from "no closed auctions right now". Now retried and raises if page 1
  is unreadable or yields zero links (the same pattern already fixed
  for koppe/winebarrel/besch-cannes).
- Whether the listing page itself is genuinely unpaginated, or discover()
  is missing real auctions the same way those three houses' discover()
  did, could not be established offline: auction ids are NOT chronological
  (id order and sale-date order diverge, confirmed from the one-time
  historical-backfill capture in ``Langtons/auctions_directory.json``),
  so the obvious id-density comparison between the historical archive and
  the live manifest proves nothing either way. Left alone here rather
  than guessed at; needs a run from a reachable IP to actually see the
  listing page's structure.
- Every LIVE-fetched auction (as opposed to the historical backfill, which
  carries a real date per entry in ``auctions_directory.json``) is
  archived with ``date: None`` -- there is no equivalent live date source
  currently read, so every new auction loads into the DB with no
  ``lot_date`` at all. Not fixed here for the same reason: nothing seen so
  far shows where a date would come from on the AJAX detail page itself,
  and ``auctions_directory.json`` itself has no script in this repo that
  produced it, so its data source can't be reconstructed from the code
  alone either.
"""
import os
import re
import time
from urllib.parse import unquote

from bs4 import BeautifulSoup

from ..models import AuctionRef, FetchResult

BASE_URL = ("https://www.langtons.com.au/on/demandware.store/"
            "Sites-langtons-Site/en_AU")

_MAX_RETRIES = 3


def _proxies():
    """Read LANGTONS_PROXY_URL fresh on every call (not cached at
    import time) so a test can patch os.environ around a single call
    without import-order surprises. Returns None (no proxies kwarg at
    all, not an empty dict) when unset, so existing fake-session test
    doubles that don't accept a proxies= keyword keep working."""
    url = os.environ.get("LANGTONS_PROXY_URL")
    return {"http": url, "https": url} if url else None

SHOW_LINK = re.compile(
    r'Auction-ShowDetails\?id=(\d+)&(?:amp;)?name=([^&"]+)'
    r'&(?:amp;)?title=([^"&]+)')


def _get_retrying(session, url):
    """A single GET, retried up to _MAX_RETRIES times on either a
    non-200 or the underlying call itself raising. Returns the
    response once read (whatever its final status), or None if every
    attempt raised -- callers must still check ``.status_code``
    themselves; this only guards against the call never returning
    anything to check at all."""
    kwargs = {"timeout": 30}
    proxies = _proxies()
    if proxies:
        kwargs["proxies"] = proxies
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, **kwargs)
            if resp.status_code == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp


def _money(text):
    if not text:
        return None
    digits = re.sub(r"[^\d.]", "", text)
    return float(digits) if digits else None


class LangtonsFetcher:
    provider = "langtons"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        url = (f"{self.base_url}/Auction-ClosedAuction"
               f"?cgid=cat-auctions-auction-results-and-reports"
               f"&auctionStatus=Closed")
        resp = _get_retrying(session, url)
        if resp is None or resp.status_code != 200:
            raise RuntimeError(
                "langtons/discover: closed-auctions page never returned "
                "a readable response")
        html = resp.text
        refs = []
        seen = set()
        for match in SHOW_LINK.finditer(html):
            aid, name, title = match.group(1), match.group(2), match.group(3)
            if aid in seen:
                continue
            seen.add(aid)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=aid,
                url=(f"{self.base_url}/Auction-ShowDetails?id={aid}"
                     f"&name={name}&clearSearch=true&isAjax=true"),
                title=unquote(title),
            ))
        if not refs:
            raise RuntimeError(
                "langtons/discover: closed-auctions page returned no "
                "Auction-ShowDetails links at all")
        return refs

    def fetch(self, session, ref):
        lots = []
        offset = 0
        prev_page_lots = None
        prev_page_was_full = False
        while True:
            url = (f"{ref.url}&offset={offset}&searchTerm="
                   f"&totalcount=999999&currentItemsCount=2")
            page_resp = _get_retrying(session, url)
            if page_resp is None or page_resp.status_code != 200:
                raise RuntimeError(
                    f"langtons/fetch({ref.auction_id}): page at offset "
                    f"{offset} never returned a readable response")
            page_lots = self._parse_lots(page_resp.text)
            if not page_lots:
                if prev_page_was_full:
                    # A full (20-lot) page followed immediately by an
                    # empty one is as likely to be a transient glitch
                    # as a genuine end -- re-request this same offset
                    # once before accepting it as done.
                    page_resp = _get_retrying(session, url)
                    if page_resp is None or page_resp.status_code != 200:
                        raise RuntimeError(
                            f"langtons/fetch({ref.auction_id}): page at "
                            f"offset {offset} never returned a readable "
                            "response on re-check")
                    page_lots = self._parse_lots(page_resp.text)
                if not page_lots:
                    break
            if page_lots == prev_page_lots:
                raise RuntimeError(
                    f"langtons/fetch({ref.auction_id}): the page at "
                    f"offset {offset} is identical to the one before it "
                    "-- the offset parameter looks like it's being "
                    "ignored, which would otherwise loop forever")
            lots.extend(page_lots)
            prev_page_lots = page_lots
            prev_page_was_full = len(page_lots) >= 20
            if len(page_lots) < 20:
                break
            offset += 20
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"id": ref.auction_id, "name": ref.title,
                              "date": None},
                  "lots": lots},
        )

    @staticmethod
    def _parse_lots(html):
        soup = BeautifulSoup(html, "html.parser")
        lots = []
        for tbody in soup.select(".auction-closed-row-tbody"):
            name_el = tbody.select_one(".wine-name")
            desc_el = tbody.select_one(".wine-description")
            fields = {}
            for td in tbody.select("td[data-label]"):
                fields[td.get("data-label")] = td.get_text(strip=True)
            lots.append({
                "lot": fields.get("Lot #"),
                "wine": name_el.get_text(strip=True) if name_el else None,
                "region": desc_el.get_text(strip=True) if desc_el else None,
                "classification": fields.get("Classification"),
                "vintage": fields.get("Vintage"),
                "notes": fields.get("Notes"),
                "quantity": fields.get("Quantity"),
                "winning_bid": _money(fields.get("Winning bid per item")),
                "currency": "AUD",
            })
        return lots

"""Fetcher for Dobiaschofsky (dobiaschofsky.com) wine results.

The wine page (``/d346.html``) is NOT a rolling results feed -- its own
breadcrumb is "Highlights vergangener Auktionen" (highlights of past
auctions), a small, largely static set of ~14 all-time showcase lots
(confirmed live: a lot on it was sold in 2019, still listed today). It is
scraped here only because it is the one source currently wired into this
pipeline; it is NOT auction results coverage for this house.

Confirmed separately (live site, 2026-12-09) and NOT acted on in this
fetcher: the real per-auction results exist at ``/d112.html?auktion=N``
(lot number + final hammer price, every closed auction back to A-100) and
the real wine-only lot listing with full name/description/estimate exists
at ``/d147.html`` (Katalog, POST ``kat=415``) -- but only for whichever
auction is currently open, with no equivalent for already-closed ones
found. Building real results coverage needs a capture-while-open /
finalize-once-closed design (name+estimate from Katalog while current,
final hammer from the Ergebnisliste once closed) that is well beyond a
hardening fix -- flagged to the user rather than guessed at here.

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
        lots = self._extract_lots(resp.text)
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
    def _extract_lots(html):
        soup = BeautifulSoup(html, "html.parser")
        lots = []
        for form in soup.select("form[action*='d346-']"):
            action = form.get("action") or ""
            h3 = form.select_one("h3")
            description = form.select_one("p")
            zuschlag = form.select_one("div.gridtextheight2Highlights")
            lots.append({
                "lot_nr": _lot_id(action),
                "name": h3.get_text(strip=True) if h3 else None,
                "vintage": _year(action),
                "estimate_chf": None,
                "hammer_chf": _swiss_number(
                    zuschlag.get_text(strip=True) if zuschlag else None),
                "description": _description(
                    description.get_text(strip=True) if description else None,
                    _auction_ref(action)),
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

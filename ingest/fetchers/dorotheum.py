"""Fetcher for Dorotheum auction results.

Dorotheum is server-side rendered behind a Cloudflare challenge; the session
must use browser impersonation (``curl_cffi``) so the challenge is solved
automatically.

- discover: parse ``/de/auktionsergebnisse/`` for ``/de/a/{id}/`` links.
- fetch: load the auction page and extract the inline ``var lots = {...}``
  JSON (keyed by lot uid). Each lot carries ``titel``, ``postennummer``,
  ``preisFloat`` (hammer), ``preis1`` ("Erzielter Preis"), ``preis2``
  ("Schätzwert"), ``preis3`` ("Startpreis") and ``beschreibung``.
"""
import re
import time
from json.decoder import JSONDecoder

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.dorotheum.com"
# Neither discover() nor fetch() checked the response status or
# retried a transient failure -- a non-200 (or an unsolved Cloudflare
# challenge page) would be parsed as if it were the real page: an
# empty/garbled ``html`` string either yields zero auction-id matches
# in discover() (silently returning too few auctions) or no "var
# lots = " marker in fetch() (silently returning zero lots for an
# auction that may well have real ones -- dedup-by-id means that bad
# result is never retried on a future run).
_MAX_RETRIES = 3


def _get_retrying(session, url):
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url)
            if getattr(resp, "status_code", 200) == 200:
                return resp
        except Exception:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            resp = None
        if attempt < _MAX_RETRIES - 1:
            time.sleep(2 ** attempt)
    return resp


class DorotheumFetcher:
    provider = "dorotheum"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        url = f"{self.base_url}/de/auktionsergebnisse/"
        resp = _get_retrying(session, url)
        if resp is None or getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(
                f"{self.provider}/discover: {url} never returned a "
                f"readable response (last status: "
                f"{getattr(resp, 'status_code', None)})")
        html = resp.text
        refs = []
        seen = set()
        for match in re.finditer(r'/de/a/(\d+)/', html):
            aid = match.group(1)
            if aid in seen:
                continue
            seen.add(aid)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=aid,
                url=f"{self.base_url}/de/a/{aid}/",
            ))
        if not refs:
            # Review finding: an HTTP-200 response with an empty body or
            # an unsolved Cloudflare challenge page still passes the
            # status check above, and re.finditer on it just yields
            # zero matches -- indistinguishable from a real discovery
            # that found nothing, which never legitimately happens here
            # (the overview page always lists past auctions).
            raise RuntimeError(
                f"{self.provider}/discover: {url} had no "
                f"/de/a/{{id}}/ auction links at all (possibly an "
                f"unsolved challenge page or a changed page structure)")
        return refs

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(
                f"{self.provider}/{ref.auction_id}: {ref.url} never "
                f"returned a readable response (last status: "
                f"{getattr(resp, 'status_code', None)})")
        raw = self._extract_lots(resp.text, ref.auction_id)
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            data={"auction": {"id": ref.auction_id, "name": None,
                              "date": None},
                  "lots": [self._map_lot(lot) for lot in raw.values()]},
        )

    def _extract_lots(self, html, auction_id):
        marker = html.find("var lots = ")
        if marker == -1:
            raise RuntimeError(
                f"{self.provider}/{auction_id}: no 'var lots = ' marker "
                f"found on the auction page (possibly an unsolved "
                f"challenge page or a changed page structure)")
        start = html.find("{", marker)
        return JSONDecoder().raw_decode(html[start:])[0]

    @staticmethod
    def _map_lot(lot):
        price = lot.get("preisFloat")
        return {
            "lot_nr": lot.get("postennummer"),
            "name": lot.get("titel"),
            "estimate": _parse_price(lot.get("preis2")),
            "realized_price": price,
            "sold": 1 if price else 0,
            "currency": "EUR",
            "description": lot.get("beschreibung"),
        }


def _parse_price(text):
    """European number format: 'EUR 1.500,-' -> 1500.0, 'EUR 800,-' -> 800.0.

    An unsold lot's ``preis2`` can be an estimate *range* instead of one
    value, e.g. "EUR 8.000,- bis EUR 10.000,-" -- confirmed real case,
    broke CI with "could not convert string to float: '8000.10000.'"
    (both thousands-separator dots survive the cleanup as if they were
    decimal points, once the two numbers' digits run together). Takes the
    low end in that case -- a real sub-value of the range, not a guess;
    build_db.load_dorotheum already copies one number into both
    estimate_low and estimate_high anyway.
    """
    if not text:
        return None
    digits = re.sub(r"[^\d.]", "",
                    str(text).replace(".", "").replace(",", "."))
    if not digits:
        return None
    parts = digits.split(".")
    if len(parts) > 2:
        digits = parts[0]
    return float(digits) if digits else None

"""Fetcher for Dorotheum auction results.

Dorotheum is server-side rendered behind a Cloudflare challenge; the session
must use browser impersonation (``curl_cffi``) so the challenge is solved
automatically.

- discover: parse ``/de/auktionsergebnisse/`` for ``/de/a/{id}/`` links.
- fetch: load the auction page and extract the lot data (keyed by lot uid).
  Confirmed real, live (2026-12-11): the site migrated from an inline
  ``var lots = {...}`` JS assignment to a ``<script type="application/
  json" id="auction-data">`` block with the lots nested under a "lots"
  key -- confirmed this broke EVERY currently-discoverable auction (20
  of 20, live), not merely the 13 non-wine ones a narrower check first
  suggested; none of the 20 happened to be wine THIS run (pure
  scheduling, confirmed by title), but the next wine auction this house
  runs would have been lost the same way. ``titel``, ``postennummer``
  and ``beschreibung`` are unchanged, but the price fields are NOT: the
  new format adds an explicit ``verkauft`` (sold) flag and per-field
  ``preisNLabel`` text, and which preisN slot holds "Realized price" /
  "Estimate" / "Starting bid" shifts depending on sold state (confirmed
  real, live) -- see _map_lot's own label-driven lookup. The old marker
  is still checked first in case any page still uses the old format
  (and, with it, the old fixed preis2-is-always-the-estimate reading).
"""
import json
import re
import time
from json.decoder import JSONDecoder

from bs4 import BeautifulSoup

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
        if marker != -1:
            start = html.find("{", marker)
            return JSONDecoder().raw_decode(html[start:])[0]
        soup = BeautifulSoup(html, "html.parser")
        tag = soup.find("script", id="auction-data")
        if tag and tag.string:
            try:
                data = json.loads(tag.string)
            except ValueError:
                pass
            else:
                # Review finding: a bare .get("lots") assumes the parsed
                # JSON root is a dict -- a future format change landing
                # on e.g. a list root would raise an uncaught
                # AttributeError here instead of the intended, clearer
                # RuntimeError below.
                lots = data.get("lots") if isinstance(data, dict) else None
                if isinstance(lots, dict):
                    return lots
        raise RuntimeError(
            f"{self.provider}/{auction_id}: no 'var lots = ' marker and no "
            f"'auction-data' JSON block found on the auction page "
            f"(possibly an unsolved challenge page or a changed page "
            f"structure)")

    @staticmethod
    def _map_lot(lot):
        verkauft = lot.get("verkauft")
        if verkauft is None:
            # Old "var lots = " format (no longer seen on any currently
            # live page, but a page could still use it -- see
            # _extract_lots): no explicit sold flag or price labels at
            # all, just preisFloat (hammer price when sold) and a
            # fixed preis2 = "Schätzwert" (estimate).
            realized = lot.get("preisFloat")
            sold = 1 if realized else 0
            estimate_text = lot.get("preis2")
        else:
            # New "auction-data" JSON format (confirmed real, live,
            # 2026-12-11): verkauft is authoritative, and which preisN
            # slot holds "Realized price"/"Estimate"/"Starting bid"
            # SHIFTS depending on sold state (preis2 is "Estimate"
            # when sold but "Starting bid" when not) -- a positional
            # read, inherited unchanged from the old format, recorded
            # an unsold lot's starting bid as if it were its realized
            # price. Label-driven lookup is the only safe way to find
            # each one; preisFloat equals whichever one is this lot's
            # own single headline number (realized price when sold,
            # otherwise the starting bid), so it's still correct for
            # realized_price once gated on verkauft.
            sold = 1 if verkauft else 0
            realized = lot.get("preisFloat") if verkauft else None
            estimate_text = _price_field_by_label(lot, "estimate")
        return {
            "lot_nr": lot.get("postennummer"),
            "name": lot.get("titel"),
            "estimate": _parse_price(estimate_text),
            "realized_price": realized,
            "sold": sold,
            "currency": "EUR",
            "description": lot.get("beschreibung"),
        }


def _price_field_by_label(lot, keyword):
    """Find the preisN field whose own preisNLabel contains ``keyword``
    (case-insensitive), since the new auction-data format's price
    slots aren't fixed -- see _map_lot."""
    for n in (1, 2, 3):
        label = (lot.get(f"preis{n}Label") or "").lower()
        if keyword in label:
            return lot.get(f"preis{n}")
    return None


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

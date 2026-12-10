"""Fetcher for Pandolfini auction results (server-rendered, login required).

Pandolfini requires a logged-in session (``codiceutente_pandolfini`` cookie)
to reveal results; the results are server-side rendered with the lots embedded
as JSON-LD (``ItemList``).

- discover: parse ``/uk/departments/fine-and-collectible-wines.asp`` for
  ``/uk/auction-{id}/{slug}.asp`` links.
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
"""
import json
import re
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.pandolfini.it"
LOGIN_PAGE = f"{BASE_URL}/uk/my-panel/index.asp"
LOGIN_URL = f"{BASE_URL}/uk/controller.asp?action=community-login"

_MAX_RETRIES = 3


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
        resp = _get_retrying(
            session,
            f"{self.base_url}/uk/departments/"
            "fine-and-collectible-wines.asp")
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                "pandolfini/discover: departments page never returned "
                f"a readable response (last status: {status})")
        html = resp.text
        refs = []
        seen = set()
        for match in re.finditer(r'/uk/auction-(\d+)/([a-z0-9\-]+)\.asp',
                                 html):
            aid = match.group(1)
            if aid in seen:
                continue
            seen.add(aid)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=aid,
                url=(f"{self.base_url}/uk/auction-{aid}/"
                     f"{match.group(2)}.asp?action=reset"),
            ))
        if not refs:
            raise RuntimeError(
                "pandolfini/discover: departments page had no auction "
                "links at all -- investigate before assuming there is "
                "genuinely nothing to report")
        return refs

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

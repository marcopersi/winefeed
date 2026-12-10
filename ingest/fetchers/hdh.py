"""Fetcher for Hart Davis Hart auction result PDFs.

- discover: parse ``/auction-archives/`` for ``{YYMM}_AuctionResults*.pdf``
  links and use the sale number (e.g. ``2609``) as the auction id. Confirmed
  live (2026-12-10): the whole archive (98 sales back to 2021) renders on
  this one page with no pagination -- there's nothing further to page
  through, just this page's own reliability to guard against.
- fetch: download the result PDF bytes (the actual parsing is a separate
  step) and sanity-check it's actually a PDF -- confirmed live, every
  current results file starts with the ``%PDF-`` magic bytes and ends with
  an ``%%EOF`` marker (same check already used for denzauktionen's result
  PDFs). Without it, a block page or a truncated download would be
  archived as ``*.pdf`` and -- since dedup is by auction_id -- never
  re-fetched.
"""
import re
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://hdhauctions.com"

RESULTS_LINK = re.compile(
    r'https://hdhauctions\.com/wp-content/uploads/\d{4}/\d{2}/'
    r'(\d{4})_AuctionResults[A-Za-z_]*\.pdf')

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


class HdhFetcher:
    provider = "hdh"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        resp = _get_retrying(session, f"{self.base_url}/auction-archives/")
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                "hdh/discover: auction-archives page never returned a "
                f"readable response (last status: {status})")
        html = resp.text
        refs = []
        seen = set()
        for match in RESULTS_LINK.finditer(html):
            sale = match.group(1)
            if sale in seen:
                continue
            seen.add(sale)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=sale,
                url=match.group(0),
                title=f"HDH {sale}",
            ))
        if not refs:
            raise RuntimeError(
                "hdh/discover: auction-archives page returned no "
                "AuctionResults PDF links at all")
        return refs

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                f"hdh/fetch({ref.auction_id}): page never returned a "
                f"readable response (last status: {status})")
        content = resp.content
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
            raise RuntimeError(
                f"hdh/fetch({ref.auction_id}): response for {ref.url} "
                f"doesn't look like a valid PDF ({len(content)} bytes)")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            content=content,
            filename=f"{ref.auction_id}_results.pdf",
        )

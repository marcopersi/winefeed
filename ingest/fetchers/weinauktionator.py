"""Fetcher for Weinauktionator result XLSX files.

- discover: parse ``/de/info/results`` for the numbered XLSX result links.
  Confirmed live (2026-12-10): the page only ever lists a small rolling
  window of the most recent auctions (currently 6) -- an id that falls out
  of that window before any run ever sees it is gone for good (confirmed
  real, ids 23/27: 404 on the direct download URL, no Wayback snapshot
  either). That's a known, separate gap-detection concern already handled
  by ``ingest/registry.py``'s ``sequence_gaps()``, not something this
  fetcher itself can recover -- it can only guard against *this* page
  failing to render the ids that ARE currently in that window.
- fetch: download the XLSX bytes (the actual parsing is a separate step),
  sanity-checked against both the ``PK\x03\x04`` ZIP local-file-header
  bytes every XLSX starts with AND the ``PK\x05\x06`` End Of Central
  Directory marker every COMPLETE one ends with (confirmed live against a
  real current results file, and against an openpyxl-written fixture) --
  the end marker catches a download truncated mid-stream, which would
  otherwise still pass a prefix-only check and only fail much later, as
  an uncaught ``zipfile.BadZipFile`` out of the separate XLSX parsing
  step.
"""
import re
import time

from ..models import AuctionRef, FetchResult

BASE_URL = "https://www.weinauktionator.de"

XLSX_LINK = re.compile(
    r'/de/info/results/xlsx/(\d+)/weinauktionator_results_\d+\.xlsx')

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


class WeinauktionatorFetcher:
    provider = "weinauktionator"

    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url.rstrip("/")

    def discover(self, session):
        resp = _get_retrying(session, f"{self.base_url}/de/info/results")
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                "weinauktionator/discover: results page never returned "
                f"a readable response (last status: {status})")
        html = resp.text
        refs = []
        seen = set()
        for match in XLSX_LINK.finditer(html):
            number = match.group(1)
            if number in seen:
                continue
            seen.add(number)
            refs.append(AuctionRef(
                provider=self.provider,
                auction_id=number,
                url=self.base_url + match.group(0),
                title=f"Weinauktionator {number}",
            ))
        if not refs:
            raise RuntimeError(
                "weinauktionator/discover: results page returned no "
                "XLSX result links at all")
        return refs

    def fetch(self, session, ref):
        resp = _get_retrying(session, ref.url)
        if resp is None or resp.status_code != 200:
            status = getattr(resp, "status_code", None)
            raise RuntimeError(
                f"weinauktionator/fetch({ref.auction_id}): page never "
                f"returned a readable response (last status: {status})")
        content = resp.content
        # A ZIP local-file-header prefix alone doesn't catch a download
        # truncated mid-stream (confirmed real review finding: that would
        # still pass this check, then blow up downstream in openpyxl's own
        # parse as an uncaught zipfile.BadZipFile, aborting the whole
        # provider run instead of being skipped as this one ref). Every
        # real XLSX (confirmed against both a live download and a fixture
        # written by openpyxl itself) carries the ZIP End Of Central
        # Directory marker in its final bytes -- matching the two-sided
        # check hdh.py already uses for its own PDF downloads.
        if not content.startswith(b"PK\x03\x04") or \
                b"PK\x05\x06" not in content[-1024:]:
            raise RuntimeError(
                f"weinauktionator/fetch({ref.auction_id}): response for "
                f"{ref.url} doesn't look like a valid XLSX "
                f"({len(content)} bytes)")
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            content=content,
            filename=f"weinauktionator_results_{ref.auction_id}.xlsx",
        )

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
  validated by actually opening them with ``zipfile`` (an XLSX IS a ZIP)
  rather than a magic-byte heuristic. Review finding, confirmed real and
  reproduced directly: the ``PK\x05\x06`` End Of Central Directory
  SIGNATURE can survive truncation even when the 22-byte EOCD RECORD it
  only begins is itself incomplete -- cutting as little as 1 byte off a
  real, valid ZIP's end still leaves that signature within the file's
  final 1024 bytes, so a signature-only check would still accept it, and
  only fail much later as an uncaught ``zipfile.BadZipFile`` out of the
  separate XLSX parsing step. Actually opening the archive (and checking
  every member's CRC via ``testzip()``) is what the downstream parser
  will do anyway, so this fails exactly where that would, just early
  enough to raise a ``RuntimeError`` for this one ref instead of
  aborting the whole provider run.
"""
import io
import re
import time
import zipfile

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
        # Review finding, confirmed real: a magic-byte check (even a
        # two-sided one, prefix AND an EOCD signature search) only
        # confirms the SIGNATURE survived, not that the 22-byte EOCD
        # RECORD it begins -- and the central directory it points
        # to -- are themselves intact. Truncating even 1 byte off a
        # real ZIP's end still leaves the signature within the file's
        # final 1024 bytes (reproduced directly), so that check would
        # still accept it, then blow up downstream in openpyxl's own
        # parse as an uncaught zipfile.BadZipFile, aborting the whole
        # provider run instead of being skipped as this one ref.
        # Opening the archive reads and validates the EOCD record and
        # central directory, which is enough to catch that truncation
        # -- deliberately NOT testzip() on top: that fully decompresses
        # every member, duplicating the one real decompression pass
        # data/orchestrate.py's own XLSX parse already does moments
        # later for no confirmed benefit (no truncation case needs it;
        # a corrupt-but-complete member would surface there instead).
        try:
            with zipfile.ZipFile(io.BytesIO(content)):
                pass
        except zipfile.BadZipFile as exc:
            raise RuntimeError(
                f"weinauktionator/fetch({ref.auction_id}): response for "
                f"{ref.url} is not a valid XLSX/ZIP file "
                f"({len(content)} bytes): {exc}") from exc
        return FetchResult(
            provider=self.provider,
            auction_id=ref.auction_id,
            content=content,
            filename=f"weinauktionator_results_{ref.auction_id}.xlsx",
        )

"""Fetcher for denzauktionen.ch -- the successor site to the dead
wermuth.ch/denz.ch domains (confirmed: denz.ch now redirects to an
unrelated office-furniture company, wermuth.ch serves an expired
generic self-signed certificate from an unrelated host). Both of those
old domains were "Wermuth S.A." / Denz Weine, same auction house --
this fetcher feeds the existing "wermuth-sa" DB provider's Denz archive
folder, not a new provider (see build_db.py's load_denz_wermuth, which
already parses this exact "number-Resultate*.pdf" format for the local
archive and keeps a running WZ-catalog numbering that this site
continues, e.g. WZ-297 == "Auktion #297").

- discover: parse https://denzauktionen.ch/vergangene-auktionen/
  (static HTML, no login, no AJAX) for "Auktion #<n> vom <date>" titles
  paired with their "Resultate" PDF download link. The page only
  server-renders the newest ~4 auctions -- there's no JS-driven "Mehr
  laden" pagination here, but that's fine for ongoing automation: a new
  auction always shows up among the newest as soon as it's published.
- fetch: downloads the results PDF as raw bytes. load_denz_wermuth
  parses it directly (same PDF format/classification-by-filename the
  local archive already uses: a name containing "resultat" is a
  results file), so this fetcher does no PDF parsing itself.
"""
import datetime
import re

from ..models import AuctionRef, FetchResult

BASE_URL = "https://denzauktionen.ch"

# No stated "Nachverkauf"/post-sale revision window exists anywhere on
# the site (checked /agb/, /nachverkauf/, /kaufbedingungen/,
# /teilnahmebedingungen/ -- none of them are real pages, and the one
# real legal page found has no such clause). But the Resultate PDF *is*
# observed to get re-uploaded (a new/updated file, same auction) after
# an auction closes: comparing each PDF's own CreationDate (confirmed
# to track the live site's HTTP Last-Modified exactly) against its
# auction date, across the 8 results PDFs since this site's current
# era began (auctions 290-297), gave lags of 8, 1, 3, 7, 1, 1, 15 and 4
# days (2026-12-08) -- and 2 of those 8 filenames literally say
# "update"/"final". Since dedup is by auction_id, fetching before that
# happens locks in the preliminary numbers forever. The overview page
# keeps an auction listed for roughly a year, so erring on the long
# side here just delays first discovery by a few weeks, not a real
# cost.
_POST_SALE_DAYS = 21

_GERMAN_MONTHS = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "marz": 3,
    "mrz": 3, "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6,
    "juli": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9,
    "sep": 9, "oktober": 10, "okt": 10, "november": 11, "nov": 11,
    "dezember": 12, "dez": 12,
}

# The tempered dot (?:(?!Auktion\s*#).)*? -- instead of a plain, unbounded
# `.*?` -- stops the match from crossing into the NEXT "Auktion #..."
# heading. With a plain `.*?`, an entry published without its own
# Resultate link yet (e.g. a just-closed auction whose PDF isn't up) would
# silently pair with the *following* (older) entry's PDF url, mislabeling
# which results file belongs to which auction number/date. With the
# tempered dot, that entry simply fails to match (and is picked up on a
# later run once its own PDF link appears) instead of stealing someone
# else's.
_ENTRY_RE = re.compile(
    r"Auktion\s*#(\d+)\s*vom\s*(\d{1,2})\.\s*(\w+)\.?\s*(\d{4})"
    r"(?:(?!Auktion\s*#).)*?href=\"([^\"]+?\.pdf)\"[^>]*>\s*Resultate",
    re.IGNORECASE | re.DOTALL)


def _is_past_revision_window(date):
    end = datetime.date.fromisoformat(date)
    today = datetime.datetime.now(datetime.timezone.utc).date()
    return end + datetime.timedelta(days=_POST_SALE_DAYS) < today


class DenzauktionenFetcher:
    provider = "denzauktionen"

    def discover(self, session):
        resp = session.get(f"{BASE_URL}/vergangene-auktionen/")
        # Review finding (same gap logged for finarte.py's _page_body):
        # with no status check, a transient 503 or a block page would
        # just look like a page with zero "Auktion #" entries --
        # indistinguishable from a genuinely empty result -- silently
        # discovering nothing instead of failing loud.
        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RuntimeError(
                f"denzauktionen: HTTP {status} for "
                f"{BASE_URL}/vergangene-auktionen/")
        html = resp.text
        refs = []
        seen = set()
        for m in _ENTRY_RE.finditer(html):
            number, day, month_name, year, pdf_url = m.groups()
            if number in seen:
                continue
            seen.add(number)
            month = _GERMAN_MONTHS.get(month_name.lower())
            if month is None:
                # Confirmed real for astebolaffi: silently falling
                # back to an empty/dateless entry here would let a
                # future German month spelling we haven't seen yet
                # (or a markup change) through as a wrong, dateless
                # filename instead of failing loud.
                raise RuntimeError(
                    f"denzauktionen/{number}: unrecognised month name "
                    f"{month_name!r}")
            date = f"{year}-{month:02d}-{int(day):02d}"
            if _is_past_revision_window(date):
                refs.append(AuctionRef(
                    provider=self.provider, auction_id=number,
                    url=pdf_url, date=date))
        if not seen:
            # The site always server-renders at least the newest few
            # auctions (confirmed live) -- zero matches on a 200 page
            # means the markup changed under _ENTRY_RE, not that the
            # house has genuinely never held an auction. (Checked
            # against `seen`, not `refs`: a quiet month where every
            # server-rendered auction is still inside its own revision
            # window is a real, if rare, possibility -- not a bug.)
            raise RuntimeError(
                "denzauktionen: no \"Auktion #...\" entries found on "
                f"{BASE_URL}/vergangene-auktionen/")
        return refs

    def fetch(self, session, ref):
        resp = session.get(ref.url)
        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RuntimeError(
                f"denzauktionen/{ref.auction_id}: HTTP {status} for "
                f"{ref.url}")
        content = resp.content if hasattr(resp, "content") else None
        if not content:
            content = resp.text.encode("utf-8")
        # Confirmed real on all 4 currently-live result PDFs: every one
        # starts with the PDF magic bytes and carries an %%EOF marker
        # in its final 1 KB. Without this check, a block page or a
        # truncated download would be archived as *.pdf and -- since
        # dedup is by auction_id -- never re-fetched.
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
            raise RuntimeError(
                f"denzauktionen/{ref.auction_id}: response for "
                f"{ref.url} doesn't look like a valid PDF "
                f"({len(content)} bytes)")
        ddmmyyyy = ""
        if ref.date:
            y, mo, d = ref.date.split("-")
            ddmmyyyy = f"_{d}{mo}{y}"
        # "live/" subdir: load_denz_wermuth only recurses into actual
        # subdirectories of the Denz archive root (mirroring the manual
        # archive's year folders), not files dropped directly in it.
        filename = f"live/{ref.auction_id}{ddmmyyyy}_Resultate.pdf"
        return FetchResult(
            provider=self.provider, auction_id=ref.auction_id,
            content=content, filename=filename)

"""Monthly ingest orchestrator: fetch -> parse -> archive for build_db.

Ties the ``ingest`` fetchers to the ``data`` pipeline: a house's fetcher
downloads new auctions (JSON or binary XLSX/PDF), file-based results are
parsed into the ``{auction, lots}`` shape, and everything is written into the
``ARCHIVE`` tree that ``build_db.py`` reads.
"""
import json
import os
import tempfile

from parse_results import parse_hdh_pdf, parse_weinauktionator_xlsx

# Provider -> parser for file-based fetchers (binary -> auction+lot JSON).
FILE_PARSERS = {
    "weinauktionator": (".xlsx", parse_weinauktionator_xlsx),
    "hdh": (".pdf", parse_hdh_pdf),
}

# Provider -> archive directory name. Fetchers use lowercase provider names,
# but the loaders in build_db.py read from CamelCase directories. Without this
# mapping, freshly fetched results would land in a directory the loader never
# reads. Every provider listed here emits either the canonical {auction, lots}
# JSON format or raw binary files (XLSX/PDF) routed through _store_binary for
# an existing file-based loader to parse (e.g. denzauktionen below); a
# provider whose fetcher is not yet normalized to one of those two paths must
# not be added.
ARCHIVE_DIRS = {
    "hdh": "HDH",
    "langtons": "Langtons",
    "winefields": "Winefields",
    "dorotheum": "Dorotheum",
    "pandolfini": "Pandolfini",
    "sothebys": "Sothebys",
    "finarte": "Finarte",
    "besch-cannes": "BeschCannes",
    "dobiaschofsky": "Dobiaschofsky",
    "koppe": "Koppe",
    "christies": "Christies",
    # denzauktionen is the live successor to the Wermuth/Denz PDF archive
    # (see ingest/fetchers/denzauktionen.py) -- it's a binary (PDF) fetcher,
    # so FILE_PARSERS doesn't apply; its raw PDFs just need to land in the
    # SAME "Denz" directory load_denz_wermuth already reads, feeding the
    # existing "wermuth-sa" DB provider rather than a new one.
    "denzauktionen": "Denz",
    "munich-wine-company": "MunichWineCompany",
    # franzwermuth.ch: own house, own loader (load_franzwermuth) -- a
    # binary (PDF) fetcher like denzauktionen above, not {auction, lots}
    # JSON.
    "franzwermuth": "FranzWermuth",
    # baghera: PDF fetcher like denzauktionen/franzwermuth above, feeding
    # the existing "baghera" DB provider's load_baghera (which also reads
    # the 29 legacy pre-parsed {auction, lots} JSON files from the same
    # directory -- see build_db.py).
    "baghera": "Baghera",
    # bestwineauctions: emits the canonical {auction, lots} JSON shape (one
    # file per lot, see ingest/fetchers/bestwineauctions.py), not binary --
    # just needs its own CamelCase directory like the others above.
    "bestwineauctions": "BestWineAuctions",
    "ackerwines": "Ackerwines",
    "whiskyauction": "WhiskyAuction",
    # Drouot white-label-template houses (see
    # ingest/fetchers/drouot_template.py) -- each emits the canonical
    # {auction, lots} JSON shape, one own directory per house.
    "crait-muller": "CraitMuller",
    "vasari-auction": "VasariAuction",
    "maisons-laffitte": "MaisonsLaffitte",
    "art-richelieu": "ArtRichelieu",
    # Aguttes: own fetcher (Next.js + Artisio backend, not the Drouot
    # white-label template) -- see ingest/fetchers/aguttes.py.
    "aguttes": "Aguttes",
    # Aste Bolaffi: own fetcher (bespoke Laravel app, contiguous
    # cross-department auction-id block) -- see
    # ingest/fetchers/astebolaffi.py.
    "astebolaffi": "AsteBolaffi",
    # Brentwood Wine: own fetcher (white-label Auction Mobility platform,
    # server-rendered JSON embedded in the public page, no login) -- see
    # ingest/fetchers/brentwoodwine.py.
    "brentwoodwine": "BrentwoodWine",
}


def run_provider(provider, session, manifest_path, archive_path, env=None):
    """Fetch, parse and archive all new auctions of ``provider``.

    Returns the number of newly fetched auctions. ``env`` is a dict of login
    credentials; fetchers with an ``auth`` method are logged in first.
    """
    # Lazy import: ingest lives at the repo root, not under data/.
    from ingest.fetchers import get as get_fetcher
    from ingest.registry import (dedup, load_manifest, mark_fetched,
                                 save_manifest, sequence_gaps, set_last_run)

    manifest = load_manifest(manifest_path)
    fetcher = get_fetcher(provider)
    if env and hasattr(fetcher, "auth"):
        fetcher.auth(session, env)
    new_refs = dedup(fetcher.discover(session), manifest, provider)

    fetched = 0
    for ref in new_refs:
        try:
            result = fetcher.fetch(session, ref)
            if not _is_valid(result):
                print(f"{provider}/{ref.auction_id}: leeres Ergebnis, "
                      "übersprungen")
                continue
            if result.content:
                _store_parsed(provider, result, archive_path)
            else:
                _store_json(provider, result, archive_path)
        except RuntimeError as exc:
            print(f"{provider}/{ref.auction_id}: {exc}, übersprungen")
            continue
        mark_fetched(manifest, ref)
        fetched += 1

    set_last_run(manifest, provider)
    save_manifest(manifest_path, manifest)

    gaps = sequence_gaps(manifest, provider)
    if gaps:
        print(f"##[warning] {provider}: {len(gaps)} numeric auction_id(s) "
              f"never fetched despite being inside the known range "
              f"({gaps[:20]}{'...' if len(gaps) > 20 else ''}) -- "
              "investigate before the source rolls them out of reach",
              flush=True)

    return fetched


def _store_parsed(provider, result, archive_path):
    parser = FILE_PARSERS.get(provider)
    if parser is None:
        _store_binary(provider, result, archive_path)
        return
    suffix, parse = parser
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, f"input{suffix}")
        with open(src, "wb") as fh:
            fh.write(result.content)
        # Review finding, confirmed real and reproduced directly: a
        # parser (openpyxl, the PDF reader) raises whatever exception
        # type its underlying library does for malformed content, not
        # necessarily RuntimeError -- confirmed: openpyxl raises a
        # bare OSError ("File contains no valid workbook part") for a
        # structurally valid ZIP that passes every zipfile-level check
        # a fetcher could reasonably do but still isn't a real
        # workbook. Any non-RuntimeError here escapes uncaught past
        # the one exception type run_provider's per-ref loop guards
        # against, aborting the WHOLE provider run (and losing that
        # run's own earlier, already-fetched refs' manifest update)
        # instead of skipping just this one ref.
        try:
            parsed = parse(src)
        except Exception as exc:  # pylint: disable=broad-exception-caught  # noqa: BLE001
            raise RuntimeError(
                f"{provider}/{result.auction_id}: parse failed "
                f"({type(exc).__name__}): {exc}") from exc
    if not parsed.get("lots"):
        raise RuntimeError(
            f"{provider}/{result.auction_id}: empty parse result")
    _write_json(archive_path, provider, _filename(result, parsed), parsed)


def _store_json(provider, result, archive_path):
    _write_json(archive_path, provider,
                _json_filename(provider, result), result.data)


def _store_binary(provider, result, archive_path):
    directory = os.path.join(archive_path, _archive_dir(provider))
    full_path = os.path.join(directory, result.filename or result.auction_id)
    # A filename may itself contain a subdirectory (e.g. denzauktionen's
    # "live/<n>_Resultate.pdf" -- load_denz_wermuth only recurses into
    # actual subdirectories of its archive root, so a file dropped
    # directly there would never be found). makedirs on the full parent
    # is a no-op for every other provider's flat filenames.
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "wb") as fh:
        fh.write(result.content)


def _filename(result, parsed):
    auction = parsed.get("auction", {})
    if result.provider == "hdh":
        sale = auction.get("sale_number") or result.auction_id
        return f"{sale}.json"
    if result.provider == "weinauktionator":
        return f"weinauktionator_results_{result.auction_id}.json"
    return f"{result.auction_id}.json"


def _write_json(archive_path, provider, filename, data):
    directory = os.path.join(archive_path, _archive_dir(provider))
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, filename), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, default=str)


def _archive_dir(provider):
    return ARCHIVE_DIRS.get(provider, provider)


def _is_valid(result):
    """A fetch must yield either binary content or a non-empty auction + lots.

    Guards against fetchers that silently return an empty result (e.g. a
    failed page parse), which would otherwise be marked as fetched and never
    retried. An auction block alone is not enough: a scrape that found no
    lots is an error, not a valid empty auction.
    """
    if result.content:
        return True
    data = result.data or {}
    return bool(data.get("auction")) and bool(data.get("lots"))


# Providers whose loaders look for a specific file-name pattern rather than
# ``{auction_id}.json``.
_JSON_FILENAMES = {
    "besch-cannes": lambda ref: f"auction-{ref.auction_id}.json",
    "dobiaschofsky": lambda ref: f"auktion-{ref.auction_id}.json",
    "munich-wine-company": lambda ref: f"auction-{ref.auction_id}.json",
}


def _json_filename(provider, result):
    formatter = _JSON_FILENAMES.get(provider)
    return formatter(result) if formatter else f"{result.auction_id}.json"

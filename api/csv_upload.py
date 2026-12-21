"""Streaming CSV upload with a running size/row cap -- shared by the
catalog-scan CSV-fallback and portfolio CSV upload endpoints.

A raw ``Content-Type: text/csv`` body is not a CORS "simple" content
type, so a browser always preflights it -- the same CSRF defense
api/admin.py's existing PATCH endpoints rely on (see update_user_lock's
own comment), without needing python-multipart/UploadFile for this path.

``request.body()`` buffers the ENTIRE body before any size check can
run (a ``Content-Length`` header is client-controlled and proves
nothing) -- this reads the ASGI receive stream directly instead, with a
running cap enforced chunk by chunk, so an oversized body is rejected
before it's ever fully buffered in memory.
"""
import csv
import io

from fastapi import HTTPException

MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_ROWS = 5000
MAX_CELL_LENGTH = 2000
_SNIFF_SAMPLE_CHARS = 4096


async def read_csv_rows(request, required_columns, optional_columns=()):
    """Stream the request body with a running size cap, decode as
    utf-8-sig, sniff the delimiter (``,``/``;``), and return a list of
    one dict per data row (every value stripped). Raises
    HTTPException(413) on a body over MAX_BODY_BYTES, HTTPException(422)
    on an unparseable/empty header, an unknown or duplicate column, a
    missing required column, a cell over MAX_CELL_LENGTH, or more than
    MAX_ROWS data rows -- never a silent truncation.

    Also enforces the ``Content-Type: text/csv`` this module's own
    docstring assumes as its CSRF defense (a cross-site HTML form can
    only submit one of the three CORS-"simple" content types --
    ``application/x-www-form-urlencoded``, ``multipart/form-data``, or
    ``text/plain`` -- never ``text/csv``, so the browser always
    preflights a genuine ``text/csv`` request). Without this check, a
    hostile ``<form enctype="text/plain">`` could still reach this far:
    the browser would send ``Content-Type: text/plain`` (CORS-simple,
    no preflight, so the CORS allowlist never even gets consulted) and
    this function would happily parse whatever body that form produced
    -- silently voiding the exact protection the module docstring
    describes. HTTPException(415), not 422, since this is about the
    envelope, not the CSV content itself."""
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type != "text/csv":
        raise HTTPException(415, "Content-Type must be text/csv")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, f"upload exceeds {MAX_BODY_BYTES} bytes")
    try:
        text = bytes(body).decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(422, "body is not valid utf-8 text") from None
    if not text.strip():
        raise HTTPException(422, "empty CSV body")
    try:
        dialect = csv.Sniffer().sniff(
            text[:_SNIFF_SAMPLE_CHARS], delimiters=",;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if reader.fieldnames is None:
        raise HTTPException(422, "empty CSV body")
    fieldnames = [(f or "").strip() for f in reader.fieldnames]
    if len(set(fieldnames)) != len(fieldnames):
        raise HTTPException(422, "duplicate column header")
    allowed = set(required_columns) | set(optional_columns)
    unknown = set(fieldnames) - allowed
    if unknown:
        raise HTTPException(
            422, f"unknown column(s): {', '.join(sorted(unknown))}")
    missing = set(required_columns) - set(fieldnames)
    if missing:
        raise HTTPException(
            422, f"missing required column(s): {', '.join(sorted(missing))}")
    rows = []
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            raise HTTPException(422, f"too many rows (max {MAX_ROWS})")
        if None in row:
            # csv.DictReader's restkey: this row has more fields than the
            # header -- without this check, the stray `None` key's value
            # (a list, not a string) would crash .strip() below instead
            # of surfacing as the documented clean 422.
            raise HTTPException(422, f"too many columns in row {i + 1}")
        clean = {}
        for key, value in row.items():
            key = (key or "").strip()
            if value is not None and len(value) > MAX_CELL_LENGTH:
                raise HTTPException(422, f"cell too long in row {i + 1}")
            clean[key] = value.strip() if value else value
        rows.append(clean)
    return rows

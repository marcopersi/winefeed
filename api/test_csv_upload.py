import asyncio
import unittest

from fastapi import HTTPException

from csv_upload import MAX_BODY_BYTES, MAX_ROWS, read_csv_rows


class _FakeRequest:
    """Duck-types just enough of fastapi.Request for read_csv_rows:
    ``.stream()`` as an async generator of byte chunks."""

    def __init__(self, body: bytes, chunk_size=64):
        self._body = body
        self._chunk_size = chunk_size

    async def stream(self):
        for i in range(0, len(self._body), self._chunk_size):
            yield self._body[i:i + self._chunk_size]


def _run(coro):
    return asyncio.run(coro)


class TestReadCsvRows(unittest.TestCase):
    def test_basic_comma(self):
        body = b"a,b\n1,2\n3,4\n"
        rows = _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(rows, [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}])

    def test_semicolon_delimiter(self):
        body = b"a;b\n1;2\n"
        rows = _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(rows, [{"a": "1", "b": "2"}])

    def test_bom_stripped(self):
        body = "﻿a,b\n1,2\n".encode("utf-8")
        rows = _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(rows[0], {"a": "1", "b": "2"})

    def test_optional_column(self):
        body = b"a,b,c\n1,2,3\n"
        rows = _run(read_csv_rows(_FakeRequest(body), ["a", "b"], ["c"]))
        self.assertEqual(rows, [{"a": "1", "b": "2", "c": "3"}])

    def test_missing_required_column(self):
        body = b"a\n1\n"
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_unknown_column(self):
        body = b"a,b,z\n1,2,3\n"
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_duplicate_column(self):
        body = b"a,a\n1,2\n"
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a"]))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_empty_body(self):
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(b""), ["a"]))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_size_cap_exceeded(self):
        body = b"a\n" + (b"x" * (MAX_BODY_BYTES + 1))
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a"]))
        self.assertEqual(ctx.exception.status_code, 413)

    def test_row_count_cap(self):
        body = b"a\n" + b"1\n" * (MAX_ROWS + 1)
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a"]))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_values_stripped(self):
        body = b"a,b\n  1 , 2  \n"
        rows = _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(rows, [{"a": "1", "b": "2"}])

    def test_ragged_row_with_extra_columns_is_a_clean_422(self):
        # Review finding: csv.DictReader stashes extra fields from a row
        # longer than the header under the `None` restkey as a list, not
        # a string -- without an explicit guard, value.strip() below
        # crashed with an unhandled AttributeError instead of a 422.
        body = b"a,b\n1,2,3,4\n"
        with self.assertRaises(HTTPException) as ctx:
            _run(read_csv_rows(_FakeRequest(body), ["a", "b"]))
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()

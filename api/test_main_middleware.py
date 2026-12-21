"""Smoke tests confirming main.py wires up Starlette's own
RequestBodyLimitMiddleware correctly (right class, right kwarg, right
registration order) -- the middleware's own body-size-limiting logic
(Content-Length precheck + streaming byte count) is Starlette's to
test, not re-derived here. What IS project-specific, and the point of
this file, is proving the real app actually rejects an oversized,
UNAUTHENTICATED multipart body before require_admin ever runs -- the
exact scenario main.py's own comment on MAX_REQUEST_BODY_BYTES
documents.
"""
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

import main


def _make_app(max_body_size):
    app = FastAPI()

    @app.post("/echo")
    async def echo(request: Request):
        body = await request.body()
        return {"n": len(body)}

    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=max_body_size)
    return app


class TestRequestBodyLimitWiring(unittest.TestCase):
    def test_body_under_cap_passes_through(self):
        client = TestClient(_make_app(100))
        resp = client.post("/echo", content=b"x" * 50)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["n"], 50)

    def test_content_length_over_cap_is_rejected_before_the_route_runs(self):
        client = TestClient(_make_app(100))
        resp = client.post("/echo", content=b"x" * 200)
        self.assertEqual(resp.status_code, 413)

    def test_chunked_body_with_no_content_length_is_still_capped(self):
        # A generator body makes httpx send Transfer-Encoding: chunked
        # with no Content-Length header at all -- only a running
        # byte-count catches this, not the Content-Length precheck.
        def chunks():
            for _ in range(5):
                yield b"x" * 50  # 250 bytes total, cap is 100

        client = TestClient(_make_app(100))
        resp = client.post("/echo", content=chunks())
        self.assertEqual(resp.status_code, 413)

    # -- integration: the real app, the real admin-only route --------------

    def test_real_app_rejects_oversized_unauthenticated_upload_before_auth(self):
        # No login, no cookie -- and yet this must come back 413, not
        # 401. A 401 here would mean the full multipart body (bigger
        # than MAX_REQUEST_BODY_BYTES) was parsed/spooled BEFORE
        # require_admin ran, which is exactly the pre-auth DoS this
        # middleware closes (confirmed red/green manually: removing
        # this module's app.add_middleware(RequestBodyLimitMiddleware,
        # ...) call turns this into a 400 from FastAPI's own multipart
        # parser -- never a 401 -- proving the body is read before auth
        # runs without it). Sent as a generator (no Content-Length) so
        # only the streaming byte-count guard can catch it, not the
        # cheaper upfront header check.
        oversized = b"0" * (main.MAX_REQUEST_BODY_BYTES + 1024)

        def chunks():
            step = 1024 * 1024
            for i in range(0, len(oversized), step):
                yield oversized[i:i + step]

        client = TestClient(main.app)
        resp = client.post(
            "/v1/admin/catalog-scans/upload-file",
            content=chunks(),
            headers={"content-type": (
                "multipart/form-data; boundary=----doesnotmatter")})
        self.assertEqual(resp.status_code, 413)

    def test_413_still_carries_cors_headers_for_an_allowed_origin(self):
        # RequestBodyLimitMiddleware must be registered BEFORE
        # CORSMiddleware (main.py), not after -- otherwise CORSMiddleware
        # sits INSIDE it and never gets a chance to attach
        # Access-Control-Allow-Origin to this early rejection, and the
        # frontend's axios call would see a response with no `.response`
        # at all (a browser hides a cross-origin response without CORS
        # headers from JS) -- indistinguishable from a network/timeout
        # error, not the clean 413 it actually is. Sent WITH a
        # Content-Length (a real multipart POST always has one) so this
        # exercises the upfront header check specifically, not the
        # streaming byte-count path the test above already covers.
        oversized = b"0" * (main.MAX_REQUEST_BODY_BYTES + 1024)
        client = TestClient(main.app)
        resp = client.post(
            "/v1/admin/catalog-scans/upload-file",
            content=oversized,
            headers={
                "content-type": (
                    "multipart/form-data; boundary=----doesnotmatter"),
                "origin": "http://localhost:5173",
            })
        self.assertEqual(resp.status_code, 413)
        self.assertEqual(
            resp.headers.get("access-control-allow-origin"),
            "http://localhost:5173")


if __name__ == "__main__":
    unittest.main()

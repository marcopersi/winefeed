"""Unit tests for Phase 3d "Admin-Dashboard/Import-Trigger" (docs/data-
api-security-plan.md Stufe 5 follow-on): GET /v1/admin/dashboard and
POST /v1/admin/import/trigger.

Same two-tempfile fixture pattern as test_admin.py/test_admin_logs.py (one
DB for identity, one dummy price DB) -- but the price DB here needs the
full set of tables the dashboard actually counts/reads (wines/lots/
auctions/providers/builds), unlike those other test files' single-column
`wines` stub.
"""
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import httpx
import pyotp
from fastapi import HTTPException
from fastapi.testclient import TestClient

import admin
import auth_db
import db
import main
import visitor_tracker


class TestNextScheduledRun(unittest.TestCase):
    """Pure function, no DB/app needed."""

    def test_mid_month_rolls_to_first_of_next_month(self):
        now = datetime(2026, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            admin._next_scheduled_run_iso(now), "2026-04-01T00:00:00Z")  # pylint: disable=protected-access

    def test_december_rolls_the_year_over(self):
        now = datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            admin._next_scheduled_run_iso(now), "2027-01-01T00:00:00Z")  # pylint: disable=protected-access

    def test_exact_cron_instant_still_rolls_to_the_following_month(self):
        # "now" right at the moment the cron itself would have fired --
        # the NEXT occurrence must still be a month away, not "now" again.
        now = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            admin._next_scheduled_run_iso(now), "2026-07-01T00:00:00Z")  # pylint: disable=protected-access


class TestAdminDashboardAndImportTrigger(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.price_tmp_path = tmp.name
        conn = sqlite3.connect(self.price_tmp_path)
        conn.executescript("""
            CREATE TABLE wines (id INTEGER PRIMARY KEY);
            CREATE TABLE lots (id INTEGER PRIMARY KEY);
            CREATE TABLE auctions (id INTEGER PRIMARY KEY);
            CREATE TABLE providers (id INTEGER PRIMARY KEY);
            CREATE TABLE builds (
                id TEXT PRIMARY KEY, started_at TEXT, completed_at TEXT,
                status TEXT);
            INSERT INTO wines VALUES (1), (2), (3);
            INSERT INTO lots VALUES (1), (2);
            INSERT INTO auctions VALUES (1);
            INSERT INTO providers VALUES (1);
            -- data/build_db.py's real shape: datetime.now().isoformat(),
            -- naive/local, microsecond precision, no "Z" -- deliberately
            -- NOT the "...Z" shape every other timestamp in this file
            -- uses, see schemas.BuildInfo's own docstring for why the
            -- dashboard must treat these two columns as opaque strings.
            INSERT INTO builds VALUES
                ('older', '2026-10-01T03:12:07.512394', '2026-10-01T03:14:51.991022', 'OK'),
                ('newest', '2026-11-01T03:09:44.118873', '2026-11-01T03:12:30.004511', 'OK');
        """)
        conn.commit()
        conn.close()

        self.original_auth_db_path = auth_db.AUTH_DB_PATH
        self.original_db_path = db.DB_PATH
        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        db.DB_PATH = self.price_tmp_path
        self.client = TestClient(main.app)
        # visitor_tracker's VisitorTrackingMiddleware runs on EVERY
        # TestClient(main.app) request across the whole test suite (it's
        # global middleware, not a per-route dependency) -- reset here so
        # leftover state from other test files' requests can't affect
        # this class's own exact-count assertions below.
        visitor_tracker._reset_for_tests()  # pylint: disable=protected-access

    def tearDown(self):
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        db.DB_PATH = self.original_db_path
        os.unlink(self.auth_tmp_path)
        os.unlink(self.price_tmp_path)
        os.environ.pop("INGEST_TRIGGER_TOKEN", None)

    def _register(self, email, password="password123"):
        return self.client.post("/v1/auth/register", json={
            "email": email, "password": password, "tos_accepted": True,
        })

    def _login(self, client, email, password="password123"):
        return client.post("/v1/auth/login", json={"email": email, "password": password})

    def _admin_client(self):
        # First registered account becomes admin (auth_db.create_user).
        self._register("admin@b.com")
        client = TestClient(main.app)
        self._login(client, "admin@b.com")
        return client

    def _enroll_mfa(self, client, password="password123"):
        """Full enroll/start + enroll/verify flow, same as test_mfa.py's
        own helper -- turns totp_enabled on for the account owning
        ``client``'s session."""
        start = client.post("/v1/auth/mfa/enroll/start", json={"current_password": password})
        self.assertEqual(start.status_code, 200)
        secret = start.json()["secret"]
        code = pyotp.TOTP(secret).now()
        verify = client.post("/v1/auth/mfa/enroll/verify", json={"code": code})
        self.assertEqual(verify.status_code, 200)

    # -- GET /dashboard ----------------------------------------------------

    def test_dashboard_without_cookie_is_401(self):
        resp = self.client.get("/v1/admin/dashboard")
        self.assertEqual(resp.status_code, 401)

    def test_dashboard_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.get("/v1/admin/dashboard")
        self.assertEqual(resp.status_code, 403)

    def test_dashboard_returns_counts_from_the_price_db(self):
        client = self._admin_client()
        resp = client.get("/v1/admin/dashboard")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(
            body["counts"], {"wines": 3, "lots": 2, "auctions": 1, "providers": 1})

    def test_dashboard_returns_the_most_recently_started_build(self):
        client = self._admin_client()
        resp = client.get("/v1/admin/dashboard")
        self.assertEqual(resp.json()["last_build"]["id"], "newest")

    def test_dashboard_with_no_builds_returns_null_last_build(self):
        conn = sqlite3.connect(self.price_tmp_path)
        conn.execute("DELETE FROM builds")
        conn.commit()
        conn.close()
        client = self._admin_client()
        resp = client.get("/v1/admin/dashboard")
        self.assertIsNone(resp.json()["last_build"])

    def test_dashboard_has_no_manual_trigger_yet(self):
        client = self._admin_client()
        resp = client.get("/v1/admin/dashboard")
        self.assertIsNone(resp.json()["last_manual_trigger"])

    def test_dashboard_shows_the_last_manual_trigger_after_one(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        with patch("admin.httpx.post", return_value=Mock(raise_for_status=Mock())):
            trigger_resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(trigger_resp.status_code, 202)
        resp = client.get("/v1/admin/dashboard")
        last = resp.json()["last_manual_trigger"]
        self.assertEqual(last["triggered_by_email"], "admin@b.com")
        self.assertEqual(last["triggered_at"], trigger_resp.json()["triggered_at"])
        self.assertEqual(last["outcome"], "dispatched")

    # -- POST /import/trigger -----------------------------------------------

    def test_trigger_without_cookie_is_401(self):
        resp = self.client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 401)

    def test_trigger_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 403)

    def test_trigger_without_mfa_enabled_is_403(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        with patch("admin.httpx.post") as mock_post:
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 403)
        mock_post.assert_not_called()

    def test_trigger_without_configured_token_is_500(self):
        client = self._admin_client()
        self._enroll_mfa(client)
        self.assertNotIn("INGEST_TRIGGER_TOKEN", os.environ)
        with patch("admin.httpx.post") as mock_post:
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 500)
        mock_post.assert_not_called()

    def test_trigger_dispatches_the_workflow_and_returns_202(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        mock_response = Mock(raise_for_status=Mock())
        with patch("admin.httpx.post", return_value=mock_response) as mock_post:
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(resp.json()["triggered_at"])
        mock_post.assert_called_once()
        called_url = mock_post.call_args.args[0]
        self.assertEqual(
            called_url,
            "https://api.github.com/repos/marcopersi/winefeed/actions/workflows/"
            "ingest.yml/dispatches")
        self.assertEqual(mock_post.call_args.kwargs["json"], {"ref": "master"})
        self.assertEqual(
            mock_post.call_args.kwargs["headers"]["Authorization"], "Bearer fake-token")

    def test_second_trigger_within_cooldown_is_429_and_github_is_not_called_again(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        with patch("admin.httpx.post", return_value=Mock(raise_for_status=Mock())):
            first = client.post("/v1/admin/import/trigger")
        self.assertEqual(first.status_code, 202)
        with patch("admin.httpx.post") as mock_post:
            second = client.post("/v1/admin/import/trigger")
        self.assertEqual(second.status_code, 429)
        mock_post.assert_not_called()

    def test_ambiguous_transport_failure_is_502_and_still_consumes_the_cooldown(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        with patch("admin.httpx.post", side_effect=httpx.ConnectError("boom")):
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 502)
        # A connect/timeout failure is AMBIGUOUS -- GitHub may or may not
        # have received the dispatch -- so the cooldown slot reserved
        # before the attempt is deliberately not released (see auth_db.
        # record_import_trigger_if_not_cooling_down's own docstring): an
        # immediate retry must still be 429, not free to hammer GitHub
        # again right away.
        with patch("admin.httpx.post") as mock_post:
            retry = client.post("/v1/admin/import/trigger")
        self.assertEqual(retry.status_code, 429)
        mock_post.assert_not_called()
        last = client.get("/v1/admin/dashboard").json()["last_manual_trigger"]
        self.assertEqual(last["outcome"], "ambiguous")

    def test_github_5xx_is_treated_as_ambiguous_not_definitive(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        request = httpx.Request("POST", admin._DISPATCH_URL)  # pylint: disable=protected-access
        response = httpx.Response(503, request=request)
        flaky = Mock()
        flaky.raise_for_status = Mock(
            side_effect=httpx.HTTPStatusError("503", request=request, response=response))
        with patch("admin.httpx.post", return_value=flaky):
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 502)
        # Unlike a 4xx (test_definitive_github_rejection_releases_the_
        # cooldown below), a 5xx does NOT prove GitHub never queued the
        # dispatch -- the cooldown must still hold, same as a transport
        # failure, not be released as if this were definitive.
        with patch("admin.httpx.post") as mock_post:
            retry = client.post("/v1/admin/import/trigger")
        self.assertEqual(retry.status_code, 429)
        mock_post.assert_not_called()
        last = client.get("/v1/admin/dashboard").json()["last_manual_trigger"]
        self.assertEqual(last["outcome"], "ambiguous")

    def test_definitive_github_rejection_releases_the_cooldown(self):
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        request = httpx.Request("POST", admin._DISPATCH_URL)  # pylint: disable=protected-access
        response = httpx.Response(401, request=request)
        rejected = Mock()
        rejected.raise_for_status = Mock(
            side_effect=httpx.HTTPStatusError("401", request=request, response=response))
        with patch("admin.httpx.post", return_value=rejected):
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 502)
        # GitHub itself answered (definitively: nothing was dispatched,
        # e.g. a bad token) -- unlike the ambiguous transport-failure
        # case above, the cooldown is released so a retry right after
        # fixing the token doesn't have to wait out the full
        # IMPORT_TRIGGER_COOLDOWN_SECONDS for nothing.
        with patch("admin.httpx.post", return_value=Mock(raise_for_status=Mock())) as mock_post:
            retry = client.post("/v1/admin/import/trigger")
        self.assertEqual(retry.status_code, 202)
        mock_post.assert_called_once()

    def test_a_failure_finalizing_trigger_bookkeeping_does_not_mask_the_intended_502(self):
        # Regression test: an earlier version let auth_db.with_conn's own
        # HTTPException(503) (e.g. the auth DB momentarily contended)
        # escape straight out of the except block below, pre-empting the
        # 502 that block was about to raise -- admin._finalize_trigger_
        # best_effort must swallow that and let the 502 through instead.
        os.environ["INGEST_TRIGGER_TOKEN"] = "fake-token"
        client = self._admin_client()
        self._enroll_mfa(client)
        request = httpx.Request("POST", admin._DISPATCH_URL)  # pylint: disable=protected-access
        response = httpx.Response(401, request=request)
        rejected = Mock()
        rejected.raise_for_status = Mock(
            side_effect=httpx.HTTPStatusError("401", request=request, response=response))

        real_with_conn = auth_db.with_conn
        call_count = {"n": 0}

        def flaky_with_conn(fn, busy_timeout_ms=5000):
            # Patching auth_db.with_conn patches it everywhere (auth.py's
            # get_current_user/require_admin dependency resolution calls
            # it too, before trigger_import's own body even starts) --
            # only the THIRD call within this request is the one we want
            # to fail: 1) get_current_user's session lookup, 2) the
            # cooldown reservation, 3) _finalize_trigger_best_effort.
            call_count["n"] += 1
            if call_count["n"] < 3:
                return real_with_conn(fn, busy_timeout_ms)
            raise HTTPException(503, "auth database query failed")  # the finalize call

        with patch("admin.httpx.post", return_value=rejected), \
                patch("admin.auth_db.with_conn", side_effect=flaky_with_conn):
            resp = client.post("/v1/admin/import/trigger")
        self.assertEqual(resp.status_code, 502)

    # -- GET /active-visitors (Backlog Ticket 7, 2026-12-23) ---------------

    def test_active_visitors_without_cookie_is_401(self):
        resp = self.client.get("/v1/admin/active-visitors")
        self.assertEqual(resp.status_code, 401)

    def test_active_visitors_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.get("/v1/admin/active-visitors")
        self.assertEqual(resp.status_code, 403)

    def test_active_visitors_excludes_the_callers_own_ip(self):
        # The admin client's own IP was already recorded by
        # VisitorTrackingMiddleware on EVERY prior request this test
        # made (register/login) -- assert that DIRECTLY first, so this
        # test would fail if the middleware were ever removed from
        # main.py, not just pass vacuously because nothing was ever
        # recorded in the first place.
        client = self._admin_client()
        self.assertGreaterEqual(visitor_tracker.count_active(), 1)
        resp = client.get("/v1/admin/active-visitors")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 0)

    def test_active_visitors_counts_a_genuinely_different_caller(self):
        # A SEPARATE TestClient instance with its own simulated source
        # IP (Starlette's own `client=(host, port)` kwarg) -- not a
        # direct visitor_tracker.record() call -- so this exercises
        # VisitorTrackingMiddleware end to end, not just admin.py's own
        # exclude_ip filtering in isolation.
        other = TestClient(main.app, client=("203.0.113.9", 12345))
        other.get("/v1/stats")
        admin_client = self._admin_client()
        resp = admin_client.get("/v1/admin/active-visitors")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 1)

    def test_active_visitors_reports_the_real_window(self):
        client = self._admin_client()
        resp = client.get("/v1/admin/active-visitors")
        self.assertEqual(
            resp.json()["window_seconds"], int(visitor_tracker.WINDOW_SECONDS))


if __name__ == "__main__":
    unittest.main()

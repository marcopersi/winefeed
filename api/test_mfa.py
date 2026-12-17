"""Unit tests for /v1/auth/mfa/* and the login second-step (Phase 3b
"MFA/TOTP"). Same two-tempfile fixture pattern as test_auth.py/
test_admin.py.
"""
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import unittest.mock

import pyotp
from fastapi.testclient import TestClient

import auth
import auth_db
import db
import main
import totp as totp_lib

# The schema Phase 3a shipped with (PR #205) -- before Phase 3b added the
# totp_*/mfa_backup_codes columns/table. Used to prove migrate_schema()
# upgrades a pre-3b file, not just a freshly created one (whose _SCHEMA
# already includes the new columns in CREATE TABLE).
_PHASE_3A_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user', 'admin')),
    created_at TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    is_deleted INTEGER NOT NULL DEFAULT 0,
    email_hash_at_deletion TEXT,
    tos_version TEXT NOT NULL,
    tos_accepted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    last_seen_at TEXT,
    user_agent TEXT,
    ip TEXT
);
"""


class TestMfaSchemaMigration(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.old_db_path = tmp.name
        conn = sqlite3.connect(self.old_db_path)
        conn.executescript(_PHASE_3A_SCHEMA)
        conn.commit()
        conn.close()
        self.original_auth_db_path = auth_db.AUTH_DB_PATH

    def tearDown(self):
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        os.unlink(self.old_db_path)

    def test_migrate_adds_totp_columns_and_backup_codes_table_to_a_pre_3b_file(self):
        auth_db.AUTH_DB_PATH = self.old_db_path
        auth_db.with_conn(lambda conn: None)  # _conn() runs migrate_schema as a side effect

        conn = sqlite3.connect(self.old_db_path)
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        for col in ("totp_secret", "totp_pending_secret", "totp_enabled",
                    "totp_failed_attempts", "totp_locked_until", "totp_last_used_step"):
            self.assertIn(col, user_cols)
        self.assertIn("mfa_backup_codes", tables)


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see test_main.py's own note
# for the same pattern.
class TestMfa(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.price_tmp_path = tmp.name
        conn = sqlite3.connect(self.price_tmp_path)
        conn.execute("CREATE TABLE wines (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()

        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        db.DB_PATH = self.price_tmp_path
        self.client = TestClient(main.app)

    def tearDown(self):
        os.unlink(self.auth_tmp_path)
        os.unlink(self.price_tmp_path)

    def _register(self, email="admin@b.com", password="password123"):
        return self.client.post("/v1/auth/register", json={
            "email": email, "password": password, "tos_accepted": True,
        })

    def _login(self, client, email="admin@b.com", password="password123"):
        return client.post("/v1/auth/login", json={"email": email, "password": password})

    def _admin_client(self, email="admin@b.com", password="password123"):
        # First registered account becomes admin (auth_db.create_user).
        self._register(email, password)
        client = TestClient(main.app)
        self._login(client, email, password)
        return client

    def _enroll(self, client, password="password123"):
        """Full enroll/start + enroll/verify flow -- returns (secret, backup_codes)."""
        start = client.post("/v1/auth/mfa/enroll/start", json={"current_password": password})
        self.assertEqual(start.status_code, 200)
        secret = start.json()["secret"]
        code = pyotp.TOTP(secret).now()
        verify = client.post("/v1/auth/mfa/enroll/verify", json={"code": code})
        self.assertEqual(verify.status_code, 200)
        return secret, verify.json()["backup_codes"]

    def _fresh_code(self, secret):
        """A TOTP code for ``secret`` guaranteed to be accepted even right
        after another code for the same secret was just used (e.g. by
        _enroll() above) -- anti-replay (auth_db.record_totp_step_if_new)
        correctly rejects reusing the literal step `pyotp.TOTP(secret).now()`
        would return in that case, since real test wall-clock time rarely
        advances a full 30s step between two calls. counter_offset=1 asks
        for the NEXT step instead, which is still within pyotp's own
        valid_window=1 tolerance and is never the step _enroll() itself
        already recorded."""
        return pyotp.TOTP(secret).at(time.time(), counter_offset=1)

    # -- enroll/start ----------------------------------------------------

    def test_enroll_start_requires_correct_current_password(self):
        client = self._admin_client()
        resp = client.post(
            "/v1/auth/mfa/enroll/start", json={"current_password": "wrong-password"})
        self.assertEqual(resp.status_code, 400)

    def test_enroll_start_returns_secret_and_otpauth_uri(self):
        client = self._admin_client()
        resp = client.post(
            "/v1/auth/mfa/enroll/start", json={"current_password": "password123"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["secret"])
        self.assertIn("otpauth://totp/", body["otpauth_uri"])

    def test_reenrollment_while_already_enabled_is_409_and_leaves_active_secret_untouched(self):
        client = self._admin_client()
        secret, _codes = self._enroll(client)

        resp = client.post(
            "/v1/auth/mfa/enroll/start", json={"current_password": "password123"})
        self.assertEqual(resp.status_code, 409)

        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertEqual(user["totp_secret"], secret)

    # -- enroll/verify -----------------------------------------------------

    def test_enroll_verify_rejects_wrong_code(self):
        client = self._admin_client()
        client.post("/v1/auth/mfa/enroll/start", json={"current_password": "password123"})
        # 422, not 401 -- this endpoint sits behind require_admin, which
        # already uses 401/403 for "your session is dead"; a wrong CODE
        # must be a different status so the frontend can tell the two
        # apart (see MfaSettings.jsx).
        resp = client.post("/v1/auth/mfa/enroll/verify", json={"code": "000000"})
        self.assertEqual(resp.status_code, 422)
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertFalse(user["totp_enabled"])

    def test_enroll_verify_success_enables_mfa_and_returns_ten_backup_codes(self):
        client = self._admin_client()
        _secret, codes = self._enroll(client)
        self.assertEqual(len(codes), 10)
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertTrue(user["totp_enabled"])

    def test_enroll_verify_cannot_activate_a_secret_different_from_the_one_verified(self):
        # Regression test for a real TOCTOU (code-review finding): an
        # earlier version captured totp_pending_secret via a plain SELECT
        # BEFORE the atomic verification transaction opened, then later
        # activated whatever totp_pending_secret happened to be LIVE at
        # UPDATE time -- a concurrent enroll/start (e.g. a second open
        # tab, same account) committing a DIFFERENT pending secret in
        # between could make the activated secret diverge from the one
        # actually verified. Fixed by reading the secret fresh INSIDE the
        # same transaction that activates it (attempt_totp_verification's
        # on_success hook) -- SQLite's own write lock serializes any
        # concurrent writer against that read, so this holds regardless
        # of thread scheduling, not just by lucky timing.
        client = self._admin_client()
        start = client.post(
            "/v1/auth/mfa/enroll/start", json={"current_password": "password123"})
        secret = start.json()["secret"]
        code = pyotp.TOTP(secret).now()

        barrier = threading.Barrier(2)
        results = {}

        def verify_thread():
            barrier.wait()
            resp = client.post("/v1/auth/mfa/enroll/verify", json={"code": code})
            results["verify_status"] = resp.status_code

        def restart_thread():
            barrier.wait()
            resp = TestClient(main.app).post(
                "/v1/auth/mfa/enroll/start",
                json={"current_password": "password123"},
                cookies=client.cookies,
            )
            results["restart_status"] = resp.status_code

        t1 = threading.Thread(target=verify_thread)
        t2 = threading.Thread(target=restart_thread)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertIn(results["verify_status"], (200, 422))
        self.assertIn(results["restart_status"], (200, 409))

        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        if user["totp_enabled"]:
            # Enrollment succeeded -- it MUST have activated the exact
            # secret that was actually verified, never a concurrently
            # swapped-in one.
            self.assertEqual(user["totp_secret"], secret)

    def test_enroll_verify_success_revokes_every_other_session(self):
        self._register()
        hijacked_client = TestClient(main.app)
        self._login(hijacked_client, "admin@b.com")  # a session from BEFORE enrollment
        enrolling_client = TestClient(main.app)
        self._login(enrolling_client, "admin@b.com")

        self._enroll(enrolling_client)

        # The pre-existing session must be dead now...
        resp = hijacked_client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 401)
        # ...but the session that DID the enrolling must still work.
        resp = enrolling_client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 200)

    # -- login second step (/v1/auth/mfa/verify) ----------------------------

    def test_login_with_mfa_enabled_returns_pending_token_not_a_session(self):
        client = self._admin_client()
        self._enroll(client)
        resp = self._login(TestClient(main.app), "admin@b.com")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["mfa_required"])
        self.assertTrue(body["pending_token"])
        self.assertNotIn(auth.COOKIE_NAME, resp.cookies)

    def test_login_without_mfa_is_unaffected(self):
        self._register()
        resp = self._login(TestClient(main.app), "admin@b.com")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertNotIn("mfa_required", body)
        self.assertFalse(body["mfa_enabled"])

    def test_mfa_verify_with_correct_code_creates_a_real_session(self):
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]

        fresh_client = TestClient(main.app)
        code = self._fresh_code(secret)
        resp = fresh_client.post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": code})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["mfa_enabled"])
        self.assertIn(auth.COOKIE_NAME, resp.cookies)
        # The new session actually works for a normal authenticated call.
        self.assertEqual(fresh_client.get("/v1/auth/me").status_code, 200)

    def test_mfa_verify_with_wrong_code_creates_no_session(self):
        client = self._admin_client()
        self._enroll(client)
        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]

        resp = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": "000000"})
        self.assertEqual(resp.status_code, 401)
        self.assertNotIn(auth.COOKIE_NAME, resp.cookies)

    def test_mfa_verify_with_non_ascii_code_is_401_not_500(self):
        # hmac.compare_digest raises TypeError (not a plain mismatch)
        # when a str argument has a non-ASCII character -- without
        # comparing as bytes, a code like full-width digits would 500
        # here instead of the ordinary 401 a wrong code gets, and --
        # because the exception fires before attempt_totp_verification's
        # own failed-attempt bookkeeping runs -- never counts toward the
        # shared lockout either.
        client = self._admin_client()
        self._enroll(client)
        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]

        resp = TestClient(main.app).post(
            "/v1/auth/mfa/verify",
            json={"pending_token": pending_token, "code": "１２３４５６"})
        self.assertEqual(resp.status_code, 401)

        # The security property that actually matters: this attempt must
        # have been counted toward the shared lockout, not silently
        # swallowed by an uncaught exception before attempt_totp_
        # verification's own bookkeeping ran.
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertEqual(user["totp_failed_attempts"], 1)

    def test_mfa_verify_rejects_a_pending_token_with_wrong_purpose_claim(self):
        import jwt  # pylint: disable=import-outside-toplevel
        client = self._admin_client()
        self._enroll(client)
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        forged = jwt.encode(
            {"sub": str(user["id"]), "purpose": "something_else", "exp": 9999999999},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)
        resp = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": forged, "code": "000000"})
        self.assertEqual(resp.status_code, 401)

    def test_pending_token_used_as_session_cookie_is_401_not_500(self):
        client = self._admin_client()
        self._enroll(client)
        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]

        probe = TestClient(main.app)
        probe.cookies.set(auth.COOKIE_NAME, pending_token)
        resp = probe.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 401)

    # -- lockout / anti-replay -----------------------------------------------

    def test_lockout_after_five_failed_attempts_is_shared_across_endpoints(self):
        client = self._admin_client()
        self._enroll(client)
        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]

        # 3 wrong attempts via the login second step (public endpoint, 401)...
        for _ in range(3):
            resp = TestClient(main.app).post(
                "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": "000000"})
            self.assertEqual(resp.status_code, 401)
        # ...and 2 more via a DIFFERENT endpoint, same account (require_admin-
        # gated, so a wrong code is 422 here, not 401 -- see mfa.py).
        for _ in range(2):
            resp = client.post(
                "/v1/auth/mfa/backup-codes/regenerate", json={"code": "000000"})
            self.assertEqual(resp.status_code, 422)

        # A 6th attempt with the CORRECT code must still fail -- locked out
        # (429 on the require_admin-gated endpoint -- distinct from 422/"wrong
        # code", so a correct code during a lockout doesn't read as "invalid").
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        correct_code = pyotp.TOTP(user["totp_secret"]).now()
        resp = client.post(
            "/v1/auth/mfa/backup-codes/regenerate", json={"code": correct_code})
        self.assertEqual(resp.status_code, 429)

    def test_lockout_resets_after_it_expires(self):
        client = self._admin_client()
        self._enroll(client)

        for _ in range(5):
            resp = client.post(
                "/v1/auth/mfa/backup-codes/regenerate", json={"code": "000000"})
            self.assertEqual(resp.status_code, 422)
        locked = client.post(
            "/v1/auth/mfa/backup-codes/regenerate", json={"code": "000000"})
        self.assertEqual(locked.status_code, 429)

        # Fast-forward past the lockout window -- a single further wrong
        # guess must count as attempt 1 of a FRESH window, not re-lock
        # immediately on a stale counter left over from the expired lock.
        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        auth_db.with_conn(lambda conn: conn.execute(
            "UPDATE users SET totp_locked_until = ? WHERE id = ?",
            (auth_db._iso(time.time() - 1), user["id"])))  # pylint: disable=protected-access

        resp = client.post(
            "/v1/auth/mfa/backup-codes/regenerate", json={"code": "000000"})
        self.assertEqual(resp.status_code, 422)  # not 429 -- not locked anymore

        correct_code = self._fresh_code(user["totp_secret"])
        resp = client.post(
            "/v1/auth/mfa/backup-codes/regenerate", json={"code": correct_code})
        self.assertEqual(resp.status_code, 200)

    def test_lockout_is_atomic_under_concurrent_attempts(self):
        # Fires THRESHOLD*3 wrong attempts from parallel threads against the
        # same account -- a previous version read the lockout state OUTSIDE
        # the attempt's own transaction, so a burst of parallel requests
        # could all pass the (not-yet-updated) check before any of them
        # recorded a failure, letting far more than TOTP_LOCKOUT_THRESHOLD
        # guesses through. With the fix, each attempt is fully serialized
        # by auth_db.attempt_totp_verification's own BEGIN IMMEDIATE, so the
        # number of attempts that actually ran verification (422, not 429)
        # must be exactly the threshold.
        client = self._admin_client()
        self._enroll(client)
        attempt_count = auth_db.TOTP_LOCKOUT_THRESHOLD * 3
        barrier = threading.Barrier(attempt_count)
        statuses = []
        statuses_lock = threading.Lock()

        def attempt():
            barrier.wait()
            resp = TestClient(main.app).post(
                "/v1/auth/mfa/backup-codes/regenerate",
                json={"code": "000000"},
                cookies=client.cookies,
            )
            with statuses_lock:
                statuses.append(resp.status_code)

        threads = [threading.Thread(target=attempt) for _ in range(attempt_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(statuses.count(422), auth_db.TOTP_LOCKOUT_THRESHOLD)
        self.assertEqual(statuses.count(429), attempt_count - auth_db.TOTP_LOCKOUT_THRESHOLD)

    def test_same_totp_code_cannot_be_replayed(self):
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        code = self._fresh_code(secret)

        first = client.post("/v1/auth/mfa/backup-codes/regenerate", json={"code": code})
        self.assertEqual(first.status_code, 200)
        second = client.post("/v1/auth/mfa/backup-codes/regenerate", json={"code": code})
        self.assertEqual(second.status_code, 422)

    def test_totp_code_cannot_be_replayed_at_the_adjacent_step_it_was_matched_at(self):
        # Regression test for a real bug: _verify_live_totp used to record
        # the CURRENT step (int(time.time() // 30)) regardless of which
        # step's code actually matched. pyotp's valid_window=1 accepts the
        # PREVIOUS step's code too -- if a previous-step code is accepted
        # but "now"'s step is recorded instead of the one that matched, the
        # same code can be replayed once more at the next step boundary.
        #
        # Server-side "now" is mocked throughout so this is fully
        # deterministic and independent of real wall-clock time (and of
        # whatever step _enroll() itself just consumed above).
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        totp = pyotp.TOTP(secret)
        base_step = int(time.time() // 30) + 10  # safely after _enroll()'s own step
        base_time = base_step * 30 + 1
        # A code generated for the step BEFORE base_step, used right at the
        # edge of base_time -- still accepted via valid_window=1.
        prev_code = totp.at(base_time, counter_offset=-1)

        with unittest.mock.patch("time.time", return_value=base_time):
            first = client.post(
                "/v1/auth/mfa/backup-codes/regenerate", json={"code": prev_code})
        self.assertEqual(first.status_code, 200)

        # Advance to the NEXT step and replay the SAME code -- pyotp's own
        # valid_window would still accept it there too (it's now the
        # "previous step" relative to the new "now"), but the anti-replay
        # check must reject it: the step it actually matched
        # (base_step - 1) was already recorded by the call above.
        later_time = base_time + 30
        with unittest.mock.patch("time.time", return_value=later_time):
            second = client.post(
                "/v1/auth/mfa/backup-codes/regenerate", json={"code": prev_code})
        self.assertEqual(second.status_code, 422)

    # -- backup codes --------------------------------------------------------

    def test_backup_code_works_exactly_once(self):
        client = self._admin_client()
        _secret, codes = self._enroll(client)
        backup_code = codes[0]

        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]
        first = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": backup_code})
        self.assertEqual(first.status_code, 200)

        login_resp2 = self._login(TestClient(main.app), "admin@b.com")
        pending_token2 = login_resp2.json()["pending_token"]
        second = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token2, "code": backup_code})
        self.assertEqual(second.status_code, 401)

    def test_backup_code_is_accepted_lowercase_and_with_stray_whitespace(self):
        # Backup codes are generated uppercase; a user pasting/retyping one
        # may lowercase it or pick up stray whitespace -- the server must
        # normalize before hashing, not require an exact byte match.
        client = self._admin_client()
        _secret, codes = self._enroll(client)
        messy_code = f" {codes[0].lower()} "

        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]
        resp = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": messy_code})
        self.assertEqual(resp.status_code, 200)

    def test_totp_code_is_accepted_with_a_mid_string_space(self):
        # Some authenticator apps/users group a 6-digit code as "123 456".
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        code = self._fresh_code(secret)
        spaced_code = f"{code[:3]} {code[3:]}"

        resp = client.post(
            "/v1/auth/mfa/backup-codes/regenerate", json={"code": spaced_code})
        self.assertEqual(resp.status_code, 200)

    # -- disable / regenerate guard checks -----------------------------------

    def test_disable_requires_both_password_and_code(self):
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        code = pyotp.TOTP(secret).now()

        wrong_password = client.post(
            "/v1/auth/mfa/disable", json={"current_password": "nope", "code": code})
        self.assertEqual(wrong_password.status_code, 400)

        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertTrue(user["totp_enabled"])

    def test_disable_success_clears_totp_state_and_backup_codes(self):
        client = self._admin_client()
        secret, _codes = self._enroll(client)
        code = self._fresh_code(secret)
        resp = client.post(
            "/v1/auth/mfa/disable", json={"current_password": "password123", "code": code})
        self.assertEqual(resp.status_code, 204)

        user = auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, "admin@b.com"))
        self.assertFalse(user["totp_enabled"])
        self.assertIsNone(user["totp_secret"])

    def test_disable_when_not_enabled_is_409(self):
        client = self._admin_client()
        resp = client.post(
            "/v1/auth/mfa/disable", json={"current_password": "password123", "code": "000000"})
        self.assertEqual(resp.status_code, 409)

    def test_regenerate_backup_codes_invalidates_old_codes(self):
        client = self._admin_client()
        secret, old_codes = self._enroll(client)
        code = self._fresh_code(secret)
        resp = client.post("/v1/auth/mfa/backup-codes/regenerate", json={"code": code})
        self.assertEqual(resp.status_code, 200)
        new_codes = resp.json()["backup_codes"]
        self.assertNotEqual(set(old_codes), set(new_codes))

        login_resp = self._login(TestClient(main.app), "admin@b.com")
        pending_token = login_resp.json()["pending_token"]
        old_code_attempt = TestClient(main.app).post(
            "/v1/auth/mfa/verify", json={"pending_token": pending_token, "code": old_codes[1]})
        self.assertEqual(old_code_attempt.status_code, 401)

    def test_totp_lib_generate_backup_codes_returns_distinct_hashes(self):
        codes, hashes = totp_lib.generate_backup_codes()
        self.assertEqual(len(set(codes)), 10)
        self.assertEqual(len(set(hashes)), 10)

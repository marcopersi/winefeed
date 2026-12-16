"""Unit tests for /v1/auth/* (Phase 2 "Auth-Fundament", in-memory fixture).

Uses its own tempfile SQLite for AUTH_DB_PATH, separate from test_main.py's
price-DB fixture -- the whole point of the split (auth_db.py) is that the
two never share a connection/file.
"""
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest

import jwt
from fastapi.testclient import TestClient

import auth
import auth_db
import db
import main


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see test_main.py's own note
# for the same pattern.
class TestAuth(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.price_tmp_path = tmp.name
        # The price DB only needs to be openable; /v1/auth/* never touches it,
        # but main.app's router wiring expects db.DB_PATH to resolve to
        # *some* readable sqlite file.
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

    def _register(self, email="a@b.com", password="password123", tos_accepted=True):
        return self.client.post("/v1/auth/register", json={
            "email": email, "password": password, "tos_accepted": tos_accepted,
        })

    def test_tos_is_public_and_matches_register_version(self):
        resp = self.client.get("/v1/auth/tos")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["version"], auth.TOS_VERSION)
        # The file's own "Version X" marker is the hand-sync point with
        # auth.TOS_VERSION -- checking it directly (not just a text
        # snippet from the clause) makes that hand-sync verifiable
        # instead of just asserted in a comment.
        match = re.search(r"Version (\d+\.\d+)", body["content"])
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), auth.TOS_VERSION)

    def test_tos_excludes_the_internal_review_appendix(self):
        # The appendix is a completeness-checklist/open-legal-points
        # section for the pending 6.1.4 review, not part of what a user
        # is agreeing to -- must not be served (api/auth.py's get_tos()).
        resp = self.client.get("/v1/auth/tos")
        self.assertNotIn("Anhang", resp.json()["content"])

    def test_tos_file_missing_is_503_not_500(self):
        # A deployment that ships api/ without docs/ alongside it (or a
        # later rename of this file) must surface as a clean 503, not an
        # uncaught FileNotFoundError 500 (retroactive PR #201 review
        # finding) -- mirrors auth_db.with_conn's own convention.
        # pylint: disable=protected-access
        original_path = auth._TOS_PATH
        auth._TOS_PATH = "/no-such-directory-xyz/no-such-file.md"
        try:
            resp = self.client.get("/v1/auth/tos")
        finally:
            auth._TOS_PATH = original_path
        self.assertEqual(resp.status_code, 503)

    def test_register_creates_account(self):
        resp = self._register()
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["email"], "a@b.com")
        self.assertEqual(body["role"], "admin")

    def test_first_user_is_admin_second_is_user(self):
        self._register(email="first@b.com")
        resp = self._register(email="second@b.com")
        self.assertEqual(resp.json()["role"], "user")

    def test_duplicate_email_rejected(self):
        self._register()
        resp = self._register()
        self.assertEqual(resp.status_code, 409)

    def test_register_requires_tos_acceptance(self):
        resp = self._register(tos_accepted=False)
        self.assertEqual(resp.status_code, 422)

    def test_register_rejects_invalid_email(self):
        resp = self._register(email="not-an-email")
        self.assertEqual(resp.status_code, 422)

    def test_register_rejects_short_password(self):
        resp = self._register(password="short")
        self.assertEqual(resp.status_code, 422)

    def test_register_rejects_password_over_72_bytes(self):
        # bcrypt hard-rejects (ValueError) anything over 72 bytes -- must
        # be caught by validation (422), not reach passlib as an
        # unhandled 500.
        resp = self._register(password="x" * 73)
        self.assertEqual(resp.status_code, 422)

    def test_register_accepts_password_at_72_bytes(self):
        resp = self._register(password="x" * 72)
        self.assertEqual(resp.status_code, 201)

    def test_register_rejects_password_with_nul_byte(self):
        # passlib raises PasswordValueError (bcrypt rejects NUL bytes) --
        # must be caught by validation (422), not reach passlib as an
        # unhandled 500.
        resp = self._register(password="passw\x00ord123")
        self.assertEqual(resp.status_code, 422)

    def test_login_wrong_password_rejected(self):
        self._register()
        resp = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "wrong-password"})
        self.assertEqual(resp.status_code, 401)

    def test_login_unknown_email_rejected(self):
        resp = self.client.post(
            "/v1/auth/login", json={"email": "nope@b.com", "password": "password123"})
        self.assertEqual(resp.status_code, 401)

    def test_login_with_over_72_byte_password_is_401_not_500(self):
        # LoginRequest has no max-length validator (an attacker doesn't
        # owe us a plausible password) -- the over-length case must be
        # caught at the bcrypt-verify call (api/auth.py's
        # _verify_password), not reach passlib as an uncaught 500.
        self._register()
        resp = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "x" * 73})
        self.assertEqual(resp.status_code, 401)

    def test_login_with_nul_byte_password_is_401_not_500(self):
        # LoginRequest.password has no NUL-byte validator either -- same
        # reasoning as the 72-byte case above.
        self._register()
        resp = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "pass\x00word"})
        self.assertEqual(resp.status_code, 401)

    def test_login_sets_cookie_and_me_reflects_it(self):
        self._register()
        login = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self.assertEqual(login.status_code, 200)
        self.assertIn("wf_session", login.cookies)

        me = self.client.get("/v1/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["email"], "a@b.com")

    def test_me_uses_the_sessions_own_user_not_the_tokens_sub_claim(self):
        # Identity must come from the session row (auth_db.sessions.
        # user_id), never from the JWT's `sub` claim -- a token whose
        # `sub` doesn't match its own session's real owner (forged, or
        # just stale/inconsistent) must still resolve to the session's
        # actual user, not whoever `sub` claims.
        self._register(email="admin@b.com")  # becomes admin (first user)
        self._register(email="second@b.com")  # becomes a plain user

        login = self.client.post(
            "/v1/auth/login", json={"email": "second@b.com", "password": "password123"})
        real_jti = jwt.decode(
            login.cookies["wf_session"], auth.JWT_SECRET, algorithms=[auth.JWT_ALGORITHM],
        )["jti"]

        forged_token = jwt.encode(
            {"sub": "1", "jti": real_jti, "role": "admin", "exp": int(time.time()) + 3600},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)

        # A FRESH client, not self.client -- self.client's own cookie jar
        # already holds second@b.com's real (unforged) cookie from the
        # login above, and passing per-request cookies= to an existing
        # client can merge with the jar instead of overriding it
        # (Starlette's own deprecation warning calls this ambiguous),
        # which would make this test pass even without the fix.
        forging_client = TestClient(main.app)
        forging_client.cookies.set("wf_session", forged_token)
        resp = forging_client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["email"], "second@b.com")
        self.assertEqual(resp.json()["role"], "user")

    def test_me_without_cookie_is_401(self):
        resp = self.client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 401)

    def test_me_with_token_missing_jti_is_401_not_500(self):
        # `jti` isn't in PyJWT's default required-claims set, so a
        # validly-signed token that simply omits it must still be
        # rejected cleanly -- not reach payload["jti"] as an uncaught
        # KeyError (retroactive PR #201 review finding).
        token = jwt.encode(
            {"sub": "1", "role": "user", "exp": int(time.time()) + 3600},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)
        forging_client = TestClient(main.app)
        forging_client.cookies.set("wf_session", token)
        resp = forging_client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 401)

    def test_logout_with_token_missing_jti_does_not_crash(self):
        token = jwt.encode(
            {"sub": "1", "role": "user", "exp": int(time.time()) + 3600},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)
        forging_client = TestClient(main.app)
        forging_client.cookies.set("wf_session", token)
        resp = forging_client.post("/v1/auth/logout")
        self.assertEqual(resp.status_code, 204)

    def test_logout_invalidates_session(self):
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self.assertEqual(self.client.post("/v1/auth/logout").status_code, 204)
        self.assertEqual(self.client.get("/v1/auth/me").status_code, 401)

    def test_locked_account_cannot_login(self):
        self._register()

        def lock(conn):
            conn.execute("UPDATE users SET is_locked = 1 WHERE email = 'a@b.com'")
        auth_db.with_conn(lock)

        resp = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self.assertEqual(resp.status_code, 403)

    def test_update_password_requires_current_password(self):
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        resp = self.client.patch("/v1/auth/me", json={
            "current_password": "wrong", "new_password": "newpassword456",
        })
        # 400, not 401/403 -- distinguishes "authenticated, account not
        # locked, but wrong current password" from get_current_user's own
        # 401 (missing/expired session) and 403 (account locked), which
        # the frontend must tell apart.
        self.assertEqual(resp.status_code, 400)

    def test_update_password_with_over_72_byte_current_password_is_400_not_500(self):
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        resp = self.client.patch("/v1/auth/me", json={
            "current_password": "x" * 73, "new_password": "newpassword456",
        })
        self.assertEqual(resp.status_code, 400)

    def test_update_password_with_nul_byte_current_password_is_400_not_500(self):
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        resp = self.client.patch("/v1/auth/me", json={
            "current_password": "pass\x00word", "new_password": "newpassword456",
        })
        self.assertEqual(resp.status_code, 400)

    def test_update_password_then_old_password_stops_working(self):
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        ok = self.client.patch("/v1/auth/me", json={
            "current_password": "password123", "new_password": "newpassword456",
        })
        self.assertEqual(ok.status_code, 200)

        old = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self.assertEqual(old.status_code, 401)

        new = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "newpassword456"})
        self.assertEqual(new.status_code, 200)

    def test_update_password_revokes_other_sessions_but_not_this_one(self):
        self._register()
        # Two independent cookie jars against the same app == "two
        # devices" logged in as the same user.
        device_a = TestClient(main.app)
        device_b = TestClient(main.app)
        device_a.post("/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        device_b.post("/v1/auth/login", json={"email": "a@b.com", "password": "password123"})

        resp = device_a.patch("/v1/auth/me", json={
            "current_password": "password123", "new_password": "newpassword456",
        })
        self.assertEqual(resp.status_code, 200)

        # Device A's own session (used to change the password) stays alive.
        self.assertEqual(device_a.get("/v1/auth/me").status_code, 200)
        # Device B's session -- a stolen-cookie stand-in -- is kicked out.
        self.assertEqual(device_b.get("/v1/auth/me").status_code, 401)

    def test_update_password_rolls_back_if_session_revoke_fails(self):
        # change_password_and_revoke_others wraps both writes in one
        # BEGIN IMMEDIATE/COMMIT (retroactive PR #201 review finding: as
        # two separate autocommit statements, a failure in the second
        # one -- revoking other sessions -- could leave the new password
        # committed while a stolen cookie elsewhere stays live, the
        # opposite of the intended security property). Simulate that
        # second statement failing and confirm the FIRST one (the
        # password change) was rolled back too, not left half-applied.
        self._register()
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})

        original = auth_db.revoke_other_sessions

        def failing_revoke(conn, user_id, keep_session_id):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.revoke_other_sessions = failing_revoke
        try:
            resp = self.client.patch("/v1/auth/me", json={
                "current_password": "password123", "new_password": "newpassword456",
            })
        finally:
            auth_db.revoke_other_sessions = original
        self.assertEqual(resp.status_code, 503)

        # The password change must NOT have taken effect -- a fresh login
        # with the OLD password still works, the new one does not.
        still_old = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self.assertEqual(still_old.status_code, 200)
        not_new = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "newpassword456"})
        self.assertEqual(not_new.status_code, 401)

    def test_create_user_is_race_safe_for_duplicate_email(self):
        # Two threads registering the SAME email concurrently must not
        # both succeed, and must not raise an unhandled IntegrityError.
        results = []

        def register():
            results.append(auth_db.create_user("race@b.com", "hash", "0.2"))

        threads = [threading.Thread(target=register) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successes = [r for r in results if r is not None]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(results) - len(successes), 1)

    def test_create_user_is_race_safe_for_first_admin_bootstrap(self):
        # Two threads registering DIFFERENT emails concurrently on a fresh
        # DB must not both become admin.
        results = []

        def register(email):
            results.append(auth_db.create_user(email, "hash", "0.2"))

        threads = [
            threading.Thread(target=register, args=(f"first{i}@b.com",))
            for i in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        admins = [r for r in results if r is not None and r["role"] == "admin"]
        self.assertEqual(len(admins), 1)

    def test_unreachable_auth_db_returns_503_not_raw_500(self):
        auth_db.AUTH_DB_PATH = "/no-such-directory-xyz/no.sqlite"
        resp = self._register()
        self.assertEqual(resp.status_code, 503)


if __name__ == "__main__":
    unittest.main()

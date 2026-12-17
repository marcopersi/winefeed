"""Unit tests for /v1/admin/* and its supporting auth_db.py pieces (Phase
3a "Admin-Fundament": require_admin, user list/lock/unlock/soft-delete,
schema migration, online-status).

Same two-tempfile fixture pattern as test_auth.py (one DB for identity, one
dummy price DB so main.app's router wiring has something readable to open).
"""
import os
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

# The exact schema Phase 2 shipped with (PR #201/#202), before Phase 3a
# added sessions.last_seen_at / users.is_deleted / users.email_hash_at_deletion
# -- used to prove migrate_schema() actually upgrades a pre-existing file,
# not just a freshly created one (which never needs it, since auth_db._SCHEMA
# already includes the new columns in CREATE TABLE).
_OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user', 'admin')),
    created_at TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 0,
    tos_version TEXT NOT NULL,
    tos_accepted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    user_agent TEXT,
    ip TEXT
);
"""


class TestSchemaMigration(unittest.TestCase):
    """Deliberately separate from TestAdmin below: these tests need to
    start from the OLD schema file, not the already-migrated fixture
    TestAdmin.setUp creates."""

    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.old_db_path = tmp.name
        conn = sqlite3.connect(self.old_db_path)
        conn.executescript(_OLD_SCHEMA)
        conn.commit()
        conn.close()
        self.original_auth_db_path = auth_db.AUTH_DB_PATH

    def tearDown(self):
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        os.unlink(self.old_db_path)

    # Two dedicated methods, not one parameterized by table name -- PRAGMA
    # doesn't accept a bound parameter for a table name, and an f-string
    # there would trip CI's security-sast Semgrep scan as dynamic SQL
    # construction (even though ``table`` here could only ever be one of
    # this file's own two hardcoded literals, never anything attacker-
    # controlled).
    def _session_columns(self):
        conn = sqlite3.connect(self.old_db_path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        conn.close()
        return cols

    def _user_columns(self):
        conn = sqlite3.connect(self.old_db_path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        conn.close()
        return cols

    def test_migrates_old_schema_file_in_place(self):
        self.assertNotIn("last_seen_at", self._session_columns())
        self.assertNotIn("is_deleted", self._user_columns())

        auth_db.AUTH_DB_PATH = self.old_db_path
        auth_db.with_conn(lambda conn: None)  # _conn() runs migrate_schema

        self.assertIn("last_seen_at", self._session_columns())
        self.assertIn("is_deleted", self._user_columns())
        self.assertIn("email_hash_at_deletion", self._user_columns())

    def test_migration_is_race_safe_for_two_concurrent_first_connections(self):
        auth_db.AUTH_DB_PATH = self.old_db_path
        errors = []

        def open_conn():
            try:
                auth_db.with_conn(lambda conn: None)
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)

        threads = [threading.Thread(target=open_conn) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertIn("last_seen_at", self._session_columns())
        self.assertIn("is_deleted", self._user_columns())

    def test_creates_session_index_on_an_old_schema_file_too(self):
        # CREATE INDEX IF NOT EXISTS (unlike the ALTER TABLEs above) is
        # part of _SCHEMA itself, re-run via executescript on EVERY
        # connection -- it needs no migrate_schema involvement to apply
        # to an already-existing table, old schema or not.
        def index_names():
            conn = sqlite3.connect(self.old_db_path)
            names = {r[1] for r in conn.execute("PRAGMA index_list(sessions)")}
            conn.close()
            return names

        self.assertNotIn("idx_sessions_user_id", index_names())
        auth_db.AUTH_DB_PATH = self.old_db_path
        auth_db.with_conn(lambda conn: None)
        self.assertIn("idx_sessions_user_id", index_names())


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see test_main.py's own note
# for the same pattern.
class TestAdmin(unittest.TestCase):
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

    def _user_id(self, email):
        return auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, email))["id"]

    # -- require_admin -------------------------------------------------

    def test_list_users_without_cookie_is_401(self):
        resp = self.client.get("/v1/admin/users")
        self.assertEqual(resp.status_code, 401)

    def test_list_users_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.get("/v1/admin/users")
        self.assertEqual(resp.status_code, 403)

    def test_update_lock_without_cookie_is_401(self):
        resp = self.client.patch("/v1/admin/users/1", json={"is_locked": True})
        self.assertEqual(resp.status_code, 401)

    def test_update_lock_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.patch(
            f"/v1/admin/users/{self._user_id('admin@b.com')}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 403)

    def test_delete_user_without_cookie_is_401(self):
        resp = self.client.delete("/v1/admin/users/1")
        self.assertEqual(resp.status_code, 401)

    def test_delete_user_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        resp = plain_client.delete(f"/v1/admin/users/{self._user_id('admin@b.com')}")
        self.assertEqual(resp.status_code, 403)

    def test_forged_admin_role_claim_on_a_real_user_session_still_gets_403(self):
        # Regression test per the Phase 3a plan: role must come from the
        # DB row (get_current_user), never from the JWT's own `role`
        # claim -- a forged token claiming role="admin" on a real,
        # non-admin session must still be rejected.
        self._register("admin@b.com")
        self._register("plain@b.com")
        login = self.client.post(
            "/v1/auth/login", json={"email": "plain@b.com", "password": "password123"})
        real_jti = jwt.decode(
            login.cookies["wf_session"], auth.JWT_SECRET, algorithms=[auth.JWT_ALGORITHM],
        )["jti"]
        forged_token = jwt.encode(
            {"sub": str(self._user_id("plain@b.com")), "jti": real_jti, "role": "admin",
             "exp": int(time.time()) + 3600},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)

        forging_client = TestClient(main.app)
        forging_client.cookies.set("wf_session", forged_token)
        resp = forging_client.get("/v1/admin/users")
        self.assertEqual(resp.status_code, 403)

    # -- GET /v1/admin/users --------------------------------------------

    def test_list_users_includes_both_accounts(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        resp = admin_client.get("/v1/admin/users")
        self.assertEqual(resp.status_code, 200)
        emails = {u["email"] for u in resp.json()}
        self.assertEqual(emails, {"admin@b.com", "plain@b.com"})

    def test_list_users_shows_has_active_session_for_logged_in_user(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")

        resp = admin_client.get("/v1/admin/users")
        by_email = {u["email"]: u for u in resp.json()}
        self.assertTrue(by_email["plain@b.com"]["has_active_session"])

    def test_list_users_shows_no_active_session_before_login(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        resp = admin_client.get("/v1/admin/users")
        by_email = {u["email"]: u for u in resp.json()}
        self.assertFalse(by_email["plain@b.com"]["has_active_session"])
        self.assertIsNone(by_email["plain@b.com"]["last_seen_at"])

    def test_is_online_true_within_five_minute_window(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        # get_current_user's own best-effort touch_last_seen already ran
        # on that login's /v1/auth/me-equivalent paths, but login() itself
        # doesn't call get_current_user -- set it explicitly instead of
        # depending on an incidental side effect.
        self._set_last_seen("plain@b.com", seconds_ago=30)

        resp = admin_client.get("/v1/admin/users")
        by_email = {u["email"]: u for u in resp.json()}
        self.assertTrue(by_email["plain@b.com"]["is_online"])

    def test_is_online_false_outside_five_minute_window_but_still_logged_in(self):
        # has_active_session ("eingeloggt") and is_online ("online") are
        # deliberately separate: a session can be active (not expired/
        # revoked, up to 7 days) while its last_seen_at is stale.
        admin_client = self._admin_client()
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        self._set_last_seen("plain@b.com", seconds_ago=10 * 60)

        resp = admin_client.get("/v1/admin/users")
        by_email = {u["email"]: u for u in resp.json()}
        self.assertTrue(by_email["plain@b.com"]["has_active_session"])
        self.assertFalse(by_email["plain@b.com"]["is_online"])

    def _set_last_seen(self, email, seconds_ago):
        def run(conn):
            user = auth_db.get_user_by_email(conn, email)
            ts = auth_db._iso(time.time() - seconds_ago)  # pylint: disable=protected-access
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE user_id = ?",
                (ts, user["id"]))
        auth_db.with_conn(run)

    # -- touch_last_seen throttle ----------------------------------------

    def test_touch_last_seen_throttled_within_60_seconds(self):
        self._register("a@b.com")
        login = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        jti = jwt.decode(
            login.cookies["wf_session"], auth.JWT_SECRET, algorithms=[auth.JWT_ALGORITHM],
        )["jti"]
        stale = auth_db._iso(time.time() - 30)  # pylint: disable=protected-access

        def set_and_touch(conn):
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (stale, jti))
            auth_db.touch_last_seen(conn, jti)
            return conn.execute(
                "SELECT last_seen_at FROM sessions WHERE id = ?", (jti,)).fetchone()["last_seen_at"]

        result = auth_db.with_conn(set_and_touch)
        # Still within the 60s throttle window -- must NOT have been
        # bumped to "now".
        self.assertEqual(result, stale)

    def test_touch_last_seen_updates_after_60_seconds(self):
        self._register("a@b.com")
        login = self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        jti = jwt.decode(
            login.cookies["wf_session"], auth.JWT_SECRET, algorithms=[auth.JWT_ALGORITHM],
        )["jti"]
        old = auth_db._iso(time.time() - 61)  # pylint: disable=protected-access

        def set_old_and_touch(conn):
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (old, jti))
            auth_db.touch_last_seen(conn, jti)
            return conn.execute(
                "SELECT last_seen_at FROM sessions WHERE id = ?", (jti,)).fetchone()["last_seen_at"]

        updated = auth_db.with_conn(set_old_and_touch)
        # Past the throttle window -- must have been bumped forward.
        self.assertNotEqual(updated, old)

    def test_touch_last_seen_is_actually_wired_into_get_current_user(self):
        # The tests above exercise auth_db.touch_last_seen directly --
        # this one proves api/auth.py's get_current_user actually calls
        # it when the session's own last_seen_at is stale. Without this
        # wiring, a logged-in user's last_seen_at would never advance
        # past login, and is_online would go stale after 5 minutes even
        # on an actively-used session.
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self._set_last_seen("a@b.com", seconds_ago=10 * 60)  # outside the 5-min window

        resp = self.client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 200)

        row = auth_db.with_conn(
            lambda conn: auth_db.list_users(conn, user_id=self._user_id("a@b.com")))
        self.assertTrue(row["is_online"])

    def test_touch_last_seen_is_skipped_when_last_seen_is_already_fresh(self):
        # get_current_user checks is_last_seen_stale() on the already-
        # fetched session row BEFORE calling touch_last_seen at all, so
        # the common (fresh) case skips that UPDATE entirely -- it would
        # otherwise take SQLite's write lock just to match zero rows, on
        # every single authenticated request.
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        # create_session sets last_seen_at = created_at -- already fresh.

        original = auth_db.touch_last_seen
        calls = []

        def spy(conn, session_id):
            calls.append(session_id)
            return original(conn, session_id)

        auth_db.touch_last_seen = spy
        try:
            resp = self.client.get("/v1/auth/me")
        finally:
            auth_db.touch_last_seen = original
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(calls, [])

    def test_touch_last_seen_failure_does_not_break_the_request(self):
        # get_current_user's own try/except around touch_last_seen must
        # swallow a DB failure there, not turn a best-effort bump into a
        # broken /auth/me (or every other authenticated endpoint). Must
        # make last_seen_at stale first -- is_last_seen_stale() would
        # otherwise skip the touch_last_seen call entirely, same as
        # test_touch_last_seen_is_skipped_when_last_seen_is_already_fresh
        # above, and failing_touch below would never even run.
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        self._set_last_seen("a@b.com", seconds_ago=10 * 60)

        original = auth_db.touch_last_seen

        def failing_touch(conn, session_id):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.touch_last_seen = failing_touch
        try:
            resp = self.client.get("/v1/auth/me")
        finally:
            auth_db.touch_last_seen = original
        self.assertEqual(resp.status_code, 200)

    # -- PATCH /v1/admin/users/{id} (lock/unlock) -------------------------

    def test_lock_rolls_back_if_session_revoke_fails(self):
        # set_locked wraps the is_locked UPDATE and the session-revoke in
        # one BEGIN IMMEDIATE/COMMIT (same reasoning as update_me's own
        # change_password_and_revoke_others) -- simulate the revoke
        # failing and confirm the FIRST write was rolled back too, not
        # left half-applied (a user "locked" in the DB but whose old
        # session is still live would be worse than not locking at all).
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")

        original = auth_db.revoke_all_sessions

        def failing_revoke(conn, uid):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.revoke_all_sessions = failing_revoke
        try:
            resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        finally:
            auth_db.revoke_all_sessions = original
        self.assertEqual(resp.status_code, 503)

        row = auth_db.with_conn(lambda conn: auth_db.get_user_by_id(conn, user_id))
        self.assertFalse(row["is_locked"])
        # The old session must still work -- not half-locked-out.
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 200)

    def test_lock_user_revokes_their_sessions(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 200)

        resp = admin_client.patch(
            f"/v1/admin/users/{self._user_id('plain@b.com')}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["is_locked"])

        # 401, not 403: set_locked revokes the session in the same
        # transaction, so get_current_user's active-session lookup fails
        # first for THIS session -- its own is_locked check further down
        # never gets reached via this specific path. That check isn't
        # dead code, though: a login() racing the exact commit instant
        # (passes the is_locked check, then creates its new session just
        # after this revoke already ran) can still produce an active
        # session for a locked user -- the same race documented on
        # update_me's change_password_and_revoke_others comment -- and
        # that session DOES hit the is_locked check below.
        # test_locked_user_with_a_live_session_still_gets_403_not_a_stale_401
        # below exercises that check directly instead of relying on the race.
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 401)

    def test_unlock_user(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})

        resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": False})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["is_locked"])

        # Unlocked -- a fresh login must work again.
        login = self.client.post(
            "/v1/auth/login", json={"email": "plain@b.com", "password": "password123"})
        self.assertEqual(login.status_code, 200)

    def test_lock_unknown_user_is_404(self):
        admin_client = self._admin_client()
        resp = admin_client.patch("/v1/admin/users/99999", json={"is_locked": True})
        self.assertEqual(resp.status_code, 404)

    def test_cannot_lock_admin_account(self):
        admin_client = self._admin_client()
        resp = admin_client.patch(
            f"/v1/admin/users/{self._user_id('admin@b.com')}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 409)

    def test_cannot_unlock_admin_account(self):
        # The categorical role=="admin" guard applies regardless of
        # direction -- not just to a (meaningless, since an admin is
        # never locked in the first place) lock attempt.
        admin_client = self._admin_client()
        resp = admin_client.patch(
            f"/v1/admin/users/{self._user_id('admin@b.com')}", json={"is_locked": False})
        self.assertEqual(resp.status_code, 409)

    def test_cannot_lock_already_deleted_account(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.delete(f"/v1/admin/users/{user_id}")

        resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 409)

    def test_cannot_unlock_already_deleted_account(self):
        # The dangerous direction: an UNLOCK attempt on a deleted row
        # must not half-reactivate it. Only the lock direction is
        # covered above (and in the live smoke test) -- this is the one
        # that would actually matter if the 409 guard ever regressed.
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.delete(f"/v1/admin/users/{user_id}")

        resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": False})
        self.assertEqual(resp.status_code, 409)

        row = auth_db.with_conn(lambda conn: auth_db.get_user_by_id(conn, user_id))
        self.assertTrue(row["is_locked"])
        self.assertTrue(row["is_deleted"])

    def test_locked_user_with_a_live_session_still_gets_403_not_a_stale_401(self):
        # auth_db.set_locked revokes sessions in the same transaction as
        # locking, so in normal operation a locked user's session is
        # already gone (401 -- see test_lock_user_revokes_their_sessions
        # above). But a login() racing the exact commit instant (passes
        # the is_locked check, then creates its session just after the
        # revoke already ran -- the same race documented on update_me's
        # own change_password_and_revoke_others comment) can still leave
        # a live, non-revoked session for a locked user. Simulate that
        # end state directly instead of trying to actually win the race,
        # and confirm get_current_user's is_locked check -- not just its
        # active-session lookup -- handles it on both a plain endpoint
        # and the admin router (the exact case require_admin's own "no
        # separate is_deleted check needed" reasoning depends on).
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})

        def insert_live_session(conn):
            return auth_db.create_session(
                conn, user_id, auth.SESSION_TTL_SECONDS, "test", "127.0.0.1")
        session_id, _ = auth_db.with_conn(insert_live_session)
        token = jwt.encode(
            {"sub": str(user_id), "jti": session_id, "role": "user",
             "exp": int(time.time()) + 3600},
            auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)

        client = TestClient(main.app)
        client.cookies.set("wf_session", token)
        me_resp = client.get("/v1/auth/me")
        self.assertEqual(me_resp.status_code, 403)
        self.assertEqual(me_resp.json()["detail"], "account is locked")

        # This user is also not an admin, which would give 403 on its
        # own ("admin privileges required") regardless of is_locked --
        # the detail text distinguishes the two causes and proves the
        # is_locked check in get_current_user (a dependency of
        # require_admin, so it runs BEFORE require_admin's own role
        # check) is what actually fired here.
        admin_route_resp = client.get("/v1/admin/users")
        self.assertEqual(admin_route_resp.status_code, 403)
        self.assertEqual(admin_route_resp.json()["detail"], "account is locked")

    # -- DELETE /v1/admin/users/{id} (soft delete) ------------------------

    def test_delete_rolls_back_if_session_revoke_fails(self):
        # Same atomicity reasoning as test_lock_rolls_back_if_session_
        # revoke_fails above, for soft_delete_user's own BEGIN IMMEDIATE.
        # A half-applied delete (email overwritten, is_deleted set, but
        # the old session still live) would be worse than not deleting
        # at all -- and would also mean the original email was already
        # freed for re-registration while the old account could still
        # authenticate.
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")

        original = auth_db.revoke_all_sessions

        def failing_revoke(conn, uid):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.revoke_all_sessions = failing_revoke
        try:
            resp = admin_client.delete(f"/v1/admin/users/{user_id}")
        finally:
            auth_db.revoke_all_sessions = original
        self.assertEqual(resp.status_code, 503)

        row = auth_db.with_conn(lambda conn: auth_db.get_user_by_id(conn, user_id))
        self.assertFalse(row["is_deleted"])
        self.assertEqual(row["email"], "plain@b.com")
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 200)

    def test_delete_user_soft_deletes_and_frees_the_email(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")

        resp = admin_client.delete(f"/v1/admin/users/{user_id}")
        self.assertEqual(resp.status_code, 204)

        row = auth_db.with_conn(lambda conn: auth_db.get_user_by_id(conn, user_id))
        self.assertTrue(row["is_deleted"])
        self.assertTrue(row["is_locked"])
        self.assertEqual(row["email"], f"deleted-user-{user_id}@invalid")
        self.assertIsNotNone(row["email_hash_at_deletion"])

        # The original email is immediately available for a fresh
        # registration -- soft-delete is "let a user leave", not an
        # anti-abuse tool (api/auth_db.py's soft_delete_user docstring).
        re_register = self._register("plain@b.com")
        self.assertEqual(re_register.status_code, 201)

    def test_delete_user_revokes_their_sessions(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        plain_client = TestClient(main.app)
        self._login(plain_client, "plain@b.com")
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 200)

        admin_client.delete(f"/v1/admin/users/{self._user_id('plain@b.com')}")
        # 401, not 403 -- same reasoning as test_lock_user_revokes_their_
        # sessions: soft_delete_user revokes the session in the same
        # transaction, so get_current_user's active-session lookup fails
        # first.
        self.assertEqual(plain_client.get("/v1/auth/me").status_code, 401)

    def test_delete_unknown_user_is_404(self):
        admin_client = self._admin_client()
        resp = admin_client.delete("/v1/admin/users/99999")
        self.assertEqual(resp.status_code, 404)

    def test_user_id_outside_sqlite_integer_range_is_422_not_500(self):
        # SQLite's INTEGER column is a signed 64-bit int -- without the
        # Path(ge=..., le=...) bound in admin.py, a value outside that
        # range raises OverflowError when bound as a query parameter,
        # which isn't a sqlite3.Error subclass, so with_conn's except
        # clause doesn't catch it and the request would 500.
        admin_client = self._admin_client()
        too_big = 2**64
        resp = admin_client.patch(
            f"/v1/admin/users/{too_big}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 422)
        resp = admin_client.delete(f"/v1/admin/users/{too_big}")
        self.assertEqual(resp.status_code, 422)

    def test_cannot_delete_admin_account(self):
        admin_client = self._admin_client()
        resp = admin_client.delete(f"/v1/admin/users/{self._user_id('admin@b.com')}")
        self.assertEqual(resp.status_code, 409)

    def test_cannot_delete_already_deleted_account(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.delete(f"/v1/admin/users/{user_id}")

        resp = admin_client.delete(f"/v1/admin/users/{user_id}")
        self.assertEqual(resp.status_code, 409)

    def test_placeholder_deleted_user_email_is_never_registrable(self):
        # f"deleted-user-{id}@invalid" has no dot after "@invalid" --
        # must fail schemas._EMAIL_RE, so it could never have been
        # pre-claimed via a normal /register call either.
        resp = self._register("deleted-user-1@invalid")
        self.assertEqual(resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()

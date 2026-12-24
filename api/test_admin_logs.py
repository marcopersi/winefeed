"""Unit tests for Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-
Log" (docs/data-api-security-plan.md Stufe 5, Phase-3c-Scope): the three
new auth_db tables (search_log, session_activity, admin_action_log), their
pruning, and the admin endpoints that expose them.

Same two-tempfile fixture pattern as test_admin.py/test_mfa.py (one DB for
identity, one dummy price DB so main.app's router wiring has something
readable to open for /v1/search).
"""
import os
import sqlite3
import tempfile
import threading
import time
import unittest

from fastapi.testclient import TestClient

import auth
import auth_db
import db
import main
import tarpit


class TestMaskIp(unittest.TestCase):
    """Pure function, no DB/app needed."""

    def test_masks_last_octet_of_ipv4(self):
        self.assertEqual(auth_db.mask_ip("203.0.113.42"), "203.0.113.0")

    def test_masks_tail_of_ipv6(self):
        self.assertEqual(
            auth_db.mask_ip("2001:0db8:85a3:0000:0000:8a2e:0370:7334"),
            "2001:0db8:85a3::")

    def test_masks_shortened_ipv6(self):
        self.assertEqual(auth_db.mask_ip("2001:db8::1"), "2001:db8::")

    def test_ipv4_mapped_ipv6_masks_as_ipv4_not_as_a_degenerate_double_colon(self):
        # A naive split(":") on "::ffff:203.0.113.42" gives an empty
        # first group (the "::" elision) -- the generic IPv6 loop
        # would break immediately and collapse EVERY such address to
        # the same "::" bucket. Two different embedded IPv4 addresses
        # must mask to two different results, not the same one.
        self.assertEqual(auth_db.mask_ip("::ffff:203.0.113.42"), "203.0.113.0")
        self.assertEqual(auth_db.mask_ip("::ffff:198.51.100.7"), "198.51.100.0")
        self.assertNotEqual(
            auth_db.mask_ip("::ffff:203.0.113.42"),
            auth_db.mask_ip("::ffff:198.51.100.7"))

    def test_ipv4_mapped_ipv6_masking_is_case_insensitive(self):
        self.assertEqual(auth_db.mask_ip("::FFFF:203.0.113.42"), "203.0.113.0")

    def test_none_stays_none(self):
        self.assertIsNone(auth_db.mask_ip(None))

    def test_empty_string_stays_as_is(self):
        self.assertIsNone(auth_db.mask_ip(""))


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see test_main.py's own note
# for the same pattern.
class TestAdminLogs(unittest.TestCase):
    def setUp(self):
        # See api/test_main.py's TestSearch.setUp for why this is needed:
        # tarpit.py's counter is process-global and keyed by TestClient's
        # fixed pseudo-host, so it would otherwise carry over between tests.
        tarpit._reset_for_tests()  # pylint: disable=protected-access
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.price_tmp_path = tmp.name
        conn = sqlite3.connect(self.price_tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                canonical_name_ci TEXT, producer TEXT, producer_ci TEXT,
                region TEXT);
            CREATE TABLE lots (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER);
            INSERT INTO wines VALUES (1, 'sk-1', 'Château Montrose',
                'château montrose', 'Château Montrose', 'château montrose',
                'Saint-Estèphe');
        """)
        conn.commit()
        conn.close()

        self.original_auth_db_path = auth_db.AUTH_DB_PATH
        self.original_db_path = db.DB_PATH
        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        db.DB_PATH = self.price_tmp_path
        # A real-looking client address (not Starlette's default
        # "testclient" pseudo-host, which isn't an IPv4/IPv6 shape
        # mask_ip would recognize) -- needed so the masked-IP test below
        # actually exercises the masking, not just mask_ip's fallback.
        self.client = TestClient(main.app, client=("203.0.113.42", 50000))

    def tearDown(self):
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        db.DB_PATH = self.original_db_path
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

    def _plain_client(self):
        # Registers the (first, hence admin) account too, so the
        # account logged into the returned client is a genuine non-
        # admin, not accidentally the one admin this test's fresh DB
        # would otherwise have none of.
        self._admin_client()
        self._register("plain403@b.com")
        client = TestClient(main.app)
        self._login(client, "plain403@b.com")
        return client

    def _user_id(self, email):
        return auth_db.with_conn(
            lambda conn: auth_db.get_user_by_email(conn, email))["id"]

    # -- /v1/search -> search_log -----------------------------------------

    def test_search_writes_a_masked_search_log_entry(self):
        resp = self.client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 200)

        rows, total = auth_db.with_conn(lambda conn: auth_db.list_search_log(conn, 10, 0))
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["query"], "Montrose")
        self.assertEqual(rows[0]["result_count"], 1)
        # Unauthenticated endpoint -- always NULL today, see routes.py's
        # own docstring note.
        self.assertIsNone(rows[0]["user_id"])
        # self.client is configured (see setUp) to report a real-looking
        # client IP -- confirms record_search actually ran it through
        # mask_ip (last octet zeroed) rather than storing the raw value.
        self.assertEqual(rows[0]["ip_masked"], "203.0.113.0")

    def test_search_truncates_an_overlong_query_before_logging(self):
        # routes.py's own Query(max_length=200) already rejects an
        # over-200-char q at the API boundary (test right below this
        # one) -- that means a real /v1/search call can never exercise
        # auth_db.record_search's OWN truncation with a string longer
        # than 200 chars. Call it directly to prove that bound is real,
        # not dead code shadowed by the API-level one.
        auth_db.with_conn(
            lambda conn: auth_db.record_search(conn, None, "a" * 500, 0, "203.0.113.42"))
        rows, _ = auth_db.with_conn(lambda conn: auth_db.list_search_log(conn, 10, 0))
        self.assertEqual(len(rows[0]["query"]), 200)

    def test_search_rejects_a_query_over_200_chars_with_422(self):
        resp = self.client.get("/v1/search", params={"q": "a" * 201})
        self.assertEqual(resp.status_code, 422)

    def test_search_still_succeeds_when_search_log_write_fails(self):
        original = auth_db.record_search

        def failing_record(conn, user_id, query, result_count, ip):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.record_search = failing_record
        try:
            resp = self.client.get("/v1/search", params={"q": "Montrose"})
        finally:
            auth_db.record_search = original
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["results"]), 1)

    def test_search_does_not_stall_while_the_auth_db_is_write_locked(self):
        # auth_db._conn's default busy_timeout is 5000ms -- fine for an
        # authenticated admin action that can afford to wait out a
        # brief contended transaction, but routes.py's search() is a
        # PUBLIC, unauthenticated path: without its own short
        # busy_timeout_ms, a single contended admin lock/delete/login
        # would make search itself block for seconds, not just risk a
        # swallowed error. Holds a real write lock on the SAME auth DB
        # file for longer than record_search's short timeout and
        # asserts /v1/search still returns quickly.
        lock_released = threading.Event()
        lock_acquired = threading.Event()

        def hold_write_lock():
            conn = auth_db._conn()  # pylint: disable=protected-access
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count, searched_at)"
                " VALUES (NULL, 'holder', 0, ?)", (auth_db._now(),))  # pylint: disable=protected-access
            lock_acquired.set()
            lock_released.wait(timeout=5)
            conn.execute("COMMIT")
            conn.close()

        holder = threading.Thread(target=hold_write_lock)
        holder.start()
        try:
            self.assertTrue(lock_acquired.wait(timeout=2))
            started = time.monotonic()
            resp = self.client.get("/v1/search", params={"q": "Montrose"})
            elapsed = time.monotonic() - started
        finally:
            lock_released.set()
            holder.join()

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["results"]), 1)
        # Well under the 5s default (and the 2s the holder thread could
        # have kept the lock for) -- proves the short busy_timeout_ms
        # actually took effect instead of silently falling back to the
        # module default.
        self.assertLess(elapsed, 1.0)

    # -- GET /v1/admin/search-log -------------------------------------------

    def test_search_log_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/search-log")
        self.assertEqual(resp.status_code, 401)

    def test_search_log_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/search-log")
        self.assertEqual(resp.status_code, 403)

    def test_search_log_endpoint_paginates_newest_first(self):
        admin_client = self._admin_client()
        for q in ("first", "second", "third"):
            self.client.get("/v1/search", params={"q": q})

        resp = admin_client.get("/v1/admin/search-log", params={"limit": 2, "offset": 0})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 3)
        self.assertEqual([r["query"] for r in body["results"]], ["third", "second"])

        resp2 = admin_client.get("/v1/admin/search-log", params={"limit": 2, "offset": 2})
        self.assertEqual([r["query"] for r in resp2.json()["results"]], ["first"])

    # -- GET /v1/admin/tarpit-log (Stufe 3.5/Backlog-Ticket 4) --------------

    def test_tarpit_log_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/tarpit-log")
        self.assertEqual(resp.status_code, 401)

    def test_tarpit_log_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/tarpit-log")
        self.assertEqual(resp.status_code, 403)

    def test_tarpit_log_endpoint_paginates_newest_first(self):
        for endpoint, delay in (
                ("/v1/search", 0.5), ("/v1/wines/1/prices", 1.0),
                ("/v1/wines/1/prices", 1.5)):
            auth_db.with_conn(
                lambda conn, e=endpoint, d=delay: auth_db.record_tarpit_hit(
                    conn, "203.0.113.42", e, d))

        admin_client = self._admin_client()
        resp = admin_client.get("/v1/admin/tarpit-log", params={"limit": 2, "offset": 0})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 3)
        self.assertEqual([r["delay_seconds"] for r in body["results"]], [1.5, 1.0])
        self.assertEqual(body["results"][0]["ip_masked"], "203.0.113.0")

        resp2 = admin_client.get("/v1/admin/tarpit-log", params={"limit": 2, "offset": 2})
        self.assertEqual([r["delay_seconds"] for r in resp2.json()["results"]], [0.5])

    # -- GET /v1/admin/honeypot-log (Backlog Ticket 2 "Honeypots") ----------

    def test_honeypot_log_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/honeypot-log")
        self.assertEqual(resp.status_code, 401)

    def test_honeypot_log_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/honeypot-log")
        self.assertEqual(resp.status_code, 403)

    def test_honeypot_log_endpoint_paginates_newest_first(self):
        for path in ("/v1/wines/export", "/v1/wines/export", "/v1/wines/export"):
            auth_db.with_conn(
                lambda conn, p=path: auth_db.record_honeypot_hit(
                    conn, "203.0.113.42", p))

        admin_client = self._admin_client()
        resp = admin_client.get("/v1/admin/honeypot-log", params={"limit": 2, "offset": 0})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 3)
        self.assertEqual(len(body["results"]), 2)
        self.assertEqual(body["results"][0]["path"], "/v1/wines/export")
        self.assertEqual(body["results"][0]["ip_masked"], "203.0.113.0")

        resp2 = admin_client.get("/v1/admin/honeypot-log", params={"limit": 2, "offset": 2})
        self.assertEqual(len(resp2.json()["results"]), 1)

    # -- auth_db.activity_by_subnet (Backlog Ticket 4) ----------------------

    def test_activity_by_subnet_excludes_a_row_just_outside_the_window(self):
        now = time.time()
        just_outside = now - 24 * 3600 - 1

        def seed(conn):
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count,"
                " searched_at, ip_masked) VALUES (NULL, 'q', 1, ?, '203.0.113.0')",
                (auth_db._iso(just_outside),))  # pylint: disable=protected-access

        auth_db.with_conn(seed)
        entries = auth_db.with_conn(
            lambda conn: auth_db.activity_by_subnet(conn, hours=24, now=now))
        self.assertEqual(entries, [])

    def test_activity_by_subnet_a_subnet_in_only_one_table_gets_zeros_for_the_other(self):
        now = time.time()

        def seed(conn):
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count,"
                " searched_at, ip_masked) VALUES (NULL, 'q', 1, ?, '203.0.113.0')",
                (auth_db._iso(now),))  # pylint: disable=protected-access
            conn.execute(
                "INSERT INTO tarpit_hits (ip_masked, endpoint, delay_seconds, hit_at)"
                " VALUES ('198.51.100.0', '/v1/search', 2.0, ?)",
                (auth_db._iso(now),))  # pylint: disable=protected-access

        auth_db.with_conn(seed)
        entries = auth_db.with_conn(
            lambda conn: auth_db.activity_by_subnet(conn, hours=24, now=now))
        by_subnet = {e["subnet"]: e for e in entries}
        self.assertEqual(by_subnet["203.0.113.0"]["search_count"], 1)
        self.assertEqual(by_subnet["203.0.113.0"]["tarpit_hit_count"], 0)
        self.assertEqual(by_subnet["198.51.100.0"]["tarpit_hit_count"], 1)
        self.assertEqual(by_subnet["198.51.100.0"]["search_count"], 0)

    def test_activity_by_subnet_last_seen_is_the_later_of_the_two_tables(self):
        now = time.time()
        earlier = auth_db._iso(now - 3600)  # pylint: disable=protected-access
        later = auth_db._iso(now - 60)  # pylint: disable=protected-access

        def seed(conn):
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count,"
                " searched_at, ip_masked) VALUES (NULL, 'q', 1, ?, '203.0.113.0')",
                (earlier,))
            conn.execute(
                "INSERT INTO tarpit_hits (ip_masked, endpoint, delay_seconds, hit_at)"
                " VALUES ('203.0.113.0', '/v1/search', 2.0, ?)", (later,))

        auth_db.with_conn(seed)
        entries = auth_db.with_conn(
            lambda conn: auth_db.activity_by_subnet(conn, hours=24, now=now))
        self.assertEqual(entries[0]["last_seen"], later)

    def test_activity_by_subnet_sorts_by_tarpit_hits_then_search_count(self):
        # activity_by_subnet itself takes no top_n -- that truncation
        # happens only in admin.py's endpoint (see the endpoint-level
        # test below). This test covers only the sort order its own
        # docstring promises.
        now = time.time()

        def seed(conn):
            for i, hits in enumerate((1, 5, 3)):
                for _ in range(hits):
                    conn.execute(
                        "INSERT INTO tarpit_hits (ip_masked, endpoint,"
                        " delay_seconds, hit_at) VALUES (?, '/v1/search', 1.0, ?)",
                        (f"203.{i}.0.0", auth_db._iso(now)))  # pylint: disable=protected-access

        auth_db.with_conn(seed)
        entries = auth_db.with_conn(
            lambda conn: auth_db.activity_by_subnet(conn, hours=24, now=now))
        self.assertEqual(
            [e["subnet"] for e in entries], ["203.1.0.0", "203.2.0.0", "203.0.0.0"])

    # -- GET /v1/admin/activity-by-subnet (Backlog Ticket 4) -----------------

    def test_activity_by_subnet_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/activity-by-subnet")
        self.assertEqual(resp.status_code, 401)

    def test_activity_by_subnet_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/activity-by-subnet")
        self.assertEqual(resp.status_code, 403)

    def test_activity_by_subnet_endpoint_reports_window_and_total(self):
        self.client.get("/v1/search", params={"q": "Montrose"})
        admin_client = self._admin_client()

        resp = admin_client.get(
            "/v1/admin/activity-by-subnet", params={"hours": 48, "top_n": 10})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["window_hours"], 48)
        self.assertEqual(body["total_subnets"], 1)
        self.assertEqual(body["entries"][0]["subnet"], "203.0.113.0")
        self.assertEqual(body["entries"][0]["search_count"], 1)

    def test_activity_by_subnet_endpoint_applies_top_n(self):
        # Unlike the pure-logic sort test above, this actually exercises
        # admin.py's own entries[:top_n] slice -- total_subnets must
        # still report the real, untruncated count.
        for i in range(5):
            auth_db.with_conn(lambda conn, e=f"203.{i}.0.0": auth_db.record_tarpit_hit(
                conn, e, "/v1/search", 1.0))

        admin_client = self._admin_client()
        resp = admin_client.get(
            "/v1/admin/activity-by-subnet", params={"top_n": 2})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total_subnets"], 5)
        self.assertEqual(len(body["entries"]), 2)

    def test_activity_by_subnet_endpoint_empty_state(self):
        admin_client = self._admin_client()
        resp = admin_client.get("/v1/admin/activity-by-subnet")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total_subnets"], 0)
        self.assertEqual(body["entries"], [])

    # -- session_activity / GET /v1/admin/users/{id}/sessions --------------

    def test_sessions_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/users/1/sessions")
        self.assertEqual(resp.status_code, 401)

    def test_sessions_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/users/1/sessions")
        self.assertEqual(resp.status_code, 403)

    def test_sessions_endpoint_404s_for_unknown_user(self):
        admin_client = self._admin_client()
        resp = admin_client.get("/v1/admin/users/999999/sessions")
        self.assertEqual(resp.status_code, 404)

    def test_touch_last_seen_also_records_one_session_activity_row(self):
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        user_id = self._user_id("a@b.com")
        self._set_last_seen(user_id, seconds_ago=10 * 60)  # force stale, outside throttle

        resp = self.client.get("/v1/auth/me")
        self.assertEqual(resp.status_code, 200)

        rows = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT * FROM session_activity WHERE user_id = ?", (user_id,)).fetchall())
        self.assertEqual(len(rows), 1)

    def test_touch_last_seen_does_not_record_activity_within_the_throttle(self):
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        user_id = self._user_id("a@b.com")
        # last_seen_at is fresh (set at login) -- every /v1/auth/me call
        # below must be a no-op on BOTH touch_last_seen and this table.
        for _ in range(3):
            self.client.get("/v1/auth/me")

        rows = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT * FROM session_activity WHERE user_id = ?", (user_id,)).fetchall())
        self.assertEqual(len(rows), 0)

    def test_concurrent_requests_on_a_stale_session_insert_only_one_activity_row(self):
        # The Python-level is_last_seen_stale() check in api/auth.py's
        # get_current_user reads the session row BEFORE any writer has
        # touched it -- several concurrent requests on the same stale
        # session all pass that check before any of them writes, so an
        # unconditional INSERT would let every one of them append its
        # own row. record_session_activity's own WHERE NOT EXISTS guard
        # is what actually prevents that (touch_last_seen's UPDATE has
        # the same kind of guard via its WHERE clause).
        self._register("a@b.com")
        self.client.post(
            "/v1/auth/login", json={"email": "a@b.com", "password": "password123"})
        user_id = self._user_id("a@b.com")
        self._set_last_seen(user_id, seconds_ago=10 * 60)

        session_cookie = self.client.cookies.get(auth.COOKIE_NAME)
        attempt_count = 8
        clients = []
        for _ in range(attempt_count):
            c = TestClient(main.app)
            c.cookies.set(auth.COOKIE_NAME, session_cookie)
            clients.append(c)

        barrier = threading.Barrier(attempt_count)

        def hit(c):
            barrier.wait()
            c.get("/v1/auth/me")

        threads = [threading.Thread(target=hit, args=(c,)) for c in clients]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        rows = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT * FROM session_activity WHERE user_id = ?", (user_id,)).fetchall())
        self.assertEqual(len(rows), 1)

    def test_sessions_endpoint_shows_multiple_logins_and_sorted_activity(self):
        admin_client = self._admin_client()
        self._register("a@b.com")
        user_id = self._user_id("a@b.com")

        client1 = TestClient(main.app)
        self._login(client1, "a@b.com")
        session1_id = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT id FROM sessions WHERE user_id = ?"
            " ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()["id"])
        # Insert out-of-order on purpose -- the endpoint must still
        # return them chronologically (oldest first), not insertion
        # order, proving list_user_sessions' own ORDER BY seen_at
        # actually runs rather than happening to pass with a single
        # row (the previous version of this test never had more than
        # one activity row per session, so a missing ORDER BY would
        # have gone unnoticed).
        now = auth_db._now()  # pylint: disable=protected-access
        middle = auth_db._iso(time.time() - 600)  # pylint: disable=protected-access
        earliest = auth_db._iso(time.time() - 1200)  # pylint: disable=protected-access

        def seed_activity(conn):
            for seen_at in (now, earliest, middle):
                conn.execute(
                    "INSERT INTO session_activity (session_id, user_id, seen_at)"
                    " VALUES (?, ?, ?)", (session1_id, user_id, seen_at))
        auth_db.with_conn(seed_activity)

        client2 = TestClient(main.app)
        self._login(client2, "a@b.com")  # a second, independent session

        resp = admin_client.get(f"/v1/admin/users/{user_id}/sessions")
        self.assertEqual(resp.status_code, 200)
        sessions = resp.json()["sessions"]
        self.assertEqual(len(sessions), 2)
        # Newest first.
        self.assertGreaterEqual(sessions[0]["created_at"], sessions[1]["created_at"])
        activity_by_session = {s["id"]: s["activity"] for s in sessions}
        self.assertEqual(activity_by_session[session1_id], [earliest, middle, now])
        other_session_id = next(sid for sid in activity_by_session if sid != session1_id)
        self.assertEqual(activity_by_session[other_session_id], [])

    def test_sessions_endpoint_caps_activity_at_the_most_recent_entries(self):
        admin_client = self._admin_client()
        self._register("a@b.com")
        user_id = self._user_id("a@b.com")
        client1 = TestClient(main.app)
        self._login(client1, "a@b.com")
        session_id = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT id FROM sessions WHERE user_id = ?"
            " ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()["id"])

        over_cap = auth_db.MAX_ACTIVITY_PER_SESSION + 5

        def seed_many(conn):
            for i in range(over_cap):
                seen_at = auth_db._iso(  # pylint: disable=protected-access
                    time.time() - (over_cap - i) * 60)
                conn.execute(
                    "INSERT INTO session_activity (session_id, user_id, seen_at)"
                    " VALUES (?, ?, ?)", (session_id, user_id, seen_at))
        auth_db.with_conn(seed_many)

        resp = admin_client.get(f"/v1/admin/users/{user_id}/sessions")
        activity = next(
            s["activity"] for s in resp.json()["sessions"] if s["id"] == session_id)
        self.assertEqual(len(activity), auth_db.MAX_ACTIVITY_PER_SESSION)
        # The cap keeps the MOST RECENT entries, not the oldest.
        self.assertEqual(activity, sorted(activity))
        self.assertEqual(activity[-1], auth_db._iso(time.time() - 60))  # pylint: disable=protected-access

    def _set_last_seen(self, user_id, seconds_ago):
        def run(conn):
            ts = auth_db._iso(time.time() - seconds_ago)  # pylint: disable=protected-access
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE user_id = ?",
                (ts, user_id))
        auth_db.with_conn(run)

    # -- admin_action_log / GET /v1/admin/audit-log -------------------------

    def test_audit_log_endpoint_requires_admin(self):
        resp = self.client.get("/v1/admin/audit-log")
        self.assertEqual(resp.status_code, 401)

    def test_audit_log_endpoint_rejects_a_logged_in_non_admin(self):
        plain_client = self._plain_client()
        resp = plain_client.get("/v1/admin/audit-log")
        self.assertEqual(resp.status_code, 403)

    def test_lock_writes_an_admin_action_log_entry(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")

        resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        self.assertEqual(resp.status_code, 200)

        rows, total = auth_db.with_conn(lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["action"], "lock")
        self.assertEqual(rows[0]["target_user_id"], user_id)
        self.assertEqual(rows[0]["target_email"], "plain@b.com")
        self.assertEqual(rows[0]["actor_user_id"], self._user_id("admin@b.com"))
        self.assertEqual(rows[0]["actor_email"], "admin@b.com")

    def test_unlock_and_delete_write_distinct_actions(self):
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": False})

        self._register("other@b.com")
        other_id = self._user_id("other@b.com")
        admin_client.delete(f"/v1/admin/users/{other_id}")

        rows, total = auth_db.with_conn(lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 3)
        actions = [r["action"] for r in rows]
        # Newest first.
        self.assertEqual(actions, ["delete", "unlock", "lock"])

    def test_deleting_a_user_does_not_retroactively_rewrite_their_earlier_audit_rows(self):
        # record_admin_action snapshots target_email at write time
        # instead of a live JOIN against users -- a live JOIN would
        # make EVERY past row against this user (not just the delete
        # itself) show the anonymized placeholder the moment they are
        # later deleted, since the JOIN re-resolves on every read.
        admin_client = self._admin_client()
        self._register("victim@b.com")
        user_id = self._user_id("victim@b.com")
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": False})
        admin_client.delete(f"/v1/admin/users/{user_id}")

        rows, total = auth_db.with_conn(lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 3)
        target_emails = {r["action"]: r["target_email"] for r in rows}
        # All three rows, INCLUDING the delete action's own row, must
        # show the real original address -- never the
        # "deleted-user-{id}@invalid" placeholder the delete itself
        # just wrote into users.email.
        self.assertEqual(
            target_emails, {"lock": "victim@b.com", "unlock": "victim@b.com",
                             "delete": "victim@b.com"})

    def test_lock_rollback_also_rolls_back_the_admin_action_log_entry(self):
        # Same failure-injection pattern as test_admin.py's
        # test_lock_rolls_back_if_session_revoke_fails -- the
        # admin_action_log INSERT runs in the SAME transaction, so it
        # must roll back too, not be left behind as a log entry for an
        # action that never actually completed.
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")

        original = auth_db.revoke_all_sessions

        def failing_revoke(conn, uid):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.revoke_all_sessions = failing_revoke
        try:
            resp = admin_client.patch(f"/v1/admin/users/{user_id}", json={"is_locked": True})
        finally:
            auth_db.revoke_all_sessions = original
        self.assertEqual(resp.status_code, 503)

        _, total = auth_db.with_conn(lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 0)

    def test_delete_rollback_also_rolls_back_the_admin_action_log_entry(self):
        # Mirrors the lock-rollback test above, but for soft_delete_user
        # -- a separate code path with its own BEGIN IMMEDIATE/COMMIT,
        # so the lock test passing is no guarantee this one does too.
        admin_client = self._admin_client()
        self._register("plain@b.com")
        user_id = self._user_id("plain@b.com")

        original = auth_db.revoke_all_sessions

        def failing_revoke(conn, uid):
            raise sqlite3.OperationalError("simulated failure")

        auth_db.revoke_all_sessions = failing_revoke
        try:
            resp = admin_client.delete(f"/v1/admin/users/{user_id}")
        finally:
            auth_db.revoke_all_sessions = original
        self.assertEqual(resp.status_code, 503)

        _, total = auth_db.with_conn(lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 0)

    def test_audit_log_endpoint_paginates_newest_first(self):
        admin_client = self._admin_client()
        emails = ["p1@b.com", "p2@b.com", "p3@b.com"]
        for email in emails:
            self._register(email)
            admin_client.patch(
                f"/v1/admin/users/{self._user_id(email)}", json={"is_locked": True})

        resp = admin_client.get("/v1/admin/audit-log", params={"limit": 2, "offset": 0})
        body = resp.json()
        self.assertEqual(body["total"], 3)
        self.assertEqual(len(body["results"]), 2)
        self.assertEqual(body["results"][0]["target_user_id"], self._user_id("p3@b.com"))
        self.assertEqual(body["results"][0]["target_email"], "p3@b.com")
        self.assertEqual(body["results"][0]["actor_email"], "admin@b.com")

    # -- prune_old_logs -------------------------------------------------

    def test_prune_deletes_old_rows_and_keeps_new_ones(self):
        def seed(conn):
            old = auth_db._iso(  # pylint: disable=protected-access
                time.time() - (auth_db.LOG_RETENTION_DAYS + 1) * 24 * 3600)
            fresh = auth_db._now()  # pylint: disable=protected-access
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count, searched_at)"
                " VALUES (NULL, 'old', 0, ?)", (old,))
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count, searched_at)"
                " VALUES (NULL, 'fresh', 0, ?)", (fresh,))
        auth_db.with_conn(seed)

        auth_db.with_conn(auth_db.prune_old_logs)

        rows, _ = auth_db.with_conn(lambda conn: auth_db.list_search_log(conn, 10, 0))
        self.assertEqual([r["query"] for r in rows], ["fresh"])

    def test_prune_also_covers_session_activity_and_admin_action_log(self):
        # session_activity/admin_action_log both have real FK
        # references (sessions(id)/users(id)) -- an admin and a session
        # have to exist for real before either INSERT below is valid.
        self._admin_client()
        self._register("plain@b.com")
        admin_id = self._user_id("admin@b.com")
        plain_id = self._user_id("plain@b.com")
        session_id = auth_db.with_conn(lambda conn: conn.execute(
            "SELECT id FROM sessions WHERE user_id = ?"
            " ORDER BY created_at DESC LIMIT 1", (admin_id,)).fetchone()["id"])

        old = auth_db._iso(  # pylint: disable=protected-access
            time.time() - (auth_db.LOG_RETENTION_DAYS + 1) * 24 * 3600)
        fresh = auth_db._now()  # pylint: disable=protected-access

        def seed(conn):
            conn.execute(
                "INSERT INTO session_activity (session_id, user_id, seen_at)"
                " VALUES (?, ?, ?)", (session_id, admin_id, old))
            conn.execute(
                "INSERT INTO session_activity (session_id, user_id, seen_at)"
                " VALUES (?, ?, ?)", (session_id, admin_id, fresh))
            conn.execute(
                "INSERT INTO admin_action_log (actor_user_id, action,"
                " target_user_id, occurred_at, ip) VALUES (?, 'lock', ?, ?, NULL)",
                (admin_id, plain_id, old))
            conn.execute(
                "INSERT INTO admin_action_log (actor_user_id, action,"
                " target_user_id, occurred_at, ip) VALUES (?, 'lock', ?, ?, NULL)",
                (admin_id, plain_id, fresh))
            # tarpit_hits (Backlog Ticket 4, 2026-12-23): missed by
            # prune_old_logs since Stufe 3.5 first introduced the
            # table -- found while building activity_by_subnet below,
            # which would otherwise scan an ever-growing table forever.
            conn.execute(
                "INSERT INTO tarpit_hits (ip_masked, endpoint, delay_seconds, hit_at)"
                " VALUES ('203.0.113.0', '/v1/search', 1.0, ?)", (old,))
            conn.execute(
                "INSERT INTO tarpit_hits (ip_masked, endpoint, delay_seconds, hit_at)"
                " VALUES ('203.0.113.0', '/v1/search', 1.0, ?)", (fresh,))
            # honeypot_hits (Backlog Ticket 2, 2026-12-24): added to
            # prune_old_logs from the start, learning from tarpit_hits
            # above having been missed at first.
            conn.execute(
                "INSERT INTO honeypot_hits (ip_masked, path, hit_at)"
                " VALUES ('203.0.113.0', '/v1/wines/export', ?)", (old,))
            conn.execute(
                "INSERT INTO honeypot_hits (ip_masked, path, hit_at)"
                " VALUES ('203.0.113.0', '/v1/wines/export', ?)", (fresh,))
        auth_db.with_conn(seed)

        auth_db.with_conn(auth_db.prune_old_logs)

        remaining_activity = auth_db.with_conn(lambda conn: [
            r["seen_at"] for r in conn.execute(
                "SELECT seen_at FROM session_activity").fetchall()])
        self.assertEqual(remaining_activity, [fresh])

        action_log_rows, total = auth_db.with_conn(
            lambda conn: auth_db.list_admin_action_log(conn, 10, 0))
        self.assertEqual(total, 1)
        self.assertEqual(action_log_rows[0]["occurred_at"], fresh)

        remaining_tarpit_hits = auth_db.with_conn(lambda conn: [
            r["hit_at"] for r in conn.execute(
                "SELECT hit_at FROM tarpit_hits").fetchall()])
        self.assertEqual(remaining_tarpit_hits, [fresh])

        remaining_honeypot_hits = auth_db.with_conn(lambda conn: [
            r["hit_at"] for r in conn.execute(
                "SELECT hit_at FROM honeypot_hits").fetchall()])
        self.assertEqual(remaining_honeypot_hits, [fresh])

    def test_prune_runs_once_at_api_startup_without_breaking_it(self):
        # main.py's lifespan handler calls auth_db.with_conn(auth_db.
        # prune_old_logs) -- exercised here via TestClient's own context-
        # manager form, which (unlike the bare TestClient(main.app) used
        # everywhere else in this file) actually triggers ASGI lifespan
        # events. Seed an already-expired row beforehand and prove it is
        # gone afterwards -- a bare "the app still boots" smoke check
        # would pass even if the lifespan handler never called
        # prune_old_logs at all.
        def seed_expired(conn):
            old = auth_db._iso(  # pylint: disable=protected-access
                time.time() - (auth_db.LOG_RETENTION_DAYS + 1) * 24 * 3600)
            conn.execute(
                "INSERT INTO search_log (user_id, query, result_count, searched_at)"
                " VALUES (NULL, 'stale', 0, ?)", (old,))
        auth_db.with_conn(seed_expired)

        with TestClient(main.app) as client:
            resp = client.get("/v1/search", params={"q": "Montrose"})
            self.assertEqual(resp.status_code, 200)

        rows, _ = auth_db.with_conn(lambda conn: auth_db.list_search_log(conn, 10, 0))
        self.assertNotIn("stale", [r["query"] for r in rows])

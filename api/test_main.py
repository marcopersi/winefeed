"""Unit tests for the search endpoint (in-memory SQLite fixture)."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

import auth_db
import db
import honeypot
import main
import ratelimit
import tarpit
import turnstile
from auth import get_current_user_optional


# pylint: disable=too-many-public-methods
# -- one test_ method per case is the point; see data/tests/
# test_loader_roundtrip.py's own note for the same pattern.
class TestSearch(unittest.TestCase):
    def setUp(self):
        # tarpit.py's counter is process-global, keyed by request.client.host
        # -- Starlette's TestClient gives every request the same fixed
        # pseudo-host regardless of which test/file it's in, so without this
        # reset an earlier test's anonymous /search or /prices calls would
        # silently carry over and could eventually trip a real time.sleep()
        # here.
        tarpit._reset_for_tests()  # pylint: disable=protected-access
        ratelimit._reset_for_tests()  # pylint: disable=protected-access
        honeypot._reset_for_tests()  # pylint: disable=protected-access
        turnstile._reset_for_tests()  # pylint: disable=protected-access
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.tmp_path = tmp.name
        conn = sqlite3.connect(self.tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                canonical_name_ci TEXT, producer TEXT, producer_ci TEXT,
                region TEXT);
            CREATE TABLE providers (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE auctions (
                id INTEGER PRIMARY KEY, provider_id INTEGER, location TEXT);
            CREATE TABLE lots (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER,
                auction_id INTEGER, lot_date TEXT, total_price REAL,
                realised_price REAL, currency TEXT,
                lot_kind TEXT, vintage_status TEXT, vintage_final INTEGER,
                price_per_bottle_eur REAL, price_kind TEXT,
                bottle_size_dl REAL, sold INTEGER);
            CREATE TABLE price_forecasts (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER,
                vintage INTEGER, size_class REAL, horizon TEXT,
                method TEXT, model_version TEXT, n_obs INTEGER,
                last_obs_date TEXT, median_eur REAL, q025_eur REAL,
                q10_eur REAL, q25_eur REAL, q75_eur REAL, q90_eur REAL,
                q975_eur REAL, flags TEXT,
                created_at TEXT);
            INSERT INTO wines VALUES
                (1, 'sk-1', 'Château Montrose', 'château montrose',
                 'Château Montrose', 'château montrose', 'Saint-Estèphe'),
                (2, 'sk-2', 'Montrose 2015', 'montrose 2015', NULL, NULL, NULL),
                (3, 'sk-3', 'Domaine Ravaut Corton-Bressandes',
                 'domaine ravaut corton-bressandes', 'Domaine Ravaut',
                 'domaine ravaut', 'Corton'),
                (4, 'sk-4', 'Pinot_Noir Reserve', 'pinot_noir reserve',
                 NULL, NULL, NULL),
                (5, 'sk-5', 'Pinots Noir Reserve', 'pinots noir reserve',
                 NULL, NULL, NULL),
                (6, 'sk-6', 'A%B Edition', 'a%b edition', NULL, NULL, NULL),
                (7, 'sk-7', 'AxyzB Edition', 'axyzb edition', NULL, NULL, NULL),
                (8, 'sk-8', 'Graubünden Pinot Noir', 'graubünden pinot noir',
                 'Weingut Donatsch', 'weingut donatsch', 'Graubünden');
            INSERT INTO providers VALUES (1, 'koppe');
            INSERT INTO auctions VALUES (1, 1, 'Köln');
            INSERT INTO lots VALUES
                -- wine 1: vintage 2020 is the most-traded (2 obs), 2021
                -- has 1 obs -- the default-vintage pick must prefer 2020.
                (1, 1, 1, '2020-01-01', 100.0, 95.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 95.0, NULL, 7.5, 1),
                (2, 1, 1, '2020-06-01', 120.0, 115.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 115.0, NULL, 7.5, 1),
                (3, 1, 1, '2021-01-01', NULL, 140.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2021, 140.0, NULL, 7.5, 1),
                -- wine 1: a MIXED lot and an unresolved-vintage lot --
                -- must NOT count as priceable observations anywhere.
                (4, 1, 1, '2022-01-01', 999.0, 999.0, 'EUR',
                 'MIXED', 'STRUCTURED', 2022, 999.0, NULL, 7.5, 1),
                (5, 1, 1, '2022-02-01', 999.0, 999.0, 'EUR',
                 'SINGLE', 'AMBIGUOUS', NULL, 999.0, NULL, 7.5, 1),
                -- wine 1: a COTE valuation (idealwine) for the same
                -- vintage -- must NOT count as a priceable observation
                -- anywhere (review finding).
                (7, 1, 1, '2020-04-01', NULL, NULL, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 999.0, 'COTE', 7.5, 1),
                -- wine 1: a magnum (1.5l) for the same vintage -- must
                -- NOT count as a priceable observation anywhere (review
                -- finding: price_per_bottle_eur already divides out the
                -- size, but doesn't remove the real large-format price
                -- premium, so it isn't a comparable point on this line).
                (8, 1, 1, '2020-05-01', 300.0, 290.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 290.0, NULL, 15.0, 1),
                -- wine 1: a reserve-not-met lot with a leftover hammer-
                -- derived price_per_bottle_eur (review finding:
                -- _apply_premium_policy/_fill_price_per_bottle don't
                -- check `sold` themselves) -- must NOT count as a
                -- priceable observation anywhere.
                (9, 1, 1, '2020-07-01', 800.0, 777.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 777.0, NULL, 7.5, 0),
                -- wine 3: one priceable lot.
                (6, 3, 1, '2020-06-01', 200.0, NULL, 'EUR',
                 'SINGLE', 'STRUCTURED', 2019, 200.0, NULL, 7.5, 1);
            INSERT INTO price_forecasts VALUES
                -- wine 1, vintage 2020: "12m" has a real calibrated
                -- forecast, "next" is INSUFFICIENT_DATA (Stufe-3 rule) --
                -- the real-world shape found in docs/
                -- forecast-calibration-report.md.
                (1, 1, 2020, 7.5, '12m', 'local_level',
                 'local_level-conformal-v1', 5, '2022-01-01', 5.0,
                 4.0, 4.3, 4.6, 5.4, 5.7, 6.0, NULL, '2026-11-20T00:00:00Z'),
                (2, 1, 2020, 7.5, 'next', 'local_level',
                 'local_level-conformal-v1', 5, '2022-01-01', NULL,
                 NULL, NULL, NULL, NULL, NULL, NULL, 'INSUFFICIENT_DATA',
                 '2026-11-20T00:00:00Z'),
                -- wine 3, vintage 2019: a row left behind by a prior/
                -- stale model_version (review finding) -- must never be
                -- served instead of, or on top of, the serving version's
                -- own (missing) row.
                (3, 3, 2019, 7.5, '12m', 'local_level',
                 'old-stale-version', 5, '2022-01-01', 99.0,
                 90.0, 92.0, 95.0, 103.0, 106.0, 108.0, NULL,
                 '2026-01-01T00:00:00Z');
        """)
        conn.commit()
        conn.close()
        db.DB_PATH = self.tmp_path
        # Phase 3c: /v1/search now best-effort writes to auth_db on every
        # call -- without this override it would hit whatever
        # auth_db.AUTH_DB_PATH happens to default to (the real
        # app_auth.sqlite next to this module), same convention as every
        # other test file that touches auth_db.
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        self.original_auth_db_path = auth_db.AUTH_DB_PATH
        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        self.client = TestClient(main.app)
        # Every test below except the dedicated tiering ones (see
        # test_prices_tier_*) is about the underlying SQL filter logic
        # (cote exclusion, bottle size, vintage narrowing, ...), not
        # about who's allowed to see a raw lot -- forcing admin here
        # keeps them exercising that logic at full fidelity, same as
        # before Stufe 4.3 (see routes.py's _price_tier) added tiering
        # on top of it.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"role": "admin"}

    def tearDown(self):
        main.app.dependency_overrides.pop(get_current_user_optional, None)
        os.unlink(self.tmp_path)
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        os.unlink(self.auth_tmp_path)

    def test_search_returns_matches(self):
        resp = self.client.get("/v1/search", params={"q": "montrose"})
        self.assertEqual(resp.status_code, 200)
        names = [r["canonical_name"] for r in resp.json()["results"]]
        self.assertIn("Château Montrose", names)

    def test_search_prefix_ordered_first(self):
        resp = self.client.get("/v1/search", params={"q": "château"})
        results = resp.json()["results"]
        self.assertTrue(results[0]["canonical_name"].startswith("Château"))

    def test_search_reports_lot_count(self):
        resp = self.client.get("/v1/search", params={"q": "montrose"})
        results = resp.json()["results"]
        for r in results:
            self.assertIn("lot_count", r)

    def test_search_lot_count_is_raw_row_count(self):
        # /search's lot_count is deliberately a cheap raw count (a
        # perf-critical, every-keystroke endpoint), unlike /wines/top's
        # priceable-only count below -- wine 1 has 8 rows total (3
        # priceable + 1 MIXED + 1 unresolved-vintage + 1 COTE + 1 magnum
        # + 1 reserve-not-met, see setUp).
        resp = self.client.get("/v1/search", params={"q": "château montrose"})
        results = resp.json()["results"]
        self.assertEqual(results[0]["lot_count"], 8)

    def test_search_requires_min_length(self):
        resp = self.client.get("/v1/search", params={"q": "a"})
        self.assertEqual(resp.status_code, 422)

    def test_search_case_insensitive_for_accented_letters(self):
        # Senior-review finding: SQLite's LIKE is ASCII-only case folding
        # by default, so a lowercase query would miss an uppercase
        # accented match ("GRAUBÜNDEN" vs "graubünden") without matching
        # against the precomputed Unicode-lowercased canonical_name_ci
        # column (backlog Ticket 6 -- a registered ulower() UDF used to
        # do this per-row instead, removed 2026-12-23).
        resp = self.client.get("/v1/search", params={"q": "graubünden"})
        names = [r["canonical_name"] for r in resp.json()["results"]]
        self.assertIn("Graubünden Pinot Noir", names)

    def test_search_case_insensitive_for_producer(self):
        # producer_ci gets the same treatment as canonical_name_ci above --
        # a mixed-case query must still match wine 8's producer
        # ("Weingut Donatsch") via producer_ci, not just canonical_name_ci.
        resp = self.client.get("/v1/search", params={"q": "DONATSCH"})
        names = [r["canonical_name"] for r in resp.json()["results"]]
        self.assertIn("Graubünden Pinot Noir", names)

    def test_search_escapes_underscore_wildcard(self):
        # Senior-review finding: an unescaped "_" in the query is a SQL
        # LIKE single-character wildcard, so "Pinot_Noir" would also
        # match "Pinots Noir" (any char in place of "_"). It must match
        # only the literal underscore.
        resp = self.client.get("/v1/search", params={"q": "Pinot_Noir"})
        names = [r["canonical_name"] for r in resp.json()["results"]]
        self.assertIn("Pinot_Noir Reserve", names)
        self.assertNotIn("Pinots Noir Reserve", names)

    def test_search_escapes_percent_wildcard(self):
        # Same issue for "%": unescaped, "A%B" matches "A", then anything,
        # then "B" -- it must match only the literal "%".
        resp = self.client.get("/v1/search", params={"q": "A%B"})
        names = [r["canonical_name"] for r in resp.json()["results"]]
        self.assertIn("A%B Edition", names)
        self.assertNotIn("AxyzB Edition", names)

    def test_prices_default_vintage_is_most_traded(self):
        resp = self.client.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["vintage"], 2020)
        prices = body["prices"]
        self.assertEqual(len(prices), 2)
        self.assertEqual([p["lot_date"] for p in prices],
                         ["2020-01-01", "2020-06-01"])
        self.assertEqual(prices[0]["price"], 95.0)
        self.assertEqual(prices[0]["currency"], "EUR")
        self.assertEqual(prices[0]["location"], "Köln")

    def test_prices_explicit_vintage_narrows_series(self):
        # Senior-review finding (critical): the chart must never mix
        # vintages into one series -- an explicit ?vintage= param must
        # return only that vintage's observations.
        resp = self.client.get("/v1/wines/1/prices", params={"vintage": 2021})
        body = resp.json()
        self.assertEqual(body["vintage"], 2021)
        self.assertEqual([p["lot_date"] for p in body["prices"]],
                         ["2021-01-01"])

    def test_prices_excludes_cote_valuations(self):
        # Review finding: a COTE row (idealwine's own estimate, not a
        # competitive sale) must not appear in the chart even though it
        # has a price_per_bottle_eur.
        resp = self.client.get("/v1/wines/1/prices", params={"vintage": 2020})
        prices = resp.json()["prices"]
        self.assertEqual(len(prices), 2)
        self.assertNotIn(999.0, [p["price"] for p in prices])

    def test_prices_excludes_non_standard_bottle_size(self):
        # Review finding: a magnum's price_per_bottle_eur is already
        # divided by size, but still carries a real large-format price
        # premium -- not a comparable point on a 750ml series.
        resp = self.client.get("/v1/wines/1/prices", params={"vintage": 2020})
        prices = resp.json()["prices"]
        self.assertNotIn(290.0, [p["price"] for p in prices])

    def test_prices_excludes_unsold_lot_with_leftover_price(self):
        # Review finding: price_per_bottle_eur IS NOT NULL does not imply
        # a confirmed sale -- data/build_db.py's _apply_premium_policy/
        # _fill_price_per_bottle don't check `sold` themselves.
        resp = self.client.get("/v1/wines/1/prices", params={"vintage": 2020})
        prices = resp.json()["prices"]
        self.assertNotIn(777.0, [p["price"] for p in prices])

    def test_vintages_excludes_cote_and_non_standard_bottle_size(self):
        resp = self.client.get("/v1/wines/1/vintages")
        vintages = resp.json()["vintages"]
        self.assertEqual(vintages,
                         [{"vintage": 2020, "lot_count": 2},
                          {"vintage": 2021, "lot_count": 1}])

    def test_top_wines_excludes_cote_and_non_standard_bottle_size(self):
        resp = self.client.get("/v1/wines/top", params={"n": 10})
        results = resp.json()["results"]
        self.assertEqual(results[0]["wine_id"], 1)
        self.assertEqual(results[0]["lot_count"], 3)

    def test_prices_unknown_wine_empty(self):
        resp = self.client.get("/v1/wines/9999/prices")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["prices"], [])
        self.assertIsNone(body["vintage"])
        self.assertEqual(body["granularity"], "lot")

    def test_prices_tier_admin_gets_raw_lot_data(self):
        # setUp's dependency_overrides forces admin for every test in
        # this class except the two below, which override it again
        # themselves -- this test only makes that existing behavior
        # explicit by name.
        resp = self.client.get("/v1/wines/1/prices")
        body = resp.json()
        self.assertEqual(body["granularity"], "lot")
        self.assertEqual(len(body["prices"]), 2)
        self.assertEqual(body["aggregated_prices"], [])

    def test_prices_tier_registered_non_admin_gets_weekly_aggregate(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"role": "user"}
        resp = self.client.get("/v1/wines/1/prices")
        body = resp.json()
        self.assertEqual(body["granularity"], "week")
        self.assertEqual(body["prices"], [])
        self.assertEqual(len(body["aggregated_prices"]), 2)
        for point in body["aggregated_prices"]:
            self.assertRegex(point["period_label"], r"^\d{4}-W\d{2}$")
            self.assertEqual(point["n_obs"], 1)

    def test_prices_tier_anonymous_gets_quarterly_aggregate_no_raw_fields(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        resp = self.client.get("/v1/wines/1/prices")
        body = resp.json()
        self.assertEqual(body["granularity"], "quarter")
        self.assertEqual(body["prices"], [])
        points = body["aggregated_prices"]
        # 2020-01-01 and 2020-06-01 (see test_prices_default_vintage_is_
        # most_traded) fall in different quarters -- one bucket each,
        # never a raw lot_date/provider/location anywhere in the body.
        self.assertEqual([p["period_label"] for p in points],
                         ["2020 Q1", "2020 Q2"])
        serialized = resp.text
        self.assertNotIn("lot_date", serialized)
        self.assertNotIn("Köln", serialized)
        self.assertNotIn("koppe", serialized)

    def test_prices_tarpit_delays_a_non_admin_caller(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        with mock.patch("routes.tarpit.delay_for", return_value=2.5) as mock_delay, \
             mock.patch("routes.asyncio.sleep") as mock_sleep:
            resp = self.client.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 200)
        mock_delay.assert_called_once()
        # assert_any_call, not assert_called_once_with: routes.asyncio
        # IS the asyncio module (patching one attribute on it patches
        # asyncio.sleep process-wide for the duration of this `with`),
        # so anyio's own asyncio-backend checkpoints (also implemented
        # as `await asyncio.sleep(0)`, crossed whenever this request's
        # handling moves between the event loop and a worker thread --
        # this dependency's own asyncio.to_thread call among them) get
        # counted by the same mock. Only the actual delay call is ours
        # to assert on.
        mock_sleep.assert_any_call(2.5)
        rows, total = auth_db.with_conn(
            lambda conn: auth_db.list_tarpit_hits(conn, limit=10, offset=0))
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["endpoint"], "/v1/wines/1/prices")
        self.assertEqual(rows[0]["delay_seconds"], 2.5)

    def test_prices_tarpit_never_delays_admin(self):
        # setUp's own admin override already applies here -- no need to
        # set it again.
        with mock.patch("routes.tarpit.delay_for") as mock_delay, \
             mock.patch("routes.asyncio.sleep") as mock_sleep:
            resp = self.client.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 200)
        mock_delay.assert_not_called()
        mock_sleep.assert_not_called()
        _, total = auth_db.with_conn(
            lambda conn: auth_db.list_tarpit_hits(conn, limit=10, offset=0))
        self.assertEqual(total, 0)

    def test_search_tarpit_delays_a_non_admin_caller(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        with mock.patch("routes.tarpit.delay_for", return_value=1.0) as mock_delay, \
             mock.patch("routes.asyncio.sleep") as mock_sleep:
            resp = self.client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 200)
        mock_delay.assert_called_once()
        # assert_any_call -- see test_prices_tarpit_delays_a_non_admin_
        # caller's own comment for why not assert_called_once_with.
        mock_sleep.assert_any_call(1.0)

    # -- Stufe 3.1/3.2 "Rate-Limiting" (2026-12-23, Backlog Ticket 2) ------

    def test_search_blocks_at_a_lower_count_than_prices(self):
        # Direct regression guard for 3.2's own AC -- /search (the
        # name->id oracle) must stay the tighter bucket of the two, even
        # if someone retunes the constants later without re-reading why.
        self.assertLess(ratelimit.SEARCH.capacity, ratelimit.PRICES.capacity)

    def test_search_rate_limit_rejects_after_capacity_same_ip(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        # Frozen `now` -- every call sees the same instant, so the
        # bucket never refills mid-loop and the capacity-th/+1-th
        # boundary is exact, not timing-sensitive. Review note: this
        # patches the real stdlib `time` module (ratelimit.py's plain
        # `import time`), process-wide for the `with` block -- it would
        # ALSO freeze tarpit.py's own `time.monotonic()` calls if one
        # were made inside this block, not just ratelimit's. Harmless
        # here (no test below asserts on tarpit's own timing inside one
        # of these blocks), but worth knowing before adding one that does.
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.SEARCH.capacity)):
                resp = self.client.get("/v1/search", params={"q": "Montrose"})
                self.assertEqual(resp.status_code, 200)
            resp = self.client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 429)
        self.assertIn("Retry-After", resp.headers)

    def test_prices_rate_limit_rejects_after_capacity_same_ip(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.PRICES.capacity)):
                resp = self.client.get("/v1/wines/1/prices")
                self.assertEqual(resp.status_code, 200)
            resp = self.client.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 429)
        self.assertIn("Retry-After", resp.headers)

    def test_search_rate_limit_never_limits_admin(self):
        # setUp's own admin override already applies here -- well past
        # SEARCH's capacity, every call must still succeed.
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.SEARCH.capacity) + 5):
                resp = self.client.get("/v1/search", params={"q": "Montrose"})
                self.assertEqual(resp.status_code, 200)

    def test_search_rate_limit_applies_to_a_logged_in_non_admin_user(self):
        # Exercises the Key (user_id) dimension through the REAL
        # dependency chain, not just ratelimit.allow() directly (see
        # test_ratelimit.py for that) -- proves current_user.get("id")
        # actually wires through routes.apply_rate_limit without a
        # KeyError/500 for a non-admin role dict that carries an id.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"role": "registered", "id": 7}
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.SEARCH.capacity)):
                resp = self.client.get("/v1/search", params={"q": "Montrose"})
                self.assertEqual(resp.status_code, 200)
            resp = self.client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 429)

    def test_rate_limit_rejection_never_reaches_the_tarpit(self):
        # Proves apply_rate_limit is declared (and resolved) BEFORE
        # apply_tarpit in search()'s own signature: a request refused by
        # the rate limit must never also pay tarpit's asyncio.sleep --
        # rejecting fast is the entire point of a hard cutoff existing
        # beside the soft one (see ratelimit.py's module docstring).
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.SEARCH.capacity)):
                self.client.get("/v1/search", params={"q": "Montrose"})
            with mock.patch("routes.tarpit.delay_for") as mock_delay:
                resp = self.client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 429)
        mock_delay.assert_not_called()

    def test_search_rate_limit_subnet_dimension_blocks_distinct_ips_in_one_slash_24(self):
        # Backlog Ticket 2 "Fuzzy-IP/Subnetz-Tracking": many DISTINCT
        # source IPs in the same /24, each making only ONE request (well
        # under its own fresh device budget) -- only the shared subnet
        # bucket can explain a 429 here. Exercises the real dependency
        # chain (routes.apply_rate_limit -> auth.client_ip -> real
        # TestClient `client=` source address), not ratelimit.allow()
        # directly (see test_ratelimit.py for that).
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        subnet_capacity = int(
            ratelimit.SEARCH.capacity * ratelimit.SEARCH.subnet_capacity_multiplier)
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for i in range(subnet_capacity):
                client = TestClient(main.app, client=(f"203.0.113.{i + 1}", 50000))
                resp = client.get("/v1/search", params={"q": "Montrose"})
                self.assertEqual(resp.status_code, 200)
            last_client = TestClient(main.app, client=("203.0.113.250", 50000))
            resp = last_client.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 429)

    # -- Backlog Ticket 2 "Honeypots" ----------------------------------

    def test_honeypot_bait_route_always_404s(self):
        resp = self.client.get("/v1/wines/export")
        self.assertEqual(resp.status_code, 404)

    def test_honeypot_bait_404_matches_a_genuinely_unmapped_paths_404(self):
        # Review finding (2026-12-24): HTTPException(404, "not found")
        # would render as a JSON body distinguishable from Starlette's
        # own default 404 for an unmapped path -- a bot diffing the two
        # would get a reliable signature for exactly this trap.
        bait_resp = self.client.get("/v1/wines/export")
        unmapped_resp = self.client.get("/v1/this-path-does-not-exist")
        self.assertEqual(bait_resp.status_code, unmapped_resp.status_code)
        self.assertEqual(bait_resp.headers["content-type"],
                          unmapped_resp.headers["content-type"])
        self.assertEqual(bait_resp.text, unmapped_resp.text)

    def test_honeypot_bait_matches_the_unmapped_404_for_every_method(self):
        # Review finding (2026-12-24): a route registered GET-only
        # 405s (with an Allow header) for any other method, which a
        # genuinely unmapped path never does (it 404s regardless of
        # method) -- a bot probing with more than GET would otherwise
        # get a reliable signature for this exact path.
        for method in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"):
            with self.subTest(method=method):
                bait_resp = self.client.request(method, "/v1/wines/export")
                unmapped_resp = self.client.request(
                    method, "/v1/this-path-does-not-exist")
                self.assertEqual(bait_resp.status_code, unmapped_resp.status_code)

    def test_honeypot_bait_with_trailing_slash_404s_instead_of_redirecting(self):
        # Review finding (2026-12-24): Starlette's default
        # redirect_slashes=True would 307-redirect a trailing-slash
        # request for a route registered without one, while a
        # genuinely unmapped path never redirects, just 404s either
        # way -- that redirect would itself single this path out.
        bait_resp = self.client.get("/v1/wines/export/",
                                     follow_redirects=False)
        unmapped_resp = self.client.get("/v1/this-path-does-not-exist/",
                                         follow_redirects=False)
        self.assertEqual(bait_resp.status_code, unmapped_resp.status_code)
        self.assertEqual(bait_resp.status_code, 404)

    def test_honeypot_hit_blocks_search_from_the_same_device(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.7", 50000))
        resp = device.get("/v1/wines/export")
        self.assertEqual(resp.status_code, 404)

        resp = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 403)

    def test_honeypot_hit_does_not_block_a_different_device(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        tripped = TestClient(main.app, client=("198.51.100.7", 50000))
        resp = tripped.get("/v1/wines/export")
        self.assertEqual(resp.status_code, 404)

        other = TestClient(main.app, client=("198.51.100.8", 50000))
        resp = other.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 200)

    def test_honeypot_hit_blocks_prices_too(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.10", 50000))
        device.get("/v1/wines/export")
        resp = device.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 403)

    def test_honeypot_block_does_not_apply_to_an_admin(self):
        # Same exemption shape as apply_tarpit/apply_rate_limit's own
        # _is_admin early return -- checked BEFORE honeypot.is_blocked
        # in routes.py, so a device that is otherwise blocked still
        # gets through once authenticated as admin.
        #
        # Review finding (2026-12-24): this test was vacuous as written
        # -- TestSearch.setUp's own admin-by-default override was still
        # in effect for the bait hit below, so wines_export's own admin
        # exemption meant the device was never actually blocked to
        # begin with, and the final assertion passed no matter what
        # routes.py's exemption did. Non-admin for the hit, admin only
        # for the /v1/search call, with an is_blocked check in between
        # to prove the device really was flagged first.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.11", 50000))
        device.get("/v1/wines/export")
        self.assertTrue(honeypot.is_blocked("198.51.100.11"))

        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"id": 1, "email": "admin@b.com", "role": "admin"}
        resp = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 200)

    def test_honeypot_does_not_log_or_flag_an_admin_hitting_the_bait(self):
        # Review finding (2026-12-24): without this exemption, the site
        # owner opening the invisible link themselves (curiosity,
        # view-source, a manual check while logged in) would write a
        # false "confirmed bot" row for their own address -- mirrors
        # apply_rate_limit/apply_tarpit's own _is_admin exemption.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"id": 1, "email": "admin@b.com", "role": "admin"}
        device = TestClient(main.app, client=("198.51.100.15", 50000))
        resp = device.get("/v1/wines/export")
        self.assertEqual(resp.status_code, 404)

        _, total = auth_db.with_conn(
            lambda conn: auth_db.list_honeypot_hits(conn, 50, 0))
        self.assertEqual(total, 0)
        self.assertFalse(honeypot.is_blocked("198.51.100.15"))

    def test_honeypot_block_is_checked_before_the_ratelimit_bucket(self):
        # Declaration-order contract (routes.apply_rate_limit's own
        # docstring): a blocked device must never also spend from its
        # own rate-limit budget on the way to the 403 -- proven here by
        # exhausting the SEARCH bucket FIRST (which alone would 429),
        # then tripping the bait and showing the next call is 403, not
        # 429 (a 403 while unexhausted wouldn't distinguish the two).
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.9", 50000))
        with mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(ratelimit.SEARCH.capacity)):
                resp = device.get("/v1/search", params={"q": "Montrose"})
                self.assertEqual(resp.status_code, 200)
            resp = device.get("/v1/search", params={"q": "Montrose"})
            self.assertEqual(resp.status_code, 429)

            device.get("/v1/wines/export")
            resp = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 403)

    def test_honeypot_bait_route_is_excluded_from_the_openapi_schema(self):
        # Review finding (2026-12-24): include_in_schema=False -- see
        # honeypot.wines_export's own docstring for why.
        with self._with_docs_enabled() as client:
            resp = client.get("/v1/openapi.json")
            paths = set(resp.json()["paths"].keys())
        self.assertNotIn("/v1/wines/export", paths)

    def test_honeypot_logs_only_the_first_hit_while_already_blocked(self):
        # `advisor()` finding (2026-12-24): the bait route sits outside
        # apply_rate_limit/apply_tarpit on purpose, so nothing stops a
        # client from looping on it -- only the FIRST hit (the one that
        # newly flags the device) should write a honeypot_hits row.
        # setUp's own admin-by-default override must be cleared first --
        # an admin hit is never logged at all (see the dedicated
        # admin-exemption test above), which isn't what this test means
        # to exercise.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.13", 50000))
        for _ in range(5):
            device.get("/v1/wines/export")
        _, total = auth_db.with_conn(
            lambda conn: auth_db.list_honeypot_hits(conn, 50, 0))
        self.assertEqual(total, 1)

    def test_turnstile_gate_returns_428_once_budget_exhausted(self):
        # Integration proof for routes.apply_turnstile_gate -- the unit
        # mechanics of the window itself are test_turnstile.py's job
        # (turnstile.ENABLED defaults to False in this process, see
        # that module's own docstring, so every test above this one
        # never actually exercises the gate at all). Pre-filling the
        # window directly (not via `turnstile._FREE_REQUESTS` real HTTP
        # calls) avoids also having to simulate ratelimit.SEARCH's own,
        # much smaller bucket refilling over that many calls.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.20", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch.object(turnstile, "SITE_KEY", "test-site-key"), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            for _ in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
                turnstile.check_and_record("198.51.100.20")
            resp = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 428)
        detail = resp.json()["detail"]
        self.assertEqual(detail["code"], "turnstile_required")
        self.assertEqual(detail["site_key"], "test-site-key")

    def test_turnstile_gate_does_not_apply_to_a_logged_in_user(self):
        # "ohne Login" (docs/backlog.md) is the trigger -- ANY logged-in
        # user is exempt, not just admin (apply_turnstile_gate's own
        # docstring), unlike apply_rate_limit/apply_tarpit's _is_admin-
        # only exemption.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: {"id": 5, "email": "user@b.com", "role": "user"}
        device = TestClient(main.app, client=("198.51.100.21", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            for _ in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
                turnstile.check_and_record("198.51.100.21")
            resp = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resp.status_code, 200)

    def test_turnstile_gate_does_not_apply_to_prices(self):
        # Backlog's own design note: /search only, /prices has no
        # equivalent dependency.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.22", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            for _ in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
                turnstile.check_and_record("198.51.100.22")
            resp = device.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 200)

    def test_turnstile_verify_success_clears_the_gate(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.23", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            for _ in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
                turnstile.check_and_record("198.51.100.23")
            gated = device.get("/v1/search", params={"q": "Montrose"})
            self.assertEqual(gated.status_code, 428)

            with mock.patch("turnstile.verify_token",
                             mock.AsyncMock(return_value=True)):
                verify_resp = device.post(
                    "/v1/turnstile/verify", json={"token": "solved-token"})
            self.assertEqual(verify_resp.status_code, 200)
            self.assertEqual(verify_resp.json(), {"cleared": True})

            resumed = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resumed.status_code, 200)

    def test_turnstile_verify_clears_the_gate_even_when_the_subnet_was_exhausted_by_other_devices(self):
        # `advisor()` finding (2026-12-26): a device joining a subnet
        # OTHERS have already exhausted must still be let through after
        # solving, even though it never contributed to that subnet's
        # own window itself -- see turnstile.clear's own docstring on
        # why a bare "reclaim only your own past contribution" fix
        # wasn't enough.
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.99", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
            for i in range(free):
                turnstile.check_and_record(f"198.51.100.{(i % 250) + 1}")
            gated = device.get("/v1/search", params={"q": "Montrose"})
            self.assertEqual(gated.status_code, 428)

            with mock.patch("turnstile.verify_token",
                             mock.AsyncMock(return_value=True)):
                verify_resp = device.post(
                    "/v1/turnstile/verify", json={"token": "solved-token"})
            self.assertEqual(verify_resp.status_code, 200)

            resumed = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(resumed.status_code, 200)

    def test_turnstile_verify_failure_keeps_the_gate(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.24", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.time.monotonic", return_value=1000.0):
            for _ in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
                turnstile.check_and_record("198.51.100.24")

            with mock.patch("turnstile.verify_token",
                             mock.AsyncMock(return_value=False)):
                verify_resp = device.post(
                    "/v1/turnstile/verify", json={"token": "wrong-token"})
            self.assertEqual(verify_resp.status_code, 400)

            still_gated = device.get("/v1/search", params={"q": "Montrose"})
        self.assertEqual(still_gated.status_code, 428)

    def test_turnstile_verify_network_error_responds_503(self):
        # Fail CLOSED (turnstile.verify_turnstile's own docstring): a
        # siteverify-call failure must never itself grant clearance.
        device = TestClient(main.app, client=("198.51.100.25", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.verify_token",
                         mock.AsyncMock(side_effect=httpx.ConnectTimeout("timeout"))):
            resp = device.post("/v1/turnstile/verify", json={"token": "tok"})
        self.assertEqual(resp.status_code, 503)

    def test_turnstile_verify_disabled_responds_503(self):
        # turnstile.ENABLED is False by default in this process (no
        # TURNSTILE_SECRET_KEY set) -- the kill-switch state.
        device = TestClient(main.app, client=("198.51.100.26", 50000))
        resp = device.post("/v1/turnstile/verify", json={"token": "tok"})
        self.assertEqual(resp.status_code, 503)

    def test_turnstile_verify_rejects_an_overlong_token(self):
        device = TestClient(main.app, client=("198.51.100.27", 50000))
        with mock.patch.object(turnstile, "ENABLED", True):
            resp = device.post(
                "/v1/turnstile/verify",
                json={"token": "x" * (turnstile.MAX_TOKEN_LENGTH + 1)})
        self.assertEqual(resp.status_code, 422)

    def test_turnstile_verify_is_rate_limited_independently_of_search(self):
        device = TestClient(main.app, client=("198.51.100.28", 50000))
        with mock.patch.object(turnstile, "ENABLED", True), \
             mock.patch("turnstile.verify_token",
                         mock.AsyncMock(return_value=False)), \
             mock.patch("ratelimit.time.monotonic", return_value=1000.0):
            for _ in range(int(turnstile.VERIFY.capacity)):
                resp = device.post(
                    "/v1/turnstile/verify", json={"token": "tok"})
                self.assertEqual(resp.status_code, 400)
            resp = device.post("/v1/turnstile/verify", json={"token": "tok"})
        self.assertEqual(resp.status_code, 429)

    def test_turnstile_verify_blocked_for_an_honeypot_flagged_device(self):
        main.app.dependency_overrides[get_current_user_optional] = \
            lambda: None
        device = TestClient(main.app, client=("198.51.100.29", 50000))
        device.get("/v1/wines/export")
        with mock.patch.object(turnstile, "ENABLED", True):
            resp = device.post("/v1/turnstile/verify", json={"token": "tok"})
        self.assertEqual(resp.status_code, 403)

    def test_vintages_lists_by_lot_count_desc(self):
        resp = self.client.get("/v1/wines/1/vintages")
        self.assertEqual(resp.status_code, 200)
        vintages = resp.json()["vintages"]
        self.assertEqual(vintages,
                         [{"vintage": 2020, "lot_count": 2},
                          {"vintage": 2021, "lot_count": 1}])

    def test_top_wines_ordered_by_lot_count(self):
        resp = self.client.get("/v1/wines/top", params={"n": 10})
        self.assertEqual(resp.status_code, 200)
        results = resp.json()["results"]
        # wine 1 has 3 priceable lots, wine 3 has 1; wine 2 has none and
        # must be absent.
        self.assertEqual(results[0]["wine_id"], 1)
        self.assertEqual(results[0]["lot_count"], 3)
        self.assertNotIn(2, [r["wine_id"] for r in results])

    def test_top_wines_respects_n(self):
        resp = self.client.get("/v1/wines/top", params={"n": 1})
        self.assertEqual(len(resp.json()["results"]), 1)

    def test_forecast_default_vintage_is_most_traded(self):
        resp = self.client.get("/v1/wines/1/forecast")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["vintage"], 2020)
        self.assertEqual(body["size_class"], 7.5)

    def test_forecast_returns_calibrated_band_for_available_horizon(self):
        resp = self.client.get("/v1/wines/1/forecast", params={"vintage": 2020})
        twelve_m = resp.json()["forecasts"]["12m"]
        self.assertIsNone(twelve_m["flags"])
        self.assertEqual(twelve_m["median"], 5.0)
        self.assertEqual(twelve_m["q10"], 4.3)
        self.assertEqual(twelve_m["q90"], 5.7)
        self.assertEqual(twelve_m["n_obs"], 5)

    def test_forecast_insufficient_data_horizon_has_no_point_value(self):
        # Plan 5.4: "Antwort ohne Punktwert bei INSUFFICIENT_DATA" --
        # every quantile null, never a missing key.
        resp = self.client.get("/v1/wines/1/forecast", params={"vintage": 2020})
        nxt = resp.json()["forecasts"]["next"]
        self.assertEqual(nxt["flags"], "INSUFFICIENT_DATA")
        for field in ("median", "q025", "q10", "q25", "q75", "q90", "q975"):
            self.assertIsNone(nxt[field])

    def test_forecast_wine_without_any_row_is_insufficient_data(self):
        # wine 3 is priceable (shows up in /search, /prices) but has no
        # price_forecasts row at all -- must come back as
        # INSUFFICIENT_DATA for both horizons, not a missing key/500.
        resp = self.client.get("/v1/wines/3/forecast")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["vintage"], 2019)
        for horizon in ("next", "12m"):
            self.assertEqual(body["forecasts"][horizon]["flags"],
                             "INSUFFICIENT_DATA")
            self.assertIsNone(body["forecasts"][horizon]["median"])

    def test_forecast_ignores_rows_from_a_stale_model_version(self):
        # wine 3 only has a price_forecasts row under an old
        # model_version (fixture above) -- the endpoint must pin itself
        # to the serving FORECAST_MODEL_VERSION and treat that stale row
        # as if it didn't exist, not serve its (very different) values.
        resp = self.client.get("/v1/wines/3/forecast")
        body = resp.json()
        twelve_m = body["forecasts"]["12m"]
        self.assertEqual(twelve_m["flags"], "INSUFFICIENT_DATA")
        self.assertIsNone(twelve_m["median"])

    def test_forecast_unknown_wine_is_insufficient_data_not_error(self):
        resp = self.client.get("/v1/wines/9999/forecast")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIsNone(body["vintage"])
        for horizon in ("next", "12m"):
            self.assertEqual(body["forecasts"][horizon]["flags"],
                             "INSUFFICIENT_DATA")

    def test_forecast_explicit_vintage_narrows_lookup(self):
        resp = self.client.get("/v1/wines/1/forecast", params={"vintage": 2021})
        body = resp.json()
        self.assertEqual(body["vintage"], 2021)
        for horizon in ("next", "12m"):
            self.assertEqual(body["forecasts"][horizon]["flags"],
                             "INSUFFICIENT_DATA")

    def test_unreachable_db_returns_503_not_raw_500(self):
        db.DB_PATH = "/no-such-directory-xyz/no.sqlite"
        resp = self.client.get("/v1/search", params={"q": "montrose"})
        self.assertEqual(resp.status_code, 503)

    def test_docs_disabled_by_default(self):
        # The hardening fix this test is next to: Swagger UI/OpenAPI/
        # ReDoc handed a scraper the full endpoint/parameter map for
        # free with zero auth (confirmed live against finewineprice.com
        # before this fix). main.app is built once at import time from
        # os.environ at THAT moment -- whatever it was when the test
        # process started (unset in CI, so disabled) is what self.client
        # exercises here; the two tests below force the opposite state
        # via importlib.reload, see their own comment.
        for path in ("/v1/openapi.json", "/v1/docs", "/v1/redoc"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 404, path)

    def _with_docs_enabled(self):
        """Context manager: reload main.py with API_DOCS_ENABLED=true,
        yield a TestClient against that instance, then reload it back
        to whatever main.API_DOCS_ENABLED was before -- so a docs-on
        test can't leak its state into any test that runs after it
        (import caching means main.app is otherwise a process-wide
        singleton, see test_docs_disabled_by_default above)."""
        import contextlib
        import importlib

        @contextlib.contextmanager
        def _ctx():
            had_var = "API_DOCS_ENABLED" in os.environ
            old_value = os.environ.get("API_DOCS_ENABLED")
            os.environ["API_DOCS_ENABLED"] = "true"
            try:
                importlib.reload(main)
                yield TestClient(main.app)
            finally:
                if had_var:
                    os.environ["API_DOCS_ENABLED"] = old_value
                else:
                    del os.environ["API_DOCS_ENABLED"]
                importlib.reload(main)
        return _ctx()

    def test_openapi_lists_all_endpoints_when_docs_enabled(self):
        with self._with_docs_enabled() as client:
            resp = client.get("/v1/openapi.json")
            self.assertEqual(resp.status_code, 200)
            paths = set(resp.json()["paths"].keys())
        self.assertEqual(paths, {
            "/v1/search", "/v1/stats", "/v1/analytics/wines/top",
            "/v1/analytics/countries", "/v1/wines/top",
            "/v1/wines/{wine_id}/vintages",
            "/v1/wines/{wine_id}/forecast", "/v1/wines/{wine_id}/prices",
            # Phase 2 "Auth-Fundament":
            "/v1/auth/register", "/v1/auth/login", "/v1/auth/logout",
            "/v1/auth/me", "/v1/auth/tos",
            # Phase 3a "Admin-Fundament":
            "/v1/admin/users", "/v1/admin/users/{user_id}",
            # Phase 3b "MFA/TOTP":
            "/v1/auth/mfa/verify", "/v1/auth/mfa/enroll/start",
            "/v1/auth/mfa/enroll/verify", "/v1/auth/mfa/disable",
            "/v1/auth/mfa/backup-codes/regenerate",
            # Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log":
            "/v1/admin/users/{user_id}/sessions", "/v1/admin/search-log",
            "/v1/admin/audit-log",
            # Stufe 3.5 "Teergrube"/Backlog-Ticket 4 (Monitoring):
            "/v1/admin/tarpit-log",
            "/v1/admin/activity-by-subnet",
            # Phase 3d "Admin-Dashboard/Import-Trigger":
            "/v1/admin/dashboard", "/v1/admin/import/trigger",
            # Backlog Ticket 7 "Live-Besucherzähler" (2026-12-23):
            "/v1/admin/active-visitors",
            # Phase 4a "Katalog-Scanner":
            "/v1/admin/catalog-scans/fetch",
            "/v1/admin/catalog-scans/upload-file",
            "/v1/admin/catalog-scans/upload",
            "/v1/admin/catalog-scans/", "/v1/admin/catalog-scans/{scan_id}",
            "/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            # Backlog Ticket 2 "Honeypots" (2026-12-24): /v1/wines/export
            # itself is deliberately include_in_schema=False (review
            # finding -- listing the bait path and its own docstring in
            # the OpenAPI schema would hand a bot the trap's existence
            # and its exact bypass condition), so only its admin-log
            # counterpart appears here.
            "/v1/admin/honeypot-log",
            # Backlog Ticket 2 "Turnstile" (2026-12-26): unlike the
            # honeypot bait above, this IS a real, documented endpoint
            # a legitimate frontend calls -- no reason to hide it.
            "/v1/turnstile/verify",
        })

    def test_docs_ui_is_served_when_docs_enabled(self):
        with self._with_docs_enabled() as client:
            resp = client.get("/v1/docs")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("text/html", resp.headers["content-type"])

    def test_search_response_matches_its_declared_schema(self):
        # Catches a future accidental field addition/removal on
        # WineSummary that the "it still returns 200" tests wouldn't.
        resp = self.client.get("/v1/search", params={"q": "montrose"})
        self.assertEqual(
            set(resp.json()["results"][0].keys()),
            {"wine_id", "stable_key", "canonical_name", "producer", "region",
             "lot_count"})


# Separate fixture/class, not a case inside TestSearch above: that
# class's setUp always creates `price_forecasts` (even empty), so it
# can't reproduce a DB that never ran Stufe 5's build_price_forecasts.py
# at all -- the real shape of the production gap found during the
# 2026-12-21 UI pass (deploy/README.md's manual DB copy step uses the
# plain `data/build_db.py` output, which never writes that table).
class TestForecastWithoutForecastsTable(unittest.TestCase):
    def setUp(self):
        tarpit._reset_for_tests()  # see TestSearch.setUp's own comment  # pylint: disable=protected-access
        ratelimit._reset_for_tests()  # pylint: disable=protected-access
        honeypot._reset_for_tests()  # same reason, now that apply_tarpit  # pylint: disable=protected-access
        # also checks honeypot.is_blocked (review finding, 2026-12-24):
        # this class's anonymous /v1/wines/{id}/prices call goes through
        # it too.
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.tmp_path = tmp.name
        conn = sqlite3.connect(self.tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                canonical_name_ci TEXT, producer TEXT, producer_ci TEXT,
                region TEXT);
            CREATE TABLE providers (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE auctions (
                id INTEGER PRIMARY KEY, provider_id INTEGER, location TEXT);
            CREATE TABLE lots (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER,
                auction_id INTEGER, lot_date TEXT, total_price REAL,
                realised_price REAL, currency TEXT,
                lot_kind TEXT, vintage_status TEXT, vintage_final INTEGER,
                price_per_bottle_eur REAL, price_kind TEXT,
                bottle_size_dl REAL, sold INTEGER);
            -- deliberately no `price_forecasts` table here.
            INSERT INTO wines VALUES (1, 'sk-1', 'Château Montrose',
                'château montrose', 'Château Montrose', 'château montrose',
                'Saint-Estèphe');
            INSERT INTO providers VALUES (1, 'koppe');
            INSERT INTO auctions VALUES (1, 1, 'Köln');
            INSERT INTO lots VALUES
                (1, 1, 1, '2020-01-01', 100.0, 95.0, 'EUR',
                 'SINGLE', 'STRUCTURED', 2020, 95.0, NULL, 7.5, 1);
        """)
        conn.commit()
        conn.close()
        db.DB_PATH = self.tmp_path
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        self.original_auth_db_path = auth_db.AUTH_DB_PATH
        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        self.client = TestClient(main.app)

    def tearDown(self):
        os.unlink(self.tmp_path)
        auth_db.AUTH_DB_PATH = self.original_auth_db_path
        os.unlink(self.auth_tmp_path)

    def test_forecast_without_forecasts_table_is_unavailable_not_503(self):
        resp = self.client.get("/v1/wines/1/forecast")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["vintage"], 2020)
        for horizon in ("next", "12m"):
            self.assertEqual(body["forecasts"][horizon]["flags"],
                             "UNAVAILABLE")
            self.assertIsNone(body["forecasts"][horizon]["median"])

    def test_prices_endpoint_unaffected_by_missing_forecasts_table(self):
        # Sanity check: the try/except in forecast() is scoped to that
        # one query -- /prices (no price_forecasts dependency at all)
        # must still work normally against the same DB.
        resp = self.client.get("/v1/wines/1/prices")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["vintage"], 2020)


if __name__ == "__main__":
    unittest.main()

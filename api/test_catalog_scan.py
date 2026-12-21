"""Unit tests for /v1/admin/catalog-scans/* (Phase 4a "Katalog-Scanner").

Same two-tempfile fixture pattern as test_admin.py: one writable auth DB
(catalog_scans/catalog_scan_lots live there), one read-only price DB
with a small wines/lots/fx_rates fixture sized for suggest_wines/
historical_price_stats/get_fx_rate to have something real to match/
score against.
"""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth_db
import db
import main
import wine_match

# Fixed (not relative-to-today) dates, deliberately far apart so the
# 5-year HISTORICAL_PRICE_WINDOW_YEARS boundary is never close to either
# -- correct for years after this was written, not just today; will
# need revisiting only once _RECENT_DATE itself is more than 5 years in
# the past (i.e. no sooner than 2031).
_RECENT_DATE = "2026-01-01"
_OLD_DATE = "2015-01-01"


# pylint: disable=too-many-public-methods
class TestCatalogScan(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.auth_tmp_path = tmp.name
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.price_tmp_path = tmp.name
        conn = sqlite3.connect(self.price_tmp_path)
        conn.executescript("""
            CREATE TABLE wines (
                id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
                producer TEXT, region TEXT);
            CREATE TABLE lots (
                id INTEGER PRIMARY KEY, wine_ref_id INTEGER, lot_date TEXT,
                price_per_bottle_eur REAL, lot_kind TEXT, vintage_status TEXT,
                vintage_final INTEGER, price_kind TEXT, bottle_size_dl REAL,
                sold INTEGER);
            CREATE TABLE fx_rates (
                currency TEXT, date TEXT, per_eur REAL, source TEXT);
            INSERT INTO wines VALUES
                (1, 'sk-montrose', 'Château Montrose', 'Château Montrose',
                 'Saint-Estèphe'),
                (2, 'sk-rare', 'Obscure Rare Wine', 'Obscure Winery', NULL);
        """)
        # Four priceable 2020 observations for wine 1 -- enough to clear
        # catalog_scoring.MIN_OBSERVATIONS (3). Median of these four is
        # (110+120)/2 = 115.0 (see test_confirmed_scorable_lot_lands_in
        # _ranked_with_a_score, which asserts this exact value).
        for i, price in enumerate([100.0, 110.0, 120.0, 130.0]):
            conn.execute(
                "INSERT INTO lots VALUES (?, 1, ?, ?, 'SINGLE', 'STRUCTURED',"
                " 2020, NULL, 7.5, 1)", (i + 1, _RECENT_DATE, price))
        # An OLD observation (outside the 5-year window) that must NOT
        # count towards the median above.
        conn.execute(
            "INSERT INTO lots VALUES (99, 1, ?, 1.0, 'SINGLE', 'STRUCTURED',"
            " 2020, NULL, 7.5, 1)", (_OLD_DATE,))
        conn.execute("INSERT INTO fx_rates VALUES ('CHF', '2020-01-01', 1.0, 'x')")
        conn.commit()
        conn.close()

        auth_db.AUTH_DB_PATH = self.auth_tmp_path
        db.DB_PATH = self.price_tmp_path
        self.client = TestClient(main.app)
        wine_match._cache_key = None  # pylint: disable=protected-access
        wine_match._cache_index = None  # pylint: disable=protected-access

    def tearDown(self):
        os.unlink(self.auth_tmp_path)
        os.unlink(self.price_tmp_path)

    def _register(self, email, password="password123"):
        return self.client.post("/v1/auth/register", json={
            "email": email, "password": password, "tos_accepted": True,
        })

    def _login(self, client, email, password="password123"):
        return client.post(
            "/v1/auth/login", json={"email": email, "password": password})

    def _admin_client(self, email="admin@b.com"):
        # First registered account becomes admin (auth_db.create_user).
        self._register(email)
        client = TestClient(main.app)
        self._login(client, email)
        return client

    def _second_admin_client(self, email="admin2@b.com"):
        """Only the FIRST registered user becomes admin -- promote a
        second one directly, same technique as any other isolation test
        in this file family that needs two admins at once (there is no
        promotion endpoint)."""
        self._register(email)
        auth_db.with_conn(lambda conn: conn.execute(
            "UPDATE users SET role = 'admin' WHERE email = ?", (email,)))
        client = TestClient(main.app)
        self._login(client, email)
        return client

    def _upload_csv(self, client, body, **query):
        params = {
            "house_name": "testhouse", "auction_title": "Test Auction",
            "auction_date": "2026-11-01", "premium_rate": 0.1,
            **query,
        }
        return client.post(
            "/v1/admin/catalog-scans/upload", params=params,
            content=body.encode("utf-8"),
            headers={"content-type": "text/csv"})

    _CSV_HEADER = "lot_no,wine,producer,vintage,quantity,estimate_low,estimate_high,currency\n"

    def _upload_file(self, client, *, data, files, headers=None):
        # Every real caller (price-service-ui/src/lib/api.js's
        # uploadCatalogFile) sends this header -- a test exercising a
        # DIFFERENT 422/413/400/200 case passes its own `data`/`files`
        # through unchanged and still needs the CSRF header present to
        # reach that code at all; test_upload_file_missing_csrf_header_
        # is_400 is the one test that deliberately omits it.
        merged_headers = {"x-requested-with": "XMLHttpRequest"}
        if headers:
            merged_headers.update(headers)
        return client.post(
            "/v1/admin/catalog-scans/upload-file", data=data, files=files,
            headers=merged_headers)

    # -- auth gating -----------------------------------------------------

    def test_upload_without_cookie_is_401(self):
        resp = self._upload_csv(self.client, self._CSV_HEADER + "1,X,Y,2020,1,10,20,EUR\n")
        self.assertEqual(resp.status_code, 401)

    def test_list_as_non_admin_is_403(self):
        self._register("admin@b.com")
        self._register("plain@b.com")
        plain = TestClient(main.app)
        self._login(plain, "plain@b.com")
        resp = plain.get("/v1/admin/catalog-scans/")
        self.assertEqual(resp.status_code, 403)

    # -- CSV upload happy path / validation -------------------------------

    def test_csv_upload_lands_as_needs_review_with_candidates(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin,
            self._CSV_HEADER
            + "1,Château Montrose,Château Montrose,2020,12,500,700,CHF\n")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["scan"]["row_count"], 1)
        self.assertEqual(body["scan"]["needs_review_count"], 1)
        self.assertEqual(body["scan"]["matched_count"], 0)
        lot = body["lots"][0]
        self.assertEqual(lot["status"], "needs_review")
        self.assertTrue(lot["candidates"])
        self.assertEqual(lot["candidates"][0]["stable_key"], "sk-montrose")

    def test_csv_upload_blank_vintage_is_nv(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,Some NV Wine,Some Producer,,6,50,80,EUR\n")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIsNone(resp.json()["lots"][0]["vintage"])

    def test_csv_upload_bad_row_is_422_naming_the_row(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,not-a-number,10,20,EUR\n")
        self.assertEqual(resp.status_code, 422)
        self.assertIn("row 1", resp.json()["detail"])

    def test_csv_upload_short_row_is_422_not_500(self):
        # csv.DictReader fills a row SHORTER than the header with None
        # (restval), not a missing key -- int(None)/float(None) raise
        # TypeError, which must produce the documented per-row 422, not
        # an unhandled 500.
        admin = self._admin_client()
        resp = self._upload_csv(admin, self._CSV_HEADER + "1,X,Y,2020\n")
        self.assertEqual(resp.status_code, 422)
        self.assertIn("row 1", resp.json()["detail"])

    def test_csv_upload_header_only_is_422(self):
        admin = self._admin_client()
        resp = self._upload_csv(admin, self._CSV_HEADER)
        self.assertEqual(resp.status_code, 422)

    def test_csv_upload_negative_estimate_low_is_422(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,-10,20,EUR\n")
        self.assertEqual(resp.status_code, 422)
        self.assertIn("row 1", resp.json()["detail"])

    def test_csv_upload_zero_estimate_high_is_422(self):
        # Would otherwise score as a bogus 100% "undervalued" bargain.
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,0,0,EUR\n")
        self.assertEqual(resp.status_code, 422)

    def test_csv_upload_estimate_low_above_high_is_422(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,100,50,EUR\n")
        self.assertEqual(resp.status_code, 422)

    def test_csv_upload_non_finite_estimate_is_422(self):
        # float("inf")/float("nan") both succeed as plain float() calls
        # -- must be rejected explicitly, not left to silently poison
        # the score later.
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,10,inf,EUR\n")
        self.assertEqual(resp.status_code, 422)
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,10,nan,EUR\n")
        self.assertEqual(resp.status_code, 422)

    # -- PATCH confirm/reject/rematch -------------------------------------

    def _upload_one_lot(self, client, *, wine="Château Montrose",
                         producer="Château Montrose", vintage=2020,
                         quantity=12, estimate_high=700, currency="CHF",
                         bottle_size="750ml"):
        # bottle_size defaults to a standard bottle -- see
        # _upload_lot_with_size for the SIZE_MISMATCH case, which needs
        # control over this independently of every other field.
        return self._upload_lot_with_size(
            client, bottle_size, wine=wine, producer=producer,
            vintage=vintage, quantity=quantity, estimate_high=estimate_high,
            currency=currency)

    def test_confirm_with_valid_stable_key_matches(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["status"], "matched")
        scan = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()["scan"]
        self.assertEqual(scan["matched_count"], 1)
        self.assertEqual(scan["needs_review_count"], 0)

    def test_confirm_with_unknown_stable_key_is_422(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-does-not-exist"})
        self.assertEqual(resp.status_code, 422)

    def test_confirm_without_stable_key_is_422(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm"})
        self.assertEqual(resp.status_code, 422)

    def test_reject_sets_status_rejected(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "reject"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "rejected")

    def test_rematch_returns_new_candidates_and_stays_needs_review(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin, wine="Nonsense Text")
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "rematch", "wine_raw": "Château Montrose",
                  "producer_raw": "Château Montrose"})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["status"], "needs_review")
        self.assertEqual(body["wine_raw"], "Château Montrose")
        self.assertTrue(body["candidates"])

    def test_rematch_without_any_field_is_422(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "rematch"})
        self.assertEqual(resp.status_code, 422)

    def test_patch_unknown_action_is_422(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        resp = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "nonsense"})
        self.assertEqual(resp.status_code, 422)

    # -- GET detail: ranking/scoring/flags --------------------------------

    def test_confirmed_scorable_lot_lands_in_ranked_with_a_score(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(
            admin, quantity=12, estimate_high=700, currency="CHF")
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(len(detail["ranked"]), 1)
        self.assertEqual(detail["unscored"], [])
        self.assertEqual(detail["review"], [])
        row = detail["ranked"][0]
        self.assertEqual(row["flags"], [])
        self.assertIsNotNone(row["undervalued_score"])
        # Fixture prices [100, 110, 120, 130] -- median of 4 is the
        # average of the middle two (110+120)/2.
        self.assertEqual(row["median_eur"], 115.0)
        # estimate_high=700 CHF, premium_rate=0.1, quantity=12, fx=1.0:
        # (700 * 1.1) / 12 = 64.1666...
        self.assertAlmostEqual(
            row["estimate_high_eur_per_bottle"], 700 * 1.1 / 12, places=4)
        expected_score = (115.0 - 700 * 1.1 / 12) / 115.0
        self.assertAlmostEqual(row["undervalued_score"], expected_score, places=4)

    def test_ranked_sorts_by_undervalued_score_descending_and_excludes_rejected(self):
        admin = self._admin_client()
        header = ("lot_no,wine,producer,vintage,quantity,estimate_low,"
                   "estimate_high,currency,bottle_size\n")
        resp = self._upload_csv(
            admin,
            header
            # Low estimate -> high (best) score.
            + "1,Château Montrose,Château Montrose,2020,12,300,400,EUR,750ml\n"
            # High estimate -> low (worst) score.
            + "2,Château Montrose,Château Montrose,2020,12,800,1000,EUR,750ml\n"
            # Will be rejected -- must never appear in ranked.
            + "3,Château Montrose,Château Montrose,2020,12,500,700,EUR,750ml\n")
        self.assertEqual(resp.status_code, 200, resp.text)
        scan_id = resp.json()["scan"]["id"]
        lots = {lot["lot_no"]: lot["id"] for lot in resp.json()["lots"]}
        for lot_no in ("1", "2", "3"):
            admin.patch(
                f"/v1/admin/catalog-scans/{scan_id}/lots/{lots[lot_no]}",
                json={"action": "confirm", "stable_key": "sk-montrose"})
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lots['3']}",
            json={"action": "reject"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(
            [row["lot_no"] for row in detail["ranked"]], ["1", "2"])
        self.assertGreater(
            detail["ranked"][0]["undervalued_score"],
            detail["ranked"][1]["undervalued_score"])
        self.assertEqual(len(detail["review"]), 1)
        self.assertEqual(detail["review"][0]["lot_no"], "3")
        scan = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()["scan"]
        self.assertEqual(scan["matched_count"], 2)
        self.assertEqual(scan["needs_review_count"], 0)

    def test_size_mismatch_lot_is_unscored(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_lot_with_size(admin, "Magnum")
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(detail["ranked"], [])
        self.assertEqual(len(detail["unscored"]), 1)
        self.assertIn("SIZE_MISMATCH", detail["unscored"][0]["flags"])

    def test_confirmed_mixed_lot_is_unscored_not_ranked(self):
        # A mixed lot (producer_raw=wine_raw=None by catalog_sources'
        # own contract) has no candidates of its own, but an admin can
        # still confirm it against ANY stable_key via manual search --
        # this must never land in ranked, whatever wine it's pinned to.
        admin = self._admin_client()
        fake_lots = [{
            "lot_no": "1", "wine": None, "producer": None, "region": None,
            "vintage": 2020, "quantity": 3, "estimate_low": 500,
            "estimate_high": 700, "currency": "CHF", "bottle_size": "750ml",
            "description": "2x A, 1x B", "mixed_lot": True,
        }]
        with patch("catalog_scan.fetch_open_lots", return_value=(fake_lots, 0)):
            resp = admin.post("/v1/admin/catalog-scans/fetch", json={
                "house": "steinfels", "auction_url_or_id": "999",
                "auction_title": "T", "auction_date": "2026-11-01",
                "premium_rate": 0.1})
        self.assertEqual(resp.status_code, 200, resp.text)
        lot_id = resp.json()["lots"][0]["id"]
        self.assertEqual(resp.json()["lots"][0]["candidates"], [])
        scan_id = resp.json()["scan"]["id"]
        confirm = admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        self.assertEqual(confirm.status_code, 200, confirm.text)
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(detail["ranked"], [])
        self.assertEqual(len(detail["unscored"]), 1)
        self.assertIn("MIXED_LOT", detail["unscored"][0]["flags"])
        self.assertIsNone(detail["unscored"][0]["undervalued_score"])

    def _upload_lot_with_size(self, client, bottle_size, *, wine="Château Montrose",
                               producer="Château Montrose", vintage=2020,
                               quantity=12, estimate_high=700, currency="CHF"):
        header = ("lot_no,wine,producer,vintage,quantity,estimate_low,"
                   "estimate_high,currency,bottle_size\n")
        resp = client.post(
            "/v1/admin/catalog-scans/upload",
            params={
                "house_name": "testhouse", "auction_title": "Test Auction",
                "auction_date": "2026-11-01", "premium_rate": 0.1},
            content=(
                header
                + f"1,{wine},{producer},{vintage},{quantity},500,"
                  f"{estimate_high},{currency},{bottle_size}\n"
            ).encode("utf-8"),
            headers={"content-type": "text/csv"})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        return body["scan"]["id"], body["lots"][0]["id"]

    def test_nv_wine_is_unscored(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin, vintage="")
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(detail["ranked"], [])
        self.assertIn("NV_NOT_SCORABLE", detail["unscored"][0]["flags"])

    def test_unknown_currency_is_fx_unavailable(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin, currency="ZZZ")
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertIn("FX_UNAVAILABLE", detail["unscored"][0]["flags"])

    def test_insufficient_history_is_unscored(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin,
            self._CSV_HEADER
            + "1,Obscure Rare Wine,Obscure Winery,2020,12,10,20,CHF\n")
        lot_id = resp.json()["lots"][0]["id"]
        scan_id = resp.json()["scan"]["id"]
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-rare"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertIn("INSUFFICIENT_DATA", detail["unscored"][0]["flags"])

    def test_needs_review_and_rejected_land_in_review_bucket(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(len(detail["review"]), 1)
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "reject"})
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(len(detail["review"]), 1)
        self.assertEqual(detail["review"][0]["status"], "rejected")

    def test_stable_key_drift_shows_as_unresolved_and_excluded_from_ranked(self):
        admin = self._admin_client()
        scan_id, lot_id = self._upload_one_lot(admin)
        admin.patch(
            f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
            json={"action": "confirm", "stable_key": "sk-montrose"})
        # Simulate a rebuild that changed/removed this wine's stable_key.
        conn = sqlite3.connect(self.price_tmp_path)
        conn.execute("UPDATE wines SET stable_key = 'sk-renamed' WHERE id = 1")
        conn.commit()
        conn.close()
        detail = admin.get(f"/v1/admin/catalog-scans/{scan_id}").json()
        self.assertEqual(detail["ranked"], [])
        self.assertEqual(detail["review"][0]["status"], "unresolved")

    # -- isolation ---------------------------------------------------------

    def test_other_users_scan_is_404_not_403(self):
        # Red/green verified manually (2026-12-21): removing "AND
        # s.user_id = ?" from auth_db.get_catalog_scan turns the GET
        # assertion below red, and separately removing it from
        # get_catalog_scan_lot (its OWN join, not a call into
        # get_catalog_scan) turns the PATCH assertion red on its own --
        # the two isolation checks are independent code paths, both
        # covered here. DELETE goes through delete_catalog_scan, which
        # calls get_catalog_scan internally, so it shares that proof.
        admin1 = self._admin_client("admin1@b.com")
        admin2 = self._second_admin_client("admin2@b.com")
        scan_id, lot_id = self._upload_one_lot(admin1)
        self.assertEqual(
            admin2.get(f"/v1/admin/catalog-scans/{scan_id}").status_code, 404)
        self.assertEqual(
            admin2.patch(
                f"/v1/admin/catalog-scans/{scan_id}/lots/{lot_id}",
                json={"action": "reject"}).status_code,
            404)
        self.assertEqual(
            admin2.delete(f"/v1/admin/catalog-scans/{scan_id}").status_code, 404)

    def test_list_only_shows_own_scans(self):
        admin1 = self._admin_client("admin1@b.com")
        admin2 = self._second_admin_client("admin2@b.com")
        self._upload_one_lot(admin1)
        self.assertEqual(len(admin1.get("/v1/admin/catalog-scans/").json()["scans"]), 1)
        self.assertEqual(len(admin2.get("/v1/admin/catalog-scans/").json()["scans"]), 0)

    # -- delete --------------------------------------------------------

    def test_delete_removes_scan_and_lots(self):
        admin = self._admin_client()
        scan_id, _ = self._upload_one_lot(admin)
        resp = admin.delete(f"/v1/admin/catalog-scans/{scan_id}")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(
            admin.get(f"/v1/admin/catalog-scans/{scan_id}").status_code, 404)

    def test_delete_unknown_scan_is_404(self):
        admin = self._admin_client()
        resp = admin.delete("/v1/admin/catalog-scans/does-not-exist")
        self.assertEqual(resp.status_code, 404)

    # -- fetch / upload-file dispatch (mocked, no real network/PDF) -------

    def test_fetch_unregistered_house_is_400_before_any_network_call(self):
        admin = self._admin_client()
        resp = admin.post("/v1/admin/catalog-scans/fetch", json={
            "house": "not-a-real-house", "auction_url_or_id": "123",
            "auction_title": "T", "auction_date": "2026-11-01",
            "premium_rate": 0.1})
        self.assertEqual(resp.status_code, 400)

    def test_fetch_non_json_content_type_is_422_before_any_network_call(self):
        # Unlike upload-file/upload (both needed an explicit server-side
        # fix, see those tests above), this route needs none: a single
        # Pydantic model parameter with no Form/Query annotation makes
        # FastAPI parse the body as JSON only when Content-Type says so
        # -- a CORS-"simple" Content-Type (here: none at all, and
        # text/plain) hands Pydantic a raw string instead of a dict,
        # which 422s before fetch_open_lots is ever called. That 422
        # (not a silent parse) is what keeps a forged, non-preflighted
        # request from reaching this endpoint at all.
        admin = self._admin_client()
        body = (
            b'{"house":"steinfels","auction_url_or_id":"123",'
            b'"auction_title":"T","auction_date":"2026-11-01",'
            b'"premium_rate":0.1}')
        with patch("catalog_scan.fetch_open_lots") as mocked:
            resp_no_ct = admin.post("/v1/admin/catalog-scans/fetch", content=body)
            resp_text_plain = admin.post(
                "/v1/admin/catalog-scans/fetch", content=body,
                headers={"content-type": "text/plain"})
        self.assertEqual(resp_no_ct.status_code, 422)
        self.assertEqual(resp_text_plain.status_code, 422)
        mocked.assert_not_called()

    def test_fetch_calls_fetch_open_lots_and_stores_result(self):
        admin = self._admin_client()
        fake_lots = [{
            "lot_no": "1", "wine": "Château Montrose",
            "producer": "Château Montrose", "region": None, "vintage": 2020,
            "quantity": 12, "estimate_low": 500, "estimate_high": 700,
            "currency": "CHF", "bottle_size": None, "description": "d",
            "mixed_lot": False,
        }]
        with patch("catalog_scan.fetch_open_lots", return_value=(fake_lots, 0)) as mocked:
            resp = admin.post("/v1/admin/catalog-scans/fetch", json={
                "house": "steinfels", "auction_url_or_id": "999",
                "auction_title": "Steinfels Test", "auction_date": "2026-11-01",
                "premium_rate": 0.1})
        self.assertEqual(resp.status_code, 200, resp.text)
        mocked.assert_called_once_with("steinfels", "999")
        body = resp.json()
        self.assertEqual(body["scan"]["source"], "fetch")
        self.assertEqual(body["scan"]["house_name"], "steinfels")
        self.assertEqual(body["lots"][0]["candidates"][0]["stable_key"], "sk-montrose")

    def test_csv_upload_malformed_auction_date_is_422(self):
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,10,20,EUR\n",
            auction_date="01.11.2026")
        self.assertEqual(resp.status_code, 422)

    def test_csv_upload_calendrically_invalid_auction_date_is_422(self):
        # A shape-valid but impossible date (month 13) -- a plain regex
        # would have accepted this; date.fromisoformat rejects it.
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,10,20,EUR\n",
            auction_date="2026-13-45")
        self.assertEqual(resp.status_code, 422)

    def test_csv_upload_canonicalizes_a_basic_iso_auction_date(self):
        # date.fromisoformat also accepts non-hyphenated "basic" ISO
        # shapes ("20261101") that parse to a real date but are NOT the
        # YYYY-MM-DD shape db.get_fx_rate's string comparison depends
        # on -- the stored/used value must be the canonical form, not
        # whatever shape the client happened to send.
        admin = self._admin_client()
        resp = self._upload_csv(
            admin, self._CSV_HEADER + "1,X,Y,2020,1,10,20,EUR\n",
            auction_date="20261101")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["scan"]["auction_date"], "2026-11-01")

    def test_fetch_malformed_auction_date_is_422_before_any_fetch(self):
        admin = self._admin_client()
        with patch("catalog_scan.fetch_open_lots") as mocked:
            resp = admin.post("/v1/admin/catalog-scans/fetch", json={
                "house": "steinfels", "auction_url_or_id": "999",
                "auction_title": "T", "auction_date": "01.11.2026",
                "premium_rate": 0.1})
        self.assertEqual(resp.status_code, 422)
        mocked.assert_not_called()

    def test_upload_file_malformed_auction_date_is_422_before_reading_file(self):
        admin = self._admin_client()
        resp = self._upload_file(
            admin,
            data={"house": "denzauktionen", "premium_rate": "0.1",
                  "auction_title": "T", "auction_date": "01.11.2026"},
            files={"file": ("x.pdf", b"not a real pdf", "application/pdf")})
        self.assertEqual(resp.status_code, 422)

    def test_upload_file_oversized_file_is_413(self):
        admin = self._admin_client()
        oversized = b"0" * (2 * 1024 * 1024)
        with patch("catalog_scan.MAX_FILE_BYTES", 1024 * 1024):
            resp = self._upload_file(
                admin,
                data={"house": "denzauktionen", "premium_rate": "0.1",
                      "auction_title": "T", "auction_date": "2026-11-01"},
                files={"file": ("x.pdf", oversized, "application/pdf")})
        self.assertEqual(resp.status_code, 413)

    def test_upload_file_unregistered_house_is_400_before_reading_file(self):
        admin = self._admin_client()
        resp = self._upload_file(
            admin,
            data={"house": "not-a-real-house", "premium_rate": "0.1",
                  "auction_title": "T", "auction_date": "2026-11-01"},
            files={"file": ("x.pdf", b"not a real pdf", "application/pdf")})
        self.assertEqual(resp.status_code, 400)

    def test_upload_file_calls_parse_catalog_file_and_stores_result(self):
        admin = self._admin_client()
        fake_lots = [{
            "lot_no": "1", "wine": "Château Montrose",
            "producer": "Château Montrose", "region": None, "vintage": 2020,
            "quantity": 12, "estimate_low": 500, "estimate_high": 700,
            "currency": "CHF", "bottle_size": None, "bottle_size_dl": 7.5,
            "description": "d", "mixed_lot": False,
        }]
        with patch("catalog_scan.parse_catalog_file", return_value=(fake_lots, 2)) as mocked:
            resp = self._upload_file(
                admin,
                data={"house": "denzauktionen", "premium_rate": "0.1",
                      "auction_title": "Denz Test", "auction_date": "2026-11-01"},
                files={"file": ("x.pdf", b"fake pdf bytes", "application/pdf")})
        self.assertEqual(resp.status_code, 200, resp.text)
        mocked.assert_called_once_with("denzauktionen", b"fake pdf bytes")
        body = resp.json()
        self.assertEqual(body["scan"]["skipped_count"], 2)

    def test_upload_file_missing_csrf_header_is_400(self):
        # The whole point of this header is that a forged request
        # (built by an attacker's own script, never by our frontend)
        # has no reason to include it -- this must be rejected before
        # any of the house/date/size checks even run, exactly like a
        # real cross-site attempt would be.
        admin = self._admin_client()
        resp = self._upload_file(
            admin,
            data={"house": "denzauktionen", "premium_rate": "0.1",
                  "auction_title": "T", "auction_date": "2026-11-01"},
            files={"file": ("x.pdf", b"not a real pdf", "application/pdf")},
            headers={"x-requested-with": ""})
        self.assertEqual(resp.status_code, 400)

    def test_upload_file_without_csrf_header_at_all_is_400(self):
        admin = self._admin_client()
        resp = admin.post(
            "/v1/admin/catalog-scans/upload-file",
            data={"house": "denzauktionen", "premium_rate": "0.1",
                  "auction_title": "T", "auction_date": "2026-11-01"},
            files={"file": ("x.pdf", b"not a real pdf", "application/pdf")})
        self.assertEqual(resp.status_code, 400)

    def test_upload_file_preflight_allows_the_configured_frontend_origin(self):
        # The 400 above is what stops a request missing the header; this
        # covers the OTHER half of the defense -- a request that DOES
        # send it becomes CORS non-simple, so the browser preflights it
        # first, and CORSMiddleware (main.py) must actually allow the
        # real frontend's origin through that preflight, or legitimate
        # uploads would never get a chance to reach upload_catalog_file
        # at all.
        client = TestClient(main.app)
        resp = client.options(
            "/v1/admin/catalog-scans/upload-file",
            headers={
                "origin": "http://localhost:5173",
                "access-control-request-method": "POST",
                "access-control-request-headers": "x-requested-with",
            })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.headers.get("access-control-allow-origin"),
            "http://localhost:5173")

    def test_upload_file_preflight_refuses_a_foreign_origin(self):
        # Same preflight, from an origin CORS_ORIGINS never listed --
        # this is the actual CSRF stop for a hostile fetch()/XHR that
        # deliberately adds the header to try to pass the 400 check
        # above: the browser never sends the real POST at all once this
        # preflight comes back without an allow-origin match.
        client = TestClient(main.app)
        resp = client.options(
            "/v1/admin/catalog-scans/upload-file",
            headers={
                "origin": "http://evil.example.com",
                "access-control-request-method": "POST",
                "access-control-request-headers": "x-requested-with",
            })
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("access-control-allow-origin", resp.headers)


if __name__ == "__main__":
    unittest.main()

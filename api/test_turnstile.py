"""Unit tests for turnstile.py's session-gate window and siteverify
call -- mirrors test_tarpit.py's own sliding-window test structure.

Every test that exercises the gate itself patches ``turnstile.ENABLED``
to ``True`` (real deployments enable it via ``TURNSTILE_SECRET_KEY``;
this test process never sets that env var, so the module's own
default is ``False`` -- see its own module docstring on the kill
switch) and resets it in ``tearDown`` so other test files (test_main.py
included) keep seeing the disabled default they rely on."""
import unittest
from unittest import mock

import httpx

import net_identity
import turnstile


class TestSessionGateWindow(unittest.TestCase):
    def setUp(self):
        turnstile._reset_for_tests()  # pylint: disable=protected-access
        self._enabled_patch = mock.patch.object(turnstile, "ENABLED", True)
        self._enabled_patch.start()

    def tearDown(self):
        self._enabled_patch.stop()
        turnstile._reset_for_tests()  # pylint: disable=protected-access

    def test_no_ip_always_allowed(self):
        for i in range(turnstile._FREE_REQUESTS + 5):  # pylint: disable=protected-access
            self.assertTrue(turnstile.check_and_record(None, now=float(i)))

    def test_disabled_always_allowed_regardless_of_count(self):
        with mock.patch.object(turnstile, "ENABLED", False):
            for i in range(turnstile._FREE_REQUESTS + 50):  # pylint: disable=protected-access
                self.assertTrue(turnstile.check_and_record("1.2.3.4", now=float(i)))

    def test_under_free_threshold_allowed(self):
        for i in range(turnstile._FREE_REQUESTS):  # pylint: disable=protected-access
            self.assertTrue(turnstile.check_and_record("1.2.3.4", now=float(i)))

    def test_over_threshold_refused(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            self.assertTrue(turnstile.check_and_record("1.2.3.4", now=float(i)))
        self.assertFalse(turnstile.check_and_record("1.2.3.4", now=float(free)))
        # Still refused -- a refusal doesn't itself get recorded (see
        # check_and_record's own docstring), but the window is still full.
        self.assertFalse(turnstile.check_and_record("1.2.3.4", now=float(free) + 1))

    def test_devices_are_tracked_independently(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record("1.2.3.4", now=float(i))
        self.assertFalse(turnstile.check_and_record("1.2.3.4", now=float(free)))
        # A different device starts from a fresh, empty window.
        self.assertTrue(turnstile.check_and_record("5.6.7.8", now=float(free)))

    def test_a_different_device_in_the_same_subnet_shares_the_subnet_budget(self):
        # `/code-review high` finding (2026-12-26): without a subnet
        # dimension, rotating the device address alone bought an
        # unlimited string of fresh budgets -- same gap ratelimit.py's
        # own device+subnet design exists to close.
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"203.0.113.{(i % 250) + 1}", now=float(i))
        # A brand-new device, but in the SAME /24 -- the subnet budget
        # is already spent, so this is refused despite being a device
        # the window has never seen before.
        self.assertFalse(
            turnstile.check_and_record("203.0.113.250", now=float(free)))

    def test_a_different_subnet_is_unaffected(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"203.0.113.{(i % 250) + 1}", now=float(i))
        self.assertTrue(turnstile.check_and_record("198.51.100.1", now=float(free)))

    def test_clear_resets_only_the_device_not_the_shared_subnet_budget(self):
        # `clear`'s own docstring: wiping out the WHOLE subnet window
        # on a single device's solve would let a rotating scraper buy
        # a fresh budget for the entire subnet with one solve.
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"203.0.113.{(i % 250) + 1}", now=float(i))
        turnstile.clear("203.0.113.1", now=float(free))
        # The device that solved can search again...
        self.assertTrue(turnstile.check_and_record("203.0.113.1", now=float(free) + 1))
        # ...but a DIFFERENT, never-before-seen, never-solved device in
        # the same subnet is still refused -- it holds no exemption of
        # its own, and the shared subnet budget is otherwise untouched
        # by the other device's clear.
        self.assertFalse(
            turnstile.check_and_record("203.0.113.249", now=float(free) + 2))

    def test_clear_lets_the_solving_device_through_even_with_no_prior_subnet_contribution(self):
        # `advisor()` finding (2026-12-26): a device that joins an
        # ALREADY-exhausted subnet has nothing of its own to reclaim
        # from the shared window -- without an explicit exemption, it
        # could solve and still be refused, with no way out until the
        # whole window ages out (up to `_WINDOW_SECONDS` later).
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"203.0.113.{(i % 250) + 1}", now=float(i))
        self.assertFalse(
            turnstile.check_and_record("203.0.113.250", now=float(free)))
        turnstile.clear("203.0.113.250", now=float(free))
        # Must now pass despite never having contributed to the subnet
        # window, and despite the subnet still being fully spent by
        # every other device in it.
        self.assertTrue(
            turnstile.check_and_record("203.0.113.250", now=float(free) + 1))

    def test_subnet_exemption_is_bounded_not_unlimited(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"203.0.113.{(i % 250) + 1}", now=float(i))
        turnstile.clear("203.0.113.250", now=float(free))
        for i in range(free):
            self.assertTrue(turnstile.check_and_record(
                "203.0.113.250", now=float(free) + 1 + i))
        # The exempted device has now made `free` more requests of its
        # own -- bounded, like any other device's budget, not an
        # unlimited bypass.
        self.assertFalse(turnstile.check_and_record(
            "203.0.113.250", now=float(free) + 1 + free))

    def test_ipv6_addresses_in_one_slash_64_share_the_window(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record(f"2001:db8:1234:5678::{i + 1}", now=float(i))
        self.assertFalse(
            turnstile.check_and_record("2001:db8:1234:5678::ffff", now=float(free)))

    def test_window_expiry_resets_the_count(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record("1.2.3.4", now=float(i))
        self.assertFalse(turnstile.check_and_record("1.2.3.4", now=float(free)))
        far_future = turnstile._WINDOW_SECONDS + 1000.0  # pylint: disable=protected-access
        self.assertTrue(turnstile.check_and_record("1.2.3.4", now=far_future))

    def test_clear_resets_the_window_immediately(self):
        free = turnstile._FREE_REQUESTS  # pylint: disable=protected-access
        for i in range(free):
            turnstile.check_and_record("1.2.3.4", now=float(i))
        self.assertFalse(turnstile.check_and_record("1.2.3.4", now=float(free)))
        turnstile.clear("1.2.3.4")
        # Fresh budget right away -- no need to wait out the window.
        self.assertTrue(turnstile.check_and_record("1.2.3.4", now=float(free) + 1))

    def test_clear_is_a_noop_for_an_unknown_or_missing_ip(self):
        turnstile.clear("9.9.9.9")  # never seen before -- must not raise
        turnstile.clear(None)

    def test_sweep_removes_stale_devices_from_the_dict(self):
        turnstile.check_and_record("1.2.3.4", now=0.0)
        self.assertIn(net_identity.device_key("1.2.3.4"),
                      turnstile._requests)  # pylint: disable=protected-access
        far_future = (turnstile._WINDOW_SECONDS  # pylint: disable=protected-access
                      + turnstile._SWEEP_INTERVAL_SECONDS + 1.0)  # pylint: disable=protected-access
        turnstile.check_and_record("5.6.7.8", now=far_future)
        self.assertNotIn(net_identity.device_key("1.2.3.4"),
                          turnstile._requests)  # pylint: disable=protected-access


def _fake_response(status_code, json_body):
    # httpx.Response.raise_for_status() requires a bound `request`
    # regardless of status code (verified directly against this repo's
    # pinned httpx version) -- a Response built by hand (not returned
    # by a real Client call) has none unless given one explicitly.
    return httpx.Response(
        status_code, json=json_body,
        request=httpx.Request("POST", turnstile.SITEVERIFY_URL))


class TestVerifyToken(unittest.IsolatedAsyncioTestCase):
    async def test_success_response_returns_true(self):
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            return _fake_response(200, {"success": True})

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            self.assertTrue(await turnstile.verify_token("tok", "1.2.3.4"))

    async def test_failure_response_returns_false(self):
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            return _fake_response(
                200, {"success": False, "error-codes": ["invalid-input-response"]})

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            self.assertFalse(await turnstile.verify_token("tok", "1.2.3.4"))

    async def test_network_error_propagates(self):
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            raise httpx.ConnectTimeout("timed out")

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            with self.assertRaises(httpx.HTTPError):
                await turnstile.verify_token("tok", "1.2.3.4")

    async def test_http_error_status_propagates(self):
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            return _fake_response(500, {})

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            with self.assertRaises(httpx.HTTPError):
                await turnstile.verify_token("tok", "1.2.3.4")

    async def test_non_json_2xx_body_raises_http_error_not_value_error(self):
        # `/code-review high` finding (2026-12-26): a 200 with a
        # non-JSON body (an HTML outage page, say) must fail CLOSED the
        # same way a non-2xx status does -- never surface as a bare
        # ValueError the route's `except httpx.HTTPError` can't catch.
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            return httpx.Response(
                200, content=b"<html>not json</html>",
                request=httpx.Request("POST", turnstile.SITEVERIFY_URL))

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            with self.assertRaises(httpx.HTTPError):
                await turnstile.verify_token("tok", "1.2.3.4")

    async def test_non_dict_json_2xx_body_raises_http_error(self):
        async def fake_post(self, url, data=None):  # pylint: disable=unused-argument
            return _fake_response(200, ["not", "a", "dict"])

        with mock.patch.object(httpx.AsyncClient, "post", fake_post):
            with self.assertRaises(httpx.HTTPError):
                await turnstile.verify_token("tok", "1.2.3.4")


if __name__ == "__main__":
    unittest.main()

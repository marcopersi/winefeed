"""Unit tests for tarpit.py's sliding-window progressive delay."""
import unittest

import net_identity
import tarpit


class TestTarpit(unittest.TestCase):
    def setUp(self):
        tarpit._reset_for_tests()  # pylint: disable=protected-access

    def test_no_ip_never_delays(self):
        self.assertEqual(tarpit.delay_for(None, now=0.0), 0.0)

    def test_under_free_threshold_no_delay(self):
        for i in range(tarpit._FREE_REQUESTS):  # pylint: disable=protected-access
            self.assertEqual(tarpit.delay_for("1.2.3.4", now=float(i)), 0.0)

    def test_over_threshold_delays_proportionally(self):
        free = tarpit._FREE_REQUESTS  # pylint: disable=protected-access
        # Tight spacing (a few hundred ms total): spreading `free`
        # requests across `free` whole seconds would itself approach
        # the 60s window, and then the two checks below would prune the
        # earliest fill requests out from under this assertion instead
        # of testing the delay formula.
        for i in range(free):
            tarpit.delay_for("1.2.3.4", now=float(i) * 0.01)
        delay_1 = tarpit.delay_for("1.2.3.4", now=float(free) * 0.01)
        delay_2 = tarpit.delay_for("1.2.3.4", now=float(free) * 0.01 + 0.01)
        self.assertGreater(delay_1, 0.0)
        self.assertGreater(delay_2, delay_1)

    def test_delay_is_capped(self):
        for i in range(1000):
            delay = tarpit.delay_for("1.2.3.4", now=float(i) * 0.001)
        self.assertLessEqual(delay, tarpit._MAX_DELAY_SECONDS)  # pylint: disable=protected-access
        self.assertEqual(delay, tarpit._MAX_DELAY_SECONDS)  # pylint: disable=protected-access

    def test_ips_are_tracked_independently(self):
        for i in range(tarpit._FREE_REQUESTS + 5):  # pylint: disable=protected-access
            tarpit.delay_for("1.2.3.4", now=float(i))
        # A different IP starts from zero, unaffected by the first one's count.
        self.assertEqual(tarpit.delay_for("5.6.7.8", now=0.0), 0.0)

    def test_window_expiry_resets_the_count(self):
        for i in range(tarpit._FREE_REQUESTS):  # pylint: disable=protected-access
            tarpit.delay_for("1.2.3.4", now=float(i))
        # Far enough past _WINDOW_SECONDS that every earlier timestamp has
        # aged out -- the next request should see a fresh, empty window.
        far_future = tarpit._WINDOW_SECONDS + 1000.0  # pylint: disable=protected-access
        self.assertEqual(tarpit.delay_for("1.2.3.4", now=far_future), 0.0)

    def test_sweep_removes_stale_ips_from_the_dict(self):
        tarpit.delay_for("1.2.3.4", now=0.0)
        self.assertIn(net_identity.device_key("1.2.3.4"),
                      tarpit._requests)  # pylint: disable=protected-access
        # A second IP's request, far enough later to both exceed the
        # window (so "1.2.3.4" is stale) AND the sweep interval (so the
        # sweep actually runs this call).
        far_future = (tarpit._WINDOW_SECONDS  # pylint: disable=protected-access
                      + tarpit._SWEEP_INTERVAL_SECONDS + 1.0)  # pylint: disable=protected-access
        tarpit.delay_for("5.6.7.8", now=far_future)
        self.assertNotIn(net_identity.device_key("1.2.3.4"),
                          tarpit._requests)  # pylint: disable=protected-access

    def test_sweep_only_runs_once_per_interval(self):
        tarpit.delay_for("1.2.3.4", now=0.0)
        # Just past the window but NOT past the sweep interval yet --
        # "1.2.3.4" is stale but the sweep shouldn't have run.
        just_past_window = tarpit._WINDOW_SECONDS + 1.0  # pylint: disable=protected-access
        tarpit.delay_for("5.6.7.8", now=just_past_window)
        self.assertIn(net_identity.device_key("1.2.3.4"),
                      tarpit._requests)  # pylint: disable=protected-access

    def test_ipv6_addresses_in_one_slash_64_share_the_window(self):
        # Backlog Ticket 2 "Fuzzy-IP/Subnetz-Tracking": address rotation
        # within one /64 must not grant a fresh soft-delay window per
        # address.
        for i in range(tarpit._FREE_REQUESTS):  # pylint: disable=protected-access
            tarpit.delay_for(f"2001:db8:1234:5678::{i + 1}", now=float(i))
        delay = tarpit.delay_for("2001:db8:1234:5678::ffff",
                                  now=float(tarpit._FREE_REQUESTS))  # pylint: disable=protected-access
        self.assertGreater(delay, 0.0)

    def test_ipv4_mapped_ipv6_shares_the_window_with_the_plain_ipv4_form(self):
        for i in range(tarpit._FREE_REQUESTS):  # pylint: disable=protected-access
            tarpit.delay_for("203.0.113.5", now=float(i))
        delay = tarpit.delay_for("::ffff:203.0.113.5",
                                  now=float(tarpit._FREE_REQUESTS))  # pylint: disable=protected-access
        self.assertGreater(delay, 0.0)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for honeypot.py's time-limited device block."""
import unittest

import honeypot
import net_identity


class TestHoneypot(unittest.TestCase):
    def setUp(self):
        honeypot._reset_for_tests()  # pylint: disable=protected-access

    def test_no_ip_is_never_blocked(self):
        honeypot.record_hit(None, now=0.0)
        self.assertFalse(honeypot.is_blocked(None, now=0.0))

    def test_unseen_ip_is_not_blocked(self):
        self.assertFalse(honeypot.is_blocked("1.2.3.4", now=0.0))

    def test_a_single_hit_blocks_immediately(self):
        honeypot.record_hit("1.2.3.4", now=0.0)
        self.assertTrue(honeypot.is_blocked("1.2.3.4", now=0.0))

    def test_record_hit_reports_whether_the_block_is_new(self):
        # `advisor()` finding (2026-12-24): the caller (honeypot.py's
        # own wines_export route) uses this to decide whether to write
        # a honeypot_hits row at all -- a device looping on the bait
        # while already blocked must not re-log on every repeat.
        self.assertTrue(honeypot.record_hit("1.2.3.4", now=0.0))
        self.assertFalse(honeypot.record_hit("1.2.3.4", now=1.0))
        after_expiry = honeypot._BLOCK_DURATION_SECONDS + 1.0  # pylint: disable=protected-access
        self.assertTrue(honeypot.record_hit("1.2.3.4", now=after_expiry))

    def test_record_hit_with_no_ip_reports_no_new_block(self):
        self.assertFalse(honeypot.record_hit(None, now=0.0))

    def test_a_repeat_hit_does_not_extend_the_blocks_expiry(self):
        # Review finding (2026-12-24): resetting the expiry on every
        # repeat hit would let a device that keeps re-visiting the
        # bait (a normal recrawl cycle, or simply retrying) stay
        # blocked indefinitely -- the exact permanent-hard-block
        # outcome this design explicitly rejected (see record_hit's
        # own docstring).
        honeypot.record_hit("1.2.3.4", now=0.0)
        honeypot.record_hit("1.2.3.4", now=100.0)
        honeypot.record_hit("1.2.3.4", now=200.0)
        just_after_the_FIRST_hits_expiry = honeypot._BLOCK_DURATION_SECONDS + 1.0  # pylint: disable=protected-access
        self.assertFalse(honeypot.is_blocked(
            "1.2.3.4", now=just_after_the_FIRST_hits_expiry))

    def test_should_log_reports_whether_this_is_the_first_hit_in_the_window(self):
        # Used by wines_export for a Sec-Fetch-Site: cross-site hit,
        # which is logged but never enforced -- see that function's
        # own docstring. Independent of record_hit/is_blocked.
        self.assertTrue(honeypot._should_log("1.2.3.4", now=0.0))  # pylint: disable=protected-access
        self.assertFalse(honeypot._should_log("1.2.3.4", now=1.0))  # pylint: disable=protected-access
        self.assertFalse(honeypot.is_blocked("1.2.3.4", now=1.0))

    def test_block_expires_after_the_block_duration(self):
        honeypot.record_hit("1.2.3.4", now=0.0)
        just_before = honeypot._BLOCK_DURATION_SECONDS - 1.0  # pylint: disable=protected-access
        self.assertTrue(honeypot.is_blocked("1.2.3.4", now=just_before))
        just_after = honeypot._BLOCK_DURATION_SECONDS + 1.0  # pylint: disable=protected-access
        self.assertFalse(honeypot.is_blocked("1.2.3.4", now=just_after))

    def test_devices_are_tracked_independently(self):
        honeypot.record_hit("1.2.3.4", now=0.0)
        self.assertFalse(honeypot.is_blocked("5.6.7.8", now=0.0))

    def test_ipv4_mapped_ipv6_shares_the_block_with_the_plain_ipv4_form(self):
        honeypot.record_hit("203.0.113.5", now=0.0)
        self.assertTrue(honeypot.is_blocked("::ffff:203.0.113.5", now=0.0))

    def test_sweep_removes_expired_entries_from_the_dict(self):
        honeypot.record_hit("1.2.3.4", now=0.0)
        self.assertIn(net_identity.device_key("1.2.3.4"),
                      honeypot._blocked_until)  # pylint: disable=protected-access
        far_future = (honeypot._BLOCK_DURATION_SECONDS  # pylint: disable=protected-access
                      + honeypot._SWEEP_INTERVAL_SECONDS + 1.0)  # pylint: disable=protected-access
        honeypot.record_hit("5.6.7.8", now=far_future)
        self.assertNotIn(net_identity.device_key("1.2.3.4"),
                          honeypot._blocked_until)  # pylint: disable=protected-access

    def test_cap_evicts_the_soonest_to_expire_entry_not_the_newest(self):
        # Same reasoning/shape as visitor_tracker.py's own
        # test_cap_evicts_the_least_recently_seen_ip_not_the_newest:
        # all within one window (no sweep fires), the cap must still
        # hold, evicting the oldest/soonest-expiring entry, not an
        # arbitrary one and not refusing the new one.
        max_tracked = honeypot._MAX_TRACKED  # pylint: disable=protected-access
        for i in range(max_tracked):
            honeypot.record_hit(f"10.0.0.{i}", now=1000.0)
        self.assertEqual(len(honeypot._blocked_until), max_tracked)  # pylint: disable=protected-access
        honeypot.record_hit("10.0.0.new", now=1000.0)
        self.assertEqual(len(honeypot._blocked_until), max_tracked)  # pylint: disable=protected-access
        self.assertNotIn(net_identity.device_key("10.0.0.0"),
                          honeypot._blocked_until)  # pylint: disable=protected-access
        self.assertIn(net_identity.device_key("10.0.0.new"),
                      honeypot._blocked_until)  # pylint: disable=protected-access


if __name__ == "__main__":
    unittest.main()

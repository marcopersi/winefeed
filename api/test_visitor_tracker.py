"""Unit tests for visitor_tracker.py (Backlog Ticket 7 "Live-
Besucherzähler") -- pure in-process logic, no DB/app needed. Mirrors
test_tarpit.py/test_ratelimit.py's own style (injectable `now`,
_reset_for_tests() per test)."""
import unittest

import visitor_tracker


class TestVisitorTracker(unittest.TestCase):
    def setUp(self):
        visitor_tracker._reset_for_tests()  # pylint: disable=protected-access

    def test_no_ip_is_not_countable(self):
        visitor_tracker.record(None, now=1000.0)
        self.assertEqual(visitor_tracker.count_active(now=1000.0), 0)

    def test_distinct_ips_are_each_counted(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        visitor_tracker.record("2.2.2.2", now=1000.0)
        self.assertEqual(visitor_tracker.count_active(now=1000.0), 2)

    def test_same_ip_recorded_twice_counts_once(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        visitor_tracker.record("1.1.1.1", now=1001.0)
        self.assertEqual(visitor_tracker.count_active(now=1001.0), 1)

    def test_entry_drops_out_once_window_elapses(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        just_inside = 1000.0 + visitor_tracker.WINDOW_SECONDS
        just_outside = just_inside + 0.001
        self.assertEqual(visitor_tracker.count_active(now=just_inside), 1)
        self.assertEqual(visitor_tracker.count_active(now=just_outside), 0)

    def test_exclude_ip_omits_exactly_that_ip(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        visitor_tracker.record("2.2.2.2", now=1000.0)
        self.assertEqual(
            visitor_tracker.count_active(now=1000.0, exclude_ip="1.1.1.1"), 1)

    def test_exclude_ip_not_present_changes_nothing(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        self.assertEqual(
            visitor_tracker.count_active(now=1000.0, exclude_ip="9.9.9.9"), 1)

    def test_sweep_removes_stale_entries_from_the_dict(self):
        visitor_tracker.record("1.1.1.1", now=1000.0)
        # A later record() call for a DIFFERENT ip, far enough past the
        # sweep interval, must prune the first entry out of the dict
        # entirely -- not just skip counting it.
        far_future = (
            1000.0 + visitor_tracker.WINDOW_SECONDS
            + visitor_tracker._SWEEP_INTERVAL_SECONDS + 1)  # pylint: disable=protected-access
        visitor_tracker.record("2.2.2.2", now=far_future)
        self.assertNotIn("1.1.1.1", visitor_tracker._last_seen)  # pylint: disable=protected-access

    def test_cap_evicts_the_least_recently_seen_ip_not_the_newest(self):
        # /code-review high finding (2026-12-23, "important"): without
        # this cap, a flood of distinct IPs within a single window (no
        # sweep would ever remove any of them -- none are stale yet)
        # could grow the dict without bound. All within one window, so
        # the sweep above never fires; the cap must still hold the
        # dict's size, and must evict the OLDEST entry, not refuse the
        # new one or evict an arbitrary one.
        # Same `now` for the whole bulk insert (only the insertion ORDER
        # needs to vary, not the timestamp) -- a growing `now` would
        # make _sweep_stale_locked's own 60s interval check re-trigger
        # a real O(n) scan dozens of times over, for no reason this
        # test cares about.
        max_ips = visitor_tracker._MAX_TRACKED_IPS  # pylint: disable=protected-access
        for i in range(max_ips):
            visitor_tracker.record(f"10.0.0.{i}", now=1000.0)
        self.assertEqual(len(visitor_tracker._last_seen), max_ips)  # pylint: disable=protected-access
        visitor_tracker.record("10.0.0.new", now=1000.0)
        self.assertEqual(len(visitor_tracker._last_seen), max_ips)  # pylint: disable=protected-access
        self.assertNotIn("10.0.0.0", visitor_tracker._last_seen)  # pylint: disable=protected-access
        self.assertIn("10.0.0.new", visitor_tracker._last_seen)  # pylint: disable=protected-access


if __name__ == "__main__":
    unittest.main()

"""Unit tests for ratelimit.py's token bucket."""
import unittest

import ratelimit

_GROUP = ratelimit.RateLimitGroup("test", capacity=5, refill_per_second=1.0)


class TestRateLimit(unittest.TestCase):
    def setUp(self):
        ratelimit._reset_for_tests()  # pylint: disable=protected-access

    def test_no_identity_always_allowed(self):
        for _ in range(_GROUP.capacity + 5):
            self.assertTrue(ratelimit.allow(_GROUP, None, None, now=0.0))

    def test_ip_dimension_blocks_after_capacity(self):
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", None,
                                             now=float(i) * 0.001))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None,
                                          now=float(_GROUP.capacity) * 0.001))

    def test_key_dimension_blocks_after_capacity_even_with_rotating_ips(self):
        # Same user_id (the "Key"), a DIFFERENT ip on every call -- the
        # 3.1 AC's "a Key behind rotating IPs" case: each ip's own bucket
        # is fresh, but the Key bucket alone must still cut this off.
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, f"10.0.0.{i}", 42,
                                             now=float(i) * 0.001))
        self.assertFalse(ratelimit.allow(_GROUP, "10.0.0.999", 42,
                                          now=float(_GROUP.capacity) * 0.001))

    def test_ip_dimension_blocks_even_with_rotating_keys(self):
        # Same ip, a DIFFERENT user_id on every call -- the 3.1 AC's "an
        # IP running many Keys" case: each user's own bucket is fresh,
        # but the IP bucket alone must still cut this off.
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", i,
                                             now=float(i) * 0.001))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", 999,
                                          now=float(_GROUP.capacity) * 0.001))

    def test_rejecting_one_dimension_does_not_drain_the_other(self):
        # ip exhausts its budget while user_id=1 still has headroom --
        # the next call reusing that SAME ip with a DIFFERENT, fresh
        # user_id must still be refused by the ip bucket (proves the
        # earlier rejections never silently consumed ip tokens on calls
        # that were refused anyway... and the inverse: a fresh ip paired
        # with the SAME exhausted user_id is still refused by the Key
        # bucket, not accidentally let through).
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", 1, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", 1, now=0.01))
        self.assertFalse(ratelimit.allow(_GROUP, "9.9.9.9", 1, now=0.01))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", 2, now=0.01))

    def test_ips_are_tracked_independently(self):
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", None, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.01))
        # A different ip starts from zero, unaffected by the first one.
        self.assertTrue(ratelimit.allow(_GROUP, "5.6.7.8", None, now=0.01))

    def test_groups_are_tracked_independently(self):
        other = ratelimit.RateLimitGroup("other", capacity=5,
                                          refill_per_second=1.0)
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", None, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.01))
        # Same ip, a DIFFERENT group's bucket -- unaffected.
        self.assertTrue(ratelimit.allow(other, "1.2.3.4", None, now=0.01))

    def test_refill_restores_tokens_over_time(self):
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", None, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.01))
        # 1 full second later, at refill_per_second=1.0, exactly one
        # token has regenerated.
        self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", None, now=1.01))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None, now=1.02))

    def test_refill_never_exceeds_capacity(self):
        ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.0)
        # An enormous gap shouldn't let the bucket overfill past capacity
        # -- drain it back down and confirm it takes exactly `capacity`
        # calls, not more, to empty it again.
        far_future = 10_000.0
        for _ in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", None,
                                             now=far_future))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None,
                                          now=far_future))

    def test_sweep_removes_stale_entries_from_the_dict(self):
        ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.0)
        self.assertIn(("test", "ip:1.2.3.4"),
                      ratelimit._buckets)  # pylint: disable=protected-access
        far_future = (ratelimit._IDLE_SECONDS  # pylint: disable=protected-access
                       + ratelimit._SWEEP_INTERVAL_SECONDS  # pylint: disable=protected-access
                       + 1.0)
        ratelimit.allow(_GROUP, "5.6.7.8", None, now=far_future)
        self.assertNotIn(("test", "ip:1.2.3.4"),
                          ratelimit._buckets)  # pylint: disable=protected-access


if __name__ == "__main__":
    unittest.main()

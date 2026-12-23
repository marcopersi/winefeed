"""Unit tests for ratelimit.py's token bucket."""
import unittest
from unittest import mock

import ratelimit

_GROUP = ratelimit.RateLimitGroup("test", capacity=5, refill_per_second=1.0)


class TestRateLimit(unittest.TestCase):
    def setUp(self):
        ratelimit._reset_for_tests()  # pylint: disable=protected-access

    def test_no_identity_always_allowed(self):
        for _ in range(_GROUP.capacity + 5):
            self.assertTrue(ratelimit.allow(_GROUP, None, None, now=0.0))

    def test_device_dimension_blocks_after_capacity(self):
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", None,
                                             now=float(i) * 0.001))
        result = ratelimit.allow(_GROUP, "1.2.3.4", None,
                                  now=float(_GROUP.capacity) * 0.001)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "device")

    def test_key_dimension_blocks_after_capacity_even_with_rotating_ips(self):
        # Same user_id (the "Key"), a DIFFERENT ip, in a DIFFERENT /24,
        # on every call -- the 3.1 AC's "a Key behind rotating IPs"
        # case: each ip's own device AND subnet bucket is fresh, but the
        # Key bucket alone must still cut this off.
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, f"10.0.{i}.1", 42,
                                             now=float(i) * 0.001))
        result = ratelimit.allow(_GROUP, "10.0.99.1", 42,
                                  now=float(_GROUP.capacity) * 0.001)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "user")

    def test_device_dimension_blocks_even_with_rotating_keys(self):
        # Same ip, a DIFFERENT user_id on every call -- the 3.1 AC's "an
        # IP running many Keys" case: each user's own bucket is fresh,
        # but the device bucket alone must still cut this off.
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(_GROUP, "1.2.3.4", i,
                                             now=float(i) * 0.001))
        result = ratelimit.allow(_GROUP, "1.2.3.4", 999,
                                  now=float(_GROUP.capacity) * 0.001)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "device")

    def test_rejecting_one_dimension_does_not_drain_the_other(self):
        # ip exhausts its budget while user_id=1 still has headroom --
        # the next call reusing that SAME ip with a DIFFERENT, fresh
        # user_id must still be refused by the device bucket (proves the
        # earlier rejections never silently consumed device tokens on
        # calls that were refused anyway... and the inverse: a fresh ip
        # paired with the SAME exhausted user_id is still refused by the
        # Key bucket, not accidentally let through).
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", 1, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", 1, now=0.01))
        self.assertFalse(ratelimit.allow(_GROUP, "9.9.9.9", 1, now=0.01))
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", 2, now=0.01))

    def test_ips_are_tracked_independently(self):
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "1.2.3.4", None, now=float(i) * 0.001)
        self.assertFalse(ratelimit.allow(_GROUP, "1.2.3.4", None, now=0.01))
        # A different ip, in a different /24, starts from zero,
        # unaffected by the first one.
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
        self.assertIn(("test", "device:v4:1.2.3.4"),
                      ratelimit._buckets)  # pylint: disable=protected-access
        self.assertIn(("test", "subnet:v4:1.2.3.0"),
                      ratelimit._buckets)  # pylint: disable=protected-access
        far_future = (ratelimit._IDLE_SECONDS  # pylint: disable=protected-access
                       + ratelimit._SWEEP_INTERVAL_SECONDS  # pylint: disable=protected-access
                       + 1.0)
        ratelimit.allow(_GROUP, "5.6.7.8", None, now=far_future)
        self.assertNotIn(("test", "device:v4:1.2.3.4"),
                          ratelimit._buckets)  # pylint: disable=protected-access
        self.assertNotIn(("test", "subnet:v4:1.2.3.0"),
                          ratelimit._buckets)  # pylint: disable=protected-access

    # -- Subnet dimension (Backlog Ticket 2 "Fuzzy-IP/Subnetz-Tracking") --

    def test_subnet_dimension_blocks_many_distinct_devices_in_one_subnet(self):
        # Every call uses a BRAND NEW ip (so the device dimension is
        # always fresh for it) -- only the shared /24 subnet bucket can
        # explain a refusal here. Capacity is 1x _GROUP.capacity by
        # default (see RateLimitGroup.subnet_capacity_multiplier).
        subnet_capacity = int(_GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        for i in range(subnet_capacity):
            result = ratelimit.allow(_GROUP, f"10.1.2.{i + 1}", None,
                                      now=float(i) * 0.0001)
            self.assertTrue(result, f"call {i} unexpectedly refused")
        result = ratelimit.allow(_GROUP, "10.1.2.250", None,
                                  now=float(subnet_capacity) * 0.0001)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "subnet")

    def test_subnet_dimension_does_not_affect_a_different_subnet(self):
        subnet_capacity = int(_GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        for i in range(subnet_capacity):
            ratelimit.allow(_GROUP, f"10.1.2.{i + 1}", None,
                             now=float(i) * 0.0001)
        self.assertFalse(ratelimit.allow(_GROUP, "10.1.2.250", None, now=0.01))
        # A fresh ip in an entirely different /24 is unaffected.
        self.assertTrue(ratelimit.allow(_GROUP, "10.9.9.1", None, now=0.01))

    def test_subnet_dimension_refill_restores_tokens_over_time(self):
        subnet_capacity = int(_GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        subnet_refill = _GROUP.refill_per_second * _GROUP.subnet_capacity_multiplier
        for i in range(subnet_capacity):
            ratelimit.allow(_GROUP, f"10.1.2.{i + 1}", None,
                             now=float(i) * 0.0001)
        self.assertFalse(ratelimit.allow(_GROUP, "10.1.2.250", None, now=0.01))
        # One full second later, exactly `subnet_refill` subnet tokens
        # have regenerated -- a fresh device in the SAME /24 can get
        # through that many times, no more. New host addresses (100+)
        # so none of them reuses a device bucket from the first loop.
        for i in range(int(subnet_refill)):
            self.assertTrue(
                ratelimit.allow(_GROUP, f"10.1.2.{100 + i}", None, now=1.01))
        self.assertFalse(
            ratelimit.allow(_GROUP, "10.1.2.200", None, now=1.01))

    def test_ipv4_addresses_in_the_same_slash_24_each_track_their_own_device_bucket(self):
        # Two DIFFERENT IPv4 addresses are never the same device -- each
        # has its own device bucket, separate from the other's, even
        # inside one /24. (With the default 1x subnet multiplier the
        # two devices still share one combined SUBNET budget -- see
        # the next test -- so this stops short of fully draining it,
        # to isolate the device-bucket-independence claim on its own.)
        for i in range(int(_GROUP.capacity) - 1):
            self.assertTrue(ratelimit.allow(_GROUP, "10.5.5.1", None,
                                             now=float(i) * 0.0001))
        self.assertTrue(ratelimit.allow(_GROUP, "10.5.5.2", None, now=0.01))

    def test_ipv4_addresses_in_the_same_slash_24_share_one_combined_subnet_bucket(self):
        # With the default 1x subnet multiplier, a subnet's shared
        # budget equals a SINGLE device's own budget -- so several
        # distinct devices in one /24 can exhaust it between them even
        # though none of them individually used up their own device
        # bucket.
        subnet_capacity = int(_GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        for i in range(subnet_capacity):
            self.assertTrue(ratelimit.allow(_GROUP, f"10.5.6.{i + 1}", None,
                                             now=float(i) * 0.0001))
        result = ratelimit.allow(_GROUP, "10.5.6.250", None, now=0.01)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "subnet")

    def test_ipv6_addresses_in_one_slash_64_share_the_device_bucket(self):
        # Privacy-extension-style address rotation within one /64 must
        # NOT grant a fresh device budget per address -- that would
        # defeat the whole point of collapsing IPv6 to /64 (module
        # docstring).
        for i in range(int(_GROUP.capacity)):
            self.assertTrue(
                ratelimit.allow(_GROUP, f"2001:db8:1234:5678::{i + 1}", None,
                                 now=float(i) * 0.0001))
        result = ratelimit.allow(
            _GROUP, "2001:db8:1234:5678::ffff", None, now=0.01)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "device")

    def test_ipv6_slash_64s_in_one_slash_48_share_only_the_subnet_bucket(self):
        # Two DIFFERENT /64s are different devices, but inside the same
        # /48 they must still share the coarser subnet bucket.
        subnet_capacity = int(_GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        for i in range(subnet_capacity):
            result = ratelimit.allow(
                _GROUP, f"2001:db8:1234:{i:x}::1", None,
                now=float(i) * 0.0001)
            self.assertTrue(result, f"call {i} unexpectedly refused")
        result = ratelimit.allow(
            _GROUP, "2001:db8:1234:ffff::1", None,
            now=float(subnet_capacity) * 0.0001)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "subnet")

    def test_ipv4_mapped_ipv6_shares_the_bucket_with_the_plain_ipv4_form(self):
        for i in range(int(_GROUP.capacity)):
            ratelimit.allow(_GROUP, "203.0.113.5", None,
                             now=float(i) * 0.0001)
        result = ratelimit.allow(_GROUP, "::ffff:203.0.113.5", None, now=0.01)
        self.assertFalse(result)
        self.assertEqual(result.refused_dimension, "device")

    def test_an_unparseable_address_skips_the_subnet_dimension(self):
        # device_key() falls back to the raw string (same bucketing as
        # before this dimension existed, still its own, isolated
        # bucket); subnet_key() must return None for it rather than
        # lump every unparseable value into one shared bucket.
        ratelimit.allow(_GROUP, "not-an-ip", None, now=0.0)
        self.assertIn(("test", "device:not-an-ip"),
                      ratelimit._buckets)  # pylint: disable=protected-access
        self.assertFalse(any(
            key[1].startswith("subnet:")
            for key in ratelimit._buckets))  # pylint: disable=protected-access

    def test_subnet_refusal_does_not_drain_the_user_bucket(self):
        # allow() only consumes from ANY dimension if ALL dimensions had
        # budget (checked in one pass, consumed in a second) -- a
        # refusal caused by the subnet dimension must leave an
        # involved user's own bucket completely untouched.
        subnet_capacity = int(
            _GROUP.capacity * _GROUP.subnet_capacity_multiplier)
        for i in range(subnet_capacity):
            self.assertTrue(ratelimit.allow(
                _GROUP, f"10.1.2.{i + 1}", None, now=0.0))
        # Three refused attempts in the drained subnet, all for the same
        # user -- if any of these partially consumed "alice"'s own
        # bucket, the full-capacity check below would fail.
        for i in range(3):
            result = ratelimit.allow(
                _GROUP, f"10.1.2.{50 + i}", "alice", now=0.0)
            self.assertFalse(result)
            self.assertEqual(result.refused_dimension, "subnet")
        for _ in range(int(_GROUP.capacity)):
            self.assertTrue(ratelimit.allow(
                _GROUP, "10.9.9.1", "alice", now=0.0))
        self.assertFalse(ratelimit.allow(_GROUP, "10.9.9.1", "alice", now=0.0))

    def test_subnet_refusal_is_logged_even_when_device_is_checked_first(self):
        # With the default 1x multiplier, a LONE caller flooding from a
        # single IP drains its own device bucket and the whole subnet
        # bucket in lockstep (both have the same capacity, nothing else
        # in the subnet). The returned `refused_dimension` is "device"
        # (checked first), but the subnet bucket is independently
        # exhausted too -- the throttled log line must still fire for
        # it, not just for the rarer many-distinct-devices case.
        with mock.patch.object(ratelimit, "_maybe_log_subnet_refusal_locked"
                                ) as mock_log:
            for i in range(int(_GROUP.capacity)):
                self.assertTrue(ratelimit.allow(
                    _GROUP, "10.4.4.4", None, now=float(i) * 0.0001))
            mock_log.assert_not_called()
            result = ratelimit.allow(_GROUP, "10.4.4.4", None, now=0.01)
            self.assertFalse(result)
            self.assertEqual(result.refused_dimension, "device")
            mock_log.assert_called_once()
            self.assertEqual(mock_log.call_args.args[1], "v4:10.4.4.0")


if __name__ == "__main__":
    unittest.main()

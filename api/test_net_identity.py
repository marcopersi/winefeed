"""Unit tests for net_identity.py's device_key/subnet_key derivation."""
import unittest

import net_identity


class TestDeviceKey(unittest.TestCase):
    def test_ipv4_passes_through(self):
        self.assertEqual(net_identity.device_key("192.168.1.5"),
                          "v4:192.168.1.5")

    def test_ipv6_collapses_to_slash_64(self):
        self.assertEqual(
            net_identity.device_key("2001:db8:1234:5678::1"),
            net_identity.device_key("2001:db8:1234:5678::2"))

    def test_different_ipv6_slash_64s_differ(self):
        self.assertNotEqual(
            net_identity.device_key("2001:db8:1234:5678::1"),
            net_identity.device_key("2001:db8:1234:5679::1"))

    def test_ipv4_mapped_ipv6_unwraps_to_plain_ipv4(self):
        self.assertEqual(net_identity.device_key("::ffff:203.0.113.42"),
                          net_identity.device_key("203.0.113.42"))

    def test_ipv4_mapped_ipv6_is_case_insensitive(self):
        self.assertEqual(net_identity.device_key("::FFFF:203.0.113.42"),
                          net_identity.device_key("203.0.113.42"))

    def test_unparseable_falls_back_to_the_raw_string(self):
        self.assertEqual(net_identity.device_key("not-an-ip"), "not-an-ip")


class TestSubnetKey(unittest.TestCase):
    def test_ipv4_collapses_to_slash_24(self):
        self.assertEqual(
            net_identity.subnet_key("192.168.1.5"),
            net_identity.subnet_key("192.168.1.250"))

    def test_different_ipv4_slash_24s_differ(self):
        self.assertNotEqual(
            net_identity.subnet_key("192.168.1.5"),
            net_identity.subnet_key("192.168.2.5"))

    def test_ipv6_collapses_to_slash_48(self):
        self.assertEqual(
            net_identity.subnet_key("2001:db8:1234:5678::1"),
            net_identity.subnet_key("2001:db8:1234:ffff::1"))

    def test_different_ipv6_slash_48s_differ(self):
        self.assertNotEqual(
            net_identity.subnet_key("2001:db8:1234::1"),
            net_identity.subnet_key("2001:db8:1235::1"))

    def test_ipv4_mapped_ipv6_unwraps_to_plain_ipv4_subnet(self):
        self.assertEqual(net_identity.subnet_key("::ffff:203.0.113.42"),
                          net_identity.subnet_key("203.0.113.1"))

    def test_unparseable_returns_none(self):
        self.assertIsNone(net_identity.subnet_key("not-an-ip"))


if __name__ == "__main__":
    unittest.main()

import datetime
import unittest

from ingest.fetchers._auction_mobility import (
    cutoff_from_days, page_entirely_before_cutoff)


class CutoffFromDaysTest(unittest.TestCase):
    def test_none_or_zero_is_unbounded(self):
        self.assertIsNone(cutoff_from_days(None))
        self.assertIsNone(cutoff_from_days(0))

    def test_returns_a_datetime_n_days_in_the_past(self):
        cutoff = cutoff_from_days(60)
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertLess(abs((now - cutoff).total_seconds() - 60 * 86400), 5)


class PageEntirelyBeforeCutoffTest(unittest.TestCase):
    def test_unbounded_cutoff_never_stops_pagination(self):
        old = [{"time_start": "2000-01-01T00:00:00Z"}]
        self.assertFalse(page_entirely_before_cutoff(old, None))

    def test_true_when_every_entry_is_older_than_cutoff(self):
        cutoff = cutoff_from_days(60)
        old = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        entries = [{"time_start": old}, {"time_start": old}]
        self.assertTrue(page_entirely_before_cutoff(entries, cutoff))

    def test_false_when_any_entry_is_within_cutoff(self):
        cutoff = cutoff_from_days(60)
        old = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = (datetime.datetime.now(datetime.timezone.utc)
                 - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        entries = [{"time_start": old}, {"time_start": recent}]
        self.assertFalse(page_entirely_before_cutoff(entries, cutoff))

    def test_fails_safe_towards_continuing_when_every_entry_is_unparseable(self):
        # Review-aligned design choice (see the function's own docstring):
        # an empty/all-unparseable page must not be treated as "entirely
        # before cutoff", since that would stop pagination early and
        # silently miss whatever real auctions are on later pages.
        cutoff = cutoff_from_days(60)
        entries = [{"time_start": None}, {"time_start": "not-a-date"}]
        self.assertFalse(page_entirely_before_cutoff(entries, cutoff))

    def test_false_for_an_empty_page(self):
        cutoff = cutoff_from_days(60)
        self.assertFalse(page_entirely_before_cutoff([], cutoff))


if __name__ == "__main__":
    unittest.main()

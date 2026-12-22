"""Transient orbit-feed failures retry; policy and content failures do not."""

from __future__ import annotations

import unittest

from strands_orbits import FeedRejected, fetch_with_retry


class FakeFetcher:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def fetch(self, url):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FetchRetryTest(unittest.TestCase):
    def test_timeouts_retry_with_telemetry_and_backoff(self):
        error = FeedRejected("secure transport failed", host="celestrak.org")
        fetcher = FakeFetcher([error, error, "fresh-tle"])
        retries = []
        sleeps = []
        result = fetch_with_retry(
            fetcher,
            "https://celestrak.org/NORAD/elements/gp.php?CATNR=43013&FORMAT=2le",
            attempts=3,
            delay_seconds=0.5,
            backoff=2.0,
            sleep=sleeps.append,
            on_retry=lambda attempt, total, delay, exc: retries.append((attempt, total, delay, exc.reason)),
        )
        self.assertEqual(result, "fresh-tle")
        self.assertEqual(fetcher.calls, 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(retries, [(1, 3, 0.5, "secure transport failed"),
                                   (2, 3, 1.0, "secure transport failed")])

    def test_policy_rejection_is_not_retried(self):
        error = FeedRejected("source is not recognized and allowed", host="example.com")
        fetcher = FakeFetcher([error])
        sleeps = []
        with self.assertRaises(FeedRejected):
            fetch_with_retry(fetcher, "https://example.com/tle", sleep=sleeps.append)
        self.assertEqual(fetcher.calls, 1)
        self.assertEqual(sleeps, [])

    def test_final_transient_failure_is_raised_after_the_cap(self):
        error = FeedRejected("DNS resolution failed", host="celestrak.org")
        fetcher = FakeFetcher([error, error, error])
        with self.assertRaises(FeedRejected):
            fetch_with_retry(fetcher, "https://celestrak.org/x", attempts=3, sleep=lambda _seconds: None)
        self.assertEqual(fetcher.calls, 3)


if __name__ == "__main__":
    unittest.main()

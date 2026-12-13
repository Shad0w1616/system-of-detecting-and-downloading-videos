"""Deterministic unit checks for section 20."""
import threading
import unittest
from unittest.mock import patch
from .media import extract
from .throttle import retry_delay, Throttle


class Section20UnitTests(unittest.TestCase):
    def test_retry_backoff_cap_jitter_and_retry_after(self):
        with patch('agent.throttle.random.uniform', return_value=.5):
            self.assertEqual([retry_delay(n) for n in range(8)],
                             [1.5, 2.5, 4.5, 8.5, 16.5, 32.5, 60.5, 60.5])
            self.assertEqual(retry_delay(1, '90'), 90)
            for invalid in ('bad', '-1', 'nan', 'inf'):
                self.assertEqual(retry_delay(1, invalid), 2.5)

    def test_title_normalization_and_length_bound(self):
        title, _ = extract('<title>  A &amp; B  </title><script>{"contentUrl":"/x.m3u8"}</script>', 'https://example.org/1')
        self.assertEqual(title, 'A & B')
        title, _ = extract('<title>' + 'x' * 2000 + '</title><script>{"contentUrl":"/x.m3u8"}</script>', 'https://example.org/1')
        self.assertEqual(len(title), 1000)

    def test_rate_limit_penalty_recovers_after_successes(self):
        limiter = Throttle(threading.Event(), {'page': 10, 'media': 10})
        with patch('agent.throttle.time.monotonic', return_value=100), patch('agent.throttle.random.uniform', return_value=0):
            limiter.feedback(429, '10')
            self.assertEqual(limiter.penalty, 2)
            self.assertEqual(limiter.cooldown, 110)
            for _ in range(20):
                limiter.feedback(200)
            self.assertEqual(limiter.penalty, 1)

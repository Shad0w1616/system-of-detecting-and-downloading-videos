"""Cooperative request admission, shared by page and media requests."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import random
import threading
import time
from urllib.error import HTTPError, URLError


def retry_delay(attempt, retry_after=None, now=None):
    delay = min(60, 2 ** min(attempt, 6)) + random.uniform(0, 1)
    if retry_after:
        try:
            seconds = float(retry_after)
        except (ValueError, TypeError):
            try:
                value = parsedate_to_datetime(retry_after)
                seconds = (value - (now or datetime.now(timezone.utc))).total_seconds()
            except (ValueError, TypeError, OverflowError):
                seconds = 0
        if math.isfinite(seconds):
            delay = max(delay, seconds)
    return delay


class Throttle:
    def __init__(self, stop, rates, api=None, chunk=None):
        self.stop, self.rates, self.api, self.chunk = stop, rates, api, chunk
        self.lock = threading.Lock()
        self.next_at = {'page': 0, 'media': 0}
        self.cooldown = 0
        self.penalty = 1
        self.successes = 0

    def wait(self, seconds, cancel=None):
        deadline = time.monotonic() + max(0, seconds)
        while True:
            if self.stop.is_set() or (cancel is not None and cancel.is_set()):
                from .media import Cancelled
                raise Cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.stop.wait(min(remaining, .25))

    def acquire(self, kind, cancel=None):
        while True:
            self.wait(0, cancel)
            with self.lock:
                now = time.monotonic()
                delay = max(self.cooldown, self.next_at[kind]) - now
                if delay <= 0:
                    self.next_at[kind] = now + self.penalty / self.rates[kind]
            if delay > 0:
                self.wait(min(delay, 1), cancel)
                continue
            if self.api is None:
                return
            try:
                answer = self.api.post('permit', {'chunk_id': self.chunk['id'], 'attempt': self.chunk['attempt']})
                if answer['allowed']:
                    return
                self.wait(answer['wait_seconds'] + random.uniform(0, .05), cancel)
            except HTTPError as exc:
                if exc.code in (400, 401, 403, 404, 409):
                    self.stop.set()
                self.wait(1, cancel)
            except (URLError, OSError):
                # No coordinator admission means no external request.
                self.wait(1, cancel)

    def feedback(self, status, retry_after=None):
        if status == 429 or 500 <= status <= 599:
            with self.lock:
                self.penalty = min(32, self.penalty * 2)
                self.successes = 0
                delay = retry_delay(int(math.log2(self.penalty)), retry_after)
                self.cooldown = max(self.cooldown, time.monotonic() + delay)
            if self.api:
                try:
                    self.api.post('permit', {'chunk_id': self.chunk['id'], 'attempt': self.chunk['attempt'],
                                           'limited_seconds': min(86400, math.ceil(delay))})
                except (HTTPError, URLError, OSError):
                    pass
        elif 200 <= status < 400:
            with self.lock:
                self.successes += 1
                if self.successes >= 20:
                    self.penalty = max(1, self.penalty / 2)
                    self.successes = 0

import hashlib
import html
import json
import logging
from collections import deque
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import threading
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from .throttle import retry_delay
from .transport import HLSGateway
from .resource_cache import ResourceCache
from .errors import io_error_code


class Cancelled(Exception):
    pass


class DiskFull(Exception):
    pass


class MediaDenied(Exception):
    pass


class MediaRateLimited(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts, self.titles = [], []
        self.in_script = self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == 'script':
            self.in_script = True
        if tag == 'title':
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_script = False
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts.append(data)
        if self.in_title:
            self.titles.append(data)


def extract(source, base):
    raise RuntimeError("Unavailable in the public portfolio edition.")


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def atomic_json(path, value):
    temporary = path.with_suffix('.json.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class Downloader:
    def __init__(self, root, ffmpeg, ffprobe, stop, reserve=0, retries=3, timeout=20, transport=None, max_downloads=2,
                 source_base='https://kinescope.io', attempt_callback=None, extended_states=False, worker_id=None, worker_name=None,
                 shared_storage=None, publication_check=None):
        self.root, self.ffmpeg, self.ffprobe = Path(root).resolve(), ffmpeg, ffprobe
        self.stop, self.reserve, self.retries, self.timeout = stop, reserve, retries, timeout
        self.activity = {}
        self.activity_lock = threading.Lock()
        self.transport = transport
        self.download_slots = threading.BoundedSemaphore(max_downloads)
        self.source_base = source_base.rstrip('/')
        self.attempt_callback = attempt_callback or (lambda *args: None)
        self.stats = getattr(transport, 'sampler', None)
        self.state_since = {}
        self.extended_states = extended_states
        self.cancel_reason = 'AGENT_SHUTDOWN'
        self.cancelled_by_job = False
        self.worker_id = worker_id
        self.worker_name = worker_name
        self.discoveries = {}
        self.shared_storage = shared_storage
        self.publication_check = publication_check
        self.transfer_check_lock = threading.Lock()
        self.transfer_checked_at = None

    def check_transfer(self):
        """Check cancellation per read; coalesce costly NFS probes across readers."""
        if self.stop.is_set():
            raise Cancelled()
        with self.transfer_check_lock:
            now = time.monotonic()
            if self.transfer_checked_at is None or now - self.transfer_checked_at >= .25:
                self.check()
                # Only successful checks can be reused. Bound the interval from
                # the start of the probe, not its possibly delayed completion.
                self.transfer_checked_at = now
        if self.stop.is_set():
            raise Cancelled()

    @contextmanager
    def download_slot(self):
        while not self.download_slots.acquire(timeout=.25):
            self.check()
        try:
            self.check()
            yield
        finally:
            self.download_slots.release()

    def mark(self, identifier, status, attempt=1, metadata=None):
        with self.activity_lock:
            previous = self.activity.get(identifier)
            if previous and previous['status'] == status and previous['attempt'] == attempt:
                return
            self.activity[identifier] = {'external_id': identifier, 'status': status, 'attempt': attempt}
            if metadata is not None:
                self.discoveries[identifier] = dict(metadata)
            self.state_since[identifier] = time.monotonic()
        if metadata is not None:
            self.attempt_callback(identifier, attempt, status, '', metadata)
        elif self.extended_states:
            self.attempt_callback(identifier, attempt, status, '')

    def gauges(self):
        with self.activity_lock:
            entries = list(self.activity.values())
            waits = [time.monotonic() - self.state_since[e['external_id']] for e in entries if e['status'] == 'download_queued']
            return {'active_checks': sum(e['status'] == 'checking' for e in entries),
                    'active_downloads': sum(e['status'] == 'downloading' for e in entries),
                    'download_queue_size': len(waits), 'oldest_download_wait_seconds': max(waits, default=0)}

    def snapshot(self, progress_details=False):
        with self.activity_lock:
            entries = [dict(entry) for entry in self.activity.values()]
        for entry in entries:
            discovery = self.discoveries.get(entry['external_id'], {})
            if discovery.get('title'):
                entry['title'] = discovery['title']
            part = self.root / str(entry['external_id'])[:3] / str(entry['external_id']) / 'video.part.mp4'
            try:
                entry['bytes'] = part.stat().st_size
            except FileNotFoundError:
                entry['bytes'] = 0
            assembled = entry['bytes']
            # Retained files still exist during checking, retry waits and queues.
            cached = 0
            for resource in part.parent.joinpath('.hls-cache').glob('*.part'):
                try:
                    cached += resource.stat().st_size
                except FileNotFoundError:
                    pass
            entry['bytes'] = max(entry['bytes'], cached)
            if progress_details:
                entry.update(assembled_bytes=assembled, cached_bytes=cached)
        return entries

    def process(self, identifier):
        if self.shared_storage:
            with self.shared_storage.lock(identifier, self.check):
                return self._process_locked(identifier)
        return self._process_locked(identifier)

    def _process_locked(self, identifier):
        process_started = time.monotonic()
        history = []
        try:
            result = self._process(identifier, history)
            result.setdefault('source_url', f'{self.source_base}/{identifier}')
            discovery = self.discoveries.get(identifier)
            if discovery:
                for key, value in discovery.items():
                    result.setdefault(key, value)
            if result['status'] not in ('completed', 'skipped'):
                directory = self.root / str(identifier)[:3] / str(identifier)
                atomic_json(directory / 'metadata.json', {**result, 'attempts': history, 'worker_id': self.worker_id, 'worker_name': self.worker_name})
            if history:
                result['attempts'] = history
                if result['status'] == 'completed':
                    path = Path(result['file_info']['local_path']).with_name('metadata.json')
                    saved = json.loads(path.read_text(encoding='utf-8'))
                    atomic_json(path, {**saved, **result})
            if self.stats:
                self.stats.result(result['status'], time.monotonic() - process_started)
            return result
        except (Cancelled, DiskFull) as exc:
            with self.activity_lock:
                number = self.activity.get(identifier, {}).get('attempt', 1)
            code = 'DISK_RESERVE' if isinstance(exc, DiskFull) else self.cancel_reason
            state = 'cancelled' if (self.cancelled_by_job or code == 'USER_STOP') and self.extended_states else 'interrupted'
            self.attempt_callback(identifier, number, state, code)
            raise
        finally:
            with self.activity_lock:
                self.activity.pop(identifier, None)
                self.state_since.pop(identifier, None)
                self.discoveries.pop(identifier, None)

    def check(self):
        if self.stop.is_set():
            raise Cancelled()
        if self.shared_storage:
            self.shared_storage.check()
        if shutil.disk_usage(self.root).free < self.reserve:
            raise DiskFull('Disk reserve reached')

    def run(self, command):
        # Drain stderr continuously, retaining only a bounded diagnostic tail.
        raise RuntimeError("Unavailable in the public portfolio edition.")

    def _process(self, identifier, history):
        raise RuntimeError("Unavailable in the public portfolio edition.")

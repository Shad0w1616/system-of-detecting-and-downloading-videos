"""HTTP transport and loopback HLS gateway; all upstream requests use one limiter.

The gateway accepts only opaque resource IDs registered by parsed playlists.
It never accepts a caller-supplied upstream URL and never logs signed URLs.
"""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import threading
import logging
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler
from . import __version__
from .url_policy import validate_external_url


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Transport:
    def __init__(self, throttle, timeout, sampler=None, max_connections=8, allow_private=False):
        self.throttle, self.timeout = throttle, timeout
        self.sampler = sampler
        self.connections = threading.BoundedSemaphore(max_connections)
        self.allow_private = allow_private

    def acquire_connection(self, cancel=None):
        while not self.connections.acquire(timeout=.1):
            if cancel is not None and cancel.is_set():
                from .media import Cancelled
                raise Cancelled()

    def open(self, url, kind, headers=None, cancel=None):
        raise RuntimeError("Unavailable in the public portfolio edition.")


class LimitedResponse:
    """Release a shared connection slot exactly when the response is closed."""
    def __init__(self, response, semaphore):
        self.response, self.semaphore = response, semaphore
        self.released = False

    def __getattr__(self, name):
        return getattr(self.response, name)

    def close(self):
        try:
            self.response.close()
        finally:
            if not self.released:
                self.released = True
                self.semaphore.release()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class HLSGateway:
    def __init__(self, transport, stop, cache=None, status_callback=None):
        self.transport, self.stop = transport, stop
        self.resources, self.reverse = {}, {}
        self.lock = threading.Lock()
        self.last_error = None
        self.cache = cache
        self.retry_after = None
        self.error_exception = None
        self.status_callback = status_callback or (lambda code: None)
        self.closed = threading.Event()
        self.successors = {}
        self.prefetching = set()
        self.prefetched = set()
        self.prefetch_pool = None

    def prefetch(self, resource):
        # Speculative errors are retried normally when FFmpeg requests the resource.
        # Every request still goes through Transport admission and connection caps.
        try:
            url, byte_range = resource
            headers = {'Range': byte_range} if byte_range else {}
            with self.cache.open(url, headers, cancel=self.closed, prefetch=True) as response:
                while not self.stop.is_set() and response.read(64 * 1024):
                    pass
        except Exception:
            pass
        finally:
            with self.lock:
                self.prefetching.discard(resource)

    def look_ahead(self, url, headers=None):
        if self.prefetch_pool is None:
            return
        with self.lock:
            for following in self.successors.get((url, (headers or {}).get('Range', '')), ()):
                if len(self.prefetching) >= 2:
                    break
                if following not in self.prefetched:
                    self.prefetching.add(following)
                    self.prefetched.add(following)
                    self.prefetch_pool.submit(self.prefetch, following)

    def register(self, url):
        with self.lock:
            if url not in self.reverse:
                if len(self.resources) >= 100000:
                    raise ValueError('Playlist resource limit exceeded')
                suffix = urlparse(url).path.rsplit('.', 1)[-1].lower()
                # FFmpeg checks the detected segment format against the URL suffix,
                # including subtitle streams read while opening the master playlist.
                suffix = suffix if suffix in ('m3u8', 'ts', 'mp4', 'm4s', 'aac', 'key', 'vtt', 'webvtt') else 'ts'
                key = secrets.token_urlsafe(24) + '.' + suffix
                self.resources[key] = url
                self.reverse[url] = key
            return f'http://127.0.0.1:{self.server.server_port}/{self.reverse[url]}'

    def playlist(self, body, base):
        lines = []
        source = body.decode('utf-8-sig').splitlines()
        variants = []
        for index, line in enumerate(source):
            if line.startswith('#EXT-X-STREAM-INF:') and index + 1 < len(source):
                bandwidth = re.search(r'(?:[:,])BANDWIDTH=(\d+)', line)
                variants.append((int(bandwidth[1]) if bandwidth else 0, index))
        if variants:
            # Open only one video rendition. Otherwise FFmpeg probes every rendition
            # (including subtitles) before mapping the desired output streams.
            _, selected = max(variants)
            audio = re.search(r'(?:[:,])AUDIO="([^"]+)"', source[selected])
            selected_lines = []
            skip = {i for _, index in variants for i in (index, index + 1)}
            for index, line in enumerate(source):
                if index in skip:
                    if index == selected:
                        selected_lines.extend([re.sub(r',SUBTITLES="[^"]*"', '', line), source[index + 1]])
                    continue
                if line.startswith('#EXT-X-I-FRAME-STREAM-INF:'):
                    continue
                if line.startswith('#EXT-X-MEDIA:'):
                    if 'TYPE=AUDIO' not in line or not audio or f'GROUP-ID="{audio[1]}"' not in line:
                        continue
                selected_lines.append(line)
            source = selected_lines
        for line in source:
            if line.startswith('#'):
                line = re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + self.register(urljoin(base, m[1])) + '"', line)
            elif line.strip():
                line = self.register(urljoin(base, line.strip()))
            lines.append(line)
        # Finite playlists only. Byte ranges have separate cache identities even
        # when all segments refer to the same underlying media file.
        if '#EXT-X-ENDLIST' in source and not variants:
            segments = []
            pending = None
            previous_url, previous_end = None, None
            valid = True
            for entry in source:
                if entry.startswith('#EXT-X-BYTERANGE:'):
                    pending = re.fullmatch(r'(\d+)(?:@(\d+))?', entry.split(':', 1)[1])
                    if not pending:
                        valid = False
                        break
                elif entry.strip() and not entry.startswith('#'):
                    segment = urljoin(base, entry.strip())
                    byte_range = ''
                    if pending:
                        length = int(pending[1])
                        start = int(pending[2]) if pending[2] is not None else previous_end
                        if length <= 0 or start is None or (pending[2] is None and previous_url != segment):
                            valid = False
                            break
                        previous_end = start + length
                        byte_range = f'bytes={start}-{previous_end - 1}'
                    else:
                        previous_end = None
                    previous_url, pending = segment, None
                    segments.append((segment, byte_range))
            if pending is not None:
                valid = False
            with self.lock:
                for index, segment in enumerate(segments if valid else []):
                    self.successors[segment] = segments[index + 1:index + 3]
        return ('\n'.join(lines) + '\n').encode()

    @contextmanager
    def serve(self, url):
        raise RuntimeError("Unavailable in the public portfolio edition.")

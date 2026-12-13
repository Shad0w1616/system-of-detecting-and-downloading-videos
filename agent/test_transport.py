from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from unittest.mock import Mock
from urllib.request import urlopen
from urllib.error import HTTPError
from unittest.mock import patch
from .transport import HLSGateway, Transport
from .throttle import retry_delay
from .throttle import Throttle
from .media import Cancelled
from concurrent.futures import ThreadPoolExecutor
import time
import tempfile
from pathlib import Path
from .resource_cache import ResourceCache


class TransportTests(unittest.TestCase):
    def test_gateway_overlaps_segment_transfers_and_reuses_prefetch(self):
        active, peak = 0, 0
        guard = threading.Lock()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                nonlocal active, peak
                if self.headers.get('If-None-Match') == '"fixed"':
                    self.send_response(304)
                    self.end_headers()
                    return
                with guard:
                    active += 1
                    peak = max(peak, active)
                    counts[self.path] = counts.get(self.path, 0) + 1
                time.sleep(.2)
                body = b'segment' * 100
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('ETag', '"fixed"')
                self.end_headers()
                self.wfile.write(body)
                with guard:
                    active -= 1
        counts = {}
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                transport = Transport(Mock(), 3, allow_private=True)
                gateway = HLSGateway(transport, threading.Event(), ResourceCache(Path(temp), transport, lambda: None))
                base = f'http://127.0.0.1:{server.server_port}/list.m3u8'
                with gateway.serve(base):
                    playlist = gateway.playlist(b'#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXTINF:1,\nc.ts\n#EXT-X-ENDLIST\n', base)
                    for url in playlist.decode().splitlines():
                        if url.startswith('http'):
                            from urllib.request import Request
                            with urlopen(Request(url, headers={'Range': 'bytes=0-'}), timeout=5) as response:
                                self.assertEqual(response.read(), b'segment' * 100)
                self.assertGreaterEqual(peak, 2)
                self.assertEqual(counts, {'/a.ts': 1, '/b.ts': 1, '/c.ts': 1})
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_prefetch_is_bounded_and_uses_only_finite_valid_playlists(self):
        gateway = HLSGateway(Mock(), threading.Event())
        with gateway.serve('https://example.org/master.m3u8'):
            gateway.playlist(b'#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXTINF:1,\nc.ts\n#EXT-X-ENDLIST\n', 'https://example.org/list.m3u8')
            gateway.prefetch_pool = Mock()
            gateway.look_ahead('https://example.org/a.ts')
            gateway.look_ahead('https://example.org/b.ts')
            self.assertEqual(gateway.prefetch_pool.submit.call_count, 2)
            self.assertEqual(len(gateway.prefetching), 2)
            gateway.successors.clear()
            gateway.playlist(b'#EXTM3U\n#EXTINF:1,\nlive.ts\n', 'https://example.org/live.m3u8')
            self.assertFalse(gateway.successors)
            gateway.playlist(b'#EXTM3U\n#EXT-X-BYTERANGE:100\na.ts\n#EXT-X-ENDLIST\n', 'https://example.org/range.m3u8')
            self.assertFalse(gateway.successors)

    def test_range_prefetch_overlaps_and_hands_off_without_server_validators(self):
        from urllib.request import Request
        active, peak = 0, 0
        guard = threading.Lock()
        counts = {}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                nonlocal active, peak
                key = self.headers['Range']
                start, end = map(int, key[6:].split('-'))
                with guard:
                    active += 1
                    peak = max(peak, active)
                    counts[key] = counts.get(key, 0) + 1
                time.sleep(.15)
                self.send_response(206)
                self.send_header('Content-Length', str(end-start+1))
                self.send_header('Content-Range', f'bytes {start}-{end}/300')
                self.end_headers()
                self.wfile.write(bytes([start//100]) * (end-start+1))
                with guard: active -= 1
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                transport = Transport(Mock(), 3, allow_private=True)
                gateway = HLSGateway(transport, threading.Event(), ResourceCache(Path(temp), transport, lambda:None))
                base = f'http://127.0.0.1:{server.server_port}/list.m3u8'
                with gateway.serve(base):
                    playlist = gateway.playlist(b'#EXTM3U\n#EXT-X-BYTERANGE:100@0\nfile.mp4\n#EXT-X-BYTERANGE:100\nfile.mp4\n#EXT-X-BYTERANGE:100\nfile.mp4\n#EXT-X-ENDLIST\n', base)
                    url = next(s for s in playlist.decode().splitlines() if s.startswith('http'))
                    for i in range(3):
                        with urlopen(Request(url, headers={'Range':f'bytes={i*100}-{i*100+99}'}), timeout=5) as r:
                            self.assertEqual(r.read(), bytes([i])*100)
                self.assertGreaterEqual(peak, 2)
                self.assertEqual(counts, {f'bytes={i*100}-{i*100+99}':1 for i in range(3)})
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_gateway_cancellation_interrupts_long_admission_wait(self):
        stopped, closed = threading.Event(), threading.Event()
        limiter = Throttle(stopped, {'page': 1, 'media': 1})
        limiter.cooldown = time.monotonic() + 3600
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(limiter.acquire, 'media', closed)
            closed.set()
            with self.assertRaises(Cancelled):
                pending.result(timeout=2)
        self.assertFalse(stopped.is_set())

    def test_gateway_preserves_webvtt_segments_and_signed_queries(self):
        gateway = HLSGateway(Mock(), threading.Event())
        with gateway.serve('https://example.org/master.m3u8'):
            master = gateway.playlist(
                b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,URI="sub/list.m3u8?signature=private"\n',
                'https://example.org/master.m3u8').decode()
            self.assertNotIn('signature', master)
            self.assertTrue(any(u.endswith('sub/list.m3u8?signature=private') for u in gateway.resources.values()))
            for extension in ('vtt', 'webvtt'):
                upstream = f'https://example.org/sub/segment.{extension}?signature=private'
                playlist = gateway.playlist(
                    f'#EXTM3U\n#EXTINF:1,\nsegment.{extension}?signature=private\n'.encode(),
                    'https://example.org/sub/list.m3u8').decode()
                local = playlist.splitlines()[-1]
                self.assertTrue(local.endswith('.' + extension))
                self.assertNotIn('signature', local)
                self.assertEqual(gateway.resources[local.rsplit('/', 1)[-1]], upstream)

    def test_retry_after_date_and_seconds(self):
        self.assertGreaterEqual(retry_delay(0, '123'), 123)
        self.assertGreaterEqual(retry_delay(0, 'Thu, 01 Jan 2026 00:01:00 GMT',
                                         datetime(2026, 1, 1, tzinfo=timezone.utc)), 60)
        self.assertGreaterEqual(retry_delay(0, 'invalid'), 1)

    def test_gateway_rewrites_and_limits_every_upstream_request(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                body = b'#EXTM3U\n#EXTINF:1,\nsegment.ts\n#EXT-X-ENDLIST\n' if self.path == '/master.m3u8' else b'fake-segment'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        limiter = Mock()
        gateway = HLSGateway(Transport(limiter, 2, allow_private=True), threading.Event())
        try:
            with gateway.serve(f'http://127.0.0.1:{server.server_port}/master.m3u8') as url:
                with urlopen(url, timeout=2) as response:
                    playlist = response.read().decode()
                segment = next(line for line in playlist.splitlines() if line.startswith('http'))
                with urlopen(segment, timeout=2) as response:
                    self.assertEqual(response.read(), b'fake-segment')
                self.assertEqual(limiter.acquire.call_count, 2)
                self.assertEqual(limiter.feedback.call_count, 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_transport_caps_all_open_connections(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(.15)
                self.send_response(200)
                self.send_header('Content-Length', '1')
                self.end_headers()
                self.wfile.write(b'x')
                with lock:
                    active -= 1

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        limiter = Mock()
        transport = Transport(limiter, 2, max_connections=2, allow_private=True)

        def fetch():
            with transport.open(f'http://127.0.0.1:{server.server_port}/x', 'media') as response:
                return response.read()
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual([future.result() for future in [pool.submit(fetch) for _ in range(6)]], [b'x'] * 6)
            self.assertLessEqual(peak, 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_transport_rejects_non_public_sources(self):
        limiter = Mock()
        transport = Transport(limiter, 2)
        for url in ('http://127.0.0.1/file', 'http://10.0.0.1/file', 'file:///etc/passwd',
                    'https://user:password@example.org/file'):
            with self.assertRaises(ValueError):
                transport.open(url, 'media')
        self.assertEqual(limiter.acquire.call_count, 0)

    def test_redirect_target_is_validated_before_second_request(self):
        limiter = Mock()
        transport = Transport(limiter, 2)
        redirect = HTTPError('https://public.example/file', 302, 'redirect',
                             {'Location': 'http://127.0.0.1/private'}, None)
        redirect.close = Mock()
        opener = Mock()
        opener.open.side_effect = redirect
        with patch('agent.transport.build_opener', return_value=opener), patch(
                'agent.transport.validate_external_url', side_effect=[Mock(), ValueError('private')]) as validate:
            with self.assertRaises(ValueError):
                transport.open('https://public.example/file', 'media')
        self.assertEqual(validate.call_count, 2)
        self.assertEqual(opener.open.call_count, 1)

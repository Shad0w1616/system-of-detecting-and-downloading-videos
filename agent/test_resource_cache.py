from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import subprocess
import sys
import json
import unittest
from unittest.mock import Mock

from .resource_cache import ResourceCache
from .transport import Transport


@contextmanager
def source(mode='range', validators=True, original_range=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            server.requests.append(dict(self.headers))
            body = server.body
            if (self.headers.get('If-Modified-Since') if validators == 'date' else self.headers.get('If-None-Match')) == server.etag and validators:
                self.send_response(304)
                self.end_headers()
                return
            ranged = self.headers.get('Range')
            start, end = 0, len(body) - 1
            status = 200
            if ranged and not (self.headers.get('If-Range') and (mode == 'ignore' or self.headers['If-Range'] != server.etag)):
                if self.headers.get('If-Range') and mode == '416':
                    self.send_error(416)
                    return
                start, end = map(int, ranged.removeprefix('bytes=').split('-'))
                status = 206
            self.send_response(status)
            self.send_header('Content-Length', str(end - start + 1))
            if validators:
                self.send_header('Last-Modified' if validators == 'date' else 'ETag', server.etag)
            if status == 206:
                reported_start = start + 1 if mode == 'bad-range' and self.headers.get('If-Range') else start
                self.send_header('Content-Range', f'bytes {reported_start}-{end}/{len(body)}')
            self.end_headers()
            data = body[start:end + 1]
            if len(server.requests) == 1:
                data = data[:32]
            server.sent += len(data)
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.requests, server.sent = [], 0
    server.body, server.etag = bytes(range(256)) * 4, '"v1"'
    if validators == 'date':
        server.etag = 'Mon, 21 Sep 2026 10:00:00 GMT'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f'http://127.0.0.1:{server.server_port}/segment.ts'
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def read(cache, url, headers=None):
    with cache.open(url, headers or {}) as response:
        return b''.join(iter(lambda: response.read(16), b''))


class ResourceCacheTests(unittest.TestCase):
    def test_prefetch_handoff_without_validator_is_once_and_process_local(self):
        with tempfile.TemporaryDirectory() as temp, source(validators=False) as (server, url):
            server.requests.append({})
            cache = self.cache(temp)
            with cache.open(url, {}, prefetch=True) as r:
                self.assertEqual(b''.join(iter(lambda:r.read(128), b'')), server.body)
            before = len(server.requests)
            self.assertEqual(read(cache, url), server.body)
            self.assertEqual(len(server.requests), before)
            self.assertEqual(read(cache, url), server.body)
            self.assertEqual(len(server.requests), before+1)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(len(server.requests), before+2)

    def test_changed_signed_query_resumes_only_validated_resource(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url + '?token=old')
            self.assertEqual(read(self.cache(temp), url + '?token=new'), server.body)
            self.assertEqual(server.requests[-1]['Range'], 'bytes=32-1023')
            self.assertEqual(server.sent, len(server.body))
            server.body, server.etag = b'changed' * 100, '"new-version"'
            self.assertEqual(read(self.cache(temp), url + '?token=third'), server.body)
            self.assertNotIn('Range', server.requests[-1])

    def test_changed_query_without_validator_never_reuses_bytes(self):
        with tempfile.TemporaryDirectory() as temp, source(validators=False) as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url + '?token=old')
            self.assertEqual(read(self.cache(temp), url + '?token=new'), server.body)
            self.assertNotIn('Range', server.requests[-1])

    def test_abrupt_process_exit_retains_durable_prefix(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            server.body = b'x' * (6 * 1024 * 1024)
            server.requests.append({})  # Disable the fixture's first-response truncation.
            script = '''
import os, sys
from pathlib import Path
from unittest.mock import Mock
from agent.resource_cache import ResourceCache
from agent.transport import Transport
cache = ResourceCache(Path(sys.argv[1]), Transport(Mock(), 5, allow_private=True), lambda: None)
with cache.open(sys.argv[2], {}) as response:
    response.read(4 * 1024 * 1024)
    response.read(65536)
    os._exit(0)
'''
            subprocess.run([sys.executable, '-c', script, temp, url], check=True, timeout=15)
            checkpoint = json.loads(next(Path(temp).glob('*.json')).read_text())
            self.assertEqual(checkpoint['committed_bytes'], 4 * 1024 * 1024)
            # Simulate an uncommitted tail left by the crashed process.
            with next(Path(temp).glob('*.part')).open('ab') as stream:
                stream.write(b'untrusted tail')
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[-1]['Range'], f'bytes={4 * 1024 * 1024}-{len(server.body)-1}')

    def cache(self, root):
        return ResourceCache(Path(root), Transport(Mock(), 2, allow_private=True), lambda: None)

    def test_restart_resumes_bytes_and_complete_copy_is_revalidated(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[1]['Range'], 'bytes=32-1023')
            self.assertEqual(server.requests[1]['If-Range'], '"v1"')
            self.assertEqual(server.sent, len(server.body))
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[-1]['If-None-Match'], '"v1"')
            self.assertEqual(server.sent, len(server.body))

    def test_restart_safely_when_range_ignored_invalid_or_unsatisfiable(self):
        for mode in ('ignore', 'bad-range', '416'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp, source(mode) as (server, url):
                with self.assertRaises(OSError):
                    read(self.cache(temp), url)
                self.assertEqual(read(self.cache(temp), url), server.body)
                self.assertNotIn('Range', server.requests[-1])

    def test_changed_representation_is_never_appended(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url)
            server.body, server.etag = b'new-data' * 100, '"v2"'
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertNotIn('Range', server.requests[-1])

    def test_missing_validator_restarts_instead_of_guessing(self):
        with tempfile.TemporaryDirectory() as temp, source(validators=False) as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertNotIn('Range', server.requests[-1])

    def test_hls_byte_range_resumes_at_absolute_offset(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            headers = {'Range': 'bytes=100-199'}
            with self.assertRaises(OSError):
                read(self.cache(temp), url, headers)
            self.assertEqual(read(self.cache(temp), url, headers), server.body[100:200])
            self.assertEqual(server.requests[-1]['Range'], 'bytes=132-199')

    def test_cancel_leaves_reusable_prefix(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            cache = self.cache(temp)
            with cache.open(url, {}) as response:
                self.assertEqual(response.read(16), server.body[:16])
                # Closing at this point models process cancellation.
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[-1]['Range'], 'bytes=16-1023')

    def test_last_modified_validator_and_changed_complete_file(self):
        with tempfile.TemporaryDirectory() as temp, source(validators='date') as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[-1]['If-Range'], server.etag)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertEqual(server.requests[-1]['If-Modified-Since'], server.etag)
            server.etag = 'Mon, 21 Sep 2026 11:00:00 GMT'
            server.body = b'changed' * 100
            self.assertEqual(read(self.cache(temp), url), server.body)

    def test_same_size_local_corruption_is_downloaded_cleanly(self):
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            with self.assertRaises(OSError):
                read(self.cache(temp), url)
            self.assertEqual(read(self.cache(temp), url), server.body)
            part = next(Path(temp).glob('*.part'))
            damaged = bytearray(part.read_bytes())
            damaged[10] ^= 0xff
            part.write_bytes(damaged)
            request_count = len(server.requests)
            self.assertEqual(read(self.cache(temp), url), server.body)
            self.assertNotIn('If-None-Match', server.requests[request_count])
            self.assertNotIn('Range', server.requests[request_count])

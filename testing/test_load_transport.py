"""Loopback-only transport load: slow responses, 429 and streamed large files."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from agent.throttle import Throttle
from agent.transport import Transport


@contextmanager
def source():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            with self.server.lock:
                self.server.active += 1
                self.server.peak = max(self.server.peak, self.server.active)
                self.server.calls.append(time.monotonic())
                number = len(self.server.calls)
            try:
                if self.path == '/limited' and number == 1:
                    self.send_response(429)
                    self.send_header('Retry-After', '1')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if self.path == '/slow':
                    time.sleep(.15)
                if self.path == '/large':
                    self.server.barrier.wait(timeout=15)
                    size = self.server.size
                else:
                    size = 16
                self.send_response(200)
                self.send_header('Content-Length', str(size))
                self.end_headers()
                block = b'x' * 65536
                while size:
                    piece = block[:min(size, len(block))]
                    self.wfile.write(piece)
                    size -= len(piece)
            finally:
                with self.server.lock:
                    self.server.active -= 1

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    server.lock = threading.Lock()
    server.active = server.peak = 0
    server.calls = []
    server.barrier = threading.Barrier(3)
    server.size = int(os.environ.get('LES_TEST_FILE_MIB', '64')) * 1024**2
    if not 1 <= server.size // 1024**2 <= 4096:
        server.server_close()
        raise ValueError('LES_TEST_FILE_MIB must be between 1 and 4096')
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class TransportLoadTests(unittest.TestCase):
    def transport(self, connections):
        return Transport(Throttle(threading.Event(), {'page': 1000, 'media': 1000}),
                         timeout=20, max_connections=connections, allow_private=True)

    def test_slow_responses_respect_connection_limit(self):
        transport = self.transport(4)
        with source() as (server, base):
            def read(_):
                with transport.open(base+'/slow', 'page') as response:
                    return response.read()
            with ThreadPoolExecutor(max_workers=20) as pool:
                results = list(pool.map(read, range(40)))
            self.assertEqual(results, [b'x'*16]*40)
            self.assertGreaterEqual(server.peak, 2)
            self.assertLessEqual(server.peak, 4)
            print(f'LOAD slow_requests=40 peak_http={server.peak} limit=4', flush=True)

    def test_real_429_delays_next_request(self):
        transport = self.transport(2)
        with source() as (server, base):
            with self.assertRaises(HTTPError) as caught:
                transport.open(base+'/limited', 'page')
            self.assertEqual(caught.exception.code, 429)
            with transport.open(base+'/limited', 'page') as response:
                self.assertEqual(response.read(), b'x'*16)
            delay = server.calls[1]-server.calls[0]
            self.assertGreaterEqual(delay, 1)
            self.assertGreater(transport.throttle.penalty, 1)
            print(f'LOAD retry_after_seconds=1 observed_delay_seconds={delay:.3f}', flush=True)

    def test_three_large_files_stream_to_disk_with_checksums(self):
        transport = self.transport(3)
        with source() as (server, base), tempfile.TemporaryDirectory() as directory:
            expected = hashlib.sha256()
            remaining = server.size
            while remaining:
                piece = b'x'*min(65536, remaining)
                expected.update(piece)
                remaining -= len(piece)
            def download(index):
                path = Path(directory)/f'{index}.bin'
                with transport.open(base+'/large', 'media') as response, path.open('wb') as output:
                    while data := response.read(65536):
                        output.write(data)
                actual = hashlib.sha256()
                with path.open('rb') as saved:
                    while data := saved.read(65536):
                        actual.update(data)
                return path.stat().st_size, actual.hexdigest()
            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(download, range(3)))
            self.assertEqual(results, [(server.size, expected.hexdigest())]*3)
            self.assertEqual(server.peak, 3)
            print(f'LOAD files=3 bytes_each={server.size} peak_http=3 seconds={time.monotonic()-started:.3f} checksums=OK', flush=True)

"""Run: python -m testing.mock_source --port 8099 --media-dir /tmp/les-fixture.

IDs: 1 video, 2 missing, 3 forbidden, 4 rate-limited once, 5 server error once,
6 slow response, 7 truncated response. HLS is generated from a colour source.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import hashlib
import re
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlparse


def generate_media(directory, ffmpeg='ffmpeg', detailed=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'testsrc2=s=640x480:r=25' if detailed else 'color=c=blue:s=96x64:r=10',
                    '-t', '3', '-c:v', 'mpeg2video', '-q:v', '2', '-g', '10',
                    '-f', 'hls', '-hls_time', '1', '-hls_list_size', '0',
                    str(directory / 'master.m3u8')], check=True, timeout=30)


class MockSource(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, directory, port=0):
        self.directory = Path(directory).resolve()
        self.counts, self.lock = Counter(), threading.Lock()
        self.barrier = None
        self.active_requests = self.peak_requests = 0
        self.media_requests = []
        self.interrupt_segment = False
        self.interrupt_bytes = 32
        self.segment_started = threading.Event()
        self.release_segment = threading.Event()
        super().__init__(('127.0.0.1', port), Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=b'', **headers):
        self.send_response(status)
        self.send_header('Content-Length', str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urlparse(self.path).path
        with self.server.lock:
            self.server.counts[path] += 1
            count = self.server.counts[path]
        if path == '/stats':
            with self.server.lock:
                body = json.dumps(self.server.counts).encode()
            return self.reply(200, body, Content_Type='application/json')
        if path.startswith('/media/'):
            target = (self.server.directory / path.removeprefix('/media/')).resolve()
            if not target.is_relative_to(self.server.directory) or not target.is_file():
                return self.reply(404)
            body = target.read_bytes()
            etag = '"' + hashlib.sha256(body).hexdigest() + '"'
            with self.server.lock:
                self.server.media_requests.append((path, self.headers.get('Range')))
            if self.headers.get('If-None-Match') == etag:
                return self.reply(304)
            ranged = self.headers.get('Range')
            if ranged and self.headers.get('If-Range', etag) == etag and not (self.server.interrupt_segment and target.suffix == '.ts'):
                match = re.fullmatch(r'bytes=(\d+)-(\d*)', ranged)
                if not match:
                    return self.reply(416)
                start, end = int(match[1]), int(match[2]) if match[2] else len(body) - 1
                if not 0 <= start <= end < len(body):
                    return self.reply(416)
                return self.reply(206, body[start:end+1], ETag=etag,
                                  Content_Range=f'bytes {start}-{end}/{len(body)}')
            if self.server.interrupt_segment and target.suffix == '.ts':
                self.server.interrupt_segment = False
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('ETag', etag)
                self.end_headers()
                self.wfile.write(body[:self.server.interrupt_bytes])
                self.wfile.flush()
                self.server.segment_started.set()
                self.server.release_segment.wait(15)
                self.close_connection = True
                return
            return self.reply(200, body, ETag=etag)
        if path == '/2':
            return self.reply(404)
        if path == '/3':
            return self.reply(403)
        if path == '/4' and count == 1:
            return self.reply(429, Retry_After='1')
        if path == '/5' and count == 1:
            return self.reply(500)
        if path == '/6':
            time.sleep(2)
        if path == '/7':
            self.send_response(200)
            self.send_header('Content-Length', '1000')
            self.end_headers()
            self.wfile.write(b'<title>truncated')
            self.close_connection = True
            return
        if path not in ('/1', '/4', '/5', '/6'):
            if self.server.barrier and path.lstrip('/').isdigit():
                with self.server.lock:
                    self.server.active_requests += 1
                    self.server.peak_requests = max(self.server.peak_requests, self.server.active_requests)
                try:
                    self.server.barrier.wait()
                except threading.BrokenBarrierError:
                    return self.reply(503)
                finally:
                    with self.server.lock:
                        self.server.active_requests -= 1
            return self.reply(404)
        body = b'<title>Local acceptance video</title><script>{"contentUrl":"/media/master.m3u8"}</script>'
        self.reply(200, body, Content_Type='text/html')


@contextmanager
def running_source(directory, simultaneous=0, barrier_timeout=30):
    server = MockSource(directory)
    if simultaneous:
        server.barrier = threading.Barrier(simultaneous, timeout=barrier_timeout)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--media-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8099)
    args = parser.parse_args()
    generate_media(args.media_dir)
    server = MockSource(args.media_dir, args.port)
    print(f'Mock source: http://127.0.0.1:{server.server_port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

"""Defense demo: real loopback HTTP 429 and the production agent limiter."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from urllib.error import HTTPError

from agent.throttle import Throttle
from agent.transport import Transport


def main():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(time.monotonic())
            status = 429 if self.path == '/limited' else 200
            self.send_response(status)
            if status == 429:
                self.send_header('Retry-After', '1')
            self.send_header('Content-Length', '0')
            self.end_headers()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    transport = Transport(Throttle(threading.Event(), {'page': 5, 'media': 5}),
                          timeout=10, allow_private=True)
    base = f'http://127.0.0.1:{server.server_port}'

    def measure(label):
        start = len(calls)
        for number in range(6):
            with transport.open(base + '/ok', 'page') as response:
                response.read()
            print(f'{label}: request={number + 1} HTTP=200 t={calls[-1] - calls[0]:.3f}s', flush=True)
        # Exclude the initial cooldown: measure intervals within this series.
        rate = 5 / (calls[-1] - calls[start])
        print(f'{label}: measured_rate={rate:.2f} requests/s', flush=True)
        return rate

    try:
        before = measure('BEFORE')
        try:
            transport.open(base + '/limited', 'page')
        except HTTPError as exc:
            if exc.code != 429:
                raise
            print(f'HTTP=429 Retry-After={exc.headers["Retry-After"]}s '
                  f'penalty={transport.throttle.penalty}', flush=True)
            exc.close()
        else:
            raise AssertionError('Expected HTTP 429')
        limited_index = len(calls) - 1
        after = measure('AFTER')
        delay = calls[limited_index + 1] - calls[limited_index]
        print(f'Cooldown observed: {delay:.3f}s', flush=True)
        assert delay >= 1, 'Retry-After was not respected'
        assert transport.throttle.penalty == 2, 'Penalty was not doubled'
        assert after < before * .75, 'Measured request rate did not decrease sufficiently'
        print('PASS: HTTP 429 -> cooldown -> reduced request rate', flush=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == '__main__':
    main()

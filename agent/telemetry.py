"""Linux telemetry without external Python dependencies."""
import os
from pathlib import Path
import shutil
import time
import threading
from collections import Counter
from . import __version__, PROTOCOL_VERSION


class Sampler:
    def __init__(self, max_parallel, storage_root=None):
        self.started = time.monotonic()
        self.previous_cpu = None
        self.max_parallel = max_parallel
        self.lock = threading.Lock()
        self.http_counts = Counter()
        self.http_failures = 0
        self.headers_seconds = 0
        self.previous_io = None
        self.storage_root = storage_root
        self.application = Counter()

    def count(self, name, value=1):
        with self.lock:
            self.application[name] += value

    def result(self, status, seconds):
        with self.lock:
            self.application['processed_total'] += 1
            self.application['processing_seconds_total'] += seconds
            if status == 'failed':
                self.application['final_errors_total'] += 1

    def timing(self, kind, seconds):
        with self.lock:
            self.application[kind + '_count'] += 1
            self.application[kind + '_seconds_total'] += seconds

    def http_result(self, status, seconds):
        with self.lock:
            if status is None:
                self.http_failures += 1
            else:
                self.http_counts[str(status)] += 1
            self.headers_seconds += seconds

    def sample(self, active=0, extended=False):
        values = {'uptime_seconds': round(time.monotonic() - self.started, 1),
                  'max_parallel': self.max_parallel, 'active_operations': active,
                  'cpu_count': os.cpu_count() or 1}
        try:
            cpu = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
            total, idle = sum(cpu), cpu[3] + cpu[4]
            if self.previous_cpu:
                dt, di = total - self.previous_cpu[0], idle - self.previous_cpu[1]
                values['cpu_percent'] = round(max(0, min(100, 100 * (dt - di) / dt)), 1) if dt else 0
            self.previous_cpu = (total, idle)
            memory = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines()}
            values['ram_total_bytes'] = memory['MemTotal']
            values['ram_used_bytes'] = memory['MemTotal'] - memory['MemAvailable']
            values['swap_used_bytes'] = memory['SwapTotal'] - memory['SwapFree']
            values['load_average'] = round(os.getloadavg()[0], 2)
            values['open_files'] = len(list(Path('/proc/self/fd').iterdir()))
            net = [line.split(':', 1)[1].split() for line in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in line and not line.strip().startswith('lo:')]
            values['network_rx_bytes'] = sum(int(row[0]) for row in net)
            values['network_tx_bytes'] = sum(int(row[8]) for row in net)
        except (OSError, ValueError, KeyError, IndexError):
            # Missing optional procfs metrics must not stop downloads.
            pass
        if extended:
            with self.lock:
                values['http_status_counts'] = dict(self.http_counts)
                values['http_network_errors'] = self.http_failures
                values['http_requests_total'] = sum(self.http_counts.values()) + self.http_failures
                values['http_average_headers_seconds'] = self.headers_seconds / max(1, values['http_requests_total'])
                for key in ('processed_total', 'final_errors_total', 'retries_total', 'found_total'):
                    values[key] = self.application[key]
                for kind in ('check', 'download', 'processing'):
                    count = self.application['processed_total'] if kind == 'processing' else self.application[kind + '_count']
                    values[kind + '_average_seconds'] = self.application[kind + '_seconds_total'] / max(1, count)
            self.io_metrics(values)
            if self.storage_root:
                try:
                    values['disk_total_bytes'] = shutil.disk_usage(self.storage_root).total
                except OSError:
                    pass
        return {'version': __version__, 'protocol': PROTOCOL_VERSION, 'metrics': values}

    def io_metrics(self, values):
        now = time.monotonic()
        try:
            if self.storage_root:
                device = os.stat(self.storage_root).st_dev
                for line in Path('/proc/diskstats').read_text().splitlines():
                    fields = line.split()
                    if (int(fields[0]), int(fields[1])) == (os.major(device), os.minor(device)):
                        values.update(disk_read_bytes=int(fields[5]) * 512,
                                      disk_write_bytes=int(fields[9]) * 512, disk_busy_ms=int(fields[12]))
                        break
        except (OSError, ValueError, IndexError, AttributeError):
            pass
        try:
            # Per-process physical I/O, not total host disk utilisation.
            io = {line.split(':')[0]: int(line.split()[1]) for line in Path('/proc/self/io').read_text().splitlines()}
            values['process_read_bytes'] = io['read_bytes']
            values['process_write_bytes'] = io['write_bytes']
        except (OSError, ValueError, KeyError, IndexError):
            pass
        current = {key: values[key] for key in ('network_rx_bytes', 'network_tx_bytes', 'process_read_bytes', 'process_write_bytes', 'disk_read_bytes', 'disk_write_bytes', 'disk_busy_ms') if key in values}
        if self.previous_io:
            previous_time, previous = self.previous_io
            elapsed = now - previous_time
            if elapsed > 0:
                for key, value in current.items():
                    if key in previous and value >= previous[key]:
                        if key == 'disk_busy_ms':
                            values['disk_busy_percent'] = min(100, (value - previous[key]) / elapsed / 10)
                        else:
                            values[key + '_per_second'] = round((value - previous[key]) / elapsed)
        self.previous_io = now, current
        try:
            # Socket FDs include active HTTP, listening and local gateway sockets.
            values['socket_fds'] = sum(os.readlink(fd).startswith('socket:') for fd in Path('/proc/self/fd').iterdir())
        except OSError:
            pass
        try:
            values['tcp_established'] = sum(row.split()[3] == '01' for path in ('/proc/net/tcp', '/proc/net/tcp6')
                for row in Path(path).read_text().splitlines()[1:])
        except (OSError, IndexError):
            pass

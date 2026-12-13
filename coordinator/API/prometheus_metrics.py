"""Read-only exporter for coordinator state and agent heartbeat snapshots."""
import logging
import math
import time

from django.db import DatabaseError, close_old_connections, connections
from django.db.models import Count
from django.utils import timezone
from prometheus_client import CollectorRegistry, make_wsgi_app
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from .models import Job, RangeChunk, Worker

logger = logging.getLogger(__name__)
FRESH_SECONDS = 30

# Only fixed field names become series. URLs, paths, tokens and arbitrary JSON
# keys are never exported; worker primary keys are the only agent label.
GAUGES = {
    'cpu_percent': ('cpu_usage_ratio', 'Host CPU utilisation.', .01),
    'ram_used_bytes': ('memory_used_bytes', 'Host memory in use.', 1),
    'ram_total_bytes': ('memory_total_bytes', 'Host total memory.', 1),
    'disk_total_bytes': ('storage_total_bytes', 'Storage filesystem capacity.', 1),
    'active_operations': ('active_operations', 'Active processing operations.', 1),
    'active_downloads': ('active_downloads', 'Active downloads.', 1),
    'download_queue_size': ('download_queue_size', 'Downloads waiting for a slot.', 1),
    'oldest_download_wait_seconds': ('oldest_download_wait_seconds', 'Oldest queued download wait.', 1),
    'download_average_seconds': ('download_average_seconds', 'Process lifetime mean download duration.', 1),
    'processing_average_seconds': ('processing_average_seconds', 'Process lifetime mean processing duration.', 1),
    'uptime_seconds': ('uptime_seconds', 'Agent process uptime.', 1),
    'network_rx_bytes_per_second': ('network_receive_bytes_per_second', 'Host receive throughput from agent samples.', 1),
    'network_tx_bytes_per_second': ('network_transmit_bytes_per_second', 'Host transmit throughput from agent samples.', 1),
    'disk_busy_percent': ('disk_busy_ratio', 'Storage device busy fraction.', .01),
}
COUNTERS = {
    'processed_total': ('processed_total', 'Items processed by the current agent process.'),
    'found_total': ('found_total', 'Materials found by the current agent process.'),
    'final_errors_total': ('processing_errors_total', 'Final failures in the current agent process.'),
    'retries_total': ('retries_total', 'Retries in the current agent process.'),
    'http_requests_total': ('http_requests_total', 'HTTP requests including network errors in the current agent process.'),
    'http_network_errors': ('http_network_errors_total', 'Network errors in the current agent process.'),
}


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def gauge(name, help_text, value):
    return GaugeMetricFamily('les_' + name, help_text, value=value)


class CoordinatorCollector:
    def describe(self):
        # Registering a collector must not query an unavailable database.
        return []

    def collect(self):
        started = time.monotonic()
        close_old_connections()
        try:
            # Build the entire snapshot before yielding: database failures cannot
            # leak a partial, apparently successful snapshot or fabricated zeros.
            families = self.snapshot()
        except DatabaseError:
            logger.exception('Prometheus collection failed')
            yield gauge('exporter_collection_success', 'Whether the database snapshot succeeded.', 0)
        else:
            yield from families
            yield gauge('exporter_collection_success', 'Whether the database snapshot succeeded.', 1)
        finally:
            connections.close_all()
        yield gauge('exporter_collection_duration_seconds', 'Time spent collecting a snapshot.', time.monotonic() - started)

    def snapshot(self):
        now = timezone.now()
        now_seconds = now.timestamp()
        families = []
        for model, name, statuses in (
            (Job, 'jobs', Job.Status.values),
            (RangeChunk, 'chunks', RangeChunk.Status.values),
        ):
            counts = dict(model.objects.values('status').annotate(n=Count('pk')).values_list('status', 'n'))
            family = GaugeMetricFamily('les_' + name, 'Current database records by status.', labels=['status'])
            for status in statuses:
                family.add_metric([status], counts.get(status, 0))
            families.append(family)
        expired = RangeChunk.objects.filter(status=RangeChunk.Status.LEASED, lease_expires_at__lt=now).count()
        families.append(gauge('expired_leases', 'Leased chunks past their expiry time.', expired))

        def worker_gauge(name, help_text):
            family = GaugeMetricFamily('les_worker_' + name, help_text, labels=['worker'])
            families.append(family)
            return family

        enabled = worker_gauge('enabled', 'Whether the worker is enabled.')
        online = worker_gauge('online', 'Enabled worker with a heartbeat no older than 30 seconds.')
        heartbeat = worker_gauge('last_heartbeat_timestamp_seconds', 'Last heartbeat, or zero when never received.')
        sample_time = worker_gauge('sample_timestamp_seconds', 'Timestamp of the last telemetry sample, or zero.')
        fresh = worker_gauge('telemetry_fresh', 'Whether enabled worker telemetry and heartbeat are both fresh.')
        free = worker_gauge('storage_free_bytes', 'Free bytes from a fresh worker heartbeat.')
        minimum_free = worker_gauge('storage_min_free_bytes', 'Configured minimum free space in bytes.')
        gauges = {key: worker_gauge(name, help_text) for key, (name, help_text, _) in GAUGES.items()}
        counters = {}
        for key, (name, help_text) in COUNTERS.items():
            counters[key] = CounterMetricFamily('les_worker_' + name, help_text, labels=['worker'])
            families.append(counters[key])
        http = CounterMetricFamily('les_worker_http_responses_total', 'Responses in the current agent process.', labels=['worker', 'code'])
        families.append(http)
        workers = Worker.objects.only('pk', 'enabled', 'last_heartbeat_at', 'metrics', 'free_bytes', 'min_free_space_gb')
        for worker in workers.iterator():
            labels = [str(worker.pk)]
            last_seen = worker.last_heartbeat_at.timestamp() if worker.last_heartbeat_at else 0
            is_online = worker.enabled and bool(last_seen) and 0 <= now_seconds - last_seen <= FRESH_SECONDS
            metrics = worker.metrics if isinstance(worker.metrics, dict) else {}
            sampled_at = metrics.get('sampled_at', 0)
            sampled_at = sampled_at if number(sampled_at) else 0
            is_fresh = is_online and bool(sampled_at) and 0 <= now_seconds - sampled_at <= FRESH_SECONDS
            enabled.add_metric(labels, int(worker.enabled))
            online.add_metric(labels, int(is_online))
            heartbeat.add_metric(labels, last_seen)
            sample_time.add_metric(labels, sampled_at)
            fresh.add_metric(labels, int(is_fresh))
            minimum_free.add_metric(labels, worker.min_free_space_gb * 1024**3)
            if is_online and number(worker.free_bytes):
                free.add_metric(labels, worker.free_bytes)
            if not is_fresh:
                continue
            for key, (_, _, scale) in GAUGES.items():
                if number(metrics.get(key)):
                    gauges[key].add_metric(labels, metrics[key] * scale)
            for key, family in counters.items():
                if number(metrics.get(key)):
                    family.add_metric(labels, metrics[key])
            counts = metrics.get('http_status_counts', {})
            if isinstance(counts, dict):
                for code, count in counts.items():
                    if isinstance(code, str) and len(code) == 3 and code.isascii() and code.isdigit() and '100' <= code <= '599' and number(count):
                        http.add_metric(labels + [code], count)
        return families


def metrics_application():
    registry = CollectorRegistry()
    registry.register(CoordinatorCollector())
    prometheus_app = make_wsgi_app(registry, disable_compression=True)

    def application(environ, start_response):
        if environ.get('PATH_INFO') != '/metrics':
            start_response('404 Not Found', [('Content-Type', 'text/plain')])
            return [b'Not Found\n']
        return prometheus_app(environ, start_response)

    return application

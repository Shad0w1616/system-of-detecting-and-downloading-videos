import io
from datetime import timedelta
from unittest.mock import patch

from django.db import OperationalError
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.parser import text_string_to_metric_families

from .models import Job, RangeChunk, Worker
from .prometheus_metrics import CoordinatorCollector, metrics_application


class PrometheusTests(TestCase):
    def setUp(self):
        self.worker = Worker.objects.create(
            name='private-name', host='192.0.2.10', ssh_user='private-user',
            storage_path='/private/storage', token_hash='private-token',
            last_heartbeat_at=timezone.now(), free_bytes=8 * 1024**3,
            metrics={'sampled_at': timezone.now().timestamp(), 'cpu_percent': 25,
                     'ram_used_bytes': 100, 'ram_total_bytes': 1000,
                     'processed_total': 20, 'final_errors_total': 2,
                     'http_status_counts': {'200': 30, '429': 2}},
        )

    def scrape(self):
        registry = CollectorRegistry()
        registry.register(CoordinatorCollector())
        body = generate_latest(registry).decode()
        samples = {(sample.name, tuple(sorted(sample.labels.items()))): sample.value
                   for family in text_string_to_metric_families(body) for sample in family.samples}
        return body, samples

    def value(self, samples, name, **labels):
        return samples[(name, tuple(sorted(labels.items())))]

    def test_snapshot_types_units_and_no_private_labels(self):
        body, samples = self.scrape()
        worker = str(self.worker.pk)
        self.assertEqual(self.value(samples, 'les_exporter_collection_success'), 1)
        self.assertEqual(self.value(samples, 'les_worker_cpu_usage_ratio', worker=worker), .25)
        self.assertEqual(self.value(samples, 'les_worker_processing_errors_total', worker=worker), 2)
        self.assertEqual(self.value(samples, 'les_worker_http_responses_total', worker=worker, code='429'), 2)
        self.assertEqual(self.value(samples, 'les_worker_storage_free_bytes', worker=worker), 8 * 1024**3)
        self.assertIn('# TYPE les_worker_processed_total counter', body)
        self.assertEqual(self.value(samples, 'les_jobs', status='running'), 0)
        for secret in ('private-name', 'private-user', 'private-token', '/private/storage', '192.0.2.10'):
            self.assertNotIn(secret, body)

    def test_offline_snapshot_is_not_presented_as_live(self):
        self.worker.last_heartbeat_at = timezone.now() - timedelta(seconds=90)
        self.worker.save()
        _, samples = self.scrape()
        worker = str(self.worker.pk)
        self.assertEqual(self.value(samples, 'les_worker_online', worker=worker), 0)
        self.assertEqual(self.value(samples, 'les_worker_telemetry_fresh', worker=worker), 0)
        self.assertNotIn(('les_worker_cpu_usage_ratio', (('worker', worker),)), samples)
        self.assertNotIn(('les_worker_storage_free_bytes', (('worker', worker),)), samples)

    def test_fresh_heartbeat_cannot_revive_old_telemetry(self):
        self.worker.metrics['sampled_at'] = (timezone.now() - timedelta(minutes=5)).timestamp()
        self.worker.save()
        _, samples = self.scrape()
        worker = str(self.worker.pk)
        self.assertEqual(self.value(samples, 'les_worker_online', worker=worker), 1)
        self.assertEqual(self.value(samples, 'les_worker_telemetry_fresh', worker=worker), 0)
        self.assertNotIn(('les_worker_processed_total', (('worker', worker),)), samples)

    def test_disabled_and_never_seen_workers(self):
        self.worker.enabled = False
        self.worker.last_heartbeat_at = None
        self.worker.save()
        _, samples = self.scrape()
        worker = str(self.worker.pk)
        for name in ('enabled', 'online', 'telemetry_fresh', 'last_heartbeat_timestamp_seconds'):
            self.assertEqual(self.value(samples, 'les_worker_' + name, worker=worker), 0)

    def test_restart_exports_new_counter_and_deleted_worker_disappears(self):
        self.scrape()
        self.worker.metrics['processed_total'] = 1
        self.worker.metrics['uptime_seconds'] = 1
        self.worker.save()
        _, samples = self.scrape()
        self.assertEqual(self.value(samples, 'les_worker_processed_total', worker=str(self.worker.pk)), 1)
        self.worker.delete()
        _, samples = self.scrape()
        self.assertFalse(any(name.startswith('les_worker_') for name, _ in samples))

    def test_invalid_or_missing_optional_values_are_omitted(self):
        self.worker.metrics.update(cpu_percent=True, ram_used_bytes=-1, ram_total_bytes=None,
                                   http_status_counts={'bad': 3, '600': 1, '200': True},
                                   arbitrary_metric=123)
        self.worker.save()
        body, samples = self.scrape()
        self.assertNotIn('arbitrary_metric', body)
        self.assertFalse(any(name == 'les_worker_cpu_usage_ratio' for name, _ in samples))
        self.assertFalse(any(name == 'les_worker_http_responses_total' for name, _ in samples))

    def test_database_failure_does_not_export_partial_or_zero_business_values(self):
        with patch('API.prometheus_metrics.Worker.objects.only', side_effect=OperationalError('unavailable')):
            with self.assertLogs('API.prometheus_metrics', level='ERROR'):
                _, samples = self.scrape()
        self.assertEqual(self.value(samples, 'les_exporter_collection_success'), 0)
        self.assertEqual(len(samples), 2)

    def test_registration_does_not_access_database(self):
        with self.assertNumQueries(0):
            metrics_application()

    def test_job_statuses_and_expired_leases_are_database_gauges(self):
        user = get_user_model().objects.create(username='metrics-fixture')
        job = Job.objects.create(name='fixture', created_by=user, status=Job.Status.RUNNING)
        RangeChunk.objects.create(job=job, range_start=1, range_end=5,
                                  status=RangeChunk.Status.LEASED,
                                  lease_expires_at=timezone.now() - timedelta(seconds=1))
        RangeChunk.objects.create(job=job, range_start=6, range_end=10,
                                  status=RangeChunk.Status.COMPLETED,
                                  lease_expires_at=timezone.now() - timedelta(seconds=1))
        _, samples = self.scrape()
        self.assertEqual(self.value(samples, 'les_jobs', status='running'), 1)
        self.assertEqual(self.value(samples, 'les_chunks', status='leased'), 1)
        self.assertEqual(self.value(samples, 'les_expired_leases'), 1)

    def test_only_internal_metrics_path_is_served(self):
        statuses = []
        environ = {'PATH_INFO': '/', 'REQUEST_METHOD': 'GET', 'wsgi.input': io.BytesIO()}
        body = b''.join(metrics_application()(environ, lambda status, headers: statuses.append(status)))
        self.assertEqual(statuses, ['404 Not Found'])
        self.assertEqual(body, b'Not Found\n')

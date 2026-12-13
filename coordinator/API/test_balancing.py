from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from . import test_agents
from .agent_services import lease
from .agent_services import report, recover
from .balancing import capacity, allocation
from .telemetry import interval_metrics


class BalancingTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def test_slow_processing_gets_smaller_queue(self):
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'max_parallel': 8, 'processing_average_seconds': 120}
        slow = allocation(self.worker, 8, 1000)
        self.worker.metrics['processing_average_seconds'] = 1
        fast = allocation(self.worker, 8, 1000)
        self.assertLess(slow['block_size'], fast['block_size'])

    def test_pressure_reduces_queue_but_does_not_starve(self):
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'max_parallel': 8}
        normal = allocation(self.worker, 8, 1000)['block_size']
        for metric in ('disk_busy_percent', 'download_queue_size', 'active_downloads', 'recent_http_429',
                       'network_rx_bytes_per_second_drop'):
            self.worker.metrics = {'max_parallel': 8, metric: 90}
            decision = allocation(self.worker, 8, 1000)
            self.assertGreaterEqual(decision['block_size'], 1)
            self.assertLess(decision['block_size'], normal, metric)

    def test_heartbeat_does_not_refresh_old_measurements(self):
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'cpu_percent': 99, 'sampled_at': timezone.now().timestamp() - 60}
        self.assertGreater(allocation(self.worker, 8, 1000)['block_size'], 0)

    def test_network_drop_requires_busy_samples_and_same_process(self):
        previous = {'uptime_seconds': 100, 'active_downloads': 1,
                    'network_rx_bytes_per_second': 1024**2}
        current = {'uptime_seconds': 105, 'active_downloads': 1,
                   'network_rx_bytes_per_second': 1024}
        key = 'network_rx_bytes_per_second_drop'
        self.assertEqual(interval_metrics(previous, current, 5)[key], 1)
        current['active_downloads'] = 0
        self.assertNotIn(key, interval_metrics(previous, current, 5))
        current.update(active_downloads=1, uptime_seconds=1)
        self.assertNotIn(key, interval_metrics(previous, current, 5))

    def test_active_lease_is_replayed_even_under_pressure(self):
        first = lease(self.worker.pk)
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'cpu_percent': 99}
        self.worker.save()
        self.assertEqual(lease(self.worker.pk).pk, first.pk)
        decision = self.job.events.get(action='leased').details['allocation']
        self.assertEqual(decision['assigned_size'], first.range_end - first.range_start + 1)

    def test_different_speeds_keep_ranges_contiguous(self):
        self.job.refresh_from_db()
        self.job.chunk_size = 1000
        self.job.range_end = 999
        self.job.save()
        for worker, duration in ((self.worker, 120), (self.other, 1)):
            worker.last_heartbeat_at = timezone.now()
            worker.metrics = {'max_parallel': 8, 'processing_average_seconds': duration}
            worker.save()
        slow = lease(self.worker.pk)
        fast = lease(self.other.pk)
        self.assertEqual(fast.range_start, slow.range_end + 1)
        self.assertGreater(fast.range_end - fast.range_start, slow.range_end - slow.range_start)
        self.job.refresh_from_db()
        self.assertEqual(self.job.next_id, fast.range_end + 1)

    def test_capacity_and_stale_metrics(self):
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'max_parallel': 2, 'active_operations': 1}
        self.assertEqual(capacity(self.worker, 8), 1)
        self.worker.metrics['cpu_percent'] = 98
        self.assertEqual(capacity(self.worker, 8), 0)
        self.worker.last_heartbeat_at -= timedelta(seconds=30)
        self.assertEqual(capacity(self.worker, 8), self.worker.threads or 8)

    def test_busy_worker_does_not_take_new_work(self):
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'cpu_percent': 99}
        self.worker.save()
        self.assertIsNone(lease(self.worker.pk))
        self.assertIsNotNone(lease(self.other.pk))

    def test_small_chunks_leave_work_for_other_workers(self):
        self.job.refresh_from_db()
        self.job.chunk_size = 1000
        self.job.range_end = 100
        self.job.save()
        self.worker.last_heartbeat_at = timezone.now()
        self.worker.metrics = {'max_parallel': 1}
        self.worker.save()
        first = lease(self.worker.pk)
        second = lease(self.other.pk)
        self.assertEqual(first.range_end - first.range_start + 1, 4)
        self.assertEqual(second.range_start, first.range_end + 1)
        self.assertEqual(lease(self.worker.pk).pk, first.pk)

    def test_expired_lease_keeps_observed_operations_once(self):
        chunk = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'activity': [
            {'external_id': 0, 'status': 'downloading', 'attempt': 1, 'bytes': 123}]})
        chunk.refresh_from_db()
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save()
        self.job.refresh_from_db()
        recover(self.job)
        recover(self.job)
        events = self.job.events.filter(action='operations_interrupted')
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.get().details['operations'][0]['bytes'], 123)

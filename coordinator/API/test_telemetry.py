from django.test import TestCase, override_settings
from django.core.exceptions import ValidationError
from . import test_agents
from .telemetry import interval_metrics, save_telemetry


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TelemetryTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def test_recent_rates_restart_and_stale_samples(self):
        previous = {'uptime_seconds': 10, 'processed_total': 100, 'http_requests_total': 100,
                    'http_status_counts': {'200': 90, '429': 10}, 'processed_per_second': 10}
        current = {'uptime_seconds': 15, 'processed_total': 105, 'http_requests_total': 110,
                   'http_status_counts': {'200': 97, '429': 13}, 'active_operations': 1}
        rate = interval_metrics(previous, current, 5)
        self.assertEqual(rate['http_requests_per_second'], 2)
        self.assertEqual(rate['processed_per_second'], 1)
        self.assertEqual(rate['recent_http_429'], 3)
        self.assertEqual(rate['speed_drop'], 1)
        self.assertEqual(interval_metrics(previous, current, 100), {})
        self.assertEqual(interval_metrics(current, previous, 5), {})

    def test_status_map_and_bounded_metrics(self):
        info = {'version': '0.5.0', 'protocol': 2, 'metrics': {
            'http_status_counts': {'200': 3, '429': 1}, 'active_downloads': 2,
            'download_average_seconds': 1.5, 'disk_busy_percent': 15}}
        save_telemetry(self.worker, info)
        self.assertEqual(self.worker.metrics['http_status_counts']['429'], 1)
        for invalid in ({'bad': 1}, {'200': True}, {'200': -1}, {'200': float('nan')}):
            info['metrics']['http_status_counts'] = invalid
            with self.assertRaises(ValidationError):
                save_telemetry(self.worker, info)

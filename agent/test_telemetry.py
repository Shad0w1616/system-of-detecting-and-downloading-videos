import unittest
from unittest.mock import patch
from types import SimpleNamespace
from .telemetry import Sampler


class TelemetryTests(unittest.TestCase):
    def test_negotiation_and_http_distribution(self):
        sampler = Sampler(4)
        sampler.http_result(200, .1)
        sampler.http_result(429, .2)
        sampler.http_result(None, .3)
        sampler.result('failed', 2)
        sampler.count('retries_total')
        sampler.timing('download', 3)
        self.assertNotIn('http_status_counts', sampler.sample()['metrics'])
        metrics = sampler.sample(extended=True)['metrics']
        self.assertEqual(metrics['http_status_counts'], {'200': 1, '429': 1})
        self.assertEqual(metrics['http_requests_total'], 3)
        self.assertEqual(metrics['http_network_errors'], 1)
        self.assertEqual(metrics['processed_total'], 1)
        self.assertEqual(metrics['final_errors_total'], 1)
        self.assertEqual(metrics['download_average_seconds'], 3)

    def test_io_rates_and_counter_reset(self):
        sampler = Sampler(1)
        with patch('agent.telemetry.time.monotonic', side_effect=[10, 12, 14]):
            first = {'network_rx_bytes': 100}
            sampler.io_metrics(first)
            second = {'network_rx_bytes': 300}
            sampler.io_metrics(second)
            third = {'network_rx_bytes': 0}
            sampler.io_metrics(third)
        self.assertNotIn('network_rx_bytes_per_second', first)
        self.assertEqual(second['network_rx_bytes_per_second'], 100)
        self.assertNotIn('network_rx_bytes_per_second', third)

    def test_storage_total_is_reported(self):
        sampler = Sampler(1, '/storage')
        with patch('agent.telemetry.shutil.disk_usage', return_value=SimpleNamespace(total=123456)):
            self.assertEqual(sampler.sample(extended=True)['metrics']['disk_total_bytes'], 123456)

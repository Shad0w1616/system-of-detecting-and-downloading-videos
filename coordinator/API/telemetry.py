import math
import re
from django.core.exceptions import ValidationError
from .models import WorkerMetric
from django.utils import timezone


def interval_metrics(previous, current, seconds):
    if not 1 <= seconds <= 60 or current.get('uptime_seconds', 0) <= previous.get('uptime_seconds', 0):
        return {}
    result = {}
    for field, output in [('http_requests_total', 'http_requests_per_second'), ('processed_total', 'processed_per_second')]:
        if field in current and field in previous and current[field] >= previous[field]:
            result[output] = round((current[field] - previous[field]) / seconds, 3)
    old, new = previous.get('http_status_counts', {}), current.get('http_status_counts', {})
    counts = {code: value - old.get(code, 0) for code, value in new.items()
              if 'http_status_counts' in previous and value >= old.get(code, 0)}
    result['recent_http_429'] = counts.get('429', 0)
    result['recent_http_5xx'] = sum(value for code, value in counts.items() if code.startswith('5'))
    for field in ('final_errors_total', 'http_network_errors'):
        if field in previous and field in current and current[field] >= previous[field]:
            result['recent_' + field] = current[field] - previous[field]
    if previous.get('processed_per_second', 0) >= 1 and result.get('processed_per_second', 0) < previous['processed_per_second'] * .25 and current.get('active_operations', 0):
        result['speed_drop'] = 1
    # Compare only consecutive busy samples from the same agent process. An idle
    # interface or disk is not evidence of congestion; do not probe the network.
    for field in ('network_rx_bytes_per_second', 'disk_write_bytes_per_second'):
        if (previous.get('active_downloads', 0) and current.get('active_downloads', 0)
                and field in previous and field in current):
            baseline = previous.get(field + '_baseline', previous[field])
            result[field + '_baseline'] = baseline * .8 + current[field] * .2
            if baseline > 65536 and current[field] < baseline * .25:
                result[field + '_drop'] = 1
    return result

LIMITS = {'uptime_seconds': 10**10, 'max_parallel': 100, 'active_operations': 100,
          'cpu_count': 100000, 'cpu_percent': 100, 'ram_total_bytes': 2**63-2,
          'ram_used_bytes': 2**63-2, 'swap_used_bytes': 2**63-2, 'disk_total_bytes': 2**63-2, 'load_average': 10**8,
          'open_files': 10**9, 'network_rx_bytes': 2**63-2, 'network_tx_bytes': 2**63-2}
LIMITS.update({key: 2**63-2 for key in ('http_requests_total', 'http_network_errors',
    'process_read_bytes', 'process_write_bytes', 'network_rx_bytes_per_second',
    'network_tx_bytes_per_second', 'process_read_bytes_per_second', 'process_write_bytes_per_second',
    'socket_fds', 'disk_read_bytes', 'disk_write_bytes', 'disk_busy_ms',
    'disk_read_bytes_per_second', 'disk_write_bytes_per_second', 'tcp_established')})
LIMITS['http_average_headers_seconds'] = 10**9
LIMITS['disk_busy_percent'] = 100
LIMITS.update({key: 2**63-2 for key in ('processed_total', 'final_errors_total', 'retries_total', 'found_total')})
LIMITS.update({key: 10**10 for key in ('check_average_seconds', 'download_average_seconds',
    'processing_average_seconds', 'oldest_download_wait_seconds')})
LIMITS.update({key: 100 for key in ('active_checks', 'active_downloads', 'download_queue_size')})


def save_telemetry(worker, info):
    if not isinstance(info, dict) or set(info) != {'version', 'protocol', 'metrics'}:
        raise ValidationError('Некорректные сведения об агенте.')
    if not isinstance(info['version'], str) or not re.fullmatch(r'[0-9A-Za-z.\-]{1,32}', info['version']):
        raise ValidationError('Некорректная версия агента.')
    if type(info['protocol']) is not int or not 1 <= info['protocol'] <= 100:
        raise ValidationError('Некорректная версия протокола.')
    values = info['metrics']
    if not isinstance(values, dict) or set(values) - set(LIMITS) - {'http_status_counts'}:
        raise ValidationError('Неизвестные метрики.')
    for name, number in values.items():
        if name == 'http_status_counts':
            if (not isinstance(number, dict) or len(number) > 500 or any(
                    not isinstance(code, str) or not re.fullmatch('[1-5][0-9]{2}', code)
                    or type(count) is not int or not 0 <= count <= 2**63-2 for code, count in number.items())):
                raise ValidationError('Некорректные счётчики HTTP-статусов.')
            continue
        if type(number) not in (int, float) or not math.isfinite(number) or not 0 <= number <= LIMITS[name]:
            raise ValidationError(f'Некорректная метрика {name}.')
    values = dict(values)
    previous = worker.metric_samples.order_by('-pk').first()
    if previous:
        values.update(interval_metrics(previous.values, values, (timezone.now() - previous.created_at).total_seconds()))
    values['sampled_at'] = timezone.now().timestamp()
    worker.agent_version, worker.agent_protocol, worker.metrics = info['version'], info['protocol'], values
    worker.save(update_fields=['agent_version', 'agent_protocol', 'metrics'])
    WorkerMetric.objects.create(worker=worker, values=values)
    # Bounded retention: latest hour at a five-second heartbeat.
    old = list(worker.metric_samples.order_by('-pk').values_list('pk', flat=True)[720:721])
    if old:
        worker.metric_samples.filter(pk__lte=old[0]).delete()

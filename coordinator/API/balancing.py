"""Bound new assignments by available worker capacity; never revoke running work."""
from datetime import timedelta
import math
from django.utils import timezone


def fresh_metrics(worker):
    fresh = worker.last_heartbeat_at and worker.last_heartbeat_at >= timezone.now() - timedelta(seconds=20)
    metrics = worker.metrics if fresh else {}
    sampled = metrics.get('sampled_at')
    if sampled and timezone.now().timestamp() - sampled > 20:
        return {}
    return metrics


def capacity(worker, default_threads):
    configured = worker.threads or default_threads
    metrics = fresh_metrics(worker)
    local = max(1, int(metrics.get('max_parallel', configured)))
    available = max(0, min(configured, local) - int(metrics.get('active_operations', 0)))
    if metrics.get('cpu_percent', 0) >= 95:
        return 0
    total = metrics.get('ram_total_bytes', 0)
    if total and metrics.get('ram_used_bytes', 0) / total >= .95:
        return 0
    return available


def allocation(worker, default_threads, chunk_size, max_downloads=2):
    """Estimate a short queue; observed throughput is not a link capacity test."""
    slots = capacity(worker, default_threads)
    size = min(chunk_size, slots * 4)
    reasons = []
    metrics = fresh_metrics(worker)
    duration = metrics.get('processing_average_seconds', 0)
    if duration > 0 and slots:
        size = min(size, max(1, math.ceil(slots * 30 / duration)))
        reasons.append('Время обработки: очередь примерно на 30 секунд')
    total = metrics.get('ram_total_bytes', 0)
    pressure = (metrics.get('cpu_percent', 0) >= 85 or
                (total and metrics.get('ram_used_bytes', 0) / total >= .85))
    if pressure:
        size //= 2
        reasons.append('Высокая загрузка CPU или памяти')
    if metrics.get('disk_busy_percent', 0) >= 85:
        size //= 2
        reasons.append('Диск занят более 85% времени')
    if metrics.get('download_queue_size', 0) or metrics.get('active_downloads', 0) >= max_downloads:
        size //= 2
        reasons.append('Заняты места скачивания или есть очередь')
    if metrics.get('network_rx_bytes_per_second_drop'):
        size //= 2
        reasons.append('Скорость приёма сети упала относительно предыдущих загрузок')
    if metrics.get('disk_write_bytes_per_second_drop') and metrics.get('disk_busy_percent', 0) >= 50:
        size //= 2
        reasons.append('Скорость записи занятого диска снизилась')
    if any(metrics.get(key, 0) >= 3 for key in
           ('recent_http_429', 'recent_http_5xx', 'recent_final_errors_total', 'recent_http_network_errors')):
        size //= 2
        reasons.append('Недавние ошибки: уменьшена следующая порция')
    if slots == 0:
        reasons.append('Нет свободной вычислительной ёмкости')
    return {'slots': slots, 'block_size': max(1, size) if slots else 0,
            'reasons': reasons or ['Стандартная очередь по свободным потокам']}

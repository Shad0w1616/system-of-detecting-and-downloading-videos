"""Read-only status explanations and bounded dashboard aggregates."""
from datetime import timedelta
from django.db.models import BigIntegerField, Count, Min, Prefetch, Q, Sum
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone

from .job_config import display_options, effective_end
from .models import Job, MaterialMetadata, RangeChunk, Worker


def job_summary(job, activity):
    now = timezone.now()
    size = job.items.aggregate(value=Sum(Cast('file_info__size', BigIntegerField())))['value'] or 0
    elapsed = max(1, ((job.updated_at if job.status in ('completed', 'stopped', 'failed') else now)
                      - (job.started_at or now)).total_seconds())
    counts = {row['status']: row['number'] for row in job.items.values('status').annotate(number=Count('pk'))}
    workers = list(job.workers.all())
    warnings = []
    reasons = {'NO_AVAILABLE_WORKERS': 'Задание остановлено: истекло время ожидания доступных агентов.',
               'INVALID_JOB_CONFIGURATION': 'Задание остановлено из-за ошибки конфигурации. Создайте задание с корректными настройками.',
               'TIME_LIMIT': 'Достигнут лимит времени задания.',
               'CONSECUTIVE_MISSING': 'Достигнут предел подряд отсутствующих ID.',
               'USER_STOP': 'Задание остановлено пользователем.'}
    if job.stop_reason:
        warnings.append(reasons.get(job.stop_reason, job.stop_reason))
    if job.status == 'running' and job.unavailable_since:
        warnings.append('Идёт отсчёт времени без доступных агентов с ' + job.unavailable_since.isoformat())
    available = 0
    for worker in workers:
        reason = None
        if not worker.enabled:
            reason = 'отключён'
        elif not worker.last_heartbeat_at or worker.last_heartbeat_at < now - timedelta(seconds=60):
            reason = 'нет heartbeat'
        elif worker.free_bytes is None:
            reason = 'нет сведений о диске'
        elif worker.free_bytes < worker.min_free_space_gb * 1024**3:
            reason = 'свободного места меньше резерва'
        if reason:
            warnings.append(f'{worker.name}: {reason}')
        else:
            available += 1
    if not workers:
        warnings.append('Не назначены рабочие серверы.')
    if job.throttle_until and job.throttle_until > now:
        warnings.append('Источник ограничивает запросы. Включена общая задержка задания.')
    if job.status == 'running' and not available:
        warnings.append('Задание ожидает доступного сервера.')
    recent = job.items.filter(created_at__gte=now - timedelta(seconds=60)).count()
    if (job.status == 'running' and job.started_at and job.started_at < now - timedelta(minutes=5)
            and not job.items.filter(created_at__gte=now - timedelta(minutes=5)).exists()
            and activity and all(entry.get('bytes_per_second') == 0 for entry in activity)):
        warnings.append('Нет подтверждённых результатов 5 минут и нет прироста файлов в последнем отчёте.')
    return {'downloaded_bytes': size, 'average_ids_per_second': round(sum(counts.values()) / elapsed, 3),
            'average_bytes_per_second': round(size / elapsed), 'active_operations': len(activity),
            'current_ids_per_second': round(recent / min(60, elapsed), 3),
            'current_download_bytes_per_second': sum(entry.get('bytes_per_second') or 0 for entry in activity),
            'active_checks': sum(entry['status'] == 'checking' for entry in activity),
            'active_downloads': sum(entry['status'] == 'downloading' for entry in activity),
            'found_materials': job.items.filter(discovered_at__isnull=False).count(),
            'available_workers': available, 'counts': counts, 'warnings': warnings}


def dashboard_snapshot(query='', state='', page_number=1):
    """Return one bounded, query-efficient live snapshot for the main panel."""
    now = timezone.now()
    live_since = now - timedelta(seconds=20)
    recent_since = now - timedelta(seconds=60)
    live_chunks = RangeChunk.objects.filter(
        status='leased', lease_expires_at__gt=now, activity_at__gte=live_since,
    ).only('job_id', 'leased_by_id', 'activity', 'activity_at')
    pending_chunks = RangeChunk.objects.filter(status='pending').only('job_id', 'created_at')
    jobs = (Job.objects.annotate(
        processed_count=Count('items', distinct=True),
        failure_count=Count('items', filter=Q(items__status='failed'), distinct=True),
        download_count=Count('items', filter=Q(items__status='completed'), distinct=True),
        found_count=Count('items', filter=Q(items__discovered_at__isnull=False), distinct=True),
        recent_count=Count('items', filter=Q(items__created_at__gte=recent_since), distinct=True),
        downloaded_size=Coalesce(Sum(Cast('items__file_info__size', BigIntegerField())), 0,
                                 output_field=BigIntegerField()),
    ).prefetch_related('workers',
        Prefetch('chunks', queryset=live_chunks, to_attr='live_chunks'),
        Prefetch('chunks', queryset=pending_chunks, to_attr='pending_chunks'),
    ).order_by('-pk'))
    if query:
        jobs = jobs.filter(name__icontains=query[:200])
    if state in Job.Status.values:
        jobs = jobs.filter(status=state)
    total_jobs = jobs.count()
    page_number = max(1, int(page_number or 1))
    page_count = max(1, (total_jobs + 19) // 20)
    page_number = min(page_number, page_count)
    jobs = list(jobs[(page_number - 1) * 20:page_number * 20])
    material_counts = {row['job_id']: row['number'] for row in
        MaterialMetadata.objects.filter(job_id__in=[job.pk for job in jobs]).values('job_id').annotate(number=Count('pk'))}
    online_since = now - timedelta(seconds=60)
    rows = []
    for job in jobs:
        activities = [entry for chunk in job.live_chunks for entry in chunk.activity]
        options, error = display_options(job.options)
        total = (job.target_count if job.target_count is not None else
                 None if error or (job.range_end is None and not options['max_ids']) else
                 effective_end(job, options) - job.range_start + 1)
        elapsed = max(1, ((job.updated_at if job.status in ('completed', 'stopped', 'failed') else now)
                          - (job.started_at or now)).total_seconds())
        average_ids = job.processed_count / elapsed
        active_workers = sum(bool(worker.enabled and worker.last_heartbeat_at
            and worker.last_heartbeat_at >= online_since) for worker in job.workers.all())
        oldest = min((chunk.created_at for chunk in job.pending_chunks), default=None)
        rows.append({
            'id': job.pk, 'name': job.name, 'status': job.status,
            'range_start': job.range_start, 'range_end': job.range_end,
            'processed_ids': job.processed_count, 'total_ids': total,
            'progress_percent': round(job.processed_count * 100 / total, 1) if total else None,
            'found_materials': max(material_counts.get(job.pk, 0), job.found_count),
            'completed_downloads': job.download_count, 'failed_ids': job.failure_count,
            'downloaded_bytes': job.downloaded_size,
            'current_ids_per_second': round(job.recent_count / min(60, elapsed), 3),
            'average_ids_per_second': round(average_ids, 3),
            'current_download_bytes_per_second': sum(entry.get('bytes_per_second') or 0 for entry in activities),
            'average_bytes_per_second': round(job.downloaded_size / elapsed),
            'active_operations': len(activities), 'active_workers': active_workers,
            'eta_seconds': (round(max(0, total - job.processed_count) / average_ids)
                            if total is not None and average_ids > 0 and job.status == 'running' else None),
            'oldest_queue_wait_seconds': round((now - oldest).total_seconds()) if oldest else None,
        })
    online_workers = list(Worker.objects.filter(enabled=True, last_heartbeat_at__gte=online_since).only('metrics'))
    # The coordinator-wide queue age must not depend on dashboard search filters
    # or on the bounded list of jobs rendered in the table.
    oldest_pending = RangeChunk.objects.filter(
        status='pending', job__status__in=['running', 'pausing'],
    ).aggregate(value=Min('created_at'))['value']
    overview = {
        'running': Job.objects.filter(status='running').count(),
        'paused': Job.objects.filter(status__in=['paused', 'pausing']).count(),
        'completed': Job.objects.filter(status='completed').count(),
        'online': len(online_workers),
        'active_threads': sum(int(worker.metrics.get('active_operations', 0)) for worker in online_workers),
        'oldest_queue_wait_seconds': round((now - oldest_pending).total_seconds()) if oldest_pending else None,
    }
    return {'overview': overview, 'jobs': rows,
            'page_number': page_number, 'page_count': page_count, 'total_jobs': total_jobs}

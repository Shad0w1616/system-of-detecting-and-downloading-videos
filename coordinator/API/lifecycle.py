"""Termination rules; caller holds the job lock within a transaction."""
from datetime import timedelta
from django.utils import timezone
from .models import Event
from .interruptions import record_interruption


def finish(job, reason, failed=False):
    if job.status in ('completed', 'stopped', 'failed'):
        return
    for chunk in job.chunks.filter(status='leased'):
        record_interruption(chunk, reason)
    job.chunks.filter(status__in=['pending', 'leased']).update(status='cancelled', activity=[], updated_at=timezone.now())
    job.status = 'failed' if failed else 'stopped'
    job.stop_reason = reason
    job.save(update_fields=['status', 'stop_reason', 'updated_at'])
    Event.objects.create(job=job, action='automatic_stop', details={'reason': reason, 'status': job.status})


def check_availability(job, options):
    if job.status != 'running':
        return
    now = timezone.now()
    usable = any(w.enabled and w.last_heartbeat_at and w.last_heartbeat_at >= now - timedelta(seconds=60)
                 and w.agent_protocol == 3 and w.free_bytes is not None
                 and w.free_bytes >= w.min_free_space_gb * 1024**3 for w in job.workers.all())
    if usable or not options['stop_without_workers_seconds']:
        if job.unavailable_since:
            job.unavailable_since = None
            job.save(update_fields=['unavailable_since'])
    elif job.unavailable_since is None:
        job.unavailable_since = now
        job.save(update_fields=['unavailable_since'])
    elif (now - job.unavailable_since).total_seconds() >= options['stop_without_workers_seconds']:
        finish(job, 'NO_AVAILABLE_WORKERS')

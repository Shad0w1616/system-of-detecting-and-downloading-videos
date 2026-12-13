"""Explicit sparse retry jobs; original terminal results remain immutable."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from .models import Job, ItemRetry, RangeChunk, Event
from .services import TransitionError, MAX_ID, transition_job
from .job_config import validate_options


@transaction.atomic
def retry_failed(job_id, actor, identifiers=None):
    if not actor.has_perms(['API.change_job', 'API.add_job']):
        raise PermissionDenied
    source = Job.objects.select_for_update().get(pk=job_id)
    failed = source.items.filter(status='failed').order_by('external_id')
    if identifiers is not None:
        if (not isinstance(identifiers, list) or not identifiers or len(identifiers) > 1000
                or any(type(n) is not int or not 0 <= n <= MAX_ID for n in identifiers)):
            raise ValidationError('Выберите от 1 до 1000 ошибочных ID.')
        failed = failed.filter(external_id__in=set(identifiers))
        if failed.count() != len(set(identifiers)):
            raise ValidationError('Повтор разрешён только для failed-элементов этого задания.')
    pending = list(failed.filter(retry__isnull=True))
    if not pending:
        existing = list(ItemRetry.objects.filter(source__in=failed).values_list('job_id', flat=True).distinct())
        if len(existing) == 1:
            return Job.objects.get(pk=existing[0]), False
        raise TransitionError('Новых ошибок для повтора нет. Откройте связанные задания повторов.')
    workers = list(source.workers.filter(enabled=True))
    if not workers:
        raise TransitionError('Назначьте исходному заданию хотя бы один включённый сервер.')
    options = validate_options(source.options)
    # The explicit subset defines completion, not numeric distance between IDs.
    options.update(max_ids=0, stop_on_consecutive_missing=0)
    job = Job.objects.create(name=f'Повтор #{source.pk}: {source.name}'[:200],
        range_start=pending[0].external_id, range_end=pending[-1].external_id,
        next_id=pending[-1].external_id + 1, target_count=len(pending),
        chunk_size=source.chunk_size, options=options, retry_of=source, created_by=actor)
    job.workers.set(workers)
    # Single-ID blocks never allocate successful IDs lying between errors.
    RangeChunk.objects.bulk_create([RangeChunk(job=job, range_start=item.external_id,
        range_end=item.external_id, next_id=item.external_id) for item in pending])
    ItemRetry.objects.bulk_create([ItemRetry(source=item, job=job) for item in pending])
    Event.objects.create(job=source, actor=actor, action='retry_created', details={'retry_job_id': job.pk, 'count': len(pending)})
    Event.objects.create(job=job, actor=actor, action='created', details={'source_job_id': source.pk, 'count': len(pending)})
    transition_job(job.pk, 'start', actor)
    job.refresh_from_db()
    return job, True

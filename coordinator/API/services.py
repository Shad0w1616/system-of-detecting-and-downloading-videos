import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from .job_config import validate_options

from .models import Event, Job, RangeChunk, Worker
from .interruptions import record_interruption

MAX_ID = 2**63 - 2  # Reserve space for the cursor after the final identifier.


def parse_range(value):
    """Parse inclusive bounds; None denotes an open upper bound."""
    if not isinstance(value, str):
        raise ValidationError('range должен быть строкой.')
    value = value.strip()
    if not value:
        return 0, None
    if re.fullmatch(r'[0-9]+', value):
        start, end = '0', value
    else:
        match = re.fullmatch(r'\[\s*([0-9]+)\s*,\s*([0-9]*)\s*\]', value)
        if not match:
            raise ValidationError('Используйте A, [A,B], [A,] или пустую строку.')
        start, end = match.groups()
    if len(start) > 19 or len(end) > 19:
        raise ValidationError('Граница диапазона слишком велика.')
    start, end = int(start), int(end) if end else None
    if start > MAX_ID or (end is not None and (end > MAX_ID or end < start)):
        raise ValidationError('Неверные границы диапазона.')
    return start, end


@transaction.atomic
def create_job(data, actor):
    unknown = set(data) - {'name', 'range', 'chunk_size', 'worker_ids', 'options'}
    if unknown:
        raise ValidationError('Неизвестные поля: ' + ', '.join(sorted(unknown)))
    name = data.get('name')
    if not isinstance(name, str) or not name.strip():
        raise ValidationError('Укажите название задания.')
    if 'range' not in data:
        raise ValidationError('Укажите range; пустая строка означает открытый диапазон.')
    start, end = parse_range(data['range'])
    size = data.get('chunk_size', 1000)
    if type(size) is not int or not 1 <= size <= 10000:
        raise ValidationError('chunk_size должен быть целым числом от 1 до 10000.')
    ids = data.get('worker_ids', [])
    if not isinstance(ids, list) or any(type(pk) is not int or not 1 <= pk <= MAX_ID for pk in ids):
        raise ValidationError('worker_ids должен быть списком положительных целых чисел.')
    workers = list(Worker.objects.filter(pk__in=ids))
    if any(worker.playback.get('storage_only') for worker in workers):
        raise ValidationError('Сервер хранилища не выполняет задания скачивания.')
    if len(workers) != len(set(ids)):
        raise ValidationError('Один из серверов не найден.')
    job = Job(name=name.strip(), range_start=start, range_end=end, next_id=start,
              chunk_size=size, created_by=actor, options=validate_options(data.get('options', {})))
    job.full_clean()
    job.save()
    job.workers.set(workers)
    Event.objects.create(job=job, actor=actor, action='created')
    return job


class TransitionError(Exception):
    pass


@transaction.atomic
def update_job(job_id, data, actor):
    job = Job.objects.select_for_update().get(pk=job_id)
    if job.status not in ('created', 'running', 'pausing', 'paused'):
        raise TransitionError('Завершённое или останавливаемое задание менять нельзя.')
    if set(data) - {'name', 'worker_ids', 'options'}:
        raise ValidationError('Диапазон и размер блока после создания не изменяются.')
    before = {'name': job.name, 'worker_ids': list(job.workers.values_list('pk', flat=True)), 'options': job.options}
    if 'name' in data:
        if not isinstance(data['name'], str) or not data['name'].strip():
            raise ValidationError('Укажите название задания.')
        job.name = data['name'].strip()
    if 'options' in data:
        options = validate_options(data['options'])
        previous = validate_options(job.options)
        if job.chunks.exists() and any(options[key] != previous[key] for key in ('max_ids', 'max_seconds', 'stop_on_consecutive_missing')):
            raise ValidationError('Условия завершения нельзя менять после выдачи первого блока.')
        job.options = options
    if 'worker_ids' in data:
        ids = data['worker_ids']
        if not isinstance(ids, list) or not ids or any(type(pk) is not int or not 1 <= pk <= MAX_ID for pk in ids):
            raise ValidationError('Выберите хотя бы один сервер.')
        workers = list(Worker.objects.filter(pk__in=ids, enabled=True))
        if any(worker.playback.get('storage_only') for worker in workers):
            raise ValidationError('Сервер хранилища не выполняет задания скачивания.')
        if len(workers) != len(set(ids)):
            raise ValidationError('Сервер не найден или отключён.')
        removed = set(before['worker_ids']) - set(ids)
        for chunk in job.chunks.filter(status='leased', leased_by_id__in=removed):
            record_interruption(chunk, 'worker_removed')
            chunk.status = 'pending'
            chunk.activity = []
            chunk.save(update_fields=['status', 'activity'])
            Event.objects.create(job=job, actor=actor, action='lease_revoked', details={
                'chunk_id': chunk.pk, 'worker_id': chunk.leased_by_id})
        job.workers.set(workers)
    job.full_clean()
    job.save()
    Event.objects.create(job=job, actor=actor, action='settings_changed', details={
        'before': before, 'after': {'name': job.name, 'worker_ids': list(job.workers.values_list('pk', flat=True)), 'options': job.options}})
    return job


@transaction.atomic
def transition_job(job_id, action, actor):
    job = Job.objects.select_for_update().get(pk=job_id)
    allowed = {'start': {'created'}, 'pause': {'running'}, 'resume': {'paused', 'pausing'},
               'stop': {'created', 'running', 'pausing', 'paused'}}
    if action not in allowed or job.status not in allowed[action]:
        raise TransitionError(f'Действие {action} недоступно для состояния {job.status}.')
    previous = job.status
    job.unavailable_since = None
    job.stop_reason = ''
    if action in {'start', 'resume'}:
        validate_options(job.options)
        if not job.workers.filter(enabled=True).exists():
            raise TransitionError('Назначьте хотя бы один включённый сервер.')
        job.status = Job.Status.RUNNING
        if job.started_at is None:
            job.started_at = timezone.now()
    else:
        active = job.chunks.filter(status=RangeChunk.Status.LEASED).exists()
        if action == 'pause':
            job.status = Job.Status.PAUSING if active else Job.Status.PAUSED
        else:
            job.stop_reason = 'USER_STOP'
            job.status = Job.Status.STOPPING if active else Job.Status.STOPPED
            job.chunks.filter(status=RangeChunk.Status.PENDING).update(status=RangeChunk.Status.CANCELLED, updated_at=timezone.now())
    job.save(update_fields=['status', 'updated_at', 'started_at', 'unavailable_since', 'stop_reason'])
    Event.objects.create(job=job, actor=actor, action=action,
                         details={'from': previous, 'to': job.status})
    return job

from datetime import timedelta
from pathlib import PurePosixPath
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Download, DownloadAttempt, Event, FileRecord, Item, Job, RangeChunk, Worker
from .result_details import parse_details
from .materials import complete_metadata
from .telemetry import save_telemetry
from .services import MAX_ID, TransitionError
from .job_config import effective_end, validate_options
from .balancing import allocation
from .interruptions import record_interruption
from .lifecycle import finish, check_availability

LEASE_SECONDS = 60


def check_missing_limit(job):
    """Walk confirmed IDs in numeric order, never in completion order."""
    limit = validate_options(job.options)['stop_on_consecutive_missing']
    if not limit or job.status not in ('running', 'pausing'):
        return False
    cursor = job.missing_cursor if job.missing_cursor is not None else job.range_start
    for item in job.items.filter(external_id__gte=cursor).order_by('external_id').only('external_id', 'status').iterator(chunk_size=1000):
        if item.external_id != cursor:
            break
        cursor += 1
        job.missing_streak = job.missing_streak + 1 if item.status == 'not_found' else 0
        if job.missing_streak >= limit:
            finish(job, 'CONSECUTIVE_MISSING')
            Event.objects.create(job=job, action='missing_limit', details={
                'count': limit, 'last_id': item.external_id, 'external_id': item.external_id})
            break
    job.missing_cursor = cursor
    job.save(update_fields=['missing_cursor', 'missing_streak', 'status', 'updated_at'])
    return job.status == 'stopped'


def settle(job):
    """Caller holds the job lock."""
    if job.chunks.filter(status='leased').exists():
        return
    target = {'pausing': 'paused', 'stopping': 'stopped'}.get(job.status)
    if job.status == 'running' and job.next_id > effective_end(job) and not job.chunks.exclude(status='completed').exists():
        target = 'completed'
    if target:
        job.status = target
        job.save(update_fields=['status', 'updated_at'])
        Event.objects.create(job=job, action=target)


def recover(job):
    if job.status in ('completed', 'stopped', 'failed'):
        return
    try:
        options = validate_options(job.options)
    except ValidationError:
        finish(job, 'INVALID_JOB_CONFIGURATION', failed=True)
        return
    seconds = options['max_seconds']
    if job.status == 'running' and seconds and job.started_at and (timezone.now() - job.started_at).total_seconds() >= seconds:
        job.status = 'stopping'
        job.stop_reason = 'TIME_LIMIT'
        job.save(update_fields=['status', 'stop_reason', 'updated_at'])
        job.chunks.filter(status='pending').update(status='cancelled', updated_at=timezone.now())
        Event.objects.create(job=job, action='time_limit', details={'seconds': seconds})
    for chunk in job.chunks.filter(status='leased', lease_expires_at__lte=timezone.now()):
        record_interruption(chunk, 'lease_expired')
        chunk.status = 'cancelled' if job.status in ('stopping', 'stopped') else 'pending'
        chunk.save(update_fields=['status'])
        Event.objects.create(job=job, action='lease_expired', details={
            'chunk_id': chunk.pk, 'worker_id': chunk.leased_by_id, 'attempt': chunk.attempt})
    settle(job)
    check_availability(job, options)


@transaction.atomic
def lease(worker_id):
    worker = Worker.objects.select_for_update().get(pk=worker_id)
    if worker.playback.get('storage_only'):
        return None
    if not worker.enabled:
        raise TransitionError('Сервер отключён.')
    # One outstanding block per worker; replay a lost lease response.
    for job in Job.objects.select_for_update().filter(workers=worker).order_by('pk'):
        recover(job)
        active = job.chunks.filter(status='leased', leased_by=worker).first()
        if active:
            return active
    if worker.free_bytes is None or worker.free_bytes < worker.min_free_space_gb * 1024**3:
        return None
    for job in Job.objects.select_for_update().filter(workers=worker, status='running').order_by('pk'):
        options = validate_options(job.options)
        decision = allocation(worker, options['threads'], job.chunk_size, options['max_downloads'])
        if not decision['slots']:
            continue
        # An expired lease retains its previous owner as an affinity hint. After
        # a coordinator restart this lets every returning agent recover its own
        # local media cache. If that agent stays offline, any other agent still
        # falls back to the oldest pending block below.
        chunk = job.chunks.filter(status='pending', leased_by=worker).order_by('range_start').first()
        affinity = chunk is not None
        if chunk is None:
            chunk = job.chunks.filter(status='pending').order_by('range_start').first()
        if chunk is None:
            end = effective_end(job)
            if job.next_id > end:
                continue
            # Keep short queues so slow agents cannot monopolize large ranges.
            last = min(end, job.next_id + decision['block_size'] - 1)
            chunk = RangeChunk.objects.create(job=job, range_start=job.next_id, range_end=last)
            job.next_id = last + 1
            job.save(update_fields=['next_id', 'updated_at'])
        chunk.status = 'leased'
        chunk.leased_by = worker
        chunk.attempt += 1
        chunk.activity = []
        chunk.activity_at = None
        issued_at = timezone.now()
        chunk.leased_at = issued_at
        chunk.lease_expires_at = issued_at + timedelta(seconds=LEASE_SECONDS)
        chunk.save()
        if affinity:
            decision['reasons'].append('Возврат прежнего блока для локальной докачки')
        decision['assigned_size'] = chunk.range_end - chunk.range_start + 1
        Event.objects.create(job=job, action='leased', details={'chunk_id': chunk.pk, 'worker_id': worker.pk, 'attempt': chunk.attempt, 'allocation': decision})
        return chunk
    return None


@transaction.atomic
def report(worker_id, data):
    worker = Worker.objects.select_for_update().get(pk=worker_id)
    if not worker.enabled:
        raise TransitionError('Сервер отключён.')
    worker.last_heartbeat_at = timezone.now()
    if 'free_bytes' in data:
        if type(data['free_bytes']) is not int or not 0 <= data['free_bytes'] <= MAX_ID:
            raise ValidationError('Некорректный free_bytes.')
        worker.free_bytes = data['free_bytes']
    worker.save(update_fields=['last_heartbeat_at', 'free_bytes'])
    if 'agent_info' in data:
        save_telemetry(worker, data['agent_info'])
    if 'chunk_id' not in data:
        if set(data) - {'free_bytes', 'agent_info'}:
            raise ValidationError('Для отчёта нужен chunk_id.')
        return {'command': 'idle', 'features': ['agent_info', 'attempt_events', 'extended_metrics', 'extended_states', 'material_metadata'], 'protocol': 3}
    if type(data['chunk_id']) is not int or not 1 <= data['chunk_id'] <= MAX_ID or type(data.get('attempt')) is not int:
        raise ValidationError('Укажите chunk_id и attempt.')
    chunk_ref = RangeChunk.objects.get(pk=data['chunk_id'])
    job = Job.objects.select_for_update().get(pk=chunk_ref.job_id)
    chunk = RangeChunk.objects.get(pk=chunk_ref.pk)
    if chunk.leased_by_id != worker_id or chunk.attempt != data['attempt']:
        raise TransitionError('Устаревшая или чужая аренда.')
    if chunk.status == 'completed':
        return {'command': 'done'}
    if chunk.status == 'cancelled' and job.status in ('stopping', 'stopped', 'failed'):
        return {'command': 'stop', 'reason': job.stop_reason}
    if chunk.status != 'leased' or chunk.lease_expires_at <= timezone.now():
        raise TransitionError('Аренда истекла.')
    recover(job)
    if job.status in ('stopping', 'stopped', 'failed'):
        chunk.refresh_from_db()
        if chunk.status == 'cancelled':
            return {'command': 'stop', 'reason': job.stop_reason}
        record_interruption(chunk, 'job_stopped')
        chunk.status = 'cancelled'
        chunk.save(update_fields=['status'])
        settle(job)
        return {'command': 'stop', 'reason': job.stop_reason}
    if 'activity' in data:
        activity = data['activity']
        if not isinstance(activity, list) or len(activity) > 100:
            raise ValidationError('activity: не более 100 операций.')
        seen = set()
        for entry in activity:
            if (not isinstance(entry, dict)
                    or set(entry) - {'external_id', 'status', 'bytes', 'attempt', 'title', 'assembled_bytes', 'cached_bytes'}
                    or not {'external_id', 'status', 'bytes', 'attempt'} <= set(entry)):
                raise ValidationError('Некорректная операция.')
            identifier = entry['external_id']
            if type(identifier) is not int or not chunk.range_start <= identifier <= chunk.range_end or identifier in seen:
                raise ValidationError('Некорректный ID операции.')
            seen.add(identifier)
            if entry['status'] not in ('checking', 'found', 'rate_limited', 'download_queued', 'downloading', 'verifying', 'retry_wait'):
                raise ValidationError('Некорректный статус операции.')
            if type(entry['bytes']) is not int or not 0 <= entry['bytes'] <= MAX_ID:
                raise ValidationError('Некорректный объём операции.')
            for field in ('assembled_bytes', 'cached_bytes'):
                if field in entry and (type(entry[field]) is not int or not 0 <= entry[field] <= MAX_ID):
                    raise ValidationError('Некорректный объём файла или кэша.')
            if type(entry['attempt']) is not int or not 1 <= entry['attempt'] <= 100:
                raise ValidationError('Некорректная попытка операции.')
            if 'title' in entry and (not isinstance(entry['title'], str) or len(entry['title']) > 1000):
                raise ValidationError('Некорректное название операции.')
        observed_at = timezone.now()
        elapsed = (observed_at - chunk.activity_at).total_seconds() if chunk.activity_at else None
        previous = {entry['external_id']: entry for entry in chunk.activity}
        measured = []
        for entry in activity:
            prior = previous.get(entry['external_id'])
            speed = None
            if (elapsed is not None and 0 < elapsed <= 20 and prior
                    and entry['status'] == prior['status'] == 'downloading'
                    and entry['attempt'] == prior['attempt'] and entry['bytes'] >= prior['bytes']):
                speed = round((entry['bytes'] - prior['bytes']) / elapsed)
            measured.append({**entry, 'bytes_per_second': speed})
        chunk.activity = measured
        chunk.activity_at = observed_at
    results = data.get('results', [])
    if not isinstance(results, list) or len(results) > 1000:
        raise ValidationError('results: не более 1000 результатов.')
    for result in results:
        if not isinstance(result, dict) or set(result) - {'external_id', 'status', 'title', 'source_url', 'hls_url', 'file_info', 'error_code', 'attempts', 'discovered_at', 'downloaded_at'}:
            raise ValidationError('Некорректный результат.')
        identifier = result.get('external_id')
        if type(identifier) is not int or not chunk.range_start <= identifier <= chunk.range_end:
            raise ValidationError('Идентификатор вне блока.')
        if result.get('status') not in {'completed', 'not_found', 'forbidden', 'failed', 'skipped'}:
            raise ValidationError('Неверный статус результата.')
        for field in ('title', 'hls_url', 'source_url'):
            if field in result and not isinstance(result[field], str):
                raise ValidationError(f'{field} должен быть строкой.')
        code = result.get('error_code', '')
        if not isinstance(code, str) or (code and not re.fullmatch(r'[A-Z0-9_]{1,40}', code)):
            raise ValidationError('Некорректный код ошибки.')
        info = result.get('file_info', {})
        if not isinstance(info, dict) or set(info) - {'local_path', 'size', 'sha256', 'mime_type'}:
            raise ValidationError('Некорректные сведения о файле.')
        if info:
            if result['status'] not in ('completed', 'skipped') or set(info) != {'local_path', 'size', 'sha256', 'mime_type'}:
                raise ValidationError('Сведения о файле должны быть полными и относиться к завершённой загрузке.')
            path = info['local_path']
            root = PurePosixPath(worker.storage_path)
            if (not isinstance(path, str) or len(path) > 2048 or '\x00' in path
                    or not PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts
                    or not root.is_absolute() or not PurePosixPath(path).is_relative_to(root)
                    or PurePosixPath(path) == root):
                raise ValidationError('Путь файла вне каталога сервера.')
            if type(info['size']) is not int or not 0 < info['size'] <= MAX_ID:
                raise ValidationError('Некорректный размер файла.')
            if not isinstance(info['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', info['sha256']):
                raise ValidationError('Некорректная контрольная сумма.')
            if info['mime_type'] != 'video/mp4':
                raise ValidationError('Неподдерживаемый MIME-тип.')
        fields, attempts = parse_details(result)
        complete_metadata(job, identifier, fields)
        item = Item(job=job, chunk=chunk, worker=worker, **fields)
        # Replayed terminal results never overwrite already confirmed records.
        if not Item.objects.filter(job=job, external_id=identifier).exists():
            item.full_clean()
            item.save()
            DownloadAttempt.objects.bulk_create([DownloadAttempt(item=item, **entry) for entry in attempts])
            download = Download.objects.create(
                item=item,
                worker=worker,
                status=item.status,
                started_at=attempts[0]['started_at'] if attempts else item.discovered_at,
                finished_at=attempts[-1]['finished_at'] if attempts else item.downloaded_at,
            )
            if info:
                FileRecord.objects.create(
                    download=download,
                    storage_path=info['local_path'],
                    size=info['size'],
                    mime_type=info['mime_type'],
                    sha256=info['sha256'],
                )
    chunk.advance_checkpoint()
    if chunk.next_id == chunk.range_end + 1:
        chunk.status = 'completed'
    if 'drained' in data:
        if type(data['drained']) is not bool:
            raise ValidationError('drained должен быть логическим значением.')
        if data['drained'] and job.status == 'pausing' and chunk.status != 'completed':
            if data.get('activity'):
                raise ValidationError('Нельзя освободить блок с активными операциями.')
            chunk.status = 'pending'
            chunk.activity = []
    chunk.lease_expires_at = timezone.now() + timedelta(seconds=LEASE_SECONDS)
    chunk.save(update_fields=['status', 'lease_expires_at', 'activity', 'activity_at', 'next_id'])
    if check_missing_limit(job):
        return {'command': 'stop', 'reason': job.stop_reason}
    settle(job)
    command = 'done' if chunk.status in ('completed', 'pending') else ('drain' if job.status == 'pausing' and 'drained' in data else 'continue')
    options = validate_options(job.options)
    return {'command': command, 'lease_expires_at': chunk.lease_expires_at, 'threads': worker.threads or options['threads']}

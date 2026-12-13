import re
import uuid
from django.core.exceptions import ValidationError
from django.db import transaction
from .models import AttemptReceipt, RangeChunk, Event, Item
from .result_details import timestamp
from .materials import remember, complete_metadata


@transaction.atomic
def receive(worker_id, data):
    events = data.get('events')
    if set(data) != {'events'} or not isinstance(events, list) or len(events) > 100:
        raise ValidationError('Ожидается до 100 событий попыток.')
    for entry in events:
        if not isinstance(entry, dict) or set(entry) - {'metadata'} != {'event_id', 'at', 'chunk_id', 'lease_attempt', 'external_id', 'number', 'state', 'error_code'}:
            raise ValidationError('Некорректное событие попытки.')
        try:
            identity = uuid.UUID(entry['event_id'])
        except (ValueError, TypeError, AttributeError):
            raise ValidationError('Некорректный event_id.')
        timestamp(entry['at'])
        for key in ('chunk_id', 'lease_attempt', 'external_id', 'number'):
            if type(entry[key]) is not int or not 0 <= entry[key] <= 2**63-2:
                raise ValidationError('Некорректный идентификатор попытки.')
        if not 1 <= entry['number'] <= 100 or entry['state'] not in ('started', 'checking', 'found', 'download_queued',
                'downloading', 'verifying', 'retry_wait', 'rate_limited', 'interrupted', 'failed',
                'completed', 'not_found', 'forbidden', 'skipped', 'cancelled'):
            raise ValidationError('Некорректное состояние попытки.')
        if not isinstance(entry['error_code'], str) or not re.fullmatch('[A-Z0-9_]{0,40}', entry['error_code']):
            raise ValidationError('Некорректный код ошибки.')
        if AttemptReceipt.objects.filter(worker_id=worker_id, event_id=identity).exists():
            continue
        chunk = RangeChunk.objects.get(pk=entry['chunk_id'])
        if not chunk.range_start <= entry['external_id'] <= chunk.range_end:
            raise ValidationError('ID вне блока.')
        # Accept replay from an expired/reassigned lease, only from its recorded owner.
        if not Event.objects.filter(job_id=chunk.job_id, action='leased',
                details__chunk_id=chunk.pk, details__worker_id=worker_id,
                details__attempt=entry['lease_attempt']).exists():
            raise ValidationError('Попытка не принадлежит серверу.')
        if 'metadata' in entry:
            remember(chunk, worker_id, entry)
        # Signed source URLs belong in metadata, never the searchable event log.
        details = {**{k: v for k, v in entry.items() if k != 'metadata'}, 'worker_id': worker_id}
        stopped = chunk.job.status in ('stopped', 'stopping', 'failed')
        if stopped and entry['state'] == 'interrupted':
            # A permit rejection or restart can happen before the agent receives
            # the stop command. Preserve its diagnosis and resolve the final state.
            details.update(state='cancelled', interruption_code=entry['error_code'],
                           error_code=chunk.job.stop_reason or 'JOB_STOPPED')
        event = Event.objects.create(job_id=chunk.job_id, action='agent_attempt', details=details)
        AttemptReceipt.objects.create(worker_id=worker_id, event_id=identity, audit_event=event)
        # Only explicit cancellation of an already stopped job is terminal.
        # Lost leases and agent restarts remain retryable interruptions.
        if details['state'] == 'cancelled' and stopped:
            Item.objects.get_or_create(job_id=chunk.job_id, external_id=entry['external_id'], defaults=complete_metadata(
                chunk.job, entry['external_id'], {'chunk': chunk, 'worker_id': worker_id,
                'status': 'cancelled', 'error_code': details['error_code']}))
            chunk.advance_checkpoint()
            chunk.save(update_fields=['next_id'])
    return {'accepted': len(events)}

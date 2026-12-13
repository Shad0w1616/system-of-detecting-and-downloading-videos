from datetime import timedelta
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from .job_config import validate_options
from .models import Job, RangeChunk, RequestBudget
from .services import TransitionError, MAX_ID


@transaction.atomic
def permit(worker_id, data):
    if set(data) - {'chunk_id', 'attempt', 'limited_seconds'}:
        raise ValidationError('Неизвестные поля разрешения.')
    if type(data.get('chunk_id')) is not int or not 1 <= data['chunk_id'] <= MAX_ID or type(data.get('attempt')) is not int:
        raise ValidationError('Укажите аренду.')
    ref = RangeChunk.objects.get(pk=data['chunk_id'])
    job = Job.objects.select_for_update().get(pk=ref.job_id)
    chunk = RangeChunk.objects.get(pk=ref.pk)
    now = timezone.now()
    if (chunk.leased_by_id != worker_id or chunk.attempt != data['attempt'] or chunk.status != 'leased'
            or chunk.lease_expires_at <= now or job.status not in ('running', 'pausing')):
        raise TransitionError('Аренда недействительна.')
    if 'limited_seconds' in data:
        delay = data['limited_seconds']
        if type(delay) is not int or not 1 <= delay <= 86400:
            raise ValidationError('Некорректная задержка.')
        job.throttle_until = max(job.throttle_until or now, now + timedelta(seconds=delay))
        job.save(update_fields=['throttle_until'])
        return {'allowed': False, 'wait_seconds': delay}
    budget = RequestBudget.objects.select_for_update().get(name='global')
    ready = max(budget.next_request_at or now, job.next_request_at or now, job.throttle_until or now)
    if ready > now:
        return {'allowed': False, 'wait_seconds': min(60, (ready - now).total_seconds())}
    budget.next_request_at = now + timedelta(seconds=1 / settings.LES_GLOBAL_RATE_RPS)
    budget.save(update_fields=['next_request_at'])
    job.next_request_at = now + timedelta(seconds=1 / validate_options(job.options)['global_rate_rps'])
    job.save(update_fields=['next_request_at'])
    return {'allowed': True, 'wait_seconds': 0}

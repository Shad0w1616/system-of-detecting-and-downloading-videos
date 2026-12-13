import json
import re
import hashlib
import threading
from collections import OrderedDict
from functools import wraps

from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .agent_services import lease, report
from .models import Job, RangeChunk, Worker, WorkerAudit
from .services import MAX_ID, TransitionError
from .job_config import validate_options
from .rate_services import permit
from .attempt_events import receive


_verified_tokens = OrderedDict()
_token_lock = threading.Lock()


def verify_agent_token(token, encoded):
    # Cache successes only; never keep plaintext credentials. The current database
    # hash is part of the key, so rotating a token invalidates it immediately.
    key = (encoded, hashlib.sha256(token.encode()).digest())
    with _token_lock:
        if key in _verified_tokens:
            _verified_tokens.move_to_end(key)
            return True
    if not check_password(token, encoded):
        return False
    with _token_lock:
        _verified_tokens[key] = True
        if len(_verified_tokens) > 512:
            _verified_tokens.popitem(last=False)
    return True


def agent_endpoint(view):
    @csrf_exempt  # Agent authentication uses a Bearer token, never session cookies.
    @require_POST
    @wraps(view)
    def wrapped(request, worker_id):
        if worker_id > MAX_ID:
            return JsonResponse({'error': 'Unauthorized'}, status=401)
        worker = Worker.objects.filter(pk=worker_id, enabled=True).first()
        auth = request.headers.get('Authorization', '')
        if not worker or not auth.startswith('Bearer ') or not worker.token_hash or not verify_agent_token(auth[7:], worker.token_hash):
            return JsonResponse({'error': 'Unauthorized'}, status=401)
        if request.content_type != 'application/json':
            return JsonResponse({'error': 'Expected application/json'}, status=415)
        try:
            data = json.loads(request.body)
            if not isinstance(data, dict):
                raise ValidationError('Ожидается объект JSON.')
            return JsonResponse(view(worker_id, data))
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'error': 'Invalid JSON'}, status=400)
        except ValidationError as exc:
            return JsonResponse({'errors': exc.messages}, status=400)
        except RangeChunk.DoesNotExist:
            return JsonResponse({'error': 'Блок не найден.'}, status=404)
        except TransitionError as exc:
            return JsonResponse({'error': str(exc)}, status=409)
    return wrapped


@agent_endpoint
def playback_register(worker_id, data):
    if (not {'port', 'fingerprint', 'token'} <= set(data)
            or set(data) - {'port', 'fingerprint', 'token', 'storage_id', 'storage_only'}
            or type(data['port']) is not int or not 1024 <= data['port'] <= 65535
            or not isinstance(data['fingerprint'], str)
            or not re.fullmatch('[a-f0-9]{64}', data['fingerprint'])
            or not isinstance(data['token'], str)
            or not re.fullmatch('[A-Za-z0-9_-]{32,128}', data['token'])):
        raise ValidationError('Некорректные параметры просмотра.')
    if ('storage_id' in data and (not isinstance(data['storage_id'], str)
            or not re.fullmatch('[A-Za-z0-9_-]{8,80}', data['storage_id']))
            or ('storage_only' in data and (type(data['storage_only']) is not bool or 'storage_id' not in data))):
        raise ValidationError('Некорректный идентификатор хранилища.')
    Worker.objects.filter(pk=worker_id).update(playback=data)
    return {'registered': True}


@agent_endpoint
def publish_check(worker_id, data):
    if set(data) != {'chunk_id', 'attempt', 'external_id'} or any(type(v) is not int or v < 0 or v > MAX_ID for v in data.values()):
        raise ValidationError('Укажите блок, попытку и ID.')
    with transaction.atomic():
        job_id = RangeChunk.objects.values_list('job_id', flat=True).get(pk=data['chunk_id'])
        job = Job.objects.select_for_update().get(pk=job_id)
        chunk = RangeChunk.objects.select_for_update().get(pk=data['chunk_id'])
        if (chunk.status != 'leased' or chunk.leased_by_id != worker_id or chunk.attempt != data['attempt']
                or not chunk.lease_expires_at or chunk.lease_expires_at <= timezone.now()
                or job.status not in ('running', 'pausing')
                or not chunk.range_start <= data['external_id'] <= chunk.range_end):
            raise TransitionError('Аренда больше не разрешает публикацию файла.')
    return {'allowed': True}


@agent_endpoint
def heartbeat(worker_id, data):
    if set(data) - {'free_bytes', 'chunk_id', 'attempt', 'results', 'activity', 'drained', 'agent_info'}:
        raise ValidationError('Неизвестные поля отчёта.')
    return report(worker_id, data)


@agent_endpoint
def register(worker_id, data):
    return register_data(worker_id, data)


def register_data(worker_id, data):
    if set(data) != {'storage_path', 'agent_info'}:
        raise ValidationError('Укажите storage_path и agent_info.')
    if not isinstance(data['storage_path'], str) or not isinstance(data['agent_info'], dict):
        raise ValidationError('Некорректные данные регистрации.')
    worker = Worker.objects.get(pk=worker_id)
    if data['storage_path'] != worker.storage_path:
        raise ValidationError('Каталог хранения не совпадает с настройкой сервера.')
    report(worker_id, {'agent_info': data['agent_info']})
    WorkerAudit.objects.create(
        worker=worker,
        action='registered',
        source='agent',
        details={
            'version': data['agent_info'].get('version', ''),
            'protocol': data['agent_info'].get('protocol'),
            'storage_path': data['storage_path'],
        },
    )
    return {'registered': True, 'protocol': 3}


@csrf_exempt
@require_POST
def register_compat(request):
    """Compatibility route from the proposed API: worker_id travels in JSON."""
    if request.content_type != 'application/json':
        return JsonResponse({'error': 'Expected application/json'}, status=415)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    if not isinstance(data, dict) or set(data) != {'worker_id', 'storage_path', 'agent_info'}:
        return JsonResponse({'error': 'Укажите worker_id, storage_path и agent_info.'}, status=400)
    worker_id = data.pop('worker_id')
    if type(worker_id) is not int or not 1 <= worker_id <= MAX_ID:
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    worker = Worker.objects.filter(pk=worker_id, enabled=True).first()
    auth = request.headers.get('Authorization', '')
    if (not worker or not auth.startswith('Bearer ') or not worker.token_hash
            or not verify_agent_token(auth[7:], worker.token_hash)):
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    try:
        return JsonResponse(register_data(worker_id, data))
    except ValidationError as exc:
        return JsonResponse({'errors': exc.messages}, status=400)


@agent_endpoint
def progress(worker_id, data):
    if set(data) - {'chunk_id', 'attempt', 'activity', 'free_bytes', 'agent_info', 'drained'}:
        raise ValidationError('Неизвестные поля progress.')
    if 'chunk_id' not in data or 'attempt' not in data:
        raise ValidationError('Укажите chunk_id и attempt.')
    return report(worker_id, data)


def terminal_report(worker_id, data, statuses):
    if set(data) - {'chunk_id', 'attempt', 'result', 'results', 'free_bytes', 'agent_info'}:
        raise ValidationError('Неизвестные поля результата.')
    if 'result' in data and 'results' in data:
        raise ValidationError('Передайте result или results.')
    normalized = dict(data)
    if 'result' in normalized:
        normalized['results'] = [normalized.pop('result')]
    results = normalized.get('results')
    if not isinstance(results, list) or not results:
        raise ValidationError('Передайте непустой список results.')
    if any(not isinstance(item, dict) or item.get('status') not in statuses for item in results):
        raise ValidationError('Статус результата не соответствует маршруту.')
    return report(worker_id, normalized)


@agent_endpoint
def complete(worker_id, data):
    return terminal_report(worker_id, data, {'completed', 'skipped'})


@agent_endpoint
def fail(worker_id, data):
    return terminal_report(worker_id, data, {'failed', 'not_found', 'forbidden'})


@agent_endpoint
def request_permit(worker_id, data):
    return permit(worker_id, data)


@agent_endpoint
def acquire(worker_id, data):
    if data:
        raise ValidationError('Ожидается пустой объект.')
    worker = Worker.objects.get(pk=worker_id)
    if worker.agent_protocol != 3:
        return {'chunk': None, 'upgrade_required': True, 'required_protocol': 3}
    chunk = lease(worker_id)
    if chunk is None:
        return {'chunk': None}
    options = validate_options(chunk.job.options)
    options['drain_supported'] = True
    options['telemetry_supported'] = True
    options['attempt_events'] = True
    options['extended_metrics'] = True
    options['extended_states'] = True
    options['material_metadata'] = True
    options['worker_name'] = worker.name
    return {'chunk': {'id': chunk.pk, 'job_id': chunk.job_id, 'range_start': chunk.range_start,
                      'range_end': chunk.range_end, 'attempt': chunk.attempt, 'next_id': chunk.next_id,
                      'leased_at': chunk.leased_at,
                      'lease_expires_at': chunk.lease_expires_at,
                      'confirmed_ids': list(chunk.items.values_list('external_id', flat=True))},
            'config': {**options, 'attempt_reports': True, 'request_permits': True, 'activity_reports': True, 'progress_details': True, 'result_details': True, 'threads': worker.threads or options['threads'], 'storage_path': worker.storage_path,
                       'min_free_space_gb': worker.min_free_space_gb, 'heartbeat_seconds': 15}}


@agent_endpoint
def attempt_events(worker_id, data):
    return receive(worker_id, data)

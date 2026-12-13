import json
from functools import wraps
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST
from .models import Job
from .services import MAX_ID, TransitionError, create_job, transition_job, update_job
from .job_config import effective_end, display_options
from .presentation import dashboard_snapshot, job_summary


def authorized(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if kwargs.get('job_id', 0) > MAX_ID:
            return JsonResponse({'error': 'Задание не найдено.'}, status=404)
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Требуется авторизация.'}, status=401)
        permission = 'view_job' if request.method == 'GET' else ('add_job' if view.__name__ == 'jobs' else 'change_job')
        if not request.user.has_perm('API.' + permission):
            return JsonResponse({'error': 'Недостаточно прав.'}, status=403)
        try:
            return view(request, *args, **kwargs)
        except Job.DoesNotExist:
            return JsonResponse({'error': 'Задание не найдено.'}, status=404)
        except ValidationError as exc:
            return JsonResponse({'errors': exc.messages}, status=400)
        except TransitionError as exc:
            return JsonResponse({'error': str(exc)}, status=409)
    return wrapped


def serialize(job):
    options, error = display_options(job.options)
    return {'id': job.pk, 'name': job.name, 'status': job.status,
            'stop_reason': job.stop_reason, 'unavailable_since': job.unavailable_since, 'configuration_error': error,
            'range_start': job.range_start, 'range_end': job.range_end,
            'retry_of': job.retry_of_id,
            'total_ids': job.target_count if job.target_count is not None else (None if error or (job.range_end is None and not options['max_ids']) else effective_end(job, options) - job.range_start + 1),
            'options': job.options if error else options,
            'chunk_size': job.chunk_size, 'worker_ids': [w.pk for w in job.workers.all()],
            'created_at': job.created_at, 'updated_at': job.updated_at}


@require_http_methods(['GET', 'POST'])
@authorized
def jobs(request):
    if request.method == 'GET':
        try:
            offset = int(request.GET.get('offset', '0'))
            if not 0 <= offset <= 2**31 - 1:
                raise ValueError
        except ValueError:
            raise ValidationError('Некорректный offset.')
        queryset = Job.objects.order_by('-pk').prefetch_related('workers')
        return JsonResponse({'count': queryset.count(), 'results': [serialize(j) for j in queryset[offset:offset + 100]]})
    if request.content_type != 'application/json':
        return JsonResponse({'error': 'Ожидается application/json.'}, status=415)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise ValidationError('Некорректный JSON.')
    if not isinstance(data, dict):
        raise ValidationError('Ожидается JSON-объект.')
    return JsonResponse(serialize(create_job(data, request.user)), status=201)


@require_http_methods(['GET'])
@authorized
def dashboard(request):
    query = request.GET.get('q', '').strip()[:200]
    state = request.GET.get('status', '')
    return JsonResponse(dashboard_snapshot(query, state))


@require_http_methods(['GET', 'PATCH'])
@authorized
def job_detail(request, job_id):
    if request.method == 'PATCH':
        if request.content_type != 'application/json':
            return JsonResponse({'error': 'Ожидается application/json.'}, status=415)
        try:
            data = json.loads(request.body)
        except (ValueError, UnicodeDecodeError):
            raise ValidationError('Некорректный JSON.')
        if not isinstance(data, dict):
            raise ValidationError('Ожидается JSON-объект.')
        return JsonResponse(serialize(update_job(job_id, data, request.user)))
    job = Job.objects.prefetch_related('workers').get(pk=job_id)
    data = serialize(job)
    data['processed_ids'] = job.items.count()
    data['completed_downloads'] = job.items.filter(status='completed').count()
    data['failed_ids'] = job.items.filter(status='failed').count()
    from django.utils import timezone
    from datetime import timedelta
    data['activity'] = []
    for chunk in job.chunks.filter(status='leased', lease_expires_at__gt=timezone.now(),
                                   activity_at__gte=timezone.now() - timedelta(seconds=20)):
        confirmed = set(chunk.items.values_list('external_id', flat=True))
        data['activity'].extend({**entry, 'worker_id': chunk.leased_by_id, 'updated_at': chunk.activity_at}
                                for entry in chunk.activity if entry['external_id'] not in confirmed)
    data.update(job_summary(job, data['activity']))
    rate = data['average_ids_per_second']
    data['eta_seconds'] = round(max(0, data['total_ids'] - data['processed_ids']) / rate) if data['total_ids'] is not None and rate > 0 and job.status == 'running' else None
    return JsonResponse(data)


@require_http_methods(['GET'])
@authorized
def job_items(request, job_id):
    job = Job.objects.get(pk=job_id)
    try:
        offset = int(request.GET.get('offset', '0'))
        if not 0 <= offset <= 2**31 - 1:
            raise ValueError
    except ValueError:
        raise ValidationError('Некорректный offset.')
    return JsonResponse({'count': job.items.count(), 'results': list(job.items.order_by('external_id').values(
        'external_id', 'status', 'title', 'hls_url', 'created_at', 'worker_id', 'file_info', 'error_code')[offset:offset + 100])})


@require_POST
@authorized
def job_action(request, job_id, action):
    return JsonResponse(serialize(transition_job(job_id, action, request.user)))


@require_http_methods(['GET'])
@authorized
def job_events(request, job_id):
    job = Job.objects.get(pk=job_id)
    return JsonResponse({'results': list(job.events.order_by('-pk').values(
        'id', 'level', 'component', 'action', 'result', 'worker_id', 'chunk_id',
        'external_id', 'details', 'actor_id', 'created_at')[:100])})

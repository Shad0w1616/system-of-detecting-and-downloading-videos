import json
from datetime import timedelta
from django.db.models import Case, Prefetch, When
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from .models import AgentDeployment, Worker, WorkerMetric
from .views import WorkerForm
from .worker_services import save_worker


def serialize(worker):
    online = bool(worker.enabled and worker.last_heartbeat_at and worker.last_heartbeat_at >= timezone.now() - timedelta(seconds=60))
    warning = None
    if worker.agent_protocol is not None and worker.agent_protocol != 3:
        warning = 'Несовместимая версия протокола'
    elif worker.free_bytes is not None and worker.free_bytes < worker.min_free_space_gb * 1024**3:
        warning = 'Свободного места меньше резерва'
    elif not worker.agent_version:
        warning = 'Агент не сообщает версию — обновите агент'
    elif online and worker.metrics.get('cpu_percent', 0) >= 95:
        warning = 'Высокая загрузка CPU'
    elif online and worker.metrics.get('ram_total_bytes', 0) and worker.metrics.get('ram_used_bytes', 0) / worker.metrics['ram_total_bytes'] >= .95:
        warning = 'Занято не менее 95% RAM — новые блоки временно не выдаются'
    elif online and worker.metrics.get('recent_http_429', 0) >= 3:
        warning = 'Источник ограничивает запросы: не менее 3 ответов 429 за последний интервал'
    elif online and worker.metrics.get('recent_http_5xx', 0) >= 5:
        warning = 'Рост ошибок источника: не менее 5 ответов 5xx за последний интервал'
    elif online and (worker.metrics.get('recent_final_errors_total', 0) >= 3 or worker.metrics.get('recent_http_network_errors', 0) >= 3):
        warning = 'Рост ошибок: не менее 3 сетевых или окончательных ошибок за последний интервал'
    elif online and worker.metrics.get('speed_drop'):
        warning = 'Скорость обработки упала более чем на 75% — проверьте текущие операции'
    block_object = worker.rangechunk_set.filter(status='leased', lease_expires_at__gt=timezone.now()).first()
    block = ({'id': block_object.pk, 'job_id': block_object.job_id, 'range_start': block_object.range_start,
              'range_end': block_object.range_end} if block_object else None)
    operations = []
    if block_object and block_object.activity_at and block_object.activity_at >= timezone.now() - timedelta(seconds=20):
        identifiers = [entry.get('external_id') for entry in block_object.activity]
        titles = dict(block_object.job.materials.filter(external_id__in=identifiers).values_list('external_id', 'title'))
        operations = [{**entry, 'title': entry.get('title') or titles.get(entry.get('external_id'), ''),
                       'chunk_id': block_object.pk, 'job_id': block_object.job_id}
                      for entry in block_object.activity]
    return {'id': worker.pk, 'name': worker.name, 'host': worker.host, 'enabled': worker.enabled,
            'online': online, 'last_heartbeat_at': worker.last_heartbeat_at, 'threads': worker.threads,
            'free_bytes': worker.free_bytes, 'reserve_gib': worker.min_free_space_gb,
            'version': worker.agent_version, 'protocol': worker.agent_protocol,
            'metrics': worker.metrics if online else {}, 'warning': warning, 'current_block': block,
            'current_operations': operations if online else []}


@require_http_methods(['GET', 'POST', 'PATCH'])
def workers_api(request, worker_id=None):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Требуется авторизация.'}, status=401)
    permission = 'view_worker' if request.method == 'GET' else ('add_worker' if request.method == 'POST' else 'change_worker')
    if not request.user.has_perm('API.' + permission):
        return JsonResponse({'error': 'Недостаточно прав.'}, status=403)
    worker = None
    if worker_id is not None:
        if worker_id > 2**63 - 2:
            return JsonResponse({'error': 'Сервер не найден.'}, status=404)
        worker = Worker.objects.filter(pk=worker_id).first()
        if worker is None:
            return JsonResponse({'error': 'Сервер не найден.'}, status=404)
    if request.method == 'GET':
        if worker is None and request.GET.get('panel') == '1':
            now = timezone.now()
            window = {'60': 60, '900': 900}.get(request.GET.get('window'), 300)
            timeline = WorkerMetric.objects.filter(created_at__gte=now - timedelta(seconds=window),
                                                         created_at__lte=now).order_by('created_at', 'pk')
            workers = Worker.objects.order_by('pk').prefetch_related(
                Prefetch('metric_samples', queryset=timeline, to_attr='panel_samples'))[:500]
            if request.user.has_perm('API.change_worker'):
                deployments = AgentDeployment.objects.order_by(
                    Case(When(status='running', then=0), When(status='queued', then=1), default=2), '-pk')
                workers = workers.prefetch_related(Prefetch(
                    'deployments', queryset=deployments[:1], to_attr='panel_deployments'))
            return JsonResponse({'sampled_at': now, 'results': [serialize_panel(w) for w in workers]})
        return JsonResponse(serialize(worker) if worker else {'results': [serialize(w) for w in Worker.objects.order_by('pk')[:500]]})
    if (request.method == 'PATCH' and not worker) or (request.method == 'POST' and worker):
        return JsonResponse({'error': 'Метод недоступен.'}, status=405)
    if request.content_type != 'application/json':
        return JsonResponse({'error': 'Ожидается application/json.'}, status=415)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Некорректный JSON.'}, status=400)
    allowed = WorkerForm.Meta.fields
    if not isinstance(data, dict) or set(data) - set(allowed):
        return JsonResponse({'error': 'Неизвестные поля.'}, status=400)
    previous = {name: getattr(worker, name) for name in allowed} if worker else {}
    form = WorkerForm({**previous, **data}, instance=worker)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    worker = save_worker(form.save(commit=False), request.user, 'api')
    return JsonResponse(serialize(worker), status=201 if request.method == 'POST' else 200)


def serialize_panel(worker):
    data = serialize(worker)
    fields = ('cpu_percent', 'ram_used_bytes', 'ram_total_bytes',
              'network_rx_bytes_per_second', 'network_tx_bytes_per_second',
              'disk_read_bytes_per_second', 'disk_write_bytes_per_second')
    data['history'] = [{'at': sample.created_at, 'metrics': {k: sample.values[k] for k in fields if k in sample.values}}
                       for sample in worker.panel_samples]
    data['storage_only'] = bool(worker.playback.get('storage_only'))
    deployments = getattr(worker, 'panel_deployments', ())
    if deployments:
        deployment = deployments[0]
        data['deployment'] = {'id': deployment.pk, 'action': deployment.get_action_display(),
                              'status': deployment.status, 'label': deployment.get_status_display(),
                              'done': deployment.steps_done, 'total': deployment.steps_total,
                              'step': deployment.current_step, 'output': deployment.output}
    return data


@require_http_methods(['GET'])
def metrics_api(request, worker_id):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Требуется авторизация.'}, status=401)
    if not request.user.has_perm('API.view_worker'):
        return JsonResponse({'error': 'Недостаточно прав.'}, status=403)
    if worker_id > 2**63 - 2:
        return JsonResponse({'error': 'Сервер не найден.'}, status=404)
    worker = Worker.objects.filter(pk=worker_id).first()
    if not worker:
        return JsonResponse({'error': 'Сервер не найден.'}, status=404)
    return JsonResponse({'worker': serialize(worker),
                         'samples': list(worker.metric_samples.order_by('-pk').values('created_at', 'values')[:120])})

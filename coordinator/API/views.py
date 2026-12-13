import csv
import secrets
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import StreamingHttpResponse
from .streaming import stream_for_request
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import AgentDeployment, Item, Job, Worker
from .services import TransitionError, create_job, transition_job, update_job
from .job_config import SETTINGS, validate_options, effective_end, display_options
from .worker_services import save_worker, rotate_token
from .presentation import dashboard_snapshot
from . import panel_ansible
from django.views.decorators.debug import sensitive_post_parameters


class JobForm(forms.Form):
    name = forms.CharField(label='Название', max_length=200)
    range = forms.CharField(label='Диапазон', required=False, help_text='[A,B] — от A до B включительно; число A — от 0 до A; [A,] — от A без верхней границы; пустое поле — от 0 без верхней границы. Для одного видео укажите [A,A], например [123456789,123456789]. Ответ 404 для отдельного ID означает, что страница источника не найдена.')
    chunk_size = forms.IntegerField(label='Размер блока', initial=1000, min_value=1, max_value=10000)
    workers = forms.ModelMultipleChoiceField(label='Серверы', queryset=Worker.objects.filter(enabled=True).exclude(
        pk__in=Worker.objects.filter(playback__storage_only=True).values('pk')), required=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        labels = {'threads': 'Потоки по умолчанию', 'request_timeout_seconds': 'Тайм-аут запроса, с',
                  'max_retries': 'Повторные попытки', 'page_rate_rps': 'Запросов страниц/с на агент',
                  'media_rate_rps': 'Запросов медиа/с на агент', 'global_rate_rps': 'Общий лимит запросов/с задания',
                  'max_downloads': 'Одновременных загрузок на агент', 'max_ids': 'Максимум ID (0 — без ограничения)',
                  'max_connections': 'Одновременных HTTP-соединений на агент',
                  'max_seconds': 'Время задания, с (0 — без ограничения)',
                  'stop_on_consecutive_missing': 'Остановить после подряд отсутствующих ID (0 — выключено)',
                  'stop_without_workers_seconds': 'Остановить без доступных агентов через, с (0 — выключено)'}
        for name, (default, lower, upper) in SETTINGS.items():
            self.fields[name] = forms.IntegerField(label=labels[name], initial=default, required=False,
                                                  min_value=lower, max_value=upper)

    def clean(self):
        data = super().clean()
        data['options'] = validate_options({name: data.pop(name, None) if data.get(name) is not None else default
                                           for name, (default, _, _) in SETTINGS.items()})
        for name in SETTINGS:
            data.pop(name, None)
        return data


class WorkerForm(forms.ModelForm):
    class Meta:
        model = Worker
        fields = ['name', 'host', 'ssh_port', 'ssh_user', 'storage_path', 'automation_target', 'threads', 'min_free_space_gb', 'enabled']
        labels = {'name': 'Название', 'host': 'Адрес', 'ssh_port': 'SSH-порт', 'ssh_user': 'SSH-пользователь',
                  'storage_path': 'Каталог видео', 'automation_target': 'Имя ВМ в inventory Ansible',
                  'threads': 'Потоки', 'min_free_space_gb': 'Резерв диска, ГБ', 'enabled': 'Включён'}
        help_texts = {'threads': 'Пустое значение — использовать число потоков из задания (максимум 100).',
                      'automation_target': 'Например, vm1. Используется кнопками обновления и перезапуска агента.'}


@login_required
@permission_required('API.change_job', raise_exception=True)
def edit_job(request, pk):
    job = get_object_or_404(Job, pk=pk)
    form = JobForm(request.POST or None, initial={
        'name': job.name, 'workers': list(job.workers.values_list('pk', flat=True)), **display_options(job.options)[0]})
    form.fields.pop('range')
    form.fields.pop('chunk_size')
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data.copy()
        data['worker_ids'] = [worker.pk for worker in data.pop('workers')]
        try:
            update_job(pk, data, request.user)
            messages.success(request, 'Настройки сохранены. Потоки применятся при следующем heartbeat; остальные параметры — к следующему блоку.')
            return redirect('job-page', pk=pk)
        except (ValidationError, TransitionError) as exc:
            form.add_error(None, exc)
    return render(request, 'API/form.html', {'form': form, 'cancel_url': reverse('job-page', args=[pk]), 'title': f'Настройки задания #{pk}'})


@login_required
@permission_required('API.view_job', raise_exception=True)
def item_page(request, pk, external_id):
    job = get_object_or_404(Job, pk=pk)
    item = job.items.select_related('worker').prefetch_related('attempts').filter(external_id=external_id).first()
    if item is None:
        material = get_object_or_404(job.materials.select_related('worker'), external_id=external_id)
        return render(request, 'API/material.html', {'job': job, 'material': material})
    return render(request, 'API/item.html', {'job': job, 'item': item})


@login_required
@permission_required('API.view_job', raise_exception=True)
def home(request):
    query = request.GET.get('q', '').strip()[:200]
    state = request.GET.get('status', '')
    snapshot = dashboard_snapshot(query, state, request.GET.get('page', 1))
    template = 'API/task_rows.html' if request.GET.get('fragment') == '1' else 'API/tasks.html'
    filters = (('', 'Все'), ('running', 'Выполняются'), ('created', 'В очереди'),
               ('paused', 'На паузе'), ('completed', 'Завершённые'), ('stopped', 'Остановленные'),
               ('failed', 'С ошибками'))
    return render(request, template, {**snapshot, 'query': query, 'state': state, 'task_filters': filters})


@login_required
@permission_required('API.add_job', raise_exception=True)
def new_job(request):
    form = JobForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data.copy()
        data['worker_ids'] = [worker.pk for worker in data.pop('workers')]
        try:
            job = create_job(data, request.user)
            return redirect('job-page', pk=job.pk)
        except ValidationError as exc:
            form.add_error(None, exc)
    return render(request, 'API/form.html', {'form': form, 'title': 'Новое задание'})


@login_required
@permission_required('API.view_job', raise_exception=True)
def job_page(request, pk):
    job = get_object_or_404(Job, pk=pk)
    results, query, status = filtered_results(job, request)
    from django.core.paginator import Paginator
    page = Paginator(results, 50).get_page(request.GET.get('page'))
    count = job.items.count()
    options, configuration_error = display_options(job.options)
    total = None if configuration_error or (job.range_end is None and not options['max_ids']) else effective_end(job, options) - job.range_start + 1
    if job.target_count is not None:
        total = job.target_count
    return render(request, 'API/job.html', {'job': job, 'page': page, 'status_filter': status,
        'query': query, 'options': options, 'configuration_error': configuration_error, 'processed': count, 'total': total, 'percent': round(count * 100 / total, 1) if total else None,
        'downloaded': job.items.filter(status='completed').count(), 'failed': job.items.filter(status='failed').count(),
        'materials': job.materials.exclude(external_id__in=job.items.values('external_id')).order_by('-updated_at')[:50],
        'events': job.events.order_by('-pk')[:30], 'chunks': job.chunks.order_by('-pk')[:30]})


def filtered_results(job, request):
    results = job.items.select_related('worker').order_by('-pk')
    query = request.GET.get('q', '').strip()[:200]
    if query:
        predicate = Q(title__icontains=query)
        if query.isdecimal() and len(query) <= 19 and int(query) <= 2**63 - 2:
            predicate |= Q(external_id=int(query))
        results = results.filter(predicate)
    status = request.GET.get('status', '')
    if status:
        results = results.filter(status=status)
    return results, query, status


class CSVBuffer:
    def write(self, value):
        return value


def csv_safe(value):
    value = '' if value is None else str(value)
    return "'" + value if value.startswith(('=', '+', '-', '@')) else value


@login_required
@permission_required('API.view_job', raise_exception=True)
def export_results(request, pk):
    job = get_object_or_404(Job, pk=pk)
    results, _, _ = filtered_results(job, request)
    writer = csv.writer(CSVBuffer(), lineterminator='\r\n')

    def stream():
        yield '\ufeff'
        yield writer.writerow(['ID', 'Название', 'Статус', 'URL страницы', 'Обнаружено UTC',
                               'Загружено UTC', 'Сервер', 'Локальный путь', 'Размер',
                               'MIME', 'SHA-256', 'Код ошибки'])
        for item in results.iterator(chunk_size=500):
            info = item.file_info or {}
            yield writer.writerow([csv_safe(item.external_id), csv_safe(item.title), item.status,
                csv_safe(item.source_url), item.discovered_at or '', item.downloaded_at or '',
                csv_safe(item.worker.name if item.worker else ''), csv_safe(info.get('local_path')),
                info.get('size', ''), info.get('mime_type', ''), info.get('sha256', ''), item.error_code])

    response = StreamingHttpResponse(stream_for_request(request, stream()), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="job-{job.pk}-results.csv"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@require_POST
@login_required
@permission_required(('API.change_job', 'API.add_job'), raise_exception=True)
def retry_items(request, pk):
    from .retries import retry_failed
    get_object_or_404(Job, pk=pk)
    try:
        mode = request.POST.get('mode')
        if mode not in ('all', 'selected'):
            raise ValidationError('Выберите режим повтора.')
        identifiers = None
        if mode == 'selected':
            values = request.POST.getlist('ids')
            if any(not value.isdecimal() or len(value) > 19 for value in values):
                raise ValidationError('Некорректный ID.')
            identifiers = [int(value) for value in values]
        job, created = retry_failed(pk, request.user, identifiers)
        messages.success(request, 'Задание повтора запущено.' if created else 'Повтор уже создан; открыто существующее задание.')
        return redirect('job-page', pk=job.pk)
    except (ValidationError, TransitionError) as exc:
        messages.error(request, str(exc))
        return redirect('job-page', pk=pk)


@require_POST
@login_required
@permission_required('API.change_job', raise_exception=True)
def action(request, pk, operation):
    get_object_or_404(Job, pk=pk)
    try:
        transition_job(pk, operation, request.user)
        messages.success(request, 'Состояние задания обновлено.')
    except (TransitionError, ValidationError) as exc:
        messages.error(request, str(exc))
    return redirect('job-page', pk=pk)


def worker_panel_context(user, *, enabled_only=False):
    from .ssh_terminal import administrator
    workers = Worker.objects.prefetch_related('deployments').order_by('pk')
    if enabled_only:
        workers = workers.filter(enabled=True)
    workers = list(workers)
    counts = dict(Item.objects.filter(
        worker_id__in=[worker.pk for worker in workers], status='completed', file_info__size__gt=0,
    ).values('worker_id').annotate(count=Count('external_id', distinct=True)).values_list('worker_id', 'count'))
    panel_enabled = panel_ansible.enabled()
    for worker in workers:
        worker.downloaded_count = counts.get(worker.pk, 0)
        if panel_enabled and user.is_superuser:
            worker.deployment_configured = panel_ansible.has_saved_access(worker)
    return {'workers': workers, 'can_terminal': settings.LES_SSH_ENABLED and administrator(user),
            'online_since': timezone.now() - timedelta(seconds=60), 'panel_ansible': panel_enabled}


@login_required
@permission_required('API.view_worker', raise_exception=True)
def workers(request):
    return render(request, 'API/workers.html', worker_panel_context(request.user))


@login_required
@sensitive_post_parameters('sudo_password')
def edit_worker(request, pk=None):
    from django.core.exceptions import PermissionDenied
    if not request.user.has_perm('API.change_worker' if pk else 'API.add_worker'):
        raise PermissionDenied
    worker = get_object_or_404(Worker, pk=pk) if pk else None
    form = WorkerForm(request.POST or None, instance=worker)
    if panel_ansible.enabled():
        form.fields.pop('automation_target')
        form.fields['host'].label = 'IPv4-адрес удалённой ВМ'
        form.fields['storage_path'].initial = '/srv/les/videos'
        if request.user.is_superuser:
            form.fields['sudo_password'] = forms.CharField(
                label='Пароль пользователя / sudo', required=not worker, max_length=1024,
                widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
                help_text='Первый вход по SSH и sudo используют этот пароль. Затем ключ устанавливается автоматически. При редактировании оставьте пустым, чтобы сохранить доступ.')
    if request.method == 'POST' and form.is_valid():
        instance = form.save(commit=False)
        try:
            if panel_ansible.enabled():
                panel_ansible.target(instance)
            save_worker(instance, request.user)
            if form.cleaned_data.get('sudo_password'):
                panel_ansible.prepare_access(instance, form.cleaned_data['sudo_password'])
            messages.success(request, 'Сервер сохранён. Установку или обновление запустите кнопкой на карточке.')
            return redirect('workers-page')
        except ValidationError as exc:
            form.add_error(None, exc)
    return render(request, 'API/form.html', {'form': form, 'cancel_url': reverse('workers-page'), 'title': 'Настройки сервера' if pk else 'Новый сервер'})


@require_POST
@login_required
@permission_required('API.change_worker', raise_exception=True)
def token(request, pk):
    worker = get_object_or_404(Worker, pk=pk)
    value = rotate_token(pk, request.user)
    response = render(request, 'API/token.html', {'worker': worker, 'token': value})
    response['Cache-Control'] = 'no-store'
    return response


@require_POST
@login_required
@permission_required('API.change_worker', raise_exception=True)
@sensitive_post_parameters('ssh_password')
def agent_action(request, pk, operation):
    from .deployment_services import queue_deployment
    worker = get_object_or_404(Worker, pk=pk)
    try:
        identity = request.FILES.get('identity')
        deployment, created = queue_deployment(worker, operation, request.user,
                                              password=request.POST.get('ssh_password', ''),
                                              host_key=request.POST.get('host_key', ''),
                                              private_key=identity.read(32769) if identity else b'',
                                              remember=request.POST.get('remember') == '1')
        messages.success(request, 'Команда поставлена в очередь.' if created else 'Такая команда уже выполняется.')
    except ValidationError as exc:
        messages.error(request, str(exc))
    return redirect('workers-page')

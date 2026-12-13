"""Session-authorized playback proxy; agent TLS certificate is pinned at registration."""
import hashlib
import hmac
import http.client
import os
import re
import ssl
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import BigIntegerField, Case, When, Value, IntegerField, OuterRef, Subquery, F, Q
from django.db.models import CharField
from django.db.models.functions import Cast
from django.http import HttpResponse, StreamingHttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe

from .models import Item, Worker
from .streaming import stream_for_request


def playback_worker(item):
    worker = item.worker
    if worker and worker.playback.get('storage_id'):
        storage = Worker.objects.filter(enabled=True, playback__storage_id=worker.playback['storage_id'],
                                        playback__storage_only=True).order_by('-last_heartbeat_at').first()
        if storage:
            return storage
    return worker if worker and worker.enabled and worker.playback else None


def connect_playback(worker, timeout=10):
    raise RuntimeError("Unavailable in the public portfolio edition.")


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def availability(request, pk, external_id):
    item = get_object_or_404(Item.objects.select_related('worker'), job_id=pk, external_id=external_id,
                             status__in=['completed', 'skipped'], file_info__size__gt=0)
    worker = playback_worker(item)
    state = 'unconfigured'
    message = 'Видеосервис не зарегистрирован. Наличие файла не проверено. Проверьте запуск агента и регистрацию хранилища.'
    connection = None
    if worker:
        state = 'unreachable'
        if os.environ.get('LES_VM_RELAY'):
            message = 'Нет связи с ВМ через сетевой мост. Проверьте сервис vm-relay в Docker и доступность ВМ. Наличие файла не проверено.'
        else:
            message = 'Хранилище недоступно или отклонило запрос. Наличие файла не проверено.'
        try:
            connection = connect_playback(worker, timeout=3)
            connection.request('HEAD', '/' + str(item.external_id), headers={'Authorization': 'Bearer ' + worker.playback['token']})
            upstream = connection.getresponse()
            if upstream.status == 200:
                state, message = 'available', 'Файл доступен для просмотра.'
            elif upstream.status == 404:
                state, message = 'missing', 'Файл не найден в текущем хранилище. Перенесите старую копию или скачайте видео заново.'
            upstream.close()
        except (OSError, http.client.HTTPException, KeyError, ValueError):
            pass
        finally:
            if connection:
                connection.close()
    response = JsonResponse({'state': state, 'message': message})
    response['Cache-Control'] = 'private, no-store'
    return response


class AgentStream:
    def __init__(self, connection, response):
        self.connection, self.response = connection, response

    def __iter__(self):
        try:
            while True:
                block = self.response.read(256 * 1024)
                if not block:
                    break
                yield block
        finally:
            self.close()

    def close(self):
        self.response.close()
        self.connection.close()


def saved_videos():
    saved = Item.objects.filter(status__in=['completed', 'skipped'], file_info__size__gt=0)
    # A later cache hit must not replace the task that actually downloaded the video.
    representative = saved.filter(external_id=OuterRef('external_id')).annotate(
        reused=Case(When(status='completed', then=Value(0)), default=Value(1), output_field=IntegerField())
    ).order_by('reused', F('downloaded_at').desc(nulls_last=True), '-pk')
    return saved.filter(pk=Subquery(representative.values('pk')[:1])).select_related(
        'job', 'worker').order_by(F('downloaded_at').desc(nulls_last=True), '-pk')


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def library(request):
    items = saved_videos()
    sort = request.GET.get('sort', 'new')
    if sort == 'old':
        items = items.order_by(F('downloaded_at').asc(nulls_last=True), 'pk')
    elif sort == 'size':
        items = items.order_by(Cast('file_info__size', BigIntegerField()).desc(), '-pk')
    query = request.GET.get('q', '').strip()[:200]
    if query:
        match = Q(title__icontains=query)
        if query.isascii() and query.isdecimal() and len(query) <= 19 and int(query) <= 2**63 - 1:
            match |= Q(external_id=int(query))
        items = items.filter(match)
    verified, unavailable = verified_videos(items)
    response = render(request, 'API/videos.html', {
        'page': Paginator(verified, 30).get_page(request.GET.get('page')), 'query': query, 'sort': sort,
        'unavailable_count': unavailable})
    response['Cache-Control'] = 'private, no-store'
    return response


def verified_videos(items):
    candidates = [(item, playback_worker(item)) for item in items]
    with ThreadPoolExecutor(max_workers=2) as pool:
        present = list(pool.map(stored_video_exists, candidates))
    verified = [item for (item, _), exists in zip(candidates, present) if exists]
    return verified, len(candidates) - len(verified)


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def suggestions(request):
    query = request.GET.get('q', '').strip()[:200]
    results = []
    if query:
        items = saved_videos()
        match = Q(title__icontains=query)
        if query.isascii() and query.isdecimal():
            items = items.annotate(id_text=Cast('external_id', CharField()))
            match |= Q(id_text__startswith=query)
        candidates = [(item, playback_worker(item)) for item in items.filter(match)[:24]]
        # Fail closed: old database records are not proof that a file still exists.
        with ThreadPoolExecutor(max_workers=3) as pool:
            available = pool.map(stored_video_exists, candidates)
            results = [{'id': str(item.external_id), 'title': item.title or 'Без названия'}
                       for (item, _), exists in zip(candidates, available) if exists][:8]
    response = JsonResponse({'results': results})
    response['Cache-Control'] = 'private, no-store'
    return response


def stored_video_exists(candidate):
    item, worker = candidate
    if not worker:
        return False
    connection = None
    try:
        connection = connect_playback(worker, timeout=2)
        connection.request('HEAD', '/' + str(item.external_id),
                           headers={'Authorization': 'Bearer ' + worker.playback['token']})
        response = connection.getresponse()
        present = response.status == 200 and int(response.getheader('Content-Length', '0')) > 0
        response.close()
        return present
    except (OSError, http.client.HTTPException, KeyError, ValueError):
        return False
    finally:
        if connection:
            connection.close()


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def video(request, pk, external_id):
    item = get_object_or_404(Item.objects.select_related('worker'), job_id=pk,
                             external_id=external_id, status__in=['completed', 'skipped'], file_info__size__gt=0)
    worker = playback_worker(item)
    if not worker or not worker.enabled or not worker.playback:
        return HttpResponse('Просмотр недоступен. Обновите и запустите агент на сервере хранения.', status=503)
    ranged = request.headers.get('Range', '')
    if ranged and (len(ranged) > 100 or not re.fullmatch(r'bytes=(\d*)-(\d*)', ranged)):
        return HttpResponse(status=416)
    connection = None
    try:
        # Trust the certificate fingerprint received through the authenticated
        # agent API, not public CAs. Verify BEFORE sending any credential.
        connection = connect_playback(worker)
        headers = {'Authorization': 'Bearer ' + worker.playback['token']}
        if ranged:
            headers['Range'] = ranged
        connection.request(request.method, '/' + str(item.external_id), headers=headers)
        upstream = connection.getresponse()
        if upstream.status not in (200, 206):
            status = upstream.status if upstream.status in (404, 416) else 503
            response = HttpResponse('Файл отсутствует на ВМ или временно недоступен.', status=status)
            if status == 416:
                response['Content-Range'] = upstream.getheader('Content-Range', 'bytes */0')
            upstream.close()
            connection.close()
            return response
        response = StreamingHttpResponse(stream_for_request(request, AgentStream(connection, upstream)),
                                         status=upstream.status, content_type='video/mp4')
        for header in ('Content-Length', 'Content-Range', 'Accept-Ranges'):
            value = upstream.getheader(header)
            if value:
                response[header] = value
        response['Content-Disposition'] = f'inline; filename="{item.external_id}.mp4"'
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        return response
    except (OSError, http.client.HTTPException, KeyError, ValueError):
        if connection:
            connection.close()
        if os.environ.get('LES_VM_RELAY'):
            message = 'Нет связи с видеосервисом через сетевой мост. Проверьте сервис vm-relay в Docker и доступность ВМ.'
        else:
            message = 'Нет связи с видеосервисом агента. Проверьте ВМ и доступность TCP-порта 8098.'
        return HttpResponse(message, status=503)

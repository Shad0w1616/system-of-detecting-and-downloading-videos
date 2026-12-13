"""Cached frames decoded through the same pinned, authenticated storage proxy."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading

from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_safe

from .models import Item
from .video_views import connect_playback, playback_worker

slots = threading.BoundedSemaphore(2)


def build_thumbnail(item, worker, destination):
    raise RuntimeError("Unavailable in the public portfolio edition.")


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def thumbnail(request, pk, external_id):
    item = get_object_or_404(Item.objects.select_related('worker'), job_id=pk, external_id=external_id,
                             status__in=['completed', 'skipped'], file_info__size__gt=0)
    worker = playback_worker(item)
    if not worker:
        return HttpResponse(status=503)
    identity = f'{worker.pk}:{external_id}:{item.file_info.get("sha256", "")}:{item.file_info["size"]}'
    directory = settings.BASE_DIR.parent / '.local' / 'previews'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(identity.encode()).hexdigest() + '.jpg')
    try:
        with slots:
            if not path.is_file():
                build_thumbnail(item, worker, path)
        response = FileResponse(path.open('rb'), content_type='image/jpeg')
        response['Cache-Control'] = 'private, max-age=300'
        return response
    except (OSError, ValueError, subprocess.SubprocessError):
        return HttpResponse('Не удалось подготовить превью.', status=503)

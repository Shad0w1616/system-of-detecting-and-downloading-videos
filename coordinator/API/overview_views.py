from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.db.models import BigIntegerField, Count, Sum
from django.db.models.functions import Cast
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .log_search import describe_event
from .models import Event, Job, Worker
from .ssh_terminal import administrator, shell_enabled
from .video_views import saved_videos
from .views import worker_panel_context


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def overview(request):
    context = worker_panel_context(request.user, enabled_only=True) if request.user.has_perm('API.view_worker') else {}
    return render(request, 'API/overview.html', context)


@login_required
@permission_required('API.view_job', raise_exception=True)
@require_safe
def overview_api(request):
    files = saved_videos().aggregate(
        count=Count('pk'), size=Sum(Cast('file_info__size', BigIntegerField())))
    rows = (describe_event(event) for event in Event.objects.select_related('job').order_by('-pk')[:14])
    return JsonResponse({
        'files': files['count'], 'bytes': files['size'] or 0,
        'running': Job.objects.filter(status__in=['running', 'pausing', 'stopping']).count(),
        'events': [{'id': row['event'].pk, 'job_id': row['event'].job_id, 'job': row['event'].job.name,
                    'at': row['event'].created_at, 'level': row['level'], 'message': row['message']} for row in rows],
    })


@login_required
@permission_required('API.view_worker', raise_exception=True)
@require_safe
def monitoring(request):
    workers = list(Worker.objects.filter(enabled=True).order_by('pk'))
    for worker in workers:
        worker.interactive_terminal = shell_enabled(worker.pk)
    return render(request, 'API/monitoring.html', {
        'workers': workers,
        'can_terminal': administrator(request.user),
        'ssh_enabled': settings.LES_SSH_ENABLED,
    })

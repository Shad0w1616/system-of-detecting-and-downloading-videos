from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from .models import WorkerAudit
from .models import Job
from django.shortcuts import get_object_or_404
from .log_search import LogSearchForm, search_events, describe_event


@login_required
@permission_required('API.view_workeraudit', raise_exception=True)
def worker_audit(request):
    events = WorkerAudit.objects.select_related('worker', 'actor').all()
    query = request.GET.get('q', '').strip()[:200]
    action = request.GET.get('action', '')
    if query:
        events = events.filter(Q(worker__name__icontains=query) | Q(actor__username__icontains=query))
    if action in ('created', 'updated', 'token_rotated'):
        events = events.filter(action=action)
    elif action == 'ssh':
        events = events.filter(source='ssh')
    return render(request, 'API/worker_audit.html', {
        'page': Paginator(events, 50).get_page(request.GET.get('page')),
        'query': query, 'action_filter': action})


@login_required
@permission_required('API.view_job', raise_exception=True)
def job_history(request, pk):
    job = get_object_or_404(Job, pk=pk)
    return log_page(request, job)


@login_required
@permission_required('API.view_job', raise_exception=True)
def logs(request):
    return log_page(request)


def log_page(request, job=None):
    form = LogSearchForm(request.GET)
    page = Paginator(search_events(form, job), 50).get_page(request.GET.get('page'))
    return render(request, 'API/logs.html', {'job': job, 'form': form, 'page': page,
        'rows': [describe_event(event) for event in page]})

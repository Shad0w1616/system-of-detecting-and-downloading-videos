from django.urls import path
from . import job_views
from . import agent_views
from . import worker_views

urlpatterns = [
    path('workers/<int:worker_id>/publish-check', agent_views.publish_check),
    path('workers/<int:worker_id>/playback', agent_views.playback_register),
    path('dashboard', job_views.dashboard),
    path('workers/<int:worker_id>/register', agent_views.register),
    path('workers/<int:worker_id>/attempt-events', agent_views.attempt_events),
    path('workers', worker_views.workers_api),
    path('workers/register', agent_views.register_compat),
    path('workers/<int:worker_id>', worker_views.workers_api),
    path('workers/<int:worker_id>/metrics', worker_views.metrics_api),
    path('workers/<int:worker_id>/permit', agent_views.request_permit),
    path('workers/<int:worker_id>/heartbeat', agent_views.heartbeat),
    path('workers/<int:worker_id>/lease', agent_views.acquire),
    path('workers/<int:worker_id>/progress', agent_views.progress),
    path('workers/<int:worker_id>/complete', agent_views.complete),
    path('workers/<int:worker_id>/fail', agent_views.fail),
    path('jobs', job_views.jobs),
    path('jobs/<int:job_id>', job_views.job_detail),
    path('jobs/<int:job_id>/events', job_views.job_events),
    path('jobs/<int:job_id>/items', job_views.job_items),
    path('jobs/<int:job_id>/<str:action>', job_views.job_action),
]

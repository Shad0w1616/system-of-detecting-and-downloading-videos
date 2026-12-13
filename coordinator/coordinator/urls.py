"""
URL configuration for coordinator project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from API.views import home
from API import views
from API import overview_views, video_views
from API.thumbnails import thumbnail
from API.ssh_terminal import terminal_page
from API.audit_views import worker_audit, job_history, logs
from django.contrib.auth import views as auth_views

urlpatterns = [
    path('overview/', overview_views.overview, name='overview'),
    path('monitoring/', overview_views.monitoring, name='monitoring'),
    path('api/overview', overview_views.overview_api, name='overview-api'),
    path('workers/<int:pk>/terminal/', terminal_page, name='worker-terminal'),
    path('videos/', video_views.library, name='video-library'),
    path('videos/suggestions/', video_views.suggestions, name='video-suggestions'),
    path('jobs/<int:pk>/items/<int:external_id>/thumbnail/', thumbnail, name='video-thumbnail'),
    path('jobs/<int:pk>/items/<int:external_id>/availability/', video_views.availability, name='video-availability'),
    path('jobs/<int:pk>/items/<int:external_id>/video/', video_views.video, name='video-stream'),
    path('logs/', logs, name='logs'),
    path('login/', auth_views.LoginView.as_view(template_name='API/login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('jobs/new/', views.new_job, name='new-job'),
    path('jobs/<int:pk>/', views.job_page, name='job-page'),
    path('jobs/<int:pk>/edit/', views.edit_job, name='edit-job'),
    path('jobs/<int:pk>/retry/', views.retry_items, name='retry-items'),
    path('jobs/<int:pk>/export.csv', views.export_results, name='export-results'),
    path('jobs/<int:pk>/history/', job_history, name='job-history'),
    path('jobs/<int:pk>/items/<int:external_id>/', views.item_page, name='item-page'),
    path('jobs/<int:pk>/<str:operation>/', views.action, name='job-action'),
    path('workers/', views.workers, name='workers-page'),
    path('workers/audit/', worker_audit, name='worker-audit'),
    path('workers/new/', views.edit_worker, name='new-worker'),
    path('workers/<int:pk>/edit/', views.edit_worker, name='edit-worker'),
    path('workers/<int:pk>/token/', views.token, name='worker-token'),
    path('workers/<int:pk>/agent/<str:operation>/', views.agent_action, name='worker-agent-action'),
    path('api/', include('API.urls')),
    path('', home, name='home'),
    path('admin/', admin.site.urls),
]

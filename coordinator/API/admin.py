from django.contrib import admin
from django.contrib import messages
from .models import AgentDeployment, Download, Event, FileRecord, Job, RangeChunk, Worker
from .services import TransitionError, transition_job
from .worker_services import save_worker
from .models import WorkerAudit


@admin.register(Worker)
class WorkerAdmin(admin.ModelAdmin):
    list_display = ['name', 'host', 'threads', 'enabled', 'last_heartbeat_at']
    readonly_fields = ['last_heartbeat_at', 'free_bytes']

    def save_model(self, request, obj, form, change):
        save_worker(obj, request.user, 'admin')

    def has_delete_permission(self, request, obj=None):
        return False  # Disable workers instead, preserving their audit history.


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ['id', 'name', 'status', 'range_start', 'range_end', 'created_at']
    list_filter = ['status']
    readonly_fields = ['name', 'range_start', 'range_end', 'next_id', 'chunk_size', 'status', 'created_by', 'created_at', 'updated_at']
    actions = ['start_jobs', 'pause_jobs', 'resume_jobs', 'stop_jobs']

    def has_add_permission(self, request):
        return False  # Creation goes through the validated API service.

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        fields = list(self.readonly_fields)
        if obj and obj.status != Job.Status.CREATED:
            fields.append('workers')
        return fields

    def perform(self, request, queryset, action):
        for job in queryset:
            try:
                transition_job(job.pk, action, request.user)
            except TransitionError as exc:
                self.message_user(request, f'{job}: {exc}', messages.ERROR)

    @admin.action(description='Запустить', permissions=['change'])
    def start_jobs(self, request, queryset):
        self.perform(request, queryset, 'start')

    @admin.action(description='Приостановить', permissions=['change'])
    def pause_jobs(self, request, queryset):
        self.perform(request, queryset, 'pause')

    @admin.action(description='Продолжить', permissions=['change'])
    def resume_jobs(self, request, queryset):
        self.perform(request, queryset, 'resume')

    @admin.action(description='Остановить', permissions=['change'])
    def stop_jobs(self, request, queryset):
        self.perform(request, queryset, 'stop')


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WorkerAudit)
class WorkerAuditAdmin(ReadOnlyAdmin):
    list_display = ['created_at', 'worker', 'action', 'actor', 'source']
    list_filter = ['action', 'source', 'worker']
    search_fields = ['worker__name', 'actor__username']


@admin.register(Event)
class EventAdmin(ReadOnlyAdmin):
    list_display = ['job', 'action', 'actor', 'created_at']


@admin.register(RangeChunk)
class ChunkAdmin(ReadOnlyAdmin):
    list_display = ['job', 'range_start', 'range_end', 'status', 'leased_by']


@admin.register(AgentDeployment)
class AgentDeploymentAdmin(ReadOnlyAdmin):
    list_display = ['requested_at', 'worker', 'action', 'status', 'return_code']
    list_filter = ['status', 'action', 'worker']


@admin.register(Download)
class DownloadAdmin(ReadOnlyAdmin):
    list_display = ['item', 'worker', 'status', 'started_at', 'finished_at']


@admin.register(FileRecord)
class FileRecordAdmin(ReadOnlyAdmin):
    list_display = ['download', 'storage_path', 'size', 'mime_type']

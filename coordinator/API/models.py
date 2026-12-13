from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.db.models import F, Q


class Worker(models.Model):
    playback = models.JSONField(default=dict, editable=False)
    agent_version = models.CharField(max_length=32, blank=True)
    agent_protocol = models.PositiveIntegerField(null=True, blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    token_hash = models.CharField(max_length=128, blank=True, editable=False)
    free_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    name = models.CharField(max_length=100, unique=True)
    host = models.CharField(max_length=255)
    ssh_port = models.PositiveIntegerField(default=22, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    ssh_user = models.CharField(max_length=100)
    storage_path = models.CharField(max_length=1024)
    automation_target = models.CharField(max_length=100, blank=True)
    threads = models.PositiveIntegerField(default=8, null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(100)])
    min_free_space_gb = models.PositiveIntegerField(default=20)
    enabled = models.BooleanField(default=True)
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name


class Job(models.Model):
    retry_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='retry_jobs')
    target_count = models.PositiveBigIntegerField(null=True, blank=True)
    unavailable_since = models.DateTimeField(null=True, blank=True)
    stop_reason = models.CharField(max_length=40, blank=True)
    missing_cursor = models.PositiveBigIntegerField(null=True, blank=True)
    missing_streak = models.PositiveIntegerField(default=0)
    next_request_at = models.DateTimeField(null=True, blank=True)
    throttle_until = models.DateTimeField(null=True, blank=True)
    options = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    class Status(models.TextChoices):
        CREATED = 'created'
        RUNNING = 'running'
        PAUSING = 'pausing'
        PAUSED = 'paused'
        STOPPING = 'stopping'
        STOPPED = 'stopped'
        COMPLETED = 'completed'
        FAILED = 'failed'

    name = models.CharField(max_length=200)
    range_start = models.PositiveBigIntegerField(default=0)
    range_end = models.PositiveBigIntegerField(null=True, blank=True)
    next_id = models.PositiveBigIntegerField(default=0)
    chunk_size = models.PositiveIntegerField(default=1000, validators=[MinValueValidator(1), MaxValueValidator(10000)])
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED)
    workers = models.ManyToManyField(Worker, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(range_end__isnull=True) | Q(range_end__gte=F('range_start')), name='job_valid_range'),
            models.CheckConstraint(condition=Q(chunk_size__gte=1) & Q(chunk_size__lte=10000), name='job_valid_chunk_size'),
        ]

    def __str__(self):
        return self.name


class RangeChunk(models.Model):
    next_id = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.next_id = self.range_start
        if kwargs.get('update_fields'):
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'updated_at'}
        super().save(*args, **kwargs)

    def advance_checkpoint(self):
        cursor = self.range_start
        for identifier in self.items.order_by('external_id').values_list('external_id', flat=True):
            if identifier != cursor:
                break
            cursor += 1
        self.next_id = cursor

    activity = models.JSONField(default=list, blank=True)
    activity_at = models.DateTimeField(null=True, blank=True)
    class Status(models.TextChoices):
        PENDING = 'pending'
        LEASED = 'leased'
        COMPLETED = 'completed'
        CANCELLED = 'cancelled'

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='chunks')
    range_start = models.PositiveBigIntegerField()
    range_end = models.PositiveBigIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    leased_by = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.PROTECT)
    leased_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    attempt = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['job', 'range_start', 'range_end'], name='unique_job_chunk'),
            models.CheckConstraint(condition=Q(range_end__gte=F('range_start')), name='chunk_valid_range'),
        ]
        indexes = [models.Index(fields=['job', 'status'])]


class Event(models.Model):
    class Level(models.TextChoices):
        INFO = 'INFO', 'INFO'
        WARNING = 'WARNING', 'WARNING'
        ERROR = 'ERROR', 'ERROR'

    class Component(models.TextChoices):
        COORDINATOR = 'coordinator', 'Координатор'
        AGENT = 'agent', 'Агент'

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict)
    level = models.CharField(max_length=7, choices=Level.choices, default=Level.INFO, db_index=True)
    component = models.CharField(max_length=12, choices=Component.choices,
                                 default=Component.COORDINATOR, db_index=True)
    result = models.CharField(max_length=40, blank=True, db_index=True)
    worker = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.PROTECT,
                               related_name='job_events')
    chunk = models.ForeignKey(RangeChunk, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='events')
    external_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        """Persist the mandatory structured context for every event producer."""
        details = self.details if isinstance(self.details, dict) else {}
        self.details = details
        self.component = (self.Component.AGENT if self.action == 'agent_attempt'
                          else self.Component.COORDINATOR)
        if self.worker_id is None and type(details.get('worker_id')) is int:
            self.worker_id = details['worker_id']
        if self.chunk_id is None and type(details.get('chunk_id')) is int:
            self.chunk_id = details['chunk_id']
        if self.external_id is None and type(details.get('external_id')) is int:
            self.external_id = details['external_id']
        self.result = str(details.get('state') or details.get('to') or
                          details.get('status') or self.action)[:40]
        error = details.get('error_code')
        warning = (self.result in {'retry_wait', 'rate_limited', 'interrupted'} or
                   self.action in {'lease_expired', 'operations_interrupted', 'lease_revoked'})
        self.level = (self.Level.ERROR if self.result == 'failed'
                      else self.Level.WARNING if error or warning else self.Level.INFO)
        if kwargs.get('update_fields'):
            kwargs['update_fields'] = set(kwargs['update_fields']) | {
                'details', 'level', 'component', 'result', 'worker', 'chunk', 'external_id'}
        super().save(*args, **kwargs)


class Item(models.Model):
    source_url = models.URLField(max_length=2048, blank=True)
    discovered_at = models.DateTimeField(null=True, blank=True)
    downloaded_at = models.DateTimeField(null=True, blank=True)
    worker = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.PROTECT)
    file_info = models.JSONField(default=dict, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='items')
    chunk = models.ForeignKey(RangeChunk, on_delete=models.CASCADE, related_name='items')
    external_id = models.PositiveBigIntegerField()
    status = models.CharField(max_length=20, choices=[(s, s) for s in ('completed', 'not_found', 'forbidden', 'failed', 'skipped', 'cancelled')])
    title = models.CharField(max_length=1000, blank=True)
    hls_url = models.URLField(max_length=2048, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['job', 'external_id'], name='unique_job_item')]


class MaterialMetadata(models.Model):
    """Durable discovery, independent of whether a terminal result arrives."""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='materials')
    external_id = models.PositiveBigIntegerField()
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT)
    title = models.CharField(max_length=1000, blank=True)
    source_url = models.URLField(max_length=2048)
    hls_url = models.URLField(max_length=2048)
    discovered_at = models.DateTimeField()
    lease_attempt = models.PositiveIntegerField()
    number = models.PositiveIntegerField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['job', 'external_id'], name='unique_job_material')]


class ItemRetry(models.Model):
    # One follow-up per immutable failed result makes repeated POSTs idempotent.
    source = models.OneToOneField(Item, on_delete=models.PROTECT, related_name='retry')
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='retry_sources')


class RequestBudget(models.Model):
    name = models.CharField(max_length=20, primary_key=True)
    next_request_at = models.DateTimeField(null=True, blank=True)


class DownloadAttempt(models.Model):
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name='attempts')
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20)
    error_code = models.CharField(max_length=40, blank=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['item', 'number'], name='unique_item_attempt')]
        ordering = ['number']


class Download(models.Model):
    """One durable aggregate record for processing an item."""
    item = models.OneToOneField(Item, on_delete=models.CASCADE, related_name='download')
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name='downloads')
    status = models.CharField(max_length=20)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class FileRecord(models.Model):
    """Verified file produced by a download and stored on a worker."""
    download = models.ForeignKey(Download, on_delete=models.CASCADE, related_name='files')
    storage_path = models.CharField(max_length=2048)
    size = models.PositiveBigIntegerField()
    mime_type = models.CharField(max_length=100)
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['download', 'storage_path'], name='unique_download_file')]


class WorkerMetric(models.Model):
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name='metric_samples')
    created_at = models.DateTimeField(auto_now_add=True)
    values = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=['worker', 'created_at'])]


class WorkerAudit(models.Model):
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name='audit_events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=32)
    source = models.CharField(max_length=16)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-pk']
        default_permissions = ('view',)


class AgentDeployment(models.Model):
    class Action(models.TextChoices):
        INSTALL_UPDATE = 'install_update', 'Установка / обновление'
        RESTART = 'restart', 'Перезапуск'

    class Status(models.TextChoices):
        QUEUED = 'queued', 'В очереди'
        RUNNING = 'running', 'Выполняется'
        SUCCEEDED = 'succeeded', 'Успешно'
        FAILED = 'failed', 'Ошибка'

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name='deployments')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=20, choices=Action.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    requested_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    return_code = models.IntegerField(null=True, blank=True)
    output = models.TextField(blank=True)
    sealed_access = models.BinaryField(default=bytes, editable=False)
    steps_done = models.PositiveIntegerField(default=0)
    steps_total = models.PositiveIntegerField(default=0)
    current_step = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ['-pk']


class AttemptReceipt(models.Model):
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT)
    event_id = models.UUIDField()
    audit_event = models.OneToOneField(Event, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['worker', 'event_id'], name='unique_worker_attempt_event')]

"""Atomic worker configuration and credential changes with a secret-free audit."""
import secrets
from django.contrib.auth.hashers import make_password
from django.db import transaction
from .models import Worker, WorkerAudit

CONFIG_FIELDS = ('name', 'host', 'ssh_port', 'ssh_user', 'storage_path',
                 'automation_target', 'threads', 'min_free_space_gb', 'enabled')


@transaction.atomic
def save_worker(instance, actor=None, source='panel'):
    previous = Worker.objects.select_for_update().get(pk=instance.pk) if instance.pk else None
    changes = {field: {'before': getattr(previous, field) if previous else None,
                       'after': getattr(instance, field)} for field in CONFIG_FIELDS
               if previous is None or getattr(previous, field) != getattr(instance, field)}
    # Do not overwrite concurrent heartbeat metrics or a freshly rotated token.
    instance.save(update_fields=list(CONFIG_FIELDS) if previous else None)
    if changes:
        WorkerAudit.objects.create(worker=instance, actor=actor, source=source,
                                   action='updated' if previous else 'created', details=changes)
    return instance


@transaction.atomic
def rotate_token(worker_id, actor=None, source='panel'):
    worker = Worker.objects.select_for_update().get(pk=worker_id)
    value = secrets.token_urlsafe(32)
    worker.token_hash = make_password(value)
    worker.playback = {}
    worker.save(update_fields=['token_hash', 'playback'])
    WorkerAudit.objects.create(worker=worker, actor=actor, source=source,
                               action='token_rotated', details={})
    return value

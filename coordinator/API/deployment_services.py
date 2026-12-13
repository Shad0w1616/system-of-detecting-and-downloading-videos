import re
from django.core.exceptions import ValidationError
from django.db import transaction
from .models import AgentDeployment, Worker, WorkerAudit
from . import panel_ansible


@transaction.atomic
def queue_deployment(worker, action, actor, *, password='', host_key='', private_key=b'', remember=False):
    if action not in AgentDeployment.Action.values:
        raise ValidationError('Неизвестная команда агента.')
    worker = Worker.objects.select_for_update().get(pk=worker.pk)
    access = b''
    if panel_ansible.enabled():
        if not actor.is_superuser:
            raise ValidationError('Установка через SSH доступна администратору.')
        access = panel_ansible.seal(worker, action, password, host_key, private_key, remember)
    elif not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', worker.automation_target or ''):
        raise ValidationError('Сначала укажите имя ВМ из inventory Ansible в настройках сервера.')
    active = AgentDeployment.objects.select_for_update().filter(
        worker=worker, action=action, status__in=['queued', 'running']).first()
    if active:
        return active, False
    deployment = AgentDeployment.objects.create(worker=worker, action=action, requested_by=actor, sealed_access=access)
    WorkerAudit.objects.create(worker=worker, actor=actor, source='panel', action='agent_command',
                               details={'deployment_id': deployment.pk, 'command': action})
    return deployment, True

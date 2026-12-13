import json
import os
import re
import subprocess
import time
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from API.models import AgentDeployment, WorkerAudit
from API import panel_ansible


def safe_output(value):
    value = re.sub(r'(?i)(token|password|secret)(\s*[=:]\s*)\S+', r'\1\2[REDACTED]', value)
    return value[-32768:]


def command_template():
    raw = os.environ.get('LES_AGENT_AUTOMATION_COMMAND', '')
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CommandError('LES_AGENT_AUTOMATION_COMMAND must be a JSON array.') from exc
    if (not isinstance(value, list) or not 1 <= len(value) <= 30
            or any(not isinstance(part, str) or not part or len(part) > 2048 for part in value)
            or not any('{target}' in part for part in value)
            or not any('{action}' in part for part in value)):
        raise CommandError('LES_AGENT_AUTOMATION_COMMAND must contain {target} and {action}.')
    return value


class Command(BaseCommand):
    help = 'Execute queued agent install/update/restart commands without a shell.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true')

    def handle(self, *args, **options):
        template = None if panel_ansible.enabled() else command_template()
        # A running subprocess cannot survive its runner process. Requeue commands
        # left behind by a coordinator or Windows restart.
        AgentDeployment.objects.filter(status='running').update(
            status='queued', started_at=None, output='', return_code=None,
            steps_done=0, steps_total=0, current_step='')
        while True:
            deployment = self.claim()
            if deployment:
                self.run_deployment(deployment, template)
            elif not options['loop']:
                return
            else:
                time.sleep(2)

    @staticmethod
    @transaction.atomic
    def claim():
        deployment = AgentDeployment.objects.select_for_update().filter(status='queued').order_by('pk').first()
        if deployment:
            deployment.status = 'running'
            deployment.started_at = timezone.now()
            deployment.save(update_fields=['status', 'started_at'])
        return deployment

    @staticmethod
    def run_deployment(deployment, template):
        try:
            if template is None:
                code, output = panel_ansible.execute(deployment)
            else:
                code, output = Command.run_external(deployment, template)
        except Exception as exc:
            # SSH credentials and inventory must never enter operator-visible output.
            code, output = -1, f'Ошибка выполнения ({type(exc).__name__}). Проверьте настройки сервера.'
        deployment.status = 'succeeded' if code == 0 else 'failed'
        deployment.return_code = code
        deployment.output = output
        deployment.sealed_access = b''
        deployment.finished_at = timezone.now()
        deployment.save(update_fields=['status', 'return_code', 'output', 'finished_at', 'sealed_access'])
        WorkerAudit.objects.create(worker=deployment.worker, source='system', action='agent_command_finished',
                                   details={'deployment_id': deployment.pk, 'command': deployment.action,
                                            'status': deployment.status, 'return_code': code})

    @staticmethod
    def run_external(deployment, template):
        arguments = [part.replace('{target}', deployment.worker.automation_target)
                     .replace('{action}', deployment.action) for part in template]
        try:
            timeout = int(os.environ.get('LES_AGENT_AUTOMATION_TIMEOUT', '1800'))
            if not 1 <= timeout <= 86400:
                raise ValueError('LES_AGENT_AUTOMATION_TIMEOUT must be between 1 and 86400 seconds.')
            completed = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                       timeout=timeout,
                                       cwd=os.environ.get('LES_AGENT_AUTOMATION_CWD') or None, check=False)
            code, output = completed.returncode, safe_output(completed.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            code, output = -1, safe_output(str(exc))
        return code, output

import json
import os
import sys
from tempfile import TemporaryDirectory
import asyncssh
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import TestCase
from .deployment_services import queue_deployment
from .models import AgentDeployment, Worker
from .panel_ansible import cipher, seal


class AgentDeploymentTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('admin')
        self.user.user_permissions.add(Permission.objects.get(codename='change_worker', content_type__app_label='API'))
        self.worker = Worker.objects.create(name='vm', host='192.0.2.1', ssh_user='paul',
                                            storage_path='/srv/les/videos', automation_target='vm1')

    def test_queue_is_idempotent_and_runner_records_result(self):
        deployment, created = queue_deployment(self.worker, 'install_update', self.user)
        same, created_again = queue_deployment(self.worker, 'install_update', self.user)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(deployment.pk, same.pk)
        deployment.status = 'running'  # Simulate a runner interrupted by a Windows restart.
        deployment.save(update_fields=['status'])
        command = [sys.executable, '-c', 'print("deployment ok token=private-value")', '{target}', '{action}']
        with patch.dict(os.environ, {'LES_AGENT_AUTOMATION_COMMAND': json.dumps(command)}):
            call_command('run_agent_deployments')
        deployment.refresh_from_db()
        self.assertEqual(deployment.status, 'succeeded')
        self.assertEqual(deployment.return_code, 0)
        self.assertIn('deployment ok', deployment.output)
        self.assertIn('token=[REDACTED]', deployment.output)
        self.assertNotIn('private-value', deployment.output)

    def test_panel_queues_only_known_action(self):
        self.client.force_login(self.user)
        response = self.client.post(f'/workers/{self.worker.pk}/agent/restart/')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AgentDeployment.objects.filter(worker=self.worker, action='restart').exists())
        response = self.client.post(f'/workers/{self.worker.pk}/agent/destroy/')
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AgentDeployment.objects.filter(worker=self.worker, action='destroy').exists())

    @patch('API.panel_ansible.endpoint', return_value={'local': []})
    def test_saved_access_can_queue_another_action_without_inputs(self, _endpoint):
        host_key = asyncssh.generate_private_key('ssh-ed25519').export_public_key().decode()
        with TemporaryDirectory() as directory, patch.dict(os.environ, {'LES_SSH_CREDENTIAL_DIR': directory}):
            seal(self.worker, 'install_update', 'test-password', host_key, remember=True)
            data = json.loads(cipher().decrypt(seal(self.worker, 'restart', '', '')))
            self.assertEqual(data['action'], 'restart')
            self.assertEqual(data['password'], 'test-password')
            self.assertEqual(data['target'][:3], ['192.0.2.1', 22, 'paul'])

    @patch.dict(os.environ, {'LES_PANEL_ANSIBLE': '1'})
    @patch('API.panel_ansible.endpoint', return_value={'host': '192.0.2.2', 'port': 8443, 'local': ['192.0.2.2']})
    def test_panel_credentials_bound_to_remote_and_cleared_after_failure(self, endpoint):
        self.client.force_login(self.user)
        key = asyncssh.generate_private_key('ssh-ed25519').export_public_key().decode()
        url = f'/workers/{self.worker.pk}/agent/install_update/'
        fields = {'ssh_password': 'test-password', 'host_key': key}
        self.client.post(url, fields)
        self.assertFalse(AgentDeployment.objects.exists())
        self.user.is_superuser = True
        self.user.save()
        self.worker.host = '192.0.2.2'
        self.worker.save()
        self.client.post(url, fields)
        self.assertFalse(AgentDeployment.objects.exists())
        self.worker.host = '192.0.2.10'
        self.worker.automation_target = ''
        self.worker.save()
        self.client.post(url, fields)
        cmd = AgentDeployment.objects.get()
        self.assertNotIn(b'test-password', bytes(cmd.sealed_access))
        self.worker.ssh_port = 2222
        self.worker.save()
        call_command('run_agent_deployments')
        cmd.refresh_from_db()
        self.assertEqual(cmd.status, 'failed')
        self.assertFalse(cmd.sealed_access)
        self.assertNotIn('test-password', cmd.output)

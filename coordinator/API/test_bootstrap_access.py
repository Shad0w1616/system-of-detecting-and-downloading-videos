import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
from asgiref.sync import async_to_sync
from django.test import TestCase

from .compose_credentials import credential_store
from .models import Worker
from .panel_ansible import DEPLOYMENT_SERVICE, bootstrap_access, prepare_access, seal, cipher


class BootstrapAccessTests(TestCase):
    def setUp(self):
        self.worker = Worker.objects.create(name='VM', host='192.0.2.103', ssh_user='ubuntu',
                                            storage_path='/srv/les/videos')

    @patch('API.panel_ansible.endpoint', return_value={'local': []})
    def test_password_bootstrap_installs_key_and_future_queue_uses_key(self, endpoint):
        host_key = asyncssh.generate_private_key('ssh-ed25519')
        with TemporaryDirectory() as directory, patch.dict(os.environ, {'LES_SSH_CREDENTIAL_DIR': directory}):
            record = prepare_access(self.worker, 'secret-for-sudo')
            self.assertTrue(record['bootstrap'])
            self.assertEqual(asyncssh.import_private_key(record['private_key']).get_algorithm(), 'ssh-ed25519')
            context = MagicMock()
            conn = MagicMock()
            conn.get_server_host_key.return_value = host_key
            conn.run = AsyncMock()
            context.__aenter__ = AsyncMock(return_value=conn)
            context.__aexit__ = AsyncMock(return_value=False)
            with patch('API.panel_ansible.asyncssh.connect', return_value=context) as connect:
                async_to_sync(bootstrap_access)(record, self.worker)
                self.assertEqual(connect.call_count, 2)
                first, second = [call.kwargs for call in connect.call_args_list]
                self.assertEqual(first['password'], 'secret-for-sudo')
                self.assertNotIn('password', second)
                self.assertEqual(len(second['client_keys']), 1)
                self.assertIsNotNone(second['known_hosts'])
                self.assertIn('authorized_keys', conn.run.call_args.args[0])
            saved = json.loads(credential_store().get_password(DEPLOYMENT_SERVICE, self.worker.pk))
            self.assertNotIn('bootstrap', saved)
            self.assertEqual(saved['key'], host_key.export_public_key().decode().strip())
            payload = json.loads(cipher().decrypt(seal(self.worker, 'restart', '', '')))
            self.assertNotIn('bootstrap', payload)
            self.assertEqual(payload['private_key'], saved['private_key'])

    @patch('API.panel_ansible.endpoint', return_value={'local': []})
    def test_password_change_preserves_pin_and_private_key_but_new_host_does_not(self, endpoint):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {'LES_SSH_CREDENTIAL_DIR': directory}):
            record = prepare_access(self.worker, 'first')
            record['key'] = asyncssh.generate_private_key('ssh-ed25519').export_public_key().decode()
            credential_store().set_password(DEPLOYMENT_SERVICE, self.worker.pk, json.dumps(record))
            updated = prepare_access(self.worker, 'second')
            self.assertEqual(updated['private_key'], record['private_key'])
            self.assertEqual(updated['key'], record['key'])
            self.worker.host = '192.0.2.104'
            changed = prepare_access(self.worker, 'third')
            self.assertEqual(changed['key'], '')
            self.assertNotEqual(changed['private_key'], record['private_key'])

    @patch.dict(os.environ, {'LES_PANEL_ANSIBLE': '1'})
    @patch('API.panel_ansible.endpoint', return_value={'local': []})
    def test_modal_form_saves_only_one_password_to_encrypted_store(self, endpoint):
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_superuser('bootstrap-admin', password='login-only')
        self.client.force_login(admin)
        with TemporaryDirectory() as directory, patch.dict(os.environ, {'LES_SSH_CREDENTIAL_DIR': directory}):
            response = self.client.get(f'/workers/{self.worker.pk}/edit/?modal=1')
            self.assertContains(response, 'name="sudo_password"')
            self.assertNotContains(response, 'id="panel-nav"')
            self.assertNotContains(response, 'name="automation_target"')
            response = self.client.post(f'/workers/{self.worker.pk}/edit/?modal=1', {
                'name': 'VM', 'host': self.worker.host, 'ssh_port': 22, 'ssh_user': 'ubuntu',
                'storage_path': '/srv/les/videos', 'min_free_space_gb': 1, 'enabled': 'on',
                'sudo_password': 'secret-for-sudo'})
            self.assertEqual(response.status_code, 302)
            record = json.loads(credential_store().get_password(DEPLOYMENT_SERVICE, self.worker.pk))
            self.assertTrue(record['bootstrap'])
            self.assertNotIn('secret-for-sudo', str(Worker.objects.get(pk=self.worker.pk).__dict__))
            response = self.client.get(f'/workers/{self.worker.pk}/edit/?modal=1')
            self.assertNotContains(response, 'secret-for-sudo')

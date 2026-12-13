from io import StringIO
from unittest.mock import patch
from django.contrib.auth.models import Permission
from django.contrib.auth.hashers import check_password
from django.core.management import call_command
from django.test import TestCase, override_settings
from . import test_agents
from .models import Worker, WorkerAudit
from .worker_services import save_worker, rotate_token


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class WorkerAuditTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def test_changes_preserve_telemetry_and_secrets(self):
        original_hash = self.worker.token_hash
        Worker.objects.filter(pk=self.worker.pk).update(free_bytes=1234)
        self.worker.name = 'renamed'
        save_worker(self.worker, self.user, 'api')
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.free_bytes, 1234)
        self.assertEqual(self.worker.token_hash, original_hash)
        event = WorkerAudit.objects.get()
        self.assertEqual(set(event.details), {'name'})
        self.assertEqual(event.actor, self.user)
        save_worker(self.worker, self.user)
        self.assertEqual(WorkerAudit.objects.count(), 1)
        token = rotate_token(self.worker.pk, self.user)
        self.worker.refresh_from_db()
        self.assertTrue(check_password(token, self.worker.token_hash))
        self.assertEqual(WorkerAudit.objects.first().details, {})
        self.assertNotIn(token, str(list(WorkerAudit.objects.values())))
        self.assertNotIn(self.worker.token_hash, str(list(WorkerAudit.objects.values())))

    def test_audit_failure_rolls_back_token_rotation(self):
        before = self.worker.token_hash
        with patch('API.worker_services.WorkerAudit.objects.create', side_effect=RuntimeError('test')):
            with self.assertRaises(RuntimeError):
                rotate_token(self.worker.pk)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.token_hash, before)

    def test_ip_change_preserves_identity_jobs_and_telemetry(self):
        original_hash = self.worker.token_hash
        original_jobs = list(self.worker.job_set.values_list('pk', flat=True))
        Worker.objects.filter(pk=self.worker.pk).update(free_bytes=4321)
        self.worker.refresh_from_db()
        self.worker.host = '192.168.56.200'
        save_worker(self.worker, self.user, 'web')
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.host, '192.168.56.200')
        self.assertEqual(self.worker.token_hash, original_hash)
        self.assertEqual(self.worker.free_bytes, 4321)
        self.assertEqual(list(self.worker.job_set.values_list('pk', flat=True)), original_jobs)
        self.assertEqual(WorkerAudit.objects.get().details['host']['after'], '192.168.56.200')

    def test_cli_and_journal_permissions(self):
        output = StringIO()
        call_command('worker_token', self.worker.pk, stdout=output)
        self.assertEqual(WorkerAudit.objects.get().source, 'cli')
        self.assertEqual(self.client.get('/workers/audit/').status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/workers/audit/').status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='view_workeraudit'))
        response = self.client.get('/workers/audit/?action=token_rotated')
        self.assertContains(response, 'Выдан токен')
        self.assertNotContains(response, output.getvalue().strip())
        self.assertNotContains(self.client.get('/workers/audit/?q=absent'), 'cli')

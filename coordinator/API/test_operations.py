from datetime import timedelta
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from . import test_agents
from .agent_services import lease, report
from .models import DownloadAttempt, Item
from .services import transition_job, update_job, TransitionError


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class OperationTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def test_download_speed_handles_retries_and_stale_samples(self):
        from unittest.mock import patch
        chunk = lease(self.worker.pk)
        started = timezone.now()
        def sample(seconds, size, attempt=1):
            with patch('API.agent_services.timezone.now', return_value=started + timedelta(seconds=seconds)):
                report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'activity': [
                    {'external_id': 0, 'status': 'downloading', 'bytes': size, 'attempt': attempt}]})
            chunk.refresh_from_db()
            return chunk.activity[0]['bytes_per_second']
        self.assertIsNone(sample(0, 100))
        self.assertEqual(sample(5, 1100), 200)
        self.assertEqual(sample(10, 1100), 0)
        self.assertIsNone(sample(15, 10, 2))
        self.assertIsNone(sample(40, 1000, 2))
        self.assertIsNone(sample(45, 5, 2))

    def test_missing_limit_uses_identifier_order(self):
        self.job.refresh_from_db()
        self.job.options['stop_on_consecutive_missing'] = 3
        self.job.save()
        first, last = lease(self.worker.pk), lease(self.other.pk)
        report(self.other.pk, {'chunk_id': last.pk, 'attempt': 1,
               'results': [{'external_id': 2, 'status': 'not_found'}]})
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'running')
        result = report(self.worker.pk, {'chunk_id': first.pk, 'attempt': 1,
                        'results': [{'external_id': n, 'status': 'not_found'} for n in (0, 1)]})
        self.assertEqual(result['command'], 'stop')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'stopped')
        self.assertEqual(self.job.missing_cursor, 3)

    def test_telemetry_validation_and_read_permissions(self):
        info = {'version': '0.3.0', 'protocol': 2, 'metrics': {'cpu_percent': 20, 'max_parallel': 2}}
        report(self.worker.pk, {'agent_info': info})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.agent_version, '0.3.0')
        self.assertEqual(self.worker.metric_samples.count(), 1)
        info['metrics']['cpu_percent'] = float('nan')
        with self.assertRaises(ValidationError):
            report(self.worker.pk, {'agent_info': info})
        self.assertEqual(self.worker.metric_samples.count(), 1)
        self.assertEqual(self.client.get('/api/workers').status_code, 401)
        self.user.user_permissions.add(Permission.objects.get(codename='view_worker', content_type__app_label='API'))
        self.client.force_login(self.user)
        response = self.client.get('/api/workers')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('token_hash', response.content.decode())
        self.assertEqual(self.client.patch(f'/api/workers/{self.worker.pk}', {}, content_type='application/json').status_code, 403)

    def test_pause_releases_remaining_ids_and_resume_skips_confirmed(self):
        chunk = lease(self.worker.pk)
        transition_job(self.job.pk, 'pause', self.user)
        response = report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'drained': False})
        self.assertEqual(response['command'], 'drain')
        response = report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'drained': True,
            'results': [{'external_id': 0, 'status': 'not_found'}]})
        self.assertEqual(response['command'], 'done')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'paused')
        transition_job(self.job.pk, 'resume', self.user)
        resumed = lease(self.other.pk)
        self.assertEqual(resumed.pk, chunk.pk)
        self.assertEqual(resumed.attempt, 2)
        self.assertEqual(list(resumed.items.values_list('external_id', flat=True)), [0])

    def test_resume_while_download_is_draining(self):
        chunk = lease(self.worker.pk)
        transition_job(self.job.pk, 'pause', self.user)
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='API', codename__in=['view_job', 'change_job']))
        self.client.force_login(self.user)
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/'), 'Продолжить')
        transition_job(self.job.pk, 'resume', self.user)
        response = report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'drained': True})
        self.assertEqual(response['command'], 'continue')
        chunk.refresh_from_db()
        self.assertEqual(chunk.status, 'leased')

    def test_revoked_worker_cannot_report_and_history_is_idempotent(self):
        chunk = lease(self.worker.pk)
        update_job(self.job.pk, {'worker_ids': [self.other.pk]}, self.user)
        with self.assertRaises(TransitionError):
            report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1})
        resumed = lease(self.other.pk)
        now = timezone.now()
        attempt = {'number': 1, 'status': 'failed', 'error_code': 'HTTP_500',
                   'started_at': (now - timedelta(seconds=2)).isoformat(), 'finished_at': now.isoformat()}
        data = {'chunk_id': resumed.pk, 'attempt': resumed.attempt,
                'results': [{'external_id': 0, 'status': 'failed', 'attempts': [attempt]}]}
        report(self.other.pk, data)
        report(self.other.pk, data)
        self.assertEqual(DownloadAttempt.objects.count(), 1)
        attempt['finished_at'] = 'not a date'
        with self.assertRaises(ValidationError):
            report(self.other.pk, data)

    def test_panel_settings_permissions_search_and_summary(self):
        permissions = Permission.objects.filter(content_type__app_label='API', codename__in=['view_job', 'change_job'])
        self.user.user_permissions.add(*permissions)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(f'/jobs/{self.job.pk}/edit/').status_code, 200)
        response = self.client.post(f'/jobs/{self.job.pk}/edit/', {'name': 'Changed', 'workers': [self.worker.pk], 'threads': 4})
        self.assertEqual(response.status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.options['threads'], 4)
        self.assertEqual(self.job.name, 'Changed')
        response = self.client.get(f'/api/jobs/{self.job.pk}').json()
        self.assertIn('warnings', response)
        self.assertEqual(response['downloaded_bytes'], 0)
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/'), 'Сейчас в работе')
        self.user.user_permissions.remove(Permission.objects.get(codename='change_job', content_type__app_label='API'))
        self.assertEqual(self.client.patch(f'/api/jobs/{self.job.pk}', {}, content_type='application/json').status_code, 403)

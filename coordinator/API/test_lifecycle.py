from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction
from django.db import OperationalError
from django.test import TestCase
from django.utils import timezone

from .agent_services import lease, recover, report
from .models import Job, Worker
from .services import create_job, transition_job


class LifecycleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('lifecycle', password='test')
        self.client.force_login(self.user)
        self.worker = Worker.objects.create(name='agent', host='localhost', storage_path='/data',
                                            min_free_space_gb=0, free_bytes=100, agent_protocol=3)
        self.job = create_job({'name': 'test', 'range': '[1,10]', 'worker_ids': [self.worker.pk]}, self.user)
        self.job = transition_job(self.job.pk, 'start', self.user)

    def recover(self):
        with transaction.atomic():
            recover(Job.objects.select_for_update().get(pk=self.job.pk))
        self.job.refresh_from_db()

    def test_unavailable_grace_then_stop_once(self):
        self.recover()
        self.assertEqual(self.job.status, 'running')
        self.assertIsNotNone(self.job.unavailable_since)
        Job.objects.filter(pk=self.job.pk).update(unavailable_since=timezone.now() - timedelta(seconds=301))
        self.recover()
        self.recover()
        self.assertEqual(self.job.status, 'stopped')
        self.assertEqual(self.job.stop_reason, 'NO_AVAILABLE_WORKERS')
        self.assertEqual(self.job.events.filter(action='automatic_stop').count(), 1)

    def test_heartbeat_resets_grace_and_pause_does_not_expire(self):
        self.recover()
        report(self.worker.pk, {'free_bytes': 100})
        self.recover()
        self.assertIsNone(self.job.unavailable_since)
        transition_job(self.job.pk, 'pause', self.user)
        Job.objects.filter(pk=self.job.pk).update(unavailable_since=timezone.now() - timedelta(days=1))
        self.recover()
        self.assertEqual(self.job.status, 'paused')
        resumed = transition_job(self.job.pk, 'resume', self.user)
        self.assertIsNone(resumed.unavailable_since)

    def test_disabled_timeout_and_disk_reserve(self):
        Job.objects.filter(pk=self.job.pk).update(options={'stop_without_workers_seconds': 0})
        self.recover()
        self.assertIsNone(self.job.unavailable_since)
        Job.objects.filter(pk=self.job.pk).update(options={})
        Worker.objects.filter(pk=self.worker.pk).update(last_heartbeat_at=timezone.now(), min_free_space_gb=1)
        self.recover()
        self.assertIsNotNone(self.job.unavailable_since)

    def test_invalid_options_cancel_lease_and_remain_inspectable(self):
        report(self.worker.pk, {'free_bytes': 100})
        chunk = lease(self.worker.pk)
        Job.objects.filter(pk=self.job.pk).update(options={'threads': 'broken'})
        response = report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt})
        self.assertEqual(response['command'], 'stop')
        self.job.refresh_from_db()
        chunk.refresh_from_db()
        self.assertEqual(self.job.status, 'failed')
        self.assertEqual(chunk.status, 'cancelled')
        self.assertEqual(self.job.events.filter(action='operations_interrupted').count(), 1)
        self.assertEqual(self.job.stop_reason, 'INVALID_JOB_CONFIGURATION')
        self.assertEqual(self.client.get(f'/jobs/{self.job.pk}/').status_code, 200)
        detail = self.client.get(f'/api/jobs/{self.job.pk}')
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json()['configuration_error'])
        self.assertEqual(self.client.get('/api/jobs').status_code, 200)

    def test_recovery_continues_past_invalid_job(self):
        Job.objects.filter(pk=self.job.pk).update(options={'threads': -1})
        other = create_job({'name': 'other', 'range': '[1,2]', 'worker_ids': [self.worker.pk]}, self.user)
        transition_job(other.pk, 'start', self.user)
        call_command('recover_leases')
        self.job.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.job.status, 'failed')
        self.assertIsNotNone(other.unavailable_since)

    def test_new_job_form_exposes_timeout(self):
        from .views import JobForm
        self.assertIn('stop_without_workers_seconds', JobForm().fields)

    def test_invalid_configuration_cannot_resume(self):
        transition_job(self.job.pk, 'pause', self.user)
        Job.objects.filter(pk=self.job.pk).update(options={'threads': -1})
        from django.urls import reverse
        response = self.client.post(reverse('job-action', args=[self.job.pk, 'resume']))
        self.assertEqual(response.status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'paused')

    def test_recovery_loop_retries_temporary_database_failure(self):
        from API.management.commands.recover_leases import Command
        command = Command()
        with self.assertLogs('API.management.commands.recover_leases', level='WARNING') as logs, \
                patch.object(command, 'recover_once', side_effect=[OperationalError('temporary'), KeyboardInterrupt]), \
                patch('API.management.commands.recover_leases.time.sleep'):
            command.handle(loop=True, interval=1)
        self.assertIn('Database unavailable', logs.output[0])

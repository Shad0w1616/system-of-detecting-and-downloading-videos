import uuid
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from .agent_services import lease, report
from .attempt_events import receive
from .models import Job, Worker, Item, RangeChunk, ItemRetry, MaterialMetadata, DownloadAttempt
from .retries import retry_failed
from .services import create_job, transition_job, TransitionError


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class MetadataRetryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='API', codename__in=['add_job', 'change_job', 'view_job']))
        self.worker = Worker.objects.create(name='vm', host='vm', ssh_user='agent', storage_path='/data', min_free_space_gb=0, free_bytes=10**9)
        self.job = create_job({'name': 'Original', 'range': '[100,102]', 'chunk_size': 3, 'worker_ids': [self.worker.pk]}, self.user)
        transition_job(self.job.pk, 'start', self.user)
        self.chunk = lease(self.worker.pk)
        self.client.force_login(self.user)

    def send(self, results):
        return report(self.worker.pk, {'chunk_id': self.chunk.pk, 'attempt': self.chunk.attempt, 'results': results})

    def discovery(self, number=1, title='Video'):
        return {'event_id': str(uuid.uuid4()), 'at': timezone.now().isoformat(), 'chunk_id': self.chunk.pk,
            'lease_attempt': self.chunk.attempt, 'external_id': 100, 'number': number, 'state': 'found', 'error_code': '',
            'metadata': {'title': title, 'source_url': 'https://kinescope.io/100', 'hls_url': 'https://example.org/master.m3u8?token=secret', 'discovered_at': timezone.now().isoformat()}}

    def test_checkpoint_out_of_order_recovery_and_timestamps(self):
        created = self.chunk.created_at
        updated = self.chunk.updated_at
        self.send([{'external_id': 102, 'status': 'not_found'}])
        self.chunk.refresh_from_db()
        self.assertEqual(self.chunk.next_id, 100)
        self.assertGreater(self.chunk.updated_at, updated)
        self.send([{'external_id': 100, 'status': 'failed'}])
        self.chunk.refresh_from_db()
        self.assertEqual(self.chunk.next_id, 101)
        self.chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        self.chunk.save()
        old_attempt = self.chunk.attempt
        self.chunk = lease(self.worker.pk)
        self.assertEqual(self.chunk.next_id, 101)
        self.assertEqual(self.chunk.created_at, created)
        with self.assertRaises(TransitionError):
            report(self.worker.pk, {'chunk_id': self.chunk.pk, 'attempt': old_attempt, 'results': [{'external_id': 101, 'status': 'failed'}]})
        self.send([{'external_id': 101, 'status': 'not_found'}])
        self.chunk.refresh_from_db()
        self.assertEqual((self.chunk.next_id, self.chunk.status), (103, 'completed'))

    def test_discovery_survives_failure_and_late_replay_without_counting_done(self):
        event = self.discovery()
        receive(self.worker.pk, {'events': [event]})
        receive(self.worker.pk, {'events': [event]})
        self.assertEqual(MaterialMetadata.objects.count(), 1)
        self.assertEqual(self.job.items.count(), 0)
        self.assertNotIn('token=secret', str(list(self.job.events.values('details'))))
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/items/100/'), 'Итоговый результат ещё не получен')
        self.send([{'external_id': 100, 'status': 'failed', 'error_code': 'MEDIA_TOOL_FAILED'}])
        item = self.job.items.get()
        self.assertEqual(item.title, 'Video')
        self.assertEqual(item.source_url, 'https://kinescope.io/100')
        self.assertTrue(item.discovered_at)
        receive(self.worker.pk, {'events': [self.discovery(2, 'Newer')]})
        receive(self.worker.pk, {'events': [self.discovery(1, 'Older')]})
        self.assertEqual(MaterialMetadata.objects.get().title, 'Newer')
        self.assertEqual(Item.objects.get().title, 'Video')

    def test_late_metadata_enriches_missing_result_and_rejects_invalid(self):
        self.send([{'external_id': 100, 'status': 'failed'}])
        event = self.discovery()
        event['metadata']['source_url'] = 'javascript:bad'
        with self.assertRaises(ValidationError):
            receive(self.worker.pk, {'events': [event]})
        self.assertFalse(MaterialMetadata.objects.exists())
        event['metadata']['source_url'] = 'https://kinescope.io/100'
        receive(self.worker.pk, {'events': [event]})
        self.assertEqual(Item.objects.get().title, 'Video')

    def finish_source(self):
        now = timezone.now().isoformat()
        self.send([{'external_id': 100, 'status': 'failed', 'attempts': [{'number': 1, 'status': 'failed', 'error_code': 'HTTP_500', 'started_at': now, 'finished_at': now}]},
            {'external_id': 101, 'status': 'completed'}, {'external_id': 102, 'status': 'failed'}])

    def test_sparse_retry_never_allocates_success_and_is_idempotent(self):
        self.finish_source()
        retry, created = retry_failed(self.job.pk, self.user)
        self.assertTrue(created)
        replay, created = retry_failed(self.job.pk, self.user)
        self.assertFalse(created)
        self.assertEqual(retry.pk, replay.pk)
        self.assertEqual(retry.target_count, 2)
        self.assertEqual(list(retry.chunks.values_list('range_start', 'range_end')), [(100, 100), (102, 102)])
        self.assertEqual(DownloadAttempt.objects.count(), 1)
        for identifier in (100, 102):
            chunk = lease(self.worker.pk)
            self.assertEqual((chunk.job_id, chunk.range_start, chunk.next_id), (retry.pk, identifier, identifier))
            report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt, 'results': [{'external_id': identifier, 'status': 'completed'}]})
        retry.refresh_from_db()
        self.assertEqual(retry.status, 'completed')
        self.assertEqual(self.job.items.filter(status='failed').count(), 2)
        self.assertEqual(self.client.get(f'/api/jobs/{retry.pk}').json()['total_ids'], 2)
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/'), f'Повтор #{retry.pk}')

    def test_selected_retry_and_repeat_failure_chain(self):
        self.finish_source()
        response = self.client.post(f'/jobs/{self.job.pk}/retry/', {'mode': 'selected', 'ids': ['100']})
        retry = Job.objects.get(retry_of=self.job)
        self.assertRedirects(response, f'/jobs/{retry.pk}/')
        response = self.client.post(f'/jobs/{self.job.pk}/retry/', {'mode': 'selected', 'ids': ['100']})
        self.assertEqual(Job.objects.filter(retry_of=self.job).count(), 1)
        chunk = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt, 'results': [{'external_id': 100, 'status': 'failed'}]})
        next_retry, _ = retry_failed(retry.pk, self.user, [100])
        self.assertNotEqual(next_retry.pk, retry.pk)
        self.assertEqual(ItemRetry.objects.count(), 2)
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/items/100/'), f'повтор #{retry.pk}')
        for ids in ([101], [999], [], ['100']):
            with self.assertRaises(ValidationError):
                retry_failed(self.job.pk, self.user, ids)

    def test_permissions_post_only_and_csrf(self):
        self.finish_source()
        from django.test import Client
        self.assertEqual(self.client.get(f'/jobs/{self.job.pk}/retry/').status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(f'/jobs/{self.job.pk}/retry/', {'mode': 'all'}).status_code, 403)
        viewer = get_user_model().objects.create_user('viewer')
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label='API', codename='view_job'))
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(f'/jobs/{self.job.pk}/retry/', {'mode': 'all'}).status_code, 403)
        with self.assertRaises(PermissionDenied):
            retry_failed(self.job.pk, viewer)
        self.assertEqual(ItemRetry.objects.count(), 0)

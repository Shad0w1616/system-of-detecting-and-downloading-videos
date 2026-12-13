from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import TestCase
from django.utils import timezone
from .agent_services import lease, recover, report
from .models import Download, FileRecord, Item, Job, Worker, WorkerAudit
from .services import TransitionError, create_job, transition_job


class AgentTests(TestCase):
    def test_activity_preserves_separate_container_and_cache_sizes(self):
        from django.core.exceptions import ValidationError
        chunk = lease(self.worker.pk)
        entry = {'external_id': 0, 'status': 'downloading', 'bytes': 1000,
                 'attempt': 2, 'assembled_bytes': 20, 'cached_bytes': 1000}
        payload = {'chunk_id': chunk.pk, 'attempt': 1, 'activity': [entry]}
        report(self.worker.pk, payload)
        chunk.refresh_from_db()
        self.assertEqual(chunk.activity[0]['assembled_bytes'], 20)
        self.assertEqual(chunk.activity[0]['cached_bytes'], 1000)
        entry['assembled_bytes'] = -1
        with self.assertRaises(ValidationError):
            report(self.worker.pk, payload)
        entry.pop('assembled_bytes')
        entry.pop('cached_bytes')
        report(self.worker.pk, payload)  # Older agents remain supported.

    def test_token_cache_avoids_rehash_and_respects_rotation(self):
        from unittest.mock import patch
        from django.contrib.auth.hashers import check_password
        from .agent_views import verify_agent_token, _verified_tokens
        _verified_tokens.clear()
        encoded = make_password('cache-test-token')
        rotated = make_password('replacement-token')
        with patch('API.agent_views.check_password', wraps=check_password) as check:
            self.assertTrue(verify_agent_token('cache-test-token', encoded))
            self.assertTrue(verify_agent_token('cache-test-token', encoded))
            self.assertEqual(check.call_count, 1)
            self.assertFalse(verify_agent_token('wrong', encoded))
            self.assertFalse(verify_agent_token('cache-test-token', rotated))
            self.assertTrue(verify_agent_token('replacement-token', rotated))
        _verified_tokens.clear()

    def test_activity_validation_and_staleness(self):
        from django.core.exceptions import ValidationError
        from django.contrib.auth.models import Permission
        chunk = lease(self.worker.pk)
        entry = {'external_id': 0, 'status': 'downloading', 'bytes': 1024, 'attempt': 1}
        payload = {'chunk_id': chunk.pk, 'attempt': 1, 'activity': [entry]}
        report(self.worker.pk, payload)
        self.user.user_permissions.add(Permission.objects.get(codename='view_job', content_type__app_label='API'))
        self.client.force_login(self.user)
        url = f'/api/jobs/{self.job.pk}'
        self.assertEqual(self.client.get(url).json()['activity'][0]['bytes'], 1024)
        entry['external_id'] = 99
        with self.assertRaises(ValidationError):
            report(self.worker.pk, payload)
        chunk.refresh_from_db()
        self.assertEqual(chunk.activity[0]['external_id'], 0)
        chunk.activity_at = timezone.now() - timedelta(seconds=21)
        chunk.save()
        self.assertEqual(self.client.get(url).json()['activity'], [])
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save()
        reassigned = lease(self.other.pk)
        self.assertEqual(reassigned.activity, [])
        with self.assertRaises(TransitionError):
            report(self.worker.pk, payload)

    def test_file_details_are_validated_and_replays_do_not_overwrite(self):
        from django.core.exceptions import ValidationError
        chunk = lease(self.worker.pk)
        info = {'local_path': '/data/0/video.mp4', 'size': 123,
                'sha256': 'a' * 64, 'mime_type': 'video/mp4'}
        result = {'external_id': 0, 'status': 'completed', 'file_info': info}
        payload = {'chunk_id': chunk.pk, 'attempt': chunk.attempt, 'results': [result]}
        for path in ['/other/video.mp4', '/data/../secret', '/data2/video.mp4', 'relative.mp4']:
            result['file_info'] = {**info, 'local_path': path}
            with self.assertRaises(ValidationError):
                report(self.worker.pk, payload)
            self.assertFalse(Item.objects.exists())
        result['file_info'] = info
        report(self.worker.pk, payload)
        result['file_info'] = {**info, 'size': 999}
        report(self.worker.pk, payload)
        item = Item.objects.get()
        self.assertEqual(item.file_info['size'], 123)
        self.assertEqual(item.worker_id, self.worker.pk)
        self.assertEqual(Download.objects.get(item=item).status, 'completed')
        file = FileRecord.objects.get(download__item=item)
        self.assertEqual((file.storage_path, file.size, file.sha256), ('/data/0/video.mp4', 123, 'a' * 64))

    def setUp(self):
        self.user = get_user_model().objects.create_user('operator')
        self.worker = Worker.objects.create(name='one', host='localhost', ssh_user='agent', storage_path='/data',
                                            min_free_space_gb=0, free_bytes=100, token_hash=make_password('secret'))
        self.other = Worker.objects.create(name='two', host='localhost', ssh_user='agent', storage_path='/data',
                                           min_free_space_gb=0, free_bytes=100)
        self.job = create_job({'name': 'test', 'range': '[0,2]', 'chunk_size': 2,
                               'worker_ids': [self.worker.pk, self.other.pk]}, self.user)
        transition_job(self.job.pk, 'start', self.user)

    def test_chunks_cover_range_without_overlap(self):
        first = lease(self.worker.pk)
        self.assertEqual((first.range_start, first.range_end), (0, 1))
        self.assertEqual(lease(self.worker.pk).pk, first.pk)
        last = lease(self.other.pk)
        self.assertEqual((last.range_start, last.range_end), (2, 2))

    def test_recovery_preserves_results_and_rejects_stale_owner(self):
        first = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': first.pk, 'attempt': 1, 'results': [{'external_id': 1, 'status': 'not_found'}]})
        first.lease_expires_at = timezone.now() - timedelta(seconds=1)
        first.save()
        new = lease(self.other.pk)
        self.assertEqual(new.pk, first.pk)
        self.assertEqual(new.attempt, 2)
        self.assertEqual(list(new.items.values_list('external_id', flat=True)), [1])
        with self.assertRaises(TransitionError):
            report(self.worker.pk, {'chunk_id': first.pk, 'attempt': 1})

    def test_expired_leases_prefer_previous_owner_but_allow_failover(self):
        first = lease(self.worker.pk)
        second = lease(self.other.pk)
        expired = timezone.now() - timedelta(seconds=1)
        type(first).objects.filter(pk__in=[first.pk, second.pk]).update(lease_expires_at=expired)
        # Although the first range is older, worker two recovers its own second
        # block so its on-disk HLS cache remains usable after coordinator restart.
        recovered = lease(self.other.pk)
        self.assertEqual(recovered.pk, second.pk)
        self.assertEqual(recovered.attempt, 2)
        event = self.job.events.filter(action='leased', chunk=second).latest('created_at')
        self.assertIn('локальной докачки', event.details['allocation']['reasons'][-1])
        # The previous owner of the first block may remain offline. Another
        # eligible worker still receives that pending block after finishing its own.
        report(self.other.pk, {'chunk_id': second.pk, 'attempt': 2,
                               'results': [{'external_id': 2, 'status': 'not_found'}]})
        failed_over = lease(self.other.pk)
        self.assertEqual(failed_over.pk, first.pk)
        self.assertEqual(failed_over.attempt, 2)

    def test_idempotence_and_completion(self):
        first = lease(self.worker.pk)
        payload = {'chunk_id': first.pk, 'attempt': 1, 'results': [{'external_id': 1, 'status': 'not_found'}]}
        report(self.worker.pk, payload)
        report(self.worker.pk, payload)
        self.assertEqual(Item.objects.count(), 1)
        payload['results'] = [{'external_id': 0, 'status': 'completed', 'hls_url': 'https://kinescope.io/example/master.m3u8'}]
        self.assertEqual(report(self.worker.pk, payload)['command'], 'done')
        self.assertEqual(report(self.worker.pk, payload)['command'], 'done')
        last = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': last.pk, 'attempt': 1, 'results': [{'external_id': 2, 'status': 'forbidden'}]})
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'completed')
        self.assertIsNone(lease(self.worker.pk))

    def test_pause_expiry_and_stop(self):
        chunk = lease(self.worker.pk)
        transition_job(self.job.pk, 'pause', self.user)
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save()
        self.job.refresh_from_db()
        recover(self.job)
        self.assertEqual(self.job.status, 'paused')
        self.assertIsNone(lease(self.other.pk))
        transition_job(self.job.pk, 'resume', self.user)
        chunk = lease(self.worker.pk)
        transition_job(self.job.pk, 'stop', self.user)
        self.assertEqual(report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt})['command'], 'stop')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'stopped')

    def test_disk_reserve(self):
        self.worker.min_free_space_gb = 1
        self.worker.save()
        self.assertIsNone(lease(self.worker.pk))

    def test_operator_can_read_results_and_counts(self):
        from django.contrib.auth.models import Permission
        self.user.user_permissions.add(Permission.objects.get(codename='view_job', content_type__app_label='API'))
        self.client.force_login(self.user)
        chunk = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1, 'results': [{'external_id': 0, 'status': 'failed'}]})
        detail = self.client.get(f'/api/jobs/{self.job.pk}').json()
        self.assertEqual(detail['processed_ids'], 1)
        self.assertEqual(detail['failed_ids'], 1)
        self.assertEqual(self.client.get(f'/api/jobs/{self.job.pk}/items').json()['results'][0]['external_id'], 0)
        self.assertEqual(self.client.get(f'/api/jobs/{self.job.pk}/items?offset=-1').status_code, 400)

    def test_agent_api_auth_validation_and_progress(self):
        url = f'/api/workers/{self.worker.pk}/heartbeat'
        self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 401)
        headers = {'HTTP_AUTHORIZATION': 'Bearer secret'}
        response = self.client.post(f'/api/workers/{self.worker.pk}/lease', {}, content_type='application/json', **headers)
        self.assertTrue(response.json()['upgrade_required'])
        self.assertIsNone(response.json()['chunk'])
        agent_info = {'version': '0.7.0', 'protocol': 3, 'metrics': {}}
        self.assertEqual(self.client.post(url, {'free_bytes': 100, 'agent_info': agent_info}, content_type='application/json', **headers).status_code, 200)
        response = self.client.post(f'/api/workers/{self.worker.pk}/lease', {}, content_type='application/json', **headers)
        self.assertEqual(response.status_code, 200)
        chunk = response.json()['chunk']
        response = self.client.post(url, {'chunk_id': chunk['id'], 'attempt': chunk['attempt'], 'results': [{'external_id': 99, 'status': 'completed'}]}, content_type='application/json', **headers)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Item.objects.exists())

    def test_agent_registers_its_version_and_storage(self):
        headers = {'HTTP_AUTHORIZATION': 'Bearer secret'}
        url = f'/api/workers/{self.worker.pk}/register'
        info = {'version': '0.7.0', 'protocol': 3, 'metrics': {}}
        response = self.client.post(url, {'storage_path': '/data', 'agent_info': info},
                                    content_type='application/json', **headers)
        self.assertEqual(response.status_code, 200)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.agent_version, '0.7.0')
        self.assertIsNotNone(self.worker.last_heartbeat_at)
        audit = WorkerAudit.objects.get(worker=self.worker, action='registered', source='agent')
        self.assertEqual(audit.details['version'], '0.7.0')
        response = self.client.post(url, {'storage_path': '/wrong', 'agent_info': info},
                                    content_type='application/json', **headers)
        self.assertEqual(response.status_code, 400)

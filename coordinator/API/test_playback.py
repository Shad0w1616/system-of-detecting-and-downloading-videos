import http.client
import json
from pathlib import Path
import shutil
import ssl
import tempfile
import sys
from unittest.mock import patch
import unittest
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from . import test_agents
from .agent_services import lease
from .models import Item
from .worker_services import rotate_token
from .video_views import playback_worker
from datetime import timedelta
from django.utils import timezone


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class PlaybackTests(TestCase):
    @patch('API.video_views.stored_video_exists', return_value=True)
    def test_suggestions_use_saved_titles_id_prefix_and_limit(self, exists):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/videos/suggestions/', {'q': 'saved'}).json()['results'],
                         [{'id': '0', 'title': 'Saved video'}])
        for external_id in range(200810246, 200810258):
            Item.objects.create(job=self.job, chunk=self.item.chunk, worker=self.worker,
                                external_id=external_id, status='completed', title='Lecture',
                                file_info={'size': 10})
        Item.objects.create(job=self.job, chunk=self.item.chunk, worker=self.worker,
                            external_id=200810259, status='failed', title='Lecture failure',
                            file_info={'size': 10})
        response = self.client.get('/videos/suggestions/', {'q': '20081'})
        results = response.json()['results']
        self.assertEqual(len(results), 8)
        self.assertEqual(len({row['id'] for row in results}), 8)
        self.assertTrue(all(row['title'] == 'Lecture' for row in results))
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        for query in ('', '  ', 'no-match', '9' * 200):
            self.assertEqual(self.client.get('/videos/suggestions/', {'q': query}).json()['results'], [])

    @patch('API.video_views.stored_video_exists', return_value=True)
    def test_suggestions_permissions_and_reused_video(self, exists):
        from .models import Job, RangeChunk
        self.assertEqual(self.client.get('/videos/suggestions/?q=saved').status_code, 302)
        self.client.force_login(self.user)
        reused = Job.objects.create(name='Cache reuse', created_by=self.user)
        chunk = RangeChunk.objects.create(job=reused, range_start=0, range_end=1)
        Item.objects.create(job=reused, chunk=chunk, worker=self.worker, external_id=0,
                            status='skipped', title='Saved duplicate', file_info={'size': 10})
        results = self.client.get('/videos/suggestions/?q=saved').json()['results']
        self.assertEqual(results, [{'id': '0', 'title': 'Saved video'}])
        self.user.user_permissions.clear()
        self.assertEqual(self.client.get('/videos/suggestions/?q=saved').status_code, 403)

    def test_suggestions_hide_missing_and_unreachable_storage(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/videos/suggestions/?q=saved').json()['results'], [])
        self.worker.playback = {'port': 8098, 'token': 'test', 'fingerprint': 'a' * 64}
        self.worker.save()
        with patch('API.video_views.connect_playback') as connect:
            upstream = connect.return_value.getresponse.return_value
            for status, size in ((404, '100'), (403, '100'), (503, '100'), (200, '0')):
                upstream.status = status
                upstream.getheader.return_value = size
                self.assertEqual(self.client.get('/videos/suggestions/?q=saved').json()['results'], [])
            upstream.status = 200
            upstream.getheader.return_value = '10'
            self.assertEqual(len(self.client.get('/videos/suggestions/?q=saved').json()['results']), 1)
            connect.side_effect = TimeoutError()
            self.assertEqual(self.client.get('/videos/suggestions/?q=saved').json()['results'], [])

    def test_asgi_video_response_stays_streaming(self):
        from asgiref.sync import async_to_sync
        from django.test import AsyncClient
        self.client.force_login(self.user)
        self.worker.playback = {'port': 8098, 'token': 'test', 'fingerprint': 'a' * 64}
        self.worker.save()
        client = AsyncClient()
        client.cookies = self.client.cookies
        with patch('API.video_views.connect_playback') as connect:
            upstream = connect.return_value.getresponse.return_value
            upstream.status = 206
            upstream.getheader.side_effect = lambda name: {'Content-Length': '4', 'Content-Range': 'bytes 3-6/10'}.get(name)
            upstream.read.side_effect = [b'3456', b'']
            async def run():
                response = await client.get(self.url, headers={'Range': 'bytes=3-6'})
                self.assertTrue(response.is_async)
                self.assertEqual(upstream.read.call_count, 0)
                self.assertEqual(b''.join([block async for block in response.streaming_content]), b'3456')
            async_to_sync(run)()
            self.assertTrue(connect.return_value.close.called)

    def test_library_search_title_id_and_untrusted_query(self):
        self.client.force_login(self.user)
        for query in ('saved', 'VIDEO', '0', '  Saved video  '):
            response = self.client.get('/videos/', {'q': query})
            self.assertEqual([row.pk for row in response.context['page']], [self.item.pk])
        for query in ('99999999999999999999999999999', '<script>', 'not-here'):
            response = self.client.get('/videos/', {'q': query})
            self.assertEqual(response.context['page'].paginator.count, 0)
        response = self.client.get('/videos/', {'q': '<script>'})
        self.assertContains(response, '&lt;script&gt;')

    def test_search_pagination_and_duplicate_download_job(self):
        self.client.force_login(self.user)
        for external_id in range(1, 32):
            Item.objects.create(job=self.job, chunk=self.item.chunk, worker=self.worker,
                                external_id=external_id, status='completed', title='Saved video',
                                file_info={'size': 10})
        response = self.client.get('/videos/', {'q': 'Saved video', 'page': 2})
        self.assertEqual(response.context['page'].paginator.count, 32)
        self.assertEqual(len(response.context['page']), 2)
        self.assertContains(response, '?q=Saved+video&amp;page=1')

    def setUp(self):
        test_agents.AgentTests.setUp(self)
        # These tests cover DB selection, search and pagination. Physical storage
        # filtering is exercised separately below and in the real TLS tests.
        library_storage = patch('API.video_views.verified_videos', side_effect=lambda items: (list(items), 0))
        library_storage.start()
        self.addCleanup(library_storage.stop)
        self.user.user_permissions.add(Permission.objects.get(codename='view_job', content_type__app_label='API'))
        self.item = Item.objects.create(job=self.job, chunk=lease(self.worker.pk), worker=self.worker,
                                       external_id=0, status='completed', title='Saved video',
                                       file_info={'size': 10, 'local_path': '/data/0/0/video.mp4'})
        self.url = f'/jobs/{self.job.pk}/items/0/video/'

    def test_library_deduplicates_before_pagination_and_preserves_download_job(self):
        from .models import Job, RangeChunk
        self.client.force_login(self.user)
        now = timezone.now()
        self.item.downloaded_at = now
        self.item.save()
        reused_job = Job.objects.create(name='Reused', created_by=self.user)
        chunk = RangeChunk.objects.create(job=reused_job, range_start=0, range_end=100)
        for external_id in range(35):
            Item.objects.create(job=reused_job, chunk=chunk, worker=self.worker,
                                external_id=external_id, status='skipped', file_info={'size': 10},
                                downloaded_at=now + timedelta(minutes=1))
        page = self.client.get('/videos/').context['page']
        self.assertEqual(page.paginator.count, 35)
        rows = list(page.object_list) + list(self.client.get('/videos/?page=2').context['page'].object_list)
        self.assertEqual(len({row.external_id for row in rows}), 35)
        self.assertEqual(next(row for row in rows if row.external_id == 0).pk, self.item.pk)
        # A new actual download replaces the previous download, but not with a cache hit.
        newer = Item.objects.get(job=reused_job, external_id=0)
        newer.status = 'completed'
        newer.save()
        rows = list(self.client.get('/videos/').context['page'].object_list)
        rows += list(self.client.get('/videos/?page=2').context['page'].object_list)
        self.assertEqual(next(row for row in rows if row.external_id == 0).job_id, reused_job.pk)
        self.assertEqual(Item.objects.filter(external_id=0).count(), 2)

    def test_library_skipped_fallback_does_not_claim_original_download(self):
        self.client.force_login(self.user)
        self.item.status = 'skipped'
        self.item.save()
        self.assertContains(self.client.get('/videos/'), 'исходное задание не найдено')

    def test_permissions_library_and_legacy_card(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/videos/'), 'Saved video')
        library = self.client.get('/videos/')
        self.assertContains(library, 'data-library-preview', count=1)
        self.assertContains(library, f'data-preview-source="{self.url}"')
        card = self.client.get(f'/jobs/{self.job.pk}/items/0/')
        self.assertContains(card, 'Проверяем наличие файла')
        self.assertContains(card, f'preload="none" src="{self.url}"')
        self.assertContains(card, 'playback.js?v=20261204h')
        availability = self.url.replace('/video/', '/availability/')
        self.assertEqual(self.client.get(availability).json()['state'], 'unconfigured')
        self.assertEqual(self.client.get(self.url).status_code, 503)
        self.item.status = 'failed'
        self.item.save()
        self.assertNotContains(self.client.get('/videos/'), 'Saved video')
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.user.user_permissions.clear()
        self.assertEqual(self.client.get('/videos/').status_code, 403)
        self.assertEqual(self.client.get(availability).status_code, 403)

    def test_authenticated_registration_validation_and_token_rotation(self):
        url = f'/api/workers/{self.worker.pk}/playback'
        data = {'port': 8098, 'fingerprint': 'a' * 64, 'token': 'b' * 43}
        self.assertEqual(self.client.post(url, data=json.dumps(data), content_type='application/json').status_code, 401)
        response = self.client.post(url, data=json.dumps(data), content_type='application/json', HTTP_AUTHORIZATION='Bearer secret')
        self.assertEqual(response.status_code, 200)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.playback, data)
        data['port'] = 22
        self.assertEqual(self.client.post(url, data=json.dumps(data), content_type='application/json',
                                         HTTP_AUTHORIZATION='Bearer secret').status_code, 400)
        rotate_token(self.worker.pk)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.playback, {})

    def test_storage_service_serves_offline_agents_files_and_never_leases(self):
        from .models import Worker
        self.worker.playback = {'storage_id': 'les-shared-test'}
        self.worker.enabled = False
        self.worker.save()
        storage = Worker.objects.create(name='Storage', host='localhost', storage_path='/shared', ssh_user='test',
                    playback={'storage_id': 'les-shared-test', 'storage_only': True, 'port': 8098})
        self.item.worker = self.worker
        self.assertEqual(playback_worker(self.item).pk, storage.pk)
        self.job.workers.add(storage)
        self.assertIsNone(lease(storage.pk))
        from .views import JobForm
        from .services import create_job
        from django.core.exceptions import ValidationError
        self.assertNotIn(storage.pk, JobForm().fields['workers'].queryset.values_list('pk', flat=True))
        self.assertIn(self.other.pk, JobForm().fields['workers'].queryset.values_list('pk', flat=True))
        with self.assertRaises(ValidationError):
            create_job({'name': 'invalid storage task', 'range': '[0,1]', 'worker_ids': [storage.pk]}, self.user)

    def test_publish_check_rejects_expired_transferred_or_stopped_lease(self):
        url = f'/api/workers/{self.worker.pk}/publish-check'
        data = {'chunk_id': self.item.chunk_id, 'attempt': 1, 'external_id': 0}
        def post():
            return self.client.post(url, data=json.dumps(data), content_type='application/json', HTTP_AUTHORIZATION='Bearer secret')
        self.assertEqual(post().status_code, 200)
        chunk = self.item.chunk
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save()
        self.assertEqual(post().status_code, 409)
        chunk.lease_expires_at = timezone.now() + timedelta(seconds=60)
        chunk.leased_by = self.other
        chunk.save()
        self.assertEqual(post().status_code, 409)
        chunk.leased_by = self.worker
        chunk.save()
        self.job.status = 'stopped'
        self.job.save()
        self.assertEqual(post().status_code, 409)

    @unittest.skipUnless(shutil.which('openssl'), 'OpenSSL required for real TLS agent test')
    def test_real_tls_stream_range_head_missing_file_and_certificate_pin(self):
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[2])] + sys.path):
            from agent.playback import PlaybackServer
        self.client.force_login(self.user)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / '0' / '0' / 'video.mp4'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'0123456789')
            server = PlaybackServer(root, 0, '127.0.0.1')
            try:
                self.worker.host = '127.0.0.1'
                self.worker.playback = server.info()
                self.worker.save()
                availability = self.url.replace('/video/', '/availability/')
                self.assertEqual(self.client.get(availability).json()['state'], 'available')
                self.assertEqual(self.client.get('/videos/suggestions/?q=saved').json()['results'],
                                 [{'id': '0', 'title': 'Saved video'}])
                response = self.client.get(self.url, HTTP_RANGE='bytes=3-6')
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response['Content-Range'], 'bytes 3-6/10')
                self.assertEqual(b''.join(response.streaming_content), b'3456')
                # The test client closes consumed streams with DB cleanup signals guarded.
                # Closing twice would close the file-backed SQLite TestCase transaction.
                self.assertTrue(response.closed)
                response = self.client.get(self.url, HTTP_RANGE='bytes=-2')
                self.assertEqual(b''.join(response.streaming_content), b'89')
                self.assertTrue(response.closed)
                response = self.client.head(self.url)
                self.assertEqual(response['Content-Length'], '10')
                self.assertEqual(b''.join(response.streaming_content), b'')
                self.assertTrue(response.closed)
                self.assertEqual(self.client.get(self.url, HTTP_RANGE='bytes=99-').status_code, 416)
                self.assertEqual(self.client.get(self.url, HTTP_RANGE='bytes=0-1,3-4').status_code, 416)
                response = self.client.get(self.url)
                self.assertEqual(b''.join(response.streaming_content), b'0123456789')
                self.assertTrue(response.closed)
                self.assertContains(self.client.get(f'/jobs/{self.job.pk}/items/0/'), '<video')
                self.worker.playback['fingerprint'] = '0' * 64
                self.worker.save()
                self.assertEqual(self.client.get(self.url).status_code, 503)
                self.assertEqual(self.client.get(availability).json()['state'], 'unreachable')
                self.worker.playback = server.info()
                self.worker.save()
                path.unlink()
                self.assertEqual(self.client.get(self.url).status_code, 404)
                self.assertEqual(self.client.get(availability).json()['state'], 'missing')
                self.assertEqual(self.client.get('/videos/suggestions/?q=saved').json()['results'], [])
                self.item.refresh_from_db()
                self.assertEqual(self.item.status, 'completed')
                # Even knowing the TLS port must not expose media or arbitrary files.
                context = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection('127.0.0.1', server.server.server_port, context=context)
                conn.request('GET', '/0')
                result = conn.getresponse()
                self.assertEqual(result.status, 403)
                result.read()
                conn.close()
                conn = http.client.HTTPSConnection('127.0.0.1', server.server.server_port, context=context)
                conn.request('GET', '/../.playback/key.pem', headers={'Authorization': 'Bearer ' + server.token})
                result = conn.getresponse()
                self.assertEqual(result.status, 404)
                result.read()
                conn.close()
            finally:
                server.close()

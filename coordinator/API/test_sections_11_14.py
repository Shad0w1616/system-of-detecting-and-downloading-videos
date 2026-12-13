from datetime import timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from .agent_services import lease, report
from .models import AgentDeployment, RangeChunk, WorkerMetric
from . import test_agents


class SectionsElevenToFourteenTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def login_viewer(self):
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='API', codename__in=['view_job', 'view_worker']))
        self.client.force_login(self.user)

    def prepare_live_data(self):
        now = timezone.now()
        self.worker.last_heartbeat_at = now
        self.worker.agent_version = '0.8.0'
        self.worker.agent_protocol = 3
        self.worker.metrics = {'active_operations': 2, 'disk_total_bytes': 10_000,
                               'ram_total_bytes': 1000, 'ram_used_bytes': 100}
        self.worker.save()
        chunk = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
            'activity': [{'external_id': 0, 'status': 'downloading', 'bytes': 1024,
                          'attempt': 1, 'title': 'Active title'}],
            'results': [{'external_id': 1, 'status': 'completed', 'title': '=formula',
                         'source_url': 'https://kinescope.io/1',
                         'hls_url': 'https://cdn.example/master.m3u8?token=private',
                         'discovered_at': now.isoformat(), 'downloaded_at': now.isoformat(),
                         'file_info': {'local_path': '/data/1/video.mp4', 'size': 123,
                                       'sha256': 'a' * 64, 'mime_type': 'video/mp4'}}]})
        pending = RangeChunk.objects.create(job=self.job, range_start=2, range_end=2, status='pending')
        RangeChunk.objects.filter(pk=pending.pk).update(created_at=now - timedelta(seconds=30))
        return chunk

    def test_workers_panel_returns_recent_history_and_progress_only_to_editors(self):
        self.login_viewer()
        recent = WorkerMetric.objects.create(worker=self.worker, values={'cpu_percent': 25})
        old = WorkerMetric.objects.create(worker=self.worker, values={'cpu_percent': 99})
        WorkerMetric.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(minutes=6))
        AgentDeployment.objects.create(worker=self.worker, requested_by=self.user, action='install_update',
                                       status='running', steps_done=7, steps_total=18, current_step='Install packages')
        AgentDeployment.objects.create(worker=self.worker, requested_by=self.user, action='restart')
        url = '/api/workers?panel=1'
        worker = self.client.get(url).json()['results'][0]
        self.assertEqual([point['metrics']['cpu_percent'] for point in worker['history']], [25])
        self.assertEqual(worker['history'][0]['at'][:19], recent.created_at.isoformat()[:19])
        self.assertNotIn('deployment', worker)
        self.user.user_permissions.add(Permission.objects.get(codename='change_worker', content_type__app_label='API'))
        progress = self.client.get(url).json()['results'][0]['deployment']
        self.assertEqual((progress['status'], progress['done'], progress['total']), ('running', 7, 18))

    def test_dashboard_contains_all_live_metrics_and_refresh_hook(self):
        self.login_viewer()
        self.prepare_live_data()
        data = self.client.get('/api/dashboard').json()
        self.assertEqual(data['overview']['online'], 1)
        self.assertEqual(data['overview']['active_threads'], 2)
        self.assertGreaterEqual(data['overview']['oldest_queue_wait_seconds'], 30)
        row = data['jobs'][0]
        self.assertEqual(row['processed_ids'], 1)
        self.assertEqual(row['found_materials'], 1)
        self.assertEqual(row['completed_downloads'], 1)
        self.assertEqual(row['downloaded_bytes'], 123)
        self.assertEqual(row['active_operations'], 1)
        response = self.client.get('/')
        self.assertContains(response, 'dashboard.js')
        self.assertContains(response, 'Активных потоков')
        self.assertContains(response, 'Макс. ожидание в очереди')
        self.assertContains(response, 'data-overview="oldest_queue_wait_seconds"')
        filtered = self.client.get('/api/dashboard', {'q': 'no such job'}).json()
        self.assertEqual(filtered['jobs'], [])
        self.assertGreaterEqual(filtered['overview']['oldest_queue_wait_seconds'], 30)

    def test_worker_page_api_exposes_title_progress_and_total_disk(self):
        self.login_viewer()
        self.prepare_live_data()
        worker = self.client.get(f'/api/workers/{self.worker.pk}').json()
        self.assertEqual(worker['metrics']['disk_total_bytes'], 10_000)
        operation = worker['current_operations'][0]
        self.assertEqual((operation['external_id'], operation['title'], operation['bytes']),
                         (0, 'Active title', 1024))
        response = self.client.get('/workers/')
        self.assertContains(response, 'worker-materials')

    def test_csv_exports_complete_filtered_selection_without_signed_url(self):
        self.login_viewer()
        self.prepare_live_data()
        response = self.client.get(f'/jobs/{self.job.pk}/export.csv', {'status': 'completed'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment;', response['Content-Disposition'])
        body = b''.join(response.streaming_content).decode('utf-8-sig')
        self.assertIn("'=formula", body)
        self.assertIn('https://kinescope.io/1', body)
        self.assertIn('/data/1/video.mp4', body)
        self.assertNotIn('token=private', body)
        self.assertNotIn('master.m3u8', body)

    def test_activity_rejects_oversized_title(self):
        chunk = lease(self.worker.pk)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
                'activity': [{'external_id': 0, 'status': 'downloading', 'bytes': 1,
                              'attempt': 1, 'title': 'x' * 1001}]})
